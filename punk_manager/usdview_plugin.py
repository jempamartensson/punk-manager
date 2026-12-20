"""Punk-Manager panel for usdview.

Loaded through plugInfo.json (see `punk-manager usdview`). Adds a
"Punk-Manager" menu and a dock panel with:
  - cache parts: load or unload Background / Midground / Foreground, with memory
  - render passes on the lighting layer, built from the prim selection
  - lights: exposure keyed at the current frame
  - rendering: each pass in its own usdrecord process (population-masked),
    EXR metadata written afterwards, then the passes composited
"""
import os
import sys
import time

from pxr import Sdf, Tf, Usd
from pxr.Usdviewq.plugin import PluginContainer
from pxr.Usdviewq.qt import QtCore, QtWidgets

from . import config as cfgmod
from . import parts, passes, render, usdenv


class PunkPanel(QtWidgets.QWidget):
    def __init__(self, api, parent=None):
        super(PunkPanel, self).__init__(parent)
        self.api = api
        self.cfg = None
        self.shot = None
        self.layer = None
        self.lighting_path = None
        self.queue = []
        self.proc = None
        self.job = None
        self.job_t0 = 0.0
        self.batch_images = []
        self.live_proc = None
        self._build()
        # Live: the lighting layer goes to its file 16 ms after an edit, and
        # the view window (which watches the file) sends it to its server.
        self._live_save = QtCore.QTimer(self)
        self._live_save.setSingleShot(True)
        self._live_save.setInterval(16)
        self._live_save.timeout.connect(self._live_write)
        self._layer_listener = Tf.Notice.RegisterGlobally(Sdf.Notice.LayersDidChange, self._layers_changed)
        self.attach()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._refresh_memory)
        self.timer.start(2000)

    # ---------------------------------------------------------------- setup
    def _build(self):
        lay = QtWidgets.QVBoxLayout(self)
        self.shot_label = QtWidgets.QLabel()
        self.shot_label.setWordWrap(True)
        lay.addWidget(self.shot_label)
        row = QtWidgets.QHBoxLayout()
        save = QtWidgets.QPushButton("Save lighting layer")
        save.clicked.connect(self.save_layer)
        reattach = QtWidgets.QPushButton("Re-attach")
        reattach.setToolTip("Use after File > Reopen Stage")
        reattach.clicked.connect(self.attach)
        row.addWidget(save)
        row.addWidget(reattach)
        lay.addLayout(row)

        # Parts
        box = QtWidgets.QGroupBox("Cache parts (payloads)")
        bl = QtWidgets.QVBoxLayout(box)
        self.parts_table = QtWidgets.QTableWidget(0, 3)
        self.parts_table.setHorizontalHeaderLabels(["Part", "Roots", ""])
        self.parts_table.horizontalHeader().setStretchLastSection(False)
        self.parts_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        self.parts_table.verticalHeader().setVisible(False)
        bl.addWidget(self.parts_table)
        self.mem_label = QtWidgets.QLabel()
        bl.addWidget(self.mem_label)
        row = QtWidgets.QHBoxLayout()
        for text, fn in (("Load all", self.load_all), ("Unload all", self.unload_all)):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        bl.addLayout(row)
        lay.addWidget(box)

        # Passes
        box = QtWidgets.QGroupBox("Render passes (top composites over the ones below)")
        bl = QtWidgets.QVBoxLayout(box)
        self.pass_list = QtWidgets.QListWidget()
        self.pass_list.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        bl.addWidget(self.pass_list)
        row = QtWidgets.QHBoxLayout()
        self.pass_name = QtWidgets.QLineEdit()
        self.pass_name.setPlaceholderText("pass name, e.g. background")
        row.addWidget(self.pass_name)
        self.pass_type = QtWidgets.QComboBox()
        self.pass_type.addItems(list(passes.PASS_TYPES))
        row.addWidget(self.pass_type)
        bl.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        for text, fn in (("New from selection", self.new_pass), ("Add selection", self.add_selection),
                         ("Delete", self.delete_pass)):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        bl.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        for text, fn in (("Render selected", self.render_selected), ("Render all", self.render_all)):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        self.live_button = QtWidgets.QPushButton("Live")
        self.live_button.setCheckable(True)
        self.live_button.setToolTip("Open a live view of the selected pass on a render server. "
                                    "While it is on, lighting-layer edits are saved as they are made.")
        self.live_button.toggled.connect(self.toggle_live)
        row.addWidget(self.live_button)
        bl.addLayout(row)
        lay.addWidget(box)

        # Lights
        box = QtWidgets.QGroupBox("Lights")
        bl = QtWidgets.QVBoxLayout(box)
        self.light_list = QtWidgets.QListWidget()
        self.light_list.currentRowChanged.connect(self._light_picked)
        bl.addWidget(self.light_list)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Exposure"))
        self.exposure = QtWidgets.QDoubleSpinBox()
        self.exposure.setRange(-10, 10)
        self.exposure.setSingleStep(0.1)
        row.addWidget(self.exposure)
        apply_b = QtWidgets.QPushButton("Set")
        apply_b.clicked.connect(lambda: self.set_exposure(keyed=False))
        key_b = QtWidgets.QPushButton("Key at frame")
        key_b.clicked.connect(lambda: self.set_exposure(keyed=True))
        unkey_b = QtWidgets.QPushButton("Remove key")
        unkey_b.clicked.connect(self.remove_key)
        row.addWidget(apply_b)
        row.addWidget(key_b)
        row.addWidget(unkey_b)
        bl.addLayout(row)
        lay.addWidget(box)

        self.log_view = QtWidgets.QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        lay.addWidget(self.log_view, 1)

    def log(self, msg):
        self.log_view.appendPlainText(time.strftime("%H:%M:%S ") + str(msg))

    @property
    def stage(self):
        return self.api.stage

    def frame(self):
        f = self.api.frame
        if f is None or f.IsDefault():
            return int(self.stage.GetStartTimeCode() or 1001)
        return int(round(f.GetValue()))

    def attach(self):
        """(Re)bind to usdview's current stage and put the lighting layer on top."""
        stage = self.stage
        if stage is None:
            return
        self.shot = stage.GetRootLayer().realPath or stage.GetRootLayer().identifier
        self.cfg = cfgmod.load_config(self.shot, os.environ.get("PUNK_MANAGER_CONFIG"))
        self.lighting_path = cfgmod.lighting_layer_path(self.cfg, self.shot)
        self.layer = passes.open_lighting_layer(stage, self.lighting_path)
        self.shot_label.setText("<b>%s</b><br>lighting: %s<br>config: %s" % (
            os.path.basename(self.shot), self.lighting_path, self.cfg["_source"]))
        self.refresh()

    # ---------------------------------------------------------------- parts
    def refresh(self):
        self._refresh_parts()
        self._refresh_passes()
        self._refresh_lights()
        self._refresh_memory()

    def _refresh_parts(self):
        ids = parts.part_ids(self.cfg)
        self.parts_table.setRowCount(len(ids))
        for r, pid in enumerate(ids):
            loaded = parts.is_loaded(self.stage, self.cfg, pid)
            name = self.cfg["parts"][pid]["name"]
            self.parts_table.setItem(r, 0, QtWidgets.QTableWidgetItem(("● " if loaded else "○ ") + name))
            self.parts_table.setItem(r, 1, QtWidgets.QTableWidgetItem(", ".join(self.cfg["parts"][pid]["paths"])))
            b = QtWidgets.QPushButton("Unload" if loaded else "Load")
            b.clicked.connect(lambda _=False, p=pid, l=loaded: self.toggle_part(p, l))
            self.parts_table.setCellWidget(r, 2, b)
        self.parts_table.resizeColumnToContents(0)

    def _refresh_memory(self):
        if not self.cfg:
            return
        used = parts.rss_gb()
        budget = self.cfg.get("memoryBudgetGB", 64)
        warn = " (over budget)" if used > budget else ""
        self.mem_label.setText("usdview memory: %.2f GB of %s GB budget%s" % (used, budget, warn))

    def toggle_part(self, pid, loaded):
        t0 = time.time()
        before = parts.rss_gb()
        if loaded:
            parts.set_loaded(self.stage, self.cfg, unload=[pid])
        else:
            parts.set_loaded(self.stage, self.cfg, load=[pid])
        self.log("%s %s in %.2fs, memory %+.2f GB" % ("unloaded" if loaded else "loaded",
                                                      self.cfg["parts"][pid]["name"], time.time() - t0,
                                                      parts.rss_gb() - before))
        self.refresh()

    def load_all(self):
        parts.set_loaded(self.stage, self.cfg, load=parts.part_ids(self.cfg))
        self.log("loaded every part")
        self.refresh()

    def unload_all(self):
        parts.set_loaded(self.stage, self.cfg, unload=parts.part_ids(self.cfg))
        self.log("unloaded every part")
        self.refresh()

    # ---------------------------------------------------------------- passes
    def _refresh_passes(self):
        keep = {i.data(QtCore.Qt.UserRole) for i in self.pass_list.selectedItems()}
        self.pass_list.clear()
        for p in passes.list_passes(self.stage):
            pp = parts.parts_of(self.cfg, p["prims"])
            names = "+".join(self.cfg["parts"][x]["name"] for x in pp) or "no part"
            item = QtWidgets.QListWidgetItem("%s  [%s · %s]  %s" % (p["name"], p["type"], names, ", ".join(p["prims"])))
            item.setData(QtCore.Qt.UserRole, p["name"])
            self.pass_list.addItem(item)
            if p["name"] in keep:
                item.setSelected(True)

    def _selected_paths(self):
        # usdview keeps the pseudo-root selected when nothing else is, and
        # ctrl-clicking adds to it, so "/" is often in the selection.
        return [str(p.GetPath()) for p in (self.api.selectedPrims or []) if not p.IsPseudoRoot()]

    def _selected_passes(self):
        return [i.data(QtCore.Qt.UserRole) for i in self.pass_list.selectedItems()]

    def new_pass(self):
        sel = self._selected_paths()
        if not sel:
            self.log("select prims in the browser or viewport first")
            return
        name = self.pass_name.text().strip() or os.path.basename(sel[0]).lower()
        name = passes.define_pass(self.stage, name, sel, self.pass_type.currentText())
        self.log("new pass %s: %s" % (name, ", ".join(sel)))
        self._refresh_passes()

    def add_selection(self):
        sel = self._selected_paths()
        for name in self._selected_passes():
            p = passes.get_pass(self.stage, name)
            prims = p["prims"] + [s for s in sel if s not in p["prims"]]
            passes.set_pass_prims(self.stage, name, prims)
            self.log("pass %s now renders %s" % (name, ", ".join(prims)))
        self._refresh_passes()

    def delete_pass(self):
        for name in self._selected_passes():
            passes.remove_pass(self.stage, name)
            self.log("deleted pass %s" % name)
        self._refresh_passes()

    def save_layer(self):
        if self.layer:
            self.layer.Save()
            self.log("saved %s" % self.lighting_path)

    # ---------------------------------------------------------------- lights
    def _refresh_lights(self):
        t = Usd.TimeCode(self.frame())
        self._lights = passes.list_lights(self.stage, t)
        cur = self.light_list.currentRow()
        self.light_list.clear()
        for l in self._lights:
            self.light_list.addItem("%s  %s  %+.1f EV%s" % (l["path"], l["type"], l["exposure"],
                                                           "  (animated)" if l["animated"] else ""))
        if 0 <= cur < len(self._lights):
            self.light_list.setCurrentRow(cur)

    def _light_picked(self, row):
        if 0 <= row < len(getattr(self, "_lights", [])):
            self.exposure.setValue(self._lights[row]["exposure"])

    def _current_light(self):
        row = self.light_list.currentRow()
        if 0 <= row < len(self._lights):
            return self._lights[row]["path"]
        self.log("pick a light first")
        return None

    def set_exposure(self, keyed):
        path = self._current_light()
        if not path:
            return
        f = self.frame() if keyed else None
        passes.set_light_exposure(self.stage, path, self.exposure.value(), f, self.frame())
        self.log("%s exposure %+.1f%s" % (path, self.exposure.value(), " key at %d" % f if keyed else ""))
        self._refresh_lights()

    def remove_key(self):
        path = self._current_light()
        if path:
            passes.remove_light_key(self.stage, path, self.frame())
            self.log("%s removed key at %d" % (path, self.frame()))
            self._refresh_lights()

    # ---------------------------------------------------------------- live
    def toggle_live(self, on):
        if not on:
            if self.live_proc is not None:
                self.live_proc.terminate()
            return
        names = self._selected_passes()
        if not names:
            self.log("pick a pass for the live view")
            self.live_button.setChecked(False)
            return
        self.save_layer()
        cmd = [sys.executable, "-m", "punk_manager"]
        if os.environ.get("PUNK_MANAGER_CONFIG"):
            cmd += ["--config", os.environ["PUNK_MANAGER_CONFIG"]]
        cmd += ["view", self.shot, "--pass", names[0], "--frame", str(self.frame())]
        if self._camera():
            cmd += ["--camera", self._camera()]
        self.live_proc = QtCore.QProcess(self)
        self.live_proc.setProcessChannelMode(QtCore.QProcess.MergedChannels)
        self.live_proc.readyReadStandardOutput.connect(
            lambda: self.log(bytes(self.live_proc.readAllStandardOutput()).decode(errors="replace").rstrip()))
        self.live_proc.finished.connect(self._live_ended)
        self.log("live view of %s at frame %d" % (names[0], self.frame()))
        self.live_proc.start(cmd[0], cmd[1:])

    def _live_ended(self, *_):
        self.live_proc = None
        self.live_button.setChecked(False)
        self.log("live view closed")

    def _layers_changed(self, notice, _sender):
        if self.live_proc is not None and self.layer and self.layer in notice.GetLayers():
            self._live_save.start()

    def _live_write(self):
        if self.live_proc is not None and self.layer and self.layer.dirty:
            self.layer.Save()

    # ---------------------------------------------------------------- render
    def _camera(self):
        cam = getattr(self.api, "cameraPrim", None)
        return str(cam.GetPath()) if cam else (self.cfg.get("camera") or None)

    def render_selected(self):
        self._render([passes.get_pass(self.stage, n) for n in self._selected_passes()])

    def render_all(self):
        self._render(passes.list_passes(self.stage))

    def _render(self, todo):
        todo = [p for p in todo if p]
        if not todo:
            self.log("no passes to render")
            return
        self.save_layer()
        f = self.frame()
        self.batch_images = []
        try:
            jobs = [render.pass_job(self.stage, self.cfg, self.shot, self.lighting_path, p, f, self._camera())
                    for p in todo]
        except ValueError as e:
            self.log("not rendering: %s" % e)
            return
        self.queue.extend(jobs)
        self.log("queued %d pass(es) at frame %d" % (len(todo), f))
        self._next()

    def _next(self):
        if self.proc is not None or not self.queue:
            return
        self.job = self.queue.pop(0)
        self.proc = QtCore.QProcess(self)
        self.proc.setProcessChannelMode(QtCore.QProcess.MergedChannels)
        self.job["output"] = ""
        self.proc.readyReadStandardOutput.connect(self._read_output)
        self.proc.finished.connect(self._done)
        self.log("rendering %s (mask: %d paths)" % (self.job["meta"]["pass"]["name"], len(self.job["meta"]["mask"])))
        self.job_t0 = time.time()
        qenv = QtCore.QProcessEnvironment()
        for k, v in usdenv.child_env(self.job["cmd"], self.cfg).items():
            qenv.insert(k, v)
        self.proc.setProcessEnvironment(qenv)
        self.proc.start(self.job["cmd"][0], self.job["cmd"][1:])

    def _read_output(self):
        text = bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
        self.job["output"] += text
        self.log(text.rstrip())

    def _done(self, code, _status=None):
        dt = time.time() - self.job_t0
        if code == 0 and os.path.exists(self.job["image"]):
            where = render.finish_job(self.job, dt, self.job.get("output", ""))
            self.batch_images.append(self.job["image"])
            self.log("done %s in %.1fs, metadata in %s" % (self.job["image"], dt, where))
        else:
            self.log("FAILED (%s): %s" % (code, " ".join(self.job["cmd"])))
        self.proc = None
        if self.queue:
            self._next()
        else:
            self._batch_done()

    def _batch_done(self):
        imgs = self.batch_images
        show = imgs[0] if imgs else None
        if len(imgs) > 1:
            out = os.path.join(cfgmod.output_dir(self.cfg, self.shot), "comp", "comp.%04d.exr" % self.frame())
            os.makedirs(os.path.dirname(out), exist_ok=True)
            done = render.composite(imgs, out)
            self.log("comp: %s" % (done or "skipped (needs OpenImageIO or oiiotool)"))
            show = done or show
        viewer = self.cfg.get("imageViewer")
        if show and viewer:
            QtCore.QProcess.startDetached(viewer[0], list(viewer[1:]) + [show])


class PunkManagerPluginContainer(PluginContainer):
    def registerPlugins(self, plugRegistry, usdviewApi):
        self._show = plugRegistry.registerCommandPlugin(
            "PunkManagerPluginContainer.showPanel", "Show Panel", self._show_panel)
        self._profile = plugRegistry.registerCommandPlugin(
            "PunkManagerPluginContainer.memory", "Log Memory", self._log_memory)
        self._dock = None
        self._panel = None

    def configureView(self, plugRegistry, plugUIBuilder):
        menu = plugUIBuilder.findOrCreateMenu("Punk-Manager")
        menu.addItem(self._show)
        menu.addItem(self._profile)

    def _show_panel(self, usdviewApi):
        win = usdviewApi.qMainWindow
        if self._dock is None:
            self._panel = PunkPanel(usdviewApi)
            self._dock = QtWidgets.QDockWidget("Punk-Manager", win)
            self._dock.setObjectName("PunkManagerDock")
            scroll = QtWidgets.QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(self._panel)
            self._dock.setWidget(scroll)
            win.addDockWidget(QtCore.Qt.RightDockWidgetArea, self._dock)
        else:
            self._panel.attach()
        self._dock.show()
        self._dock.raise_()

    def _log_memory(self, usdviewApi):
        usdviewApi.PrintStatus("usdview memory: %.2f GB" % parts.rss_gb())


Tf.Type.Define(PunkManagerPluginContainer)
