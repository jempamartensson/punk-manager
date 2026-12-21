"""A pass kept live: the app's side of a render server (ARCHITECTURE.md 4.2).

A Session is the app's handle on one pass's render server for as long as the
app wants that pass live, across any number of server processes. It remembers
what it last asked for (lighting layer, camera, size, frame, settings, drag),
so a server is disposable: when one ends, the session starts another, gives it
all of that again, and keeps the last image readable in between.

Nothing here blocks for long. Call poll() from a timer or a loop: it does the
work (connecting, reading messages, respawning) and returns what happened as
a list of dicts: the server's own messages ("image", "status", "hello"), with
edit ids that go on across servers, and the session's:

    {"type": "session", "state": "starting" | "running" | "ended" | "failed",
     "message": str, "respawns": int}
"""
import glob
import os
import time

from . import serve

DEBOUNCE = 0.016           # seconds between layer or camera sends (3.5)
RESPAWN_DELAYS = (0.0, 0.5, 2.0)
MAX_DEATHS, DEATH_WINDOW = 3, 60.0


def remove_stale_images():
    """Shared-memory files of servers that are gone (killed ones leave theirs)."""
    for path in glob.glob("/dev/shm/punk-serve-*"):
        try:
            pid = int(os.path.basename(path).split("-")[2])
        except (IndexError, ValueError):
            continue
        if not os.path.exists("/proc/%d" % pid):
            try:
                os.unlink(path)
            except OSError:
                pass


class Session:
    def __init__(self, cfg, shot_path, pass_name, mask, camera=None, frame=None, width=None,
                 device=None, lighting_path=None, connect=None):
        self.cfg, self.shot_path, self.pass_name, self.mask = cfg, shot_path, pass_name, mask
        self.camera, self.frame, self.width, self.device = camera, frame, width, device
        self.lighting_path = lighting_path
        self.external = connect   # a socket of a server someone else runs: no respawn
        self.state = "stopped"
        self.message = ""
        self.server = None
        self.client = None
        self._old = None          # the last server's client: its image stays readable
        self.hello = None
        self.last_image = None    # the last image message (session edit ids)
        self.errors = []
        self.respawns = 0
        self._deaths = []
        self._next_start = 0.0
        self._died_at = None
        self._joining = None      # a client whose server hasn't said hello yet
        self._joined_at = 0.0
        self._events = []
        # What the app last asked for. None: never asked, the server's own.
        self._layer = None
        self._camera = None       # the fields of a camera message
        self._settings = {}       # width, height, frame, aovs, renderSettings
        self._drag = False
        self._dirty = {}          # "layer" / "camera" -> when the app asked
        self._last_send = {"layer": 0.0, "camera": 0.0}
        # Edit ids: a client counts from 1; the session's go on across clients.
        self._edit = 0
        self._base = 0
        self._zero = 0            # what a new client's "no edit yet" means
        self._replayed = 0        # the last edit of what a new server was given again
        self._asked = {}          # edit id -> when the app asked for it
        self._started_layer = None  # the layer text the running server opened
        self._started_aovs = None
        self.live_layer_path = None

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        remove_stale_images()
        self._deaths = []
        self._spawn()

    def restart(self):
        """Start again by hand: after "failed", or to replace a server that hangs."""
        if self.server:
            self.server.stop()
        self._retire_client()
        self.start()

    def close(self):
        self.state = "stopped"
        for c in (self.client, self._old, self._joining):
            if c:
                c.close()
        self.client = self._old = self._joining = None
        if self.server:
            self.server.stop()
            self.server = None
        if self.live_layer_path:
            try:
                os.unlink(self.live_layer_path)
            except OSError:
                pass
            self.live_layer_path = None

    def _event(self, state, message=""):
        self.state, self.message = state, message
        self._events.append({"type": "session", "state": state, "message": message,
                             "respawns": self.respawns})

    def _spawn(self):
        if self.external:
            self._event("starting", "connecting to %s" % self.external)
            return
        try:
            self.server = serve.start(self.cfg, self.shot_path, self.pass_name, self.mask, self.camera,
                                      self.frame, self.width, self.device, self._start_layer(),
                                      aovs=self._settings.get("aovs") or ())
            self._started_aovs = self._settings.get("aovs")
        except (OSError, RuntimeError) as e:
            self._event("failed", str(e))
            return
        self._event("starting", "starting a render server")

    def _start_layer(self):
        """The layer file a new server opens. With a layer set by the app, that
        text, written next to the lighting layer (so its relative paths hold):
        the server then starts on it instead of rendering the file's and being
        edited at once. It also matters for attributes a live edit doesn't
        carry to the renderer (a light's pbrt:lightGroup, see 4.3)."""
        self._started_layer = None
        if self._layer is None or not self.lighting_path:
            return self.lighting_path
        d, base = os.path.split(os.path.abspath(self.lighting_path))
        path = os.path.join(d, ".%s.%s.live.usda" % (os.path.splitext(base)[0], self.pass_name))
        try:
            with open(path + ".tmp", "w") as fh:
                fh.write(self._layer)
            os.replace(path + ".tmp", path)
        except OSError:
            return self.lighting_path
        self._started_layer = self._layer
        self.live_layer_path = path
        return path

    def _retire_client(self):
        if self.client:
            if self._old:
                self._old.close()
            self._old = self.client   # keeps its shared memory mapped
            try:
                self._old.sock.close()
            except OSError:
                pass
            self.client = None

    def _died(self, why):
        now = time.time()
        self._died_at = now
        if self._joining:
            self._joining.close()
            self._joining = None
        self._retire_client()
        log = ""
        if self.server:
            log = self.server.log_tail(1200)
            self.server.stop()
            self.server = None
        if self.external:
            self._event("ended", why)
            return
        self._deaths = [t for t in self._deaths if now - t < DEATH_WINDOW] + [now]
        if len(self._deaths) >= MAX_DEATHS:
            self._event("failed", "%s; %d servers ended within %d s, not starting another.\n%s" % (
                why, len(self._deaths), DEATH_WINDOW, log))
            return
        delay = RESPAWN_DELAYS[min(len(self._deaths), len(RESPAWN_DELAYS)) - 1]
        self._next_start = now + delay
        self._event("ended", "%s; starting another%s" % (why, " in %.1f s" % delay if delay else ""))

    def _connected(self, client):
        self.client = client
        self.hello = client.hello
        self._base = self._edit
        # Everything the app asked for, again, before anything else.
        sent = False
        settings = dict(self._settings)
        if self.server and settings.get("aovs") == self._started_aovs:
            settings.pop("aovs", None)   # it started with them
        if settings:
            self._send("settings", **settings)
            sent = True
        if self._layer is not None and self._layer != self._started_layer:
            self._send("layer", usda=self._layer)
            sent = True
        if self._camera is not None:
            self._send("camera", **self._camera)
            sent = True
        if self._drag:
            self._send("settings", drag=True)
            sent = True
        self._dirty.clear()
        # With nothing to give it again, the new server's first image already
        # includes every edit so far.
        self._zero = 0 if sent else self._base
        self._replayed = self._edit
        self._event("running", "render server %d" % client.hello.get("pid", 0))

    # -- edits -------------------------------------------------------------
    def _send(self, type_, **fields):
        if not self.client:
            return None
        cid = self.client.send(type_, **fields)
        if cid is None:
            return None
        self._edit = self._base + cid
        return self._edit

    def set_layer(self, text):
        """The lighting layer as text. The newest wins; sent at most every 16 ms."""
        self._layer = text
        self._dirty.setdefault("layer", time.time())

    def set_camera(self, matrix=False, path=None, attrs=None):
        """A free camera matrix (16 floats, USD's row vectors), None to go back
        to the camera prim's own, and/or another camera prim."""
        cam = dict(self._camera or {})
        if matrix is not False:
            cam["matrix"] = matrix
        if path:
            cam["path"] = path
        if attrs:
            cam["attrs"] = dict(cam.get("attrs") or {}, **attrs)
        self._camera = cam
        self._dirty.setdefault("camera", time.time())

    def set_drag(self, dragging):
        """Reduced resolution while the user drags; full again on release."""
        if bool(dragging) != self._drag:
            self._drag = bool(dragging)
            self._note(self._send("settings", drag=self._drag))

    def set_settings(self, **fields):
        """width, height, frame, aovs, renderSettings. Sent at once."""
        rs = dict(self._settings.get("renderSettings") or {}, **(fields.get("renderSettings") or {}))
        self._settings.update(fields)
        if rs:
            self._settings["renderSettings"] = rs
        return self._note(self._send("settings", **fields))

    def _note(self, edit, asked=None):
        if edit:
            self._asked[edit] = asked or time.time()
        return edit

    def flush(self, force=False):
        """Send what set_layer / set_camera are holding, if it is time."""
        now = time.time()
        for kind in ("layer", "camera"):
            if kind in self._dirty and self.client and (force or now - self._last_send[kind] >= DEBOUNCE):
                asked = self._dirty.pop(kind)
                self._last_send[kind] = now
                if kind == "layer":
                    self._note(self._send("layer", usda=self._layer), asked)
                else:
                    self._note(self._send("camera", **self._camera), asked)

    @property
    def edit(self):
        """The id of the last edit sent."""
        return self._edit

    @property
    def pending(self):
        """True while an edit is held back or no server is up to take it."""
        return bool(self._dirty)

    # -- the loop ----------------------------------------------------------
    def poll(self, timeout=0.0):
        now = time.time()
        if self.state == "ended" and not self.external and now >= self._next_start:
            self.respawns += 1
            self._spawn()
        if self.state == "starting":
            if self.server and not self.server.alive():
                self._died("the server ended while starting (%d)" % self.server.proc.returncode)
            else:
                self._join(timeout)
        elif self.state == "running":
            for msg in self.client.poll(timeout):
                self._incoming(msg)
            if self.client.closed or (self.server and not self.server.alive()):
                self._died("the render server ended")
        elif timeout:
            time.sleep(min(timeout, 0.01))
        if self.state == "running":
            self.flush()
        events, self._events = self._events, []
        return events

    def _join(self, timeout):
        """One step of getting to a server that is starting; never waits longer than `timeout`.

        A server of our own may take as long as it needs while it runs: a heavy scene's first
        look can take minutes. Whether an external one is alive can't be seen, so that has a limit."""
        if not self._joining:
            try:
                self._joining = serve.Client(self.external or self.server.socket_path, timeout=0)
                self._joined_at = time.time()
            except (FileNotFoundError, ConnectionRefusedError):
                if timeout:
                    time.sleep(min(timeout, 0.01))
                return
        client = self._joining
        msgs = client.poll(timeout)
        if client.hello:
            self._joining = None
            self._connected(client)
            for msg in msgs:
                if msg.get("type") != "hello":
                    self._incoming(msg)
        elif client.closed:
            self._died("the render server ended while starting")
        elif self.external and time.time() - self._joined_at > serve.HELLO_TIMEOUT:
            self._died("no hello from the render server at %s" % self.external)

    def _incoming(self, msg):
        t = msg.get("type")
        if t == "image":
            cid = msg.get("editId", 0)
            msg["editId"] = self._base + cid if cid else self._zero
            now = time.time()
            done = [e for e in self._asked if e <= msg["editId"]]
            if done:
                # From the app asking to this image, for the newest edit in it.
                msg["askedMs"] = 1000 * (now - self._asked[max(done)])
                for e in done:
                    del self._asked[e]
            if self._died_at is not None:
                msg["respawnSeconds"] = now - self._died_at
                self._died_at = None
            self.last_image = msg
            # A server that has shown everything it was given is a good one:
            # only servers that end before that count towards giving up.
            if msg["editId"] >= self._replayed:
                self._deaths = []
            if self._old:
                self._old.close()
                self._old = None
        elif t == "hello":
            self.hello = msg
        elif t == "status" and msg.get("state") == "error":
            self.errors.append(msg.get("message", ""))
        self._events.append(msg)

    def wait(self, pred, timeout=60.0):
        """Poll until an event satisfies `pred`; that event, or None."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            for ev in self.poll(0.01):
                if pred(ev):
                    return ev
            if self.state in ("failed", "stopped") or (self.state == "ended" and self.external):
                return None
        return None

    def wait_edit(self, edit=None, timeout=60.0, converged=False):
        """The first image that includes `edit` (default: everything asked so far)."""
        if edit is None:
            self.flush(force=True)
            edit = self._edit

        def ok(m):
            return m.get("type") == "image" and m["editId"] >= edit and (m["converged"] or not converged)
        if self.last_image and ok(self.last_image) and not self._dirty and self.state == "running":
            return self.last_image
        return self.wait(ok, timeout)

    def read(self, aovs=("color",)):
        """The newest image there is: the running server's, or the last one's."""
        for c in (self.client, self._old):
            if c and c.shm and (c.last_image or c is self._old):
                return c.read(aovs)
        raise RuntimeError("no image yet")
