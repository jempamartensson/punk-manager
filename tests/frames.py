"""Going through the shot's frames.  python tests/frames.py [--device cpu|gpu] [--shots DIR]

Another frame is the picture a server started on it gives, no new server is started, the camera
prim is followed but a view moved away from it stays, passes at different frames are never
shown or saved together, scrubbing ends on the last frame at full size, and keys work.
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
tmp = tempfile.TemporaryDirectory(prefix="punk-frames-")
shot = testshot.make(tmp.name, 20, "frames_%d" % os.getpid())
cfg = cfgmod.load_config(shot, None)
usdenv.setup(cfg)
cfg["serve"] = {"settings": {"pbrt:pixelSamples": 16}}
from pxr import Gf, Usd, UsdGeom
from punk_manager import app, comp, exrmeta, passes
from PySide6 import QtTest

fails = []


def check(ok, text):
    print("%s  %s" % ("PASS" if ok else "FAIL", text), flush=True)
    if not ok:
        fails.append(text)


Q = app.QtCore
st = Usd.Stage.Open(shot)
# Something in the front pass moves too, not only the camera.
box = UsdGeom.Cube.Define(st, "/World/Chars/mover")
move = box.AddTranslateOp()
move.Set(Gf.Vec3d(-3, 3, 2), 1001)
move.Set(Gf.Vec3d(3, 3, 2), 1100)
st.GetRootLayer().Save()
lp = cfgmod.lighting_layer_path(cfg, shot)
layer = passes.open_lighting_layer(st, lp)
passes.define_pass(st, "back", ["/World/Set"])
passes.define_pass(st, "front", ["/World/Chars"])
layer.Save()
q = app.QtWidgets.QApplication([])


def window(frame):
    w = app.Window(cfg, shot, st, layer, lp, "/World/Cam", frame, 320, a.device)
    w.show()
    return w


def spin(win, until, t=40):
    end = time.time() + t
    while time.time() < end:
        q.processEvents()
        win.pump()
        if until():
            return True
        time.sleep(0.002)
    return False


def settled(win):
    return not win.dirty and not win._layer_dirty and not win._frame_wanted and not win._late() and all(
        r.msg and r.msg["converged"] and r.session.client and not r.session.pending
        and r.msg["editId"] >= r.session.edit for r in win.live_runs())


def picture(win):
    if not spin(win, lambda: settled(win)):
        check(False, "the picture is finished in time")
    return np.array(comp.over(win._stack(0))[0])


def apart(x, y):
    return float(np.abs(x - y).mean() / max(1e-9, y.mean())) if x.shape == y.shape else 9.0


win = window(1050.0)
there = picture(win)
win.close()
win = window(1001.0)
first = picture(win)
pids = [r.session.client.proc.pid if getattr(r.session.client, "proc", None) else id(r.session.client) for r in win.runs]
win.set_frame(1050)
check(win.save_comp() is None, "nothing is saved before the frame is there")
got = picture(win)
check(apart(got, first) > 0.02, "another frame is another picture (%.0f%% apart)" % (100 * apart(got, first)))
check(apart(got, there) < 1e-3, "and the one a server started on it gives (%.3f%% apart)" % (100 * apart(got, there)))
check(win.frame_spin.value() == 1050 and win.ruler.frame == 1050, "the number and the ruler show it")
path = win.save_comp()
check(path and path.endswith(".1050.exr") and exrmeta.read(path)["frame"] == 1050, "it is saved as frame 1050")

# passes never at different frames
real, drawn, mixed = win._draw, [], []


def draw(*args, **kw):
    drawn.append(win.frame)
    if len({win._behind(r, r.msg) for r in win.live_runs()}) > 1:
        mixed.append(win.frame)
    return real(*args, **kw)


win._draw = draw


def mouse(kind, frame, button, buttons):
    p = Q.QPointF(win.ruler._x(frame), 15)
    q.sendEvent(win.ruler, app.QtGui.QMouseEvent(kind, p, Q.QPointF(win.ruler.mapToGlobal(p)), button, buttons,
                                                 Q.Qt.NoModifier))


left, none = Q.Qt.LeftButton, Q.Qt.NoButton
win.set_workspace("Animate")      # the ruler is the timeline's
spin(win, lambda: False, 0.1)
mouse(Q.QEvent.MouseButtonPress, 1050, left, left)
for f in range(1048, 1000, -1):
    mouse(Q.QEvent.MouseMove, f, none, left)
    spin(win, lambda: False, 0.04)
seen = len(set(drawn))
mouse(Q.QEvent.MouseButtonRelease, 1001, left, none)
back = picture(win)
check(win.frame == 1001 and apart(back, first) < 1e-3, "a scrub ends on its last frame, full size")
check(seen >= 5, "%d of 48 frames were seen on the way" % seen)
check(not mixed, "never with passes at different frames (%d pictures)" % len(drawn))
check(pids == [r.session.client.proc.pid if getattr(r.session.client, "proc", None) else id(r.session.client)
               for r in win.runs], "no server was started for any of this")

# while one pass is late, the old picture stays whole and the comp works on it
late = win.live_runs()[0]
poll, late.session.poll = late.session.poll, lambda *_: []
old = first.copy()
win.set_frame(1050)
spin(win, lambda: win.live_runs()[1].held, 20)
group = win.groups[0][0]
win.rows[win.live_runs()[1].name, group].spin.setValue(1.0)
spin(win, lambda: not win.dirty, 5)
bright = np.array(comp.over(win._stack(0))[0])
win.rows[win.live_runs()[1].name, group].spin.setValue(0.0)
spin(win, lambda: not win.dirty, 5)
check(apart(np.array(comp.over(win._stack(0))[0]), old) < 1e-3 and apart(bright, old) > 0.02 and win.save_comp() is None,
      "while a pass is late the old frame stays, can be adjusted, and isn't saved as the new one")
late.session.poll = poll
check(apart(picture(win), there) < 1e-3, "and then both change")
win.set_frame(1001)
picture(win)

# keys
key = lambda k, m=Q.Qt.NoModifier: QtTest.QTest.keyClick(win, k, m)
key(Q.Qt.Key_Right)
key(Q.Qt.Key_Right, Q.Qt.ShiftModifier)
at = [win.frame]
for k in (Q.Qt.Key_End, Q.Qt.Key_Right, Q.Qt.Key_Left, Q.Qt.Key_Home, Q.Qt.Key_Left):
    key(k)
    at.append(win.frame)
check(at == [1012, 1100, 1100, 1099, 1001, 1001], "keys step, and stop at the ends: %s" % at)

# a view of one's own stays, R goes to the camera at the new frame
picture(win)
win.on_drag_changed(True)
win.on_drag("orbit", 60, 0)
win.on_drag_changed(False)
own = win.matrix.copy()
moved = picture(win)
win.set_frame(1050)
other = picture(win)
check(np.array_equal(win.matrix, own) and apart(other, there) > 0.02, "a view moved away from the camera stays")
win.reset_camera()
check(apart(picture(win), there) < 1e-3, "R goes to the camera at this frame")

# a server that dies comes back on the frame
r = win.live_runs()[0]
r.session.restart()
spin(win, lambda: False, 0.3)
check(apart(picture(win), there) < 1e-3, "a new server is on this frame too")
if a.shots:
    os.makedirs(a.shots, exist_ok=True)
    win.resize(1600, 960)
    spin(win, lambda: False, 0.3)
    win.grab().save(os.path.join(a.shots, "frames.png"))
win.close()
print("%d failed" % len(fails) if fails else "all passed")
sys.exit(bool(fails))
