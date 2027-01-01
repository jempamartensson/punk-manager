"""The comp window's camera menu.  python tests/camera_menu.py [--device cpu|gpu] [--shots DIR]

Goes to another camera, with another shape of picture, and back: the same servers go on, the
picture is the one a server started on that camera gives, moving around and R start
from the new camera, the choice is remembered, and film is on every camera. A border shows that
the view was moved; a right-click on a camera goes back to it and holds the view there.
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
ap.add_argument("--device", default="cpu")
ap.add_argument("--shots")
a = ap.parse_args()
from punk_manager import config as cfgmod, testshot, usdenv
tmp = tempfile.TemporaryDirectory(prefix="punk-cameras-")
shot = testshot.make(tmp.name, 20, "cameras_%d" % os.getpid())
cfg = cfgmod.load_config(shot, None)
usdenv.setup(cfg)
cfg["serve"] = {"settings": {"pbrt:pixelSamples": 16}}
from pxr import Gf, Usd, UsdGeom
from punk_manager import app, comp, parts, passes, session
from PySide6 import QtTest

fails = []


def check(ok, text):
    print("%s  %s" % ("PASS" if ok else "FAIL", text), flush=True)
    if not ok:
        fails.append(text)


FIRST, SECOND, WIDTH = "/World/Cam", "/World/Cams/wide", 320
st = Usd.Stage.Open(shot)
home = UsdGeom.Xformable(st.GetPrimAtPath(FIRST)).ComputeLocalToWorldTransform(1001.0)
c = UsdGeom.Camera.Define(st, SECOND)
c.CreateFocalLengthAttr(24)
c.CreateHorizontalApertureAttr(36)
c.CreateVerticalApertureAttr(12)
c.AddTransformOp().Set(Gf.Matrix4d().SetTranslate(Gf.Vec3d(1.5, 0.5, 2)) * home)
st.GetRootLayer().Save()
lp = cfgmod.lighting_layer_path(cfg, shot)
layer = passes.open_lighting_layer(st, lp)
passes.define_pass(st, "back", ["/World/Set"])
passes.define_pass(st, "front", ["/World/Chars"])
layer.Save()
q = app.QtWidgets.QApplication([])
win = app.Window(cfg, shot, st, layer, lp, FIRST, 1001.0, WIDTH, a.device)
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
    return len(win.live_runs()) == 2 and not win.dirty and not win._save_timer.isActive() and all(
        r.msg and r.msg["converged"] and not r.session.pending and r.msg["editId"] >= r.session.edit
        for r in win.live_runs())


def pictures():
    assert spin(settled), "no finished pictures"
    return {r.name: {k: np.array(v) for k, v in r.session.read(("color", "primId"))[0].items()} for r in win.live_runs()}


def border():
    """Is the orange border on the screen?"""
    shown = win.canvas.grab().toImage()
    im, W, H = win.canvas.image, win.canvas.width(), win.canvas.height()
    k = min(W / im.width(), H / im.height())
    c = shown.pixelColor(int((W - im.width() * k) / 2) + 1, H // 2)
    return c.red() > 200 and 100 < c.green() < 180 and c.blue() < 60


def wheel():
    c, P = win.canvas, app.QtCore.QPoint
    at = app.QtCore.QPointF(c.width() / 2, c.height() / 2)
    q.sendEvent(c, app.QtGui.QWheelEvent(at, app.QtCore.QPointF(c.mapToGlobal(at.toPoint())), P(0, 0), P(0, 120), app.QtCore.Qt.NoButton,
                                         app.QtCore.Qt.NoModifier, app.QtCore.Qt.NoScrollPhase, False))


def right_click(path, text):
    """Pick a line of the menu that a right-click on the camera in the layer list opens."""
    row = win.camera_rows[path]
    at = row.rect().center()
    q.sendEvent(row, app.QtGui.QContextMenuEvent(app.QtGui.QContextMenuEvent.Mouse, at, row.mapToGlobal(at)))
    menu = q.activePopupWidget()
    act = next(x for x in menu.actions() if x.text() == text)
    if act.isEnabled():
        act.trigger()
    menu.close()
    return act.isEnabled()


fresh = None
try:
    before = pictures()
    pids = [r.session.hello["pid"] for r in win.live_runs()]
    names = [r.name.text() for r in win.camera_rows.values()]
    check(names == ["Cam", "wide"] and "in view" in win.camera_rows[FIRST].about, "the list has the shot's cameras: %s" % names)
    QtTest.QTest.mouseDClick(win.camera_rows[SECOND], app.QtCore.Qt.LeftButton)
    there = pictures()
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
        win.grab().save(os.path.join(a.shots, "camera_menu.png"))
    shape = there["back"]["color"].shape[:2]
    check(shape == (round(WIDTH / 3), WIDTH), "the picture has the new camera's shape: %dx%d" % shape[::-1])
    text = passes.live_layer_text(st, layer, win.groups, False, SECOND, None)
    fresh = session.Session(cfg, shot, "fresh_%d" % os.getpid(), parts.pass_mask(st, ["/World/Set"], SECOND),
                            SECOND, 1001.0, WIDTH, a.device, None)
    fresh.set_layer(text)
    fresh.start()
    assert fresh.wait_edit(None, 40, True), "no picture: %s" % fresh.message
    want = fresh.read(("color", "primId"))[0]
    other = np.abs(want["color"][..., :3] - there["back"]["color"][..., :3]).mean() / want["color"][..., :3].mean()
    same = (want["primId"] >= 0) == (there["back"]["primId"] >= 0)
    check(other < 0.02 and same.mean() > 0.995,
          "and is what a server started on it gives (%.2f%% apart, %.2f%% of the outlines)" % (100 * other, 100 * same.mean()))
    check(not border(), "no border at the camera")
    win.on_drag_changed(True)
    for _ in range(10):
        win.on_drag("orbit", 12, 0)
        spin(lambda: False, 0.02)
    win.on_drag_changed(False)
    moved = pictures()
    check(np.abs(moved["back"]["color"] - there["back"]["color"]).mean() > 1e-3 and
          np.linalg.norm(win.matrix[3, :3] - win.home[3, :3]) > 1e-3, "moving around starts from it")
    check(border(), "a border shows that the view was moved")
    if a.shots:
        win.grab().save(os.path.join(a.shots, "camera_moved.png"))
    q.sendEvent(win, app.QtGui.QKeyEvent(app.QtCore.QEvent.KeyPress, app.QtCore.Qt.Key_R, app.QtCore.Qt.NoModifier))
    back = pictures()
    check(np.abs(back["back"]["color"] - there["back"]["color"]).mean() / there["back"]["color"].mean() < 0.02, "R goes back to it")
    check(not border(), "and the border is gone")
    check(not right_click(SECOND, "Go to camera view"), "at the camera there is nothing to go back to")
    wheel()
    pictures()
    check(border() and win.view_moved(), "the wheel moves the view")
    check(right_click(SECOND, "Go to camera view"), "right-click, Go to camera view")
    pictures()
    check(not border() and not win.view_moved(), "goes back to it")
    wheel()
    right_click(SECOND, "Hold view at camera")
    spin(lambda: False, 0.05)
    check(win.state.lock_view and not win.view_moved(), "Hold view at camera goes back to it")
    wheel()
    win.on_drag("orbit", 30, 0)
    pictures()
    check(not win.view_moved() and not border(), "held, the mouse doesn't move the view")
    if a.shots:
        win.grab().save(os.path.join(a.shots, "camera_locked.png"))
    right_click(FIRST, "Hold view at camera")
    pictures()
    check(win.state.lock_view and str(win.camera) == FIRST and "held" in win.camera_rows[FIRST].about and
          "held" not in win.camera_rows[SECOND].about, "holding at another camera goes to that one")
    remembered = comp.State()
    remembered.load(win.state_path)
    check(remembered.lock_view, "holding is remembered")
    right_click(FIRST, "Hold view at camera")
    wheel()
    check(win.view_moved() and not win.state.lock_view, "let go, the view moves again")
    right_click(SECOND, "Go to camera view")
    pictures()
    saved = comp.State()
    saved.load(win.state_path)
    check(saved.camera == SECOND, "the choice is remembered: %s" % saved.camera)
    win.set_shot_camera(FIRST)
    again = pictures()
    check(again["front"]["color"].shape == before["front"]["color"].shape and
          np.abs(again["front"]["color"] - before["front"]["color"]).mean() / before["front"]["color"].mean() < 0.02,
          "the first camera's picture is as it was")
    check([r.session.hello["pid"] for r in win.live_runs()] == pids, "no server was started for any of this")
    text = passes.live_layer_text(st, layer, win.groups, False, FIRST, "stock.json")
    check(text.count('"stock.json"') == 2, "film is on both cameras")
finally:
    if fresh:
        fresh.close()
    win.close()
    tmp.cleanup()
print("camera_menu: %s" % ("%d failed" % len(fails) if fails else "all passed"))
sys.exit(1 if fails else 0)
