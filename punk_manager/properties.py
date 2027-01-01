"""The Properties panel: the settings of the selected layer (ARCHITECTURE.md 4.9, 4.13).

Each setting is a Param: keyframe diamond, icon, name, control, value. They are
in Sections; a closed section shows its values.
"""
import re

from . import layers, passes, theme
from .theme import QtCore, QtGui, QtWidgets, Qt


def srgb(v, back=False):
    """Linear to sRGB for a colour on screen, or back."""
    if back:
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    return 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


def _quiet(w, go, v):
    w.blockSignals(True)
    go(v)
    w.blockSignals(False)


class Param(QtWidgets.QWidget):
    """One setting. control: what is between its name and its value."""

    key = QtCore.Signal()         # its diamond was clicked

    def __init__(self, title, icon, tip, control=(), value=None, keys=False):
        super().__init__()
        self.title, self.wanted, self.found = title, True, True
        self.setFixedHeight(theme.SIZE["row-property"])
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(14, 0, 14, 0)
        row.setSpacing(8)
        self.diamond = theme.IconButton("ui/key-none", size=(13, 24), checkable=False)
        keep = self.diamond.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self.diamond.setSizePolicy(keep)
        self.diamond.setVisible(keys)
        self.diamond.clicked.connect(lambda *_: self.key.emit())
        row.addWidget(self.diamond)
        row.addWidget(theme.Picture(icon))
        self.name = theme.label(title, "muted")
        self.name.setFixedWidth(98)
        row.addWidget(self.name)
        for w in control:
            row.addWidget(w, 1 if w.sizePolicy().horizontalPolicy() == QtWidgets.QSizePolicy.Expanding else 0)
        if not any(w.sizePolicy().horizontalPolicy() == QtWidgets.QSizePolicy.Expanding for w in control):
            row.addStretch(1)
        self.value = value or theme.label()
        if value is None:
            self.value.setMinimumWidth(58)
            self.value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self.value)
        self.controls = list(control) + ([value] if value else [])
        theme.describe(self, title, tip)
        for w in self.controls:
            theme.describe(w, title, tip)

    def text(self):
        return self.value.text()

    def want(self, on):
        """Does the selected layer have this setting?"""
        self.wanted = bool(on)
        self.setHidden(not (self.wanted and self.found))

    def find(self, text):
        self.found = text in self.title.lower()
        self.want(self.wanted)

    def show_key(self, times, frame, can=True):
        """times: the frames with a key, if any."""
        here = frame is not None and any(abs(t - frame) < 1e-6 for t in times)
        self.diamond.set_icons("ui/key-here" if here else "ui/key-other" if times else "ui/key-none")
        self.diamond.setEnabled(can)
        theme.describe(self.diamond, "Key on %s" % self.title, "Animated in several steps: it can't be changed here." if not can else
                       "Takes the key on this frame away. Renders again." if here else
                       "Sets a key on this frame. Changes then set keys too.")


class NumberParam(Param):
    """A slider and its number. spin is the value, whichever of the two is moved."""

    edited = QtCore.Signal(float)
    dragging = QtCore.Signal(bool)

    def __init__(self, title, icon, tip, spin, slider, before=(), keys=True):
        self.spin, self.slider = spin, slider
        super().__init__(title, icon, tip, list(before) + [slider], spin, keys)
        spin.valueChanged.connect(self._spun)
        slider.valueChanged.connect(spin.setValue)
        for w in (spin, slider):
            w.dragging.connect(self.dragging)

    def _spun(self, v):
        self.slider.setValue(v)
        self.edited.emit(v)

    def show_value(self, v):
        if not self.spin.hasFocus():      # not under what is being typed
            _quiet(self.spin, self.spin.setValue, v)
            self.spin._fit()
        self.slider.setValue(self.spin.value())

    def enable(self, on):
        self.spin.setEnabled(on)
        self.slider.setEnabled(on)


class ColorParam(Param):
    def __init__(self, title, icon, tip, keys=True):
        self.swatch = theme.Swatch()
        super().__init__(title, icon, tip, [self.swatch], keys=keys)

    def show_color(self, rgb, mark=""):
        self.swatch.set_color(rgb)
        self.value.setText(mark + self.swatch.name())


class TickParam(Param):
    def __init__(self, title, icon, tip, keys=False):
        self.tick = theme.tick()
        super().__init__(title, icon, tip, [self.tick], keys=keys)
        self.tick.toggled.connect(lambda on: self.show_on(on))
        self.show_on(False)

    def show_on(self, on, text=None):
        _quiet(self.tick, self.tick.setChecked, bool(on))
        self.tick.update()
        self.value.setText(text or ("On" if on else "Off"))


class Fact(Param):
    """Something to read, not to change."""

    def __init__(self, title, tip=""):
        super().__init__(title, None, tip)
        self.layout().itemAt(0).widget().hide()
        self.layout().itemAt(1).widget().hide()
        keep = self.diamond.sizePolicy()
        keep.setRetainSizeWhenHidden(False)
        self.diamond.setSizePolicy(keep)


def _short(text):
    """A value without the zeros after its point."""
    return re.sub(r"(\.\d*?)0+(?!\d)", lambda m: "" if m.group(1) == "." else m.group(1), text)


class Section(QtWidgets.QWidget):
    """Settings that belong together, under a header that opens and closes them."""

    def __init__(self, title, params=(), is_open=True, more=()):
        super().__init__()
        self.params, self.more, self.is_open, self.finding = list(params), list(more), is_open, False
        self.wanted = True
        col = QtWidgets.QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        col.addWidget(theme.line())
        self.head = QtWidgets.QWidget()
        self.head.setFixedHeight(theme.SIZE["row-section"])
        row = QtWidgets.QHBoxLayout(self.head)
        row.setContentsMargins(14, 0, 14, 0)
        row.setSpacing(8)
        self.fold = theme.chevron(is_open)
        self.fold.clicked.connect(self.open)
        self.title = theme.label(title, "section")
        self.values = theme.Elided(align=Qt.AlignRight)
        for w in (self.fold, self.title):
            row.addWidget(w)
        row.addWidget(self.values, 1)
        theme.describe(self.fold, title, "Opens or closes this section.")
        self.head.installEventFilter(self)
        col.addWidget(self.head)
        self.body = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(self.body)
        box.setContentsMargins(0, 0, 0, 8)
        box.setSpacing(0)
        for w in self.params + self.more:
            box.addWidget(w)
        col.addWidget(self.body)
        self.update_shown()

    def eventFilter(self, obj, e):
        if obj is self.head and e.type() == QtCore.QEvent.MouseButtonPress and e.button() == Qt.LeftButton:
            self.open(not self.is_open)
            return True
        return False

    def open(self, on):
        self.is_open = bool(on)
        self.update_shown()

    def find(self, text):
        self.finding = bool(text)
        for p in self.params:
            p.find(text)
        for w in self.more:
            w.setHidden(self.finding)
        self.update_shown()

    def update_shown(self):
        shown = self.is_open or self.finding
        self.fold.setChecked(shown)
        self.body.setVisible(shown)
        self.values.setText("" if shown else ", ".join(_short(p.text()) for p in self.params if p.wanted and p.text()))
        self.setHidden(not (self.wanted and (any(p.wanted and p.found for p in self.params) or (self.more and not self.finding))))


def _holder(*widgets):
    """Buttons or text in the lines of a section."""
    w = QtWidgets.QWidget()
    row = QtWidgets.QHBoxLayout(w)
    row.setContentsMargins(14, 6, 14, 2)
    row.setSpacing(8)
    for x in widgets:
        row.addWidget(x)
    if not any(isinstance(x, QtWidgets.QLabel) for x in widgets):
        row.addStretch(1)
    return w


class Group(QtWidgets.QWidget):
    """The sections for one kind of layer."""

    def add(self, *sections):
        self.sections = list(sections)
        col = QtWidgets.QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        for s in sections:
            col.addWidget(s)

    def find(self, text):
        for s in self.sections:
            s.find(text)

    def update_shown(self):
        for s in self.sections:
            s.update_shown()


class CompEditor(Group):
    """What is done to a light's image in the comp. It acts through the layer's row."""

    def __init__(self):
        super().__init__()
        self.row = None
        self.exposure = NumberParam("Exposure", "parameters/exposure",
                                    "Light added or taken away in the comp, in stops. Doesn't render again.",
                                    theme.Number(signed=True), theme.Slider(-6, 6, 0.0, 0.1), keys=False)
        self.spin = self.exposure.spin
        self.exposure.edited.connect(lambda v: self.row.set_stops(v))
        self.tint = ColorParam("Tint", "parameters/tint", "", keys=False)
        self.tint.swatch.clicked.connect(lambda *_: self.pick())
        self.to_light = theme.button("To light")
        theme.describe(self.to_light, "To light", "Moves this exposure and tint onto the light itself. Renders again.")
        self.split = theme.button("Split")
        self.split.setCheckable(True)
        theme.describe(self.split, "Split into parts", "Diffuse, specular, refraction, volume and what is seen directly "
                       "become layers of their own. Renders again.")
        self.reset = theme.button("Reset", go=lambda: self.row.reset())
        theme.describe(self.reset, "Reset", "Takes the comp's changes off this layer.")
        self.add(Section("In the comp", [self.exposure, self.tint], more=[_holder(self.to_light, self.split, self.reset)]))
        self.film = False

    def set_film(self, on):
        """On film a tint is further from what the light would do."""
        self.film = on
        tip = "Colour added in the comp. Doesn't render again." + (
            " On film this is only roughly what the light would do: To light shifts the colour a little." if on else "")
        for w in (self.tint, self.tint.swatch):
            theme.describe(w, "Tint", tip)

    def sync(self):
        if self.row is None:
            return
        l = self.row.layer
        self.exposure.show_value(l.stops)
        k = max(1.0, *l.tint)
        self.tint.show_color([v / k for v in l.tint], "\u2248 " if self.film else "")
        self.to_light.setVisible(bool(l.lights))
        self.to_light.setEnabled(l.stops != 0.0 or tuple(l.tint) != (1.0, 1.0, 1.0))
        self.split.setVisible(bool(l.parts))
        _quiet(self.split, self.split.setChecked, l.split)
        self.reset.setEnabled(l.adjusted())
        self.update_shown()

    def pick(self):
        t = self.row.layer.tint
        c = QtWidgets.QColorDialog.getColor(QtGui.QColor.fromRgbF(*[min(1.0, v) for v in t]), self, "Tint")
        if c.isValid():
            self.row.set_tint((c.redF(), c.greenF(), c.blueF()))


class LightEditor(Group):
    """The settings of a light itself (4.9). It shows what is on the stage and
    asks the window for changes; every change is rendered."""

    edit = QtCore.Signal(str, str, object)    # light, setting, value
    editing = QtCore.Signal(bool)             # one change in many steps begins, ends
    dragging = QtCore.Signal(bool)            # the same, while a number is dragged
    key = QtCore.Signal(str, str)             # light, setting: its diamond was clicked

    TIPS = {"exposure": "The light's own exposure, in stops.", "intensity": "Strength of the light itself.",
            "color": "Colour of the light itself.", "temperature": "Colour temperature, times the colour. Used when it is ticked.",
            "width": "Width of the light.", "height": "Height of the light.", "radius": "Radius of the light.",
            "length": "Length of the light.", "angle": "How wide the light is in the sky: larger is softer.",
            "normalize": "The same light whatever its size."}

    def __init__(self):
        super().__init__()
        self.path, self.values = None, {}
        self.numbers, self.rows = {}, {}      # setting: its Numbers, its Params
        N, S = theme.Number, theme.Slider

        def number(name, title, icon, tip, spin, slider, before=()):
            p = NumberParam(title, "parameters/" + icon, tip + " Renders again.", spin, slider, before)
            p.edited.connect(lambda _v: self._number(name))
            p.dragging.connect(self.editing)
            p.dragging.connect(self.dragging)
            p.key.connect(lambda: self.key.emit(self.path, name))
            self.numbers.setdefault(name, []).append(spin)
            self.rows.setdefault(name, []).append(p)
        T = self.TIPS
        number("exposure", "Exposure", "exposure", T["exposure"], N(-30, 30, signed=True), S(-10, 10, 0.0, 0.1, grow=True))
        number("intensity", "Intensity", "intensity", T["intensity"], N(0, 1e9, decimals=3, ratio=True), S(0, 100, 1.0, 1.0, True))
        self.use_temperature = theme.tick()
        number("temperature", "Temperature", "temperature", T["temperature"], N(1000, 10000, 20, 0, " K"),
               S(1000, 10000, 6500, 100, decimals=0), [self.use_temperature])
        theme.describe(self.use_temperature, "Use the temperature", "Off: only the colour counts. Renders again.")
        for name in ("width", "height", "radius", "length"):
            number(name, name.capitalize(), name, T[name], N(0, 1e9, decimals=3, ratio=True),
                   S(0, 10, 0.5 if name == "radius" else 1.0, 0.1, True, 3))
        number("angle", "Angle", "angle", T["angle"], N(0, 360, 0.05, 2, "\u00b0"), S(0, 10, 0.53, 0.1, True))
        for i, axis in enumerate("XYZ"):
            number("translate", "Position " + axis, "position-" + axis.lower(), "Inside the light's parent.",
                   N(-1e9, 1e9, 0.01, 3), S(-10, 10, 0.0, 0.1, True, 3))
        for axis in "XYZ":
            number("rotate", "Rotation " + axis, "rotation", "Degrees about %s, inside the light's parent." % axis,
                   N(-36000, 36000, 0.5, 2, "\u00b0"), S(-180, 180, 0.0, 1.0, True))
        self.color = ColorParam("Colour", "parameters/colour", T["color"] + " Renders again.")
        self.color.swatch.clicked.connect(self._pick)
        self.normalize = TickParam("Normalise", "parameters/normalise", T["normalize"] + " Renders again.", True)
        for name, p in (("color", self.color), ("normalize", self.normalize)):
            self.rows[name] = [p]
            p.key.connect(lambda name=name: self.key.emit(self.path, name))
        self.normalize.tick.toggled.connect(lambda v: self.edit.emit(self.path, "normalize", v))
        self.use_temperature.toggled.connect(lambda v: self.edit.emit(self.path, "useTemperature", v))
        self.which = theme.Combo()
        theme.describe(self.which, "Light", "The group has more than one light: the one to change.")
        self.which.currentIndexChanged.connect(lambda i: self._show(self.which.itemData(i)))
        self.which_row = _holder(self.which)
        r = self.rows
        self.add(Section("Light", r["exposure"] + r["intensity"] + r["color"] + r["temperature"]),
                 Section("Shape", r["width"] + r["height"] + r["radius"] + r["length"] + r["angle"] + r["normalize"], False),
                 Section("Transform", r["translate"] + r["rotate"], False))
        self.layout().insertWidget(0, self.which_row)

    def show_lights(self, paths):
        """The lights of a group; the one shown stays when it is among them."""
        keep = self.path if self.path in paths else (paths[0] if paths else None)
        self.which.blockSignals(True)
        self.which.clear()
        for p in paths:
            self.which.addItem(p.rsplit("/", 1)[-1], p)
        self.which.setCurrentIndex(self.which.findData(keep))
        self.which.blockSignals(False)
        self.which_row.setVisible(len(paths) > 1)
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
        if self.path is None or not hasattr(win, "light_reach") or not win.stage.GetPrimAtPath(self.path):
            return
        v = self.values = passes.light_values(win.stage, self.path, win.frame, self.values.get("rotate"))
        keys = passes.key_times(win.stage, self.path)
        reach = win.light_reach(self.path) if "translate" in v else 5.0
        for name, rows in self.rows.items():
            shown, fixed = name in v and v[name] is not None, name in v["fixed"]
            for i, p in enumerate(rows):
                p.want(shown)
                p.show_key(keys.get(name, ()), win.frame, not fixed)
                if shown and name in self.numbers:
                    p.enable(not fixed and (name != "temperature" or bool(v.get("useTemperature"))))
                    if name == "translate":
                        p.spin.per_pixel = reach * 0.002
                    p.show_value(v[name][i] if name in ("translate", "rotate") else v[name])
        self.normalize.show_on(v.get("normalize"))
        _quiet(self.use_temperature, self.use_temperature.setChecked, bool(v.get("useTemperature")))
        self.use_temperature.update()
        c = v.get("color") or (1.0, 1.0, 1.0)
        self.color.show_color([srgb(max(0.0, x) / max(1.0, *c)) for x in c])
        self.update_shown()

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
        d = QtWidgets.QColorDialog(QtGui.QColor.fromRgbF(*[srgb(max(0.0, v) / k) for v in was]), self)
        d.setWindowTitle("Colour of " + path.rsplit("/", 1)[-1])
        d.setOption(QtWidgets.QColorDialog.DontUseNativeDialog)
        d.currentColorChanged.connect(lambda c: self.edit.emit(
            path, "color", tuple(k * srgb(v, True) for v in (c.redF(), c.greenF(), c.blueF()))))
        self.editing.emit(True)
        if not (d.exec() if hasattr(d, "exec") else d.exec_()):
            self.edit.emit(path, "color", was)
        self.editing.emit(False)
        d.deleteLater()


class CameraEditor(Group):
    """The camera the shot is seen through: depth of field (4.11), and what the mouse moves (4.12)."""

    edit = QtCore.Signal(str, object)         # setting, value
    dragging = QtCore.Signal(bool)
    key = QtCore.Signal(str)                  # setting: its diamond was clicked

    def __init__(self):
        super().__init__()
        self.values = {}
        self.dof_row = TickParam("Depth of field", "parameters/depth-of-field", "")
        self.dof = self.dof_row.tick
        self.dof.toggled.connect(lambda v: self.edit.emit("dof", v))
        self.focus = theme.Number(0.001, 1e9, 0.01, 3, ratio=True)
        self.focus.setSpecialValueText("\u2013")     # at the lowest: the camera has none
        self.focus_row = NumberParam("Focus", "parameters/focus",
                                     "How far from the camera the picture is sharp, in scene units. Renders again.",
                                     self.focus, theme.Slider(0, 10, None, 0.1, True, 3))
        self.focus_row.edited.connect(lambda v: self.edit.emit("focus", v))
        self.focus_row.dragging.connect(self.dragging)
        self.focus_row.key.connect(lambda: self.key.emit("focus"))
        self.move = TickParam("Move with view", "layers/camera", "Moving the view moves the shot's camera, saved in the lighting "
                              "layer. The picture then has a red border.")
        self.hold = TickParam("Hold view", "layers/camera", "The mouse doesn't move the view away from the camera.")
        self.add(Section("Lens", [self.dof_row, self.focus_row]), Section("View", [self.move, self.hold]))

    def refresh(self, win):
        """Show the camera as it is on the window's stage."""
        prim = win.stage.GetPrimAtPath(str(win.camera)) if win.camera else None
        if not prim:
            return
        v = self.values = passes.camera_values(win.stage, str(win.camera), win.frame)
        self.dof_row.show_on(v["dof"], "f/%.3g" % v["fstop"] if v["dof"] and v["fstop"] else None)
        self.dof.setEnabled(not v["lens"])
        for w in (self.dof_row, self.dof):
            theme.describe(w, "Depth of field", "This camera has a lens file: its blur is the lens's own." if v["lens"] else
                           "Blurs what is out of focus. Renders again.")
        self.focus_row.enable(v["dof"])
        self.focus_row.show_key(passes.key_times(win.stage, str(win.camera)).get("focus", ()), win.frame, bool(v["focus"]))
        self.focus_row.show_value(v["focus"])
        self.move.show_on(win.unlocked)
        self.move.tick.setEnabled(passes.camera_movable(win.stage, str(win.camera)))
        self.hold.show_on(win.state.lock_view)
        self.update_shown()


class PassEditor(Group):
    """How the render is going."""

    FACTS = {"Status": "What the render servers of all live passes are doing.", "Size": "Of the picture, in pixels.",
             "Frame": "", "Edit to image": "From the last change to its first image.",
             "Comp": "Time to put the picture together.", "Denoise": "Time to clean the picture."}

    def __init__(self):
        super().__init__()
        self.facts = {name: Fact(name, tip) for name, tip in self.FACTS.items()}
        self.prims = theme.label("", "small")
        self.prims.setWordWrap(True)
        self.prims.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.restart = theme.button("Restart")
        theme.describe(self.restart, "Restart", "Starts new render servers.", "F5")
        self.add(Section("Render", list(self.facts.values()), more=[_holder(self.restart)]),
                 Section("Prims", more=[_holder(self.prims)]))


class FilmEditor(Group):
    """What Develop puts into a still (4.6)."""

    def __init__(self):
        super().__init__()
        tips = {"grain": "Film grain in the developed still.", "halation": "Red halo around bright areas in the developed still.",
                "sharpness": "The film's own blur in the developed still. It shows from about 2000 pixels wide on 35 mm film."}
        self.effects = {n: TickParam(n.capitalize(), "parameters/" + n, tip) for n, tip in tips.items()}
        for p in self.effects.values():
            p.show_on(True)
        self.develop = theme.button("Develop still")
        self.add(Section("Develop", list(self.effects.values()), more=[_holder(self.develop)]))


class DenoiseEditor(Group):
    def __init__(self):
        super().__init__()
        text = theme.label("The difference views stay as rendered. Fine detail can be smoothed away until more samples are in.", "small")
        text.setWordWrap(True)
        self.add(Section("Denoise", more=[_holder(text)]))


class Properties(QtWidgets.QWidget):
    """The selected layer: what it is, a field to find a value, and its sections."""

    tips_beside = "left"

    def __init__(self):
        super().__init__()
        self.row = None
        self.comp, self.light, self.camera = CompEditor(), LightEditor(), CameraEditor()
        self.render, self.film, self.denoise = PassEditor(), FilmEditor(), DenoiseEditor()
        self.icon = theme.Picture("layers/camera")
        self.title, self.about = theme.label("", "name"), theme.Elided()
        words = QtWidgets.QVBoxLayout()
        words.setSpacing(0)
        words.addWidget(self.title)
        words.addWidget(self.about)
        head = QtWidgets.QHBoxLayout()
        head.setContentsMargins(14, 4, 14, 8)
        head.setSpacing(10)
        head.addWidget(self.icon)
        head.addLayout(words, 1)
        self.search = theme.field("Find a value", self._find)
        theme.describe(self.search, "Find a value", "Shows only the settings with this in their name.")
        box = QtWidgets.QHBoxLayout()
        box.setContentsMargins(14, 0, 14, 8)
        box.addWidget(self.search)
        plain = QtWidgets.QWidget()
        plain.setObjectName("plain")
        col = QtWidgets.QVBoxLayout(plain)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.groups = (self.comp, self.light, self.camera, self.render, self.film, self.denoise)
        for g in self.groups:
            col.addWidget(g)
        col.addStretch(1)
        scroll = theme.Scroll()
        scroll.setWidget(plain)
        all_ = QtWidgets.QVBoxLayout(self)
        all_.setContentsMargins(0, 0, 0, 0)
        all_.setSpacing(0)
        all_.addLayout(head)
        all_.addLayout(box)
        all_.addWidget(scroll, 1)
        self.show_row(None)

    def _find(self, text):
        for g in self.groups:
            g.find(text.strip().lower())

    def refresh(self, win):
        """Show the camera and the light as they are on the window's stage."""
        self.camera.refresh(win)
        self.light.refresh(win)

    def show_row(self, row):
        """row: one of layers' rows, or None."""
        self.row = row
        key = row.key if row is not None else None
        layer = isinstance(row, layers.LayerRow)
        kind = None if layer or row is None else key[0]
        self.comp.row = row if layer else None
        for g, on in ((self.comp, layer), (self.camera, kind == "camera"), (self.render, kind == "pass"),
                      (self.film, key == ("effect", "film")), (self.denoise, key == ("effect", "denoise"))):
            g.setVisible(on)
        if kind == "pass":
            self.render.prims.setText(row.prims.replace(", ", "\n"))
        self.light.show_lights(row.layer.lights if layer else [])
        self.icon.setVisible(row is not None)
        self.sync()

    def sync(self):
        """The header and the comp settings, after a change to the selected row."""
        row = self.row
        self.title.setText(row.name.text() if row is not None else "Nothing selected")
        self.about.setText(row.desc.text() if row is not None else "Click a layer to see its settings")
        if row is not None:
            self.icon.set_icon(row.icon.name)
        self.comp.sync()
