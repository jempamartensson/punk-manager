"""Does a pass get what its prims use elsewhere in the shot? Takes seconds.

  python tests/pass_materials.py [--device cpu]

A pass with a ball whose material, and an instancer whose prototype, lie outside
the pass: both are in the mask usdrecord gets and in a render server's picture.
Another pass's geometry isn't, though a light is linked to it.
"""
import argparse
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ap = argparse.ArgumentParser()
ap.add_argument("--device", default="cpu")
a = ap.parse_args()
from punk_manager import config as cfgmod, usdenv
tmp = tempfile.TemporaryDirectory(prefix="punk-materials-")
shot = os.path.join(tmp.name, "shot.usda")
cfg = cfgmod.load_config(shot, None)
usdenv.setup(cfg)
cfg["serve"] = dict(cfg.get("serve") or {}, settings={"pbrt:pixelSamples": 16})
from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdShade
from punk_manager import parts, session

fails = []


def check(ok, text):
    print("%s  %s" % ("PASS" if ok else "FAIL", text), flush=True)
    if not ok:
        fails.append(text)


def material(path, color):
    m = UsdShade.Material.Define(st, path)
    s = UsdShade.Shader.Define(st, path + "/s")
    s.CreateIdAttr("UsdPreviewSurface")
    s.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(color)
    m.CreateSurfaceOutput().ConnectToSource(s.ConnectableAPI(), "surface")
    return m


def ball(path, x):
    b = UsdGeom.Sphere.Define(st, path)
    b.AddTranslateOp().Set(Gf.Vec3d(x, 0, 0))
    return b


st = Usd.Stage.CreateNew(shot)
UsdGeom.SetStageUpAxis(st, "Y")
red, green = material("/Looks/red", (0.8, 0.02, 0.02)), material("/Assets/looks/green", (0.02, 0.8, 0.02))
UsdShade.MaterialBindingAPI.Apply(ball("/World/Hero/ball", -1.5).GetPrim()).Bind(red)
proto = UsdGeom.Sphere.Define(st, "/Library/proto")
UsdShade.MaterialBindingAPI.Apply(proto.GetPrim()).Bind(green)
st.GetPrimAtPath("/Library").SetSpecifier(Sdf.SpecifierOver)    # so the prototype itself isn't drawn
inst = UsdGeom.PointInstancer.Define(st, "/World/Hero/instances")
inst.CreatePrototypesRel().SetTargets(["/Library/proto"])
inst.CreateProtoIndicesAttr([0])
inst.CreatePositionsAttr([(1.5, 0, 0)])
ball("/World/Other/ball", 0)
key = UsdLux.DistantLight.Define(st, "/World/key")
key.CreateIntensityAttr(3)
key.CreateNormalizeAttr(True)
Usd.CollectionAPI(key.GetPrim(), "lightLink").CreateIncludesRel().SetTargets(["/World/Other", "/World/Hero"])
cam = UsdGeom.Camera.Define(st, "/World/cam")
cam.CreateFocalLengthAttr(35)
cam.AddTranslateOp().Set(Gf.Vec3d(0, 0, 12))
st.GetRootLayer().Save()

mask = parts.pass_mask(st, ["/World/Hero"], "/World/cam")
full = parts.expand_mask(st, mask)
m = Usd.StagePopulationMask()
for p in full:
    m.Add(p)
check(all(m.Includes(p) for p in ("/Looks/red", "/Looks/red/s", "/Library/proto", "/Assets/looks/green")),
      "usdrecord's mask has the materials and the prototype: %s" % [str(p) for p in full[len(mask):]])
check(not m.Includes("/World/Other"), "and not the other pass, which a light is linked to")
ses = session.Session(cfg, shot, "materials_%d" % os.getpid(), mask, "/World/cam", None, 320, a.device, None)
try:
    ses.start()
    assert ses.wait_edit(0, 60, True), "no picture: %s" % ses.message
    img = ses.read()[0]["color"][..., :3]
finally:
    ses.close()
    tmp.cleanup()
h, w = img.shape[:2]
lit = img.max(axis=2) > 0.02
x = np.arange(w)[None, :].repeat(h, 0)


def mean(where):
    return img[lit & where].mean(axis=0) if (lit & where).any() else np.zeros(3)


left, right, middle = mean(x < w * 0.45), mean(x > w * 0.55), (lit & (abs(x - w / 2) < w * 0.02)).sum()
check(left[0] > 2 * left[1] and left[0] > 0.02, "server: the ball has its red material (%s)" % np.round(left, 3))
check(right[1] > 1.5 * right[0] and right[1] > 0.02, "server: the instance is there, with its green one (%s)" % np.round(right, 3))
check(middle == 0, "server: the other pass isn't there")
print("pass_materials: %s" % ("%d failed" % len(fails) if fails else "all passed"))
sys.exit(1 if fails else 0)
