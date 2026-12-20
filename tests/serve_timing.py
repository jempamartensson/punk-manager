#!/usr/bin/env python3
"""ARCHITECTURE.md 4.1's check: a render server's edit -> first image times.

  python tests/serve_timing.py SHOT --pass NAME [--device cpu|gpu] [--width 960]
         [--runs 5] [--light /World/Lights/Key] [--compare usdrecord.exr]
         [--soak 200] [--kill]

Starts one server for the pass and measures, per kind of edit, the time from
sending the edit to the first image that includes it (the server's own figure,
from the message's arrival, is "server ms"):
  exposure     the light's exposure, through the lighting layer
  move         the light's translate, through the lighting layer
  camera       a free camera matrix
  camera drag  the same at the drag's reduced resolution
Each is timed from a converged image ("at rest") and again with edits sent
back to back, each as soon as the last one shows ("stream").

  --compare   the converged image against a usdrecord render of the same pass
  --soak N    N exposure edits in a row: RSS before and after, no stale image
  --kill      kill -9 the server: the client keeps the last image

Run it with the Python that has pxr (punk-manager's), from the repo root.
"""
import argparse
import os
import signal
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from punk_manager import config as cfgmod, usdenv  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("shot")
ap.add_argument("--pass", dest="pass_name", required=True)
ap.add_argument("--device", default="")
ap.add_argument("--width", type=int, default=960)
ap.add_argument("--frame", type=float, default=None)
ap.add_argument("--runs", type=int, default=5)
ap.add_argument("--light", default="")
ap.add_argument("--compare", default="")
ap.add_argument("--soak", type=int, default=0)
ap.add_argument("--kill", action="store_true")
ap.add_argument("--setting", action="append", default=[], help="KEY=VALUE renderer setting")
a = ap.parse_args()

cfg = cfgmod.load_config(a.shot)
usdenv.setup(cfg)
from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux  # noqa: E402

from punk_manager import parts, passes, serve  # noqa: E402

stage = Usd.Stage.Open(a.shot, Usd.Stage.LoadNone)
lpath = cfgmod.lighting_layer_path(cfg, a.shot)
passes.open_lighting_layer(stage, lpath)
pdef = passes.get_pass(stage, a.pass_name)
if not pdef:
    sys.exit("no pass %s on %s" % (a.pass_name, a.shot))
camera = cfg.get("camera") or str(parts.camera_paths(stage)[0])
frame = a.frame if a.frame is not None else stage.GetStartTimeCode()
mask = parts.pass_mask(stage, pdef["prims"], camera)
light = a.light or str(parts.light_paths(stage)[0])
light_prim = stage.GetPrimAtPath(light)
base_text = open(lpath).read() if os.path.exists(lpath) else "#usda 1.0\n"
exposure0 = UsdLux.LightAPI(light_prim).GetExposureAttr().Get(frame) or 0.0
translate_attr = light_prim.GetAttribute("xformOp:translate")
translate0 = translate_attr.Get(frame) if translate_attr else None
cam_matrix = UsdGeom.Xformable(stage.GetPrimAtPath(camera)).ComputeLocalToWorldTransform(frame)


def layer_with(exposure=None, translate=None):
    """The lighting layer's text with the light's exposure/translate set."""
    layer = Sdf.Layer.CreateAnonymous(".usda")
    layer.ImportFromString(base_text)
    spec = Sdf.CreatePrimInLayer(layer, light)
    if exposure is not None:
        Sdf.AttributeSpec(spec, "inputs:exposure", Sdf.ValueTypeNames.Float).default = float(exposure)
    if translate is not None:
        attr = Sdf.AttributeSpec(spec, "xformOp:translate", translate_attr.GetTypeName())
        attr.default = type(translate0)(*translate)
    return layer.ExportToString()


def moved_camera(i):
    m = Gf.Matrix4d(cam_matrix)
    m.SetTranslateOnly(m.ExtractTranslation() + Gf.Vec3d(0.05 * (i + 1), 0, 0))
    return [m[r][c] for r in range(4) for c in range(4)]


def rss_mb(pid):
    with open("/proc/%d/status" % pid) as fh:
        for line in fh:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024.0
    return 0.0


settings = dict(kv.split("=", 1) for kv in a.setting)
t0 = time.time()
server = serve.start(cfg, a.shot, a.pass_name, mask, camera, frame, a.width, a.device or None,
                     settings=settings)
rows, notes = [], []
try:
    client = server.connect()
    t_connect = time.time() - t0
    first = client.wait(lambda m: m["type"] == "image", 600)
    t_first = time.time() - t0
    done = client.wait_converged(timeout=1800)
    t_done = time.time() - t0
    hello = client.hello
    print("server: %s, %dx%d, device %s, pass %s (%d mask paths)" % (
        hello["renderer"], hello["width"], hello["height"],
        (client.status or {}).get("device") or a.device or "default", a.pass_name, len(mask)))
    print("start: socket open %.2f s, first image %.2f s (%d spp), converged %.2f s (%d spp), RSS %.0f MB" % (
        t_connect, t_first, first["spp"], t_done, done["spp"], rss_mb(server.proc.pid)))
    ref_mean = float(client.read()[0]["color"][..., :3].mean())

    def timed(label, send, at_rest):
        """`send(i)` sends edit i and returns its id."""
        client_ms, server_ms, first_spp, dark = [], [], [], 0
        for i in range(a.runs):
            if at_rest:
                client.wait_converged(timeout=1800)
            t = time.time()
            edit = send(i)
            seen = []
            msg = client.wait(lambda m: seen.append(m) or (m["type"] == "image" and m["editId"] >= edit), 120)
            if msg is None:
                notes.append("%s: edit %d never showed (%s)" % (label, edit, client.errors[-1:] or "no error"))
                continue
            client_ms.append(1000 * (time.time() - t))
            if "editMs" in msg:
                server_ms.append(msg["editMs"])
            first_spp.append(msg["spp"])
            # A cleared image shown while the edit was on its way would flash.
            img = client.read()[0]["color"][..., :3]
            if float(img.mean()) < 0.05 * ref_mean:
                dark += 1
                notes.append("%s run %d: a dark first image (mean %.4f, %.0f%% of pixels at 0, spp %d)" % (
                    label, i, img.mean(), 100.0 * (img.sum(axis=2) == 0).mean(), msg["spp"]))
        if client_ms:
            rows.append((label, "at rest" if at_rest else "stream", statistics.median(client_ms),
                         min(client_ms), max(client_ms),
                         statistics.median(server_ms) if server_ms else float("nan"),
                         statistics.median(first_spp), dark))

    for at_rest in (True, False):
        timed("light exposure", lambda i: client.send_layer(layer_with(exposure=exposure0 + 0.25 * (i + 1))), at_rest)
        if translate0 is not None:
            timed("light move", lambda i: client.send_layer(layer_with(
                translate=[translate0[0] + 0.2 * (i + 1), translate0[1], translate0[2]])), at_rest)
        client.send_layer(base_text)
        timed("camera move", lambda i: client.send("camera", matrix=moved_camera(i)), at_rest)
        client.send("settings", drag=True)
        timed("camera move, drag", lambda i: client.send("camera", matrix=moved_camera(i + 100)), at_rest)
        client.wait_edit(client.send("settings", drag=False), 120)
        client.wait_edit(client.send("camera", matrix=None), 120)

    print("\n| Edit | From | median ms | min | max | server ms | spp in first image | dark frames |")
    print("|---|---|---|---|---|---|---|---|")
    for r in rows:
        print("| %s | %s | %.0f | %.0f | %.0f | %.0f | %g | %d |" % r)

    client.wait_converged(client.send_layer(base_text), 1800)
    if a.compare:
        import numpy as np
        import OpenImageIO as oiio
        inp = oiio.ImageInput.open(a.compare)
        ref = np.asarray(inp.read_image("float"))[..., :3]
        inp.close()
        img = client.read()[0]["color"][..., :3]
        if ref.shape != img.shape:
            notes.append("compare: %s is %s, the server's image is %s" % (a.compare, ref.shape, img.shape))
        else:
            diff = np.abs(ref - img)
            notes.append("compare with %s: mean %.4f vs %.4f, mean |difference| %.5f (%.2f%% of the mean), max %.4f" % (
                os.path.basename(a.compare), ref.mean(), img.mean(), diff.mean(),
                100 * diff.mean() / max(1e-9, ref.mean()), diff.max()))

    if a.soak:
        before = rss_mb(server.proc.pid)
        stale = 0
        t = time.time()
        for i in range(a.soak):
            edit = client.send_layer(layer_with(exposure=exposure0 + 0.01 * (i % 50)))
            msg = client.wait_edit(edit, 120)
            stale += msg is None or msg["editId"] != edit
        notes.append("soak: %d edits in %.1f s, RSS %.0f -> %.0f MB, %d not shown as their own image" % (
            a.soak, time.time() - t, before, rss_mb(server.proc.pid), stale))
        client.wait_converged(client.send_layer(base_text), 1800)

    if a.kill:
        kept = client.read()[0]["color"]
        os.kill(server.proc.pid, signal.SIGKILL)
        server.proc.wait()
        client.poll(1.0)
        again = client.read()[0]["color"]
        notes.append("kill -9: the client %s the server's end; the last image is %s" % (
            "saw" if client.closed else "did NOT see", "still readable and unchanged" if (again == kept).all() else "CHANGED"))
    for n in notes:
        print("- " + n)
finally:
    server.stop()
