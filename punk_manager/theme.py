"""The main window's look and the small widgets it is made of (ARCHITECTURE.md 4.8).

The colours, sizes and layout follow EffectCraft's dark theme
(https://github.com/storytold/effectcraft, crates/ui-egui/src/theme.rs and
crates/color/src/lib.rs; MIT or Apache-2.0, see NOTICE).
"""
try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # an older USD build's Qt
    from PySide2 import QtCore, QtGui, QtWidgets

APP, HEADER, PANEL, WELL = "#121212", "#1f1f1f", "#232323", "#1b1b1b"
ROW, ROW_ALT, ROW_SELECTED = "#232323", "#272727", "#3a3a3a"
TEXT, TEXT_DIM, TEXT_FAINT, TEXT_ACTIVE = "#c8c8c8", "#9a9a9a", "#8c8c8c", "#e3e3e3"
ACCENT, ACCENT_HOVER, HOT = "#2d8ceb", "#4aa0f5", "#3d8ff5"
HOVER, PRESSED = "#303030", "#454545"
FIELD, BORDER, SEPARATOR = "#171717", "#3a3a3a", "#343434"
GREEN = "#3ca64c"
UNLOCKED = "#e5484d"        # the padlock and the border while the view moves the camera
MOVED = "#e8920d"           # the border while the view is not the camera's
PASS_LABEL = "#a89677"      # sandstone, as EffectCraft's compositions
LIGHT_LABELS = ("#677de0", "#b53838", "#4aa44c", "#e8920d", "#3da2a5", "#e4d84c", "#e5bcc9", "#a9a9ca",
                "#e7c19e", "#f46dd6", "#b3c7b3", "#7f452a")
ROW_H, GAP = 26, 4

STYLE = """
QMainWindow, QDialog { background: %(APP)s; }
QMainWindow::separator { background: %(APP)s; width: %(GAP)dpx; height: %(GAP)dpx; }
QMainWindow::separator:hover { background: %(ACCENT)s; }
QMenuBar { background: %(HEADER)s; color: %(TEXT)s; padding: 2px 4px; }
QMenuBar::item { background: transparent; padding: 4px 8px; border-radius: 3px; }
QMenuBar::item:selected { background: %(HOVER)s; }
QMenu { background: %(HEADER)s; color: %(TEXT)s; border: 1px solid %(BORDER)s; padding: 4px; }
QMenu::item { padding: 4px 24px 4px 24px; border-radius: 3px; }
QMenu::item:selected { background: %(ACCENT)s; color: white; }
QMenu::item:disabled { color: #666666; background: transparent; }
QMenu::separator { height: 1px; background: %(SEPARATOR)s; margin: 4px 6px; }
QStatusBar { background: %(APP)s; color: %(TEXT_DIM)s; }
QStatusBar::item { border: none; }
QStatusBar QLabel { color: %(TEXT_DIM)s; }
QToolTip { background: %(HEADER)s; color: %(TEXT)s; border: 1px solid %(BORDER)s; }
QFrame#panelHeader { background: %(PANEL)s; border-top-left-radius: 6px; border-top-right-radius: 6px; }
QFrame#panelBody { background: %(PANEL)s; border-bottom-left-radius: 6px; border-bottom-right-radius: 6px; }
QLabel#panelTitle { color: %(TEXT_ACTIVE)s; }
QLabel#section { color: %(TEXT_ACTIVE)s; font-weight: 600; }
QLabel#dim, QLabel#column { color: %(TEXT_DIM)s; }
QFrame#line { background: %(SEPARATOR)s; border: none; }
QComboBox { background: %(FIELD)s; color: %(TEXT)s; border: 1px solid %(BORDER)s; border-radius: 3px;
            padding: 2px 16px 2px 6px; }
QComboBox:hover { border-color: #555555; }
QComboBox::drop-down { border: none; width: 14px; }
QComboBox QAbstractItemView { background: %(HEADER)s; color: %(TEXT)s; border: 1px solid %(BORDER)s;
            selection-background-color: %(ACCENT)s; }
QPushButton, QToolButton { background: %(WELL)s; color: %(TEXT)s; border: 1px solid %(BORDER)s;
            border-radius: 3px; padding: 3px 8px; }
QPushButton:hover, QToolButton:hover { background: %(HOVER)s; }
QPushButton:pressed, QToolButton:pressed { background: %(PRESSED)s; }
QToolButton:checked { background: %(ACCENT)s; color: white; border-color: %(ACCENT)s; }
QPushButton:disabled, QToolButton:disabled { color: #666666; }
QToolButton#link { background: transparent; border: none; color: %(HOT)s; padding: 0px 2px; }
QToolButton#link:hover { color: %(ACCENT_HOVER)s; }
QToolButton#link:disabled { color: #555555; }
QToolButton::menu-indicator { image: none; }
QToolButton::menu-button { border: none; width: 14px; }
QScrollArea#plain, QWidget#plain { background: transparent; border: none; }
QCheckBox { color: %(TEXT)s; spacing: 6px; }
QTreeWidget { background: %(PANEL)s; alternate-background-color: %(ROW_ALT)s; color: %(TEXT)s; border: none; }
QTreeWidget::item { height: 22px; }
QTreeWidget::item:selected { background: %(ROW_SELECTED)s; color: %(TEXT_ACTIVE)s; }
QScrollArea, QWidget#rows { background: %(WELL)s; border: none; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar:horizontal { background: transparent; height: 10px; }
QScrollBar::handle { background: #555555; border-radius: 4px; margin: 1px; min-height: 24px; min-width: 24px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0px; height: 0px; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QSlider::groove:horizontal { background: %(BORDER)s; height: 3px; border-radius: 1px; }
QSlider::handle:horizontal { background: #d0d0d0; width: 10px; margin: -4px 0px; border-radius: 5px; }
QSlider::handle:horizontal:disabled { background: #555555; }
QDoubleSpinBox#hot { background: transparent; border: none; color: %(HOT)s; padding: 0px;
            selection-background-color: %(ACCENT)s; selection-color: white; }
QDoubleSpinBox#hot:hover { color: %(ACCENT_HOVER)s; }
QDoubleSpinBox#hot:focus { background: %(FIELD)s; color: %(TEXT_ACTIVE)s; }
""" % globals()


def apply(app):
    """Give the whole application this look."""
    app.setStyle("Fusion")
    p = QtGui.QPalette()
    for role, c in ((QtGui.QPalette.Window, PANEL), (QtGui.QPalette.WindowText, TEXT), (QtGui.QPalette.Base, FIELD),
                    (QtGui.QPalette.AlternateBase, ROW_ALT), (QtGui.QPalette.Text, TEXT),
                    (QtGui.QPalette.Button, HEADER), (QtGui.QPalette.ButtonText, TEXT),
                    (QtGui.QPalette.BrightText, "#ffffff"), (QtGui.QPalette.Highlight, ACCENT),
                    (QtGui.QPalette.HighlightedText, "#ffffff"), (QtGui.QPalette.ToolTipBase, HEADER),
                    (QtGui.QPalette.ToolTipText, TEXT), (QtGui.QPalette.Link, HOT),
                    (QtGui.QPalette.PlaceholderText, TEXT_FAINT)):
        p.setColor(role, QtGui.QColor(c))
    for role in (QtGui.QPalette.Text, QtGui.QPalette.ButtonText, QtGui.QPalette.WindowText):
        p.setColor(QtGui.QPalette.Disabled, role, QtGui.QColor("#666666"))
    app.setPalette(p)
    app.setStyleSheet(STYLE)


def _pos(e):
    return e.position() if hasattr(e, "position") else e.localPos()


def label(text="", name="dim"):
    w = QtWidgets.QLabel(text)
    w.setObjectName(name)
    return w


def line():
    w = QtWidgets.QFrame()
    w.setObjectName("line")
    w.setFixedHeight(1)
    return w


def header(title, *right):
    """A panel's title, and what stands at the right of it. The title is .title."""
    w = QtWidgets.QFrame()
    w.setObjectName("panelHeader")
    w.setFixedHeight(30)
    row = QtWidgets.QHBoxLayout(w)
    row.setContentsMargins(12, 2, 8, 2)
    w.title = label(title, "panelTitle")
    f = w.title.font()
    f.setUnderline(True)
    w.title.setFont(f)
    w.title.setMinimumHeight(26)    # with the margins, 30: a dock goes by the size hint
    row.addWidget(w.title)
    row.addStretch(1)
    for r in right:
        row.addWidget(r)
    return w


def body(layout):
    w = QtWidgets.QFrame()
    w.setObjectName("panelBody")
    w.setLayout(layout)
    return w


def dock(window, title, name, layout, area, *right):
    """A panel that can be moved, closed and opened again. Its header is .head."""
    d = QtWidgets.QDockWidget(title, window)
    d.setObjectName(name)
    d.head = header(title, *right)
    d.setTitleBarWidget(d.head)
    d.setWidget(body(layout))
    window.addDockWidget(area, d)
    return d


class Combo(QtWidgets.QComboBox):
    """A drop-down with its arrow drawn: a style sheet takes Qt's own away."""

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(TEXT_DIM))
        x, y = self.width() - 11, self.height() / 2 - 1.5
        p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x - 3.5, y), QtCore.QPointF(x + 3.5, y), QtCore.QPointF(x, y + 4)]))


class HotNumber(QtWidgets.QDoubleSpinBox):
    """A blue number: drag it sideways to change it (Shift: faster, Ctrl: finer), click it to type."""

    dragging = QtCore.Signal(bool)

    def __init__(self, low=-10.0, high=10.0, per_pixel=0.02, decimals=2, suffix="", ratio=False):
        super().__init__()
        self.setObjectName("hot")
        self.setRange(low, high)
        self.setDecimals(decimals)
        self.setSuffix(suffix)
        self.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
        self.setFrame(False)
        self.setKeyboardTracking(False)    # typed numbers count when they are finished
        self.setFocusPolicy(QtCore.Qt.ClickFocus)
        self.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)
        self.per_pixel = per_pixel
        self.ratio = ratio      # a drag multiplies: twice as much every 100 pixels
        self._from = None       # (x, value) where the mouse went down
        self._dragged = False
        edit = self.lineEdit()
        edit.setCursor(QtCore.Qt.SizeHorCursor)
        edit.setContextMenuPolicy(QtCore.Qt.NoContextMenu)
        edit.installEventFilter(self)
        f = edit.font()
        f.setUnderline(True)
        edit.setFont(f)
        self.editingFinished.connect(self.clearFocus)    # the window's keys work again

    def sizeHint(self):
        # Qt's own has room for the largest number, however unlikely that is.
        return QtCore.QSize(self.fontMetrics().horizontalAdvance("-000.000" + self.suffix()) + 6, super().sizeHint().height())

    def minimumSizeHint(self):
        return QtCore.QSize(40, super().minimumSizeHint().height())

    def eventFilter(self, obj, e):
        t = e.type()
        if self.hasFocus() or obj is not self.lineEdit():
            return super().eventFilter(obj, e)     # typing: an ordinary field
        if t == QtCore.QEvent.MouseButtonPress and e.button() == QtCore.Qt.LeftButton and self.isEnabled():
            self._from, self._dragged = (_pos(e).x(), self.value()), False
            return True
        if t == QtCore.QEvent.MouseMove and self._from:
            dx = _pos(e).x() - self._from[0]
            if self._dragged or abs(dx) >= 3:
                if not self._dragged:
                    self._dragged = True
                    self.dragging.emit(True)
                k = 10.0 if e.modifiers() & QtCore.Qt.ShiftModifier else 1.0
                k *= 0.1 if e.modifiers() & QtCore.Qt.ControlModifier else 1.0
                v = self._from[1]
                self.setValue(v * 2.0 ** (dx * k / 100.0) if self.ratio and v > 0 else v + dx * self.per_pixel * k)
            return True
        if t == QtCore.QEvent.MouseButtonRelease and self._from:
            self._from = None
            if self._dragged:
                self.dragging.emit(False)
            else:
                self.setFocus(QtCore.Qt.MouseFocusReason)
                self.selectAll()
            return True
        return super().eventFilter(obj, e)

    def keyPressEvent(self, e):
        if e.key() == QtCore.Qt.Key_Escape:     # leave it as it was
            self.lineEdit().setText(self.textFromValue(self.value()) + self.suffix())
            self.clearFocus()
            return
        super().keyPressEvent(e)

    def wheelEvent(self, e):
        e.ignore()      # the wheel scrolls the list


class Glyph(QtWidgets.QAbstractButton):
    """A small drawn switch: "eye", "solo", "twirl" or "lock" (checked: open)."""

    def __init__(self, kind, tip="", checked=False):
        super().__init__()
        self.kind = kind
        self.setCheckable(True)
        self.setChecked(checked)
        self.setToolTip(tip)
        self.setFixedSize(20, 20)
        self.setFocusPolicy(QtCore.Qt.NoFocus)

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        on, c = self.isChecked(), QtCore.QPointF(10, 10)
        ink = QtGui.QColor("#f0f0f0" if self.underMouse() else "#b4b4b4")
        if self.kind == "twirl":
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(ink)
            pts = [(6, 8), (14, 8), (10, 13)] if on else [(8, 6), (13, 10), (8, 14)]
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(*q) for q in pts]))
            return
        if self.kind == "lock":
            ink = QtGui.QColor(UNLOCKED) if on else ink if self.isEnabled() else QtGui.QColor("#5a5a5a")
            x = 4.0 if on else 0.0         # open: the shackle stands beside the body
            shackle = QtGui.QPainterPath(QtCore.QPointF(7 + x, 9.5))
            shackle.lineTo(7 + x, 6.5)
            shackle.arcTo(QtCore.QRectF(7 + x, 3.5, 6, 6), 180, -180)
            shackle.lineTo(13 + x, 7.5 if on else 9.5)
            p.setPen(QtGui.QPen(ink, 1.6))
            p.setBrush(QtCore.Qt.NoBrush)
            p.drawPath(shackle)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(ink)
            p.drawRoundedRect(QtCore.QRectF(4, 9.5, 11, 7.5), 1.5, 1.5)
            return
        p.setPen(QtGui.QPen(QtGui.QColor(BORDER), 1))
        p.setBrush(QtGui.QColor("#191919"))
        p.drawRoundedRect(QtCore.QRectF(1.5, 1.5, 17, 17), 3, 3)
        if not on:
            return
        if self.kind == "solo":
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor(ACCENT))
            p.drawEllipse(c, 4, 4)
            return
        path = QtGui.QPainterPath(QtCore.QPointF(4, 10))
        path.quadTo(10, 3.5, 16, 10)
        path.quadTo(10, 16.5, 4, 10)
        p.setPen(QtGui.QPen(ink, 1.2))
        p.setBrush(QtCore.Qt.NoBrush)
        p.drawPath(path)
        p.setBrush(ink)
        p.drawEllipse(c, 1.6, 1.6)


class StopsBar(QtWidgets.QWidget):
    """Exposure as a bar from the middle (0): drag it anywhere, double-click for 0."""

    valueChanged = QtCore.Signal(float)
    RANGE = 6.0

    def __init__(self, color):
        super().__init__()
        self.color, self._value, self._from = QtGui.QColor(color), 0.0, None
        self.setMinimumWidth(80)
        self.setCursor(QtCore.Qt.SizeHorCursor)
        self.setToolTip("Drag to change the exposure, double-click for 0")

    def value(self):
        return self._value

    def setValue(self, v):
        v = max(-10.0, min(10.0, float(v)))
        if v != self._value:
            self._value = v
            self.update()
            self.valueChanged.emit(v)

    def mousePressEvent(self, e):
        if e.button() == QtCore.Qt.LeftButton:
            self._from = (_pos(e).x(), self._value)
        else:
            super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._from:
            dx = (_pos(e).x() - self._from[0]) * (0.1 if e.modifiers() & QtCore.Qt.ControlModifier else 1.0)
            self.setValue(round(self._from[1] + 2 * self.RANGE * dx / max(1, self.width()), 2))

    def mouseReleaseEvent(self, _e):
        self._from = None

    def mouseDoubleClickEvent(self, _e):
        self._from = None
        self.setValue(0.0)

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        r = QtCore.QRectF(self.rect()).adjusted(2, 4, -2, -4)
        dark = QtGui.QColor(self.color)
        dark.setAlpha(70 if self.isEnabled() else 25)
        p.fillRect(r, dark)
        mid = r.center().x()
        x = mid + max(-1.0, min(1.0, self._value / self.RANGE)) * r.width() / 2
        fill = QtGui.QColor(self.color)
        fill.setAlpha(230 if self.isEnabled() else 70)
        p.fillRect(QtCore.QRectF(min(mid, x), r.top(), abs(x - mid), r.height()), fill)
        p.fillRect(QtCore.QRectF(mid - 0.5, r.top() - 2, 1, r.height() + 4), QtGui.QColor("#707070"))


class StopsRuler(QtWidgets.QWidget):
    """The scale over the bars."""

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        f = p.font()
        f.setPointSizeF(max(6.0, f.pointSizeF() * 0.85))
        p.setFont(f)
        w, h = self.width() - 4, self.height()
        for s in range(-6, 7):
            x = 2 + w * (s + 6) / 12.0
            p.setPen(QtGui.QColor("#707070"))
            p.drawLine(QtCore.QPointF(x, h - (6 if s % 2 == 0 else 3)), QtCore.QPointF(x, h))
            if s % 2 == 0 and abs(s) < 6:
                p.setPen(QtGui.QColor(TEXT_DIM))
                p.drawText(QtCore.QRectF(x - 20, 0, 40, h - 6), QtCore.Qt.AlignCenter, "%+d" % s if s else "0")


class FrameRuler(QtWidgets.QWidget):
    """The shot's frames and the one shown: click or drag to go to another."""

    picked = QtCore.Signal(float)
    dragging = QtCore.Signal(bool)

    def __init__(self, first, last, frame):
        super().__init__()
        self.first, self.last, self.frame = float(first), float(max(first, last)), float(frame)
        self._down = self._dragged = False
        self.setMinimumWidth(120)
        self.setFixedHeight(30)
        self.setEnabled(self.last > self.first)
        self.setToolTip("Drag to scrub. Left and Right: one frame, with Shift: ten, Home and End: first and last")

    def set_frame(self, frame):
        self.frame = float(frame)
        self.update()

    def _x(self, frame):
        return 8 + (self.width() - 16) * (frame - self.first) / max(1e-9, self.last - self.first)

    def frame_at(self, x):
        f = self.first + (x - 8) / max(1, self.width() - 16) * (self.last - self.first)
        return min(self.last, max(self.first, self.first + round(f - self.first)))

    def mousePressEvent(self, e):
        if e.button() == QtCore.Qt.LeftButton:
            self._down, self._dragged = True, False
            self.picked.emit(self.frame_at(_pos(e).x()))

    def mouseMoveEvent(self, e):
        if self._down:
            f = self.frame_at(_pos(e).x())
            if f != self.frame:
                if not self._dragged:
                    self._dragged = True
                    self.dragging.emit(True)
                self.picked.emit(f)

    def mouseReleaseEvent(self, e):
        if self._down and e.button() == QtCore.Qt.LeftButton:
            self._down = False
            if self._dragged:
                self.dragging.emit(False)

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QtGui.QColor(WELL))
        f = p.font()
        f.setPointSizeF(max(6.0, f.pointSizeF() * 0.85))
        p.setFont(f)
        per = (w - 16) / max(1.0, self.last - self.first)      # pixels per frame
        room = p.fontMetrics().horizontalAdvance("%d" % self.last) + 16
        step = next((s * 10 ** k for k in range(9) for s in (1, 2, 5) if s * 10 ** k * per >= room), 10 ** 9)
        small = next((s for s in (step // 10, step // 5, step // 2, step) if s >= 1 and s * per >= 4), step)
        n = -int(-self.first // small) * small if small else 0
        while self.last > self.first and n <= self.last:
            x, big = self._x(n), n % step == 0
            p.setPen(QtGui.QColor("#707070"))
            p.drawLine(QtCore.QPointF(x, h - (9 if big else 5)), QtCore.QPointF(x, h))
            if big:
                p.setPen(QtGui.QColor(TEXT_DIM))
                half = p.fontMetrics().horizontalAdvance("%d" % n) / 2.0 + 1
                mid = min(w - half, max(half, x))      # whole, also at the ends
                p.drawText(QtCore.QRectF(mid - 40, 1, 80, h - 11), QtCore.Qt.AlignCenter, "%d" % n)
            n += small
        x = self._x(min(self.last, max(self.first, self.frame)))
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(ACCENT if self.isEnabled() else "#555555"))
        p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(*q) for q in (
            (x - 5, 0), (x + 5, 0), (x + 5, 7), (x, 12), (x - 5, 7))]))
        p.drawRect(QtCore.QRectF(x - 0.75, 0, 1.5, h))


class Swatch(QtWidgets.QWidget):
    """The label colour of a row."""

    def __init__(self, color):
        super().__init__()
        self.color = QtGui.QColor(color)
        self.setFixedSize(14, 20)

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(self.color)
        p.drawRoundedRect(QtCore.QRectF(1, 4, 12, 12), 2, 2)
