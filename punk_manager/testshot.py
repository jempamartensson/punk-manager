"""A small test shot split into Background / Midground / Foreground payloads.

  shot_010.usda          lights, camera, payload arcs
  shot_010_bg.usdc       /World/Set      terrain (N x N quads) and a sky dome mesh
  shot_010_mg.usdc       /World/Chars    a boxy rover
  shot_010_fg.usdc       /World/FX       dust points
Raise --heavy to grow the background until it stops fitting comfortably in memory.
"""
import json
import math
import os
import random

from pxr import Gf, Kind, Sdf, Usd, UsdGeom, UsdLux, Vt

F0, F1 = 1001, 1100


def _layer_stage(path, root):
    stage = Usd.Stage.CreateNew(path)
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    prim = UsdGeom.Xform.Define(stage, root).GetPrim()
    stage.SetDefaultPrim(prim)
    return stage, prim


def _terrain(stage, path, n, size=400.0):
    mesh = UsdGeom.Mesh.Define(stage, path)
    pts, idx = [], []
    for j in range(n + 1):
        for i in range(n + 1):
            x = (i / n - 0.5) * size
            z = (j / n - 0.5) * size - size * 0.3
            y = 4.0 * math.sin(x * 0.05) * math.cos(z * 0.04) + 10.0 * max(0.0, -z / size)
            pts.append(Gf.Vec3f(x, y, z))
    for j in range(n):
        for i in range(n):
            a = j * (n + 1) + i
            idx += [a, a + 1, a + n + 2, a + n + 1]
    mesh.CreatePointsAttr(Vt.Vec3fArray(pts))
    mesh.CreateFaceVertexCountsAttr(Vt.IntArray([4] * (n * n)))
    mesh.CreateFaceVertexIndicesAttr(Vt.IntArray(idx))
    # Polygons as given: the default scheme (catmullClark) makes a renderer
    # subdivide every quad, and the shot then measures that, not the data.
    mesh.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
    mesh.CreateDisplayColorAttr([Gf.Vec3f(0.23, 0.17, 0.24)])
    mesh.CreateExtentAttr([Gf.Vec3f(-size / 2, -5, -size), Gf.Vec3f(size / 2, 50, size / 2)])
    return mesh


def _box(stage, path, center, scale, color):
    cube = UsdGeom.Cube.Define(stage, path)
    cube.CreateSizeAttr(1.0)
    cube.CreateDisplayColorAttr([Gf.Vec3f(*color)])
    x = UsdGeom.XformCommonAPI(cube)
    x.SetTranslate(Gf.Vec3d(*center))
    x.SetScale(Gf.Vec3f(*scale))
    return cube


def make(out_dir, heavy=200, name="shot_010"):
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    random.seed(7)

    # Background
    bg_path = os.path.join(out_dir, name + "_bg.usdc")
    st, root = _layer_stage(bg_path, "/Set")
    Usd.ModelAPI(root).SetKind(Kind.Tokens.group)
    _terrain(st, "/Set/Terrain", heavy)
    sky = UsdGeom.Sphere.Define(st, "/Set/Environment")
    sky.CreateRadiusAttr(900.0)
    sky.CreateDisplayColorAttr([Gf.Vec3f(0.35, 0.3, 0.45)])
    st.GetRootLayer().Save()

    # Midground
    mg_path = os.path.join(out_dir, name + "_mg.usdc")
    st, root = _layer_stage(mg_path, "/Chars")
    UsdGeom.Xform.Define(st, "/Chars/Rover")
    _box(st, "/Chars/Rover/Body", (0, 1.2, 0), (3.6, 0.9, 2.0), (0.21, 0.24, 0.28))
    _box(st, "/Chars/Rover/Cabin", (0.2, 2.0, 0), (1.8, 0.6, 1.6), (0.17, 0.19, 0.23))
    _box(st, "/Chars/Rover/Mast", (1.5, 2.8, 0), (0.1, 1.2, 0.1), (0.17, 0.19, 0.23))
    for k, x in enumerate((-1.2, 0.0, 1.2)):
        for z in (-1.1, 1.1):
            w = UsdGeom.Cylinder.Define(st, "/Chars/Rover/Wheel_%d_%s" % (k, "L" if z < 0 else "R"))
            w.CreateRadiusAttr(0.45)
            w.CreateHeightAttr(0.3)
            w.CreateAxisAttr("Z")
            w.CreateDisplayColorAttr([Gf.Vec3f(0.07, 0.08, 0.09)])
            UsdGeom.XformCommonAPI(w).SetTranslate(Gf.Vec3d(x, 0.45, z))
    st.GetRootLayer().Save()

    # Foreground
    fg_path = os.path.join(out_dir, name + "_fg.usdc")
    st, root = _layer_stage(fg_path, "/FX")
    pts = UsdGeom.Points.Define(st, "/FX/Dust")
    n = 20000
    p = [Gf.Vec3f(random.uniform(-6, 6), random.uniform(0, 2.5), random.uniform(-3, 4)) for _ in range(n)]
    pts.CreatePointsAttr(Vt.Vec3fArray(p))
    pts.CreateWidthsAttr(Vt.FloatArray([0.02] * n))
    pts.CreateDisplayColorAttr([Gf.Vec3f(1.0, 0.89, 0.72)])
    st.GetRootLayer().Save()

    # Shot: lights and camera live in the shot so every part sees them.
    shot_path = os.path.join(out_dir, name + ".usda")
    st = Usd.Stage.CreateNew(shot_path)
    UsdGeom.SetStageUpAxis(st, UsdGeom.Tokens.y)
    st.SetStartTimeCode(F0)
    st.SetEndTimeCode(F1)
    st.SetTimeCodesPerSecond(24)
    world = UsdGeom.Xform.Define(st, "/World")
    st.SetDefaultPrim(world.GetPrim())
    for prim_path, layer in (("/World/Set", bg_path), ("/World/Chars", mg_path), ("/World/FX", fg_path)):
        prim = st.DefinePrim(prim_path, "Xform")
        prim.GetPayloads().AddPayload(os.path.basename(layer))

    UsdGeom.Xform.Define(st, "/World/Lights")
    key = UsdLux.RectLight.Define(st, "/World/Lights/Key")
    key.CreateWidthAttr(4.0)
    key.CreateHeightAttr(4.0)
    key.CreateIntensityAttr(30.0)
    key.CreateColorTemperatureAttr(5600)
    key.CreateEnableColorTemperatureAttr(True)
    UsdGeom.XformCommonAPI(key).SetTranslate(Gf.Vec3d(-6, 8, 6))
    UsdGeom.XformCommonAPI(key).SetRotate(Gf.Vec3f(-45, -40, 0))
    rim = UsdLux.DistantLight.Define(st, "/World/Lights/Rim")
    rim.CreateIntensityAttr(2.0)
    rim.CreateColorAttr(Gf.Vec3f(1.0, 0.8, 0.55))
    UsdGeom.XformCommonAPI(rim).SetRotate(Gf.Vec3f(-15, 160, 0))
    dome = UsdLux.DomeLight.Define(st, "/World/Lights/Dome")
    dome.CreateIntensityAttr(0.4)
    dome.CreateColorAttr(Gf.Vec3f(0.55, 0.6, 0.8))

    cam = UsdGeom.Camera.Define(st, "/World/Cam")
    cam.CreateFocalLengthAttr(35.0)
    cam.CreateClippingRangeAttr(Gf.Vec2f(0.1, 5000))
    xf = UsdGeom.XformCommonAPI(cam)
    xf.SetTranslate(Gf.Vec3d(1.5, 2.2, 12.0), Usd.TimeCode(F0))
    xf.SetTranslate(Gf.Vec3d(-1.5, 2.6, 11.0), Usd.TimeCode(F1))
    xf.SetRotate(Gf.Vec3f(-6, 0, 0))
    st.GetRootLayer().Save()

    with open(os.path.join(out_dir, "punk_manager.json"), "w") as fh:
        json.dump({
            "parts": {
                "bg": {"name": "Background", "paths": ["/World/Set"]},
                "mg": {"name": "Midground", "paths": ["/World/Chars"]},
                "fg": {"name": "Foreground", "paths": ["/World/FX"]},
            },
            "camera": "/World/Cam",
            "imageWidth": 1280,
        }, fh, indent=2)
    return shot_path
