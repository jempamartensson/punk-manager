#!/usr/bin/env python3
"""ARCHITECTURE.md 4.2's check: a Session across render servers.

  python tests/serve_respawn.py SHOT --pass NAME [--device cpu|gpu] [--width 640]
         [--light /World/Lights/Key] [--setting KEY=VALUE]...

  1. kill -9 while idle: the last image stays readable, a new server takes
     over, and its finished image equals the one from before (the light edit
     and the free camera are in it again).
  2. kill -9 while converging: the same.
  3. An edit made while no server is up is in the new server's image.
  4. A server that ends at start: three tries, then "failed", no fourth.

Run it with the Python that has pxr (punk-manager's), from the repo root.
Exit code 1 if a check fails.
"""
import argparse
import copy
import os
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from punk_manager import config as cfgmod, usdenv  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("shot")
ap.add_argument("--pass", dest="pass_name", required=True)
ap.add_argument("--device", default=None)
ap.add_argument("--width", type=int, default=640)
ap.add_argument("--light", default="")
ap.add_argument("--setting", action="append", default=[])
a = ap.parse_args()

cfg = cfgmod.load_config(a.shot)
usdenv.setup(cfg)
from pxr import Gf, Sdf, Usd, UsdGeom  # noqa: E402

from punk_manager import parts, passes, session  # noqa: E402

stage = Usd.Stage.Open(a.shot, Usd.Stage.LoadNone)
lpath = cfgmod.lighting_layer_path(cfg, a.shot)
passes.open_lighting_layer(stage, lpath)
pdef = passes.get_pass(stage, a.pass_name)
if not pdef:
    sys.exit("no pass %s on %s" % (a.pass_name, a.shot))
camera = cfg.get("camera") or str(parts.camera_paths(stage)[0])
frame = stage.GetStartTimeCode()
mask = parts.pass_mask(stage, pdef["prims"], camera)
light = a.light or str(parts.light_paths(stage)[0])
base_text = open(lpath).read()
if a.setting:
    cfg.setdefault("serve", {}).setdefault("settings", {}).update(dict(kv.split("=", 1) for kv in a.setting))


def layer_with(exposure):
    layer = Sdf.Layer.CreateAnonymous(".usda")
    layer.ImportFromString(base_text)
    spec = Sdf.CreatePrimInLayer(layer, light)
    Sdf.AttributeSpec(spec, "inputs:exposure", Sdf.ValueTypeNames.Float).default = float(exposure)
    return layer.ExportToString()


m = Gf.Matrix4d(UsdGeom.Xformable(stage.GetPrimAtPath(camera)).ComputeLocalToWorldTransform(frame))
m.SetTranslateOnly(m.ExtractTranslation() + Gf.Vec3d(0.4, 0.2, 0))
free_camera = [m[r][c] for r in range(4) for c in range(4)]

failures = []


def check(ok, text):
    print("%s  %s" % ("ok  " if ok else "FAIL", text))
    if not ok:
        failures.append(text)


def finished(ses, timeout=600):
    return ses.wait_edit(timeout=timeout, converged=True)


def kill_and_follow(ses, label, before):
    """kill -9 the server; returns the finished image of the one that replaces it."""
    pid = ses.server.proc.pid
    respawns = ses.respawns
    t = time.time()
    os.kill(pid, signal.SIGKILL)
    ended = ses.wait(lambda e: e["type"] == "session" and e["state"] == "ended", 10)
    t_seen = time.time() - t
    kept = ses.read()[0]["color"]
    check(ended is not None and (before is None or (kept == before).all()),
          "%s: the end was seen after %.0f ms and the last image is still there" % (label, 1000 * t_seen))
    running = ses.wait(lambda e: e["type"] == "session" and e["state"] == "running", 120)
    t_run = time.time() - t
    first = ses.wait(lambda e: e["type"] == "image", 120)
    t_first = time.time() - t
    with_state = ses.wait_edit(timeout=120)
    t_state = time.time() - t
    done = finished(ses)
    check(running is not None and first is not None and with_state is not None and done is not None and
          ses.respawns == respawns + 1 and ses.server.proc.pid != pid,
          "%s: new server connected after %.2f s, first image %.2f s, first image with the edits %.2f s" % (
              label, t_run, t_first, t_state))
    return ses.read()[0]["color"]


ses = session.Session(cfg, a.shot, a.pass_name, mask, camera, frame, a.width, a.device, lpath)
try:
    ses.start()
    check(finished(ses) is not None, "a server started and finished its image")
    plain = ses.read()[0]["color"]
    ses.set_layer(layer_with(1.5))
    ses.set_camera(matrix=free_camera)
    check(finished(ses) is not None, "a light edit and a free camera were shown")
    edited = ses.read()[0]["color"]
    check(not (edited == plain).all(), "the edits changed the image")

    after = kill_and_follow(ses, "killed while idle", edited)
    check((after == edited).all(), "killed while idle: the new server's finished image equals the one before "
          "(max difference %.5f)" % float(abs(after - edited).max()))

    ses.set_layer(layer_with(1.0))
    ses.flush(force=True)
    time.sleep(0.3)
    kill_and_follow(ses, "killed while converging", None)
    reference = ses.read()[0]["color"]

    # An edit while no server is up: back to exposure 1.5, i.e. `edited`.
    pid = ses.server.proc.pid
    os.kill(pid, signal.SIGKILL)
    ses.set_layer(layer_with(1.5))
    done = finished(ses)
    now = ses.read()[0]["color"]
    check(done is not None and ses.server.proc.pid != pid and (now == edited).all() and not (now == reference).all(),
          "an edit made while no server was up is in the new server's image")
    check(not [f for f in os.listdir("/dev/shm") if f.startswith("punk-serve-%d-" % pid)],
          "the killed servers' shared memory was removed")
finally:
    ses.close()

# A server that can't start.
bad = copy.deepcopy(cfg)
bad.setdefault("serve", {})["binary"] = "/bin/false"
ses = session.Session(bad, a.shot, a.pass_name, mask, camera, frame, a.width, a.device, lpath)
t = time.time()
ses.start()
starts = 1
failed = None
while time.time() - t < 30 and failed is None:
    for ev in ses.poll(0.01):
        if ev["type"] == "session":
            starts += ev["state"] == "starting" and ev is not None and ses.respawns >= starts
            failed = ev if ev["state"] == "failed" else failed
time.sleep(3)
ses.poll()
check(failed is not None and ses.respawns == 2 and ses.state == "failed" and ses.server is None,
      "a server that ends at start: %d tries in %.1f s, then failed, no more" % (ses.respawns + 1, time.time() - t - 3))
ses.close()

print("\n%s" % ("all checks passed" if not failures else "%d check(s) FAILED" % len(failures)))
sys.exit(1 if failures else 0)
