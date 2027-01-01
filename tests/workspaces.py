"""The layer list, the timeline and Properties.  python tests/workspaces.py [--check stage|window] [--device cpu|gpu] [--shots DIR]

stage: keys are set and taken away on the lighting layer, also over keys of the shot.
window: there is one list, in the panel or in the timeline; keys show and can be clicked; sliders,
typed numbers, solo, the filter, closed sections and hover descriptions; the workspace is remembered.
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
tmp = tempfile.TemporaryDirectory(prefix="punk-work-")
shot = testshot.make(tmp.name, 20, "work_%d" % os.getpid())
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


def stage_checks():
    base, top = Sdf.Layer.CreateAnonymous("shot.usda"), Sdf.Layer.CreateAnonymous("lighting.usda")
    st = Usd.Stage.Open(base)
    L = UsdLux.RectLight.Define(st, "/L")
    L.GetIntensityAttr().Set(5.0)
    for t, v in ((1, 0.0), (11, 10.0)):
        L.GetExposureAttr().Set(v, t)
    M = UsdLux.SphereLight.Define(st, "/M")
    M.AddTransformOp().Set(Gf.Matrix4d().SetTranslate(Gf.Vec3d(1, 2, 3)))
    S = UsdLux.SphereLight.Define(st, "/S")
    S.AddTranslateOp(opSuffix="a").Set(Gf.Vec3d(1, 0, 0))
    S.AddRotateYOp().Set(30)
    S.AddTranslateOp(opSuffix="b").Set(Gf.Vec3d(0, 0, 5))
    C = UsdGeom.Camera.Define(st, "/C")
    C.GetFocusDistanceAttr().Set(4.0)
    before = base.ExportToString()
    st.GetSessionLayer().subLayerPaths.append(top.identifier)
    st.SetEditTarget(st.GetEditTargetForLocalLayer(top))
    keys = lambda p, n: passes.key_times(st, p).get(n)
    passes.toggle_key(st, "/L", "intensity", 5)
    check(keys("/L", "intensity") == [5.0] and L.GetIntensityAttr().Get(5) == 5.0, "a first key has the value there was")
    passes.set_light_value(st, "/L", "intensity", 9.0, 8)
    check(keys("/L", "intensity") == [5.0, 8.0], "then a change sets a key")
    passes.toggle_key(st, "/L", "exposure", 6)
    check(keys("/L", "exposure") == [1.0, 6.0, 11.0] and L.GetExposureAttr().Get(6) == 5.0, "a key between the shot's own")
    passes.toggle_key(st, "/L", "exposure", 1)
    passes.toggle_key(st, "/L", "exposure", 11)
    check(keys("/L", "exposure") == [6.0], "the shot's keys can be taken away")
    passes.toggle_key(st, "/L", "exposure", 6)
    check(keys("/L", "exposure") is None and L.GetExposureAttr().Get(1) == 5.0, "without the last one the value stays")
    for p, place in (("/L", (0, 0, 0)), ("/M", (1, 2, 3)), ("/S", None)):
        was = UsdGeom.Xformable(st.GetPrimAtPath(p)).GetLocalTransformation(3)
        passes.toggle_key(st, p, "translate", 3)
        now = UsdGeom.Xformable(st.GetPrimAtPath(p)).GetLocalTransformation(3)
        check(keys(p, "translate") == [3.0] and Gf.IsClose(was, now, 1e-5), "%s: a key on the position leaves the light in its place" % p)
        passes.toggle_key(st, p, "translate", 3)
        now = UsdGeom.Xformable(st.GetPrimAtPath(p)).GetLocalTransformation(3)
        check(not keys(p, "translate") and Gf.IsClose(was, now, 1e-5), "%s: and so does taking it away" % p)
    passes.toggle_key(st, "/C", "focus", 7)
    check(keys("/C", "focus") == [7.0], "a camera's focus gets a key")
    check(base.ExportToString() == before, "the shot itself is as it was")


def window_checks():
    from punk_manager import app, comp, layers, theme
    from PySide6 import QtTest
    Q, T = app.QtCore, QtTest.QTest
    st = Usd.Stage.Open(shot)
    lp = cfgmod.lighting_layer_path(cfg, shot)
    layer = passes.open_lighting_layer(st, lp)
    passes.define_pass(st, "back", ["/World/Set"])
    passes.define_pass(st, "front", ["/World/Chars"])
    layer.Save()
    q = app.QtWidgets.QApplication([])
    KEY = "/World/Lights/Key"

    def window():
        w = app.Window(cfg, shot, st, layer, lp, "/World/Cam", 1001.0, 320, a.device)
        w.show()
        return w
    win = window()

    def spin(until=lambda: False, t=30):
        end = time.time() + t
        while time.time() < end:
            q.processEvents()
            win.pump()
            if until():
                return True
            time.sleep(0.002)
        return False

    def settled():
        return not win.dirty and not win._layer_dirty and not win._frame_wanted and not win._late() and all(
            r.msg and r.msg["converged"] and r.session.client and not r.session.pending
            and r.msg["editId"] >= r.session.edit for r in win.live_runs())

    def picture():
        if not spin(settled):
            check(False, "the picture is finished in time")
        return np.array(comp.over(win._stack(0))[0])

    def apart(x, y):
        return float(np.abs(x - y).mean() / max(1e-9, y.mean()))

    def shown(name):
        if a.shots:
            os.makedirs(a.shots, exist_ok=True)
            win.grab().save(os.path.join(a.shots, name + ".png"))
    first = picture()
    lists = lambda: [w for w in win.findChildren(layers.LayerList)]
    check(win.left.isVisible() and not win.timeline.isVisible() and win.frame_slider.isVisible() and len(lists()) == 1,
          "Light: the list beside the picture, a frame slider under it")
    check(win.rows["Key"].height() == 42 and win.rows["Key"].desc.text() == "Rect light, 5600 K", "a row has its description under the name")
    icons = [win.rows[n].icon.name for n in ("Key", "Rim", "Dome", "other")]
    check(icons == ["layers/rect-light", "layers/distant-light", "layers/dome-light", "layers/no-group"], "each light has its type's icon")
    shown("workspace_light")

    # a light's own settings, by slider, by typing and by its diamond
    T.mouseClick(win.rows["Key"], Q.Qt.LeftButton, pos=Q.QPoint(120, 20))
    ed = win.props.light
    row = ed.rows["exposure"][0]
    check(win.selected == "Key" and ed.path == KEY, "a click selects")
    s, n = row.slider, len(win._undo)
    at = lambda v: Q.QPoint(int(s._x(v) + 6), 12)
    T.mousePress(s, Q.Qt.LeftButton, pos=at(0))
    for v in (1, 2, 3):
        T.mouseMove(s, at(v))
        spin(t=0.03)
    T.mouseRelease(s, Q.Qt.LeftButton, pos=at(3))
    bright = picture()
    check(abs(ed.values["exposure"] - 3) < 0.3 and apart(bright, first) > 0.05 and len(win._undo) == n + 1,
          "dragging a slider changes the light (%.2f), as one undo" % ed.values["exposure"])
    T.mousePress(s, Q.Qt.LeftButton, pos=at(3))
    T.mouseMove(s, at(0) + Q.QPoint(3, 0))
    T.mouseRelease(s, Q.Qt.LeftButton, pos=at(0))
    check(s.value() == 0.0, "near 0 it stops at 0")
    s.setFocus(Q.Qt.TabFocusReason)
    T.keyClick(s, Q.Qt.Key_Right)
    check(abs(row.spin.value() - 0.1) < 1e-6, "the arrow keys step past it")
    win.canvas.setFocus()
    edit = row.spin.lineEdit()
    T.mouseClick(edit, Q.Qt.LeftButton)
    T.keyClicks(edit, "-1.5")
    T.keyClick(edit, Q.Qt.Key_Return)
    spin(t=0.05)
    check(row.spin.text() == "\u22121.50" and abs(ed.values["exposure"] + 1.5) < 1e-6, "typed -1.5 shows as %s" % row.spin.text())
    T.mousePress(edit, Q.Qt.LeftButton, pos=Q.QPoint(5, 8))
    for x in range(8, 56, 3):
        T.mouseMove(edit, Q.QPoint(x, 8))
    T.mouseRelease(edit, Q.Qt.LeftButton, pos=Q.QPoint(55, 8))
    spin(t=0.05)
    check(abs(row.spin.value() + 0.5) < 0.1 and not row.spin.hasFocus(), "dragged 50 pixels sideways it is a stop more (%s)" % row.spin.text())
    row.spin.setValue(-1.5)
    row.diamond.click()
    spin(t=0.05)
    check(passes.key_times(st, KEY) == {"exposure": [1001.0]} and row.diamond.off == "ui/key-here", "its diamond sets a key")
    win.set_frame(1050)
    check(row.diamond.off == "ui/key-other", "and is grey on another frame")
    row.spin.setValue(2.0)
    picture()
    check(passes.key_times(st, KEY) == {"exposure": [1001.0, 1050.0]}, "where a change sets another")

    # the timeline
    win.workspaces["Animate"].click()
    spin(t=0.1)
    check(win.timeline.isVisible() and not win.left.isVisible() and not win.frame_slider.isVisible() and len(lists()) == 1 and
          win.timeline.isAncestorOf(win.layers) and win.rows["Key"].height() == 28, "Animate: the same list, as the timeline's names")
    check(win.selected == "Key" and win.rows["Key"].selected, "the selection stays")
    track = win.rows["Key"].track
    check(track.keys == (1001.0, 1050.0) and win.camera_rows["/World/Cam"].track.keys, "the bars have the keys of lights and cameras")
    left = lambda w: w.mapTo(win, Q.QPoint(0, 0)).x()
    check(left(track) == left(win.ruler) and track.width() == win.ruler.width(), "the ruler is over the bars")
    T.mouseClick(track, Q.Qt.LeftButton, pos=Q.QPoint(int(track.span.x(1001, track.width())), 14))
    check(win.frame == 1001, "a click on a key goes to its frame")
    win.rows["Key"].fold.click()
    lines = win.layers.key_rows["Key"]
    check([k.name for k in lines] == ["exposure"] and lines[0].value.text() == "\u22121.50", "opened, a layer shows its animated values")
    win.filter.setText("ri")
    check([r.name.text() for r in win.layers.order if r.isVisible()] == ["Rim"] and not lines[0].isVisible(), "the filter")
    win.filter.setText("")
    shown("workspace_animate")
    row.diamond.click()
    spin(t=0.05)
    check(win.rows["Key"].track.keys == (1050.0,), "a key taken away is gone from the bar")
    win.undo()
    check(win.rows["Key"].track.keys == (1001.0, 1050.0), "undo brings it back")

    # solo, on the S key
    whole = picture()
    win.canvas.setFocus()
    T.keyClick(win, Q.Qt.Key_S)
    check(win.state.layers["Key"].solo and win.rows["Key"].desc.text() == "Solo, rect light, 5600 K" and apart(picture(), whole) > 0.01,
          "S solos the selected light, and its description says so")
    T.keyClick(win, Q.Qt.Key_S)
    check(not win.state.layers["Key"].solo and apart(picture(), whole) < 1e-3, "and again: no longer")
    titles = lambda key: [x.text().split("\t")[0] for x in win.row_menu(key).actions() if x.text()]
    check(titles("Key") == ["Solo", "Split into parts", "To light", "Reset"] and titles(("pass", "back")) == ["Solo"], "the right-click menus")

    # Properties
    shape = ed.sections[1]
    check(not shape.is_open and shape.values.text() == "4, 4, Off", "a closed section shows its values: %s" % shape.values.text())
    win.props.search.setText("rot")
    check([p.title for g in (win.props.comp, ed) for x in g.sections for p in x.params if p.isVisible()] ==
          ["Rotation X", "Rotation Y", "Rotation Z"], "Find a value shows those, also in a closed section")
    win.props.search.setText("")
    check(not ed.sections[2].body.isVisible(), "and then the section is closed again")

    # hover descriptions
    tips = theme._tips
    q.sendEvent(win.view_box, Q.QEvent(Q.QEvent.Enter))
    spin(t=0.2)
    early = tips.box
    spin(t=0.5)
    inside = tips.box is not None and win.rect().contains(tips.box.geometry())
    check(early is None and inside, "a description opens after a moment, inside the window")
    q.sendEvent(win.view_box, Q.QEvent(Q.QEvent.Leave))
    spin(t=0.1)
    check(tips.box is None, "and closes")
    bare = [type(w).__name__ for c in (theme.IconButton, theme.Slider, theme.Number, theme.Combo, theme.MenuButton, theme.Swatch,
                                       app.QtWidgets.QPushButton) for w in win.findChildren(c) if not w.isHidden() and not hasattr(w, "described")]
    check(not bare, "every control has one %s" % (bare or ""))

    # the panels, and the next window
    win.toggles["right"].click()
    check(not win.props.isVisible(), "a panel can be hidden")
    win.close()
    win = window()
    check(win.state.workspace == "Animate" and win.timeline.isVisible() and win.toggles["bottom"].isChecked(), "a new window opens in the same workspace")
    win.toggles["bottom"].click()
    check(win.left.isVisible() and win.workspaces["Light"].isChecked(), "closing the timeline puts the list back beside the picture")
    win.close()


if a.check != "window":
    stage_checks()
if a.check != "stage":
    window_checks()
print("%d failed" % len(fails) if fails else "all passed")
sys.exit(bool(fails))
