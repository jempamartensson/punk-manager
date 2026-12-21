"""Render servers: start punk-serve and talk to it (ARCHITECTURE.md 4.1).

A server is one punk-serve process (serve/punk_serve.cpp) that holds one
pass's scene in Punk Ray. This module finds the build, sets up its
environment, starts it, and is the client: edits go over a Unix socket as
length-prefixed JSON, images come back through shared memory (shm.py).

punk-serve links a Houdini install's USD, so nothing here imports pxr: the
app can run on any USD build, or none.
"""
import glob
import json
import os
import select
import shutil
import socket
import struct
import subprocess
import time

from . import config as cfgmod

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EDITS = ("layer", "camera", "settings")


def _serve_cfg(cfg):
    return cfg.get("serve") or {}


def find_hfs(cfg):
    """The Houdini install punk-serve was (or will be) built against."""
    cands = [_serve_cfg(cfg).get("hfs"), os.environ.get("HFS")]
    for word in cfgmod.usdrecord_cmd(cfg)[:1]:
        exe = shutil.which(word) or word
        if os.path.basename(exe).startswith("hython"):
            cands.append(os.path.dirname(os.path.dirname(os.path.realpath(exe))))
    cands += sorted(glob.glob("/opt/hfs*.*.*"), reverse=True)
    for c in cands:
        if c and os.path.isfile(os.path.join(os.path.expandvars(c), "toolkit/include/pxr/pxr.h")):
            return os.path.expandvars(c)
    return None


def binary(cfg):
    return os.path.expandvars(_serve_cfg(cfg).get("binary") or os.path.join(REPO_DIR, "build", "serve", "punk-serve"))


def build(cfg, log=print):
    """Configure and build serve/ against the Houdini install."""
    hfs = find_hfs(cfg)
    if not hfs:
        raise RuntimeError('No Houdini install found. Set "serve": {"hfs": "/opt/hfsNN.N.NNN"} '
                           "in punk_manager.json, or $HFS.")
    out = os.path.join(REPO_DIR, "build", "serve")
    gen = ["-G", "Ninja"] if shutil.which("ninja") else []
    for cmd in (["cmake"] + gen + ["-S", os.path.join(REPO_DIR, "serve"), "-B", out, "-DHFS=" + hfs],
                ["cmake", "--build", out, "-j", "8"]):
        log(" ".join(cmd))
        if subprocess.call(cmd) != 0:
            raise RuntimeError("building punk-serve failed")
    return os.path.join(out, "punk-serve")


def plugin_dirs(cfg, hfs):
    """Folders for PXR_PLUGINPATH_NAME: the renderer's, then Houdini's own
    (its Hydra camera adapter and asset resolver live there)."""
    dirs = [os.path.expandvars(d) for d in _serve_cfg(cfg).get("pluginPath") or []]
    dirs += [d for d in os.environ.get("PXR_PLUGINPATH_NAME", "").split(os.pathsep) if d]
    for entry in os.environ.get("HOUDINI_PATH", "").replace(";", os.pathsep).split(os.pathsep):
        d = os.path.join(os.path.expandvars(entry), "dso", "usd_plugins")
        if entry and entry != "&" and os.path.isdir(d):
            dirs.append(d)
    if hfs:
        dirs.append(os.path.join(hfs, "houdini", "dso", "usd_plugins"))
    seen, out = set(), []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _inprocess_library(dirs, device):
    """libpunkray.so (libpunkray-hip.so for the GPU) next to the real
    executable. An install that links to the build folder has the executable
    there but not the library, so the delegate can't find it by itself."""
    exe = "punkray-hip" if device == "gpu" else "punkray"
    for d in dirs:
        for cand in glob.glob(os.path.join(d, "*", exe)) + glob.glob(os.path.join(d, exe)):
            lib = os.path.join(os.path.dirname(os.path.realpath(cand)), "lib%s.so" % exe)
            if os.path.isfile(lib):
                return lib
    return None


def environment(cfg, device=""):
    hfs = find_hfs(cfg)
    env = dict(os.environ)
    dirs = plugin_dirs(cfg, hfs)
    env["PXR_PLUGINPATH_NAME"] = os.pathsep.join(dirs)
    # Houdini's libraries first: the delegate plugin links Houdini's, and
    # another OpenCL (ROCm's) ahead of them stops it loading.
    if hfs:
        env["LD_LIBRARY_PATH"] = os.pathsep.join(
            [os.path.join(hfs, "dsolib")] + [p for p in env.get("LD_LIBRARY_PATH", "").split(os.pathsep) if p])
    # Our own USD build's Python folder has nothing to say in this process.
    env.pop("PYTHONPATH", None)
    # "inProcess": pbrt as libpunkray.so inside the server instead of as the
    # server's child process. Off by default: see ARCHITECTURE.md section 6.
    if "PUNKRAY_IN_PROCESS" not in env and _serve_cfg(cfg).get("inProcess"):
        lib = _inprocess_library(dirs, device)
        if lib:
            env["PUNKRAY_IN_PROCESS"] = lib
    return env


def socket_path(shot_path, pass_name):
    root = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    d = os.path.join(root, "punk-manager")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return os.path.join(d, "%s-%s.sock" % (cfgmod.shot_stem(shot_path), pass_name))


def command(cfg, shot_path, lighting_path, mask, camera, frame=None, width=None, device="",
            sock=None, aovs=(), settings=None, keep_running=False):
    exe = binary(cfg)
    if not os.path.isfile(exe):
        raise RuntimeError("No punk-serve at %s. Build it with: punk-manager serve --build" % exe)
    cmd = [exe, "--stage", os.path.abspath(shot_path), "--width", str(width or cfg["imageWidth"])]
    if lighting_path and os.path.exists(lighting_path):
        cmd += ["--layer", os.path.abspath(lighting_path)]
    if mask:
        cmd += ["--mask", ",".join(str(p) for p in mask)]
    if camera:
        cmd += ["--camera", str(camera)]
    if frame is not None:
        cmd += ["--frame", str(frame)]
    if cfg.get("purposes"):
        cmd += ["--purposes", ",".join(cfg["purposes"])]
    cmd += ["--renderer", cfg.get("renderer") or "Punk Ray"]
    if sock:
        cmd += ["--socket", sock]
    merged = dict(cfg.get("rendererSettings") or {})
    merged.update(_serve_cfg(cfg).get("settings") or {})
    merged.update(settings or {})
    if device:
        merged["pbrt:device"] = device
    for k, v in merged.items():
        cmd += ["--setting", "%s=%s" % (k, json.dumps(v) if isinstance(v, bool) else v)]
    for a in list(_serve_cfg(cfg).get("aovs") or []) + list(aovs):
        cmd += ["--aov", a]
    if keep_running:
        cmd.append("--keep-running")
    return cmd


HELLO_TIMEOUT = 30.0   # seconds, for a server that nobody can see is alive


class Server:
    """A running punk-serve."""

    def __init__(self, proc, sock, log_path):
        self.proc, self.socket_path, self.log_path = proc, sock, log_path

    def connect(self, timeout=120.0):
        deadline = time.time() + timeout
        while True:
            if self.proc.poll() is not None:
                raise RuntimeError("punk-serve ended (%d). Its log:\n%s" % (self.proc.returncode, self.log_tail()))
            try:
                return Client(self.socket_path, max(1.0, deadline - time.time()), self.alive)
            except (FileNotFoundError, ConnectionRefusedError):
                if time.time() > deadline:
                    raise RuntimeError("punk-serve didn't open %s in %.0f s" % (self.socket_path, timeout))
                time.sleep(0.02)

    def log_tail(self, n=2000):
        try:
            with open(self.log_path, errors="replace") as fh:
                return fh.read()[-n:]
        except OSError:
            return ""

    def alive(self):
        return self.proc.poll() is None

    def stop(self, timeout=5.0):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        # A server that was killed leaves its image behind.
        for path in glob.glob("/dev/shm/punk-serve-%d-*" % self.proc.pid):
            try:
                os.unlink(path)
            except OSError:
                pass


def start(cfg, shot_path, pass_name, mask, camera=None, frame=None, width=None, device=None,
          lighting_path=None, aovs=(), settings=None, sock=None):
    """Start a server for one pass. Returns a Server; connect() waits for it."""
    device = device if device is not None else _serve_cfg(cfg).get("device", "")
    sock = sock or socket_path(shot_path, pass_name)
    if lighting_path is None:
        lighting_path = cfgmod.lighting_layer_path(cfg, shot_path)
    cmd = command(cfg, shot_path, lighting_path, mask, camera or cfg.get("camera"), frame, width,
                  device, sock, aovs, settings)
    log_dir = os.path.join(cfgmod.output_dir(cfg, shot_path), ".punk")
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, "serve_%s.log" % pass_name)
    with open(log_path, "w") as log:
        log.write(" ".join(cmd) + "\n")
        log.flush()
        proc = subprocess.Popen(cmd, env=environment(cfg, device), stdout=log, stderr=log,
                                stdin=subprocess.DEVNULL)
    return Server(proc, sock, log_path)


class Client:
    """The app's end of a server's socket."""

    def __init__(self, path, timeout=HELLO_TIMEOUT, alive=None):
        """Waits for the server's hello, or with timeout 0 doesn't: poll() until `hello` is there.

        A server only says it after its first look at the stage, which can take minutes (a heavy
        scene, an 8k sky to convert). alive(): False once there is no server to wait for."""
        from . import shm
        self._shm_mod = shm
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(path)
        self._buf = b""
        self._edit = 0
        self.closed = False
        self.hello = None
        self.shm = None
        self.last_image = None  # the last image message
        self.status = None   # the last status message
        self.errors = []     # error messages, oldest first
        deadline = time.time() + timeout
        while timeout and self.hello is None:
            if time.time() > deadline or self.closed or (alive and not alive()):
                raise RuntimeError("no hello from the render server at %s" % path)
            self.poll(0.1)

    def fileno(self):
        return self.sock.fileno()

    def close(self):
        self.closed = True
        try:
            self.sock.close()
        finally:
            if self.shm:
                self.shm.close()
                self.shm = None

    def send(self, type_, **fields):
        """Send one message. Edits get the next editId, which is returned."""
        msg = dict(fields, type=type_)
        if type_ in EDITS:
            self._edit += 1
            msg["editId"] = self._edit
        data = json.dumps(msg).encode()
        try:
            self.sock.sendall(struct.pack("<I", len(data)) + data)
        except OSError:
            self.closed = True
        return msg.get("editId")

    def send_layer(self, text):
        return self.send("layer", usda=text)

    def _use_shm(self, name):
        if name and (self.shm is None or self.shm.name != name):
            if self.shm:
                self.shm.close()
            self.shm = self._shm_mod.Image(name)

    def poll(self, timeout=0.0):
        """Messages that have arrived, waiting up to `timeout` for the first."""
        out = []
        while not self.closed:
            ready, _, _ = select.select([self.sock], [], [], 0.0 if out else timeout)
            if not ready:
                break
            try:
                data = self.sock.recv(1 << 16)
            except OSError:
                data = b""
            if not data:
                self.closed = True
                break
            self._buf += data
            while len(self._buf) >= 4:
                (n,) = struct.unpack_from("<I", self._buf)
                if len(self._buf) < 4 + n:
                    break
                msg = json.loads(self._buf[4:4 + n])
                self._buf = self._buf[4 + n:]
                if msg.get("type") == "hello":
                    self.hello = msg
                if msg.get("type") == "status":
                    self.status = msg
                    if msg.get("state") == "error":
                        self.errors.append(msg.get("message", ""))
                if msg.get("type") == "image":
                    self.last_image = msg
                if msg.get("type") in ("hello", "image"):
                    try:
                        self._use_shm(msg.get("shm"))
                    except OSError:
                        pass  # replaced already: the next message names the new one
                out.append(msg)
        return out

    def wait(self, pred, timeout=60.0):
        """The first message `pred` accepts, or None after `timeout`."""
        deadline = time.time() + timeout
        while not self.closed:
            left = deadline - time.time()
            if left <= 0:
                break
            for msg in self.poll(min(left, 0.25)):
                if pred(msg):
                    return msg
        return None

    def wait_edit(self, edit_id, timeout=60.0):
        """The first image that includes edit `edit_id` (the last one, if it does)."""
        def ok(m):
            return m.get("type") == "image" and m.get("editId", 0) >= edit_id
        self.poll()
        if self.last_image and ok(self.last_image):
            return self.last_image
        return self.wait(ok, timeout)

    def wait_converged(self, edit_id=0, timeout=600.0):
        """The finished image that includes edit `edit_id`."""
        def ok(m):
            return m.get("type") == "image" and m.get("converged") and m.get("editId", 0) >= edit_id
        self.poll()
        if self.last_image and ok(self.last_image):
            return self.last_image
        return self.wait(ok, timeout)

    def read(self, aovs=("color",)):
        return self.shm.read(aovs)
