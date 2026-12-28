"""Depth of field in Properties.  python tests/camera_dof.py [--check stage|window] [--device cpu|gpu] [--shots DIR]

stage: what turning it off and on writes on the lighting layer, for every way a camera can have an f-stop.
window: the toggle and the focus distance change the picture, off is the picture of a camera without
depth of field, a new server gives the same one, undo, the free view, and another camera.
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
tmp = tempfile.TemporaryDirectory(prefix="punk-dof-")
shot = testshot.make(tmp.name, 20, "dof_%d" % os.getpid())
cfg = cfgmod.load_config(shot, None)
usdenv.setup(cfg)
cfg["serve"] = {"settings": {"pbrt:pixelSamples": 16}}
from pxr import Sdf, Usd, UsdGeom
from punk_manager import passes

fails = []


def check(ok, text):
    print("%s  %s" % ("PASS" if ok else "FAIL", text), flush=True)
    if not ok:
        fails.append(text)


def stage_checks():
    base, top = Sdf.Layer.CreateAnonymous("shot.usda"), Sdf.Layer.CreateAnonymous("lighting.usda")
    st = Usd.Stage.Open(base)

    def camera(name, fstop=None, focus=None):
        c = UsdGeom.Camera.Define(st, "/" + name)
        for attr, v in ((c.GetFStopAttr(), fstop), (c.GetFocusDistanceAttr(), focus)):
            for t, x in v.items() if isinstance(v, dict) else ():
                attr.Set(x, t)
            if isinstance(v, float):
                attr.Set(v)
        return c
    camera("plain", 8.0, 3.0)
    camera("keyed", {1: 2.0, 10: 11.0}, {1: 4.0, 10: 13.0})
    camera("own", 8.0, 3.0)
    camera("own_keys", 8.0, 3.0)
    camera("pinhole")
    camera("lens", 8.0, 3.0).GetPrim().CreateAttribute("pbrt:lensFile", Sdf.ValueTypeNames.String).Set("x.dat")
    before = base.ExportToString()
    st.GetSessionLayer().subLayerPaths.append(top.identifier)
    st.SetEditTarget(st.GetEditTargetForLocalLayer(top))
    UsdGeom.Camera.Get(st, "/own").GetFStopAttr().Set(4.0)
    for t, x in ((1, 1.4), (10, 5.6)):
        UsdGeom.Camera.Get(st, "/own_keys").GetFStopAttr().Set(x, t)

    def stops(name):
        return [round(passes.camera_values(st, "/" + name, t)["fstop"], 3) for t in (1, 5, 10)]
    for name in ("plain", "keyed", "own", "own_keys"):
        was = stops(name)
        for f in (1, 10):
            passes.set_depth_of_field(st, "/" + name, False, f)
            passes.set_depth_of_field(st, "/" + name, False, f)
            off = stops(name)
            passes.set_depth_of_field(st, "/" + name, True, f)
            check(off == [0, 0, 0] and stops(name) == was and passes.FSTOP_KEPT not in top.ExportToString(),
                  "%s: off at every frame, then %s again" % (name, was))
    check(not top.GetAttributeAtPath("/plain.fStop"), "on again, the shot's f-stop counts")
    passes.set_depth_of_field(st, "/pinhole", True, 1, 7.0)
    v = passes.camera_values(st, "/pinhole", 1)
    check(v["dof"] and abs(v["focus"] - 7.0) < 1e-5, "a camera without depth of field gets an f-stop and a focus distance")
    passes.set_focus_distance(st, "/keyed", 6.0, 5)
    got = [passes.camera_values(st, "/keyed", t)["focus"] for t in (1, 5, 10)]
    check(np.allclose(got, (4, 6, 13)), "an animated focus distance gets a key, the others stay")
    check(passes.camera_values(st, "/lens", 1)["lens"], "a lens file is seen")
    check(base.ExportToString() == before, "the shot itself is as it was")


def window_checks():
    from punk_manager import app, comp
    st = Usd.Stage.Open(shot)
    cam = UsdGeom.Camera.Get(st, "/World/Cam")
    two = UsdGeom.Camera.Define(st, "/World/Cam2")
    UsdGeom.XformCommonAPI(two).SetTranslate((0, 3, 14))
    two.CreateFocalLengthAttr(35.0)
    st.GetRootLayer().Save()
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

    def picture():
        if not spin(lambda: not win.dirty and not win._layer_dirty and all(
                r.msg and r.msg["converged"] and r.session.client and not r.session.pending
                and r.msg["editId"] >= r.session.edit for r in win.live_runs())):
            check(False, "the picture is finished in time")
        return np.array(comp.over(win._stack(0))[0])

    def apart(x, y):
        return float(np.abs(x - y).mean() / max(1e-9, y.mean()))

    def changed(new, old, text, much=0.01):
        check(apart(new, old) > much, "%s (%.1f%%)" % (text, 100 * apart(new, old)))

    def same(new, old, text):
        check(apart(new, old) < 1e-3, "%s (%.3f%% apart)" % (text, 100 * apart(new, old)))
    sharp = picture()
    ed = win.props.camera
    check(ed.isVisible() and not ed.dof.isChecked() and not ed.focus.isEnabled(), "a camera without depth of field: it is off")
    ed.dof.click()
    first = picture()
    check(ed.dof.isChecked() and ed.focus.isEnabled() and 1.0 < ed.focus.value() < 100.0,
          "on, it focuses on the middle of the picture (%g)" % ed.focus.value())
    # The test shot is small for its lens: an f-stop with a blur that shows.
    cam.GetFStopAttr().Set(0.05)
    win.lights_edited()
    wide = picture()
    changed(wide, sharp, "depth of field blurs the picture")
    ed.focus.setValue(2.0)
    near = picture()
    changed(near, wide, "the focus distance changes it")
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
        win.grab().save(os.path.join(a.shots, "camera_dof.png"))
    win.sync_sessions(restart=True)
    same(picture(), near, "a server started on it gives the same picture")
    ed.dof.click()
    same(picture(), sharp, "off is the picture without depth of field")
    check(not ed.focus.isEnabled(), "off, the focus distance can't be changed")
    win.undo()
    same(picture(), near, "undo turns it on again")
    win.on_drag("orbit", 40, 0)
    turned = picture()
    ed.dof.click()
    changed(picture(), turned, "it can be turned off in the free view too")
    win.reset_camera()
    same(picture(), sharp, "back at the camera, still off")
    win.set_shot_camera("/World/Cam2")
    check(ed.title.text().endswith("Cam2") and not ed.dof.isChecked(), "another camera shows its own settings")
    ed.dof.click()
    check(not passes.camera_values(st, "/World/Cam", 1001)["dof"] and passes.camera_values(st, "/World/Cam2", 1001)["dof"],
          "a change is only for the camera that is looked through")
    picture()
    win.close()
    saved = Sdf.Layer.OpenAsAnonymous(lp)
    check(saved.GetAttributeAtPath("/World/Cam.fStop").default == 0.0 and
          saved.GetAttributeAtPath("/World/Cam2.focusDistance"), "it is in the lighting layer's file")


if a.check != "window":
    stage_checks()
if a.check != "stage":
    window_checks()
print("%d failed" % len(fails) if fails else "all passed")
sys.exit(bool(fails))
