"""The layer list: cameras, effects, lights and passes (ARCHITECTURE.md 4.13).

There is one list. Beside the picture it has two lines per layer; in the
timeline it is the name column, with each layer's frames at its right.
"""
from . import passes, theme
from .theme import QtCore, QtGui, QtWidgets, Qt

LIGHTS = {"RectLight": ("Rect light", "rect-light"), "DistantLight": ("Distant light", "distant-light"),
          "DomeLight": ("Dome light", "dome-light"), "DomeLight_1": ("Dome light", "dome-light"),
          "SphereLight": ("Sphere light", "sphere-light"), "DiskLight": ("Disk light", "disk-light"),
          "CylinderLight": ("Cylinder light", "cylinder-light")}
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
        kind = "%d lights" % len(lights)
    else:
        v = passes.light_values(stage, lights[0])
        if v.get("useTemperature") and v.get("temperature"):
            kind += ", %.0f K" % v["temperature"]
    return kind, "layers/" + icon


def _lower(text):
    return text[:1].lower() + text[1:] if text[1:2].islower() else text


class Row(QtWidgets.QWidget):
    """One layer: tick, icon, name with its description, value."""

    changed = QtCore.Signal()
    picked = QtCore.Signal(object)            # its key: the row was clicked
    opened = QtCore.Signal(object)            # double-clicked
    menu = QtCore.Signal(object, object)      # its key, where: right-clicked
    unfold = QtCore.Signal(object, bool)      # its animated values, in the timeline
    solo = False

    def __init__(self, key, name, icon, span=None, value=None, ticked=True, indent=0, is_open=False):
        """span: the shot's frames when the row is in the timeline. value: the widget at the right."""
        super().__init__()
        self.key, self.selected, self.about = key, False, ""
        self.setFixedHeight(theme.SIZE["row-timeline" if span else "row-list"])
        self.setFocusPolicy(Qt.TabFocus)
        names, box = self, QtWidgets.QHBoxLayout()
        box.setContentsMargins(14 + indent, 0, 12, 0) if span else box.setContentsMargins(16 + indent, 0, 16, 0)
        box.setSpacing(8 if span else 10)
        self.on = theme.tick(True)
        keep = self.on.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self.on.setSizePolicy(keep)
        self.on.setVisible(ticked)
        theme.describe(self.on, "Show " + name)
        box.addWidget(self.on)
        self.fold = self.track = None
        if span:
            self.fold = theme.chevron(is_open)
            theme.describe(self.fold, "Animated values", "Opens a line for each value that has keys.")
            self.fold.clicked.connect(lambda on: self.unfold.emit(self.key, on))
            box.addWidget(self.fold)
        self.icon = theme.Picture(icon)
        self.name = theme.label(name, "name")
        self.desc = theme.Elided()
        box.addWidget(self.icon)
        if span:
            box.addWidget(self.name)
            box.addWidget(self.desc, 1)
        else:
            col = QtWidgets.QVBoxLayout()
            col.setSpacing(0)
            col.setContentsMargins(0, 3, 0, 4)
            col.addWidget(self.name)
            col.addWidget(self.desc)
            self.name.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
            box.addLayout(col, 1)
        if value is not None:
            box.addWidget(value)
        if span:
            names = QtWidgets.QWidget()
            names.setFixedWidth(theme.SIZE["timeline-names"])
            names.setLayout(box)
            self.track = theme.Track(span)
            both = QtWidgets.QHBoxLayout(self)
            both.setContentsMargins(0, 0, 0, 0)
            both.setSpacing(0)
            both.addWidget(names)
            both.addWidget(self.track, 1)
        else:
            self.setLayout(box)
        theme.describe(self, name)

    def set_about(self, text, tip=""):
        """The description line. A soloed layer says so."""
        self.about = text
        self.desc.setText("Solo, " + _lower(text) if self.solo else text)
        theme.describe(self, self.name.text(), tip or text)

    def set_solo(self, on):
        self.solo = bool(on)
        self.desc.setText("Solo, " + _lower(self.about) if self.solo else self.about)

    def select(self, on):
        if on != self.selected:
            self.selected = on
            self.desc.set_ink("text" if on else "text-muted")     # enough contrast on the lighter grey
            if self.track:
                self.track.selected = on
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
        if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.picked.emit(self.key)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        if self.selected:
            p.fillRect(self.rect(), theme.color("selected"))
        theme.draw_focus(p, self)


class PassRow(Row):
    """One pass: live or not. Its description has how far the render is."""

    live = QtCore.Signal(str, bool)

    def __init__(self, run, state, span, is_open=False):
        super().__init__(("pass", run.name), run.name, "layers/render-pass", span, is_open=is_open)
        self.state = state       # its {"on", "solo"} in the comp's state
        self.prims = ", ".join(run.pdef["prims"]) or "Everything on the stage"
        self.on.setChecked(state.get("on", True))
        theme.describe(self.on, "Live", "In the comp and rendering. Off: its render server is stopped.")
        self.solo = bool(state.get("solo"))
        self.set_about(self.prims, "%s\nA render pass." % self.prims)
        self.on.toggled.connect(lambda v: self.live.emit(run.name, v))

    def set_info(self, text):
        """What its server does now."""
        text = "%s, %s" % (self.prims, text)
        if text != self.about:
            self.set_about(text, "%s\nA render pass." % self.prims)

    def set_solo(self, on):
        self.state["solo"] = bool(on)
        super().set_solo(on)
        self.changed.emit()


class LayerRow(Row):
    """One light group: on, and its exposure in the comp. Or one part of a split group."""

    def __init__(self, layer, key, icon, span, is_open=False):
        self.layer = layer
        self.spin = theme.Number(signed=True)
        theme.describe(self.spin, "Exposure in the comp", "Stops added to this light's image. Doesn't render again. "
                       "Drag sideways, or click to type.")
        super().__init__(key, layer.name, icon, span, self.spin, indent=0 if layer.parts else 18, is_open=is_open)
        theme.describe(self.on, "In the comp", "Off: this light's image is left out. Doesn't render again.")
        self.sync()
        self.on.toggled.connect(self._on)
        self.spin.valueChanged.connect(self.set_stops)

    def sync(self):
        l = self.layer
        for w, go, v in ((self.on, self.on.setChecked, l.on), (self.spin, self.spin.setValue, l.stops)):
            w.blockSignals(True)
            go(v)
            w.blockSignals(False)
        self.spin._fit()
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
        self.changed.emit()

    def reset(self):
        self.layer.reset()
        self.sync()
        self.changed.emit()


class CameraRow(Row):
    """One camera of the shot, with the padlock on the one that is looked through."""

    def __init__(self, path, name, span, is_open=False):
        self.lock = theme.IconButton("ui/lock", "ui/lock-open", (24, 24))
        super().__init__(("camera", path), name, "layers/camera", span, self.lock, ticked=False, is_open=is_open)


class Head(QtWidgets.QWidget):
    """The line over a group of layers: a click folds it."""

    toggled = QtCore.Signal(str, bool)

    def __init__(self, title, count, span=None, is_open=True):
        super().__init__()
        self.title, self.nested = title, span is not None
        self.setFixedHeight(theme.SIZE["row-nested"] if span else 30)
        self.setFocusPolicy(Qt.TabFocus)
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        names = QtWidgets.QWidget()
        box = QtWidgets.QHBoxLayout(names)
        box.setContentsMargins(14, 0, 12, 0)
        box.setSpacing(8)
        self.is_open = is_open
        box.addWidget(theme.Picture("ui/chevron-open" if is_open else "ui/chevron-closed", 10))
        box.addWidget(theme.label("%s, %d" % (title, count), "small"), 1)
        row.addWidget(names, 0 if span else 1)
        if span:
            names.setFixedWidth(theme.SIZE["timeline-names"])
            row.addWidget(theme.Track(span, "none"), 1)
        theme.describe(self, title, "Click to close or open the group.")

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.toggled.emit(self.title, not self.is_open)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.toggled.emit(self.title, not self.is_open)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        if self.nested:
            p.fillRect(self.rect(), theme.color("row-nested"))
        theme.draw_focus(p, self)


class KeyRow(QtWidgets.QWidget):
    """The keys of one animated value, under its layer."""

    def __init__(self, name, span):
        super().__init__()
        self.name = name
        text, icon = SETTINGS[name]
        self.setFixedHeight(theme.SIZE["row-nested"])
        names = QtWidgets.QWidget()
        names.setFixedWidth(theme.SIZE["timeline-names"])
        box = QtWidgets.QHBoxLayout(names)
        box.setContentsMargins(64, 0, 12, 0)
        box.setSpacing(8)
        box.addWidget(theme.Picture("parameters/" + icon))
        box.addWidget(theme.label(text, "muted"), 1)
        self.value = theme.label()
        box.addWidget(self.value)
        self.track = theme.Track(span, "keys")
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(names)
        row.addWidget(self.track, 1)
        theme.describe(self, text, "Its keys. Click one to go to its frame.")

    def paintEvent(self, _e):
        QtGui.QPainter(self).fillRect(self.rect(), theme.color("row-nested"))


def number_text(name, v):
    """A value as the timeline writes it."""
    if v is None:
        return ""
    if name == "color" or isinstance(v, bool):
        return "" if name == "color" else "On" if v else "Off"
    if isinstance(v, (tuple, list)):
        return ", ".join(number_text("angle" if name == "rotate" else "", x) for x in v)
    text = {"temperature": "%.0f K", "angle": "%.1f\u00b0", "focal": "%.0f mm", "exposure": "%+.2f"}.get(name, "%.2f") % v
    return "0.00" if text in ("+0.00", "-0.00") else text.replace("-", "\u2212")


class LayerList(theme.Scroll):
    """All rows, built for the side panel or for the timeline."""

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.timeline, self.info, self.filter = False, True, ""
        self.closed, self.unfolded = set(), set()      # group titles; keys of layers
        self.rows, self.pass_rows, self.camera_rows, self.effect_rows = {}, {}, {}, {}
        self.key_rows, self.heads, self.order = {}, {}, []
        self.box = QtWidgets.QWidget()
        self.box.setObjectName("plain")
        self.col = QtWidgets.QVBoxLayout(self.box)
        self.col.setContentsMargins(0, 0, 0, 0)
        self.col.setSpacing(0)
        self.setWidget(self.box)

    def every(self):
        return [r for rows in (self.camera_rows, self.effect_rows, self.rows, self.pass_rows) for r in rows.values()]

    def set_timeline(self, on):
        self.timeline = on
        if not on:
            self.tips_beside = "right"
        elif hasattr(self, "tips_beside"):
            del self.tips_beside
        # In the timeline always there: the ruler above stays over the bars.
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn if on else Qt.ScrollBarAsNeeded)

    def fill(self):
        """Make the rows again: another set of layers, or another place for them."""
        win, old = self.win, self.verticalScrollBar().value()
        span = win.span if self.timeline else None
        while self.col.count():
            w = self.col.takeAt(0).widget()
            if w:
                w.hide()   # it is deleted later, which can be after the next paint
                w.deleteLater()
        self.rows, self.pass_rows, self.camera_rows, self.effect_rows = {}, {}, {}, {}
        self.key_rows, self.heads, self.order = {}, {}, []
        group = None

        def head(title, count):
            nonlocal group
            group = title
            w = self.heads[title] = Head(title, count, span, title not in self.closed)
            w.toggled.connect(self._fold)
            self.col.addWidget(w)

        def add(rows, key, row):
            rows[key] = row
            row.group = group
            row.changed.connect(win._layers_changed)
            row.picked.connect(win.select)
            row.opened.connect(win.row_opened)
            row.menu.connect(win.popup_menu)
            row.unfold.connect(self._unfold)
            if row.track:
                row.track.picked.connect(win.set_frame)
            self.order.append(row)
            self.col.addWidget(row)
            return row
        is_open = self.unfolded.__contains__
        if len(win.cameras) > 1:
            head("Cameras", len(win.cameras))
        for path, name in win.cameras:
            row = add(self.camera_rows, path, CameraRow(path, name, span, is_open(("camera", path))))
            row.lock.toggled.connect(lambda on, path=path: win.unlock_camera(on, path))
        head("Effects", 2)
        for key, name in (("film", "Film"), ("denoise", "Denoise")):
            add(self.effect_rows, key, Row(("effect", key), name, "layers/effect", span))
        self.effect_rows["film"].on.toggled.connect(win.film_toggled)
        self.effect_rows["denoise"].on.toggled.connect(win.set_denoise)
        head("Lights", len(win.state.layers))
        for name, l in win.state.layers.items():
            about, icon = light_about(win.stage, l.lights)
            add(self.rows, name, LayerRow(l, name, icon, span, is_open(name)))
            for pname, part in (l.parts.items() if l.split else ()):
                row = add(self.rows, (name, pname), LayerRow(part, (name, pname), icon, span))
                row.set_about("Part of " + name)
        head("Passes", len(win.runs))
        for r in win.runs:
            row = add(self.pass_rows, r.name, PassRow(r, win.state.passes.setdefault(r.name, {}), span))
            row.live.connect(win._pass_toggled)
        self.col.addStretch(1)
        self.describe()
        self.refresh_keys()
        self.verticalScrollBar().setValue(old)

    def describe(self):
        """The description lines, from the stage as it is now."""
        for name, l in self.win.state.layers.items():
            row = self.rows.get(name)
            if row:
                about, icon = light_about(self.win.stage, l.lights)
                row.set_about(about, about + ("\n" + "\n".join(l.lights) if l.lights else ": light that belongs to no group"))
                row.icon.set_icon(icon)

    def _fold(self, title, is_open):
        (self.closed.discard if is_open else self.closed.add)(title)
        self.fill()
        self.win.rows_made()

    def _unfold(self, key, is_open):
        (self.unfolded.add if is_open else self.unfolded.discard)(key)
        self.refresh_keys()

    def paths(self, row):
        """The prims whose keys a row shows."""
        if isinstance(row, CameraRow):
            return [row.key[1]]
        return row.layer.lights if isinstance(row, LayerRow) and row.layer.parts else []

    def refresh_keys(self):
        """The keys on the bars, and the lines of the layers that are open."""
        if not self.timeline:
            self.arrange()
            return
        for row in self.order:
            found = {}
            for path in self.paths(row):
                for name, times in passes.key_times(self.win.stage, path).items():
                    found[name] = sorted(set(found.get(name, ())) | set(times))
            row.track.set_keys(sorted({t for times in found.values() for t in times}))
            keep = row.fold.sizePolicy()
            keep.setRetainSizeWhenHidden(True)
            row.fold.setSizePolicy(keep)
            row.fold.setVisible(bool(found))
            lines = self.key_rows.setdefault(row.key, [])
            want = list(found) if row.key in self.unfolded else []
            if [k.name for k in lines] != want:
                for k in lines:
                    self.col.removeWidget(k)
                    k.hide()
                    k.deleteLater()
                lines[:] = [KeyRow(name, self.win.span) for name in want]
                at = self.col.indexOf(row) + 1
                for i, k in enumerate(lines):
                    k.track.picked.connect(self.win.set_frame)
                    self.col.insertWidget(at + i, k)
            for k in lines:
                k.track.set_keys(found[k.name])
        self.refresh_values()
        self.arrange()

    def refresh_values(self):
        """The values at this frame on the open lines."""
        win = self.win
        for row in self.order:
            lines, paths = self.key_rows.get(row.key), self.paths(row)
            if lines:
                if isinstance(row, CameraRow):
                    v = passes.camera_values(win.stage, paths[0], win.frame)
                    v.update({k: x for k, x in passes.light_values(win.stage, paths[0], win.frame).items()
                              if k in ("translate", "rotate")})
                else:
                    v = passes.light_values(win.stage, paths[0], win.frame) if len(paths) == 1 else {}
                for k in lines:
                    k.value.setText(number_text(k.name, v.get(k.name)))

    def arrange(self):
        """Hide what is folded or filtered away, and the descriptions when Info is off."""
        want = self.filter.strip().lower() if self.timeline else ""
        for row in self.order:
            show = row.group not in self.closed and want in row.name.text().lower()
            row.setVisible(show)
            row.desc.setVisible(self.info or not self.timeline)
            for k in self.key_rows.get(row.key, ()):
                k.setVisible(show)
        for title, h in self.heads.items():
            h.setVisible(not want or any(not r.isHidden() for r in self.order if r.group == title))
