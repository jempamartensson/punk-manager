"""punk-manager command line.

  punk-manager usdview SHOT            usdview with the Punk-Manager panel, stage opened unloaded
  punk-manager profile SHOT [--trace]  time composition, part loads and memory
  punk-manager pass list|add|rm ...    edit passes on the lighting layer without a UI
  punk-manager render SHOT [--pass N]  render passes (one process each), then comp them
  punk-manager meta IMAGE              show the USD metadata stored with a render
  punk-manager rebuild IMAGE...        recreate passes on the lighting layer from renders
  punk-manager test-shot DIR           write a small test shot split into parts
"""
import argparse
import json
import os
import subprocess
import sys

PKG_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(PKG_DIR)


def _stage_with_lighting(shot, cfg, load_all=False):
    from pxr import Usd
    from . import config as cfgmod, passes
    stage = Usd.Stage.Open(shot, Usd.Stage.LoadAll if load_all else Usd.Stage.LoadNone)
    lpath = cfgmod.lighting_layer_path(cfg, shot)
    layer = passes.open_lighting_layer(stage, lpath)
    return stage, layer, lpath


def cmd_usdview(a):
    env = dict(os.environ)
    env["PXR_PLUGINPATH_NAME"] = os.pathsep.join(filter(None, [PKG_DIR, env.get("PXR_PLUGINPATH_NAME")]))
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [REPO_DIR, env.get("PYTHONPATH")]))
    if a.config:
        env["PUNK_MANAGER_CONFIG"] = os.path.abspath(a.config)
    exe = os.environ.get("PUNK_USDVIEW", "usdview").split()
    cmd = exe + ([] if a.loaded else ["--unloaded"]) + a.extra + [a.shot]
    print(" ".join(cmd))
    return subprocess.call(cmd, env=env)


def cmd_profile(a):
    from . import config as cfgmod, profile, render
    cfg = cfgmod.load_config(a.shot, a.config)
    if a.imaging:
        profile.imaging(a.shot, cfg, a.frame, a.width)
        return 0
    stage, _ = profile.profile(a.shot, cfg, trace_path=a.trace)
    if a.render:
        from . import parts
        lpath = cfgmod.lighting_layer_path(cfg, a.shot)
        print("\nrendering each part on its own (usdrecord, one process per part):")
        for pid in parts.part_ids(cfg):
            pdef = {"name": "profile_" + pid, "prims": [str(p) for p in parts.part_roots(cfg, pid)], "type": "beauty"}
            job = render.pass_job(stage, cfg, a.shot, lpath, pdef,
                                  a.frame if a.frame is not None else int(stage.GetStartTimeCode()))
            render.run_job(job)
    return 0


def cmd_pass(a):
    from . import config as cfgmod, passes
    cfg = cfgmod.load_config(a.shot, a.config)
    stage, layer, lpath = _stage_with_lighting(a.shot, cfg)
    if a.action == "list":
        for p in passes.list_passes(stage):
            print("%-16s %-8s %s" % (p["name"], p["type"], ", ".join(p["prims"])))
        return 0
    if a.action == "add":
        name = passes.define_pass(stage, a.name, a.prims, a.type)
        print("added pass %s" % name)
    elif a.action == "rm":
        passes.remove_pass(stage, a.name)
        print("removed pass %s" % a.name)
    layer.Save()
    print("saved %s" % lpath)
    return 0


def cmd_render(a):
    from . import config as cfgmod, passes, render
    cfg = cfgmod.load_config(a.shot, a.config)
    if a.renderer:
        cfg["renderer"] = a.renderer
    stage, layer, lpath = _stage_with_lighting(a.shot, cfg)
    layer.Save()
    todo = passes.list_passes(stage)
    if a.pass_name:
        todo = [p for p in todo if p["name"] in a.pass_name]
    if not todo:
        print("no passes to render. Add one with: punk-manager pass add %s NAME /prim/path" % a.shot)
        return 1
    images = []
    for p in todo:
        job = render.pass_job(stage, cfg, a.shot, lpath, p, a.frame, a.camera)
        if a.dry_run:
            print(render.dump(job))
            continue
        images.append(render.run_job(job))
    if len(images) > 1:
        out = os.path.join(cfgmod.output_dir(cfg, a.shot), "comp", "comp.%04d.exr" % a.frame)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        done = render.composite(images, out)
        print("comp: %s" % (done or "skipped (needs OpenImageIO or oiiotool)"))
    return 0


def _pass_setup(a, cfg):
    """What a render server for --pass needs: (name, mask, camera, frame, lighting path)."""
    from . import parts, passes
    stage, layer, lpath = _stage_with_lighting(a.shot, cfg)
    if not os.path.exists(lpath):
        layer.Save()  # so there is a file to edit and to watch
    camera = a.camera or cfg.get("camera") or ""
    if not camera:
        cams = parts.camera_paths(stage)
        if not cams:
            raise ValueError("no camera on %s" % a.shot)
        camera = str(cams[0])
    if not stage.GetPrimAtPath(camera):
        raise ValueError("camera %s is not on the stage" % camera)
    frame = a.frame if a.frame is not None else stage.GetStartTimeCode()
    if not a.pass_name:
        return "all", [], camera, frame, lpath
    pdef = passes.get_pass(stage, a.pass_name)
    if not pdef:
        raise ValueError("no pass %s. Passes: %s" % (
            a.pass_name, ", ".join(p["name"] for p in passes.list_passes(stage)) or "none"))
    return a.pass_name, parts.pass_mask(stage, pdef["prims"], camera), camera, frame, lpath


def cmd_serve(a):
    from . import config as cfgmod, serve
    cfg = cfgmod.load_config(a.shot, a.config)
    if a.build:
        print("built %s" % serve.build(cfg))
        return 0
    if not a.shot:
        raise ValueError("serve needs a shot (or --build)")
    name, mask, camera, frame, lpath = _pass_setup(a, cfg)
    device = a.device if a.device is not None else (cfg.get("serve") or {}).get("device", "")
    sock = a.socket or serve.socket_path(a.shot, name)
    cmd = serve.command(cfg, a.shot, lpath, mask, camera, frame, a.width, device, sock)
    print("socket: %s" % sock, flush=True)
    os.execvpe(cmd[0], cmd, serve.environment(cfg, device))


def cmd_view(a):
    from . import config as cfgmod, session, view
    cfg = cfgmod.load_config(a.shot, a.config)
    name, mask, camera, frame, lpath = _pass_setup(a, cfg)
    ses = session.Session(cfg, a.shot, name, mask, camera, frame, a.width, a.device, lpath, connect=a.connect)
    ses.start()
    if ses.state == "failed":
        raise RuntimeError(ses.message)
    if ses.server:
        print("server log: %s" % ses.server.log_path, flush=True)
    return view.run(ses, lpath, "%s, pass %s" % (os.path.basename(a.shot), name))


def cmd_app(a):
    from . import config as cfgmod, parts
    cfg = cfgmod.load_config(a.shot, a.config)
    stage, layer, lpath = _stage_with_lighting(a.shot, cfg)
    if not os.path.exists(lpath):
        layer.Save()
    from . import app, comp
    last = comp.State()
    last.load(comp.state_path(lpath))
    if last.camera and not stage.GetPrimAtPath(last.camera):
        last.camera = ""    # it was taken off the shot
    camera = a.camera or last.camera or cfg.get("camera") or ""
    if not camera:
        cams = parts.camera_paths(stage)
        if not cams:
            raise ValueError("no camera on %s" % a.shot)
        camera = str(cams[0])
    if not stage.GetPrimAtPath(camera):
        raise ValueError("camera %s is not on the stage" % camera)
    frame = a.frame if a.frame is not None else stage.GetStartTimeCode()
    qapp = app.QtWidgets.QApplication.instance() or app.QtWidgets.QApplication([])
    win = app.Window(cfg, a.shot, stage, layer, lpath, camera, frame, a.width, a.device, a.pass_name)
    return app.run(win)


def cmd_meta(a):
    from . import exrmeta
    for img in a.images:
        print(img)
        print(json.dumps(exrmeta.read(img), indent=2))
    return 0


def cmd_rebuild(a):
    from . import config as cfgmod, exrmeta, passes
    by_shot = {}
    for img in a.images:
        m = exrmeta.read(img)
        if not m:
            print("%s: no Punk-Manager metadata" % img)
            continue
        # A comp saved from the app holds all of its passes.
        for p in m["passes"] if "passes" in m else [m["pass"]]:
            by_shot.setdefault(a.shot or m["stage"], []).append(dict(m, **{"pass": p}))
    for shot, metas in by_shot.items():
        cfg = cfgmod.load_config(shot, a.config)
        stage, layer, lpath = _stage_with_lighting(shot, cfg)
        have = {p["name"] for p in passes.list_passes(stage)}
        for m in sorted(metas, key=lambda m: m["pass"].get("order", 0)):
            p = m["pass"]
            if p["name"] in have:
                passes.set_pass_prims(stage, p["name"], p["prims"])
                passes.set_pass_type(stage, p["name"], p.get("type", "beauty"))
                print("%s: updated pass %s" % (shot, p["name"]))
            else:
                passes.define_pass(stage, p["name"], p["prims"], p.get("type", "beauty"), p.get("order"))
                print("%s: added pass %s" % (shot, p["name"]))
        layer.Save()
        print("saved %s (frame %s, renderer %s)" % (lpath, metas[0]["frame"], metas[0]["renderer"]))
    return 0


def cmd_develop(a):
    from . import config as cfgmod, develop, exrmeta, film
    for path in a.images:
        shot = (exrmeta.read(path) or {}).get("stage") or path
        films = film.Films(cfgmod.load_config(shot, a.config), shot)
        out = develop.develop(path, films, film=a.film, print_=a.print_, exposure=a.exposure, width_mm=a.film_width,
                              frame=a.frame, effects=[e for e in develop.EFFECTS if not getattr(a, "no_" + e)])
        print("%s\n%s" % out)
    return 0


def cmd_test_shot(a):
    from . import testshot
    path = testshot.make(a.dir, a.heavy)
    print("wrote %s" % path)
    print("try:  punk-manager usdview %s" % path)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="punk-manager", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="punk_manager.json (default: next to the shot)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("usdview", help="launch usdview with the Punk-Manager panel")
    p.add_argument("shot")
    p.add_argument("--loaded", action="store_true", help="open with every payload loaded")
    p.add_argument("extra", nargs=argparse.REMAINDER, help="extra usdview arguments")
    p.set_defaults(fn=cmd_usdview)

    p = sub.add_parser("profile", help="time composition, part loads and memory")
    p.add_argument("shot")
    p.add_argument("--trace", help="write a Chrome trace JSON here")
    p.add_argument("--render", action="store_true", help="also render each part with usdrecord")
    p.add_argument("--frame", type=int, default=None, help="default: the stage start frame")
    p.add_argument("--imaging", action="store_true",
                   help="per part: compose vs UsdImaging populate vs Hydra sync vs Storm commit/draw")
    p.add_argument("--width", type=int, default=960)
    p.set_defaults(fn=cmd_profile)

    p = sub.add_parser("pass", help="list, add or remove passes on the lighting layer")
    p.add_argument("action", choices=["list", "add", "rm"])
    p.add_argument("shot")
    p.add_argument("name", nargs="?")
    p.add_argument("prims", nargs="*")
    p.add_argument("--type", default="beauty", choices=["beauty", "matte", "holdout"])
    p.set_defaults(fn=cmd_pass)

    p = sub.add_parser("render", help="render passes, one masked process each")
    p.add_argument("shot")
    p.add_argument("--pass", dest="pass_name", action="append", help="pass name (repeatable); default all")
    p.add_argument("--frame", type=int, default=1001)
    p.add_argument("--camera")
    p.add_argument("--renderer")
    p.add_argument("--dry-run", action="store_true", help="print the jobs instead of running them")
    p.set_defaults(fn=cmd_render)

    for name, fn, text in (("serve", cmd_serve, "run a render server for one pass (punk-serve) in the foreground"),
                           ("view", cmd_view, "a window on a pass's render server; edits to the lighting layer show live")):
        p = sub.add_parser(name, help=text)
        p.add_argument("shot", nargs="?" if name == "serve" else None)
        p.add_argument("--pass", dest="pass_name", help="pass name; default: everything on the stage")
        p.add_argument("--frame", type=float, default=None, help="default: the stage start frame")
        p.add_argument("--camera")
        p.add_argument("--width", type=int, default=None, help="default: imageWidth")
        p.add_argument("--device", choices=["cpu", "gpu"], default=None,
                       help='default: "serve": {"device"} in punk_manager.json, else the renderer\'s')
        if name == "serve":
            p.add_argument("--socket", help="default: $XDG_RUNTIME_DIR/punk-manager/<shot>-<pass>.sock")
            p.add_argument("--build", action="store_true", help="build punk-serve (serve/) and exit")
        else:
            p.add_argument("--connect", metavar="SOCKET", help="use a server that is already running")
        p.set_defaults(fn=fn)

    p = sub.add_parser("app", help="the main window: live passes, light groups and the comp")
    p.add_argument("shot")
    p.add_argument("--pass", dest="pass_name", action="append",
                   help="start with only this pass live (repeatable); default: as last time, else all")
    p.add_argument("--frame", type=float, default=None, help="default: the stage start frame")
    p.add_argument("--camera")
    p.add_argument("--width", type=int, default=None, help="default: imageWidth")
    p.add_argument("--device", choices=["cpu", "gpu"], default=None)
    p.set_defaults(fn=cmd_app)

    p = sub.add_parser("meta", help="print metadata stored with renders")
    p.add_argument("images", nargs="+")
    p.set_defaults(fn=cmd_meta)

    p = sub.add_parser("rebuild", help="recreate passes from render metadata")
    p.add_argument("images", nargs="+")
    p.add_argument("--shot", help="rebuild onto this shot instead of the one recorded")
    p.set_defaults(fn=cmd_rebuild)

    p = sub.add_parser("develop", help="grain, halation and sharpness for comps saved on film")
    p.add_argument("images", nargs="+", help="live_comp.film.*.exr; the result is written next to each")
    p.add_argument("--film", help="another film stock than the one it was rendered on (only an approximation)")
    p.add_argument("--print", dest="print_", help="another print stock, by file name")
    p.add_argument("--exposure", type=float, help="stops (default: the app's when it was saved)")
    p.add_argument("--film-width", type=float, help="mm; narrower film has more grain (default: the camera's aperture)")
    p.add_argument("--frame", type=int, help="the grain's pattern (default: the still's frame)")
    for e in ("grain", "halation", "sharpness"):
        p.add_argument("--no-" + e, action="store_true")
    p.set_defaults(fn=cmd_develop)

    p = sub.add_parser("test-shot", help="write a test shot split into parts")
    p.add_argument("dir")
    p.add_argument("--heavy", type=int, default=200, help="terrain grid resolution (N x N quads)")
    p.set_defaults(fn=cmd_test_shot)

    a = ap.parse_args(argv)
    # Use the USD build that owns usdview/usdrecord, not a pip usd-core that
    # happens to be earlier on sys.path. Must run before the first pxr import.
    from . import config as cfgmod, usdenv
    usdenv.setup(cfgmod.load_config(getattr(a, "shot", None), a.config))
    try:
        return a.fn(a) or 0
    except (ValueError, RuntimeError) as e:
        print("punk-manager: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
