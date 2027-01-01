"""Does the comp flicker while a light edit renders?

  python tests/comp_flicker.py SHOT [--rounds 8] [--copies 4] [--limit 0.05]

"To light" moves a comp change onto the light and renders it; the picture should
keep its brightness all the way. An image shown before all of it is there breaks
that, mostly on a busy machine, so this runs several apps at once (--copies), each
on its own copy of the shot. Exit code 1 when an edit goes over --limit.
"""
import argparse
import glob
import os
import shutil
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
ap = argparse.ArgumentParser()
ap.add_argument("shot")
ap.add_argument("--rounds", type=int, default=8)
ap.add_argument("--copies", type=int, default=4)
ap.add_argument("--limit", type=float, default=0.05)
ap.add_argument("--device", default="cpu")
ap.add_argument("--one", action="store_true", help=argparse.SUPPRESS)
a = ap.parse_args()


def several():
    folder = os.path.dirname(os.path.abspath(a.shot))
    stem, ext = os.path.splitext(os.path.basename(a.shot))
    with tempfile.TemporaryDirectory(prefix="comp_flicker_") as tmp:
        runs = []
        for i in range(a.copies):
            d = os.path.join(tmp, str(i))
            os.makedirs(d)
            for f in glob.glob(os.path.join(folder, "*.usd*")) + glob.glob(os.path.join(folder, "punk_manager.json")):
                name = os.path.basename(f)
                if name.startswith(stem + ".") or name.startswith(stem + "_lighting"):
                    name = "copy%d%s" % (i, name[len(stem):])   # its own sockets
                shutil.copy(f, os.path.join(d, name))
            runs.append(subprocess.Popen(
                [sys.executable, os.path.abspath(__file__), os.path.join(d, "copy%d%s" % (i, ext)), "--one",
                 "--rounds", str(a.rounds), "--device", a.device],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=REPO))
        out = [r.communicate()[0] for r in runs]
    worst = [float(l.split()[1]) for o in out for l in o.splitlines() if l.startswith("edit ")]
    for o, r in zip(out, runs):
        if r.returncode:
            print(o)
    over = [w for w in worst if w > a.limit]
    ok = len(worst) == a.rounds * a.copies and not over
    print("%s  %d of %d edits, %d changed the brightness by more than %.0f%%; worst %.1f%%" % (
        "PASS" if ok else "FAIL", len(worst), a.rounds * a.copies, len(over), 100 * a.limit, 100 * max(worst or [0])))
    return 0 if ok else 1


def one():
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from punk_manager import config as cfgmod, usdenv
    cfg = cfgmod.load_config(a.shot, None)
    usdenv.setup(cfg)
    cfg["serve"] = dict(cfg.get("serve") or {}, settings={"pbrt:pixelSamples": 8})
    from pxr import Usd
    from punk_manager import app, parts, passes
    stage = Usd.Stage.Open(a.shot, Usd.Stage.LoadNone)
    lpath = cfgmod.lighting_layer_path(cfg, a.shot)
    layer = passes.open_lighting_layer(stage, lpath)
    qapp = app.QtWidgets.QApplication([])
    win = app.Window(cfg, a.shot, stage, layer, lpath, str(parts.camera_paths(stage)[0]),
                     stage.GetStartTimeCode(), 640, a.device)

    def brightness():
        return float(win._image(0, {}).mean())

    def spin(until, timeout=60):
        end = time.time() + timeout
        while time.time() < end:
            qapp.processEvents()
            win.pump()
            if until():
                return
            time.sleep(0.004)
        raise RuntimeError("timed out")

    def done():
        return not win.carry and all(
            r.msg and r.msg["converged"] and r.msg["editId"] >= r.session.edit and not r.session.pending
            for r in win.live_runs())
    try:
        spin(done)
        group = next(g for g, paths in win.groups
                     if stage.GetPrimAtPath(paths[0]).GetTypeName() != "DomeLight")
        for k in range(a.rounds):
            for r in win.runs:
                win.rows[r.name, group].spin.setValue(1.0 if k % 2 == 0 else -1.0)
            want, worst = brightness(), [0.0]
            win.to_light(win.runs[0].name, group)

            def step():
                worst[0] = max(worst[0], abs(brightness() / want - 1))
                return done()
            spin(step)
            print("edit %.4f" % worst[0], flush=True)
    finally:
        win.close()


sys.exit(one() if a.one else several())
