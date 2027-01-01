"""The main window's look and the small widgets it is made of (ARCHITECTURE.md 4.13).

The look is Punk UI, the shared design of Jens's apps. Its colours, sizes and
icons are in design/, a copy made by tools/sync_design.py: change them there.
"""
import json
import os
import re

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # an older USD build's Qt
    from PySide2 import QtCore, QtGui, QtWidgets

Qt = QtCore.Qt
DESIGN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "design")
with open(os.path.join(DESIGN, "tokens.json")) as _fh:
    _tokens = json.load(_fh)
C = {name: v[0] for name, v in _tokens["color"].items()}
SIZE = {name: int(v[0][:-2]) for name, v in _tokens["size"].items()}
FONT = {name[5:]: int(v[0][:-2]) for name, v in _tokens["font"].items() if name.startswith("size-")}
TIME = {name: int(v[0][:-2]) for name, v in _tokens["time"].items()}
FAMILIES = [_tokens["font"]["family"][0], "Helvetica", "Arial", "sans-serif"]
UNLOCKED, MOVED = C["alert"], C["moved"]    # the border round the picture
TRACK_PAD = 16      # beside the frames in the timeline
SCROLL_W = 10

STYLE = """
QMainWindow, QDialog, QWidget#chrome { background: @chrome; }
QMenu { background: @tooltip; color: @text; border: 1px solid @control-line; padding: 4px; }
QMenu::item { padding: 5px 24px 5px 24px; border-radius: 3px; }
QMenu::item:selected { background: @selected; color: @text-strong; }
QMenu::item:disabled { color: @handle-line; background: transparent; }
QMenu::separator { height: 1px; background: @selected; margin: 4px 6px; }
QToolTip { background: @tooltip; color: @text; border: 1px solid @control-line; }
QLabel { color: @text; background: transparent; }
QLabel#muted { color: @text-muted; }
QLabel#small { color: @text-muted; font-size: 12px; }
QLabel#name { font-weight: 500; }
QLabel#section { font-weight: 600; }
QLabel#title { font-size: 17px; font-weight: 700; font-style: italic; }
QFrame#line { background: @line; border: none; }
QFrame#tip { background: @tooltip; border: 1px solid @control-line; border-radius: 4px; }
QLabel#tipText { font-size: 13px; }
QLabel#notice { background: @tooltip; border: 1px solid @control-line; border-radius: 4px; padding: 6px 10px; font-size: 13px; }
QPushButton { border-radius: 4px; }
QPushButton#primary { height: 28px; padding: 0 13px; border: 1px solid @edge; color: @primary-text; font-weight: 500;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 @primary-light, stop:0.035 @primary-light,
                                stop:0.04 @primary, stop:1 @primary); }
QPushButton#secondary { height: 26px; padding: 0 10px; border: none; background: @selected; color: @text; font-size: 13px; }
QPushButton#secondary:checked { color: @text-strong; }
QPushButton#secondary:disabled { color: @handle-line; background: @row-nested; }
QPushButton#switch { height: 28px; padding: 0 16px; border: none; background: transparent; color: @text-muted; font-weight: 500; }
QPushButton#switch:checked { background: @selected; color: @text-strong; }
QPushButton#primary:focus, QPushButton#secondary:focus, QPushButton#switch:focus { border: 2px solid @icon-line; }
QFrame#switches { background: @field; border-radius: 5px; }
QLineEdit#field { height: 26px; padding: 0 9px; border: 1px solid @edge; border-radius: 4px; background: @field;
    color: @text; font-size: 13px; selection-background-color: @selected; }
QLineEdit#field:focus { border: 2px solid @icon-line; padding: 0 8px; height: 24px; }
QScrollArea, QWidget#plain { background: transparent; border: none; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar:horizontal { background: transparent; height: 10px; }
QScrollBar::handle { background: @handle-line; border-radius: 3px; margin: 2px; min-height: 24px; min-width: 24px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0px; height: 0px; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QSplitter::handle { background: @chrome; border-top: 1px solid @edge; }
QComboBox QAbstractItemView { background: @tooltip; color: @text; border: 1px solid @control-line;
    selection-background-color: @selected; selection-color: @text-strong; outline: none; }
QDoubleSpinBox#number { background: transparent; border: none; color: @text; padding: 0px;
    selection-background-color: @selected; selection-color: @text-strong; }
QDoubleSpinBox#number:focus { background: @field; }
QDoubleSpinBox#number:disabled { color: @handle-line; }
"""


def _style():
    return re.sub(r"@([a-z-]+[a-z])", lambda m: C[m.group(1)], STYLE)


def color(name):
    return QtGui.QColor(C[name])


def font(size="body", weight=400, italic=False):
    f = QtGui.QFont()
    if hasattr(f, "setFamilies"):
        f.setFamilies(FAMILIES)
    else:
        f.setFamily(FAMILIES[0])
    f.setPixelSize(FONT[size])      # not points: sizes would change with the screen
    f.setWeight(QtGui.QFont.Weight(weight) if weight in (400, 500, 600, 700) else QtGui.QFont.Normal)
    f.setItalic(italic)
    return f


def apply(app):
    """Give the whole application this look."""
    app.setStyle("Fusion")
    p = QtGui.QPalette()
    for role, c in ((QtGui.QPalette.Window, "chrome"), (QtGui.QPalette.WindowText, "text"), (QtGui.QPalette.Base, "field"),
                    (QtGui.QPalette.AlternateBase, "row-nested"), (QtGui.QPalette.Text, "text"),
                    (QtGui.QPalette.Button, "selected"), (QtGui.QPalette.ButtonText, "text"),
                    (QtGui.QPalette.BrightText, "text-strong"), (QtGui.QPalette.Highlight, "selected"),
                    (QtGui.QPalette.HighlightedText, "text-strong"), (QtGui.QPalette.ToolTipBase, "tooltip"),
                    (QtGui.QPalette.ToolTipText, "text"), (QtGui.QPalette.Link, "text"),
                    (QtGui.QPalette.PlaceholderText, "text-hint")):
        p.setColor(role, color(c))
    for role in (QtGui.QPalette.Text, QtGui.QPalette.ButtonText, QtGui.QPalette.WindowText):
        p.setColor(QtGui.QPalette.Disabled, role, color("handle-line"))
    app.setPalette(p)
    app.setFont(font())
    app.setStyleSheet(_style())


# --- icons --------------------------------------------------------------------

_icons = {}


def icon(name):
    """(QIcon, width, height) of an icon of the design, such as "ui/lock"."""
    if name not in _icons:
        path = os.path.join(DESIGN, "icons", name + ".svg")
        with open(path) as fh:
            w, h = re.search(r'width="(\d+)" height="(\d+)"', fh.read(400)).groups()
        _icons[name] = (QtGui.QIcon(path), int(w), int(h))
    return _icons[name]


def draw_icon(p, name, rect, opacity=1.0):
    """The icon at its own size, in the middle of the rectangle."""
    ic, w, h = icon(name)
    p.setOpacity(opacity)
    ic.paint(p, rect.x() + (rect.width() - w) // 2, rect.y() + (rect.height() - h) // 2, w, h)
    p.setOpacity(1.0)


def draw_focus(p, w):
    if w.hasFocus():
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setPen(QtGui.QPen(color("icon-line"), 2))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QtCore.QRectF(w.rect()).adjusted(1, 1, -1, -1), 4, 4)


# --- hover descriptions -------------------------------------------------------

class _Tips(QtCore.QObject):
    """Shows the description of what the pointer rests on, or Tab went to. It is
    a child of the window, so that it never leaves it."""

    def __init__(self):
        super().__init__()
        self.widget = self.box = None
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.show)

    def eventFilter(self, w, e):
        t = e.type()
        if t == QtCore.QEvent.Enter or (t == QtCore.QEvent.FocusIn and
                                        e.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason)):
            self.widget = w
            self.timer.start(TIME["tip-next"] if self.box else TIME["tip-delay"])
        elif t in (QtCore.QEvent.Leave, QtCore.QEvent.MouseButtonPress, QtCore.QEvent.FocusOut, QtCore.QEvent.Hide) \
                and w is self.widget:
            self.widget = None
            self.timer.stop()
            # A moment later, so that the next description opens at once.
            QtCore.QTimer.singleShot(TIME["tip-next"] // 2, lambda: self.widget is None and self.hide())
            if t != QtCore.QEvent.Leave:
                self.hide()
        return False

    def hide(self):
        if self.box:
            self.box.hide()
            self.box.deleteLater()
            self.box = None

    def show(self):
        w = self.widget
        self.hide()
        try:
            if w is None or not w.isVisible():
                return
            title, text, key = w.described
        except RuntimeError:      # the widget is gone
            self.widget = None
            return
        win = w.window()
        box = self.box = QtWidgets.QFrame(win)
        box.setObjectName("tip")
        box.setAttribute(Qt.WA_TransparentForMouseEvents)
        box.destroyed.connect(lambda *_: self.box is box and setattr(self, "box", None))
        col = QtWidgets.QVBoxLayout(box)
        col.setContentsMargins(12, 9, 12, 10)
        col.setSpacing(2)
        head = QtWidgets.QHBoxLayout()
        head.setSpacing(16)
        head.addWidget(label(title, "section"), 1)
        if key:
            head.addWidget(label(key, "muted"))
        col.addLayout(head)
        if text:
            body = label(text, "tipText")
            body.setWordWrap(True)
            body.setFixedWidth(min(254, max(box.fontMetrics().horizontalAdvance(s) for s in text.split("\n")) + 4))
            col.addWidget(body)
        shadow = QtWidgets.QGraphicsDropShadowEffect(box)
        shadow.setBlurRadius(12)
        shadow.setOffset(0, 4)
        shadow.setColor(QtGui.QColor(0, 0, 0, 102))
        box.setGraphicsEffect(shadow)
        box.adjustSize()
        # Beside the list it is in, so that it doesn't cover the next rows, else below.
        at, panel = QtCore.QRect(w.mapTo(win, QtCore.QPoint(0, 0)), w.size()), w
        while panel is not None and not hasattr(panel, "tips_beside"):
            panel = panel.parentWidget()
        if panel is not None:
            edge = QtCore.QRect(panel.mapTo(win, QtCore.QPoint(0, 0)), panel.size())
            x = edge.right() + 7 if panel.tips_beside == "right" else edge.left() - box.width() - 6
            y = at.top()
        else:
            x, y = at.left(), at.bottom() + 7
            if y + box.height() > win.height() - 6:
                y = at.top() - box.height() - 6
        box.move(max(6, min(x, win.width() - box.width() - 6)), max(6, min(y, win.height() - box.height() - 6)))
        box.show()
        box.raise_()


_tips = None


def describe(w, title, text="", key=""):
    """Give a widget its hover description: name, what it does, its shortcut. Returns the widget."""
    global _tips
    if _tips is None:
        _tips = _Tips()
    if not hasattr(w, "described"):
        w.installEventFilter(_tips)
    w.described = (title, text, key)
    w.setAccessibleName(title)
    w.setAccessibleDescription(text)
    return w


# --- small widgets --------------------------------------------------------------

def _pos(e):
    return e.position() if hasattr(e, "position") else e.localPos()


def label(text="", name="body"):
    w = QtWidgets.QLabel(text)
    w.setObjectName(name)
    return w


def line():
    w = QtWidgets.QFrame()
    w.setObjectName("line")
    w.setFixedHeight(1)
    return w


def button(text, kind="secondary", go=None):
    w = QtWidgets.QPushButton(text)
    w.setObjectName(kind)
    w.setFocusPolicy(Qt.TabFocus)
    w.setAutoDefault(False)
    if go:
        w.clicked.connect(lambda *_: go())
    return w


def field(placeholder, changed):
    w = QtWidgets.QLineEdit()
    w.setObjectName("field")
    w.setPlaceholderText(placeholder)
    w.setFixedHeight(SIZE["field"])
    w.setClearButtonEnabled(True)
    w.textChanged.connect(changed)
    return w


class Scroll(QtWidgets.QScrollArea):
    """A scroll area that leaves the keys to the window: the arrows are for the frames."""

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.NoFocus)
        self.viewport().setObjectName("plain")

    def keyPressEvent(self, e):
        e.ignore()


class Elided(QtWidgets.QWidget):
    """One line of text that gives way: cut with an ellipsis where there is no room."""

    def __init__(self, text="", size="small", ink="text-muted", align=Qt.AlignLeft):
        super().__init__()
        self._text, self._font, self.ink, self.align = text, font(size), ink, align
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)

    def text(self):
        return self._text

    def setText(self, text):
        if text != self._text:
            self._text = text
            self.update()

    def set_ink(self, ink):
        if ink != self.ink:
            self.ink = ink
            self.update()

    def sizeHint(self):
        return QtCore.QSize(20, QtGui.QFontMetrics(self._font).height())

    minimumSizeHint = sizeHint

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        p.setFont(self._font)
        p.setPen(color(self.ink))
        p.drawText(self.rect(), int(self.align | Qt.AlignVCenter),
                   p.fontMetrics().elidedText(self._text, Qt.ElideRight, self.width()))


class Picture(QtWidgets.QWidget):
    """An icon that only shows what something is."""

    def __init__(self, name, width=None):
        super().__init__()
        self.name = name
        w, h = icon(name)[1:] if name else (22, 23)
        self.setFixedSize(width or w, h)

    def set_icon(self, name):
        if name != self.name:
            self.name = name
            self.update()

    def paintEvent(self, _e):
        if self.name:
            draw_icon(QtGui.QPainter(self), self.name, self.rect(), 1.0 if self.isEnabled() else 0.4)


class IconButton(QtWidgets.QAbstractButton):
    """A control drawn as an icon. Two icons: off and on. plate: on is a lighter grey behind it."""

    def __init__(self, off, on=None, size=(20, 24), plate=False, checkable=True):
        super().__init__()
        self.off, self.on, self.plate = off, on or off, plate
        self.setCheckable(checkable)
        self.setFixedSize(*size)
        self.setFocusPolicy(Qt.TabFocus)

    def set_icons(self, off, on=None):
        if (off, on or off) != (self.off, self.on):
            self.off, self.on = off, on or off
            self.update()

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        if self.plate and self.isChecked():
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(color("selected"))
            p.drawRoundedRect(self.rect(), 4, 4)
        draw_icon(p, self.on if self.isChecked() else self.off, self.rect(), 1.0 if self.isEnabled() else 0.4)
        draw_focus(p, self)


def tick(on=False):
    w = IconButton("ui/tick-off", "ui/tick-on", (18, 24))
    w.setChecked(on)
    return w


def chevron(is_open=False):
    w = IconButton("ui/chevron-closed", "ui/chevron-open", (14, 24))
    w.setChecked(is_open)
    return w


def _menu_text(w, text, ink="text"):
    """Text with the chevron that marks a menu, for Combo and MenuButton."""
    p = QtGui.QPainter(w)
    p.setFont(w.font())
    p.setPen(color(ink if w.isEnabled() else "handle-line"))
    r = w.rect().adjusted(4, 0, -20, 0)
    p.drawText(r, int(Qt.AlignLeft | Qt.AlignVCenter), p.fontMetrics().elidedText(text, Qt.ElideRight, r.width()))
    draw_icon(p, "ui/chevron-open", QtCore.QRect(w.width() - 16, 0, 12, w.height()))
    draw_focus(p, w)


class Combo(QtWidgets.QComboBox):
    """A choice, shown as its text and a chevron."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(SIZE["button"])
        self.setFocusPolicy(Qt.TabFocus)

    def paintEvent(self, _e):
        _menu_text(self, self.currentText())

    def wheelEvent(self, e):
        e.ignore()


class MenuButton(QtWidgets.QToolButton):
    """Opens a menu. Its text can be longer than what fits."""

    def __init__(self, text="", ink="text", most=240):
        super().__init__()
        self.ink, self.most = ink, most
        self.setText(text)
        self.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.setFixedHeight(SIZE["button"])
        self.setFocusPolicy(Qt.TabFocus)

    def sizeHint(self):
        return QtCore.QSize(min(self.most, self.fontMetrics().horizontalAdvance(self.short()) + 26), SIZE["button"])

    minimumSizeHint = sizeHint

    def short(self):
        """Without what is in brackets at the end: the menu has the whole name."""
        return re.sub(r"\s*\([^)]*\)$", "", self.text())

    def paintEvent(self, _e):
        _menu_text(self, self.short(), self.ink)


class Number(QtWidgets.QDoubleSpinBox):
    """A value: drag it sideways to change it (Shift: faster, Ctrl: finer), click it to type.
    signed: + is written too, as exposures are."""

    dragging = QtCore.Signal(bool)

    def __init__(self, low=-10.0, high=10.0, per_pixel=0.02, decimals=2, suffix="", ratio=False, signed=False):
        super().__init__()
        self.signed = signed
        self.setObjectName("number")
        self.setLocale(QtCore.QLocale.c())      # textFromValue's point
        self.setRange(low, high)
        self.setDecimals(decimals)
        self.setSuffix(suffix)
        self.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
        self.setFrame(False)
        self.setKeyboardTracking(False)    # typed numbers count when they are finished
        self.setFocusPolicy(Qt.TabFocus)   # not by a click: Qt would focus it before the press gets to eventFilter
        self.per_pixel = per_pixel
        self.ratio = ratio      # a drag multiplies: twice as much every 100 pixels
        self._from = None       # (x, value) where the mouse went down
        self._dragged = False
        edit = self.lineEdit()
        edit.setCursor(Qt.SizeHorCursor)
        edit.setContextMenuPolicy(Qt.NoContextMenu)
        edit.installEventFilter(self)
        edit.setTextMargins(0, 0, -4, 0)    # Qt's own margin: the digits end where other values do
        self.editingFinished.connect(self.clearFocus)    # the window's keys work again
        self.valueChanged.connect(self._fit)
        self._fit()

    def _fit(self, *_):
        self.setFixedWidth(max(58, self.fontMetrics().horizontalAdvance(self.text()) + 8))

    def setSpecialValueText(self, text):
        super().setSpecialValueText(text)
        self._fit()

    def textFromValue(self, v):
        text = "%.*f" % (self.decimals(), abs(v))
        zero = not text.strip("0.")
        return ("" if zero else "\u2212" if v < 0 else "+" if self.signed else "") + text

    def valueFromText(self, text):
        if self.specialValueText() and text == self.specialValueText():
            return self.minimum()
        try:
            return float(text.replace(self.suffix(), "").replace("\u2212", "-").replace(",", ".").strip())
        except ValueError:
            return self.value()

    def validate(self, text, pos):
        t = text.replace(self.suffix(), "") if self.suffix() else text
        t = t.replace("\u2212", "-").replace(",", ".").strip()
        if self.specialValueText() and text == self.specialValueText():
            return QtGui.QValidator.Acceptable, text, pos
        if not re.fullmatch(r"[+-]?\d*\.?\d*", t):
            return QtGui.QValidator.Invalid, text, pos
        try:
            inside = self.minimum() <= float(t) <= self.maximum()
        except ValueError:
            inside = False
        return QtGui.QValidator.Acceptable if inside else QtGui.QValidator.Intermediate, text, pos

    def minimumSizeHint(self):
        return QtCore.QSize(40, super().minimumSizeHint().height())

    def eventFilter(self, obj, e):
        t = e.type()
        if self.hasFocus() or obj is not self.lineEdit():
            return super().eventFilter(obj, e)     # typing: an ordinary field
        if t == QtCore.QEvent.MouseButtonPress and e.button() == Qt.LeftButton and self.isEnabled():
            self._from, self._dragged = (_pos(e).x(), self.value()), False
            return True
        if t == QtCore.QEvent.MouseMove and self._from:
            dx = _pos(e).x() - self._from[0]
            if self._dragged or abs(dx) >= 3:
                if not self._dragged:
                    self._dragged = True
                    self.dragging.emit(True)
                k = 10.0 if e.modifiers() & Qt.ShiftModifier else 1.0
                k *= 0.1 if e.modifiers() & Qt.ControlModifier else 1.0
                v = self._from[1]
                self.setValue(v * 2.0 ** (dx * k / 100.0) if self.ratio and v > 0 else v + dx * self.per_pixel * k)
            return True
        if t == QtCore.QEvent.MouseButtonRelease and self._from:
            self._from = None
            if self._dragged:
                self.dragging.emit(False)
            else:
                self.setFocus(Qt.MouseFocusReason)
                self.selectAll()
            return True
        return super().eventFilter(obj, e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:     # leave it as it was
            self.lineEdit().setText(self.textFromValue(self.value()) + self.suffix())
            self.clearFocus()
            return
        super().keyPressEvent(e)

    def wheelEvent(self, e):
        e.ignore()      # the wheel scrolls the list


class Slider(QtWidgets.QWidget):
    """A sunken track with a gripped handle. Only the user's changes are signalled. One that
    goes both ways from 0 stops at 0 when it is dragged near; the arrow keys step past it."""

    valueChanged = QtCore.Signal(float)
    dragging = QtCore.Signal(bool)
    HANDLE = 12

    def __init__(self, low, high, default=None, step=None, grow=False, decimals=2):
        super().__init__()
        self.base, self.grow = (float(low), float(high)), grow    # grow: wider for a value outside
        self.low, self.high = self.base
        self.default, self.step, self.decimals = default, step, decimals
        self._value, self._grip, self._moved = max(self.low, min(0.0, self.high)), None, False
        self.setFixedHeight(24)
        self.setMinimumWidth(40)
        self.setFocusPolicy(Qt.TabFocus)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)

    def value(self):
        return self._value

    def setValue(self, v):
        v = float(v)
        if self.grow and self._grip is None:      # not under the mouse
            k = 1.0
            while v > self.base[1] * k or v < self.base[0] * k:
                k *= 10.0
            self.low, self.high = self.base[0] * k, self.base[1] * k
        if v != self._value:
            self._value = v
        self.update()

    def _room(self):
        return max(1.0, self.width() - self.HANDLE)

    def _x(self, v):
        """The left edge of the handle."""
        return self._room() * (max(self.low, min(self.high, v)) - self.low) / max(1e-9, self.high - self.low)

    def _go(self, v):
        v = round(max(self.low, min(self.high, v)), self.decimals)
        if v != self._value:
            self._value = v
            self.update()
            self.valueChanged.emit(v)

    def _drag(self, x):
        if not self._moved:
            self._moved = True
            self.dragging.emit(True)
        v = self.low + (x - self._grip) / self._room() * (self.high - self.low)
        if self.low < 0 < self.high and abs(self._x(v) - self._x(0.0)) < 5:
            v = 0.0
        self._go(v)

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return super().mousePressEvent(e)
        x, at = _pos(e).x(), self._x(self._value)
        self._moved = False
        if at <= x <= at + self.HANDLE:
            self._grip = x - at
        else:
            self._grip = self.HANDLE / 2.0
            self._drag(x)

    def mouseMoveEvent(self, e):
        if self._grip is not None and (self._moved or abs(_pos(e).x() - self._grip - self._x(self._value)) >= 2):
            self._drag(_pos(e).x())

    def mouseReleaseEvent(self, e):
        if self._grip is not None and e.button() == Qt.LeftButton:
            self._grip = None
            if self._moved:
                self.dragging.emit(False)

    def mouseDoubleClickEvent(self, _e):
        if self.default is not None:
            self._go(self.default)

    def keyPressEvent(self, e):
        n = {Qt.Key_Left: -1, Qt.Key_Down: -1, Qt.Key_Right: 1, Qt.Key_Up: 1}.get(e.key())
        if n is None:
            return super().keyPressEvent(e)
        n *= 10 if e.modifiers() & Qt.ShiftModifier else 1
        self._go(self._value + n * (self.step or (self.high - self.low) / 100.0))

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setOpacity(1.0 if self.isEnabled() else 0.4)
        mid = self.height() / 2.0
        p.setPen(QtGui.QPen(color("edge"), 1))
        p.setBrush(color("well"))
        p.drawRoundedRect(QtCore.QRectF(0.5, mid - 2.5, self.width() - 1, 5), 3, 3)
        draw_handle(p, self._x(self._value), mid - 9, self.HANDLE, 18)
        p.setOpacity(1.0)
        draw_focus(p, self)


def draw_handle(p, x, y, w, h, grip=True):
    x = round(x)
    p.setPen(QtGui.QPen(color("handle-edge"), 1))
    p.setBrush(color("handle"))
    p.drawRoundedRect(QtCore.QRectF(x + 0.5, y + 0.5, w - 1, h - 1), 3, 3)
    p.fillRect(QtCore.QRectF(x + 2, y + 1, w - 4, 1), color("handle-light"))
    if grip:
        p.fillRect(QtCore.QRectF(x + w / 2.0 - 0.5, y + h / 2.0 - 4.5, 1, 9), color("handle-line"))


class FrameSlider(Slider):
    """The shot's frames, under the picture while the timeline is closed."""

    def __init__(self, first, last, frame):
        super().__init__(first, max(first + 1, last), decimals=0)
        self.setEnabled(last > first)
        self.setValue(frame)

    def keyPressEvent(self, e):
        QtWidgets.QWidget.keyPressEvent(self, e)      # Left and Right are the window's: one frame


class Swatch(QtWidgets.QAbstractButton):
    """A colour, to click on."""

    def __init__(self):
        super().__init__()
        self._color = QtGui.QColor("#ffffff")
        self.setFixedHeight(22)
        self.setFocusPolicy(Qt.TabFocus)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)

    def set_color(self, rgb):
        """rgb: as shown on screen, 0 to 1."""
        self._color = QtGui.QColor.fromRgbF(*[max(0.0, min(1.0, v)) for v in rgb])
        self.update()

    def name(self):
        return self._color.name()

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setOpacity(1.0 if self.isEnabled() else 0.4)
        p.setPen(QtGui.QPen(color("edge"), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 3, 3)
        p.fillRect(self.rect().adjusted(3, 5, -3, -5), self._color)
        p.setOpacity(1.0)
        draw_focus(p, self)


# --- time ---------------------------------------------------------------------

class Span(QtCore.QObject):
    """The shot's frames and the one shown, for everything that draws them."""

    changed = QtCore.Signal()

    def __init__(self, first, last, frame):
        super().__init__()
        self.first, self.last, self.frame = float(first), float(max(first, last)), float(frame)

    def set_frame(self, frame):
        self.frame = float(frame)
        self.changed.emit()

    def x(self, frame, width):
        return TRACK_PAD + (width - 2 * TRACK_PAD) * (frame - self.first) / max(1e-9, self.last - self.first)

    def at(self, x, width):
        f = self.first + (x - TRACK_PAD) / max(1, width - 2 * TRACK_PAD) * (self.last - self.first)
        return min(self.last, max(self.first, self.first + round(f - self.first)))

    def draw_playhead(self, p, w, top=0):
        if self.first <= self.frame <= self.last:
            p.fillRect(QtCore.QRectF(round(self.x(self.frame, w.width())), top, 1, w.height() - top), color("marker"))


class FrameRuler(QtWidgets.QWidget):
    """The frame numbers over the timeline: click or drag to go to a frame."""

    picked = QtCore.Signal(float)
    dragging = QtCore.Signal(bool)

    def __init__(self, span):
        super().__init__()
        self.span = span
        self._down = self._dragged = False
        self.setMinimumWidth(120)
        self.setFixedHeight(38)
        self.setEnabled(span.last > span.first)
        span.changed.connect(self.update)
        describe(self, "Frames", "Drag to go through the shot. Shift with the arrow keys steps ten, "
                 "Home and End go to the first and last.", "\u2190 \u2192")

    @property
    def frame(self):
        return self.span.frame

    def _x(self, frame):
        return self.span.x(frame, self.width())

    def frame_at(self, x):
        return self.span.at(x, self.width())

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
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
        if self._down and e.button() == Qt.LeftButton:
            self._down = False
            if self._dragged:
                self.dragging.emit(False)

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        w, h, s = self.width(), self.height(), self.span
        p.setFont(font("small"))
        fm = p.fontMetrics()
        room = fm.horizontalAdvance("%d" % s.last) + 24
        per = (w - 2 * TRACK_PAD) / max(1.0, s.last - s.first)      # pixels per frame
        step = next((n * 10 ** k for k in range(9) for n in (1, 2, 5) if n * 10 ** k * per >= max(room, 90)), 10 ** 9)
        marks = {s.first, s.last}
        n = -int(-s.first // step) * step
        while s.last > s.first and n <= s.last:
            if min(self._x(n) - self._x(s.first), self._x(s.last) - self._x(n)) >= room:
                marks.add(n)
            n += step
        for n in sorted(marks):
            x = round(self._x(n))
            p.fillRect(QtCore.QRectF(x, h - 8, 1, 8), color("control-line"))
            p.setPen(color("text-muted"))
            text = "%g" % n
            tw = fm.horizontalAdvance(text)
            left = x if n == s.first else x - tw if n == s.last else x - tw / 2.0
            p.drawText(QtCore.QPointF(left, 5 + fm.ascent()), text)
        if s.first <= s.frame <= s.last:
            x = round(self._x(s.frame))
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            draw_handle(p, x - 6, h - 14, 13, 12, grip=False)
            p.fillRect(QtCore.QRectF(x, h - 2, 1, 2), color("marker"))


class Track(QtWidgets.QWidget):
    """One line of the timeline: the layer's bar with its keys, or (nested) the keys of one setting."""

    picked = QtCore.Signal(float)

    def __init__(self, span, kind="bar"):
        super().__init__()
        self.span, self.kind, self.keys, self.selected = span, kind, (), False
        span.changed.connect(self.update)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)

    def set_keys(self, keys):
        if tuple(keys) != self.keys:
            self.keys = tuple(keys)
            self.update()

    def mousePressEvent(self, e):
        x = _pos(e).x()
        near = min(self.keys, key=lambda k: abs(self.span.x(k, self.width()) - x), default=None)
        if e.button() == Qt.LeftButton and near is not None and abs(self.span.x(near, self.width()) - x) <= 6:
            self.picked.emit(near)
        super().mousePressEvent(e)       # the row is selected too

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        w, mid, s = self.width(), self.height() / 2.0, self.span
        if self.kind == "bar":
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            p.setPen(QtGui.QPen(color("edge"), 1))
            p.setBrush(color("bar-selected" if self.selected else "bar"))
            p.drawRoundedRect(QtCore.QRectF(TRACK_PAD + 0.5, mid - 6.5, w - 2 * TRACK_PAD - 1, 13), 3, 3)
        elif self.kind == "keys":
            p.fillRect(QtCore.QRectF(TRACK_PAD, int(mid), w - 2 * TRACK_PAD, 1), color("control-line"))
        s.draw_playhead(p, self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setPen(QtGui.QPen(color("handle-edge"), 1))
        p.setBrush(color("handle-light"))
        drawn = None
        for k in self.keys:
            x = s.x(k, w) + 0.5
            if s.first <= k <= s.last and (drawn is None or x - drawn >= 5):     # baked keys: not one on the other
                p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x - 4, mid), QtCore.QPointF(x, mid - 4),
                                               QtCore.QPointF(x + 4, mid), QtCore.QPointF(x, mid + 4)]))
                drawn = x
