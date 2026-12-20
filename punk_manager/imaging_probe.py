"""Time one masked render the way usdrecord does it, split into phases.

Run in its own process per part (profile.py does that), so memory numbers are
that part's alone:

  python -m punk_manager.imaging_probe STAGE --mask /a,/b --camera /cam
         [--frame N] [--width W] [--renderer GL] [--out img.exr] [--json out.json]

Phases:
  compose   UsdStage open with the population mask, everything loaded
  record    FrameRecorder.Record, split by Trace scopes (see SCOPES) into
            populate (UsdImaging), sync (Hydra), commit (Storm GPU upload and
            topology work), draw; the rest is image readback and file write.
A second Record of the same frame shows the steady-state cost (sync/render
with nothing to populate), which is what a light edit roughly costs.
"""
import argparse
import json
import os
import sys
import time

# Trace scope name fragments -> phase. Matched against the aggregate tree's
# keys (function names). Per phase only the outermost match is summed, so a
# phase is never double counted; different phases may nest (commit in execute).
SCOPES = [
    ("populate", ("UsdImagingDelegate::Populate", "UsdImagingStageSceneIndex::_Populate",
                  "UsdImagingStageSceneIndex::Populate", "_PopulateSubtree",
                  "_PopulateFromSceneIndex")),
    ("sync", ("HdRenderIndex::SyncAll",)),
    # Execute includes Storm's resource commit (buffer upload, triangulation,
    # adjacency) which is really part of getting the scene in; reported as
    # "commit", and "draw" = execute - commit.
    ("execute", ("HdEngine::Execute",)),
    ("commit", ("HdResourceRegistry::Commit",)),
    # Texture reads (inside commit for Storm); the biggest cost on textured
    # scenes, and one a flat geometry cache does nothing about.
    ("textures", ("HdSt_TextureObjectRegistry::Commit",)),
]


def rss_gb():
    try:
        with open("/proc/self/statm") as fh:
            return int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1024.0 ** 3
    except (OSError, ValueError):
        return 0.0


def peak_gb():
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0 ** 2


def _gl_context():
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QOffscreenSurface, QOpenGLContext, QSurfaceFormat
    from PySide6.QtOpenGL import QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv[:1])
    fmt = QSurfaceFormat()
    surf = QOffscreenSurface()
    surf.setFormat(fmt)
    surf.create()
    ctx = QOpenGLContext()
    ctx.setFormat(fmt)
    ctx.create()
    ctx.makeCurrent(surf)
    fbo = QOpenGLFramebufferObject(QSize(1, 1), QOpenGLFramebufferObjectFormat())
    fbo.bind()
    return (app, surf, ctx, fbo)


def _phase_times(root):
    """Sum inclusive seconds of the outermost scope matching each phase."""
    out = {k: 0.0 for k, _ in SCOPES}
    seen = {k: set() for k, _ in SCOPES}

    def phase_of(key):
        for name, frags in SCOPES:
            if any(f in key for f in frags):
                return name
        return None

    def walk(node, active):
        for child in node.children:
            key = str(child.key)
            ph = phase_of(key)
            if ph and ph not in active:
                out[ph] += child.inclusiveTime / 1000.0  # ms -> s
                seen[ph].add(key)
                walk(child, active | {ph})
            else:
                walk(child, active)

    walk(root, frozenset())
    out["draw"] = max(0.0, out["execute"] - out["commit"])
    return out, {k: sorted(v) for k, v in seen.items()}


def _top_scopes(root, n=12):
    # Skip per-thread roots ("Main Thread", "Thread 1234"), which only repeat
    # their children's totals.
    """The heaviest scopes anywhere in the tree, for when SCOPES misses."""
    acc = {}

    def walk(node):
        for c in node.children:
            k = str(c.key).replace("pxrInternal_v0_26_5__pxrReserved__::", "")
            if k == "Main Thread" or k.startswith("Thread "):
                walk(c)
                continue
            acc[k] = max(acc.get(k, 0.0), c.inclusiveTime / 1000.0)
            walk(c)
    walk(root)
    return sorted(acc.items(), key=lambda kv: -kv[1])[:n]


def _construct(fn):
    """Houdini's USD posts a one-time 'HdsiImplicitSurfaceSceneIndexPlugin is
    missing TfType registration' error on the first Hydra engine created in a
    process, which Python turns into an exception; the second try works."""
    from pxr import Tf
    try:
        return fn()
    except Tf.ErrorException as e:
        if "missing TfType registration" not in str(e):
            raise
        return fn()


def _plugin_id(name):
    """Renderer plugin id from an id or display name ("Cycles", "Storm")."""
    from pxr import UsdImagingGL
    if not name:
        return ""
    for pid in UsdImagingGL.Engine.GetRendererPlugins():
        if name in (str(pid), UsdImagingGL.Engine.GetRendererDisplayName(pid)):
            return str(pid)
    raise SystemExit("no Hydra renderer %r (have: %s)" % (name, ", ".join(
        UsdImagingGL.Engine.GetRendererDisplayName(p) for p in UsdImagingGL.Engine.GetRendererPlugins())))


def _setting_value(v):
    for cast in (int, float):
        try:
            return cast(v)
        except ValueError:
            pass
    return {"true": True, "false": False}.get(v.lower(), v)


class EngineRecorder(object):
    """FrameRecorder stand-in that drives UsdImagingGL.Engine directly, so
    renderer settings (e.g. cycles:samples=1) can be set. Renders until the
    delegate reports converged; writes no image (timing only)."""

    def __init__(self, plugin_id, width, purposes, settings, timeout=1800):
        from pxr import UsdImagingGL
        self.engine = _construct(UsdImagingGL.Engine)
        if not self.engine.SetRendererPlugin(plugin_id):
            raise SystemExit("could not load renderer %s" % plugin_id)
        for k, v in settings.items():
            self.engine.SetRendererSetting(k, v)
        self.width = width
        self.purposes = purposes
        self.timeout = timeout

    def GetCurrentRendererId(self):
        return str(self.engine.GetCurrentRendererId())

    def Record(self, stage, cam, timecode, _out):
        from pxr import Gf, UsdImagingGL
        ap = cam.GetCamera(timecode).aspectRatio or 1.0
        w, h = self.width, max(1, int(round(self.width / ap)))
        self.engine.SetCameraPath(cam.GetPath())
        self.engine.SetRenderBufferSize(Gf.Vec2i(w, h))
        self.engine.SetRenderViewport(Gf.Vec4d(0, 0, w, h))
        params = UsdImagingGL.RenderParams()
        params.frame = timecode
        params.showProxy = "proxy" in self.purposes
        params.showRender = "render" in self.purposes
        params.showGuides = "guide" in self.purposes
        t0 = time.time()
        while True:
            self.engine.Render(stage.GetPseudoRoot(), params)
            if self.engine.IsConverged():
                return True
            if time.time() - t0 > self.timeout:
                print("not converged after %ds, giving up" % self.timeout, file=sys.stderr)
                return False
            time.sleep(0.05)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("stage")
    ap.add_argument("--mask", default="", help="comma separated prim paths; empty = whole stage")
    ap.add_argument("--camera", required=True)
    ap.add_argument("--frame", type=float, default=None)
    ap.add_argument("--width", type=int, default=960)
    ap.add_argument("--renderer", default="")
    ap.add_argument("--purposes", default="render", help="extra purposes, comma separated (default: render)")
    ap.add_argument("--out", default="", help="image to write (default: a temp file)")
    ap.add_argument("--json", default="", help="write results here as JSON")
    ap.add_argument("--trace", default="", help="Chrome trace output")
    ap.add_argument("--setting", action="append", default=[],
                    help="renderer setting key=value (repeatable); uses UsdImagingGL.Engine directly, no image")
    ap.add_argument("--engine", action="store_true", help="use UsdImagingGL.Engine even without --setting")
    a = ap.parse_args(argv)

    from pxr import Sdf, Trace, Usd, UsdAppUtils, UsdGeom
    res = {"stage": os.path.abspath(a.stage), "mask": a.mask, "rss0": rss_gb()}

    coll = Trace.Collector()
    coll.Clear()
    coll.enabled = True

    t0 = time.time()
    if a.mask:
        m = Usd.StagePopulationMask([Sdf.Path(p) for p in a.mask.split(",") if p])
        stage = Usd.Stage.OpenMasked(a.stage, m, Usd.Stage.LoadAll)
    else:
        stage = Usd.Stage.Open(a.stage, Usd.Stage.LoadAll)
    res["compose_s"] = time.time() - t0
    allp = list(stage.Traverse())
    for proto in stage.GetPrototypes():
        allp.extend(Usd.PrimRange(proto))
    res["prims"] = len(allp)  # instance prototypes counted once
    res["gprims"] = sum(1 for p in allp if p.IsA(UsdGeom.Gprim))
    res["prototypes"] = len(stage.GetPrototypes())
    res["rss_after_compose"] = rss_gb()

    frame = a.frame if a.frame is not None else stage.GetStartTimeCode()
    cam = UsdGeom.Camera(stage.GetPrimAtPath(a.camera))
    if not cam:
        raise SystemExit("no camera at %s" % a.camera)

    t0 = time.time()
    gl = _gl_context()
    res["gl_setup_s"] = time.time() - t0

    rid = _plugin_id(a.renderer)
    purposes = [p for p in a.purposes.split(",") if p]
    if a.setting or a.engine:
        settings = dict((k, _setting_value(v)) for k, v in (x.split("=", 1) for x in a.setting))
        rec = EngineRecorder(rid, a.width, purposes, settings)
        res["settings"] = settings
    else:
        rec = _construct(lambda: UsdAppUtils.FrameRecorder(rid, True, False))
        rec.SetImageWidth(a.width)
        rec.SetIncludedPurposes([UsdGeom.Tokens.default_] + purposes)
        rec.SetPrimaryCameraPrimPath(cam.GetPath())
        rec.SetDomeLightVisibility(True)
    res["renderer"] = rec.GetCurrentRendererId()

    out = a.out or os.path.join(os.environ.get("TMPDIR", "/tmp"), "punk_probe_%d.exr" % os.getpid())
    coll.Clear()  # only time recording from here; compose time is wall clock above
    t0 = time.time()
    rec.Record(stage, cam, Usd.TimeCode(frame), out)
    res["record_first_s"] = time.time() - t0
    res["rss_after_first"] = rss_gb()
    coll.enabled = False
    rep = Trace.Reporter.globalReporter
    rep.UpdateTraceTrees()
    res["first"], res["first_scopes"] = _phase_times(rep.aggregateTreeRoot)
    res["first_top"] = _top_scopes(rep.aggregateTreeRoot)
    if a.trace:
        rep.ReportChromeTracingToFile(a.trace)

    rep.ClearTree()
    coll.Clear()
    coll.enabled = True
    t0 = time.time()
    rec.Record(stage, cam, Usd.TimeCode(frame), out)
    res["record_again_s"] = time.time() - t0
    coll.enabled = False
    rep.UpdateTraceTrees()
    res["again"], _ = _phase_times(rep.aggregateTreeRoot)
    res["again_top"] = _top_scopes(rep.aggregateTreeRoot, 25)
    res["rss_end"] = rss_gb()
    res["peak_gb"] = peak_gb()
    res["image"] = "" if isinstance(rec, EngineRecorder) else out

    text = json.dumps(res, indent=2)
    if a.json:
        with open(a.json, "w") as fh:
            fh.write(text)
    print(text)
    del rec, gl
    return 0


if __name__ == "__main__":
    sys.exit(main())
