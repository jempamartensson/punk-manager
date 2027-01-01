"""Changing a light in Properties.  python tests/light_edit.py [--check stage|window] [--device cpu|gpu] [--shots DIR]

stage: what is written on the lighting layer: plain values, keys, every kind of transform.
window: each setting changes the picture, the result is what a new server renders, undo and
redo, one undo per drag, the file is written, and an edit of the file by others counts.
"""
import argparse
import os
import sys
import tempfile
import time

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ap = argparse.ArgumentParser()
ap.add_argument("--check", choices=["stage", "window"])
ap.add_argument("--device", default="cpu")
ap.add_argument("--shots")
a = ap.parse_args()
from punk_manager import config as cfgmod, testshot, usdenv
tmp = tempfile.TemporaryDirectory(prefix="punk-lights-")
shot = testshot.make(tmp.name, 20, "lights_%d" % os.getpid())
cfg = cfgmod.load_config(shot, None)
usdenv.setup(cfg)
cfg["serve"] = {"settings": {"pbrt:pixelSamples": 16}}
from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux
from punk_manager import passes

fails = []


def check(ok, text):
    print("%s  %s" % ("PASS" if ok else "FAIL", text), flush=True)
    if not ok:
        fails.append(text)


def near(x, y, eps=1e-3):
    return bool(np.allclose(np.array(x, dtype=float), np.array(y, dtype=float), atol=eps))


def stage_checks():
    base = Sdf.Layer.CreateAnonymous("shot.usda")
    top = Sdf.Layer.CreateAnonymous("lighting.usda")
    st = Usd.Stage.Open(base)

    def light(name, kind=UsdLux.RectLight):
        return kind.Define(st, "/L/" + name)
    keyed = light("keyed")
    for t, v in ((1, 0.0), (10, 9.0), (20, 19.0)):
        keyed.GetExposureAttr().Set(v, t)
    UsdGeom.XformCommonAPI(keyed).SetTranslate(Gf.Vec3d(0, 0, 0), 1)
    UsdGeom.XformCommonAPI(keyed).SetTranslate(Gf.Vec3d(9, 0, 0), 10)
    bare = light("bare", UsdLux.SphereLight)
    turn = Gf.Matrix4d().SetScale(Gf.Vec3d(2, 3, 4)) * Gf.Matrix4d().SetRotate(
        Gf.Rotation(Gf.Vec3d(1, 2, 3), 70)) * Gf.Matrix4d().SetTranslate(Gf.Vec3d(1, 2, 3))
    light("matrix").AddTransformOp().Set(turn)
    mkeys = light("matrix_keys").AddTransformOp()
    mkeys.Set(turn, 1)
    mkeys.Set(Gf.Matrix4d(1), 10)
    stack = light("stack")
    stack.AddTranslateOp(opSuffix="a").Set(Gf.Vec3d(1, 0, 0))
    stack.AddRotateYOp().Set(30)
    stack.AddTranslateOp(opSuffix="b").Set(Gf.Vec3d(0, 0, 5))
    moving = light("stack_keys")
    moving.AddTranslateOp(opSuffix="a").Set(Gf.Vec3d(1, 0, 0))
    moving.AddRotateYOp().Set(30, 1)
    moving.GetOrderedXformOps()[1].Set(60, 10)
    light("zyx").AddRotateZYXOp().Set(Gf.Vec3f(10, 20, 30))
    light("oney").AddRotateYOp().Set(25)
    before = base.ExportToString()
    st.GetSessionLayer().subLayerPaths.append(top.identifier)
    st.SetEditTarget(st.GetEditTargetForLocalLayer(top))

    def local(n, t=1):
        return UsdGeom.Xformable(st.GetPrimAtPath("/L/" + n)).GetLocalTransformation(t)

    passes.set_light_value(st, "/L/keyed", "exposure", 5.0, 10)
    e = keyed.GetExposureAttr()
    check([e.Get(t) for t in (1, 10, 20)] == [0.0, 5.0, 19.0], "a key on an animated light leaves the shot's other keys")
    passes.set_light_exposure(st, "/L/keyed", 7.0, frame=20)
    check([e.Get(t) for t in (1, 10, 20)] == [0.0, 5.0, 7.0], "and so does the usdview panel's")
    passes.set_light_value(st, "/L/keyed", "translate", (9, 4, 0), 10)
    check(near(local("keyed", 1).ExtractTranslation(), (0, 0, 0)) and near(local("keyed", 10).ExtractTranslation(), (9, 4, 0)),
          "an animated position gets a key too")
    for n in ("bare", "matrix", "stack", "zyx", "oney"):
        scale = passes._split(local(n))[0]
        turned = passes._split(local(n))[1]
        passes.set_light_value(st, "/L/" + n, "translate", (3, -2, 1), 1)
        ok = near(local(n).ExtractTranslation(), (3, -2, 1)) and near(passes._split(local(n))[1], turned)
        passes.set_light_value(st, "/L/" + n, "rotate", (10, 100, -30), 1)
        v = passes.light_values(st, "/L/" + n, 1, (10, 100, -30))
        ok = ok and near(v["rotate"], (10, 100, -30)) and near(passes._split(local(n))[1], passes._rotation((10, 100, -30)))
        check(ok and near(local(n).ExtractTranslation(), (3, -2, 1)) and near(passes._split(local(n))[0], scale),
              "%s: position and rotation are set, each alone, and the scale stays" % n)
    at10 = local("matrix_keys", 10)
    passes.set_light_value(st, "/L/matrix_keys", "translate", (0, 7, 0), 1)
    check(near(local("matrix_keys").ExtractTranslation(), (0, 7, 0)) and near(local("matrix_keys", 10), at10),
          "an animated matrix gets a key and keeps the others")
    v = passes.light_values(st, "/L/stack_keys", 1)
    try:
        passes.set_light_value(st, "/L/stack_keys", "translate", (0, 0, 0), 1)
        refused = False
    except ValueError:
        refused = True
    check(refused and v["fixed"] == {"translate", "rotate"}, "an animated stack of steps is left alone, and says so")
    check(passes.light_values(st, "/L/bare", 1)["sizes"] == ("radius",), "a sphere has a radius")
    check(base.ExportToString() == before, "the shot itself is as it was")


def window_checks():
    from punk_manager import app, comp
    Q = app.QtCore
    st = Usd.Stage.Open(shot)
    lp = cfgmod.lighting_layer_path(cfg, shot)
    layer = passes.open_lighting_layer(st, lp)
    passes.define_pass(st, "back", ["/World/Set"])
    passes.define_pass(st, "front", ["/World/Chars"])
    layer.Save()
    q = app.QtWidgets.QApplication([])
    win = app.Window(cfg, shot, st, layer, lp, "/World/Cam", 1001.0, 320, a.device)
    win.show()

    def spin(until, t=40):
        end = time.time() + t
        while time.time() < end:
            q.processEvents()
            win.pump()
            if until():
                return True
            time.sleep(0.002)
        return False

    def settled():
        return not win.dirty and not win._layer_dirty and all(
            r.msg and r.msg["converged"] and r.session.client and not r.session.pending
            and r.msg["editId"] >= r.session.edit for r in win.live_runs())

    def picture():
        if not spin(settled):
            check(False, "the picture is finished in time")
        return np.array(comp.over(win._stack(0))[0])

    def apart(x, y):
        return float(np.abs(x - y).mean() / max(1e-9, y.mean()))
    first = picture()
    ed = win.props.light
    KEY, RIM, DOME = ("/World/Lights/" + n for n in ("Key", "Rim", "Dome"))
    win.select(("light", win.runs[0].name, "Dome"))
    check(ed.path == DOME and "translate" not in ed.values and ed.rows["width"][0].isHidden(),
          "a dome has a rotation, no position or size")
    win.select(("light", win.runs[0].name, "Rim"))
    check(ed.path == RIM and not ed.rows["angle"][0].isHidden(), "a distant light has an angle")
    win.select(("light", win.runs[0].name, "Key"))
    check(near(ed.values["translate"], (-6, 8, 6)) and near(ed.values["rotate"], (-45, -40, 0)), "the key light's place is shown")
    last, texts = first, [layer.ExportToString()]
    for name, i, value in (("exposure", 0, 1.0), ("intensity", 0, 60.0), ("temperature", 0, 3000), ("width", 0, 1.0),
                           ("translate", 0, 4.0), ("rotate", 1, 20.0)):
        ed.numbers[name][i].setValue(value)
        now = picture()
        d = apart(now, last)
        check(d > 0.01, "%s changes the picture (%.0f%%)" % (name, 100 * d))
        last = now
        texts.append(layer.ExportToString())
    win.edit_light(KEY, "color", (1.0, 0.2, 0.1))
    now = picture()
    check(apart(now, last) > 0.01, "colour changes the picture (%.0f%%)" % (100 * apart(now, last)))
    check(near(ed.values["translate"], (4, 8, 6)) and near(ed.values["rotate"], (-45, 20, 0)), "the other axes stay")
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
        win.grab().save(os.path.join(a.shots, "light_edit.png"))
    win.sync_sessions(restart=True)
    fresh = picture()
    check(apart(fresh, now) < 1e-3, "a server started on it gives the same picture (%.3f%% apart)" % (100 * apart(fresh, now)))
    check(spin(lambda: not win._layer_save.isActive(), 3) and Sdf.Layer.OpenAsAnonymous(lp).ExportToString().count("inputs:") ==
          layer.ExportToString().count("inputs:") and not layer.dirty, "the file has the changes")

    # one undo for a whole drag
    n, edit = len(win._undo), ed.numbers["exposure"][0].lineEdit()

    def mouse(kind, x, button, buttons):
        p = Q.QPointF(x, 5)
        q.sendEvent(edit, app.QtGui.QMouseEvent(kind, p, Q.QPointF(edit.mapToGlobal(p)), button, buttons, Q.Qt.NoModifier))
    left, none = Q.Qt.LeftButton, Q.Qt.NoButton
    mouse(Q.QEvent.MouseButtonPress, 5, left, left)
    for x in range(10, 60, 5):
        mouse(Q.QEvent.MouseMove, x, none, left)
        spin(lambda: False, 0.03)
    mouse(Q.QEvent.MouseButtonRelease, 55, left, none)
    check(near(ed.values["exposure"], 2.0, 0.02), "dragging 50 pixels adds a stop")
    check(len(win._undo) == n + 1, "the drag is one undo")
    check(picture().shape == first.shape, "the picture is full size again after the drag")
    win.undo()
    check(apart(picture(), now) < 1e-3, "undo takes the drag back")
    for _ in range(len(texts)):
        win.undo()
    check(layer.ExportToString() == texts[0] and apart(picture(), first) < 1e-3 and not win._undo,
          "undone all the way, the picture is the first one")
    win.undo(redo=True)
    check(layer.ExportToString() == texts[1], "redo")

    # A light's image that becomes all black must arrive too (Punk Ray once kept the old one).
    picture()
    win.edit_light(KEY, "intensity", 0.0)
    off = picture()
    dark = max(float(r.images["groups"]["Key"].max()) for r in win.live_runs())
    beauty = np.array(comp.over(win._stack(2))[0])
    check(dark == 0.0 and apart(off, beauty) < 1e-3, "a light at intensity 0 is gone from the comp (brightest pixel %g)" % dark)
    win.undo()

    # someone else writes the file
    other = Sdf.Layer.OpenAsAnonymous(lp)
    spin(lambda: not win._layer_save.isActive(), 3)
    spec = Sdf.CreatePrimInLayer(other, RIM)
    Sdf.AttributeSpec(spec, "inputs:exposure", Sdf.ValueTypeNames.Float).default = 3.0
    time.sleep(0.02)
    other.Export(lp)
    win.select(("light", win.runs[0].name, "Rim"))
    check(spin(lambda: near(ed.values["exposure"], 3.0), 5), "a change to the file by others shows in the panel")
    ed.numbers["exposure"][0].setValue(1.0)
    win.close()
    saved = Sdf.Layer.OpenAsAnonymous(lp)
    check(near(saved.GetAttributeAtPath(RIM + ".inputs:exposure").default, 1.0),
          "a change just before closing is saved")


if a.check != "window":
    stage_checks()
if a.check != "stage":
    window_checks()
print("%d failed" % len(fails) if fails else "all passed")
sys.exit(bool(fails))
