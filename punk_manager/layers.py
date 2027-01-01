"""The rows of the layers (ARCHITECTURE.md 4.13, 4.14).

Render layers are in the timeline: each opens to its lights, a light to groups of
values, a group to the values. Effects are there too, above what they change. Cameras
are in the list at the left, or in the timeline when that is hidden.
"""
from . import passes, theme, timeline
from .theme import QtCore, QtGui, QtWidgets, Qt

LIGHTS = {"RectLight": ("Rect light", "rect-light"), "DistantLight": ("Distant light", "distant-light"),
          "DomeLight": ("Dome light", "dome-light"), "DomeLight_1": ("Dome light", "dome-light"),
          "SphereLight": ("Sphere light", "sphere-light"), "DiskLight": ("Disk light", "disk-light"),
          "CylinderLight": ("Cylinder light", "cylinder-light")}
PART_ICONS = {"Diffuse": "layers/part-diffuse", "Specular": "layers/part-specular", "Refraction": "layers/part-refraction",
              "Volume": "layers/part-volume", "Seen directly": "layers/part-direct"}      # comp.PARTS
EFFECT_ICONS = {"film": "layers/film", "denoise": "parameters/denoise-strength"}
# How each number is dragged and written, here and in Properties.
NUMBERS = {"exposure": dict(low=-30, high=30, signed=True), "intensity": dict(low=0, high=1e9, decimals=3, ratio=True),
           "temperature": dict(low=1000, high=10000, per_pixel=20, decimals=0, suffix=" K"),
           "angle": dict(low=0, high=360, per_pixel=0.05, suffix="\u00b0"),
           "translate": dict(low=-1e9, high=1e9, per_pixel=0.01, decimals=3),
           "rotate": dict(low=-36000, high=36000, per_pixel=0.5, suffix="\u00b0"),
           "focus": dict(low=0.001, high=1e9, per_pixel=0.01, decimals=3, ratio=True)}
NUMBERS.update({n: dict(low=0, high=1e9, decimals=3, ratio=True) for n in ("width", "height", "radius", "length")})
LIGHT_VALUES = ("exposure", "intensity", "color", "temperature", "width", "height", "radius", "length", "angle")
PLACE = ("translate", "rotate")
SETTINGS = {"exposure": ("Exposure", "exposure"), "intensity": ("Intensity", "intensity"), "color": ("Colour", "colour"),
            "temperature": ("Temperature", "temperature"), "useTemperature": ("Use temperature", "temperature"),
            "normalize": ("Normalise", "normalise"), "width": ("Width", "width"), "height": ("Height", "height"),
            "radius": ("Radius", "radius"), "length": ("Length", "length"), "angle": ("Angle", "angle"),
            "translate": ("Position", "position"), "rotate": ("Rotation", "rotation"), "focus": ("Focus", "focus"),
            "fstop": ("F-stop", "f-stop"), "focal": ("Focal length", "focal-length")}


def light_about(stage, lights):
    """(what a light group is, its icon)."""
    if not lights:
        return "Not in a group", "layers/no-group"
    prim = stage.GetPrimAtPath(lights[0])
    kind, icon = LIGHTS.get(str(prim.GetTypeName()), ("Light", "rect-light"))
    if len(lights) > 1:
        kind, icon = "%d lights" % len(lights), "light-group"
    else:
        v = passes.light_values(stage, lights[0])
        if v.get("useTemperature") and v.get("temperature"):
            kind += ", %.0f K" % v["temperature"]
    return kind, "layers/" + icon


def _lower(text):
    return text[:1].lower() + text[1:] if text[1:2].islower() else text


def _quiet(w, go, v):
    w.blockSignals(True)
    go(v)
    w.blockSignals(False)


def _keep_room(w, shown):
    """Hide a widget and keep its place: the columns stay under each other."""
    keep = w.sizePolicy()
    keep.setRetainSizeWhenHidden(True)
    w.setSizePolicy(keep)
    if not shown:       # shown before it has a parent it would be a window
        w.hide()
    return w


class Line(QtWidgets.QWidget):
    """One line of the timeline: the columns at the left, its frames at the right."""

    unfold = QtCore.Signal(object, bool)      # its key: the chevron was clicked

    def columns(self, span, depth=0, left=(), folds=False, is_open=False, label=None, trims=False):
        """Lay out: left are the widgets of the first columns. Returns where the name and the values go."""
        self.setFixedHeight(theme.SIZE["row-tl"])
        names = QtWidgets.QWidget()
        names.setFixedWidth(theme.SIZE["timeline-names"])
        box = QtWidgets.QHBoxLayout(names)
        box.setContentsMargins(8, 0, 8, 1)
        box.setSpacing(6)
        for w, width in zip(list(left) + [None] * (4 - len(left)), (18, 18, 14, 18)):
            w = w or QtWidgets.QWidget()
            w.setFixedWidth(width)
            box.addWidget(w)
        if depth:
            box.addSpacing(18 * depth)
        self.fold = theme.chevron(is_open)
        theme.describe(self.fold, "Open or close", "Shows what is in here.")
        self.fold.clicked.connect(lambda on: self.unfold.emit(self.key, on))
        box.addWidget(_keep_room(self.fold, folds))
        self.track = timeline.Track(span, label, trims)
        both = QtWidgets.QHBoxLayout(self)
        both.setContentsMargins(0, 0, 0, 0)
        both.setSpacing(0)
        both.addWidget(names)
        both.addWidget(self.track, 1)
        return box

    def paint_line(self, selected, layer):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), theme.color("selected" if selected else "chrome" if layer else "row-nested"))
        p.fillRect(0, self.height() - 1, self.width(), 1, theme.color("line"))
        theme.draw_focus(p, self)


class Label(QtWidgets.QWidget):
    """The label colour of a layer."""

    def __init__(self, color):
        super().__init__()
        self.color = color

    def paintEvent(self, _e):
        if self.color:
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QtGui.QColor(self.color))
            p.drawRoundedRect(QtCore.QRectF(1, (self.height() - 12) / 2.0, 12, 12), 2, 2)


class Row(Line):
    """One layer, or one light of a render layer."""

    changed = QtCore.Signal()
    picked = QtCore.Signal(object)            # its key: the row was clicked
    opened = QtCore.Signal(object)            # double-clicked
    menu = QtCore.Signal(object, object)      # its key, where: right-clicked
    solo = False

    def __init__(self, key, name, icon, span=None, value=None, tint=None, ticked=True, solos=False, depth=0,
                 label=None, number=None, folds=False, is_open=False, trims=False, bar=True):
        """span: the shot's frames when the row is in the timeline. value, tint: widgets at the right."""
        super().__init__()
        self.key, self.selected, self.about, self.track = key, False, "", None
        self.setFocusPolicy(Qt.TabFocus)
        self.on = theme.IconButton("ui/eye-off", "ui/eye-on", (18, 22)) if span else theme.tick()
        self.on.setChecked(True)
        _keep_room(self.on, ticked)
        theme.describe(self.on, "Show " + name)
        self.icon = theme.Picture(icon)
        self.name = theme.label(name, "tlName" if span else "name")
        self.desc = theme.Elided()
        if span:
            self.solo_button = theme.IconButton("ui/solo-off", "ui/solo-on", (18, 22))
            _keep_room(self.solo_button, solos)
            self.solo_button.clicked.connect(lambda on: self.set_solo(on))
            number = theme.label("" if number is None else str(number), "tlHead")
            number.setAlignment(Qt.AlignCenter)
            box = self.columns(span, depth, (self.on, self.solo_button, Label(label), number), folds, is_open,
                               label if bar else None, trims)
            self.track.lit = self.on.isChecked
            self.on.toggled.connect(lambda _: self.track.update())
            box.addWidget(self.icon)
            box.addWidget(self.name)
            box.addWidget(self.desc, 1)
            if value is not None:
                box.addWidget(value)
            if value is not None or tint is not None:
                tint = tint or QtWidgets.QWidget()
                tint.setFixedWidth(26)
                box.addWidget(tint)
        else:
            self.setFixedHeight(theme.SIZE["row-list"])
            box = QtWidgets.QHBoxLayout(self)
            box.setContentsMargins(16, 0, 16, 0)
            box.setSpacing(10)
            col = QtWidgets.QVBoxLayout()
            col.setSpacing(0)
            col.setContentsMargins(0, 3, 0, 4)
            col.addWidget(self.name)
            col.addWidget(self.desc)
            self.name.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
            box.addWidget(self.on)
            box.addWidget(self.icon)
            box.addLayout(col, 1)
            if value is not None:
                box.addWidget(value)
        theme.describe(self, name)

    def set_about(self, text, tip=""):
        """The description line. A soloed layer says so."""
        self.about = text
        self.desc.setText("Solo, " + _lower(text) if self.solo else text)
        theme.describe(self, self.name.text(), tip or text)

    def set_solo(self, on):
        self.solo = bool(on)
        self.desc.setText("Solo, " + _lower(self.about) if self.solo else self.about)
        _quiet(self.solo_button, self.solo_button.setChecked, self.solo)
        self.solo_button.update()

    def select(self, on):
        if on != self.selected:
            self.selected = on
            self.desc.set_ink("text" if on else "text-muted")     # enough contrast on the lighter grey
            if self.track:
                self.track.selected = on
                self.track.update()
            self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.picked.emit(self.key)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.opened.emit(self.key)

    def contextMenuEvent(self, e):
        self.picked.emit(self.key)
        self.menu.emit(self.key, e.globalPos())

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.picked.emit(self.key)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, _e):
        if self.track:
            self.paint_line(self.selected, True)
            return
        p = QtGui.QPainter(self)
        if self.selected:
            p.fillRect(self.rect(), theme.color("selected"))
        theme.draw_focus(p, self)


class PassRow(Row):
    """One render layer: live or not. Its description has how far the render is."""

    live = QtCore.Signal(str, bool)

    def __init__(self, run, state, span, number, is_open):
        super().__init__(("pass", run.name), run.name, "layers/render-pass", span, solos=True, number=number,
                         label=theme.LABELS[(number - 1) % len(theme.LABELS)], folds=True, is_open=is_open, trims=True)
        self.state = state       # its {"on", "solo", "in", "out"} in the comp's state
        self.prims = ", ".join(run.pdef["prims"]) or "Everything on the stage"
        self.on.setChecked(state.get("on", True))
        theme.describe(self.on, "Live", "In the comp and rendering. Off: its render server is stopped.")
        theme.describe(self.solo_button, "Solo", "Only the soloed render layers are seen. The others stay live.", "S")
        self.track.bounds = (state.get("in"), state.get("out"))
        self.track.trimmed.connect(self._trim)
        super().set_solo(state.get("solo"))
        self.set_info("")
        self.on.toggled.connect(lambda v: self.live.emit(run.name, v))

    def set_info(self, text):
        """What its server does now."""
        text = self.prims + (", " + text if text else "")
        if text != self.about:
            self.set_about(text, "%s\nA render layer. Drag the ends of its bar to trim it." % self.prims)

    def set_solo(self, on):
        self.state["solo"] = bool(on)
        super().set_solo(on)
        self.changed.emit()

    def set_ends(self, a, b):
        """The first and last frame it is seen; None: the shot's."""
        self.track.bounds = (a, b)
        self.track.update()
        self._trim(a, b)

    def _trim(self, a, b):
        for name, v in (("in", a), ("out", b)):
            self.state.pop(name, None)
            if v is not None:
                self.state[name] = v
        self.changed.emit()


class LayerRow(Row):
    """One light in a render layer: on, solo, exposure and tint there. Or one part of a split light."""

    def __init__(self, layer, key, icon, span, label, is_open=False):
        self.layer = layer
        self.spin = theme.Number(signed=True, hot=True)
        theme.describe(self.spin, "Exposure in the comp", "Stops added to this light's image, in this render layer. "
                       "Doesn't render again. Drag sideways, or click to type.")
        self.tint = theme.Swatch()
        self.tint.setFixedHeight(18)
        theme.describe(self.tint, "Tint in the comp", "Colour added to this light's image, in this render layer. Doesn't render again.")
        part = not layer.parts
        super().__init__(key, layer.name, icon, span, self.spin, self.tint, solos=True, depth=2 if part else 1, label=label,
                         folds=not part and (bool(layer.lights) or layer.split), is_open=is_open, bar=False)
        theme.describe(self.on, "In the comp", "Off: this light's image is left out of this render layer. Doesn't render again.")
        theme.describe(self.solo_button, "Solo", "Only the soloed lights of this render layer.", "S")
        self.sync()
        self.on.toggled.connect(self._on)
        self.spin.valueChanged.connect(self.set_stops)
        self.tint.clicked.connect(lambda *_: self.pick_tint())

    def sync(self):
        l = self.layer
        _quiet(self.on, self.on.setChecked, l.on)
        _quiet(self.spin, self.spin.setValue, l.stops)
        self.spin._fit()
        k = max(1.0, *l.tint)
        self.tint.set_color([v / k for v in l.tint])
        self.on.update()
        super().set_solo(l.solo)

    def _on(self, v):
        self.layer.on = v
        self.changed.emit()

    def set_solo(self, on):
        self.layer.solo = bool(on)
        super().set_solo(on)
        self.changed.emit()

    def set_stops(self, v):
        self.layer.stops = float(v)
        self.sync()
        self.changed.emit()

    def set_tint(self, rgb):
        self.layer.tint = tuple(rgb)
        self.sync()
        self.changed.emit()

    def pick_tint(self):
        c = QtWidgets.QColorDialog.getColor(QtGui.QColor.fromRgbF(*[min(1.0, v) for v in self.layer.tint]), self, "Tint")
        if c.isValid():
            self.set_tint((c.redF(), c.greenF(), c.blueF()))

    def reset(self):
        self.layer.reset()
        self.sync()
        self.changed.emit()


class CameraRow(Row):
    """One camera of the shot, with the padlock on the one that is looked through."""

    def __init__(self, path, name, span, number=None, is_open=False):
        self.lock = theme.IconButton("ui/lock", "ui/lock-open", (24, 22))
        super().__init__(("camera", path), name, "layers/camera", span, self.lock, ticked=False, number=number,
                         label=theme.LABELS[7], folds=True, is_open=is_open)


class EffectRow(Row):
    """An effect: on the render layer right under it (name), or on the whole picture (name: None)."""

    switched = QtCore.Signal(object, str, bool)      # name, kind, on

    def __init__(self, win, kind, name, span, label, bounds=(None, None)):
        self.kind, self.target = kind, name
        self.stock = None
        if kind == "film":
            self.stock = theme.MenuButton("", "tl-value", 200)
            self.stock.setFixedHeight(20)
            menu = QtWidgets.QMenu(self.stock)
            menu.aboutToShow.connect(lambda: win.fill_film_menu(menu, name))
            self.stock.setMenu(menu)
            theme.describe(self.stock, "Film stock", "The film it is rendered on, and the print it is shown on.")
        key = ("effect", kind) if name is None else ("effect", name, kind)
        super().__init__(key, kind.capitalize(), EFFECT_ICONS[kind], span, self.stock, label=label,
                         number=None if name is None else "\u2193")
        self.words = "%s %s" % (kind, name or "")
        self.track.bounds = bounds
        theme.describe(self.on, "On", "Off: the effect is left out, and its settings are kept.")
        self.on.toggled.connect(lambda v: self.switched.emit(name, kind, v))


class GroupRow(Line):
    """Values that belong together, such as Transform."""

    def __init__(self, key, text, span, depth, is_open):
        super().__init__()
        self.key, self.text = key, text
        box = self.columns(span, depth, folds=True, is_open=is_open)
        self.track.ground = "row-nested"
        box.addWidget(theme.label(text, "tlText"), 1)
        theme.describe(self, text, "A click on the arrow shows the values. Its diamonds are the keys of all of them.")

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and theme._pos(e).x() < theme.SIZE["timeline-names"]:
            self.unfold.emit(self.key, not self.fold.isChecked())

    def paintEvent(self, _e):
        self.paint_line(False, False)


class ValueRow(Line):
    """One value of a light or a camera itself, with its diamond, and its keys on the line."""

    def __init__(self, win, path, name, span, depth):
        super().__init__()
        self.win, self.path, self.name, self.key = win, path, name, None
        text, icon = SETTINGS[name]
        self.text, self.values, self.camera = text, {}, bool(win.camera_named(path))
        box = self.columns(span, depth)
        self.diamond = theme.IconButton("ui/key-none", size=(13, 22), checkable=False)
        self.diamond.clicked.connect(lambda *_: win.toggle_key(path, name))
        for w in (self.diamond, theme.Picture("parameters/" + icon)):
            box.addWidget(w)
        box.addWidget(theme.label(text, "tlText"), 1)
        self.track.ground = "row-nested"
        self.numbers, self.swatch = [], None
        if name == "color":
            self.swatch = theme.Swatch()
            self.swatch.setFixedSize(40, 18)
            self.swatch.clicked.connect(lambda *_: win.pick_color(path))
            box.addWidget(self.swatch)
        for i in range(3 if name in PLACE else 1 if name in NUMBERS else 0):
            n = theme.Number(hot=True, **NUMBERS[name])
            n.valueChanged.connect(lambda _v: self._edited())
            n.dragging.connect(win._edit_steps)
            n.dragging.connect(win._drag_all)
            self.numbers.append(n)
            box.addWidget(n)
        tip = "Of the %s itself, in all render layers. Renders again." % ("camera" if self.camera else "light")
        theme.describe(self, text, tip + " Drag a diamond to move a key.")
        for i, w in enumerate(self.numbers + ([self.swatch] if self.swatch else [])):
            theme.describe(w, text + (" " + "XYZ"[i] if len(self.numbers) == 3 else ""), tip)

    def refresh(self, v, times):
        """v: the light's or camera's values at this frame."""
        win, name = self.win, self.name
        self.values = v
        here = win.frame is not None and any(abs(t - win.frame) < 1e-6 for t in times)
        fixed = name in v.get("fixed", ())
        self.diamond.set_icons("ui/key-here" if here else "ui/key-other" if times else "ui/key-none")
        self.diamond.setEnabled(not fixed and v.get(name) is not None)
        theme.describe(self.diamond, "Key on " + self.text, "Animated in several steps: it can't be changed here." if fixed else
                       "Takes the key on this frame away. Renders again." if here else "Sets a key on this frame. Changes then set keys too.")
        x = v.get(name)
        if x is None:
            return
        if self.swatch:
            self.swatch.set_color([theme.srgb(max(0.0, c) / max(1.0, *x)) for c in x])
        for n, value in zip(self.numbers, x if name in PLACE else (x,)):
            n.setEnabled(not fixed and (name != "temperature" or bool(v.get("useTemperature"))) and
                         (not self.camera or (name == "focus" and self.path == str(win.camera) and bool(v.get("dof")))))
            if not n.hasFocus():
                _quiet(n, n.setValue, value)
                n._fit()

    def _edited(self):
        value = self.numbers[0].value()
        if self.name in PLACE:
            value = theme.near(self.numbers, self.values[self.name])
        if self.camera:
            self.win.edit_camera(self.name, value)
        else:
            self.win.edit_light(self.path, self.name, value)

    def paintEvent(self, _e):
        self.paint_line(False, False)


class Head(QtWidgets.QWidget):
    """The line over a group of layers in the list at the left: a click folds it."""

    toggled = QtCore.Signal(str, bool)

    def __init__(self, title, count, is_open=True):
        super().__init__()
        self.title, self.is_open = title, is_open
        self.setFixedHeight(30)
        self.setFocusPolicy(Qt.TabFocus)
        box = QtWidgets.QHBoxLayout(self)
        box.setContentsMargins(14, 0, 12, 0)
        box.setSpacing(8)
        box.addWidget(theme.Picture("ui/chevron-open" if is_open else "ui/chevron-closed", 10))
        box.addWidget(theme.label("%s, %d" % (title, count), "small"), 1)
        theme.describe(self, title, "Click to close or open the group.")

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.toggled.emit(self.title, not self.is_open)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.toggled.emit(self.title, not self.is_open)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, _e):
        theme.draw_focus(QtGui.QPainter(self), self)


class Rest(QtWidgets.QWidget):
    """Under the last row: the playhead goes on to the bottom."""

    def __init__(self, span):
        super().__init__()
        box = QtWidgets.QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addSpacing(theme.SIZE["timeline-names"])
        box.addWidget(timeline.Track(span), 1)

    def paintEvent(self, _e):
        QtGui.QPainter(self).fillRect(self.rect(), theme.color("chrome"))


class LayerList(theme.Scroll):
    """Rows, one under the other. span: in the timeline."""

    def __init__(self, win, span=None):
        super().__init__()
        self.win, self.span, self.filter = win, span, ""
        self.places = span is None      # it has the cameras
        self.closed = set()             # group titles of the list at the left
        self.rows, self.pass_rows, self.camera_rows, self.effect_rows = {}, {}, {}, {}      # effects: by kind, or (pass, kind)
        self.items = []                 # timeline: (row, the rows it is in, {path: settings, None: all})
        self.box = QtWidgets.QWidget()
        self.box.setObjectName("timelineRows" if span else "plain")
        self.col = QtWidgets.QVBoxLayout(self.box)
        self.col.setContentsMargins(0, 0, 0, 0)
        self.col.setSpacing(0)
        self.setWidget(self.box)
        if span:
            self.setObjectName("timelineRows")
            self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)     # the ruler above stays over the bars
        else:
            self.tips_beside = "right"

    def every(self):
        return [r for rows in (self.camera_rows, self.effect_rows, self.rows, self.pass_rows) for r in rows.values()]

    def _add(self, rows, key, row, within=(), holds=None):
        win = self.win
        rows[key] = row
        row.changed.connect(win._layers_changed)
        row.picked.connect(win.select)
        row.opened.connect(win.row_opened)
        row.menu.connect(win.popup_menu)
        return self._line(row, within, holds)

    def _line(self, row, within=(), holds=None):
        if self.span:
            row.unfold.connect(self.open)
            row.track.picked.connect(self.win.set_frame)
            row.track.moved.connect(lambda a, b: self.win.move_keys(holds or {}, a, b))
            self.items.append((row, within, holds or {}))
        self.col.addWidget(row)
        return row

    def is_open(self, key):
        return key in self.win.state.opened

    def open(self, key, on):
        (self.win.state.opened.add if on else self.win.state.opened.discard)(key)
        self.win._save_timer.start(400)
        # Not now: this can be the click on a row that goes.
        QtCore.QTimer.singleShot(0, self.win._fill_layers)

    def fill(self):
        """Make the rows again: another set of layers, or others that are open."""
        win, old = self.win, self.verticalScrollBar().value()
        self.box.setUpdatesEnabled(False)
        while self.col.count():
            w = self.col.takeAt(0).widget()
            if w:
                w.hide()   # it is deleted later, which can be after the next paint
                w.deleteLater()
        self.rows, self.pass_rows, self.camera_rows, self.effect_rows, self.items = {}, {}, {}, {}, []
        self.has = {}       # light or camera: the values it had when its rows were made
        if self.span:
            if win.state.opened is None:      # the first time: the render layers, when that isn't too much
                win.state.opened = {("pass", r.name) for r in win.runs} if len(win.groups) <= 6 else set()
            for kind in ("film", "denoise"):
                self._add_effect(kind, None, theme.LABELS[10])
            for i, r in enumerate(win.runs):
                self._fill_pass(r, i + 1)
        if self.places:
            self._fill_places()
        if self.span:
            self.col.addWidget(Rest(self.span), 1)
        else:
            self.col.addStretch(1)
        self.describe()
        self.refresh_keys()
        self.arrange()
        self.box.setUpdatesEnabled(True)
        QtCore.QTimer.singleShot(0, lambda: self.verticalScrollBar().setValue(old))

    def _add_effect(self, kind, name, label, bounds=(None, None)):
        row = self._add(self.effect_rows, kind if name is None else (name, kind),
                        EffectRow(self.win, kind, name, self.span, label, bounds))
        row.switched.connect(self.win.effect_switched)
        return row

    def _fill_pass(self, r, number):
        win, span, n = self.win, self.span, r.name
        is_open = self.is_open(("pass", n)) or bool(self.filter)
        layers = win.state.sets[n]
        state = win.state.passes.setdefault(n, {})
        effects = [self._add_effect(kind, n, theme.LABELS[(number - 1) % len(theme.LABELS)], (state.get("in"), state.get("out")))
                   for kind in ("film", "denoise") if kind in state]
        row = self._add(self.pass_rows, n, PassRow(r, state, span, number, is_open),
                        holds={p: None for l in layers.values() for p in l.lights})

        def trimmed():
            for e in effects:
                e.track.bounds = row.track.bounds
                e.track.update()
        row.changed.connect(trimmed)
        row.live.connect(win._pass_toggled)
        for i, (g, l) in enumerate(layers.items() if is_open else ()):
            key, label = ("light", n, g), theme.LABELS[i % len(theme.LABELS)]
            light = self._add(self.rows, (n, g), LayerRow(l, key, light_about(win.stage, l.lights)[1], span, label, self.is_open(key)),
                              (row,), {p: None for p in l.lights})
            if not self.is_open(key):
                continue
            for pname, part in (l.parts.items() if l.split else ()):
                self._add(self.rows, (n, g, pname), LayerRow(part, key + (pname,), PART_ICONS[pname], span, label),
                          (row, light)).set_about("Part of " + g)
            for path in l.lights:
                one = len(l.lights) == 1
                for title, names in (("Light", LIGHT_VALUES), ("Transform", PLACE)) if one else \
                        ((path.rsplit("/", 1)[-1], LIGHT_VALUES + PLACE),):
                    self._fill_values(key + (path, title), title, path, names, (row, light), 2)

    def _fill_values(self, key, title, path, names, within, depth):
        win = self.win
        has = passes.light_values(win.stage, path, win.frame)
        if str(path) in dict(win.cameras):
            has.update(passes.camera_values(win.stage, path, win.frame))
        self.has[path] = {x for x in LIGHT_VALUES + PLACE + ("focus",) if has.get(x) is not None}
        names = [x for x in names if has.get(x) is not None]
        if not names:
            return
        group = self._line(GroupRow(("group",) + key, title, self.span, depth, self.is_open(("group",) + key)), within, {path: names})
        for name in names if self.is_open(("group",) + key) else ():
            self._line(ValueRow(win, path, name, self.span, depth + 1), within + (group,), {path: [name]})

    def _fill_places(self):
        """The cameras."""
        win, span, number = self.win, self.span, len(self.win.runs)

        def head(title, count):
            if not span:
                w = Head(title, count, title not in self.closed)
                w.toggled.connect(self._fold)
                self.col.addWidget(w)
            return bool(span) or title not in self.closed
        show = len(win.cameras) < 2 or head("Cameras", len(win.cameras))
        for path, name in win.cameras:
            number += 1
            is_open = self.is_open(("camera", path)) if span else False
            row = self._add(self.camera_rows, path, CameraRow(path, name, span, number, is_open), holds={path: None})
            row.lock.toggled.connect(lambda on, path=path: win.unlock_camera(on, path))
            row.setVisible(show)
            if is_open:
                for title, names in (("Lens", ("focus",)), ("Transform", PLACE)):
                    self._fill_values(("camera", path, title), title, path, names, (row,), 1)

    def _fold(self, title, is_open):
        (self.closed.discard if is_open else self.closed.add)(title)
        QtCore.QTimer.singleShot(0, self.win._fill_layers)

    def describe(self):
        """The description lines of the lights, from the stage as it is now."""
        known = {}
        for (n, g, *part), row in self.rows.items():
            if not part:
                lights = row.layer.lights
                about, icon = known.get(g) or known.setdefault(g, light_about(self.win.stage, lights))
                row.set_about(about, about + ("\n" + "\n".join(lights) if lights else ": light that belongs to no group"))
                row.icon.set_icon(icon)

    def refresh_keys(self):
        """The keys on every line, and the values at this frame."""
        known = {}
        for row, _, holds in self.items:
            times = set()
            for path, names in holds.items():
                if path not in known:
                    known[path] = passes.key_times(self.win.stage, path)
                for name, ts in known[path].items():
                    if names is None or name in names:
                        times.update(ts)
            row.track.set_keys(sorted(times))
        self.refresh_values()

    def refresh_values(self):
        win, known = self.win, {}
        for row, _, _ in self.items:
            if isinstance(row, ValueRow):
                if row.path not in known:
                    v = passes.light_values(win.stage, row.path, win.frame, row.values.get("rotate"))
                    if row.camera:
                        v.update({k: x for k, x in passes.camera_values(win.stage, row.path, win.frame).items() if k != "animated"})
                    known[row.path] = v
                row.refresh(known[row.path], row.track.keys)
        for path, had in self.has.items():
            v = known.get(path)
            if v and {x for x in had | {"focus"} if v.get(x) is not None} != had:      # a value came or went
                QtCore.QTimer.singleShot(0, win._fill_layers)
                break

    def set_filter(self, text):
        self.filter = text.strip().lower()
        self.fill()
        self.win.rows_made()

    def arrange(self):
        """Hide what the search leaves out. What a found row is in stays, and so does all that is in it."""
        if not self.span or not self.filter:
            return
        text = lambda row: (getattr(row, "words", None) or (row.name.text() if isinstance(row, Row) else row.text)).lower()
        found = {row for row, _, _ in self.items if self.filter in text(row)}
        keep = {w for row, within, _ in self.items if row in found for w in within}
        for row, within, _ in self.items:
            row.setVisible(row in found or row in keep or any(w in found for w in within))
