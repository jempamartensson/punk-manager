"""Moving the shot's camera with the view, the padlock.  python tests/camera_move.py [--check stage|window] [--device cpu|gpu] [--shots DIR]

stage: every kind of camera transform is written so that the camera is where the view was.
window: closed, the camera is safe; open, a drag and the wheel move it, one undo each, a new
server gives the same picture, other frames, another camera closes it, and the file has it.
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
tmp = tempfile.TemporaryDirectory(prefix="punk-move-")
shot = testshot.make(tmp.name, 20, "move_%d" % os.getpid())
cfg = cfgmod.load_config(shot, None)
usdenv.setup(cfg)
cfg["serve"] = {"settings": {"pbrt:pixelSamples": 16}}
from pxr import Gf, Sdf, Usd, UsdGeom
from punk_manager import passes

fails = []


def check(ok, text):
    print("%s  %s" % ("PASS" if ok else "FAIL", text), flush=True)
    if not ok:
        fails.append(text)


def where(st, path, t):
    return np.array(UsdGeom.Xformable(st.GetPrimAtPath(path)).ComputeLocalToWorldTransform(t))


def stage_checks():
    base, top = Sdf.Layer.CreateAnonymous("shot.usda"), Sdf.Layer.CreateAnonymous("lighting.usda")
    st = Usd.Stage.Open(base)
    rig = UsdGeom.Xform.Define(st, "/rig")
    rig.AddTranslateOp().Set(Gf.Vec3d(5, 6, 7))
    rig.AddRotateXYZOp().Set(Gf.Vec3f(10, 80, -20))

    def camera(name):
        return UsdGeom.Camera.Define(st, "/rig/" + name)
    turn = Gf.Matrix4d().SetRotate(Gf.Rotation(Gf.Vec3d(1, 2, 3), 70)) * Gf.Matrix4d().SetTranslate(Gf.Vec3d(1, 2, 3))
    camera("bare")
    x = UsdGeom.XformCommonAPI(camera("common"))
    x.SetTranslate(Gf.Vec3d(1, 2, 3))
    x.SetRotate(Gf.Vec3f(5, 170, 0))
    x.SetScale(Gf.Vec3f(2, 2, 2))
    x = UsdGeom.XformCommonAPI(camera("pivot"))
    x.SetTranslate(Gf.Vec3d(1, 2, 3))
    x.SetPivot(Gf.Vec3f(0, 4, 1))
    x.SetRotate(Gf.Vec3f(5, 30, 0))
    camera("matrix").AddTransformOp().Set(turn)
    x = camera("matrix_keys").AddTransformOp()
    x.Set(turn, 1)
    x.Set(Gf.Matrix4d(1), 10)
    x = UsdGeom.XformCommonAPI(camera("keys"))
    for t in (1, 10):
        x.SetTranslate(Gf.Vec3d(t, 0, 0), t)
        x.SetRotate(Gf.Vec3f(0, 175 + t, 0), time=t)
    x = camera("stack")
    x.AddTranslateOp(opSuffix="a").Set(Gf.Vec3d(1, 0, 0))
    x.AddRotateYOp().Set(30)
    x.AddTranslateOp(opSuffix="b").Set(Gf.Vec3d(0, 0, 5))
    x = camera("stack_keys")
    x.AddTranslateOp(opSuffix="a").Set(Gf.Vec3d(1, 0, 0))
    x.AddRotateYOp().Set(30, 1)
    x.GetOrderedXformOps()[1].Set(60, 10)
    x = camera("reset")
    x.AddTranslateOp().Set(Gf.Vec3d(1, 0, 0))
    x.SetResetXformStack(True)
    before = base.ExportToString()
    st.GetSessionLayer().subLayerPaths.append(top.identifier)
    st.SetEditTarget(st.GetEditTargetForLocalLayer(top))
    move = np.array(Gf.Matrix4d().SetRotate(Gf.Rotation(Gf.Vec3d(0, 1, 0.2), 25)) * Gf.Matrix4d().SetTranslate(Gf.Vec3d(0.5, -2, 4)))
    for name in ("bare", "common", "pivot", "matrix", "matrix_keys", "keys", "stack", "reset"):
        p = "/rig/" + name
        want, others = where(st, p, 1) @ move, where(st, p, 10)
        passes.set_camera_matrix(st, p, Gf.Matrix4d(want.tolist()), 1)
        off = np.abs(where(st, p, 1) - want).max()
        keyed = "keys" in name
        check(off < 1e-4 and np.allclose(where(st, p, 10), others if keyed else want, atol=1e-4),
              "%s: the camera is where the view was (%.0e off)%s" % (name, off, ", its other key stays" if keyed else ""))
    y = [UsdGeom.XformCommonAPI(st.GetPrimAtPath("/rig/keys")).GetXformVectors(t)[1][1] for t in (1, 10)]
    check(abs(y[0] - y[1]) < 180, "between two keys it doesn't spin round (%.0f to %.0f degrees)" % tuple(y))
    text = top.ExportToString()
    try:
        passes.set_camera_matrix(st, "/rig/stack_keys", Gf.Matrix4d(1), 1)
        refused = False
    except ValueError:
        refused = True
    check(refused and not passes.camera_movable(st, "/rig/stack_keys") and top.ExportToString() == text,
          "one animated in several steps is refused, and nothing is written")
    check(base.ExportToString() == before, "the shot itself is as it was")


def window_checks():
    from punk_manager import app, comp
    Q = app.QtCore
    CAM, TWO, RIG = "/World/Cam", "/World/Two", "/World/Rig"
    st = Usd.Stage.Open(shot)
    # Aimed at the rover: a drag goes round it, and both passes always have something in the picture.
    UsdGeom.Camera.Define(st, TWO).AddTransformOp().Set(Gf.Matrix4d().SetRotate(
        Gf.Rotation(Gf.Vec3d(1, 0, 0), -8)) * Gf.Matrix4d().SetTranslate(Gf.Vec3d(0, 3, 14)))
    rig = UsdGeom.Camera.Define(st, RIG)
    rig.AddTranslateOp(opSuffix="a").Set(Gf.Vec3d(0, 3, 14))
    rig.AddRotateYOp().Set(0, 1001)
    rig.GetOrderedXformOps()[1].Set(20, 1010)
    st.GetRootLayer().Save()
    lp = cfgmod.lighting_layer_path(cfg, shot)
    layer = passes.open_lighting_layer(st, lp)
    passes.define_pass(st, "back", ["/World/Set"])
    passes.define_pass(st, "front", ["/World/Chars"])
    layer.Save()
    q = app.QtWidgets.QApplication([])
    win = app.Window(cfg, shot, st, layer, lp, TWO, 1001.0, 320, a.device)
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
        if not spin(lambda: not win.dirty and not win._layer_dirty and not win._camera_save.isActive() and not win._frame_wanted
                    and all(r.msg and r.msg["converged"] and r.session.client and not r.session.pending and not r.held
                            and r.msg["editId"] >= r.session.edit for r in win.live_runs())):
            check(False, "the picture is finished in time")
        return np.array(comp.over(win._stack(0))[0])

    def apart(x, y):
        return float(np.abs(x - y).mean() / max(1e-9, y.mean()))

    def border():
        shown, im = win.canvas.grab().toImage(), win.canvas.image
        W, H = win.canvas.width(), win.canvas.height()
        c = shown.pixelColor(int((W - im.width() * min(W / im.width(), H / im.height())) / 2) + 1, H // 2)
        return c.name() if c.name() in (app.theme.MOVED, app.theme.UNLOCKED) else None

    def drag(button, dx):
        """A real mouse drag on the picture."""
        def mouse(kind, x, b, held):
            p = Q.QPointF(x, 200)
            q.sendEvent(win.canvas, app.QtGui.QMouseEvent(kind, p, Q.QPointF(win.canvas.mapToGlobal(p.toPoint())), b, held, Q.Qt.NoModifier))
        mouse(Q.QEvent.MouseButtonPress, 300, button, button)
        for i in range(1, 9):
            mouse(Q.QEvent.MouseMove, 300 + dx * i / 8, Q.Qt.NoButton, button)
            spin(lambda: False, 0.02)
        mouse(Q.QEvent.MouseButtonRelease, 300 + dx, button, Q.Qt.NoButton)

    def wheel(n):
        at = Q.QPointF(200, 200)
        for _ in range(n):
            q.sendEvent(win.canvas, app.QtGui.QWheelEvent(at, Q.QPointF(win.canvas.mapToGlobal(at.toPoint())), Q.QPoint(0, 0), Q.QPoint(0, 120),
                                                          Q.Qt.NoButton, Q.Qt.NoModifier, Q.Qt.NoScrollPhase, False))
    first, text, home = picture(), layer.ExportToString(), where(st, TWO, 1001)
    left = Q.Qt.LeftButton
    drag(left, 80)
    picture()
    check(layer.ExportToString() == text and border() == app.theme.MOVED, "closed, a drag moves the view and not the camera")
    win.padlock.click()
    check(apart(picture(), first) < 1e-3 and border() == app.theme.UNLOCKED and layer.ExportToString() == text,
          "opening it goes to the camera first, with a red border")
    drag(left, 80)
    seen = win.matrix.copy()
    moved = picture()
    check(np.allclose(where(st, TWO, 1001), seen, atol=1e-6) and not np.allclose(seen, home, atol=0.1) and apart(moved, first) > 0.01,
          "open, a drag moves the camera (picture %.0f%% different)" % (100 * apart(moved, first)))
    check(len(win._undo) == 1, "the drag is one undo")
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
        win.grab().save(os.path.join(a.shots, "camera_move.png"))
    wheel(4)
    dolly = picture()
    check(len(win._undo) == 2 and apart(dolly, moved) > 0.01, "a few turns of the wheel are one more")
    win.sync_sessions(restart=True)
    check(apart(picture(), dolly) < 1e-3, "a server started on it gives the same picture")
    win.undo()
    check(apart(picture(), moved) < 1e-3 and not win.view_moved(), "undo takes the wheel back")
    wheel(2)
    win.undo()
    check(apart(picture(), moved) < 1e-3, "also right after it, before it was written")
    wheel(2)
    seen = win.matrix.copy()
    win.padlock.click()
    check(not win.unlocked and np.allclose(where(st, TWO, 1001), seen, atol=1e-6), "closing it right after a move keeps the move")
    win.undo()
    win.undo()
    check(apart(picture(), first) < 1e-3 and np.allclose(where(st, TWO, 1001), home), "and the drag")
    win.undo(redo=True)
    check(apart(picture(), moved) < 1e-3, "redo")
    win.padlock.click()
    win.set_shot_camera(CAM)
    check(not win.unlocked and not win.padlock.isChecked() and win.padlock.isEnabled(), "another camera: closed again")
    later = where(st, CAM, 1100)
    win.padlock.click()
    drag(left, 60)
    picture()
    check(not np.allclose(where(st, CAM, 1001), later) and np.allclose(where(st, CAM, 1100)[3], later[3], atol=1e-4),
          "an animated camera gets a key, its last place stays")
    win.set_shot_camera(RIG)
    check(not win.padlock.isEnabled(), "one animated in several steps can't be opened")
    win.set_shot_camera(TWO)
    win.padlock.click()
    wheel(3)
    seen = win.matrix.copy()
    win.close()
    saved = Usd.Stage.Open(shot)
    saved.GetSessionLayer().subLayerPaths.append(lp)
    check(np.allclose(where(saved, TWO, 1001), seen, atol=1e-6), "a move just before closing is in the file")


if a.check != "window":
    stage_checks()
if a.check != "stage":
    window_checks()
print("%d failed" % len(fails) if fails else "all passed")
sys.exit(bool(fails))
