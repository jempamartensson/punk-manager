"""Does the image a server calls "edit N" really have edit N in it?

  python tests/serve_edits.py SHOT --pass NAME [--device cpu] [--width 640]

Moves the camera after different pauses, at full size and while dragging (a third
of the size), with renders so short that they are done before the next edit, and
compares the image that first claims the edit with the one before it. The renderer
starts at most every 0.1 s, so the short pauses are the hard ones. Also checks that
an edit that changes nothing is still acknowledged. Exit code 1 when a check fails.
"""
import argparse
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ap = argparse.ArgumentParser()
ap.add_argument("shot")
ap.add_argument("--pass", dest="pass_name", required=True)
ap.add_argument("--device", default="cpu")
ap.add_argument("--width", type=int, default=640)
ap.add_argument("--runs", type=int, default=5)
a = ap.parse_args()

from punk_manager import config as cfgmod, usdenv
cfg = cfgmod.load_config(a.shot, None)
usdenv.setup(cfg)
cfg["serve"] = dict(cfg.get("serve") or {}, settings={"pbrt:pixelSamples": 4})
from pxr import Usd
from punk_manager import parts, passes, session

stage = Usd.Stage.Open(a.shot, Usd.Stage.LoadNone)
lpath = cfgmod.lighting_layer_path(cfg, a.shot)
passes.open_lighting_layer(stage, lpath)
camera = str(parts.camera_paths(stage)[0])
pdef = passes.get_pass(stage, a.pass_name)
failed = 0
ses = session.Session(cfg, a.shot, a.pass_name, parts.pass_mask(stage, pdef["prims"], camera), camera,
                      stage.GetStartTimeCode(), a.width, a.device, lpath)
try:
    ses.start()
    assert ses.wait_edit(0, 60, True), "no first image: %s" % ses.message
    m = list(ses.hello["cameraMatrix"])
    for drag in (False, True):
        ses.set_drag(drag)
        ses.wait_edit(converged=True, timeout=30)
        for pause in (0.0, 0.05, 0.2):
            stale, ms = 0, []
            for _ in range(a.runs):
                time.sleep(pause)
                before = ses.read()[0]["color"].copy()
                m[12] += 0.05
                ses.set_camera(matrix=list(m))
                ses.flush(force=True)
                edit, t = ses.edit, time.time()
                got = ses.wait(lambda v: v.get("type") == "image" and v["editId"] >= edit, 20)
                ms.append(1000 * (time.time() - t))
                now = ses.read()[0]["color"]
                stale += got is None or (now.shape == before.shape and bool((now == before).all()))
                ses.wait_edit(edit, 20, True)
            failed += stale > 0
            print("%s  %s, %.2f s after the last render: %d of %d confirmed with the old image, median %.0f ms" % (
                "FAIL" if stale else "PASS", "drag" if drag else "full size", pause, stale, a.runs, statistics.median(ms)))
    t = time.time()
    ses.set_camera(matrix=list(m))
    ses.flush(force=True)
    edit = ses.edit
    ok = ses.wait(lambda v: v.get("type") == "image" and v["editId"] >= edit, 5) is not None
    failed += not ok
    print("%s  an edit that changes nothing is acknowledged (%.0f ms)" % ("PASS" if ok else "FAIL", 1000 * (time.time() - t)))
finally:
    ses.close()
print("serve_edits: %s" % ("%d failed" % failed if failed else "all passed"))
sys.exit(1 if failed else 0)
