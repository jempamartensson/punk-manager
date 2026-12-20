"""OpenImageDenoise for the comp (ARCHITECTURE.md 4.7), through ctypes.

It is the library Punk Ray is built with, found through its executable; "oidn"
in the config names another. The GPU when there is one, else the CPU;
$PUNKRAY_OIDN_DEVICE (cpu, hip, default) is followed as Punk Ray does.
"""
import ctypes
import ctypes.util
import glob
import os
import subprocess
import threading

import numpy as np

from . import serve

NAME = "libOpenImageDenoise.so.2"
DEFAULT, CPU, HIP = 0, 1, 4     # OIDNDeviceType
FLOAT3 = 3
GUIDES = ("albedo=albedo", "normal=N")     # what a server is asked for
KEEP = 4     # sizes to keep a filter for: full and drag resolution, with a spare each


def _linked(cfg, exe, prefix):
    """The library starting with `prefix` that one of Punk Ray's executables runs with."""
    for d in serve.plugin_dirs(cfg, serve.find_hfs(cfg)):
        for path in [os.path.join(d, exe)] + sorted(glob.glob(os.path.join(d, "*", exe))):
            if not os.path.isfile(path):
                continue
            try:
                r = subprocess.run(["ldd", os.path.realpath(path)], capture_output=True, text=True, timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                continue
            for line in r.stdout.splitlines():
                name, _, rest = line.strip().partition(" => ")
                lib = rest.rsplit(" (", 1)[0]
                if name.startswith(prefix) and os.path.isfile(lib):
                    return lib
    return None


def find_library(cfg):
    """The library's path, or None."""
    want = os.path.expandvars(os.path.expanduser(cfg.get("oidn") or ""))
    if want:
        if os.path.isdir(want):
            want = os.path.join(want, NAME)
        return want if os.path.isfile(want) else None
    return _linked(cfg, "punkray", NAME) or ctypes.util.find_library("OpenImageDenoise")


def _load_hip(cfg):
    """The GPU runtime Punk Ray uses, loaded first: OpenImageDenoise's GPU part
    needs it and only finds it by itself when it is on $LD_LIBRARY_PATH, where
    Houdini environments (rez) don't have it."""
    lib = _linked(cfg, "punkray-hip", "libamdhip64.so")
    try:
        if lib:
            ctypes.CDLL(lib)
    except OSError:
        pass     # no GPU part then


def _load(path):
    lib = ctypes.CDLL(path)
    p, z, i, s = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_char_p
    for name, result, args in (
            ("oidnNewDevice", p, [i]), ("oidnCommitDevice", None, [p]), ("oidnReleaseDevice", None, [p]),
            ("oidnSetDeviceBool", None, [p, s, ctypes.c_bool]), ("oidnGetDeviceInt", i, [p, s]),
            ("oidnGetDeviceError", i, [p, ctypes.POINTER(s)]),
            ("oidnNewBuffer", p, [p, z]), ("oidnReleaseBuffer", None, [p]),
            ("oidnWriteBuffer", None, [p, z, z, p]), ("oidnReadBuffer", None, [p, z, z, p]),
            ("oidnNewFilter", p, [p, s]), ("oidnReleaseFilter", None, [p]), ("oidnCommitFilter", None, [p]),
            ("oidnSetFilterImage", None, [p, s, p, i, z, z, z, z, z]),
            ("oidnSetFilterBool", None, [p, s, ctypes.c_bool]), ("oidnExecuteFilter", None, [p])):
        f = getattr(lib, name)
        f.restype, f.argtypes = result, args
    return lib


class Denoiser:
    """Filters linear pictures. One call at a time; any thread may make it.
    problem: why it can't be used, or None."""

    def __init__(self, cfg):
        self.problem = self._lib = self._device = None
        self.on = ""              # "GPU" or "CPU", once used
        self._filters = {}        # (w, h, guides) -> (filter, {name: buffer}), oldest first
        self._lock = threading.Lock()
        if (cfg.get("renderer") or "Punk Ray") != "Punk Ray":
            self.problem = "only with Punk Ray"
            return
        path = find_library(cfg)
        if not path:
            self.problem = 'no OpenImageDenoise found (set "oidn" to its library)'
            return
        _load_hip(cfg)
        try:
            self._lib = _load(path)
        except (OSError, AttributeError) as e:
            self.problem = "OpenImageDenoise: %s" % e

    def _check(self, device):
        text = ctypes.c_char_p()
        if self._lib.oidnGetDeviceError(device, ctypes.byref(text)):
            raise RuntimeError("OpenImageDenoise: %s" % (text.value or b"error").decode(errors="replace"))

    def _open(self, kinds):
        for k in kinds:
            d = self._lib.oidnNewDevice(k)
            if not d:
                self._lib.oidnGetDeviceError(None, None)
                continue
            if k == CPU:
                self._lib.oidnSetDeviceBool(d, b"setAffinity", False)   # the cores are shared with the renderer
            self._lib.oidnCommitDevice(d)
            try:
                self._check(d)
            except RuntimeError:
                self._lib.oidnReleaseDevice(d)
                continue
            self._device = d
            self.on = "CPU" if self._lib.oidnGetDeviceInt(d, b"type") == CPU else "GPU"
            return
        raise RuntimeError("OpenImageDenoise has no device to run on")

    def _filter(self, w, h, guides):
        key = (w, h, guides)
        if key in self._filters:
            self._filters[key] = self._filters.pop(key)    # the newest
            return self._filters[key]
        while len(self._filters) >= KEEP:
            self._free(self._filters.pop(next(iter(self._filters))))
        lib, f, buffers = self._lib, self._lib.oidnNewFilter(self._device, b"RT"), {}
        for name in ("color", "output") + (("albedo", "normal") if guides else ()):
            buffers[name] = lib.oidnNewBuffer(self._device, w * h * 12)
            self._check(self._device)
            lib.oidnSetFilterImage(f, name.encode(), buffers[name], FLOAT3, w, h, 0, 0, 0)
        lib.oidnSetFilterBool(f, b"hdr", True)
        lib.oidnCommitFilter(f)
        self._check(self._device)
        self._filters[key] = f, buffers
        return self._filters[key]

    def _free(self, entry):
        self._lib.oidnReleaseFilter(entry[0])
        for b in entry[1].values():
            self._lib.oidnReleaseBuffer(b)

    def _run(self, rgb, guides):
        h, w = rgb.shape[:2]
        f, buffers = self._filter(w, h, bool(guides))
        for name, img in dict(guides or {}, color=rgb).items():
            img = np.nan_to_num(np.array(img, np.float32, order="C"), copy=False, nan=0.0, posinf=65504.0, neginf=0.0)
            self._lib.oidnWriteBuffer(buffers[name], 0, img.nbytes, img.ctypes.data)
        self._lib.oidnExecuteFilter(f)
        self._check(self._device)
        out = np.empty((h, w, 3), np.float32)
        self._lib.oidnReadBuffer(buffers["output"], 0, out.nbytes, out.ctypes.data)
        self._check(self._device)
        return out

    def __call__(self, rgb, guides=None):
        """rgb: (h, w, 3) linear; guides: {"albedo", "normal"} of that size, or None."""
        if self.problem:
            raise RuntimeError(self.problem)
        with self._lock:
            if not self._device:
                want = os.environ.get("PUNKRAY_OIDN_DEVICE", "").lower()
                self._open({"cpu": (CPU,), "hip": (HIP, CPU)}.get(want, (DEFAULT, CPU)))
            try:
                return self._run(rgb, guides)
            except RuntimeError:
                if self.on == "CPU":
                    raise
                self._close()       # a GPU that gave up, or is full
                self._open((CPU,))
                return self._run(rgb, guides)

    def _close(self):
        for entry in self._filters.values():
            self._free(entry)
        self._filters = {}
        if self._device:
            self._lib.oidnReleaseDevice(self._device)
            self._device = None

    def close(self):
        with self._lock:
            self._close()
