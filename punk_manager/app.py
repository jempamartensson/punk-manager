"""punk-manager app: the main window, with the comp as its view (ARCHITECTURE.md 4.3).

The image in the middle is not a renderer's beauty. Each live pass has a
render server (a Session); its light-group AOVs are summed here, each with
the exposure and tint set in the layer list, and the passes are laid over
each other, front first. Changing a light's exposure in the list changes the
picture at once, without a render; "To light" moves it onto the light.

  left drag    orbit        middle drag   pan        wheel   dolly
  R            back to the camera (an orange border: the view was moved away from it)
  S            solo the selected layer
  Space        play the work area; B, N: it begins, ends at this frame
  J, K         the key before this frame, and after it
  Alt+[, ]     the selected render layer begins, ends at this frame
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

from . import comp, config as cfgmod, denoise, develop, display, film as filmmod, layers, passes, parts, properties, session, theme, timeline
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
        self.specs, self.names = [], {}    # what it should be asked for; the AOV of each image of the comp
        self.guides = False      # albedo and normals are among them
        self.no_alpha = False    # it should lie over another pass but has no alpha
        self.film = None         # the film (its file) its server renders on
        self.shown_film = None   # the film of its images on screen
        self.want = None         # the look of the film on this pass alone (4.15), or None
        self.look = None         # the one that belongs to its images on screen
        self.making = None       # (film, print, future): a look being made for it
        self.developed = {}      # kind of picture: (images, gains, look, screen, its image on film)
        self.held = None         # (images, msg, no_alpha) of a new frame, until every pass has it
        self.next = None         # (images, msg, no_alpha) on a new film, until every pass has them


class WipeCanvas(Canvas):
    """The image with a wipe line to drag, a border while the view isn't the camera's
    or moves it, and a notice in its corner."""

    wiped = QtCore.Signal(float)
    wipe = None   # 0..1 across the image, or None
    border = None  # its colour
    back = theme.C["well"]
    _wiping = False

    def __init__(self):
        super().__init__()
        self.notice = theme.label("", "notice")
        self.notice.setParent(self)
        self.notice.setWordWrap(True)
        self.notice.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        self.notice.hide()

    def notify(self, text, alert=False):
        """What the app has to say, over the picture; empty: nothing."""
        n = self.notice
        if text != n.text() or not text:
            n.setText(text)
            n.setVisible(bool(text))
            n.setStyleSheet("border-color: %s;" % theme.C["alert"] if alert else "")
            self._place()

    def _place(self):
        n = self.notice
        if n.text():
            w = min(n.fontMetrics().horizontalAdvance(n.text()) + 34, self.width() - 24)
            n.setFixedSize(w, n.heightForWidth(w))
            n.move(12, self.height() - n.height() - 12)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place()

    def _frame(self):
        """Where the image is."""
        scale = min(self.width() / self.image.width(), self.height() / self.image.height())
        w, h = self.image.width() * scale, self.image.height() * scale
        return QtCore.QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def _on_line(self, e):
        if self.wipe is None or self.image is None or e.button() != QtCore.Qt.LeftButton:
            return False
        r = self._frame()
        return abs(theme._pos(e).x() - r.left() - self.wipe * r.width()) < 7

    def mousePressEvent(self, e):
        self._wiping = self._on_line(e)
        if not self._wiping:
            super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._wiping:
            r = self._frame()
            self.wiped.emit(min(1.0, max(0.0, (theme._pos(e).x() - r.left()) / max(1.0, r.width()))))
        else:
            super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._wiping:
            self._wiping = False
        else:
            super().mouseReleaseEvent(e)

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QtGui.QPainter(self)
        if self.image is not None:
            r = self._frame()
            if self.border:
                pen = QtGui.QPen(QtGui.QColor(self.border), 3)
                pen.setJoinStyle(QtCore.Qt.MiterJoin)
                p.setPen(pen)
                p.drawRect(r.adjusted(1.5, 1.5, -1.5, -1.5))
            if self.wipe is not None:
                x = r.left() + self.wipe * r.width()
                p.setPen(QtGui.QPen(theme.color("marker"), 1))
                p.drawLine(QtCore.QPointF(x, r.top()), QtCore.QPointF(x, r.bottom()))
                p.setRenderHint(QtGui.QPainter.Antialiasing)
                theme.draw_handle(p, x - 6, r.center().y() - 9, 12, 18)
        corners, inside = QtGui.QPainterPath(), QtGui.QPainterPath()
        corners.addRect(QtCore.QRectF(self.rect()))
        inside.addRoundedRect(QtCore.QRectF(self.rect()), 5, 5)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.fillPath(corners.subtracted(inside), theme.color("chrome"))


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
        self._film_failed = None  # why a server on a new film gave up
        self._maker = ThreadPoolExecutor(1)
        # Denoising (4.7): beside the window, one picture at a time, the newest next.
        self.denoiser = denoise.Denoiser(cfg)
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
        self.groups = []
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
        self.canvas.wiped.connect(self._move_wipe)
        self.selected = None      # the key of the selected row
        self.playing, self._play_next = False, 0.0
        self.shown_frame = frame  # of the images on screen: the bars of the render layers count there
        # Changes to a light in Properties (4.9).
        self._frame_wanted = False    # the frame changed: pump() asks the servers for it
        self._frame_edits = {}        # pass: the first edit with the frame asked for
        self._layer_dirty = False     # the lighting layer changed: pump() sends it
        self._editing = False         # in a change of many steps, which is one undo
        self._undo, self._redo = [], []    # the lighting layer as text
        self._layer_save = QtCore.QTimer(self)
        self._layer_save.setSingleShot(True)
        self._layer_save.timeout.connect(self.save_layer)
        self._said = ("", 0.0)    # a message, and until when it is shown
        self._last_film = None    # (film, print) and (display, view) that were on last,
        self._last_screen = None  # for the Film layer's tick
        self._build()
        self._build_menus()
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
            self._make_pass_film(r, wait=True)
        self.selected = ("camera", str(self.camera)) if self.camera else None
        if self.state.work:
            self.span.set_work(*self.state.work)
        self.span.worked.connect(self._work_changed)
        self.set_workspace(self.state.workspace)
        self.canvas.setFocus()      # not the first button: the keys are the window's
        self._stamp_seen = self._stamp()
        self._exact = QtCore.QTimer(self)     # the exact colours, once nothing moves
        self._exact.setSingleShot(True)
        self._exact.setInterval(150)
        self._exact.timeout.connect(self._draw_exact)
        if self.displays.problem:
            print(self.displays.problem, flush=True)
            self.say(self.displays.problem, 15000)
        self._save_timer = QtCore.QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(lambda: self.state.save(self.state_path))
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.pump)
        self.timer.start(16)
        self.sync_sessions()

    # -- widgets -----------------------------------------------------------
    @property
    def rows(self):
        """(pass, group), or (pass, group, part): its row."""
        return self.layers.rows

    @property
    def pass_rows(self):
        return self.layers.pass_rows

    @property
    def camera_rows(self):
        return self.places.camera_rows

    @property
    def effect_rows(self):
        """"film" and "denoise" on the whole picture, or (pass, kind)."""
        return self.layers.effect_rows

    @property
    def places(self):
        """The list with the cameras: at the left, or the timeline while that is hidden."""
        return self.layers if self.layers.places else self.side

    @property
    def padlock(self):
        """The one on the camera that is looked through."""
        return self.camera_rows[str(self.camera)].lock

    def _build(self):
        """The top bar; the cameras, the picture, the properties; the timeline with the render layers and effects."""
        paths = [str(p) for p in parts.camera_paths(self.stage)]
        if self.camera and str(self.camera) not in paths:
            paths.insert(0, str(self.camera))
        names = [p.rsplit("/", 1)[-1] for p in paths]
        self.cameras = [(p, n if names.count(n) == 1 else p) for p, n in zip(paths, names)]
        self.unlocked = False       # not the button's own state: that changes before unlock_camera runs
        self._camera_save = QtCore.QTimer(self)      # after the last turn of the wheel
        self._camera_save.setSingleShot(True)
        self._camera_save.timeout.connect(lambda: self.canvas._mode or self.save_camera())
        now = float(self.frame) if self.frame is not None else 0.0
        self.first, self.last = (self.stage.GetStartTimeCode(), self.stage.GetEndTimeCode()) \
            if self.stage.HasAuthoredTimeCodeRange() else (now, now)
        self.span = timeline.Span(self.first, self.last, now)
        self.side, self.layers = layers.LayerList(self), layers.LayerList(self, self.span)
        self._build_properties()
        self._build_actions()

        self.left = QtWidgets.QWidget()
        self.left.setFixedWidth(theme.SIZE["panel-left"])
        self.left_box = QtWidgets.QVBoxLayout(self.left)
        self.left_box.setContentsMargins(0, 0, 0, 0)
        self.left_box.addWidget(self.side)
        middle = QtWidgets.QVBoxLayout()
        middle.setContentsMargins(0, 0, 0, 0)
        middle.setSpacing(0)
        middle.addWidget(self.canvas, 1)
        middle.addWidget(self._build_strip())
        upper = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(upper)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.left)
        row.addLayout(middle, 1)
        row.addWidget(self.props)
        self.split = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.split.setHandleWidth(5)
        self.split.setChildrenCollapsible(False)
        self.split.addWidget(upper)
        self.split.addWidget(self._build_timeline())
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 0)
        whole = QtWidgets.QWidget()
        whole.setObjectName("chrome")
        col = QtWidgets.QVBoxLayout(whole)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        col.addWidget(self._build_topbar())
        col.addWidget(self.split, 1)
        self.setCentralWidget(whole)
        self._fill_looks()

    def _build_actions(self):
        def action(text, go, key=None, checkable=False):
            a = (QtGui if hasattr(QtGui, "QAction") else QtWidgets).QAction(text, self)
            if key:
                a.setShortcut(QtGui.QKeySequence(key))
            a.setCheckable(checkable)
            (a.toggled if checkable else a.triggered).connect(go)
            self.addAction(a)      # its key works with the menu closed
            return a
        self.denoise_action = action("Denoise\tD", self.set_denoise, checkable=True)
        self.denoise_action.setEnabled(not self.denoiser.problem)
        self.save_action = action("Save EXR", lambda *_: self.save_comp(), QtGui.QKeySequence.Save)
        self.develop_action = action("Develop still", lambda *_: self.develop_still(), "Ctrl+D")
        self.undo_action = action("Undo light or camera change", lambda *_: self.undo(), QtGui.QKeySequence.Undo)
        self.redo_action = action("Redo light or camera change", lambda *_: self.undo(redo=True), QtGui.QKeySequence.Redo)
        self._undo_changed()

    def _build_topbar(self):
        bar = QtWidgets.QWidget()
        bar.setFixedHeight(theme.SIZE["topbar"])
        grid = QtWidgets.QGridLayout(bar)
        grid.setContentsMargins(16, 0, 16, 0)
        grid.setHorizontalSpacing(10)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)
        name = theme.label(os.path.splitext(os.path.basename(self.shot))[0], "title")
        name.setToolTip(os.path.abspath(self.shot))
        self.app_button = theme.MenuButton("Punk-Manager", "text-muted")
        theme.describe(self.app_button, "Menu", "Everything the app can do, with its keys.")
        box = QtWidgets.QHBoxLayout()
        box.setSpacing(8)
        box.addWidget(name)
        box.addWidget(self.app_button)
        box.addStretch(1)
        grid.addLayout(box, 0, 0)
        switches = QtWidgets.QFrame()
        switches.setObjectName("switches")
        box = QtWidgets.QHBoxLayout(switches)
        box.setContentsMargins(2, 2, 2, 2)
        box.setSpacing(2)
        self.workspaces = {}
        for text, tip in (("Light", "The cameras at the left, a large picture, and the layers and effects under it."),
                          ("Animate", "A taller timeline, with the cameras in it too.")):
            b = self.workspaces[text] = theme.button(text, "switch", lambda text=text: self.set_workspace(text))
            b.setCheckable(True)
            theme.describe(b, text, tip)
            box.addWidget(b)
        grid.addWidget(switches, 0, 1)
        box = QtWidgets.QHBoxLayout()
        box.setSpacing(10)
        box.addStretch(1)
        self.toggles = {}
        for side, text, tip in (("left", "Cameras", "Shows or hides them at the left. Hidden, they are in the timeline."),
                                ("bottom", "Timeline", "Shows or hides the layers, the effects and their timeline."),
                                ("right", "Properties", "Shows or hides the properties.")):
            b = self.toggles[side] = theme.IconButton("ui/panel-" + side, size=(32, 30), plate=True)
            b.clicked.connect(lambda on, side=side: self.show_panel(side, on))
            theme.describe(b, text, tip)
            box.addWidget(b)
        box.addSpacing(10)
        save = theme.button("Save EXR", "primary", self.save_action.trigger)
        theme.describe(save, "Save EXR", "Saves the comp as a new version of a linear EXR.", "Ctrl S")
        box.addWidget(save)
        grid.addLayout(box, 0, 2)
        return bar

    def _build_strip(self):
        """Under the picture: which image, the frame, the view's exposure and colours."""
        strip = QtWidgets.QWidget()
        strip.setFixedHeight(46)
        bar = self.strip_box = QtWidgets.QHBoxLayout(strip)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        self.view_box = theme.Combo()
        self.view_box.addItems(VIEWS)
        self.view_box.setFixedWidth(164)
        theme.describe(self.view_box, "Image", "Comp: the lights with your changes. Unadjusted: without them. Beauty: the "
                       "renderer's own image. Beauty - unadjusted should be black.", "1 to 5")
        self.view_box.currentIndexChanged.connect(self._set_view)
        bar.addWidget(self.view_box)
        self.wipe_at = 0.5
        self.wipe_button = theme.IconButton("ui/tool-wipe", size=(32, 30), plate=True)
        self.wipe_button.clicked.connect(lambda *_: self._wipe_menu())
        theme.describe(self.wipe_button, "Wipe", "Compares with another image. Drag the line in the picture.")
        bar.addWidget(self.wipe_button)
        bar.addSpacing(8)
        self.frame_spin = theme.Number(-1e6, 1e6, 0.2, 0)
        self.frame_spin.setFont(theme.font(weight=600))
        self.frame_spin.setValue(self.span.frame)
        theme.describe(self.frame_spin, "Frame", "Drag it, or click to type. A frame outside the shot can be typed too. "
                       "%g frames per second." % self.stage.GetTimeCodesPerSecond(), "\u2190 \u2192")
        self.frame_spin.valueChanged.connect(self.set_frame)
        self.frame_spin.dragging.connect(self._drag_all)
        bar.addWidget(self.frame_spin)
        self.frame_slider = theme.FrameSlider(self.first, self.last, self.span.frame)
        theme.describe(self.frame_slider, "Frames", "Drag to go through the shot.", "\u2190 \u2192")
        self.frame_slider.valueChanged.connect(self.set_frame)
        self.frame_slider.dragging.connect(self._drag_all)
        bar.addWidget(self.frame_slider, 1)
        self.strip_gap = QtWidgets.QWidget()
        bar.addWidget(self.strip_gap, 1)
        bar.addSpacing(8)
        bar.addWidget(theme.Picture("parameters/view-exposure"))
        self.exp_spin = theme.Number(signed=True)
        self.exp_spin.valueChanged.connect(self._set_exposure)
        bar.addWidget(self.exp_spin)
        bar.addSpacing(8)
        bar.addWidget(theme.Picture("parameters/view-colours"))
        self.look_button = theme.MenuButton("", "text-muted")
        self.look_menu = QtWidgets.QMenu(self)
        self.look_button.setMenu(self.look_menu)
        bar.addWidget(self.look_button)
        return strip

    def _build_timeline(self):
        """The render layers and their frames (4.14)."""
        SIZE, span = theme.SIZE, self.span
        self.timeline = QtWidgets.QWidget()
        self.timeline.setObjectName("timeline")
        col = QtWidgets.QVBoxLayout(self.timeline)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        def side(height, margins, spacing):
            """A part over or under the names."""
            w = QtWidgets.QWidget()
            w.setFixedSize(SIZE["timeline-names"], height)
            box = QtWidgets.QHBoxLayout(w)
            box.setContentsMargins(*margins)
            box.setSpacing(spacing)
            return w, box
        top, row = side(32, (10, 4, 8, 0), 10)
        self.tl_frame = theme.Number(-1e6, 1e6, 0.2, 0, hot=True)
        self.tl_frame.setFont(theme.font("title", 600))
        layers._quiet(self.tl_frame, self.tl_frame.setValue, span.frame)
        self.tl_frame.valueChanged.connect(self.set_frame)
        self.tl_frame.dragging.connect(self._drag_all)
        theme.describe(self.tl_frame, "Frame", "Drag it, or click to type. A frame outside the shot can be typed too.", "\u2190 \u2192")
        self.play_button = theme.IconButton("ui/play", "ui/pause", (24, 24))
        self.play_button.clicked.connect(lambda on: self.play(on))
        self.play_button.setEnabled(self.last > self.first)
        theme.describe(self.play_button, "Play", "Plays the work area, over and over. Each frame waits for its first image "
                       "from every render layer, so it can be slower than the shot.", "Space")
        self.filter = theme.field("Search", self.layers.set_filter)
        theme.describe(self.filter, "Search", "Shows only the layers, lights and values with this in their name, and what they are in.")
        row.addWidget(self.tl_frame)
        row.addWidget(theme.label("%g fps" % self.stage.GetTimeCodesPerSecond(), "tlHead"))
        row.addWidget(self.play_button)
        row.addStretch(1)
        self.filter.setFixedWidth(230)
        row.addWidget(self.filter)
        heads, row = side(22, (8, 0, 8, 0), 6)

        def head(what, width=None, align=QtCore.Qt.AlignCenter):
            if "/" in what:
                w = theme.Picture(what)
            else:
                w = theme.label(what, "tlHead")
                w.setAlignment(align | QtCore.Qt.AlignVCenter)
            if width:
                w.setFixedWidth(width)
            row.addWidget(w)
            return w
        theme.describe(head("In", 18), "In the comp", "The eye: a render layer or a light is in the picture, or left out.")
        theme.describe(head("S", 18), "Solo", "Only what is soloed is seen.", "S")
        head("", 14)
        head("#", 18)
        row.addSpacing(20)
        head("Layer")
        row.addStretch(1)
        theme.describe(head("Stops"), "Stops", "Exposure in the comp: of one light in one render layer.")
        theme.describe(head("Tint", 26), "Tint", "Colour in the comp: of one light in one render layer.")
        names = QtWidgets.QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(top)
        names.addWidget(heads)
        self.zoom_bar, self.work_bar = timeline.RangeBar(span, "zoom"), timeline.RangeBar(span, "work")
        self.ruler = timeline.FrameRuler(span)
        self.ruler.picked.connect(self.set_frame)
        self.ruler.dragging.connect(self._drag_all)
        times = QtWidgets.QVBoxLayout()
        times.setSpacing(0)
        for w in (self.zoom_bar, self.ruler, self.work_bar):
            times.addWidget(w)
        line = QtWidgets.QHBoxLayout()
        line.setContentsMargins(0, 0, theme.SCROLL_W, 0)     # over the bars, not the scroll bar
        line.setSpacing(0)
        line.addLayout(names)
        line.addLayout(times, 1)
        col.addLayout(line)
        col.addWidget(theme.line())
        col.addWidget(self.layers, 1)
        col.addWidget(theme.line())
        foot, row = side(26, (8, 0, 8, 0), 6)
        reset = theme.button("Reset all lights", "link", self.reset_layers)
        theme.describe(reset, "Reset all lights", "Takes the comp's changes off every light in every render layer.")
        effect = theme.MenuButton("Add effect", "tl-value")
        effect.setFixedHeight(22)
        menu = QtWidgets.QMenu(effect)
        menu.aboutToShow.connect(lambda: (menu.clear(), self._effect_menu(menu)))
        effect.setMenu(menu)
        theme.describe(effect, "Add effect", "Film or Denoise on one render layer. It gets a row above that layer.")
        row.addWidget(effect)
        row.addSpacing(8)
        row.addWidget(reset)
        row.addStretch(1)
        self.zoom = theme.Slider(0.0, 1.0, 0.0, 0.05, decimals=3)
        self.zoom.setFixedWidth(150)
        self.zoom.track = "well"
        self.zoom.setEnabled(span.end - span.first > 5)
        self.zoom.valueChanged.connect(span.set_zoomed)
        span.changed.connect(lambda: self.zoom.setValue(span.zoomed()))
        theme.describe(self.zoom, "Zoom", "Right is closer, around the frame that is shown. Double-click shows the whole shot.", "Ctrl wheel")
        line = QtWidgets.QHBoxLayout()
        line.setSpacing(0)
        line.addWidget(foot)
        line.addSpacing(timeline.PAD)
        line.addWidget(self.zoom)
        line.addStretch(1)
        col.addLayout(line)
        self.timeline.setMinimumHeight(170)
        return self.timeline

    def _build_properties(self):
        self.props = properties.Properties()
        self.props.setFixedWidth(theme.SIZE["panel-right"])
        self.props.light.edit.connect(self.edit_light)
        self.props.light.editing.connect(self._edit_steps)
        self.props.light.dragging.connect(self._drag_all)
        self.props.light.key.connect(self.toggle_key)
        self.props.comp.to_light.clicked.connect(lambda *_: self.to_light(*self.props.comp.row.key[1:3]))
        self.props.comp.split.clicked.connect(lambda on: self.split_group(*self.props.comp.row.key[1:3], on))
        camera = self.props.camera
        camera.edit.connect(self.edit_camera)
        camera.dragging.connect(self._edit_steps)
        camera.dragging.connect(self._drag_all)
        camera.key.connect(lambda name: self.toggle_key(str(self.camera), name))
        camera.move.tick.toggled.connect(lambda on: self.unlock_camera(on))
        camera.hold.tick.toggled.connect(lambda on: self.lock_view(on))
        self.facts = {name: f.value for name, f in self.props.render.facts.items()}
        self.props.render.restart.clicked.connect(lambda *_: self.sync_sessions(restart=True))
        self.effects = {name: p.tick for name, p in self.props.film.effects.items()}
        self.develop_button = self.props.film.develop
        menu = QtWidgets.QMenu(self.props.film.stock)
        menu.aboutToShow.connect(lambda: self.fill_film_menu(menu, self._effect_target()))
        self.props.film.stock.setMenu(menu)
        self.develop_button.clicked.connect(lambda *_: self.develop_still())

    # -- panels ----------------------------------------------------------------
    def set_workspace(self, name):
        """Light: the cameras at the left. Animate: in a taller timeline."""
        animate = name == "Animate"
        self.props.show()
        self.show_panel("bottom", True)
        self.show_panel("left", not animate)
        high = 470 if animate else 330
        self.split.setSizes([max(300, self.height() - 48 - high), high])
        for text, b in self.workspaces.items():
            b.setChecked(animate == (text == "Animate"))
        name = "Animate" if animate else "Light"
        if name != self.state.workspace:
            self.state.workspace = name
            self._save_timer.start(400)

    def show_panel(self, side, on):
        if side == "left":
            self.left.setVisible(on)
            self.strip_box.setContentsMargins(0 if on else 10, 0, 0, 0)
            self.layers.places = not on       # nothing is listed twice
            self._fill_layers()
        elif side == "right":
            self.props.setVisible(on)
        else:
            self.timeline.setVisible(on)
            self.frame_slider.setVisible(not on)
            self.frame_spin.setVisible(not on)
            self.strip_gap.setVisible(on)
        for name, w in (("left", self.left), ("bottom", self.timeline), ("right", self.props)):
            self.toggles[name].setChecked(not w.isHidden())

    def say(self, text, ms=5000):
        """A message over the picture, for a while."""
        self._said = (text, time.time() + ms / 1000.0)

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

        def add_views(to, name):
            for v in self.displays.views(name):
                self._add_choice(to, v, not now.film and (name, v) == (now.display, now.view),
                    lambda v=v: self.set_look(name, v))

        menu.addSection(screen)
        add_views(menu, screen)
        if len(screens) > 1:
            menu.addSection("Other displays")
        for name in screens:
            if name != screen:
                add_views(menu.addMenu(name), name)
        menu.addSection("Film")
        self._add_films(menu, now if now.film else None, self.set_film)
        self.look_button.setText(now.title)
        self.look_button.updateGeometry()
        theme.describe(self.look_button, "Colour view", "How the picture's colours are shown. Saved EXRs stay linear. " + (
            "The passes are rendered on this film; changing only the print needs no render." if now.film else
            "Config: %s" % (self.displays.path or "none")))
        theme.describe(self.exp_spin, "View exposure", (
            "Exposure of the film, before its curves: it changes contrast and colour too." if now.film else
            "Brightness of the view only, in stops. Saved EXRs stay as they are."), "+ \u2212")
        for w in (self.develop_button, self.develop_action):
            w.setEnabled(bool(now.film))
        theme.describe(self.develop_button, "Develop still", (
            "Saves the comp and develops it with these effects. The still stays until something changes, or Esc."
            if now.film else "Needs a film: tick the Film layer, or pick one under the picture."), "Ctrl D")
        if now.film:
            self._last_film = (now.film.name, now.print.name if now.print else None)
        else:
            self._last_screen = (now.display, now.view)
        self._show_effects()

    @staticmethod
    def _add_choice(to, text, on, go):
        a = to.addAction(text)
        a.setCheckable(True)
        a.setChecked(on)
        a.triggered.connect(lambda *_: go())

    def _add_films(self, menu, now, choose):
        """now: the film look there is, or None. choose(film, print)."""
        if self._no_film():
            menu.addAction("Film: " + self._no_film()).setEnabled(False)
            return

        def add(to, films):
            for s in films:
                tungsten = s.tungsten and "tungsten" not in s.title.lower()
                self._add_choice(to, s.title + (" (tungsten)" if tungsten else ""), bool(now) and now.film is s,
                                 lambda s=s: choose(s.name))
        top, rest = self.films.menu()
        add(menu, top)
        if rest:
            add(menu.addMenu("More films"), rest)
        prints = menu.addMenu("Print")
        prints.setEnabled(bool(now and now.print))
        for s in self.films.prints() if now and now.print else ():
            self._add_choice(prints, s.title, now.print is s, lambda s=s: choose(now.film.name, s.name))

    def fill_film_menu(self, menu, name):
        """The stocks for a pass, or for the whole picture (name: None)."""
        for a in menu.actions():
            if a.menu():
                a.menu().deleteLater()
        menu.clear()
        if name is None:
            self._add_films(menu, self.look if self.look.film else None, self.set_film)
        else:
            self._add_films(menu, self._run(name).want, lambda film, print_=None: self.add_effect(name, "film", film, print_))

    # -- effects on one pass (4.15) ---------------------------------------------
    def _run(self, name):
        return next(r for r in self.runs if r.name == name)

    def _effect_target(self):
        """The pass the selected effect is on; None: the whole picture."""
        key = self.selected
        return key[1] if key and key[0] == "effect" and len(key) == 3 else None

    def _effect_menu(self, menu, names=None):
        """Add effects to these passes: by default the selected one first, then the others."""
        if names is None:
            now = self.selected[1] if self.selected and (
                self.selected[0] in ("pass", "light") or len(self.selected) == 3) else None
            names = sorted((r.name for r in self.runs), key=lambda n: n != now)
        for i, name in enumerate(names):
            if i:
                menu.addSeparator()
            for kind in ("film", "denoise"):
                a = menu.addAction("%s on %s" % (kind.capitalize(), name))
                a.setEnabled(kind not in self.state.passes[name] and not (
                    self._no_film() if kind == "film" else self.denoiser.problem))
                a.triggered.connect(lambda *_, name=name, kind=kind: self.add_effect(name, kind))

    def add_effect(self, name, kind, film=None, print_=None):
        """Put an effect on one pass, switched on; for film also: choose another stock."""
        e = self.state.passes[name].setdefault(kind, {})
        e["on"] = True
        if kind == "film":
            if film is None and "film" not in e:
                top, rest = self.films.menu() if not self._no_film() else ((), ())
                film, print_ = self._last_film or (next((s.name for s in list(top) + list(rest)), None), None)
            if film is not None:
                e["film"], e["print"] = film, print_
        self._effects_changed(name, kind)
        QtCore.QTimer.singleShot(0, lambda: self.select(("effect", name, kind)))

    def remove_effect(self, name, kind):
        self.state.passes[name].pop(kind, None)
        if self.selected == ("effect", name, kind):
            self.selected = ("pass", name)
        self._effects_changed(name, kind)

    def effect_switched(self, name, kind, on):
        """The eye of an effect."""
        if name is None:
            self.film_toggled(on) if kind == "film" else self.set_denoise(on)
            return
        self.state.passes[name][kind]["on"] = bool(on)
        self._effects_changed(name, kind)

    def _effects_changed(self, name, kind):
        if kind == "film":
            self._make_pass_film(self._run(name))
        self._clean_next = None
        self._save_timer.start(400)
        self.dirty = True
        # Not now: this can be the click on a row that goes.
        QtCore.QTimer.singleShot(0, self._fill_layers)

    def _make_pass_film(self, r, wait=False):
        """Make the look of the film on this pass alone. pump() takes it from there; wait: it is there at once."""
        e, r.making = self.state.passes[r.name].get("film"), None
        if not e or not e.get("on", True):
            return self._pass_film(r, None)
        try:
            if self._no_film():
                raise RuntimeError(self._no_film())
            film, print_ = self.films.find(e.get("film"), e.get("print"))
            if wait:
                r.want = self.films.look(film, print_)
            else:
                r.making = (film, print_, self._maker.submit(self.films.look, film, print_))
        except RuntimeError as problem:
            e["on"] = False
            self.say("Film on %s: %s" % (r.name, problem), 10000)
            r.want = None

    def _pass_film(self, r, look):
        r.making, r.want = None, look
        if hasattr(self, "timer") and r in self.live_runs() and self._film_of(r) != r.film:
            self._film_failed = None
            self.sync_sessions()
        self.dirty = True

    def _pass_looks_made(self):
        for r in self.runs:
            if r.making and r.making[2].done():
                try:
                    look = r.making[2].result()
                except Exception as problem:
                    self.state.passes[r.name]["film"]["on"] = False
                    self.say("Film on %s: %s" % (r.name, problem), 10000)
                    look = None
                self._pass_film(r, look)
                self._show_effects()

    def _film_of(self, r):
        """The film a pass is to be rendered on: the whole picture's goes before its own."""
        return self.film or (r.want.film.path if r.want else None)

    def _changing(self):
        """The live passes whose images on screen are on another film than they will be."""
        return [r for r in self.live_runs() if r.film != r.shown_film or r.film != self._film_of(r)]

    def _pass_clean(self, r):
        """Is this pass denoised on its own? Not when the whole picture is."""
        e = self.state.passes[r.name].get("denoise")
        return bool(e and e.get("on", True)) and not self.state.denoise and not self.denoiser.problem

    def _cleans(self):
        """Is anything on screen denoised?"""
        return self.denoising() or any(self._pass_clean(r) for r in self._shown_runs())

    def _shown_runs(self):
        return [r for r in self.runs if r.images and self.state.pass_shown(r.name, self.shown_frame)]

    def _show_effects(self):
        """The effects, as things are."""
        rows = self.effect_rows
        if not rows:
            return
        no_film, no_clean = self._no_film(), self.denoiser.problem
        for row, on, problem, about, tip in (
                (rows["film"], bool(self._making or self.look.film), no_film, "On the whole picture",
                 "Renders the passes on a film stock. Its effects are added when a still is developed."),
                (rows["denoise"], self.denoising(), no_clean, "On the whole picture",
                 "Shows the picture denoised. Doesn't render again.")):
            row.on.blockSignals(True)
            row.on.setChecked(on)
            row.on.blockSignals(False)
            row.on.update()
            row.on.setEnabled(not problem)
            row.set_about("Not available" if problem else about, "Not available: %s" % problem if problem else tip)
        rows["film"].stock.setText(self.look.title if self.look.film else "Choose")
        for r in self.runs:
            for kind, over, problem in (("film", self._making or self.look.film, no_film), ("denoise", self.denoising(), no_clean)):
                row, e = rows.get((r.name, kind)), self.state.passes[r.name].get(kind)
                if not row or e is None:
                    continue
                layers._quiet(row.on, row.on.setChecked, e.get("on", True) and not problem)
                row.on.update()
                row.on.setEnabled(not problem)
                row.set_about("Not available" if problem else "Waits: the whole picture has it" if over else "Only on " + r.name,
                              "Not available: %s" % problem if problem else
                              "%s for %s alone. Right-click to remove it." % (kind.capitalize(), r.name))
                if row.stock:
                    stock = self.films.stocks.get(e.get("film"))
                    row.stock.setText(r.want.title if r.want else stock.title if stock else "Choose")
        for row in rows.values():
            row.track.update()
            if row.stock:
                row.stock.updateGeometry()
        row = self._row(self.selected)
        if isinstance(row, layers.EffectRow) and row.stock:
            self.props.film.stock.setText(row.stock.text())
            self.props.film.stock.updateGeometry()
        self._mark_film()
        self.props.sync()

    def _mark_film(self):
        """A tint is approximate for a light in a pass on film."""
        key = self.selected
        self.props.comp.set_film(bool(self.look.film or (key and key[0] == "light" and self._run(key[1]).want)))

    def film_toggled(self, on):
        """The Film layer's tick: the last film, or the last view without one."""
        if on:
            top, rest = self.films.menu() if not self._no_film() else ((), ())
            first = next(iter(list(top) + list(rest)), None)
            if self._last_film or first:
                self.set_film(*(self._last_film or (first.name,)))
                return
        name, view = self._last_screen or (None, None)
        if name not in self.displays.displays():
            name = self.displays.displays()[0]
        if view not in self.displays.views(name):
            view = self.displays.views(name)[0]
        self.set_look(name, view)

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
            self.say("Colour: %s" % e, 10000)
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
            self.say("Film: %s" % e, 10000)
        else:
            self._making = (film, print_, self._maker.submit(self.films.look, film, print_))
        QtCore.QTimer.singleShot(0, self._fill_looks)

    def _look_made(self):
        film, print_, future = self._making
        self._making = None
        try:
            look = future.result()
        except Exception as e:
            self.say("Film: %s" % e, 10000)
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
        """Every live pass on its new film at once, or back when a server fails."""
        live, waiting = self.live_runs(), self._changing()
        if self.film == self.shown_film and not waiting:
            self._film_failed = None
            for r in live:         # another print, or the film of a pass that had none on screen
                look = None if self.film else r.want
                if r.look is not look:
                    r.look, self.dirty = look, True
            return
        if self._film_failed:
            text, self._film_failed = self._film_failed, None
            print("Film: " + text, flush=True)
            if self.film != self.shown_film:
                self._use_look(self.displays.look, self._look_json(self.displays.look))
                self.say("Film: back to %s: %s" % (self.look.title, text), 15000)
            else:
                for r in waiting:
                    e = self.state.passes[r.name].get("film")
                    if e and r.look:
                        e.update(self._look_json(r.look), on=True)
                    elif e:
                        e["on"] = False
                    r.making, r.want = None, r.look
                self._save_timer.start(400)
                self.sync_sessions()
                self.say("Film on %s: not changed: %s" % (", ".join(r.name for r in waiting), text), 15000)
        elif all(r.next for r in waiting) and all(r.film == self._film_of(r) for r in waiting) and not self._late():
            for r in live:
                r.held = None
                if r.next:
                    (r.images, r.msg, r.no_alpha), r.next = r.next, None
                r.shown_film, r.look = r.film, None if self.film else r.want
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

    def _build_menus(self):
        # Single keys are keyPressEvent's: as shortcuts they would also fire while a number is typed.
        menu = QtWidgets.QMenu(self)

        def add(text, go):
            menu.addAction(text).triggered.connect(lambda *_: go())
        menu.addAction(self.save_action)
        menu.addAction(self.develop_action)
        menu.addSeparator()
        menu.addAction(self.undo_action)
        menu.addAction(self.redo_action)
        menu.addSeparator()
        for i, name in enumerate(VIEWS):
            add("%s\t%d" % (name, i + 1), lambda i=i: self.view_box.setCurrentIndex(i))
        menu.addAction(self.denoise_action)
        add("Back to the camera\tR", self.reset_camera)
        menu.addSeparator()
        add("Play\tSpace", self.play)
        add("Work area begins here\tB", lambda: self.work_from(True))
        add("Work area ends here\tN", lambda: self.work_from(False))
        add("Key before\tJ", lambda: self.step_key(-1))
        add("Key after\tK", lambda: self.step_key(1))
        menu.addSeparator()
        add("Solo the selected layer\tS", self.toggle_solo)
        add("Reset all lights in the comp", self.reset_layers)
        add("Restart the render servers\tF5", lambda: self.sync_sessions(restart=True))
        menu.addSeparator()
        add("Quit", self.close)
        self.app_button.setMenu(menu)

    def _fill_layers(self):
        """Make the rows again."""
        self.layers.fill()
        if not self.layers.places:
            self.side.fill()
        self.rows_made()

    def rows_made(self):
        """The list has new rows: put the app's state on them."""
        self._mark_camera()
        self._show_effects()
        self.select(self.selected)

    def _mark_camera(self):
        can = passes.camera_movable(self.stage, str(self.camera or ""))
        for path, row in self.camera_rows.items():
            here = path == str(self.camera)
            row.lock.blockSignals(True)
            row.lock.setChecked(here and self.unlocked)
            row.lock.blockSignals(False)
            row.lock.update()
            row.lock.setVisible(here)
            row.lock.setEnabled(can)
            theme.describe(row.lock, "Padlock", (
                "Open: moving the view moves the shot's camera, saved in the lighting layer. Closed: only the view moves."
                if can else "This camera is animated in several steps: it can't be moved here."))
            focal = passes.camera_values(self.stage, path, self.frame)["focal"]
            about = "%.0f mm" % focal if focal else "Camera"
            if here:
                about += ", moves with the view" if self.unlocked else ", view held" if self.state.lock_view else \
                    ", in view" if len(self.cameras) > 1 else ""
            row.set_about(about, path + ("" if here else "\nDouble-click to look through it."))
        if self.camera:
            self.props.camera.refresh(self)
        self.props.sync()

    def row_opened(self, key):
        """A double-click on a layer."""
        if self._row(key) is self.camera_rows.get(key[1] if isinstance(key, tuple) else None):
            self.go_to_camera(key[1])

    def popup_menu(self, key, pos):
        menu = self.row_menu(key)
        if menu:
            menu.popup(pos)

    def row_menu(self, key):
        """What a right-click on a layer offers, or None."""
        row = self._row(key)
        if isinstance(row, layers.CameraRow):
            return self.camera_menu(key[1])
        one = isinstance(row, layers.EffectRow) and row.target is not None
        if not one and not isinstance(row, (layers.LayerRow, layers.PassRow)):
            return None
        menu = QtWidgets.QMenu(self)
        menu.setAttribute(QtCore.Qt.WA_DeleteOnClose)

        def add(text, go, on=None):
            a = menu.addAction(text)
            a.setCheckable(on is not None)
            a.setChecked(bool(on))
            a.triggered.connect(lambda *_: go())
            return a
        if one:
            add("On", lambda: self.effect_switched(key[1], key[2], not row.on.isChecked()), row.on.isChecked())
            add("Remove\tDel", lambda: self.remove_effect(key[1], key[2]))
            return menu
        add("Solo\tS", lambda: self.toggle_solo(key), row.solo)
        if isinstance(row, layers.PassRow):
            menu.addSeparator()
            add("Begin at this frame\tAlt+[", lambda: self.trim(True, key))
            add("End at this frame\tAlt+]", lambda: self.trim(False, key))
            add("Whole shot", lambda: row.set_ends(None, None)).setEnabled(row.track.bounds != (None, None))
            menu.addSeparator()
            self._effect_menu(menu, [key[1]])
        if isinstance(row, layers.LayerRow):
            l = row.layer
            if l.parts:
                add("Split into parts", lambda: self.split_group(key[1], key[2], not l.split), l.split)
            menu.addSeparator()
            if l.lights:
                add("To light", lambda: self.to_light(key[1], key[2])).setEnabled(
                    l.stops != 0.0 or tuple(l.tint) != (1.0, 1.0, 1.0))
            add("Reset", row.reset).setEnabled(l.adjusted())
        return menu

    def toggle_solo(self, key=None):
        """Solo a light or a pass, or not any more. None: the selected one."""
        row = self._row(self.selected if key is None else key)
        if isinstance(row, (layers.LayerRow, layers.PassRow)):
            row.set_solo(not row.solo)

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
        """Its key: ("light", pass, group[, part]), ("pass", name), ("camera", path) or ("effect"[, pass], kind)."""
        if not key:
            return None
        if key[0] == "light":
            return self.rows.get(tuple(key[1:]))
        if key[0] == "effect":
            return self.effect_rows.get(key[1] if len(key) == 2 else tuple(key[1:]))
        return {"pass": self.pass_rows, "camera": self.camera_rows}[key[0]].get(key[1])

    def select(self, key):
        """Select a row, by its key; None, or what is gone: nothing. A light in a
        render layer that was closed: the render layer."""
        row = self._row(key)
        if row is None and key and key[0] == "light":
            key = key[:3] if len(key) > 3 and self._row(key[:3]) else ("pass", key[1])
            row = self._row(key)
        self.selected = key if row else None
        for other in self.layers.every() + ([] if self.layers.places else self.side.every()):
            other.select(other is row)
        self._mark_film()
        self.props.show_row(row)
        if isinstance(row, layers.EffectRow) and row.stock:
            self.props.film.stock.setText(row.stock.text())
            self.props.film.stock.updateGeometry()
        if isinstance(row, layers.CameraRow):
            self.props.camera.setVisible(key[1] == str(self.camera))      # the settings are of the one in view
            self.props.camera.refresh(self)

    def _touch(self, *_):
        self.dirty = True

    def _set_view(self, i):
        self.view = i
        self.dirty = True

    def _set_wipe(self, i):
        """0: no wipe, else the image of VIEWS that is at the right of the line, from 1."""
        self.wipe_view = None if i == 0 else i - 1
        self.wipe_button.setChecked(i != 0)
        self.dirty = True

    def _move_wipe(self, at):
        self.wipe_at = at
        self.dirty = True

    def _wipe_menu(self):
        on = self.wipe_view
        self.wipe_button.setChecked(on is not None)
        menu = QtWidgets.QMenu(self)
        menu.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        for i, name in enumerate(("Off",) + VIEWS[:3]):
            a = menu.addAction(name)
            a.setCheckable(True)
            a.setChecked(i == (0 if on is None else on + 1))
            a.triggered.connect(lambda *_, i=i: self._set_wipe(i))
        menu.popup(self.wipe_button.mapToGlobal(QtCore.QPoint(0, -menu.sizeHint().height())))

    def _set_exposure(self, v):
        self.exposure = float(v)
        self.dirty = True

    def _layers_changed(self):
        self.dirty = True
        self.props.sync()
        self._save_timer.start(400)

    def reset_layers(self):
        for l in self.state.every():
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
        self.state.set_groups(self.groups, [r.name for r in self.runs])
        for r in self.runs:
            room = self.image_room(r.name)
            for l in self.state.sets[r.name].values():   # more lights than when they were split
                if room >= 0:
                    break
                if l.split:
                    l.split = False
                    room += len(comp.PARTS) - 1
            r.specs, r.names = passes.group_aovs(self.groups, self.state.images(r.name))
            # Always asked for where there is room, so that Denoise itself renders nothing.
            r.guides = not self.denoiser.problem and self.image_room(r.name) >= len(denoise.GUIDES)
            if r.guides:
                r.specs += denoise.GUIDES

    def image_room(self, name):
        """How many more images a pass's server has room for."""
        extra = len((self.cfg.get("serve") or {}).get("aovs") or [])
        return passes.MAX_IMAGES - extra - len(self.state.images(name))

    def split_group(self, name, group, on):
        """Show a light of a pass as its parts, or as one layer again. The picture
        stays as it is until the server has the other images."""
        l = self.state.sets[name][group]
        if on and not l.split and self.image_room(name) < len(comp.PARTS) - 1:
            self.say("No room to split %s: a server holds %d images. Join another light first." % (
                group, passes.MAX_IMAGES), 8000)
            self.props.comp.sync()
            return
        l.split = on
        if on:
            self.state.opened |= {("pass", name), ("light", name, group)}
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
        self.frame_spin._fit()
        self.frame_slider.setValue(frame)
        layers._quiet(self.tl_frame, self.tl_frame.setValue, frame)
        self.tl_frame._fit()
        self.span.set_frame(frame)
        self.layers.refresh_values()
        self.props.refresh(self)

    def play(self, on=None):
        """Play the work area, or stop."""
        on = (not self.playing if on is None else bool(on)) and self.last > self.first
        layers._quiet(self.play_button, self.play_button.setChecked, on)
        self.play_button.update()
        if on != self.playing:
            self.playing, self._play_next = on, 0.0
            self._drag_all(on)

    def _play_on(self):
        """The next frame, when its time has come and every pass shows this one."""
        now = time.time()
        if not self.playing or now < self._play_next or self._frame_wanted or self._late() or any(
                r.held or not r.msg for r in self.live_runs() if r.session and r.session.state != "failed"):
            return
        step = 1.0 / max(1.0, self.stage.GetTimeCodesPerSecond())
        self._play_next = max(now, self._play_next + step) if self._play_next else now + step
        a, b = self.span.work
        f = self.frame + 1
        self.set_frame(f if a <= f <= b else a)

    def work_from(self, begin):
        """The work area begins, or ends, at this frame."""
        a, b = self.span.work
        f = min(self.last, max(self.first, self.span.frame))
        self.span.set_work(*((f, max(f, b)) if begin else (min(a, f), f)))

    def _work_changed(self):
        self.state.work = None if self.span.work == (self.first, self.last) else self.span.work
        self._save_timer.start(400)

    def step_key(self, way):
        """To the nearest key before or after this frame, of what the timeline shows."""
        now = self.span.frame
        keys = [k for row, _, _ in self.layers.items if not row.isHidden() for k in row.track.keys if (k - now) * way > 1e-6]
        if keys:
            self.play(False)
            self.set_frame(min(keys, key=lambda k: abs(k - now)))

    def trim(self, begin, key=None):
        """The selected render layer begins, or ends, at this frame."""
        row = self._row(key or self.selected)
        if isinstance(row, layers.PassRow):
            a, b = row.track.ends()
            f = min(self.last, max(self.first, self.span.frame))
            a, b = (f, max(f, b)) if begin else (min(a, f), f)
            row.set_ends(None if a <= self.first else a, None if b >= self.last else b)

    def step_frame(self, n):
        """n frames on, inside the shot's range."""
        if self.frame is not None and self.last > self.first:
            self.play(False)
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
            self.say("Not saved: frame %g isn't rendered in every pass yet" % self.frame, 8000)
            return None
        self.save_layer()
        shown = self._shown_runs()
        if not shown:
            self.say("Nothing to save yet", 5000)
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
            self.say("Not saved: %s" % e, 10000)
            return None
        self.saved, problem = [path], ""
        try:
            if self._cleans():
                picture = self.denoiser(rgb, self._guides()) if self.denoising() else self._over_clean(self._raw(0))
                clean = os.path.splitext(path)[0] + ".denoised.exr"
                comp.write_exr(clean, picture, alpha,
                               dict(meta, denoised=True, denoisedFrom=os.path.abspath(path)), space)
                self.saved.append(clean)
        except (OSError, RuntimeError) as e:
            problem = ". Not the denoised one: %s" % e
        rough = [r.name for r in shown if not r.msg["converged"]]
        self.say("Saved %s%s%s" % (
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
                self.say("Not developed: %s" % e, 15000)
                return
            current = drawn == self._drawn and not self.dirty and not self._cleaning    # nothing changed meanwhile
            self.say("Developed %s%s" % (path, "  (Esc: back to live)" if current else ""), 10000)
            if current:
                self.still = png
                self.canvas.wipe = None
                self.canvas.show_rgb8(picture)
        elif self._develop_wanted and not self._developing and not self._cleaning:
            if not self.displays.look.film:
                self._develop_wanted = False
            elif self.film == self.shown_film and not self._making and not self._changing() and not self.dirty and not self._frame_wanted and all(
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
            film = self._film_of(r)
            text = passes.live_layer_text(self.stage, self.layer, self.groups, hide, self.camera, film,
                                          self.live_prims)
            structure = (tuple((g, tuple(p)) for g, p in self.groups), hide, film)
            if r.film != film:
                r.film, r.next = film, None
            if r.session is None:
                if self.film == self.shown_film:      # nothing on screen to wait for
                    r.shown_film, r.look = film, None if self.film else r.want
                # All cameras: the menu can go to another one without a new server.
                mask = parts.pass_mask(self.stage, r.pdef["prims"]) if r.pdef["prims"] else []
                r.session = session.Session(self.cfg, self.shot, r.name, mask, self.camera, self.frame,
                                            self.width_, self.device, self.lighting_path)
                r.session.set_settings(aovs=r.specs)
                r.session.set_layer(text)
                if self.view_moved():
                    r.session.set_camera(matrix=[float(v) for v in self.matrix.reshape(16)])
                r.structure = structure
                r.session.start()
            elif structure != r.structure or restart:
                # Groups, hidden domes and film only reach the renderer in the layer
                # a server starts with, so these need a new server.
                r.session.set_settings(aovs=r.specs)
                r.session.set_layer(text)
                r.structure = structure
                self._drop_notifier(r)   # its socket closes now
                r.session.restart()
            else:
                r.session.set_layer(text)
                if r.aov_specs != r.specs:   # split or joined: a running server can change these
                    r.session.set_settings(aovs=r.specs)
            r.aov_specs = list(r.specs)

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
                self.say("lighting layer: %s" % e, 5000)
                return
            self.lights_edited(save=False)

    def lights_edited(self, save=True):
        """After any change to the lighting layer: save, regroup, send."""
        if save:
            self._layer_save.stop()
            self.layer.Save()
            self._stamp_seen = self._stamp()
        self._follow_camera()
        before = [(g, tuple(p)) for g, p in self.groups]
        self.read_lights()
        if [(g, tuple(p)) for g, p in self.groups] != before:
            self._fill_layers()
        self._stage_shown()
        self._layer_dirty = False
        self.sync_sessions()

    def _follow_camera(self):
        """The camera may have been moved on the stage, or moved back."""
        if self.home is not None and self.camera:
            moved, self.home = self.view_moved(), self._camera_home()
            if not moved:
                self.matrix = self.home.copy()

    def _stage_shown(self):
        """Show what the lights and cameras are on the stage now."""
        self.layers.describe()
        self.layers.refresh_keys()
        self.props.refresh(self)
        self.props.sync()

    # -- changing a light (4.9) ------------------------------------------------
    def toggle_key(self, path, name):
        """Set a key on this frame, or take it away (4.13)."""
        if self.frame is not None:
            self._edit_layer(lambda: passes.toggle_key(self.stage, path, name, self.frame))

    def move_keys(self, holds, old, new):
        """Move the keys at a frame to another. holds: {light or camera: its settings, None: all}."""
        self.save_camera()

        def change():
            for path, names in holds.items():
                passes.move_key(self.stage, path, names or list(passes.key_times(self.stage, path)), old, new)
        self._edit_layer(change)
        self._follow_camera()

    def pick_color(self, path):
        """A light's colour, live while the dialog is open. A colour over 1 keeps its strength."""
        was = tuple(passes.light_values(self.stage, path, self.frame)["color"])
        k = max(1.0, *was)
        d = QtWidgets.QColorDialog(QtGui.QColor.fromRgbF(*[theme.srgb(max(0.0, v) / k) for v in was]), self)
        d.setWindowTitle("Colour of " + path.rsplit("/", 1)[-1])
        d.setOption(QtWidgets.QColorDialog.DontUseNativeDialog)
        d.currentColorChanged.connect(lambda c: self.edit_light(
            path, "color", tuple(k * theme.srgb(v, True) for v in (c.redF(), c.greenF(), c.blueF()))))
        self._edit_steps(True)
        if not (d.exec() if hasattr(d, "exec") else d.exec_()):
            self.edit_light(path, "color", was)
        self._edit_steps(False)
        d.deleteLater()

    def camera_named(self, path):
        return dict(self.cameras).get(str(path))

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
            self.say("Not changed: %s" % e, 10000)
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
            self.say("Lighting layer not saved: %s" % e, 15000)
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

    def to_light(self, name, group):
        """Move a group's comp exposure and tint in a pass onto its lights. They
        light every pass, so the others get the opposite in the comp. The comp
        keeps showing the adjustment until each pass's render with it arrives."""
        l = self.state.sets.get(name, {}).get(group)
        if not l or not l.lights:
            return
        stops, tint = l.stops, tuple(l.tint)
        others = [s[group] for p, s in self.state.sets.items() if p != name]
        if others and min(tint) < 0.01:
            self.say("Not moved: this tint takes a colour away completely, and the other render layers couldn't get it back", 10000)
            return
        self._forget()     # undo would take it off the light and not put it back in the comp
        for path in l.lights:
            if stops:
                passes.add_light_exposure(self.stage, path, stops)
            if tint != (1.0, 1.0, 1.0):
                passes.tint_light(self.stage, path, tint)
        l.stops, l.tint = 0.0, (1.0, 1.0, 1.0)
        for o in others:       # rounded: what was the same in every pass is exactly 0 and white again
            o.stops, o.tint = round(o.stops - stops, 6), tuple(round(a / b, 6) for a, b in zip(o.tint, tint))
        for row in self.rows.values():
            row.sync()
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
            self._stage_shown()
        self._play_on()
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
                    self.say("%s: %s" % (r.name, ev.get("message", "")), 8000)
                elif t == "session":
                    self._session_event(r, ev)
            if fresh:
                self._read(r)
        if self._making and self._making[2].done():
            self._look_made()
        self._pass_looks_made()
        self._change_film()
        self._change_frame()
        if self.shown_frame != self.frame and not self._frame_wanted and not self._late() and not any(
                r.held for r in self.live_runs()):
            self.shown_frame, self.dirty = self.frame, True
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
            if self.film != self.shown_film or r in self._changing():
                self._film_failed = "%s: %s" % (r.name, ev["message"])

    def _read(self, r):
        guides = [g.split("=")[0] for g in denoise.GUIDES] if r.guides else []
        names = ["color", "primId"] + list(r.names.values()) + guides
        try:
            images, _ = r.session.read(names)
        except (RuntimeError, TimeoutError, ValueError, KeyError):
            return   # a server that doesn't have these AOVs yet: its next image will
        groups = {key: images[name][..., :3] for key, name in r.names.items()}
        ids = images["primId"].reshape(images["color"].shape[:2])
        color = np.array(images["color"])
        no_alpha = False
        if r.structure and r.structure[1]:   # lies over another pass
            comp.fix_empty(color, ids)
            no_alpha = comp.opaque_background(color, ids)
        got = ({"color": color, "groups": groups, "ids": ids,
                "guides": {g: images[g][..., :3] for g in guides}}, r.session.last_image, no_alpha)
        if r.film != r.shown_film:
            r.next = got      # not with the look on screen: _change_film
            return
        if any(self._behind(o, o.msg) for o in self.live_runs()):
            r.held = got      # not while others show another frame: _change_frame
            return
        r.images, r.msg, r.no_alpha = got
        self.dirty = True

    def _gains(self, r, adjusted):
        gains = self.state.gains(r.name, adjusted)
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

    def _layers(self, kind):
        """[(pass, its linear image, alpha)] of the shown passes, front first, for one of VIEWS[:3]."""
        out = []
        for r in self._shown_runs():
            color = r.images["color"]
            rgb = color[..., :3] if kind == 2 else comp.reconstruct(r.images["groups"], self._gains(r, kind == 0))
            out.append((r, rgb, color[..., 3]))
        return out

    def _cover(self, r, alpha):
        """Where a pass is on film: all of the one at the bottom, its black too."""
        return alpha if r.structure and r.structure[1] else np.ones_like(alpha)

    def _stack(self, kind):
        """[(rgb, alpha)] of the shown passes, each with its own film, front first."""
        out, screen = [], self.displays.look
        for r, rgb, alpha in self._layers(kind):
            if r.look:
                # Kept: a change to another pass leaves it as it is.
                key = (r.images, None if kind == 2 else self._gains(r, kind == 0), r.look, screen)
                old = r.developed.get(kind)
                if not old or old[0] is not key[0] or old[1] != key[1] or old[2] is not key[2] or old[3] is not key[3]:
                    old = r.developed[kind] = key + (r.look.linear(rgb, self._cover(r, alpha), screen),)
                rgb = old[4]
            out.append((rgb, alpha))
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
        self._show_effects()
        self._clean_next = None
        self._save_timer.start(400)
        self.dirty = True

    def _guides(self):
        """Albedo and normals of the passes over each other, or None."""
        shown = self._shown_runs()
        if not shown or not all(r.images["guides"] for r in shown):
            return None
        return {g: comp.over([(r.images["guides"][g], r.images["color"][..., 3]) for r in shown])[0]
                for g in shown[0].images["guides"]}

    def _denoise(self, images, guides):
        """In the denoiser's thread. images: {view: picture, or a list of _raw's}; the same one only once."""
        t, done = time.perf_counter(), {}
        for img in images.values():
            if id(img) not in done:
                done[id(img)] = self._over_clean(img) if isinstance(img, list) else self.denoiser(img, guides)
        return {k: done[id(img)] for k, img in images.items()}, 1000 * (time.perf_counter() - t)

    def _raw(self, kind):
        """The shown passes with what is still to be done to each: (rgb, alpha, cover, denoise it, guides, film, screen)."""
        return [(rgb, alpha, self._cover(r, alpha), self._pass_clean(r), r.images["guides"] or None, r.look, self.displays.look)
                for r, rgb, alpha in self._layers(kind)]

    def _over_clean(self, raw):
        """The passes over each other, those that want it denoised: before their film, which is what the noise is in."""
        stack = []
        for rgb, alpha, cover, clean, guides, look, screen in raw:
            if clean:
                rgb = self.denoiser(rgb, guides)
            stack.append((look.linear(rgb, cover, screen) if look else rgb, alpha))
        return comp.over(stack)[0]

    def _looks_now(self):
        """What a picture was made for: with a film on one pass also the view."""
        own = tuple(r.look for r in self.runs)
        return (self.shown_film, own, self.displays.look if any(own) else None)

    def _clean(self, cache):
        """Denoise the views on screen; _show_clean draws them."""
        if self.denoising():
            images = {i: self._image(i, cache) for i in self._pictures()}
        else:
            raw, same = {}, not self.state.is_adjusted() and not self.carry      # then comp and unadjusted are one picture
            for i in self._pictures():
                k = 1 if i == 0 and same else i
                if k not in raw:
                    raw[k] = self._raw(k) or None
            images = {i: raw[1 if i == 0 and same else i] for i in self._pictures()}
        if any(img is None for img in images.values()):
            return
        self._clean_next = (images, self._guides() if self.denoising() else None, cache, self._looks_now())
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
            self._show_effects()
            self.say("Denoise: %s" % e, 15000)
            self.dirty = True       # as rendered, then
            return
        # Not when it was switched off, or the look on screen is for another film by now.
        if self._cleans() and film == self._looks_now() and self._draw(cache, False, clean):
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
        if self._cleans() and self._pictures():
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
                f = self.wipe_at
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
        else:
            one = [r.name for r in self.runs if r.making or r in self._changing()]
            if one:
                bits.append("Changing the film of %s\u2026" % ", ".join(one))
        states = []
        for r in self.runs:
            s, text = r.session, "off"
            if s and s.state == "running" and r.msg:
                done = r.msg["converged"]
                text = "%d spp%s" % (r.msg["spp"], "" if done else ", rendering")
                states.append("Done" if done else "Rendering")
            elif s and s.state == "failed":
                text = "servers keep ending (F5)"
                states.append("Failed")
                bits.append("%s: %s" % (r.name, text))
            elif s:
                text = "starting" if s.state in ("starting", "ended") else s.state
                states.append("Starting")
            self.pass_rows[r.name].set_info(text)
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
                ("Denoise", "off" if not self._cleans() else
                 "%.0f ms (%s)" % (self.denoise_ms, self.denoiser.on) if self.denoise_ms is not None else None)):
            self._set_text(self.facts[name], text or "\u2013")
        if self.selected and self.selected[0] == "pass":
            self.props.about.setText(self.props.row.desc.text())
        failed = "Failed" in states
        self.facts["Status"].setStyleSheet("color: %s;" % theme.C["alert"] if failed else "")
        text, until = self._said
        if text and time.time() < until:
            bits = [text]
        self.canvas.notify("    ".join(bits), failed)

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
        self._mark_camera()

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
            self.say("Camera not moved: %s" % e, 10000)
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
        self._mark_camera()
        if self.selected is None or self.selected[0] == "camera":
            self.select(("camera", path))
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
            self.say("The view is held at the camera: right-click the camera to let it go", 4000)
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
        elif k == QtCore.Qt.Key_Delete and self._effect_target():
            self.remove_effect(self.selected[1], self.selected[2])
        elif k == QtCore.Qt.Key_Space:
            self.play()
        elif k in (QtCore.Qt.Key_B, QtCore.Qt.Key_N):
            self.work_from(k == QtCore.Qt.Key_B)
        elif k in (QtCore.Qt.Key_J, QtCore.Qt.Key_K):
            self.step_key(-1 if k == QtCore.Qt.Key_J else 1)
        elif k in (QtCore.Qt.Key_BracketLeft, QtCore.Qt.Key_BracketRight) and e.modifiers() & QtCore.Qt.AltModifier:
            self.trim(k == QtCore.Qt.Key_BracketLeft)
        elif k == QtCore.Qt.Key_S:
            self.toggle_solo()
        elif k == QtCore.Qt.Key_Escape:
            self._said = ("", 0.0)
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
