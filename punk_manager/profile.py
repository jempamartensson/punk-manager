"""Find out where the time goes before optimising anything.

Times stage open (composition), traversal and loading each part, with memory,
and can capture a Chrome trace of the whole run. Optionally renders each part
through usdrecord to time imaging and rendering per part.
"""
import json
import os
import subprocess
import sys
import tempfile
import time

from pxr import Usd, UsdGeom

from . import config as cfgmod
from . import parts


def _trace_start():
    try:
        from pxr import Trace
        c = Trace.Collector()
        c.Clear()
        c.enabled = True
        return c
    except Exception:
        return None


def _trace_stop(collector, path):
    if not collector:
        return None
    try:
        from pxr import Trace
        collector.enabled = False
        Trace.Reporter.globalReporter.ReportChromeTracingToFile(path)
        return path
    except Exception:
        return None


def _all_prims(stage):
    """Every composed prim once: the stage plus each instance prototype (what
    imaging reads; Traverse alone skips everything under an instance)."""
    for prim in stage.Traverse():
        yield prim
    for proto in stage.GetPrototypes():
        for prim in Usd.PrimRange(proto):
            yield prim


def _read_geometry(stage):
    """Pull every Gprim's points and topology, roughly what imaging does when
    it populates Hydra. Loading a usdc is lazy, so this is where memory and
    time actually show up."""
    n = 0
    for prim in _all_prims(stage):
        if not prim.IsA(UsdGeom.Gprim):
            continue
        for name in ("points", "faceVertexIndices", "faceVertexCounts", "normals", "widths"):
            a = prim.GetAttribute(name)
            if a:
                v = a.Get(Usd.TimeCode.EarliestTime())
                n += len(v) if v is not None and hasattr(v, "__len__") else 0
    return n


def profile(shot_path, cfg, trace_path=None, log=print):
    rows = []
    collector = _trace_start() if trace_path else None

    base = parts.rss_gb()
    t0 = time.time()
    stage = Usd.Stage.Open(shot_path, Usd.Stage.LoadNone)
    rows.append(("open, nothing loaded", time.time() - t0, parts.rss_gb() - base))

    for pid in parts.part_ids(cfg):
        name = cfg["parts"][pid]["name"]
        before = parts.rss_gb()
        t0 = time.time()
        parts.set_loaded(stage, cfg, load=[pid])
        t_load = time.time() - t0
        t0 = time.time()
        n = sum(1 for _ in stage.Traverse())
        t_trav = time.time() - t0
        rows.append(("load %s" % name, t_load, parts.rss_gb() - before))
        rows.append(("  traverse (%d prims loaded)" % n, t_trav, 0.0))
        before_g = parts.rss_gb()
        t0 = time.time()
        vals = _read_geometry(stage)
        rows.append(("  read geometry (%d values)" % vals, time.time() - t0, parts.rss_gb() - before_g))
        parts.set_loaded(stage, cfg, unload=[pid])

    del stage
    before = parts.rss_gb()
    t0 = time.time()
    stage = Usd.Stage.Open(shot_path, Usd.Stage.LoadAll)
    rows.append(("open, everything loaded", time.time() - t0, parts.rss_gb() - before))
    t0 = time.time()
    n = sum(1 for _ in stage.Traverse())
    rows.append(("  traverse (%d prims)" % n, time.time() - t0, 0.0))
    before = parts.rss_gb()
    t0 = time.time()
    vals = _read_geometry(stage)
    rows.append(("  read geometry (%d values)" % vals, time.time() - t0, parts.rss_gb() - before))

    trace = _trace_stop(collector, trace_path) if trace_path else None

    log("\n%-40s %10s %12s" % ("step", "seconds", "RSS delta GB"))
    log("-" * 64)
    for name, secs, gb in rows:
        log("%-40s %10.3f %12.3f" % (name, secs, gb))
    log("\nprocess RSS now: %.2f GB" % parts.rss_gb())
    if trace:
        log("trace written to %s (open in chrome://tracing or ui.perfetto.dev)" % trace)
    return stage, rows


def imaging(shot_path, cfg, frame=None, width=960, log=print):
    """Per part (and everything), one process each: compose with the part's
    population mask, then a Storm render split into populate / sync / commit /
    draw, then the same frame again (the steady-state cost of an edit)."""
    stage = Usd.Stage.Open(shot_path, Usd.Stage.LoadNone)
    cam = cfg.get("camera") or None
    runs = [(cfg["parts"][pid]["name"], parts.part_roots(cfg, pid)) for pid in parts.part_ids(cfg)]
    runs.append(("Everything", None))
    rows = []
    for name, roots in runs:
        mask = ",".join(str(p) for p in parts.expand_mask(stage, parts.pass_mask(stage, roots, cam))) if roots else ""
        fd, js = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        py = [os.path.expandvars(x) for x in (cfg.get("probePython") or [sys.executable])]
        cmd = py + ["-m", "punk_manager.imaging_probe", shot_path, "--camera", cam or "",
               "--width", str(width), "--json", js, "--out", js[:-5] + ".exr"]
        if mask:
            cmd += ["--mask", mask]
        if frame is not None:
            cmd += ["--frame", str(frame)]
        if cfg.get("renderer"):
            cmd += ["--renderer", cfg["renderer"]]
        cmd += ["--purposes", ",".join(cfg.get("purposes") or [])]
        for k, v in (cfg.get("rendererSettings") or {}).items():
            cmd += ["--setting", "%s=%s" % (k, v)]
        log("imaging %s ..." % name)
        t0 = time.time()
        pp = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
        if cfg.get("probePython"):
            # Another Python (e.g. hython) brings its own pxr; keep the USD
            # build that usdenv put on PYTHONPATH away from it.
            from . import usdenv
            pp = [p for p in pp if p != usdenv.find_usd_python(cfg)]
        pp.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        r = subprocess.run(cmd, capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=os.pathsep.join(pp)))
        wall = time.time() - t0
        if r.returncode != 0 or not os.path.getsize(js):
            log("  failed (%d): %s" % (r.returncode, r.stderr[-2000:]))
            continue
        with open(js) as fh:
            d = json.load(fh)
        d["name"], d["wall_s"] = name, wall
        rows.append(d)
        for f in (js, js[:-5] + ".exr"):
            if os.path.exists(f):
                os.remove(f)

    log("\n%-12s %7s %7s %8s %7s %7s %7s %7s %7s %7s %7s %7s" % (
        "part", "prims", "gprims", "compose", "popul.", "sync", "commit", "(tex)", "draw", "record", "again", "peakGB"))
    log("-" * 96)
    for d in rows:
        f = d["first"]
        log("%-12s %7d %7d %8.2f %7.2f %7.2f %7.2f %7.2f %7.2f %7.2f %7.2f %7.2f" % (
            d["name"], d["prims"], d["gprims"], d["compose_s"], f["populate"], f["sync"], f["commit"],
            f["textures"], f["draw"], d["record_first_s"], d["record_again_s"], d["peak_gb"]))
    log("\nseconds. commit = Storm GPU upload incl. (tex) texture reads; record = whole first frame incl."
        "\nGPU readback + EXR write; again = same frame re-rendered (mostly readback + write).")
    return rows
