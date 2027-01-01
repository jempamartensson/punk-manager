"""punk-manager view: a window on one render server (ARCHITECTURE.md 4.1).

A test client, not the app: it shows the server's color AOV from shared
memory, sends the lighting layer whenever its file changes (so a light can be
edited from the usdview panel, a text editor or a script), and tumbles the
camera with the mouse. It runs on a Session (session.py): when the server
ends, the last image stays and a new server takes over. The status line gives the time from the last edit to
the first image that includes it.

  left drag    orbit        middle drag   pan        wheel   dolly
  R            back to the camera prim's own transform
  F5           start a new server (after "render servers keep ending")
  + / -        display exposure (the view only)
"""
import math
import os
import time

import numpy as np

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # an older USD build's Qt
    from PySide2 import QtCore, QtGui, QtWidgets

from . import comp, display


def _rotation(axis, angle):
    """4x4 rotation about a unit axis, for row vectors (p' = p @ M)."""
    x, y, z = axis
    c, s = math.cos(angle), math.sin(angle)
    t = 1 - c
    return np.array([[t * x * x + c, t * x * y + s * z, t * x * z - s * y, 0],
                     [t * x * y - s * z, t * y * y + c, t * y * z + s * x, 0],
                     [t * x * z + s * y, t * y * z - s * x, t * z * z + c, 0],
                     [0, 0, 0, 1]], dtype=float)


def _translation(v):
    m = np.identity(4)
    m[3, :3] = v
    return m


class Canvas(QtWidgets.QWidget):
    """The image, scaled to fit, and the mouse."""

    dragged = QtCore.Signal(str, float, float)  # "orbit" | "pan" | "dolly", dx, dy
    drag_changed = QtCore.Signal(bool)
    back = "#181818"     # beside the picture

    def __init__(self):
        super().__init__()
        self.image = None
        self._last = None
        self._mode = None
        self.setMinimumSize(320, 200)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)

    def show_rgb8(self, rgb8):
        h, w, _ = rgb8.shape
        self._bytes = rgb8.tobytes()  # QImage doesn't copy: keep them
        self.image = QtGui.QImage(self._bytes, w, h, 3 * w, QtGui.QImage.Format_RGB888)
        self.update()

    def paintEvent(self, _event):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), QtGui.QColor(self.back))
        if self.image is None:
            p.setPen(QtGui.QColor(160, 160, 160))
            p.drawText(self.rect(), QtCore.Qt.AlignCenter, "waiting for the first image")
            return
        scale = min(self.width() / self.image.width(), self.height() / self.image.height())
        w, h = self.image.width() * scale, self.image.height() * scale
        target = QtCore.QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
        p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, self._mode is None)
        p.drawImage(target, self.image)

    def mousePressEvent(self, e):
        self._last = e.position() if hasattr(e, "position") else e.localPos()
        self._mode = {QtCore.Qt.LeftButton: "orbit", QtCore.Qt.MiddleButton: "pan",
                      QtCore.Qt.RightButton: "dolly"}.get(e.button())
        if self._mode:
            self.drag_changed.emit(True)

    def mouseMoveEvent(self, e):
        if not self._mode:
            return
        pos = e.position() if hasattr(e, "position") else e.localPos()
        self.dragged.emit(self._mode, pos.x() - self._last.x(), pos.y() - self._last.y())
        self._last = pos

    def mouseReleaseEvent(self, _e):
        if self._mode:
            self._mode = None
            self.drag_changed.emit(False)

    def wheelEvent(self, e):
        self.dragged.emit("dolly", 0.0, -e.angleDelta().y() / 4.0)


class Viewer(QtWidgets.QMainWindow):
    """A window on a Session. The session outlives its servers, so this does too."""

    def __init__(self, session, lighting_path=None, title=""):
        super().__init__()
        self.session, self.lighting_path = session, lighting_path
        self.exposure = 0.0
        self.look = display.Displays(session.cfg, comp.working_space(session.cfg)).look
        self._exact = QtCore.QTimer(self)     # the exact colours, once nothing moves
        self._exact.setSingleShot(True)
        self._exact.setInterval(150)
        self._exact.timeout.connect(lambda: self.refresh(exact=True))
        self.last_ms = None
        self.respawn_s = None
        self.setWindowTitle("Punk-Manager view: " + title)
        self.canvas = Canvas()
        self.setCentralWidget(self.canvas)
        self.status = QtWidgets.QLabel()
        self.statusBar().addWidget(self.status, 1)
        self.resize(960, 640)

        # Camera: set from the first server's hello (row vectors, as USD).
        self.home = self.matrix = None
        self.up = np.array([0, 1.0, 0])
        self.pivot_distance = None
        self.canvas.dragged.connect(self.on_drag)
        self.canvas.drag_changed.connect(self.on_drag_changed)

        self.notifier = None
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.pump)
        self.timer.start(16)
        self._layer_stamp = self._stamp()
        self.pump()

    # -- the session -----------------------------------------------------
    def pump(self, *_):
        self._watch_layer()
        newest = None
        for ev in self.session.poll():
            t = ev["type"]
            if t == "image":
                newest = ev
                if "askedMs" in ev:
                    self.last_ms = ev["askedMs"]
                if "respawnSeconds" in ev:
                    self.respawn_s = ev["respawnSeconds"]
            elif t == "status" and ev.get("state") == "error":
                self.statusBar().showMessage(ev.get("message", ""), 8000)
            elif t == "session":
                self._session_event(ev)
        if newest:
            self.refresh()
        self.update_status()

    def _session_event(self, ev):
        if self.notifier:
            self.notifier.setEnabled(False)
            self.notifier.deleteLater()
            self.notifier = None
        if ev["state"] == "running":
            # Messages wake the window at once; the timer is only the fallback.
            self.notifier = QtCore.QSocketNotifier(self.session.client.fileno(),
                                                   QtCore.QSocketNotifier.Read, self)
            self.notifier.activated.connect(self.pump)
            hello = self.session.hello
            if self.home is None:
                self.home = np.array(hello["cameraMatrix"], dtype=float).reshape(4, 4)
                self.matrix = self.home.copy()
                self.up = np.array([0, 0, 1.0] if hello.get("upAxis") == "Z" else [0, 1.0, 0])
                self.resize(min(1600, hello["width"]), min(1000, hello["height"]) + 24)
        elif ev["state"] == "failed":
            print(ev["message"])

    def refresh(self, exact=False):
        try:
            images, _ = self.session.read(("color",))
        except (RuntimeError, TimeoutError, ValueError):
            return
        self.canvas.show_rgb8(self.look.rgb8(images["color"][..., :3], self.exposure, exact))
        # Exact only when the render is done: it needs the same cores.
        if self.look.approximate and not exact and self.session.last_image["converged"]:
            self._exact.start()

    def update_status(self):
        s = self.session
        parts = []
        if s.state == "starting":
            parts.append("starting a render server" + (" again; this is the last image" if s.respawns else ""))
        elif s.state == "ended":
            parts.append("the server ended; this is its last image")
        elif s.state == "failed":
            parts.append("render servers keep ending: F5 tries again (see the terminal)")
        m = s.last_image
        if m and s.state == "running":
            parts.append("%dx%d" % (m["width"], m["height"]))
            parts.append("%d spp%s" % (m["spp"], ", done" if m["converged"] else ""))
        if self.last_ms is not None:
            parts.append("edit to first image %.0f ms" % self.last_ms)
        if s.respawns and self.respawn_s is not None:
            parts.append("server replaced %d time%s, last in %.1f s" % (
                s.respawns, "" if s.respawns == 1 else "s", self.respawn_s))
        if self.exposure:
            parts.append("view exposure %+.1f" % self.exposure)
        text = "   ".join(parts)
        if text != self.status.text():
            self.status.setText(text)

    # -- edits -----------------------------------------------------------
    def _stamp(self):
        try:
            st = os.stat(self.lighting_path)
            return (st.st_mtime_ns, st.st_size)
        except (OSError, TypeError):
            return None

    def _watch_layer(self):
        stamp = self._stamp()
        if stamp and stamp != self._layer_stamp:
            self._layer_stamp = stamp
            try:
                with open(self.lighting_path) as fh:
                    text = fh.read()
            except OSError:
                text = ""
            if text.strip():  # a save in progress can leave it empty for a moment
                self.session.set_layer(text)

    def _pivot(self):
        """A point in front of the camera to turn about: what the middle of
        the image shows, from the depth AOV, else 10 units away."""
        if self.pivot_distance is None:
            d = 10.0
            try:
                depth = self.session.read(("depth",))[0]["depth"][..., 0]
                h, w = depth.shape
                mid = depth[h // 2 - 2:h // 2 + 3, w // 2 - 2:w // 2 + 3]
                mid = mid[np.isfinite(mid) & (mid > 0)]
                if mid.size:
                    d = float(np.median(mid))
            except Exception:
                pass
            self.pivot_distance = d
        return self.matrix[3, :3] - self.matrix[2, :3] * self.pivot_distance

    def on_drag(self, mode, dx, dy):
        if self.matrix is None:
            return
        if mode == "orbit":
            pivot = self._pivot()
            turn = _rotation(self.up, -dx * 0.005)
            self.matrix = self.matrix @ _translation(-pivot) @ turn @ _translation(pivot)
            right = self.matrix[0, :3] / np.linalg.norm(self.matrix[0, :3])
            tilt = _rotation(right, -dy * 0.005)
            self.matrix = self.matrix @ _translation(-pivot) @ tilt @ _translation(pivot)
        elif mode == "pan":
            d = self.pivot_distance or 10.0
            self.matrix[3, :3] += (-dx * self.matrix[0, :3] + dy * self.matrix[1, :3]) * d * 0.0015
        elif mode == "dolly":
            d = self.pivot_distance or 10.0
            step = dy * d * 0.004
            self.matrix[3, :3] += self.matrix[2, :3] * step
            self.pivot_distance = max(1e-3, d + step)
        self.session.set_camera(matrix=[float(v) for v in self.matrix.reshape(16)])

    def on_drag_changed(self, dragging):
        if self.matrix is None:
            return
        if dragging:
            self._pivot()
        self.session.set_drag(dragging)

    def keyPressEvent(self, e):
        if e.key() == QtCore.Qt.Key_R and self.home is not None:
            self.matrix = self.home.copy()
            self.pivot_distance = None
            self.session.set_camera(matrix=None)
        elif e.key() == QtCore.Qt.Key_F5:
            self.session.restart()
        elif e.key() in (QtCore.Qt.Key_Plus, QtCore.Qt.Key_Equal, QtCore.Qt.Key_Minus):
            self.exposure += -0.5 if e.key() == QtCore.Qt.Key_Minus else 0.5
            self.refresh()
        else:
            super().keyPressEvent(e)

    def closeEvent(self, e):
        self.timer.stop()
        self._exact.stop()
        if self.notifier:
            self.notifier.setEnabled(False)
        self.session.close()
        super().closeEvent(e)


def run(session, lighting_path=None, title=""):
    import signal
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    win = Viewer(session, lighting_path, title)
    # Ctrl-C and the panel's Live toggle (SIGTERM) close the window properly,
    # so the session stops its server.
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: win.close())
    win.show()
    rc = app.exec() if hasattr(app, "exec") else app.exec_()
    session.close()
    return rc
