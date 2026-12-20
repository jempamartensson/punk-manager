"""Do pictures keep coming while edits arrive faster than the renderer can answer them?

  python tests/serve_drag.py SHOT [--pass NAME] [--camera PATH] [--device cpu|gpu] [--width 1920]
         [--drag] [--binary PUNK_SERVE]

The camera moves every 16 ms for 3 s. The pictures that come are counted against
those of moves that each wait for the last one's picture, and the end of it must be the
last move, soon. On a light shot use a large --width: the first picture has to
take over 0.1 s, the pace at which the renderer starts again. Exit code 1 when a check fails.
"""
import argparse
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ap = argparse.ArgumentParser()
ap.add_argument("shot")
ap.add_argument("--pass", dest="pass_name")
ap.add_argument("--camera")
ap.add_argument("--device", default="cpu")
ap.add_argument("--width", type=int, default=1920)
ap.add_argument("--drag", action="store_true", help="at a drag's smaller size")
ap.add_argument("--binary")
a = ap.parse_args()
from punk_manager import config as cfgmod, usdenv
cfg = cfgmod.load_config(a.shot, None)
usdenv.setup(cfg)
cfg["serve"] = dict(cfg.get("serve") or {}, **({"binary": os.path.abspath(a.binary)} if a.binary else {}))
cfg["serve"]["settings"] = dict(cfg["serve"].get("settings") or {}, **{"pbrt:pixelSamples": 8})
from pxr import Usd, UsdGeom
from punk_manager import parts, passes, session

fails = []


def check(ok, text):
    print("%s  %s" % ("PASS" if ok else "FAIL", text), flush=True)
    if not ok:
        fails.append(text)


st = Usd.Stage.Open(a.shot)
lp = cfgmod.lighting_layer_path(cfg, a.shot)
if os.path.exists(lp):
    passes.open_lighting_layer(st, lp)
camera = a.camera or cfg.get("camera") or str(parts.camera_paths(st)[0])
prims = passes.get_pass(st, a.pass_name)["prims"] if a.pass_name else []
frame = st.GetStartTimeCode()
m = UsdGeom.Xformable(st.GetPrimAtPath(camera)).ComputeLocalToWorldTransform(frame)
home = np.array([[m[i][j] for j in range(4)] for i in range(4)])
far = 0.002 * max(1.0, np.linalg.norm(home[3, :3]))
ses = session.Session(cfg, a.shot, "drag_%d" % os.getpid(), parts.pass_mask(st, prims, camera) if prims else [],
                      camera, frame, a.width, a.device, None)


def move(k):
    now = home.copy()
    now[3, :3] += home[0, :3] * far * (k % 50)
    ses.set_camera(matrix=[float(v) for v in now.reshape(16)])


def seq():
    return (ses.last_image or {}).get("seq")


try:
    t = time.time()
    ses.start()
    assert ses.wait_edit(0, 80), "no picture: %s" % ses.message
    print("first picture after %.1f s" % (time.time() - t), flush=True)
    if a.drag:
        ses.set_drag(True)
        ses.wait_edit(None, 10)
    waits = []
    for k in range(8):
        t = time.time()
        move(k)
        ses.flush(True)
        ses.wait_edit(None, 10)
        waits.append(time.time() - t)
    wait = sorted(waits)[4]
    edits, last, k, times, t = set(), seq(), 8, [], time.time()
    while time.time() - t < 3:
        k += 1
        move(k)
        ses.poll(0.016)
        if seq() != last:
            last = seq()
            if ses.last_image["editId"] not in edits:
                edits.add(ses.last_image["editId"])
                times.append(time.time() - t)
    ses.flush(True)
    t = time.time()
    end = ses.wait_edit(None, 10)
    tail = time.time() - t
    gap = max(np.diff([0] + times + [3.0]))
    if wait < 0.1:
        print("note: one move takes only %.2f s here, so this shot doesn't test much" % wait)
    check(len(times) >= 0.5 * 3 / max(wait, 0.1),
          "%d new moves shown in 3 s (one at a time they take %.2f s), longest gap %.2f s" % (len(times), wait, gap))
    check(bool(end) and tail < 2 * wait + 0.5, "the last move is shown %.2f s after it" % tail)
    ses.set_drag(False)
    check(bool(ses.wait_edit(None, 20, True)) and ses.last_image["width"] == a.width, "and full size comes back")
finally:
    ses.close()
print("serve_drag: %s" % ("%d failed" % len(fails) if fails else "all passed"))
sys.exit(1 if fails else 0)
