"""punk-manager app: the main window, with the comp as its view (ARCHITECTURE.md 4.3).

The image in the middle is not a renderer's beauty. Each live pass has a
render server (a Session); its light-group AOVs are summed here, each with
the exposure and tint set in the Lights panel, and the passes are laid over
each other, front first. Changing a light's exposure in the panel changes the
picture at once, without a render; "To light" moves it onto the light.

  left drag    orbit        middle drag   pan        wheel   dolly
  R            back to the camera prim's own transform
  F5           start new servers
  + / -        display exposure (the view only)
  1 .. 5       what the view shows (comp, unadjusted, beauty, the two differences)
  Ctrl+S       save the comp as an EXR
  D            denoise the picture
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

from pxr import Usd, UsdGeom

from . import comp, config as cfgmod, denoise, develop, display, film as filmmod, passes, parts, session
from .view import Canvas, _rotation, _translation

VIEWS = ("Comp", "Unadjusted", "Beauty", "Beauty - unadjusted", "Comp - unadjusted")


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
        self.next = None         # (images, msg, no_alpha) on a new film, until every pass has them


class WipeCanvas(Canvas):
    """The image with a wipe line."""

    wipe = None   # 0..1 across the image, or None

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.wipe is None or self.image is None:
            return
        scale = min(self.width() / self.image.width(), self.height() / self.image.height())
        w, h = self.image.width() * scale, self.image.height() * scale
        x = (self.width() - w) / 2 + self.wipe * w
        p = QtGui.QPainter(self)
        p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 160), 1))
        p.drawLine(QtCore.QPointF(x, (self.height() - h) / 2), QtCore.QPointF(x, (self.height() + h) / 2))


class LayerRow(QtWidgets.QWidget):
    """One light group: split, on, solo, exposure, tint, to light. Or one part
    of a split group, which has no light to move its change to."""

    changed = QtCore.Signal()
    apply = QtCore.Signal(str)
    split = QtCore.Signal(str, bool)

    def __init__(self, layer):
        super().__init__()
        self.layer = layer
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(4 if layer.parts else 28, 1, 4, 1)
        self.arrow = QtWidgets.QToolButton()
        self.arrow.setAutoRaise(True)
        self.arrow.setCheckable(True)
        self.arrow.setChecked(layer.split)
        self.arrow.setArrowType(QtCore.Qt.DownArrow if layer.split else QtCore.Qt.RightArrow)
        self.arrow.setToolTip("Split into diffuse, specular, refraction, volume and what is seen directly.\n"
                              "Joined again, changes to the parts are kept but not used.")
        self.arrow.setVisible(bool(layer.parts))
        row.addWidget(self.arrow)
        self.on = QtWidgets.QCheckBox()
        self.on.setToolTip("In the comp")
        self.solo = QtWidgets.QToolButton()
        self.solo.setText("S")
        self.solo.setCheckable(True)
        self.solo.setToolTip("Solo: only the soloed groups")
        self.name = QtWidgets.QLabel(layer.name)
        self.name.setMinimumWidth(70)
        self.name.setToolTip("\n".join(layer.lights) or "Light that belongs to no group")
        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.slider.setRange(-600, 600)   # hundredths of a stop
        self.slider.setMinimumWidth(90)
        self.spin = QtWidgets.QDoubleSpinBox()
        self.spin.setRange(-10, 10)
        self.spin.setSingleStep(0.25)
        self.spin.setDecimals(2)
        self.spin.setToolTip("Exposure added in the comp, in stops")
        self.tint = QtWidgets.QToolButton()
        self.tint.setFixedSize(20, 20)
        self.tint.setToolTip("Tint in the comp")
        self.to_light = QtWidgets.QToolButton()
        self.to_light.setText("To light")
        self.to_light.setToolTip("Move this exposure and tint onto the light and render it")
        for w in (self.on, self.solo, self.name):
            row.addWidget(w)
        row.addWidget(self.slider, 1)
        for w in (self.spin, self.tint, self.to_light):
            row.addWidget(w)
        self.to_light.setVisible(bool(layer.lights))
        self.sync()
        self.on.toggled.connect(self._on)
        self.solo.toggled.connect(self._solo)
        self.slider.valueChanged.connect(lambda v: self._stops(v / 100.0))
        self.spin.valueChanged.connect(self._stops)
        self.tint.clicked.connect(self._pick)
        self.to_light.clicked.connect(lambda: self.apply.emit(self.layer.name))
        self.arrow.clicked.connect(lambda on: self.split.emit(self.layer.name, on))

    def sync(self):
        l = self.layer
        for w, v in ((self.on, l.on), (self.solo, l.solo)):
            w.blockSignals(True)
            w.setChecked(v)
            w.blockSignals(False)
        for w, v in ((self.slider, int(round(l.stops * 100))), (self.spin, l.stops)):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        c = [max(0, min(255, int(255 * v / max(1.0, max(l.tint))))) for v in l.tint]
        self.tint.setStyleSheet("background: rgb(%d,%d,%d); border: 1px solid #555;" % tuple(c))
        self.to_light.setEnabled(l.stops != 0.0 or tuple(l.tint) != (1.0, 1.0, 1.0))

    def set_film(self, on):
        """On film a tint is further from what the light would do."""
        self.tint.setText("\u2248" if on else "")
        self.tint.setToolTip("Tint in the comp. On film this is only roughly what the light would do:\n"
                             "To light renders it, and the colour will shift a little." if on else "Tint in the comp")

    def _on(self, v):
        self.layer.on = v
        self.changed.emit()

    def _solo(self, v):
        self.layer.solo = v
        self.changed.emit()

    def _stops(self, v):
        self.layer.stops = float(v)
        self.sync()
        self.changed.emit()

    def _pick(self):
        t = self.layer.tint
        c = QtWidgets.QColorDialog.getColor(QtGui.QColor.fromRgbF(*[min(1.0, v) for v in t]), self, "Tint")
        if c.isValid():
            self.layer.tint = (c.redF(), c.greenF(), c.blueF())
            self.sync()
            self.changed.emit()


class Window(QtWidgets.QMainWindow):
    cleaned = QtCore.Signal()     # from the denoiser's thread: a picture is ready

    def __init__(self, cfg, shot, stage, layer, lighting_path, camera, frame, width=None, device=None,
                 live=None):
        super().__init__()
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
        self.setCentralWidget(self.canvas)
        self.canvas.dragged.connect(self.on_drag)
        self.canvas.drag_changed.connect(self.on_drag_changed)
        self.rows = {}
        self._build_toolbar()
        self._build_docks()
        self.status = QtWidgets.QLabel()
        self.statusBar().addWidget(self.status, 1)
        self.resize(1400, 860)

        self.state.load(self.state_path)
        self._first_look()
        self.denoise_action.blockSignals(True)
        self.denoise_action.setChecked(self.denoising())
        self.denoise_action.blockSignals(False)
        self.read_lights()   # drops the settings of lights that are gone
        for r in self.runs:
            p = self.state.passes.setdefault(r.name, {})
            p["on"] = (r.name in live) if live else p.get("on", True)
        self._fill_passes()
        self._fill_layers()
        self.resizeDocks([self.pass_dock, self.light_dock], [180, 450], QtCore.Qt.Horizontal)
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
    def _build_toolbar(self):
        bar = self.addToolBar("View")
        bar.setObjectName("view")
        bar.addWidget(QtWidgets.QLabel(" Camera "))
        self.camera_box = QtWidgets.QComboBox()
        self.camera_box.setToolTip("The shot's cameras. R goes back to the camera after moving around.")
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
        bar.addWidget(QtWidgets.QLabel("  View "))
        self.view_box = QtWidgets.QComboBox()
        self.view_box.addItems(VIEWS)
        self.view_box.setToolTip("Comp: light groups with the panel's changes. Unadjusted: without them.\n"
                                 "Beauty: the renderer's own image. Beauty - unadjusted should be black.")
        self.view_box.currentIndexChanged.connect(self._set_view)
        bar.addWidget(self.view_box)
        bar.addWidget(QtWidgets.QLabel("  Wipe against "))
        self.wipe_box = QtWidgets.QComboBox()
        self.wipe_box.addItems(("Off",) + VIEWS[:3])
        self.wipe_box.currentIndexChanged.connect(self._set_wipe)
        bar.addWidget(self.wipe_box)
        self.wipe_slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.wipe_slider.setRange(0, 1000)
        self.wipe_slider.setValue(500)
        self.wipe_slider.setFixedWidth(160)
        self.wipe_slider.setEnabled(False)
        self.wipe_slider.valueChanged.connect(self._touch)
        bar.addWidget(self.wipe_slider)
        bar.addWidget(QtWidgets.QLabel("  Exposure "))
        self.exp_spin = QtWidgets.QDoubleSpinBox()
        self.exp_spin.setRange(-10, 10)
        self.exp_spin.setSingleStep(0.5)
        self.exp_spin.setToolTip("Display exposure: the view only")
        self.exp_spin.valueChanged.connect(self._set_exposure)
        bar.addWidget(self.exp_spin)
        bar.addWidget(QtWidgets.QLabel("  Colour "))
        self.look_button = QtWidgets.QToolButton()
        self.look_button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.look_menu = QtWidgets.QMenu(self)
        self.look_button.setMenu(self.look_menu)
        bar.addWidget(self.look_button)
        self.denoise_action = bar.addAction("Denoise")
        self.denoise_action.setCheckable(True)
        self.denoise_action.setEnabled(not self.denoiser.problem)
        self.denoise_action.setToolTip(
            "Not available: " + self.denoiser.problem if self.denoiser.problem else
            "Show the picture denoised (D). The difference views stay as rendered.\n"
            "Fine detail can be smoothed away until more samples are in.")
        self.denoise_action.toggled.connect(self.set_denoise)
        bar.addSeparator()
        self.save_action = bar.addAction("Save EXR")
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
        bar.addWidget(self.develop_button)
        self._fill_looks()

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
        elif all(r.next for r in live):
            for r in live:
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
        self.pass_list = QtWidgets.QListWidget()
        self.pass_list.setToolTip("Passes, front first. Ticked passes are live and in the comp.")
        self.pass_list.itemChanged.connect(self._pass_toggled)
        d = QtWidgets.QDockWidget("Passes", self)
        d.setObjectName("passes")
        d.setWidget(self.pass_list)
        self.addDockWidget(QtCore.Qt.LeftDockWidgetArea, d)
        self.pass_dock = d

        self.layer_box = QtWidgets.QWidget()
        self.layer_rows = QtWidgets.QVBoxLayout(self.layer_box)
        self.layer_rows.setContentsMargins(0, 0, 0, 0)
        self.layer_rows.setSpacing(0)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.layer_box)
        reset = QtWidgets.QPushButton("Reset all")
        reset.setToolTip("Take every comp change off: the comp is the render again")
        reset.clicked.connect(self.reset_layers)
        box = QtWidgets.QWidget()
        col = QtWidgets.QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.addWidget(scroll, 1)
        col.addWidget(reset)
        d = QtWidgets.QDockWidget("Lights (comp)", self)
        d.setObjectName("lights")
        d.setWidget(box)
        self.addDockWidget(QtCore.Qt.RightDockWidgetArea, d)
        self.light_dock = d

    def _fill_passes(self):
        self.pass_list.blockSignals(True)
        self.pass_list.clear()
        for r in self.runs:
            it = QtWidgets.QListWidgetItem(r.name)
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Checked if self.state.passes.get(r.name, {}).get("on", True)
                             else QtCore.Qt.Unchecked)
            it.setToolTip(", ".join(r.pdef["prims"]) or "everything on the stage")
            self.pass_list.addItem(it)
        self.pass_list.blockSignals(False)

    def _fill_layers(self):
        while self.layer_rows.count():
            w = self.layer_rows.takeAt(0).widget()
            if w:
                w.hide()   # it is deleted later, which can be after the next paint
                w.deleteLater()
        self.rows = {}
        for name, l in self.state.layers.items():
            row = LayerRow(l)
            row.changed.connect(self._layers_changed)
            row.apply.connect(self.to_light)
            row.split.connect(self.split_group)
            self.layer_rows.addWidget(row)
            self.rows[name] = row
            for pname, p in (l.parts.items() if l.split else ()):
                row = LayerRow(p)
                row.changed.connect(self._layers_changed)
                self.layer_rows.addWidget(row)
                self.rows[name, pname] = row
        for row in self.rows.values():
            row.set_film(bool(self.look.film))
        self.layer_rows.addStretch(1)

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
        self._save_timer.start(400)

    def reset_layers(self):
        for l in self.state.layers.values():
            l.reset()
        for row in self.rows.values():
            row.sync()
        self._layers_changed()

    def _pass_toggled(self, item):
        self.state.passes.setdefault(item.text(), {})["on"] = item.checkState() == QtCore.Qt.Checked
        self._save_timer.start(400)
        self.sync_sessions()
        self.dirty = True

    # -- lights and sessions -------------------------------------------------
    def read_lights(self):
        self.groups = passes.light_groups(self.stage)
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

    def save_comp(self, path=None):
        """The comp as it is now, linear, with what is needed to make it again.
        A new version each time; returns the path, or None."""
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
        if self.matrix is not None and not np.array_equal(self.matrix, self.home):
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
            elif self.film == self.shown_film and not self._making and not self.dirty and all(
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
                r.session, r.images, r.msg, r.structure, r.next = None, None, None, None, None
        for i, r in enumerate(live):
            # Every pass but the one at the bottom lies over another: its
            # domes light it but the camera doesn't see them.
            hide = i < len(live) - 1
            text = passes.live_layer_text(self.stage, self.layer, self.groups, hide, self.camera, self.film)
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
                if self.matrix is not None and self.home is not None and not np.array_equal(self.matrix, self.home):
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
            except Exception as e:   # a half-written file: the next change tries again
                self.statusBar().showMessage("lighting layer: %s" % e, 5000)
                return
            self.lights_edited(save=False)

    def lights_edited(self, save=True):
        """After any change to the lighting layer: save, regroup, send."""
        if save:
            self.layer.Save()
            self._stamp_seen = self._stamp()
        before = [(g, tuple(p)) for g, p in self.groups]
        self.read_lights()
        if [(g, tuple(p)) for g, p in self.groups] != before:
            self._fill_layers()
        self.sync_sessions()

    def to_light(self, group):
        """Move a group's comp exposure and tint onto its lights. The comp
        keeps showing the adjustment until each pass's render with it arrives."""
        l = self.state.layers.get(group)
        if not l or not l.lights:
            return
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
        for r in self.runs:
            s = r.session
            if not s:
                continue
            if s.state == "running" and r.msg:
                bits.append("%s %d spp%s" % (r.name, r.msg["spp"], ", done" if r.msg["converged"] else ""))
            elif s.state == "failed":
                bits.append("%s: servers keep ending (F5)" % r.name)
            else:
                bits.append("%s: %s" % (r.name, "starting" if s.state in ("starting", "ended") else s.state))
        flat = [r.name for r in self.runs if r.session and r.no_alpha]
        if flat:
            bits.append("%s covers the passes below: this Punk Ray can't hide the dome (needs patch 196)" % ", ".join(flat))
        if self.stats:
            bits.append("difference: max %.2g, mean %.2g, %.1f%% of pixels over %.0f%%" % (
                self.stats["max"], self.stats["mean"], 100 * self.stats["over"], 100 * self.stats["threshold"]))
        if self.last_ms is not None:
            bits.append("edit to image %.0f ms" % self.last_ms)
        if self.comp_ms is not None:
            bits.append("comp %.0f ms" % self.comp_ms)
        if self.denoising() and self.denoise_ms is not None:
            bits.append("denoise %.0f ms (%s)" % (self.denoise_ms, self.denoiser.on))
        text = "    ".join(bits)
        if text != self.status.text():
            self.status.setText(text)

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

    def set_shot_camera(self, path):
        """Look through another of the shot's cameras, from where it stands."""
        if not path or path == str(self.camera):
            return
        self.camera = path
        m = UsdGeom.Xformable(self.stage.GetPrimAtPath(path)).ComputeLocalToWorldTransform(
            Usd.TimeCode(self.frame) if self.frame is not None else Usd.TimeCode.Default())
        self.home = np.array([[m[i][j] for j in range(4)] for i in range(4)])
        self.matrix = self.home.copy()
        self.up = np.array([0, 0, 1.0] if UsdGeom.GetStageUpAxis(self.stage) == "Z" else [0, 1.0, 0])
        self.pivot_distance = None
        for s in self._sessions():
            s.set_camera(matrix=None, path=path)
        self.camera_box.setCurrentIndex(self.camera_box.findData(path))
        self.state.camera = path
        self._save_timer.start(400)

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
        m = [float(v) for v in self.matrix.reshape(16)]
        for s in self._sessions():
            s.set_camera(matrix=m)

    def on_drag_changed(self, dragging):
        if self.matrix is None:
            return
        if dragging:
            self._pivot()
        for s in self._sessions():
            s.set_drag(dragging)

    def keyPressEvent(self, e):
        k = e.key()
        if k == QtCore.Qt.Key_R and self.home is not None:
            self.matrix = self.home.copy()
            self.pivot_distance = None
            for s in self._sessions():
                s.set_camera(matrix=None)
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
