"""The layer list, the timeline and Properties.  python tests/workspaces.py [--check stage|window] [--device cpu|gpu] [--shots DIR]

stage: keys are set, moved and taken away on the lighting layer, also over keys of the shot; the saved comp.
window: render layers open to lights and values, each with its own light settings; keys, zoom, the work
area, playing and trimming; sliders, typed numbers, solo, the search, hover descriptions; what is remembered.
"""
import argparse
import json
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
    passes.toggle_key(st, "/L", "exposure", 2)
    passes.toggle_key(st, "/L", "color", 2)
    at = lambda: (L.GetExposureAttr().Get(2), L.GetIntensityAttr().Get(5), tuple(L.GetColorAttr().Get(2)))
    was = at()
    passes.add_light_exposure(st, "/L", 2.0)
    passes.tint_light(st, "/L", (1.0, 0.5, 0.25))
    check(at() == (was[0] + 2, was[1], (1.0, 0.5, 0.25)) and keys("/L", "exposure") == [2.0] == keys("/L", "color"),
          "To light changes the keys of an animated light")
    passes.add_light_exposure(st, "/L", -2.0)
    passes.set_light_value(st, "/L", "exposure", 1.0, 9)
    passes.move_key(st, "/L", ["exposure", "intensity"], 9, 4)
    check(keys("/L", "exposure") == [2.0, 4.0] and L.GetExposureAttr().Get(4) == 1.0 and keys("/L", "intensity") == [5.0, 8.0],
          "a key can be moved, with its value")
    passes.move_key(st, "/M", ["translate", "rotate"], 1, 2)
    check(not keys("/M", "translate"), "where there is none nothing is made")
    check(base.ExportToString() == before, "the shot itself is as it was")


def state_checks():
    from punk_manager import comp
    groups = [("Key", ["/K"]), ("Rim", ["/R"])]
    old = comp.State()
    path = os.path.join(tmp.name, "old.comp.json")
    with open(path, "w") as fh:
        json.dump({"layers": {"Key": {"stops": 1.0}}, "passes": {"a": {"on": True}}}, fh)
    old.load(path)
    old.set_groups(groups, ["a", "b"])
    check([old.sets[p]["Key"].stops for p in "ab"] == [1.0, 1.0] and not old.sets["a"]["Rim"].adjusted(),
          "settings of an older file go to every render layer")
    old.sets["a"]["Key"].stops = -2.0
    old.sets["b"]["Key"].reset()
    old.sets["b"]["Rim"].solo = True
    old.passes["a"].update({"in": 10.0, "out": 20.0})
    old.work, old.opened = (5.0, 9.0), {("pass", "a"), ("light", "a", "Key")}
    new = comp.State()
    old.save(path)
    new.load(path)
    new.set_groups(groups, ["a", "b"])
    check(new.sets["a"]["Key"].stops == -2.0 and not new.sets["b"]["Key"].adjusted() and new.sets["b"]["Rim"].solo and
          new.work == (5.0, 9.0) and new.opened == old.opened, "saved and read, each keeps its own")
    gains = new.gains("a"), new.gains("b")
    check(gains[0]["Rim"] is not None and gains[1]["Key"] is None, "a solo counts in its own render layer")
    check([new.pass_shown("a", f) for f in (9, 10, 20, 21)] == [False, True, True, False], "outside its bar a render layer isn't seen")


def window_checks():
    from punk_manager import app, comp, theme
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

    def blocks(x):
        """Means of 8x8 pixels: two renders of the same differ by noise."""
        h, w = x.shape[0] // 8 * 8, x.shape[1] // 8 * 8
        return x[:h, :w].reshape(h // 8, 8, w // 8, 8, 3).mean(axis=(1, 3))

    def shown(name):
        if a.shots:
            os.makedirs(a.shots, exist_ok=True)
            win.grab().save(os.path.join(a.shots, name + ".png"))
    first = picture()
    FRONT, BACK = ("light", "front", "Key"), ("light", "back", "Key")
    check(win.left.isVisible() and win.timeline.isVisible() and not win.side.rows and not win.layers.camera_rows and
          set(win.camera_rows) == {"/World/Cam"} and set(win.effect_rows) == {"film", "denoise"},
          "Light: cameras at the left, render layers and effects in the timeline, nothing twice")
    row = win.rows["front", "Key"]
    check(list(win.pass_rows) == ["front", "back"] and len(win.rows) == 8 and row.desc.text() == "Rect light, 5600 K",
          "each render layer opens to its own lights")
    icons = [win.rows["front", n].icon.name for n in ("Key", "Rim", "Dome", "other")]
    check(icons == ["layers/rect-light", "layers/distant-light", "layers/dome-light", "layers/no-group"], "each light has its type's icon")
    shown("workspace_light")

    # a light's own settings, by slider, by typing and by its diamond
    T.mouseClick(win.rows["front", "Key"], Q.Qt.LeftButton, pos=Q.QPoint(250, 12))
    ed = win.props.light
    row = ed.rows["exposure"][0]
    check(win.selected == FRONT and ed.path == KEY, "a click selects")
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
    check(win.timeline.isVisible() and not win.left.isVisible() and set(win.layers.camera_rows) == {"/World/Cam"} and
          win.camera_rows is win.layers.camera_rows, "Animate: the cameras are in the timeline too")
    check(win.selected == FRONT and win.rows["front", "Key"].selected, "the selection stays")
    lay = win.layers
    track = win.rows["front", "Key"].track
    check(track.keys == win.pass_rows["back"].track.keys == (1001.0, 1050.0), "the keys are on every line that has them in it")
    left = lambda w: w.mapTo(win, Q.QPoint(0, 0)).x()
    check(left(track) == left(win.ruler) == left(win.zoom_bar) == left(win.work_bar) and track.width() == win.ruler.width(),
          "the ruler is over the bars")

    def drag(w, a, b):
        """a, b: frames."""
        at = lambda f: Q.QPoint(int(round(win.span.x(f, w.width()))), w.height() // 2)
        T.mousePress(w, Q.Qt.LeftButton, pos=at(a))
        for k in range(1, 6):
            T.mouseMove(w, at(a + (b - a) * k / 5.0))
        T.mouseRelease(w, Q.Qt.LeftButton, pos=at(b))
        spin(t=0.05)
    drag(track, 1001, 1001)
    check(win.frame == 1001, "a click on a key goes to its frame")
    light, values = ("light", "front", "Key"), ("group", "light", "front", "Key", KEY, "Light")
    count = len(lay.items)
    win.rows["front", "Key"].fold.click()
    spin(t=0.05)
    check([r.text for r, _, _ in lay.items if hasattr(r, "text")] == ["Light", "Transform"] and not [
        r for r in win.rows if r[0] == "back" and lay.is_open(("light",) + r)], "a light opens to groups of values, in its own render layer")
    lay.open(values, True)
    spin(t=0.05)
    line = next(r for r, _, _ in lay.items if getattr(r, "name", None) == "exposure")
    check(line.numbers[0].text() == "\u22121.50" and line.track.keys == (1001.0, 1050.0), "a group opens to the values")
    line.numbers[0].setValue(-1.0)
    spin(t=0.05)
    check(ed.values["exposure"] == -1.0, "a value can be changed there")
    line.numbers[0].setValue(-1.5)
    spin(t=0.05)
    n = len(win._undo)
    drag(line.track, 1050, 1060)
    check(passes.key_times(st, KEY)["exposure"] == [1001.0, 1060.0] and len(win._undo) == n + 1 and
          win.pass_rows["front"].track.keys == (1001.0, 1060.0), "a key is dragged to another frame, as one undo")
    win.canvas.setFocus()
    T.keyClick(win, Q.Qt.Key_K)
    at_key = win.frame
    T.keyClick(win, Q.Qt.Key_J)
    check((at_key, win.frame) == (1060.0, 1001.0), "J and K go from key to key")
    win.undo()
    check(passes.key_times(st, KEY)["exposure"] == [1001.0, 1050.0], "undo puts it back")
    shown("workspace_animate")
    win.pass_rows["front"].fold.click()
    spin(t=0.05)
    check(win.selected == ("pass", "front") and ("front", "Key") not in win.rows and ("back", "Key") in win.rows,
          "a closed render layer hides its lights, and is selected in place of one")
    win.pass_rows["front"].fold.click()
    spin(t=0.05)
    check(len(lay.items) > count and lay.is_open(light), "opened again, it is as it was")
    win.filter.setText("ri")
    names = [r.name.text() for r, _, _ in lay.items if r.isVisible() and hasattr(r, "desc")]
    check(names == ["front", "Rim", "back", "Rim"], "the search: %s" % names)
    win.filter.setText("")
    spin(t=0.05)

    # zoom, work area, playing
    span = win.span
    win.set_frame(1020)
    span.zoom(4)
    x = span.x(1020, 800)
    span.zoom(2)
    check(abs(span.v1 - span.v0 - (span.end - span.first) / 8) < 1e-6 and abs(span.x(1020, 800) - x) < 1, "zoom stays around the frame shown")
    win.set_frame(1090)
    check(span.v0 <= 1090 <= span.v1, "the lines follow the frame")
    T.mouseDClick(win.zoom_bar, Q.Qt.LeftButton)
    check((span.v0, span.v1) == (span.first, span.end), "a double-click shows the whole shot")
    drag(win.work_bar, span.first, 1010)
    drag(win.work_bar, span.last, 1014)
    check(span.work == (1010.0, 1014.0) == win.state.work, "the work area by its ends")
    win.canvas.setFocus()
    T.keyClick(win, Q.Qt.Key_Space)
    seen = []
    spin(lambda: seen.append(win.frame) or len(set(seen)) >= 6, 40)
    was = win.playing
    T.keyClick(win, Q.Qt.Key_Space)
    order = [f for k, f in enumerate(seen) if k == 0 or f != seen[k - 1]]
    check(was and not win.playing and order[1:6] == [1010.0, 1011.0, 1012.0, 1013.0, 1014.0], "Space plays the work area: %s" % order)
    spin(lambda: False, 0.1)
    win.play(True)
    spin(lambda: win.frame == 1014, 40)
    check(spin(lambda: win.frame == 1010, 40), "over and over")
    win.step_frame(1)
    check(not win.playing, "a step stops it")

    # trimming a render layer
    win.set_frame(1030)
    whole = picture()
    bar = win.pass_rows["front"].track
    drag(bar, span.first, 1040)
    gone = apart(picture(), whole)
    check(win.state.passes["front"].get("in") == 1040 and gone > 0.01, "trimmed past this frame a render layer is not in the picture (%s, %.3f)" % (
        win.state.passes["front"], gone))
    win.set_frame(1040)
    at_start = picture()
    win.pass_rows["front"].set_ends(None, None)
    check(apart(picture(), at_start) < 1e-3, "and from its first frame it is")
    win.select(("pass", "front"))
    T.keyClick(win, Q.Qt.Key_BracketRight, Q.Qt.AltModifier)
    check(win.state.passes["front"].get("out") == 1040 and "in" not in win.state.passes["front"], "Alt+] ends it at this frame")
    win.pass_rows["front"].set_ends(None, None)

    # each render layer its own lights
    win.select(FRONT)
    whole = picture()
    part = lambda name: np.array(next(x for r, x in zip(win.runs, win._stack(0)) if r.name == name)[0])
    front, back = part("front"), part("back")
    edits = [r.session.edit for r in win.runs]
    win.rows["front", "Key"].spin.setValue(1.0)
    check(apart(part("front"), front) > 0.05 and np.array_equal(part("back"), back) and edits == [r.session.edit for r in win.runs],
          "a light changed in one render layer leaves it in the other, without a render")
    bright = picture()
    win.to_light("front", "Key")
    spin(lambda: settled() and not win.carry)
    check(apart(blocks(picture()), blocks(bright)) < 0.02 and apart(blocks(part("back")), blocks(back)) < 0.02,
          "stops to the light: both look as before once they are rendered (%.3f, %.3f)" % (
              apart(blocks(picture()), blocks(bright)), apart(blocks(part("back")), blocks(back))))
    win.rows["front", "Key"].set_tint((1.0, 0.5, 0.25))
    bright = picture()
    win.to_light("front", "Key")
    a_, b_ = (win.state.sets[n]["Key"] for n in ("front", "back"))
    check(a_.stops == 0 and a_.tint == (1, 1, 1) and b_.stops == -1 and b_.tint == (1, 2, 4), "To light gives the other render layer the opposite")
    spin(lambda: settled() and not win.carry)
    check(apart(blocks(picture()), blocks(bright)) < 0.06 and apart(blocks(part("back")), blocks(back)) < 0.06,
          "a tint too, roughly: RGB stands in for the light's spectrum; they look as before once they are rendered (%.3f, %.3f)" % (
              apart(blocks(picture()), blocks(bright)), apart(blocks(part("back")), blocks(back))))
    win.rows["front", "Key"].set_tint((1.0, 0.0, 0.0))
    win.to_light("front", "Key")
    check(win.state.sets["front"]["Key"].tint == (1.0, 0.0, 0.0), "a tint that can't be undone in the other isn't moved")
    win.reset_layers()

    # solo, on the S key
    whole = picture()
    win.canvas.setFocus()
    T.keyClick(win, Q.Qt.Key_S)
    solo = win.rows["front", "Key"]
    check(solo.layer.solo and solo.solo_button.isChecked() and solo.desc.text().startswith("Solo, rect light") and
          not win.state.sets["back"]["Key"].solo and apart(picture(), whole) > 1e-3, "S solos the selected light in its render layer")
    solo.solo_button.click()
    check(not solo.layer.solo and apart(picture(), whole) < 1e-3, "its button ends that")
    titles = lambda key: [x.text().split("\t")[0] for x in win.row_menu(key).actions() if x.text()]
    check(titles(FRONT) == ["Solo", "Split into parts", "To light", "Reset"] and titles(("pass", "back")) == [
        "Solo", "Begin at this frame", "End at this frame", "Whole shot", "Film on back", "Denoise on back"], "the right-click menus")
    win.split_group("front", "Key", True)
    check(("front", "Key", "Diffuse") in win.rows and ("back", "Key", "Diffuse") not in win.rows and spin(
        lambda: settled() and ("Key", "Diffuse") in win.runs[0].images["groups"]), "a light is split in one render layer")
    check(("Key", "Diffuse") not in win.runs[1].images["groups"] and apart(blocks(picture()), blocks(whole)) < 0.03, "and the picture is the same")
    win.split_group("front", "Key", False)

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
    check(win.span.work == (1010.0, 1014.0) and win.layers.is_open(FRONT), "with its work area and what was open")
    win.toggles["left"].click()
    check(win.left.isVisible() and not win.layers.camera_rows and win.side.camera_rows, "the cameras go back to the left when that is shown")
    win.toggles["bottom"].click()
    check(not win.timeline.isVisible() and win.frame_slider.isVisible(), "the timeline can be closed, and the frame is under the picture")
    win.close()


if a.check != "window":
    stage_checks()
    state_checks()
if a.check != "stage":
    window_checks()
print("%d failed" % len(fails) if fails else "all passed")
sys.exit(bool(fails))
