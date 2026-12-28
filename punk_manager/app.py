"""punk-manager app: the main window, with the comp as its view (ARCHITECTURE.md 4.3).

The image in the middle is not a renderer's beauty. Each live pass has a
render server (a Session); its light-group AOVs are summed here, each with
the exposure and tint set in the Layers panel, and the passes are laid over
each other, front first. Changing a light's exposure in the panel changes the
picture at once, without a render; "To light" moves it onto the light.

  left drag    orbit        middle drag   pan        wheel   dolly
  R            back to the camera (an orange border: the view was moved away from it)
  F5           start new servers
  + / -        display exposure (the view only)
  1 .. 5       what the view shows (comp, unadjusted, beauty, the two differences)
  Ctrl+S       save the comp as an EXR
  D            denoise the picture
  Left, Right  one frame back or on (Shift: ten); Home, End: first, last
  Ctrl+Z       undo a change to a light (Ctrl+Shift+Z: redo)
  Ctrl+D       on film: develop a still (Esc: back to live)
"""
import os
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # an older USD build's Qt
    from PySide2 import QtCore, QtGui, QtWidgets

from pxr import Gf, Usd, UsdGeom

from . import comp, config as cfgmod, denoise, develop, display, film as filmmod, passes, parts, session, theme
from .view import Canvas, _rotation, _translation

VIEWS = ("Comp", "Unadjusted", "Beauty", "Beauty - unadjusted", "Comp - unadjusted")
NAME_WIDTH, SPIN_WIDTH, TINT_WIDTH, TO_LIGHT_WIDTH = 170, 52, 26, 56    # columns of the Layers panel


class PassRun:
    """One pass of the shot and, while it is live, its session and last images."""

    def __init__(self, pdef):
        self.name = pdef["name"]
        self.pdef = pdef
        self.session = None
        self.notifier = None
        self.structure = None    # what its server was started with (groups, domes hidden)
        self.images = None       # {"color": rgba, "groups": {group: rgb}}
        self.msg = None          # the image message the images belong to
        self.aov_specs = None    # what its server was asked for
        self.no_alpha = False    # it should lie over another pass but has no alpha
        self.film = None         # the film (its file) its server renders on
        self.held = None         # (images, msg, no_alpha) of a new frame, until every pass has it
        self.next = None         # (images, msg, no_alpha) on a new film, until every pass has them


class WipeCanvas(Canvas):
    """The image with a wipe line, and a border while the view isn't the camera's or moves it."""

    wipe = None   # 0..1 across the image, or None
    border = None  # its colour

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.image is None or (self.wipe is None and not self.border):
            return
        scale = min(self.width() / self.image.width(), self.height() / self.image.height())
        w, h = self.image.width() * scale, self.image.height() * scale
        p = QtGui.QPainter(self)
        if self.border:
            pen = QtGui.QPen(QtGui.QColor(self.border), 3)
            pen.setJoinStyle(QtCore.Qt.MiterJoin)
            p.setPen(pen)
            p.drawRect(QtCore.QRectF((self.width() - w) / 2 + 1.5, (self.height() - h) / 2 + 1.5, w - 3, h - 3))
        if self.wipe is None:
            return
        x = (self.width() - w) / 2 + self.wipe * w
        p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 160), 1))
        p.drawLine(QtCore.QPointF(x, (self.height() - h) / 2), QtCore.QPointF(x, (self.height() + h) / 2))


class Row(QtWidgets.QWidget):
    """One line of the Layers panel: switches, label colour, name, and what follows."""

    changed = QtCore.Signal()
    picked = QtCore.Signal(object)    # its key: the row was clicked

    def __init__(self, key, number, name, color, indent=0):
        super().__init__()
        self.key, self.odd, self.selected = key, bool(number % 2), False
        self.setFixedHeight(theme.ROW_H)
        self.box = QtWidgets.QHBoxLayout(self)
        self.box.setContentsMargins(8, 0, 8, 0)
        self.box.setSpacing(4)
        self.on = theme.Glyph("eye", "In the comp")
        self.solo = theme.Glyph("solo", "Solo: only what is soloed")
        self.arrow = theme.Glyph("twirl")
        self.name = theme.label(name, "rowName")
        self.name.setFixedWidth(NAME_WIDTH - indent)
        for w in (self.on, self.solo, theme.Swatch(color)):
            self.box.addWidget(w)
        self.box.addSpacing(indent)
        self.box.addWidget(self.arrow)
        self.box.addWidget(self.name)

    def select(self, on):
        self.selected = on
        self.update()

    def mousePressEvent(self, e):
        if e.button() == QtCore.Qt.LeftButton:
            self.picked.emit(self.key)

    def paintEvent(self, _e):
        QtGui.QPainter(self).fillRect(self.rect(), QtGui.QColor(
            theme.ROW_SELECTED if self.selected else theme.ROW_ALT if self.odd else theme.ROW))


class PassRow(Row):
    """One pass: live or not, solo, and how far its render is."""

    live = QtCore.Signal(str, bool)

    def __init__(self, run, state, number):
        super().__init__(("pass", run.name), number, run.name, theme.PASS_LABEL)
        self.state = state       # its {"on", "solo"} in the comp's state
        self.on.setChecked(state.get("on", True))
        self.on.setToolTip("Live and in the comp. Off: its render server is stopped.")
        self.solo.setChecked(bool(state.get("solo")))
        self.solo.setToolTip("Solo: only the soloed passes. The others stay live.")
        keep = self.arrow.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self.arrow.setSizePolicy(keep)
        self.arrow.hide()
        self.name.setToolTip(", ".join(run.pdef["prims"]) or "everything on the stage")
        self.info = theme.label()
        self.box.addWidget(self.info, 1)
        self.on.toggled.connect(lambda v: self.live.emit(run.name, v))
        self.solo.toggled.connect(self._solo)

    def _solo(self, v):
        self.state["solo"] = v
        self.changed.emit()


class LayerRow(Row):
    """One light group: split, on, solo, exposure, tint, to light. Or one part
    of a split group, which has no light to move its change to."""

    apply = QtCore.Signal(str)
    split = QtCore.Signal(str, bool)

    def __init__(self, layer, key, number, color):
        super().__init__(key, number, layer.name, color, 0 if layer.parts else 16)
        self.layer = layer
        self.arrow.setChecked(layer.split)
        self.arrow.setToolTip("Split into diffuse, specular, refraction, volume and what is seen directly.\n"
                              "Joined again, changes to the parts are kept but not used.")
        keep = self.arrow.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self.arrow.setSizePolicy(keep)
        self.arrow.setVisible(bool(layer.parts))
        self.name.setToolTip("\n".join(layer.lights) or "Light that belongs to no group")
        self.spin = theme.HotNumber()
        self.spin.setFixedWidth(SPIN_WIDTH)
        self.spin.setToolTip("Exposure added in the comp, in stops.\n"
                             "Drag sideways (Shift: faster, Ctrl: finer), or click to type.")
        self.tint = QtWidgets.QToolButton()
        self.tint.setFixedSize(TINT_WIDTH, 18)
        self.tint.setFocusPolicy(QtCore.Qt.NoFocus)
        self.to_light = QtWidgets.QToolButton()
        self.to_light.setObjectName("link")
        self.to_light.setText("To light")
        self.to_light.setFixedWidth(TO_LIGHT_WIDTH)
        self.to_light.setFocusPolicy(QtCore.Qt.NoFocus)
        self.to_light.setToolTip("Move this exposure and tint onto the light and render it")
        keep = self.to_light.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self.to_light.setSizePolicy(keep)
        self.to_light.setVisible(bool(layer.lights))
        self.slider = theme.StopsBar(color)
        for w in (self.spin, self.tint, self.to_light):
            self.box.addWidget(w)
        self.box.addWidget(self.slider, 1)
        self.film = False
        self.sync()
        self.on.toggled.connect(self._on)
        self.solo.toggled.connect(self._solo)
        self.slider.valueChanged.connect(self._stops)
        self.spin.valueChanged.connect(self._stops)
        self.tint.clicked.connect(self.pick_tint)
        self.to_light.clicked.connect(lambda: self.apply.emit(self.layer.name))
        self.arrow.clicked.connect(lambda on: self.split.emit(self.layer.name, on))

    def sync(self):
        l = self.layer
        for w, v in ((self.on, l.on), (self.solo, l.solo)):
            w.blockSignals(True)
            w.setChecked(v)
            w.blockSignals(False)
        for w in (self.slider, self.spin):
            w.blockSignals(True)
            w.setValue(l.stops)
            w.blockSignals(False)
        self.slider.setEnabled(l.on)
        self.tint.setStyleSheet(tint_style(l.tint))
        self.to_light.setEnabled(l.stops != 0.0 or tuple(l.tint) != (1.0, 1.0, 1.0))

    def set_film(self, on):
        """On film a tint is further from what the light would do."""
        self.film = on
        self.tint.setText("\u2248" if on else "")
        self.tint.setToolTip("Tint in the comp. On film this is only roughly what the light would do:\n"
                             "To light renders it, and the colour will shift a little." if on else "Tint in the comp")

    def _on(self, v):
        self.layer.on = v
        self.slider.setEnabled(v)
        self.changed.emit()

    def _solo(self, v):
        self.layer.solo = v
        self.changed.emit()

    def _stops(self, v):
        self.layer.stops = float(v)
        self.sync()
        self.changed.emit()

    def pick_tint(self, *_):
        t = self.layer.tint
        c = QtWidgets.QColorDialog.getColor(QtGui.QColor.fromRgbF(*[min(1.0, v) for v in t]), self, "Tint")
        if c.isValid():
            self.layer.tint = (c.redF(), c.greenF(), c.blueF())
            self.sync()
            self.changed.emit()

    def reset(self):
        self.layer.reset()
        self.sync()
        self.changed.emit()


def tint_style(tint):
    c = [max(0, min(255, int(255 * v / max(1.0, max(tint))))) for v in tint]
    ink = "black" if 0.3 * c[0] + 0.6 * c[1] + 0.1 * c[2] > 110 else "white"
    return "background: rgb(%d,%d,%d); color: %s; border: 1px solid #555; border-radius: 2px; padding: 0px;" % (*c, ink)


def _srgb(v, back=False):
    """Linear to sRGB for a colour on screen, or back."""
    if back:
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    return 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


class LightEditor(QtWidgets.QWidget):
    """The settings of a light itself (4.9). It shows what is on the stage and
    asks the window for changes; every change is rendered."""

    edit = QtCore.Signal(str, str, object)    # light, setting, value
    editing = QtCore.Signal(bool)             # one change in many steps begins, ends
    dragging = QtCore.Signal(bool)            # the same, while a number is dragged

    LABELS = {"exposure": "Exposure", "intensity": "Intensity", "color": "Colour", "temperature": "Temperature",
              "width": "Width", "height": "Height", "radius": "Radius", "length": "Length", "angle": "Angle",
              "normalize": "", "translate": "Position", "rotate": "Rotation"}
    TIPS = {"exposure": "The light's own exposure, in stops", "temperature": "Used when it is ticked, times the colour",
            "translate": "X, Y, Z, inside the light's parent", "rotate": "Degrees about X, Y, Z, inside the light's parent",
            "angle": "How wide the light is in the sky, in degrees: larger is softer"}

    def __init__(self):
        super().__init__()
        self.path = None
        self.values = {}
        N = theme.HotNumber
        self.numbers = {
            "exposure": [N(-30, 30, suffix=" stops")], "intensity": [N(0, 1e9, decimals=3, ratio=True)],
            "temperature": [N(1000, 10000, 20, 0, " K")], "angle": [N(0, 360, 0.05, 2, "\u00b0")],
            "translate": [N(-1e9, 1e9, 0.01, 3) for _ in range(3)],
            "rotate": [N(-36000, 36000, 0.5, 2) for _ in range(3)]}
        for name in ("width", "height", "radius", "length"):
            self.numbers[name] = [N(0, 1e9, decimals=3, ratio=True)]
        self.color = QtWidgets.QToolButton()
        self.color.setFixedSize(40, 18)
        self.color.setFocusPolicy(QtCore.Qt.NoFocus)
        self.color.clicked.connect(self._pick)
        self.checks = {"useTemperature": QtWidgets.QCheckBox(), "normalize": QtWidgets.QCheckBox("Normalize")}
        self.checks["useTemperature"].setToolTip("Use the colour temperature")
        self.checks["normalize"].setToolTip("Give the same light whatever its size")
        self.grid = QtWidgets.QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setColumnStretch(1, 1)
        self.title = theme.label("Light", "section")
        self.which = theme.Combo()
        self.which.setFocusPolicy(QtCore.Qt.NoFocus)
        self.which.setToolTip("The group has more than one light: the one to change")
        self.which.currentIndexChanged.connect(lambda i: self._show(self.which.itemData(i)))
        self.grid.addWidget(self.title, 0, 0, 1, 2)
        self.grid.addWidget(self.which, 1, 0, 1, 2)
        self.lines = {}
        for i, (name, text) in enumerate(self.LABELS.items()):
            holder = QtWidgets.QWidget()
            row = QtWidgets.QHBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(4)
            if name == "temperature":
                row.addWidget(self.checks["useTemperature"])
            for w in self.numbers.get(name) or [self.color if name == "color" else self.checks[name]]:
                row.addWidget(w, 1 if name in self.numbers else 0)
            if name not in self.numbers:
                row.addStretch(1)
            holder.setToolTip(self.TIPS.get(name, ""))
            head = theme.label(text)
            self.grid.addWidget(head, i + 2, 0)
            self.grid.addWidget(holder, i + 2, 1)
            self.lines[name] = (head, holder)
        for name, spins in self.numbers.items():
            for s in spins:
                s.valueChanged.connect(lambda _v, name=name: self._number(name))
                s.dragging.connect(self.editing)
                s.dragging.connect(self.dragging)
        for name, box in self.checks.items():
            box.setFocusPolicy(QtCore.Qt.NoFocus)
            box.toggled.connect(lambda v, name=name: self.edit.emit(self.path, name, v))

    def show_lights(self, paths):
        """The lights of a group; the one shown stays when it is among them."""
        keep = self.path if self.path in paths else (paths[0] if paths else None)
        self.which.blockSignals(True)
        self.which.clear()
        for p in paths:
            self.which.addItem(p.rsplit("/", 1)[-1], p)
        self.which.setCurrentIndex(self.which.findData(keep))
        self.which.blockSignals(False)
        self.which.setVisible(len(paths) > 1)
        self._show(keep)

    def _show(self, path):
        if path != self.path:
            self.values = {}
        self.path = path
        self.setVisible(path is not None)
        if path is not None:
            self.refresh(self.window())

    def refresh(self, win):
        """Show the light as it is on the window's stage."""
        if self.path is None or not isinstance(win, Window) or not win.stage.GetPrimAtPath(self.path):
            return
        v = self.values = passes.light_values(win.stage, self.path, win.frame, self.values.get("rotate"))
        self.title.setText("Light: " + v["type"])
        reach = win.light_reach(self.path) if "translate" in v else 5.0
        for name, (head, holder) in self.lines.items():
            shown = name in v and v[name] is not None
            head.setVisible(shown)
            holder.setVisible(shown)
            holder.setEnabled(name not in v["fixed"])
            keyed = name in v["animated"]
            head.setText(self.LABELS[name] + (" \u25c6" if keyed else ""))
            head.setToolTip("Animated in several steps: it can't be changed here" if name in v["fixed"] else
                            "Animated: a change sets a key at frame %g" % win.frame if keyed else "")
            if not shown or name not in self.numbers:
                continue
            for s, x in zip(self.numbers[name], v[name] if name in ("translate", "rotate") else (v[name],)):
                if name == "translate":
                    s.per_pixel = reach * 0.002
                if not s.hasFocus():      # not under what is being typed
                    s.blockSignals(True)
                    s.setValue(x)
                    s.blockSignals(False)
        for name, box in self.checks.items():
            box.blockSignals(True)
            box.setChecked(bool(v.get(name)))
            box.blockSignals(False)
        self.numbers["temperature"][0].setEnabled(bool(v.get("useTemperature")))
        c = v.get("color") or (1.0, 1.0, 1.0)
        self.color.setStyleSheet(tint_style([_srgb(max(0.0, x) / max(1e-6, *c)) for x in c]))

    def _number(self, name):
        if name in ("translate", "rotate"):
            # The others as they are on the stage: the numbers shown are rounded.
            now, value = self.values[name], []
            for s, x in zip(self.numbers[name], now):
                value.append(s.value() if abs(s.value() - x) > 0.51 * 10.0 ** -s.decimals() else x)
            value = tuple(value)
        else:
            value = self.numbers[name][0].value()
        self.edit.emit(self.path, name, value)

    def _pick(self, *_):
        """The colour, live while the dialog is open. A colour over 1 keeps its strength."""
        was, path = tuple(self.values["color"]), self.path
        k = max(1.0, *was)
        d = QtWidgets.QColorDialog(QtGui.QColor.fromRgbF(*[_srgb(max(0.0, v) / k) for v in was]), self)
        d.setWindowTitle("Colour of " + path.rsplit("/", 1)[-1])
        d.setOption(QtWidgets.QColorDialog.DontUseNativeDialog)
        d.currentColorChanged.connect(lambda c: self.edit.emit(
            path, "color", tuple(k * _srgb(v, True) for v in (c.redF(), c.greenF(), c.blueF()))))
        self.editing.emit(True)
        if not (d.exec() if hasattr(d, "exec") else d.exec_()):
            self.edit.emit(path, "color", was)
        self.editing.emit(False)
        d.deleteLater()


class CameraEditor(QtWidgets.QWidget):
    """Depth of field of the camera the shot is seen through (4.11)."""

    edit = QtCore.Signal(str, object)         # setting, value
    dragging = QtCore.Signal(bool)

    def __init__(self):
        super().__init__()
        self.values = {}
        self.title = theme.label("Camera", "section")
        self.dof = QtWidgets.QCheckBox()
        self.dof.setFocusPolicy(QtCore.Qt.NoFocus)
        self.dof.toggled.connect(lambda v: self.edit.emit("dof", v))
        self.focus = theme.HotNumber(0.001, 1e9, 0.01, 3, ratio=True)
        self.focus.setSpecialValueText("\u2013")     # at the lowest: the camera has none
        self.focus.setToolTip("How far from the camera the picture is sharp, in scene units")
        self.focus.valueChanged.connect(lambda v: self.edit.emit("focus", v))
        self.focus.dragging.connect(self.dragging)
        self.focus_head = theme.label("Focus distance")
        grid = QtWidgets.QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setColumnStretch(1, 1)
        grid.addWidget(self.title, 0, 0, 1, 2)
        grid.addWidget(theme.label("Depth of field"), 1, 0)
        grid.addWidget(self.dof, 1, 1)
        grid.addWidget(self.focus_head, 2, 0)
        grid.addWidget(self.focus, 2, 1)

    def refresh(self, win):
        """Show the camera as it is on the window's stage."""
        prim = win.stage.GetPrimAtPath(str(win.camera)) if win.camera else None
        self.setVisible(bool(prim))
        if not prim:
            return
        v = self.values = passes.camera_values(win.stage, str(win.camera), win.frame)
        self.title.setText("Camera: " + prim.GetName())
        self.dof.blockSignals(True)
        self.dof.setChecked(v["dof"])
        self.dof.blockSignals(False)
        self.dof.setText("f/%.3g" % v["fstop"] if v["dof"] and v["fstop"] else "")
        self.dof.setEnabled(not v["lens"])
        self.dof.setToolTip("This camera has a lens file: its blur is the lens's own" if v["lens"] else
                            "Blur what is out of focus. Off: everything is sharp")
        keyed = "focus" in v["animated"]
        self.focus_head.setText("Focus distance" + (" \u25c6" if keyed else ""))
        self.focus_head.setToolTip("Animated: a change sets a key at frame %g" % win.frame if keyed else "")
        self.focus.setEnabled(v["dof"])
        if not self.focus.hasFocus():      # not under what is being typed
            self.focus.blockSignals(True)
            self.focus.setValue(v["focus"])
            self.focus.blockSignals(False)


class Properties(QtWidgets.QWidget):
    """The camera's settings, the comp settings of the selected row, which act
    through the row itself, and the light's own settings."""

    def __init__(self):
        super().__init__()
        self.row = None
        self.setObjectName("plain")
        self.camera = CameraEditor()
        self.light = LightEditor()
        self.light.hide()
        self.light_line = theme.line()
        col = QtWidgets.QVBoxLayout(self)
        col.setContentsMargins(12, 8, 12, 8)
        col.setSpacing(8)
        self.empty = theme.label("Select a layer to see its properties")
        self.empty.setAlignment(QtCore.Qt.AlignCenter)
        self.empty.setWordWrap(True)
        self.comp = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(self.comp)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setColumnStretch(1, 1)
        self.reset = QtWidgets.QToolButton()
        self.reset.setText("Reset")
        self.reset.setObjectName("link")
        self.reset.clicked.connect(lambda *_: self.row.reset())
        self.spin = theme.HotNumber(suffix=" stops")
        self.spin.valueChanged.connect(lambda v: self.row.spin.setValue(v))
        self.tint = QtWidgets.QToolButton()
        self.tint.setFixedSize(40, 18)
        self.tint.clicked.connect(lambda *_: self.row.pick_tint())
        self.to_light = QtWidgets.QPushButton("To light")
        self.to_light.setToolTip("Move this exposure and tint onto the light and render it")
        self.to_light.clicked.connect(lambda *_: self.row.to_light.click())
        for w in (self.reset, self.tint, self.to_light):
            w.setFocusPolicy(QtCore.Qt.NoFocus)
        grid.addWidget(theme.label("Comp", "section"), 0, 0)
        grid.addWidget(self.reset, 0, 1, QtCore.Qt.AlignRight)
        grid.addWidget(theme.label("Exposure"), 1, 0)
        grid.addWidget(self.spin, 1, 1)
        grid.addWidget(theme.label("Tint"), 2, 0)
        grid.addWidget(self.tint, 2, 1)
        grid.addWidget(self.to_light, 3, 1)    # over both columns it would take the numbers' room
        grid.setColumnMinimumWidth(0, 74)
        self.about_title = theme.label("", "section")
        self.about = theme.label()
        self.about.setWordWrap(True)
        self.about.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.line = theme.line()
        for w in (self.camera, theme.line(), self.empty, self.comp, self.light_line, self.light, self.line, self.about_title, self.about):
            col.addWidget(w)
        col.addStretch(1)
        self.show_row(None)

    def refresh(self, win):
        """Show the camera and the light as they are on the window's stage."""
        self.camera.refresh(win)
        self.light.refresh(win)

    def show_row(self, row, title="", about=""):
        self.row = row
        layer = isinstance(row, LayerRow)
        self.empty.setVisible(row is None)
        self.comp.setVisible(layer)
        self.line.setVisible(layer)
        for w, text in ((self.about_title, title), (self.about, about)):
            w.setText(text)
            w.setVisible(row is not None)
        lights = row.layer.lights if layer else []
        self.light_line.setVisible(bool(lights))
        self.light.show_lights(lights)
        self.sync()

    def sync(self):
        if not isinstance(self.row, LayerRow):
            return
        l = self.row.layer
        self.spin.blockSignals(True)
        self.spin.setValue(l.stops)
        self.spin.blockSignals(False)
        self.tint.setStyleSheet(tint_style(l.tint))
        self.tint.setText(self.row.tint.text())
        self.tint.setToolTip(self.row.tint.toolTip())
        self.to_light.setVisible(bool(l.lights))
        self.to_light.setEnabled(self.row.to_light.isEnabled())
        self.reset.setEnabled(l.adjusted())


class Window(QtWidgets.QMainWindow):
    cleaned = QtCore.Signal()     # from the denoiser's thread: a picture is ready

    def __init__(self, cfg, shot, stage, layer, lighting_path, camera, frame, width=None, device=None,
                 live=None):
        super().__init__()
        theme.apply(QtWidgets.QApplication.instance())
        self.cfg, self.shot, self.stage, self.layer = cfg, shot, stage, layer
        self.lighting_path, self.camera, self.frame = lighting_path, camera, frame
        self.width_, self.device = width, device
        self.space = comp.working_space(cfg)
        self.displays = display.Displays(cfg, self.space)
        self.films = filmmod.Films(cfg, shot)
        # Film (4.5). displays.look always belongs to the images on screen. While
        # the passes change to another film, `look` is the one that comes with it.
        self.film = None          # the film the servers are asked for (its file)
        self.shown_film = None    # the film of the images on screen
        self.look = self.displays.look
        self._making = None       # (film, print, future): a look being made
        self._film_failed = None  # why the servers on a new film gave up
        self._maker = ThreadPoolExecutor(1)
        # Denoising (4.7): beside the window, one picture at a time, the newest next.
        self.denoiser = denoise.Denoiser(cfg)
        self.guides = False       # the servers are asked for albedo and normals
        self._cleaner = ThreadPoolExecutor(1)
        self._cleaning = None     # (future, its linear images, the film they are on)
        self._clean_next = None   # the arguments of the next one
        self.denoise_ms = None
        self.cleaned.connect(self._show_clean, QtCore.Qt.QueuedConnection)
        # A developed still (4.6): asked for, being made, on screen.
        self._develop_wanted = False
        self._developing = None   # (future, self._drawn when it was asked)
        self._drawn = 0           # counts live pictures
        self.saved = []           # the files of the last save: the comp, the denoised one
        self.still = None         # the PNG on screen instead of the live picture
        self.state = comp.State()
        self.state_path = comp.state_path(lighting_path)
        self.groups, self.aov_names, self.aov_specs = [], {}, []
        self.runs = [PassRun(p) for p in passes.list_passes(stage)]   # front first
        if not self.runs:
            self.runs = [PassRun({"name": "all", "prims": [], "type": "beauty", "order": 0})]
        self.view, self.wipe_view, self.exposure = 0, None, 0.0
        self.carry = []           # comp adjustments moved to lights, until their render shows
        self.dirty = True
        self.last_ms = self.comp_ms = None
        self.stats = None
        self.shown = {}           # what the last recompute made, for tests and saving
        self.home = self.matrix = None
        self.up = np.array([0, 1.0, 0])
        self.pivot_distance = None

        self.setWindowTitle("Punk-Manager: " + os.path.basename(shot))
        self.canvas = WipeCanvas()
        self.canvas.dragged.connect(self.on_drag)
        self.canvas.drag_changed.connect(self.on_drag_changed)
        self.rows = {}            # group, or (group, part): its row
        self.pass_rows = {}       # pass name: its row
        self.selected = None      # the key of the selected row
        # Changes to a light in Properties (4.9).
        self._frame_wanted = False    # the frame changed: pump() asks the servers for it
        self._frame_edits = {}        # pass: the first edit with the frame asked for
        self._layer_dirty = False     # the lighting layer changed: pump() sends it
        self._editing = False         # in a change of many steps, which is one undo
        self._undo, self._redo = [], []    # the lighting layer as text
        self._layer_save = QtCore.QTimer(self)
        self._layer_save.setSingleShot(True)
        self._layer_save.timeout.connect(self.save_layer)
        self._build_viewer()
        self._build_docks()
        self._build_menus()
        self.status = QtWidgets.QLabel()
        self.statusBar().addWidget(self.status, 1)
        self.resize(1600, 960)

        self.state.load(self.state_path)
        self._first_look()
        self.denoise_action.blockSignals(True)
        self.denoise_action.setChecked(self.denoising())
        self.denoise_action.blockSignals(False)
        self.read_lights()   # drops the settings of lights that are gone
        for r in self.runs:
            p = self.state.passes.setdefault(r.name, {})
            p["on"] = (r.name in live) if live else p.get("on", True)
        self._fill_layers()
        self.resizeDocks([self.shot_dock, self.props_dock], [230, 270], QtCore.Qt.Horizontal)
        self.resizeDocks([self.layer_dock], [290], QtCore.Qt.Vertical)
        self.resizeDocks([self.render_dock, self.props_dock], [210, 700], QtCore.Qt.Vertical)
        self._stamp_seen = self._stamp()
        self._exact = QtCore.QTimer(self)     # the exact colours, once nothing moves
        self._exact.setSingleShot(True)
        self._exact.setInterval(150)
        self._exact.timeout.connect(self._draw_exact)
        if self.displays.problem:
            print(self.displays.problem, flush=True)
            self.statusBar().showMessage(self.displays.problem, 15000)
        self._save_timer = QtCore.QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(lambda: self.state.save(self.state_path))
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.pump)
        self.timer.start(16)
        self.sync_sessions()

    # -- widgets -----------------------------------------------------------
    def _build_viewer(self):
        """The middle: the picture, with its controls under it."""
        strip = QtWidgets.QWidget()
        strip.setFixedHeight(36)
        bar = QtWidgets.QHBoxLayout(strip)
        bar.setContentsMargins(8, 4, 8, 4)
        bar.setSpacing(6)
        self.camera_box = theme.Combo()
        self.camera_box.setToolTip("The shot's cameras. An orange border: the view was moved away from the camera.\n"
                                   "R goes back to it. Right-click to hold the view there.")
        self.camera_box.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.camera_box.customContextMenuRequested.connect(
            lambda p: self.camera and self.camera_menu(str(self.camera)).popup(self.camera_box.mapToGlobal(p)))
        self.camera_box.setMaxVisibleItems(30)
        paths = [str(p) for p in parts.camera_paths(self.stage)]
        if self.camera and str(self.camera) not in paths:
            paths.insert(0, str(self.camera))
        names = [p.rsplit("/", 1)[-1] for p in paths]
        for path, name in zip(paths, names):
            self.camera_box.addItem(name if names.count(name) == 1 else path, path)
            self.camera_box.setItemData(self.camera_box.count() - 1, path, QtCore.Qt.ToolTipRole)
        self.camera_box.setCurrentIndex(self.camera_box.findData(str(self.camera or "")))
        self.camera_box.currentIndexChanged.connect(lambda i: self.set_shot_camera(self.camera_box.itemData(i)))
        bar.addWidget(self.camera_box)
        self.unlocked = False       # not the button's own state: that changes before unlock_camera runs
        self.padlock = theme.Glyph("lock")
        self.padlock.toggled.connect(self.unlock_camera)
        bar.addWidget(self.padlock)
        self._camera_save = QtCore.QTimer(self)      # after the last turn of the wheel
        self._camera_save.setSingleShot(True)
        self._camera_save.timeout.connect(lambda: self.canvas._mode or self.save_camera())
        self.view_box = theme.Combo()
        self.view_box.addItems(VIEWS)
        self.view_box.setToolTip("Comp: light groups with the panel's changes. Unadjusted: without them.\n"
                                 "Beauty: the renderer's own image. Beauty - unadjusted should be black.")
        self.view_box.currentIndexChanged.connect(self._set_view)
        bar.addWidget(self.view_box)
        bar.addWidget(theme.label("Wipe"))
        self.wipe_box = theme.Combo()
        self.wipe_box.addItems(("Off",) + VIEWS[:3])
        self.wipe_box.currentIndexChanged.connect(self._set_wipe)
        bar.addWidget(self.wipe_box)
        self.wipe_slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.wipe_slider.setRange(0, 1000)
        self.wipe_slider.setValue(500)
        self.wipe_slider.setMinimumWidth(50)
        self.wipe_slider.setMaximumWidth(160)
        self.wipe_slider.setFocusPolicy(QtCore.Qt.NoFocus)
        self.wipe_slider.setEnabled(False)
        self.wipe_slider.valueChanged.connect(self._touch)
        bar.addWidget(self.wipe_slider, 1)
        bar.addStretch(1)
        bar.addWidget(theme.label("Exposure"))
        self.exp_spin = theme.HotNumber()
        self.exp_spin.setFixedWidth(44)
        self.exp_spin.setToolTip("Display exposure: the view only")
        self.exp_spin.valueChanged.connect(self._set_exposure)
        bar.addWidget(self.exp_spin)
        self.look_button = QtWidgets.QToolButton()
        self.look_button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.look_menu = QtWidgets.QMenu(self)
        self.look_button.setMenu(self.look_menu)
        bar.addWidget(self.look_button)
        self.denoise_action = QtGui.QAction("Denoise", self) if hasattr(QtGui, "QAction") else \
            QtWidgets.QAction("Denoise", self)
        self.denoise_action.setCheckable(True)
        self.denoise_action.setEnabled(not self.denoiser.problem)
        self.denoise_action.setToolTip(
            "Not available: " + self.denoiser.problem if self.denoiser.problem else
            "Show the picture denoised (D). The difference views stay as rendered.\n"
            "Fine detail can be smoothed away until more samples are in.")
        self.denoise_action.toggled.connect(self.set_denoise)
        denoise_button = QtWidgets.QToolButton()
        denoise_button.setDefaultAction(self.denoise_action)
        bar.addWidget(denoise_button)
        self.save_action = type(self.denoise_action)("Save EXR", self)
        self.save_action.setShortcut(QtGui.QKeySequence.Save)
        self.save_action.setToolTip("Save the comp as a new version of a linear EXR (Ctrl+S)")
        self.save_action.triggered.connect(lambda *_: self.save_comp())
        self.develop_button = QtWidgets.QToolButton()
        self.develop_button.setText("Develop")
        self.develop_button.setShortcut(QtGui.QKeySequence("Ctrl+D"))
        self.develop_button.setPopupMode(QtWidgets.QToolButton.MenuButtonPopup)
        self.develop_button.clicked.connect(lambda *_: self.develop_still())
        menu = QtWidgets.QMenu(self)
        self.effects = {}
        for name in develop.EFFECTS:
            self.effects[name] = menu.addAction(name.capitalize())
            self.effects[name].setCheckable(True)
            self.effects[name].setChecked(True)
        self.effects["sharpness"].setToolTip("The film's own blur. It shows from about 2000 pixels wide on 35 mm film;\n"
                                             "below that a pixel is coarser than the film.")
        menu.setToolTipsVisible(True)
        self.develop_button.setMenu(menu)
        save_button = QtWidgets.QToolButton()
        save_button.setDefaultAction(self.save_action)
        for w in (self.camera_box, self.view_box, self.wipe_box, self.look_button, denoise_button, save_button,
                  self.develop_button):
            w.setFocusPolicy(QtCore.Qt.NoFocus)    # the keys stay the window's
        self.camera_box.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
        self.camera_box.setMaximumWidth(180)
        col = QtWidgets.QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        col.addWidget(self.canvas, 1)
        col.addWidget(strip)
        col.addWidget(self._build_frames())
        middle = QtWidgets.QWidget()
        both = QtWidgets.QVBoxLayout(middle)
        both.setContentsMargins(0, 0, 0, 0)
        both.setSpacing(0)
        both.addWidget(theme.header("Comp " + os.path.basename(self.shot), save_button, self.develop_button))
        both.addWidget(theme.body(col), 1)
        self.setCentralWidget(middle)
        self._fill_looks()

    def _build_frames(self):
        """The strip with the shot's frames (4.10)."""
        strip = QtWidgets.QWidget()
        strip.setFixedHeight(36)
        row = QtWidgets.QHBoxLayout(strip)
        row.setContentsMargins(8, 0, 8, 6)
        row.setSpacing(4)
        now = float(self.frame) if self.frame is not None else 0.0
        self.first, self.last = (self.stage.GetStartTimeCode(), self.stage.GetEndTimeCode()) \
            if self.stage.HasAuthoredTimeCodeRange() else (now, now)
        self.frame_spin = theme.HotNumber(-1e6, 1e6, 0.2, 0)
        self.frame_spin.setFixedWidth(52)
        self.frame_spin.setToolTip("The frame: drag it, or click to type. A frame outside the shot's range can be typed too.")
        self.frame_spin.setValue(now)
        self.frame_spin.valueChanged.connect(self.set_frame)
        self.frame_spin.dragging.connect(self._drag_all)
        self.ruler = theme.FrameRuler(self.first, self.last, now)
        self.ruler.picked.connect(self.set_frame)
        self.ruler.dragging.connect(self._drag_all)

        def button(text, tip, go):
            b = QtWidgets.QToolButton()
            b.setObjectName("link")
            b.setText(text)
            b.setToolTip(tip)
            b.setFocusPolicy(QtCore.Qt.NoFocus)
            b.clicked.connect(lambda *_: go())
            row.addWidget(b)
        button("\u25c0", "One frame back (Left)", lambda: self.step_frame(-1))
        row.addWidget(self.frame_spin)
        button("\u25b6", "One frame on (Right)", lambda: self.step_frame(1))
        row.addWidget(self.ruler, 1)
        row.addWidget(theme.label("%g fps" % self.stage.GetTimeCodesPerSecond()))
        return strip

    def _fill_looks(self):
        """The current display's views, the other displays with theirs, and film."""
        now, menu = self.look, self.look_menu
        for a in menu.actions():
            if a.menu():
                a.menu().deleteLater()
        menu.clear()
        screens = self.displays.displays()
        screen = now.display if not now.film and now.display in screens else \
            (self.state.look.get("display") or screens[0])
        if screen not in screens:
            screen = screens[0]

        def add(to, text, on, go):
            a = to.addAction(text)
            a.setCheckable(True)
            a.setChecked(on)
            a.triggered.connect(lambda *_: go())

        def add_views(to, name):
            for v in self.displays.views(name):
                add(to, v, not now.film and (name, v) == (now.display, now.view),
                    lambda v=v: self.set_look(name, v))

        def add_films(to, films):
            for s in films:
                tungsten = s.tungsten and "tungsten" not in s.title.lower()
                add(to, s.title + (" (tungsten)" if tungsten else ""), now.film is s,
                    lambda s=s: self.set_film(s.name))
        menu.addSection(screen)
        add_views(menu, screen)
        if len(screens) > 1:
            menu.addSection("Other displays")
        for name in screens:
            if name != screen:
                add_views(menu.addMenu(name), name)
        menu.addSection("Film")
        if self._no_film():
            menu.addAction("Film: " + self._no_film()).setEnabled(False)
        else:
            top, rest = self.films.menu()
            add_films(menu, top)
            if rest:
                add_films(menu.addMenu("More films"), rest)
            prints = menu.addMenu("Print")
            prints.setEnabled(bool(now.film and now.print))
            for s in self.films.prints() if now.film and now.print else ():
                add(prints, s.title, now.print is s, lambda s=s: self.set_film(now.film.name, s.name))
        self.look_button.setText(now.title)
        self.look_button.setToolTip(
            "How the picture's colours are shown. Saved EXRs stay linear.\n" +
            ("The passes are rendered on this film. Changing only the print needs no render."
             if now.film else "Config: %s" % (self.displays.path or "none")))
        self.exp_spin.setToolTip(
            "Exposure of the film, before its curves: it changes contrast and colour too" if now.film else
            "Display exposure: the view only")
        self.develop_button.setEnabled(bool(now.film))
        self.develop_button.setToolTip(
            "Save the comp and develop it with grain, halation and sharpness (Ctrl+D).\n"
            "The still stays on screen until something changes, or Esc." if now.film else
            "Pick a film under Colour first")
        for row in self.rows.values():
            row.set_film(bool(now.film))
        if self.rows:
            self.props.sync()

    def _no_film(self):
        """Why film can't be chosen, or None."""
        return self.films.problem or (None if self.camera else "the shot has no camera")

    def _first_look(self):
        """What was chosen the last time, else the film the shot's camera is on."""
        want = dict(self.state.look)
        if not want:
            stock = passes.camera_film(self.stage, self.camera)
            if stock is not None:
                want = {"film": stock or "punkray_synthetic_negative"}
        try:
            if "film" in want:
                if self._no_film():
                    raise RuntimeError(self._no_film())
                self.look = self.films.look(*self.films.find(want["film"], want.get("print")))
                self.film = self.shown_film = self.look.film.path
            elif want.get("display") in self.displays.displays() and \
                    want.get("view") in self.displays.views(want["display"]):
                self.look = self.displays.make(want["display"], want["view"])
            self.displays.look = self.look
        except RuntimeError as e:
            text = "Film: %s" % e if "film" in want else "Colour: %s" % e
            self.displays.problem = "; ".join(t for t in (self.displays.problem, text) if t)
        self._fill_looks()

    def set_look(self, name, view):
        """A view of the colour config, for the normal sensor."""
        self._making = None
        try:
            look = self.displays.make(name, view)
        except RuntimeError as e:
            self.statusBar().showMessage("Colour: %s" % e, 10000)
        else:
            self._use_look(look, {"display": name, "view": view})
        # Not now: this can be the click on one of the menu's own actions.
        QtCore.QTimer.singleShot(0, self._fill_looks)

    def set_film(self, name, print_=None):
        """A film stock, and the print it is shown on (None: the film's own).
        The look is made beside the window; pump() takes it from there."""
        try:
            if self._no_film():
                raise RuntimeError(self._no_film())
            film, print_ = self.films.find(name, print_)
        except RuntimeError as e:
            self.statusBar().showMessage("Film: %s" % e, 10000)
        else:
            self._making = (film, print_, self._maker.submit(self.films.look, film, print_))
        QtCore.QTimer.singleShot(0, self._fill_looks)

    def _look_made(self):
        film, print_, future = self._making
        self._making = None
        try:
            look = future.result()
        except Exception as e:
            self.statusBar().showMessage("Film: %s" % e, 10000)
            return
        self._use_look(look, {"film": film.name, "print": print_.name if print_ else None})
        self._fill_looks()

    def _use_look(self, look, chosen=None):
        """Show this look, once there are images for it: another film needs new
        servers, and until all passes have an image on it the old picture stays."""
        self.look = look
        if chosen is not None:
            self.state.look = chosen
            self._save_timer.start(400)
        film = look.film.path if look.film else None
        if film == self.shown_film:
            self.displays.look = look
        if film != self.film:
            self.film, self._film_failed = film, None
            self.sync_sessions()
        self.dirty = True

    def _change_film(self):
        """Every live pass on the new film at once, or back when its servers fail."""
        if self.film == self.shown_film:
            return
        live = self.live_runs()
        if self._film_failed:
            text, self._film_failed = self._film_failed, None
            print("Film: " + text, flush=True)
            self._use_look(self.displays.look, self._look_json(self.displays.look))
            self.statusBar().showMessage("Film: back to %s: %s" % (self.look.title, text), 15000)
        elif all(r.next for r in live) and not self._late():
            for r in live:
                r.held = None
                (r.images, r.msg, r.no_alpha), r.next = r.next, None
            self.shown_film, self.displays.look = self.film, self.look
            self.shown = {}
            self.dirty = True
        else:
            return
        self._fill_looks()

    @staticmethod
    def _look_json(look):
        if look.film:
            return {"film": look.film.name, "print": look.print.name if look.print else None}
        return {"display": look.display, "view": look.view}

    def _build_docks(self):
        """Shot at the left, layers along the bottom, render and properties at the right."""
        Qt = QtCore.Qt
        self.setCorner(Qt.BottomLeftCorner, Qt.BottomDockWidgetArea)
        self.setCorner(Qt.BottomRightCorner, Qt.RightDockWidgetArea)

        def column(*widgets):
            col = QtWidgets.QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 6)
            col.setSpacing(0)
            for w in widgets:
                col.addWidget(w)
            return col

        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setIndentation(14)
        self.tree.setFocusPolicy(Qt.NoFocus)
        self.tree.setToolTip("Click a pass or light to select its layer, double-click a camera to look through it,\n"
                             "right-click it to hold the view there")
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        self.tree.itemClicked.connect(self._tree_clicked)
        self.tree.itemDoubleClicked.connect(self._tree_double_clicked)
        self.shot_dock = theme.dock(self, "Shot", "shot", column(self.tree), Qt.LeftDockWidgetArea)

        head = QtWidgets.QWidget()
        head.setFixedHeight(24)
        row = QtWidgets.QHBoxLayout(head)
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(4)
        for text, width in (("On", 20), ("Solo", 38), ("", 20), ("Layer", NAME_WIDTH), ("Stops", SPIN_WIDTH),
                            ("Tint", TINT_WIDTH), ("", TO_LIGHT_WIDTH)):
            w = theme.label(text, "column")
            w.setFixedWidth(width)
            row.addWidget(w)
        ruler = theme.StopsRuler()
        ruler.setFixedHeight(24)
        row.addWidget(ruler, 1)
        self.layer_box = QtWidgets.QWidget()
        self.layer_box.setObjectName("rows")
        self.layer_rows = QtWidgets.QVBoxLayout(self.layer_box)
        self.layer_rows.setContentsMargins(0, 0, 0, 0)
        self.layer_rows.setSpacing(0)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)    # the ruler stays over the bars
        scroll.setWidget(self.layer_box)
        row.setContentsMargins(8, 0, 8 + 10, 0)
        reset = QtWidgets.QToolButton()
        reset.setObjectName("link")
        reset.setText("Reset all")
        reset.setFocusPolicy(Qt.NoFocus)
        reset.setToolTip("Take every comp change off the lights: the comp is the render again")
        reset.clicked.connect(lambda *_: self.reset_layers())
        self.layer_dock = theme.dock(self, "Layers", "layers", column(head, theme.line(), scroll),
                                     Qt.BottomDockWidgetArea, reset)

        info = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(info)
        grid.setContentsMargins(12, 8, 12, 4)
        grid.setColumnStretch(1, 1)
        self.facts = {}
        for i, name in enumerate(("Status", "Size", "Frame", "Edit to image", "Comp", "Denoise")):
            self.facts[name] = theme.label("\u2013", "value")
            grid.addWidget(theme.label(name), i, 0)
            grid.addWidget(self.facts[name], i, 1)
        grid.setRowStretch(9, 1)
        restart = QtWidgets.QToolButton()
        restart.setObjectName("link")
        restart.setText("Restart")
        restart.setFocusPolicy(Qt.NoFocus)
        restart.setToolTip("Start new render servers (F5)")
        restart.clicked.connect(lambda *_: self.sync_sessions(restart=True))
        self.render_dock = theme.dock(self, "Render", "render", column(info), Qt.RightDockWidgetArea, restart)

        self.props = Properties()
        self.props.light.edit.connect(self.edit_light)
        self.props.light.editing.connect(self._edit_steps)
        self.props.light.dragging.connect(self._drag_all)
        self.props.camera.edit.connect(self.edit_camera)
        self.props.camera.dragging.connect(self._edit_steps)
        self.props.camera.dragging.connect(self._drag_all)
        self.props.camera.refresh(self)
        view = QtWidgets.QScrollArea()
        view.setObjectName("plain")
        view.viewport().setObjectName("plain")
        view.setWidgetResizable(True)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        view.setWidget(self.props)
        for w in (scroll, view):
            w.setFocusPolicy(Qt.NoFocus)      # the arrow keys are for the frames
        view.setMinimumWidth(255)
        self.props_dock = theme.dock(self, "Properties", "properties", column(view), Qt.RightDockWidgetArea)
        self.splitDockWidget(self.render_dock, self.props_dock, Qt.Vertical)

    def _build_menus(self):
        # Single keys are keyPressEvent's: as shortcuts they would also fire while a number is typed.
        def add(menu, text, go):
            menu.addAction(text).triggered.connect(lambda *_: go())
        bar = self.menuBar()
        m = bar.addMenu("File")
        m.addAction(self.save_action)
        add(m, "Develop still", self.develop_button.click)
        m.addSeparator()
        add(m, "Quit", self.close)
        m = bar.addMenu("Edit")
        self.undo_action = m.addAction("Undo light or camera change")
        self.undo_action.setShortcut(QtGui.QKeySequence.Undo)
        self.undo_action.triggered.connect(lambda *_: self.undo())
        self.redo_action = m.addAction("Redo light or camera change")
        self.redo_action.setShortcut(QtGui.QKeySequence.Redo)
        self.redo_action.triggered.connect(lambda *_: self.undo(redo=True))
        self._undo_changed()
        m = bar.addMenu("View")
        for i, name in enumerate(VIEWS):
            add(m, "%s\t%d" % (name, i + 1), lambda i=i: self.view_box.setCurrentIndex(i))
        m.addSeparator()
        m.addAction(self.denoise_action)
        add(m, "Back to the camera\tR", self.reset_camera)
        m = bar.addMenu("Layers")
        add(m, "Reset all lights", self.reset_layers)
        m = bar.addMenu("Render")
        add(m, "Restart servers\tF5", lambda: self.sync_sessions(restart=True))
        m = bar.addMenu("Window")
        for d in (self.shot_dock, self.layer_dock, self.render_dock, self.props_dock):
            m.addAction(d.toggleViewAction())

    def _fill_layers(self):
        """The rows: passes, front first, then light groups with their parts. And the Shot tree."""
        while self.layer_rows.count():
            w = self.layer_rows.takeAt(0).widget()
            if w:
                w.hide()   # it is deleted later, which can be after the next paint
                w.deleteLater()
        self.rows, self.pass_rows = {}, {}

        def add(row):
            row.changed.connect(self._layers_changed)
            row.picked.connect(self.select)
            self.layer_rows.addWidget(row)
            return row
        n = 0
        for r in self.runs:
            self.pass_rows[r.name] = add(PassRow(r, self.state.passes.setdefault(r.name, {}), n))
            self.pass_rows[r.name].live.connect(self._pass_toggled)
            n += 1
        for i, (name, l) in enumerate(self.state.layers.items()):
            color = theme.LIGHT_LABELS[i % len(theme.LIGHT_LABELS)]
            row = self.rows[name] = add(LayerRow(l, name, n, color))
            row.apply.connect(self.to_light)
            row.split.connect(self.split_group)
            n += 1
            for pname, p in (l.parts.items() if l.split else ()):
                self.rows[name, pname] = add(LayerRow(p, (name, pname), n, color))
                n += 1
        for row in self.rows.values():
            row.set_film(bool(self.look.film))
        self.layer_rows.addStretch(1)
        self._fill_tree()
        self.select(self.selected)

    def _fill_tree(self):
        self.tree.clear()

        def add(parent, text, key, tip=""):
            it = QtWidgets.QTreeWidgetItem(parent, [text])
            it.setData(0, QtCore.Qt.UserRole, key)
            it.setToolTip(0, tip)
            return it
        top = add(self.tree, "Passes", None)
        for r in self.runs:
            add(top, r.name, ("pass", r.name), ", ".join(r.pdef["prims"]) or "everything on the stage")
        top = add(self.tree, "Cameras", None)
        self.camera_items = {}
        for i in range(self.camera_box.count()):
            path = self.camera_box.itemData(i)
            self.camera_items[path] = add(top, self.camera_box.itemText(i), ("camera", path), path)
        top = add(self.tree, "Lights", None)
        for name, l in self.state.layers.items():
            group = add(top, name, ("light", name), "\n".join(l.lights) or "Light that belongs to no group")
            for path in l.lights if len(l.lights) > 1 else ():
                add(group, path.rsplit("/", 1)[-1], ("light", name), path)
        for i in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(i).setExpanded(True)
        self._mark_camera()

    def _mark_camera(self):
        can = passes.camera_movable(self.stage, str(self.camera or ""))
        self.padlock.setEnabled(can)
        self.padlock.setToolTip("Open: moving the view moves the shot's camera, saved in the lighting layer (Ctrl+Z).\n"
                                "Closed: the camera is safe, only the view moves." if can else
                                "This camera is animated in several steps: it can't be moved here")
        for path, it in self.camera_items.items():
            here = path == str(self.camera)
            it.setForeground(0, QtGui.QColor(theme.HOT if here else theme.TEXT))
            it.setText(0, self.camera_box.itemText(self.camera_box.findData(path)) +
                       (" (held)" if here and self.state.lock_view else ""))

    def _tree_clicked(self, item, *_):
        kind, name = item.data(0, QtCore.Qt.UserRole) or (None, None)
        if kind == "pass":
            self.select(("pass", name))
        elif kind == "light":
            self.select(name)

    def _tree_double_clicked(self, item, *_):
        kind, path = item.data(0, QtCore.Qt.UserRole) or (None, None)
        if kind == "camera":
            self.go_to_camera(path)

    def _tree_menu(self, pos):
        item = self.tree.itemAt(pos)
        kind, path = (item and item.data(0, QtCore.Qt.UserRole)) or (None, None)
        if kind == "camera":
            self.camera_menu(path).popup(self.tree.viewport().mapToGlobal(pos))

    def camera_menu(self, path):
        """What a right-click on a camera offers."""
        menu = QtWidgets.QMenu(self)
        menu.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        go = menu.addAction("Go to camera view")
        go.setEnabled(path != str(self.camera) or self.view_moved())
        go.triggered.connect(lambda *_: self.go_to_camera(path))
        lock = menu.addAction("Hold view at camera")
        lock.setCheckable(True)
        lock.setChecked(self.state.lock_view and path == str(self.camera))
        lock.triggered.connect(lambda on: self.lock_view(on, path))
        move = menu.addAction("Move camera with the view")
        move.setCheckable(True)
        move.setChecked(self.unlocked and path == str(self.camera))
        move.setEnabled(passes.camera_movable(self.stage, path))
        move.triggered.connect(lambda on: self.unlock_camera(on, path))
        return menu

    def _row(self, key):
        # A part's key is (group, part), and a group can be called "pass": look there first.
        if key in self.rows:
            return self.rows[key]
        return self.pass_rows.get(key[1]) if isinstance(key, tuple) and key[0] == "pass" else None

    def select(self, key):
        """Select a row, by its key; None, or a row that is gone: nothing."""
        row = self._row(key)
        self.selected = key if row else None
        for other in list(self.rows.values()) + list(self.pass_rows.values()):
            other.select(other is row)
        if row is None:
            self.props_dock.head.title.setText("Properties")
            self.props.show_row(None)
            return
        name = row.name.text()
        if isinstance(row, PassRow):
            prims = next(r.pdef["prims"] for r in self.runs if r.name == name)
            title, about = "Prims", "\n".join(prims) or "Everything on the stage"
        elif row.layer.parts:
            title, about = "Lights", "\n".join(row.layer.lights) or "Light that belongs to no group"
        else:
            title, about, name = "Part of", key[0], "%s, %s" % (key[0], name)
        self.props_dock.head.title.setText("Properties: " + name)
        self.props.show_row(row, title, about)

    def _touch(self, *_):
        self.dirty = True

    def _set_view(self, i):
        self.view = i
        self.dirty = True

    def _set_wipe(self, i):
        self.wipe_view = None if i == 0 else i - 1
        self.wipe_slider.setEnabled(i != 0)
        self.dirty = True

    def _set_exposure(self, v):
        self.exposure = float(v)
        self.dirty = True

    def _layers_changed(self):
        self.dirty = True
        self.props.sync()
        self._save_timer.start(400)

    def reset_layers(self):
        for l in self.state.layers.values():
            l.reset()
        for row in self.rows.values():
            row.sync()
        self._layers_changed()

    def _pass_toggled(self, name, on):
        self.state.passes.setdefault(name, {})["on"] = on
        self._save_timer.start(400)
        self.sync_sessions()
        self.dirty = True

    # -- lights and sessions -------------------------------------------------
    def read_lights(self):
        self.groups = passes.light_groups(self.stage)
        self.live_prims = passes.live_prims(self.stage)
        self.state.set_groups(self.groups)
        room = self.image_room()
        for l in self.state.layers.values():   # more lights than when they were split
            if room >= 0:
                break
            if l.split:
                l.split = False
                room += len(comp.PARTS) - 1
        self.aov_specs, self.aov_names = passes.group_aovs(self.groups, self.state.images())
        # Always asked for where there is room, so that Denoise itself renders nothing.
        self.guides = not self.denoiser.problem and self.image_room() >= len(denoise.GUIDES)
        if self.guides:
            self.aov_specs += denoise.GUIDES

    def image_room(self):
        """How many more images a server has room for."""
        extra = len((self.cfg.get("serve") or {}).get("aovs") or [])
        return passes.MAX_IMAGES - extra - len(self.state.images())

    def split_group(self, group, on):
        """Show a light group as its parts, or as one layer again. The picture
        stays as it is until the servers have the other images."""
        l = self.state.layers[group]
        if on and not l.split and self.image_room() < len(comp.PARTS) - 1:
            self.statusBar().showMessage("No room to split %s: a server holds %d images. Join another light first." % (
                group, passes.MAX_IMAGES), 8000)
            self.rows[group].arrow.setChecked(False)
            return
        l.split = on
        self.read_lights()
        self._fill_layers()
        self.sync_sessions()
        self._layers_changed()

    # -- frames (4.10) ---------------------------------------------------------
    def set_frame(self, frame):
        """Go to another frame. pump() asks the servers, one frame at a time."""
        frame = float(frame)
        if frame == self.frame:
            return
        self.save_camera()      # it belongs to the frame it was moved on
        # Seen through the camera prim, the view goes with it; moved away from it, it stays.
        follows = self.home is not None and not self.view_moved()
        self.frame = frame
        if self.home is not None:
            self.home = self._camera_home()
            if follows:
                self.matrix = self.home.copy()
                self.pivot_distance = None
        self._frame_wanted = True
        self.frame_spin.blockSignals(True)
        self.frame_spin.setValue(frame)
        self.frame_spin.blockSignals(False)
        self.ruler.set_frame(frame)
        self.props.refresh(self)

    def step_frame(self, n):
        """n frames on, inside the shot's range."""
        if self.frame is not None and self.last > self.first:
            self.set_frame(min(self.last, max(self.first, self.frame + n)))

    def _behind(self, r, msg):
        """Is this image of an earlier frame than the pass was asked for?"""
        return bool(msg) and msg["editId"] < self._frame_edits.get(r.name, 0)

    def _late(self):
        """The live passes that still render an earlier frame. One whose servers
        fail isn't waited for."""
        return [r for r in self.live_runs() if r.session and r.session.state != "failed" and all(
            self._behind(r, m) for m in (r.msg, r.held and r.held[1], r.next and r.next[1]) if m) and r.msg]

    def _send_frame(self):
        """The newest frame, once every pass has the last one: a scrub then shows
        as many frames as can be rendered, and never piles them up."""
        if not self._frame_wanted or self._late():
            return
        self._frame_wanted = False
        for r in self.runs:
            if r.session:
                r.session.frame = self.frame
                before = r.session.edit or 0
                # With no server up, the next one starts on this frame.
                self._frame_edits[r.name] = r.session.set_settings(frame=self.frame) or before + 1

    def _change_frame(self):
        """Every pass on the new frame at once: until then the old picture stays
        whole, and the comp's settings go on working on it."""
        live = self.live_runs()
        if not any(r.held for r in live) or any(
                self._behind(r, r.held[1] if r.held else r.msg) for r in live
                if r.session and r.session.state != "failed"):
            return
        for r in live:
            if r.held:
                (r.images, r.msg, r.no_alpha), r.held = r.held, None
        self.dirty = True

    def _camera_home(self):
        m = UsdGeom.Xformable(self.stage.GetPrimAtPath(str(self.camera))).ComputeLocalToWorldTransform(
            Usd.TimeCode(self.frame) if self.frame is not None else Usd.TimeCode.Default())
        return np.array([[m[i][j] for j in range(4)] for i in range(4)])

    def save_comp(self, path=None):
        """The comp as it is now, linear, with what is needed to make it again.
        A new version each time; returns the path, or None."""
        if self._frame_wanted or any(self._behind(r, r.msg) for r in self.live_runs()):
            self.statusBar().showMessage("Not saved: frame %g isn't rendered in every pass yet" % self.frame, 8000)
            return None
        self.save_layer()
        shown = [r for r in self.runs if r.images and self.state.pass_shown(r.name)]
        if not shown:
            self.statusBar().showMessage("Nothing to save yet", 5000)
            return None
        if path is None:
            d = os.path.join(cfgmod.output_dir(self.cfg, self.shot), "live_comp")
            name = "live_comp.film.v%03d.%04d.exr" if self.shown_film else "live_comp.v%03d.%04d.exr"
            v = 1
            while os.path.exists(os.path.join(d, name % (v, int(self.frame)))):
                v += 1
            path = os.path.join(d, name % (v, int(self.frame)))
        rgb, alpha = comp.over(self._stack(0))
        look = self.displays.look   # of the images on screen, also while the film changes
        space = filmmod.SPACE if look.film else self.space
        meta = {
            "version": 1, "kind": "comp", "stage": os.path.abspath(self.shot),
            "lightingLayer": os.path.abspath(self.lighting_path), "frame": int(self.frame),
            "camera": self.camera, "renderer": self.cfg.get("renderer") or "default",
            "renderedAt": time.strftime("%Y-%m-%dT%H:%M:%S"), "colorSpace": space,
            "passes": [dict(r.pdef, spp=r.msg["spp"], converged=bool(r.msg["converged"])) for r in shown],
            "comp": dict(self.state.to_json(), look=self._look_json(look)),
            "displayExposure": self.exposure,
        }
        if look.film:
            width = develop.film_width(self.stage, self.camera, self.frame)
            if width:
                meta["filmWidth"] = width
            meta["film"] = {"stock": look.film.name, "print": look.print.name if look.print else None}
        if self.view_moved():
            meta["cameraMatrix"] = [float(v) for v in self.matrix.reshape(16)]
        try:
            comp.write_exr(path, rgb, alpha, meta, space)
        except (OSError, RuntimeError) as e:
            self.statusBar().showMessage("Not saved: %s" % e, 10000)
            return None
        self.saved, problem = [path], ""
        try:
            if self.denoising():
                clean = os.path.splitext(path)[0] + ".denoised.exr"
                comp.write_exr(clean, self.denoiser(rgb, self._guides()), alpha,
                               dict(meta, denoised=True, denoisedFrom=os.path.abspath(path)), space)
                self.saved.append(clean)
        except (OSError, RuntimeError) as e:
            problem = ". Not the denoised one: %s" % e
        rough = [r.name for r in shown if not r.msg["converged"]]
        self.statusBar().showMessage("Saved %s%s%s" % (
            path + (" and .denoised.exr" if len(self.saved) > 1 else problem),
            " (%s still rendering)" % ", ".join(rough) if rough else "",
            ". These are film layers: other programs need the film look to show them" if look.film else ""), 10000)
        return path

    # -- developed stills ------------------------------------------------------
    def develop_still(self):
        """Save the comp and develop it, once every live pass is done."""
        if not self.displays.look.film or self._developing:
            return
        self._develop_wanted = True

    def _develop(self):
        """From pump(): start what was asked for, and show what is made."""
        if self._developing and self._developing[0].done():
            (future, drawn), self._developing = self._developing, None
            try:
                path, png = future.result()
                picture = develop.read_png(png)
            except Exception as e:
                self.statusBar().showMessage("Not developed: %s" % e, 15000)
                return
            current = drawn == self._drawn and not self.dirty and not self._cleaning    # nothing changed meanwhile
            self.statusBar().showMessage("Developed %s%s" % (path, "  (Esc: back to live)" if current else ""), 10000)
            if current:
                self.still = png
                self.canvas.wipe = None
                self.canvas.show_rgb8(picture)
        elif self._develop_wanted and not self._developing and not self._cleaning:
            if not self.displays.look.film:
                self._develop_wanted = False
            elif self.film == self.shown_film and not self._making and not self.dirty and not self._frame_wanted and all(
                    r.msg and r.msg["converged"] and not r.session.pending and r.msg["editId"] >= r.session.edit
                    for r in self.live_runs()):
                self._develop_wanted = False
                path = self.save_comp()
                if path:
                    on = [e for e in develop.EFFECTS if self.effects[e].isChecked()]
                    self._developing = (self._maker.submit(develop.develop, self.saved[-1], self.films, effects=on), self._drawn)

    def live_runs(self):
        return [r for r in self.runs if self.state.passes.get(r.name, {}).get("on", True)]

    def sync_sessions(self, restart=False):
        """Start, stop and update sessions so the ticked passes are live, each
        on the lighting layer as it is now."""
        live = self.live_runs()
        for r in self.runs:
            if r not in live and r.session:
                self._drop_notifier(r)
                r.session.close()
                r.session, r.images, r.msg, r.structure, r.next, r.held = None, None, None, None, None, None
        for i, r in enumerate(live):
            # Every pass but the one at the bottom lies over another: its
            # domes light it but the camera doesn't see them.
            hide = i < len(live) - 1
            text = passes.live_layer_text(self.stage, self.layer, self.groups, hide, self.camera, self.film,
                                          self.live_prims)
            structure = (tuple((g, tuple(p)) for g, p in self.groups), hide, self.film)
            if r.film != self.film:
                r.film, r.next = self.film, None
            if r.session is None:
                # All cameras: the menu can go to another one without a new server.
                mask = parts.pass_mask(self.stage, r.pdef["prims"]) if r.pdef["prims"] else []
                r.session = session.Session(self.cfg, self.shot, r.name, mask, self.camera, self.frame,
                                            self.width_, self.device, self.lighting_path)
                r.session.set_settings(aovs=self.aov_specs)
                r.session.set_layer(text)
                if self.view_moved():
                    r.session.set_camera(matrix=[float(v) for v in self.matrix.reshape(16)])
                r.structure = structure
                r.session.start()
            elif structure != r.structure or restart:
                # Groups, hidden domes and film only reach the renderer in the layer
                # a server starts with, so these need a new server.
                r.session.set_settings(aovs=self.aov_specs)
                r.session.set_layer(text)
                r.structure = structure
                self._drop_notifier(r)   # its socket closes now
                r.session.restart()
            else:
                r.session.set_layer(text)
                if r.aov_specs != self.aov_specs:   # split or joined: a running server can change these
                    r.session.set_settings(aovs=self.aov_specs)
            r.aov_specs = list(self.aov_specs)

    def _drop_notifier(self, r):
        if r.notifier:
            r.notifier.setEnabled(False)
            r.notifier.deleteLater()
            r.notifier = None

    def _stamp(self):
        try:
            st = os.stat(self.lighting_path)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _watch_layer(self):
        """The lighting file changed under us (usdview's panel, an editor, a script)."""
        stamp = self._stamp()
        if stamp and stamp != self._stamp_seen:
            self._stamp_seen = stamp
            try:
                if os.path.getsize(self.lighting_path) == 0:
                    return   # a save in progress
                self.layer.Reload()
                self._layer_save.stop()    # what was on its way to the file is gone
                self._forget()
            except Exception as e:   # a half-written file: the next change tries again
                self.statusBar().showMessage("lighting layer: %s" % e, 5000)
                return
            self.lights_edited(save=False)

    def lights_edited(self, save=True):
        """After any change to the lighting layer: save, regroup, send."""
        if save:
            self._layer_save.stop()
            self.layer.Save()
            self._stamp_seen = self._stamp()
        if self.home is not None and self.camera:       # the camera may have been moved, or moved back
            moved, self.home = self.view_moved(), self._camera_home()
            if not moved:
                self.matrix = self.home.copy()
        before = [(g, tuple(p)) for g, p in self.groups]
        self.read_lights()
        if [(g, tuple(p)) for g, p in self.groups] != before:
            self._fill_layers()
        self.props.refresh(self)
        self._layer_dirty = False
        self.sync_sessions()

    # -- changing a light (4.9) ------------------------------------------------
    def edit_light(self, path, name, value):
        """Change a light's own setting."""
        self._edit_layer(lambda: passes.set_light_value(self.stage, path, name, value, self.frame))

    def edit_camera(self, name, value):
        """Change the depth of field of the camera the shot is seen through (4.11)."""
        path = str(self.camera)
        if name == "focus":
            self._edit_layer(lambda: passes.set_focus_distance(self.stage, path, value, self.frame))
            return
        focus = None
        if value and not self.props.camera.values["focus"] and self.matrix is not None:
            self._pivot()
            focus = self.pivot_distance     # what is in the middle of the picture
        self._edit_layer(lambda: passes.set_depth_of_field(self.stage, path, value, self.frame, focus or 5.0))

    def _edit_layer(self, change):
        """A change to the lighting layer. pump() sends it, the file follows."""
        if not self._editing:
            self._remember()
        try:
            change()
        except Exception as e:     # USD's own errors too: the panel shows the stage again
            self.statusBar().showMessage("Not changed: %s" % e, 10000)
        self._layer_dirty = True
        if not self._layer_save.isActive():
            self._layer_save.start(400)

    def _edit_steps(self, on):
        if on:
            self._remember()
        self._editing = on

    def _drag_all(self, on):
        """Reduced size while something is dragged."""
        for s in self._sessions():
            s.set_drag(on)

    def light_reach(self, path):
        """How far the light is from the camera: a drag moves it in proportion."""
        prim = self.stage.GetPrimAtPath(path)
        t = Usd.TimeCode(self.frame) if self.frame is not None else Usd.TimeCode.Default()
        at = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(t).ExtractTranslation()
        eye = self.matrix[3, :3] if self.matrix is not None else np.zeros(3)
        return max(1e-3, float(np.linalg.norm(np.array(at) - eye)))

    def save_layer(self):
        """Write light changes to the lighting layer's file, if any are waiting."""
        if not self._layer_save.isActive() and not self.layer.dirty:
            return
        self._layer_save.stop()
        stamp = self._stamp()
        if stamp and stamp != self._stamp_seen:
            self._watch_layer()    # someone else wrote it: theirs counts
            return
        try:
            self.layer.Save()
        except Exception as e:
            self.statusBar().showMessage("Lighting layer not saved: %s" % e, 15000)
        self._stamp_seen = self._stamp()

    def _remember(self):
        self._undo = self._undo[-49:] + [self.layer.ExportToString()]
        self._redo = []
        self._undo_changed()

    def _forget(self):
        self._undo, self._redo = [], []
        self._undo_changed()

    def _undo_changed(self):
        self.undo_action.setEnabled(bool(self._undo))
        self.redo_action.setEnabled(bool(self._redo))

    def undo(self, redo=False):
        """The lighting layer before the last change to a light, or after it."""
        if self._editing:
            return
        self.save_camera()
        here, there = (self._redo, self._undo) if redo else (self._undo, self._redo)
        now = self.layer.ExportToString()
        while here:
            text = here.pop()
            if text != now:      # else a change that changed nothing
                there.append(now)
                self.layer.ImportFromString(text)
                self.lights_edited()
                break
        self._undo_changed()

    def to_light(self, group):
        """Move a group's comp exposure and tint onto its lights. The comp
        keeps showing the adjustment until each pass's render with it arrives."""
        l = self.state.layers.get(group)
        if not l or not l.lights:
            return
        self._forget()     # undo would take it off the light and not put it back in the comp
        stops, tint = l.stops, tuple(l.tint)
        for path in l.lights:
            if stops:
                passes.add_light_exposure(self.stage, path, stops, self.frame)
            if tint != (1.0, 1.0, 1.0):
                passes.tint_light(self.stage, path, tint)
        l.stops, l.tint = 0.0, (1.0, 1.0, 1.0)
        self.rows[group].sync()
        self.lights_edited()
        targets = {}
        for r in self.live_runs():
            if r.session:
                r.session.flush(force=True)
                # With no server up, the next one starts on the new layer.
                targets[r.name] = r.session.edit if r.session.client else None
        k = 2.0 ** stops
        self.carry.append({"group": group, "gain": tuple(k * t for t in tint), "targets": targets,
                           "since": time.time()})
        self._layers_changed()

    # -- the loop ------------------------------------------------------------
    def pump(self, *_):
        self._watch_layer()
        if self._layer_dirty:
            self._layer_dirty = False
            self.sync_sessions()
            self.props.refresh(self)
        self._send_frame()
        for r in self.runs:
            s = r.session
            if not s:
                continue
            fresh = False
            for ev in s.poll():
                t = ev["type"]
                if t == "image":
                    fresh = True
                    if "askedMs" in ev:
                        self.last_ms = ev["askedMs"]
                elif t == "status" and ev.get("state") == "error":
                    self.statusBar().showMessage("%s: %s" % (r.name, ev.get("message", "")), 8000)
                elif t == "session":
                    self._session_event(r, ev)
            if fresh:
                self._read(r)
        if self._making and self._making[2].done():
            self._look_made()
        self._change_film()
        self._change_frame()
        border = theme.UNLOCKED if self.unlocked else theme.MOVED if self.view_moved() else None
        if self.canvas.border != border:
            self.canvas.border = border
            self.canvas.update()
        self._show_clean()
        if self.dirty:
            self.recompute()
        self._develop()
        self.update_status()

    def _session_event(self, r, ev):
        self._drop_notifier(r)
        if ev["state"] == "running":
            r.notifier = QtCore.QSocketNotifier(r.session.client.fileno(), QtCore.QSocketNotifier.Read, self)
            r.notifier.activated.connect(self.pump)
            hello = r.session.hello
            if self.home is None:
                self.home = np.array(hello["cameraMatrix"], dtype=float).reshape(4, 4)
                self.matrix = self.home.copy()
                self.up = np.array([0, 0, 1.0] if hello.get("upAxis") == "Z" else [0, 1.0, 0])
        elif ev["state"] == "failed":
            print("%s: %s" % (r.name, ev["message"]), flush=True)
            if self.film != self.shown_film:
                self._film_failed = "%s: %s" % (r.name, ev["message"])

    def _read(self, r):
        guides = [g.split("=")[0] for g in denoise.GUIDES] if self.guides else []
        names = ["color", "primId"] + list(self.aov_names.values()) + guides
        try:
            images, _ = r.session.read(names)
        except (RuntimeError, TimeoutError, ValueError, KeyError):
            return   # a server that doesn't have these AOVs yet: its next image will
        groups = {key: images[name][..., :3] for key, name in self.aov_names.items()}
        ids = images["primId"].reshape(images["color"].shape[:2])
        color = np.array(images["color"])
        no_alpha = False
        if r.structure and r.structure[1]:   # lies over another pass
            comp.fix_empty(color, ids)
            no_alpha = comp.opaque_background(color, ids)
        got = ({"color": color, "groups": groups, "ids": ids,
                "guides": {g: images[g][..., :3] for g in guides}}, r.session.last_image, no_alpha)
        if r.film != self.shown_film:
            r.next = got      # not with the look on screen: _change_film
            return
        if any(self._behind(o, o.msg) for o in self.live_runs()):
            r.held = got      # not while others show another frame: _change_frame
            return
        r.images, r.msg, r.no_alpha = got
        self.dirty = True

    def _gains(self, r, adjusted):
        gains = self.state.gains(adjusted)
        if not adjusted:
            return gains
        for c in self.carry:
            target = c["targets"].get(r.name, 0)
            shown = r.msg["editId"] if r.msg else 0
            waiting = (target is None and r.session and not r.session.client) or \
                      (target is not None and shown < target)
            for key in gains if waiting else ():
                if (key[0] if isinstance(key, tuple) else key) == c["group"] and gains[key] is not None:
                    gains[key] = tuple(a * b for a, b in zip(gains[key], c["gain"]))
        return gains

    def _stack(self, kind):
        """[(rgb, alpha)] of the shown passes, front first, for one of VIEWS[:3]."""
        out = []
        for r in self.runs:
            if not r.images or not self.state.pass_shown(r.name):
                continue
            color = r.images["color"]
            if kind == 2:
                rgb = color[..., :3]
            else:
                rgb = comp.reconstruct(r.images["groups"], self._gains(r, kind == 0))
            out.append((rgb, color[..., 3]))
        return out

    def _image(self, kind, cache):
        if kind not in cache:
            if kind == 0 and not self.state.is_adjusted() and not self.carry:
                kind_ = 1    # nothing adjusted: the same image
                cache[0] = self._image(kind_, cache)
            else:
                cache[kind] = comp.over(self._stack(kind))[0]
        return cache[kind]

    # -- denoising -----------------------------------------------------------
    def denoising(self):
        return self.state.denoise and not self.denoiser.problem

    def _pictures(self):
        """The views on screen that are pictures (VIEWS[:3]), not differences."""
        return [i for i in (self.view, self.wipe_view) if i is not None and i < 3]

    def set_denoise(self, on):
        self.state.denoise = bool(on)
        self.denoise_action.setChecked(bool(on))
        self._clean_next = None
        self._save_timer.start(400)
        self.dirty = True

    def _guides(self):
        """Albedo and normals of the passes over each other, or None."""
        shown = [r for r in self.runs if r.images and self.state.pass_shown(r.name)]
        if not shown or not all(r.images["guides"] for r in shown):
            return None
        return {g: comp.over([(r.images["guides"][g], r.images["color"][..., 3]) for r in shown])[0]
                for g in shown[0].images["guides"]}

    def _denoise(self, images, guides):
        """In the denoiser's thread. images: {view: picture}; the same picture only once."""
        t, done = time.perf_counter(), {}
        for img in images.values():
            if id(img) not in done:
                done[id(img)] = self.denoiser(img, guides)
        return {k: done[id(img)] for k, img in images.items()}, 1000 * (time.perf_counter() - t)

    def _clean(self, cache):
        """Denoise the views on screen; _show_clean draws them."""
        images = {i: self._image(i, cache) for i in self._pictures()}
        if any(img is None for img in images.values()):
            return
        self._clean_next = (images, self._guides(), cache, self.shown_film)
        self._start_clean()

    def _start_clean(self):
        if self._clean_next and not self._cleaning:
            (images, guides, cache, film), self._clean_next = self._clean_next, None
            future = self._cleaner.submit(self._denoise, images, guides)
            self._cleaning = (future, cache, film)
            # Not from _denoise itself: the result isn't there yet when that ends, and a
            # window that looked too early would wait for ever.
            future.add_done_callback(lambda _: self.cleaned.emit())

    def _show_clean(self):
        if not self._cleaning or not self._cleaning[0].done():
            return
        (future, cache, film), self._cleaning = self._cleaning, None
        try:
            clean, self.denoise_ms = future.result()
        except Exception as e:
            self.denoiser.problem = str(e)
            self._clean_next = None
            self.denoise_action.setEnabled(False)
            self.denoise_action.setToolTip("Not available: %s" % e)
            self.statusBar().showMessage("Denoise: %s" % e, 15000)
            self.dirty = True       # as rendered, then
            return
        # Not when it was switched off, or the look on screen is for another film by now.
        if self.denoising() and film == self.shown_film and self._draw(cache, False, clean):
            if self.displays.look.approximate:
                self._exact.start()
        self._start_clean()

    def recompute(self):
        self.dirty = False
        t0 = time.perf_counter()
        # Adjustments moved to lights are done with once every pass shows them.
        now = time.time()
        self.carry = [c for c in self.carry if now - c["since"] < 30 and any(
            (t is None and r.session and not r.session.client) or
            (t is not None and (r.msg["editId"] if r.msg else 0) < t)
            for r in self.live_runs() for t in [c["targets"].get(r.name, 0)])]
        self._drawn += 1
        self.still = None
        if self.denoising() and self._pictures():
            self._clean({})
            self.comp_ms = 1000 * (time.perf_counter() - t0)
        elif self._draw({}, False):
            self.comp_ms = 1000 * (time.perf_counter() - t0)
            if self.displays.look.approximate:
                self._exact.start()

    def _draw_exact(self):
        """The same picture once more, without the display table's small errors.
        Not while a pass renders: it needs the same cores, and the window would
        stand still for it. The last image starts the timer again."""
        if self.dirty or self.canvas._mode or self._cleaning:    # still moving
            self._exact.start()
        elif self.shown and all(r.msg and r.msg["converged"] for r in self.live_runs()):
            self._draw(self.shown["linear"], True, self.shown["clean"])

    def _draw(self, cache, exact, clean=None):
        """Show the view (and the wipe's) from the linear images in cache, which
        it fills as needed. clean: the denoised ones to show instead, by view.
        False when there is nothing to show (yet)."""
        if clean is not None and not (self._pictures() and all(i in clean for i in self._pictures())):
            return False    # the view was changed meanwhile: its own picture is there or on the way
        self.stats = None

        def view(i):
            if i < 3:
                img = self._image(i, cache) if clean is None else clean[i]
                return None if img is None else self.displays.look.rgb8(img, self.exposure, exact)
            a, b = self._image(2 if i == 3 else 0, cache), self._image(1, cache)
            if a is None or b is None:
                return None
            heat, self.stats = comp.difference(a, b)
            return np.ascontiguousarray((heat * 255.0 + 0.5).astype(np.uint8))

        out = view(self.view)
        if out is None:
            return False
        self.canvas.wipe = None
        if self.wipe_view is not None:
            other = view(self.wipe_view)
            if other is not None and other.shape == out.shape:
                f = self.wipe_slider.value() / 1000.0
                x = int(round(f * out.shape[1]))
                out = out.copy()
                out[:, x:] = other[:, x:]
                self.canvas.wipe = f
        self.shown = {"linear": cache, "clean": clean, "display": out, "exact": exact or not self.displays.look.approximate}
        self.canvas.show_rgb8(out)
        return True

    def update_status(self):
        bits = []
        if self.still:
            bits.append("Developed still (Esc: live)")
        elif self._developing:
            bits.append("Developing\u2026")
        elif self._develop_wanted:
            bits.append("Develops when the passes are done")
        if self._making or self.film != self.shown_film:
            bits.append("Changing to %s\u2026" % (self._making[0].title if self._making else self.look.title))
        states = []
        for r in self.runs:
            s, text = r.session, "off"
            if s and s.state == "running" and r.msg:
                done = r.msg["converged"]
                text = "%d spp%s" % (r.msg["spp"], ", done" if done else "")
                states.append("Done" if done else "Rendering")
            elif s and s.state == "failed":
                text = "servers keep ending (F5)"
                states.append("Failed")
                bits.append("%s: %s" % (r.name, text))
            elif s:
                text = "starting" if s.state in ("starting", "ended") else s.state
                states.append("Starting")
            self._set_text(self.pass_rows[r.name].info, text)
        flat = [r.name for r in self.runs if r.session and r.no_alpha]
        if flat:
            bits.append("%s covers the passes below: this Punk Ray can't hide the dome (needs patch 196)" % ", ".join(flat))
        if self.stats:
            bits.append("difference: max %.2g, mean %.2g, %.1f%% of pixels over %.0f%%" % (
                self.stats["max"], self.stats["mean"], 100 * self.stats["over"], 100 * self.stats["threshold"]))
        image = self.canvas.image
        for name, text in (
                ("Status", next((t for t in ("Failed", "Starting", "Rendering", "Done") if t in states), "No live pass")),
                ("Size", "%d x %d" % (image.width(), image.height()) if image is not None else None),
                ("Frame", "%g" % self.frame if self.frame is not None else None),
                ("Edit to image", "%.0f ms" % self.last_ms if self.last_ms is not None else None),
                ("Comp", "%.0f ms" % self.comp_ms if self.comp_ms is not None else None),
                ("Denoise", "off" if not self.denoising() else
                 "%.0f ms (%s)" % (self.denoise_ms, self.denoiser.on) if self.denoise_ms is not None else None)):
            self._set_text(self.facts[name], text or "\u2013")
        text = "    ".join(bits)
        self._set_text(self.status, text)

    @staticmethod
    def _set_text(w, text):
        if text != w.text():
            w.setText(text)

    # -- camera --------------------------------------------------------------
    def _sessions(self):
        return [r.session for r in self.runs if r.session]

    def _pivot(self):
        if self.pivot_distance is None:
            d = 10.0
            for s in self._sessions():
                try:
                    depth = s.read(("depth",))[0]["depth"][..., 0]
                    h, w = depth.shape
                    mid = depth[h // 2 - 2:h // 2 + 3, w // 2 - 2:w // 2 + 3]
                    mid = mid[np.isfinite(mid) & (mid > 0)]
                    if mid.size:
                        d = float(np.median(mid))
                        break
                except Exception:
                    pass
            self.pivot_distance = d
        return self.matrix[3, :3] - self.matrix[2, :3] * self.pivot_distance

    def view_moved(self):
        """Is the view somewhere else than the camera?"""
        return self.matrix is not None and self.home is not None and not np.array_equal(self.matrix, self.home)

    def go_to_camera(self, path):
        """Look through a camera, from its own place."""
        if path != str(self.camera):
            self.set_shot_camera(path)
        elif self.view_moved():
            self.reset_camera()

    def lock_view(self, on, path=None):
        """Keep the view at the camera: the mouse doesn't move it."""
        if on:
            self.unlock_camera(False)
            self.go_to_camera(path or str(self.camera))
        self.state.lock_view = bool(on)
        self._mark_camera()
        self._save_timer.start(400)

    def unlock_camera(self, on, path=None):
        """The padlock. Open, moving the view moves the shot's camera. It opens at
        the camera's own place, and closes when another camera is chosen."""
        self.save_camera()
        if on:
            self.go_to_camera(path or str(self.camera))
            if self.state.lock_view:
                self.lock_view(False)
        self.unlocked = bool(on)
        self.padlock.blockSignals(True)
        self.padlock.setChecked(bool(on))
        self.padlock.blockSignals(False)
        self.padlock.update()

    def save_camera(self):
        """With the padlock open: write where the view is to the lighting layer, as the camera's place."""
        self._camera_save.stop()
        if not self.unlocked or not self.view_moved():
            return
        self._remember()
        try:
            passes.set_camera_matrix(self.stage, str(self.camera), Gf.Matrix4d(*[float(v) for v in self.matrix.reshape(16)]),
                                     self.frame)
        except Exception as e:
            self.statusBar().showMessage("Camera not moved: %s" % e, 10000)
        self.home = self._camera_home()
        self.matrix = self.home.copy()
        self.sync_sessions()     # the layer first: the picture stays where it is
        for s in self._sessions():
            s.set_camera(matrix=None)
        if not self._layer_save.isActive():
            self._layer_save.start(400)

    def set_shot_camera(self, path):
        """Look through another of the shot's cameras, from where it stands."""
        if not path or path == str(self.camera):
            return
        self.unlock_camera(False)
        self.camera = path
        self.home = self._camera_home()
        self.matrix = self.home.copy()
        self.up = np.array([0, 0, 1.0] if UsdGeom.GetStageUpAxis(self.stage) == "Z" else [0, 1.0, 0])
        self.pivot_distance = None
        for s in self._sessions():
            s.set_camera(matrix=None, path=path)
        self.camera_box.setCurrentIndex(self.camera_box.findData(path))
        self._mark_camera()
        self.props.camera.refresh(self)
        self.state.camera = path
        self._save_timer.start(400)

    def reset_camera(self):
        """Back to the camera prim's own transform."""
        if self.home is None:
            return
        self.save_camera()
        self.matrix = self.home.copy()
        self.pivot_distance = None
        for s in self._sessions():
            s.set_camera(matrix=None)

    def on_drag(self, mode, dx, dy):
        if self.matrix is None:
            return
        if self.state.lock_view:
            self.statusBar().showMessage("The view is held at the camera: right-click the camera to let it go", 4000)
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
        m = [float(v) for v in self.matrix.reshape(16)]
        for s in self._sessions():
            s.set_camera(matrix=m)
        if self.unlocked and not self.canvas._mode:
            self._camera_save.start(400)

    def on_drag_changed(self, dragging):
        if self.matrix is None or (dragging and self.state.lock_view):
            return
        if dragging:
            self._pivot()
        for s in self._sessions():
            s.set_drag(dragging)
        if not dragging:
            self.save_camera()

    def keyPressEvent(self, e):
        k = e.key()
        if k == QtCore.Qt.Key_R:
            self.reset_camera()
        elif k in (QtCore.Qt.Key_Left, QtCore.Qt.Key_Right):
            n = 10 if e.modifiers() & QtCore.Qt.ShiftModifier else 1
            self.step_frame(-n if k == QtCore.Qt.Key_Left else n)
        elif k in (QtCore.Qt.Key_Home, QtCore.Qt.Key_End):
            self.step_frame(-1e9 if k == QtCore.Qt.Key_Home else 1e9)
        elif k == QtCore.Qt.Key_Escape:
            self._develop_wanted = False
            self.dirty = True
        elif k == QtCore.Qt.Key_D and not self.denoiser.problem:
            self.set_denoise(not self.state.denoise)
        elif k == QtCore.Qt.Key_F5:
            self.sync_sessions(restart=True)
        elif k in (QtCore.Qt.Key_Plus, QtCore.Qt.Key_Equal, QtCore.Qt.Key_Minus):
            self.exp_spin.setValue(self.exposure + (-0.5 if k == QtCore.Qt.Key_Minus else 0.5))
        elif QtCore.Qt.Key_1 <= k <= QtCore.Qt.Key_5:
            self.view_box.setCurrentIndex(k - QtCore.Qt.Key_1)
        else:
            super().keyPressEvent(e)

    def closeEvent(self, e):
        self.timer.stop()
        self.save_camera()
        self.save_layer()
        self._exact.stop()
        self._maker.shutdown(wait=False)
        self._clean_next = None
        self._cleaner.shutdown(wait=True)
        self.denoiser.close()
        self._save_timer.stop()
        try:
            self.state.save(self.state_path)
        except OSError:
            pass
        for r in self.runs:
            self._drop_notifier(r)
            if r.session:
                r.session.close()
                r.session = None
        super().closeEvent(e)


def run(window):
    import signal
    app = QtWidgets.QApplication.instance()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: window.close())
    window.show()
    rc = app.exec() if hasattr(app, "exec") else app.exec_()
    window.close()
    return rc
