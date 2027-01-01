"""What draws time in the bottom panel (ARCHITECTURE.md 4.14): the zoom bar, the ruler, the
work area and the line of each row. The look and the functions follow EffectCraft's
timeline (https://github.com/storytold/effectcraft; MIT or Apache-2.0, see NOTICE).
"""
from . import theme
from .theme import QtCore, QtGui, QtWidgets, Qt, _pos

PAD = 8          # beside the frames
GRAB = 6         # how near the mouse takes hold of something


class Span(QtCore.QObject):
    """The shot's frames, the one shown, the part in view and the part that is played."""

    changed = QtCore.Signal()
    worked = QtCore.Signal()       # the work area was changed

    def __init__(self, first, last, frame):
        super().__init__()
        self.first, self.last, self.frame = float(first), float(max(first, last)), float(frame)
        self.end = max(self.last, self.first + 1.0)      # one frame has a width too
        self.v0, self.v1 = self.first, self.end
        self.work = (self.first, self.last)

    def set_frame(self, frame):
        self.frame = float(frame)
        if self.first <= self.frame <= self.last and not self.v0 <= self.frame <= self.v1:
            self.pan(self.frame - (self.v0 if self.frame < self.v0 else self.v1))
        self.changed.emit()

    def set_work(self, a, b):
        a, b = sorted((min(self.last, max(self.first, a)), min(self.last, max(self.first, b))))
        if (a, b) != self.work:
            self.work = (a, b)
            self.changed.emit()
            self.worked.emit()

    def set_view(self, a, b):
        least = min(5.0, self.end - self.first)
        a = max(self.first, min(a, self.end - least))
        self.v0, self.v1 = a, min(self.end, max(b, a + least))
        self.changed.emit()

    def pan(self, d):
        d = max(self.first - self.v0, min(self.end - self.v1, d))
        self.v0, self.v1 = self.v0 + d, self.v1 + d
        self.changed.emit()

    def zoom(self, k, around=None):
        """k over 1: closer, with this frame staying in its place."""
        f = self.frame if around is None else around
        f = min(self.v1, max(self.v0, f))
        w = min(self.end - self.first, max(5.0, (self.v1 - self.v0) / k))
        a = f - (f - self.v0) / max(1e-9, self.v1 - self.v0) * w
        a = max(self.first, min(self.end - w, a))
        self.set_view(a, a + w)

    def zoomed(self):
        """0: the whole shot, 1: as close as it goes."""
        import math
        whole = self.end - self.first
        return math.log(whole / (self.v1 - self.v0)) / math.log(whole / 5.0) if whole > 5.0 else 0.0

    def set_zoomed(self, z):
        whole = self.end - self.first
        if whole > 5.0:
            self.zoom((self.v1 - self.v0) / (whole * (5.0 / whole) ** z))

    def x(self, frame, width):
        return PAD + (width - 2 * PAD) * (frame - self.v0) / max(1e-9, self.v1 - self.v0)

    def at(self, x, width, whole=True):
        f = self.v0 + (x - PAD) / max(1, width - 2 * PAD) * (self.v1 - self.v0)
        return min(self.last, max(self.first, self.first + round(f - self.first))) if whole else f

    def wheel(self, e, w):
        """Ctrl zooms, Shift or a sideways wheel moves. False: it is for the list."""
        d = e.angleDelta()
        if e.modifiers() & Qt.ControlModifier:
            self.zoom(1.25 ** (d.y() / 120.0), self.at(_pos(e).x(), w.width(), False))
        elif e.modifiers() & Qt.ShiftModifier or abs(d.x()) > abs(d.y()):
            self.pan(-(d.x() or d.y()) / 1200.0 * (self.v1 - self.v0))
        else:
            e.ignore()
            return
        e.accept()

    def draw_playhead(self, p, w):
        x = round(self.x(self.frame, w.width()))
        if self.first <= self.frame <= self.last and 0 <= x <= w.width():
            p.fillRect(QtCore.QRectF(x, 0, 1, w.height()), theme.color("tl-accent"))


class RangeBar(QtWidgets.QWidget):
    """A range with two ends to drag and a middle to move: the zoom bar, or the work area."""

    def __init__(self, span, kind):
        super().__init__()
        self.span, self.kind, self._grip = span, kind, None
        self.setFixedHeight(12)
        self.setMouseTracking(True)
        span.changed.connect(self.update)
        if kind == "zoom":
            theme.describe(self, "Zoom", "Drag an end to zoom, the middle to move along. Double-click shows the whole shot.", "Ctrl wheel")
        else:
            theme.describe(self, "Work area", "The frames that are played. Drag its ends or its middle. Double-click for the whole shot.", "B N")

    def _map(self, frame):
        s, w = self.span, self.width()
        if self.kind == "zoom":      # always over the whole shot
            return PAD + (w - 2 * PAD) * (frame - s.first) / (s.end - s.first)
        return s.x(frame, w)

    def _range(self):
        return (self.span.v0, self.span.v1) if self.kind == "zoom" else self.span.work

    def _part(self, x):
        a, b = (self._map(v) for v in self._range())
        return "a" if abs(x - a) <= GRAB and abs(x - a) <= abs(x - b) else "b" if abs(x - b) <= GRAB else "ab" if a < x < b else None

    def mousePressEvent(self, e):
        part = self._part(_pos(e).x()) if e.button() == Qt.LeftButton else None
        self._grip = part and (part, _pos(e).x(), self._range())

    def mouseMoveEvent(self, e):
        x, s = _pos(e).x(), self.span
        if not self._grip:
            part = self._part(x)
            self.setCursor(Qt.SizeHorCursor if part in ("a", "b") else Qt.ArrowCursor)
            return
        part, x0, (a, b) = self._grip
        per = (s.end - s.first if self.kind == "zoom" else s.v1 - s.v0) / max(1, self.width() - 2 * PAD)
        d = (x - x0) * per
        if self.kind == "work":
            d = round(d)
        if part == "ab":
            d = max(s.first - a, min((s.end if self.kind == "zoom" else s.last) - b, d))
        na, nb = a + d if "a" in part else a, b + d if "b" in part else b
        if self.kind == "zoom":
            s.set_view(min(na, nb - 5.0) if part == "a" else na, nb)
        else:
            s.set_work(min(na, b) if part == "a" else na, max(nb, a) if part == "b" else nb)

    def mouseReleaseEvent(self, _e):
        self._grip = None

    def mouseDoubleClickEvent(self, _e):
        s = self.span
        s.set_view(s.first, s.end) if self.kind == "zoom" else s.set_work(s.first, s.last)

    def wheelEvent(self, e):
        self.span.wheel(e, self)

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), theme.color("chrome"))
        a, b = (self._map(v) for v in self._range())
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.color("control-line"))
        p.drawRoundedRect(QtCore.QRectF(a, 2, max(1, b - a), 8), 2, 2)
        p.setBrush(theme.color("tl-accent"))
        for x in (a - 2, b - 3):
            p.drawRoundedRect(QtCore.QRectF(x, 1, 5, 10), 2, 2)


class FrameRuler(QtWidgets.QWidget):
    """The frame numbers over the lines: click or drag to go to a frame."""

    picked = QtCore.Signal(float)
    dragging = QtCore.Signal(bool)

    def __init__(self, span):
        super().__init__()
        self.span = span
        self._down = self._dragged = False
        self.setMinimumWidth(120)
        self.setFixedHeight(30)
        self.setEnabled(span.last > span.first)
        span.changed.connect(self.update)
        theme.describe(self, "Frames", "Drag to go through the shot. Shift with the arrow keys steps ten, "
                       "Home and End go to the first and last.", "\u2190 \u2192")

    @property
    def frame(self):
        return self.span.frame

    def _x(self, frame):
        return self.span.x(frame, self.width())

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._down, self._dragged = True, False
            self.picked.emit(self.span.at(_pos(e).x(), self.width()))

    def mouseMoveEvent(self, e):
        if self._down:
            f = self.span.at(_pos(e).x(), self.width())
            if f != self.frame:
                if not self._dragged:
                    self._dragged = True
                    self.dragging.emit(True)
                self.picked.emit(f)

    def mouseReleaseEvent(self, e):
        if self._down and e.button() == Qt.LeftButton:
            self._down = False
            if self._dragged:
                self.dragging.emit(False)

    def wheelEvent(self, e):
        self.span.wheel(e, self)

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        w, h, s = self.width(), self.height(), self.span
        p.fillRect(self.rect(), theme.color("chrome"))
        p.setFont(theme.font("small"))
        fm = p.fontMetrics()
        per = (w - 2 * PAD) / (s.v1 - s.v0)      # pixels per frame
        room = fm.horizontalAdvance("%d" % s.last) + 16
        step = next((n * 10 ** k for k in range(9) for n in (1, 2, 5) if n * 10 ** k * per >= room), 10 ** 9)
        small = next((n for n in (step // 10, step // 5, step // 2, step) if n >= 1 and n * per >= 4), step)
        tick = theme.color("control-line")
        n = -int(-s.v0 // small) * small
        while s.last > s.first and n <= min(s.last, s.v1):
            x, big = round(self._x(n)), n % step == 0
            p.fillRect(QtCore.QRectF(x, h - (10 if big else 4), 1, 10 if big else 4), tick)
            if big and x + 3 + fm.horizontalAdvance("%d" % n) <= w:
                p.setPen(theme.color("text-muted"))
                p.drawText(QtCore.QPointF(x + 3, h - 12), "%d" % n)
            n += small
        x = self._x(s.frame)
        if s.first <= s.frame <= s.last and -6 <= x <= w + 6:
            x = round(x) + 0.5
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(theme.color("tl-accent"))
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(*q) for q in (
                (x - 6, 8), (x + 6, 8), (x + 6, 17), (x, 24), (x - 6, 17))]))
            p.drawRect(QtCore.QRectF(x - 0.5, 20, 1, h - 20))


def bar_color(label, selected, on=True):
    """EffectCraft's: the label colour mixed with grey. Little of it is left when the layer is off."""
    k, c, g = (0.8 if selected else 0.55) * (1.0 if on else 0.3), QtGui.QColor(label), 0x40
    return QtGui.QColor(*[int(k * v + (1 - k) * g) for v in (c.red(), c.green(), c.blue())])


class Track(QtWidgets.QWidget):
    """One row's line: a layer's bar (label: its colour), and the keys of what the row holds."""

    picked = QtCore.Signal(float)             # go to this frame
    trimmed = QtCore.Signal(object, object)   # the bar's first and last frame; None: the shot's
    moved = QtCore.Signal(float, float)       # the keys of a frame go to another

    def __init__(self, span, label=None, trims=False):
        super().__init__()
        self.span, self.label, self.trims = span, label, trims
        self.keys, self.bounds, self.selected = (), (None, None), False
        self.ground = "chrome"   # the colour behind it
        self.lit = lambda: True  # is the layer on?
        self._drag = None        # ("in" | "out", ) or ("key", its frame, where it is now)
        span.changed.connect(self.update)
        self.setMouseTracking(True)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)

    def set_keys(self, keys):
        if tuple(keys) != self.keys:
            self.keys = tuple(keys)
            self.update()

    def ends(self):
        a, b = self.bounds
        s = self.span
        return s.first if a is None else a, s.last if b is None else b

    def _hit(self, x):
        w, s = self.width(), self.span
        if self.trims:       # before the keys: one at the end of a bar can be dragged on its own line
            a, b = (s.x(f, w) for f in self.ends())
            if min(abs(x - a), abs(x - b)) <= GRAB:
                return ("in",) if abs(x - a) < abs(x - b) else ("out",)
        key = min(self.keys, key=lambda k: abs(s.x(k, w) - x), default=None)
        if key is not None and abs(s.x(key, w) - x) <= GRAB:
            return ("key", key, key)
        return None

    def mousePressEvent(self, e):
        self._drag = self._hit(_pos(e).x()) if e.button() == Qt.LeftButton else None
        super().mousePressEvent(e)       # the row is selected too

    def mouseMoveEvent(self, e):
        x, s = _pos(e).x(), self.span
        if not self._drag:
            hit = self._hit(x)
            self.setCursor(Qt.ArrowCursor if hit is None else Qt.PointingHandCursor if hit[0] == "key" else Qt.SizeHorCursor)
            return
        f = s.at(x, self.width())
        if self._drag[0] == "key":
            self._drag = ("key", self._drag[1], f if abs(x - s.x(self._drag[1], self.width())) > 3 else self._drag[1])
        else:
            a, b = self.ends()
            a, b = (min(f, b), b) if self._drag[0] == "in" else (a, max(f, a))
            self.bounds = (None if a <= s.first else a, None if b >= s.last else b)
        self.update()

    def mouseReleaseEvent(self, e):
        drag, self._drag = self._drag, None
        if not drag:
            return super().mouseReleaseEvent(e)
        if drag[0] != "key":
            self.trimmed.emit(*self.bounds)
        elif drag[1] == drag[2]:
            self.picked.emit(drag[1])
        else:
            self.moved.emit(drag[1], drag[2])
        self.update()

    def wheelEvent(self, e):
        self.span.wheel(e, self)

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        w, h, s = self.width(), self.height(), self.span
        p.fillRect(self.rect(), theme.color("selected" if self.selected and not self.label else self.ground))
        if self.label:
            a, b = (s.x(f, w) for f in self.ends())
            r = QtCore.QRectF(round(a), 2, max(2, round(b) - round(a) + 1), h - 5)
            p.fillRect(r, bar_color(self.label, self.selected, self.lit()))
            if self.selected:
                p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 90), 1))
                p.drawRect(r.adjusted(0.5, 0.5, -0.5, -0.5))
        p.fillRect(0, h - 1, w, 1, theme.color("line"))
        s.draw_playhead(p, self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setPen(QtGui.QPen(theme.color("handle-edge"), 1))
        drawn, mid = None, (h - 1) / 2.0
        for k in self.keys:
            held = bool(self._drag) and self._drag[0] == "key" and self._drag[1] == k
            x = s.x(self._drag[2] if held else k, w) + 0.5
            if -5 <= x <= w + 5 and (held or drawn is None or x - drawn >= 5):     # baked keys: not one on the other
                p.setBrush(theme.color("tl-value" if held else "handle-light"))
                p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x - 4.5, mid), QtCore.QPointF(x, mid - 4.5),
                                               QtCore.QPointF(x + 4.5, mid), QtCore.QPointF(x, mid + 4.5)]))
                drawn = x
