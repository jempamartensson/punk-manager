"""Find the USD build's Python modules and put them first.

A pip `usd-core` (often in ~/.local) has no usdview, and when it sits ahead of
the real USD build on sys.path, `from pxr import Usdviewq` fails and the
punk-manager process and its usdview/usdrecord children end up on different
USD versions. This finds the build that owns usdview/usdrecord and puts its
Python folder first, for this process and the processes it starts.

Looked up in this order:
  1. $PUNK_USD_PYTHONPATH
  2. "usdPythonPath" in punk_manager.json (see config.py)
  3. <prefix>/lib/python next to the usdview or usdrecord on PATH
Nothing is changed when none of them has a pxr package (e.g. Houdini's hython,
which brings its own).
"""
import os
import shutil
import sys


def _has_pxr(d):
    return bool(d) and os.path.isfile(os.path.join(d, "pxr", "__init__.py"))


_chosen = None  # the folder setup() put first, if any


def find_usd_python(cfg=None):
    cands = [os.environ.get("PUNK_USD_PYTHONPATH")]
    if cfg:
        cands.append(cfg.get("usdPythonPath"))
    for tool in ("usdview", "usdrecord"):
        exe = shutil.which(tool)
        if exe:
            prefix = os.path.dirname(os.path.dirname(os.path.realpath(exe)))
            cands.append(os.path.join(prefix, "lib", "python"))
    for c in cands:
        if c:
            c = os.path.abspath(os.path.expanduser(os.path.expandvars(c)))
            if _has_pxr(c):
                return c
    return None


def setup(cfg=None):
    """Put the USD build's Python folder first in sys.path and $PYTHONPATH.
    Call before the first `import pxr`. Returns the folder, or None."""
    global _chosen
    d = find_usd_python(cfg)
    if not d:
        return None
    _chosen = d
    if "pxr" in sys.modules:
        loaded = os.path.dirname(os.path.dirname(os.path.abspath(sys.modules["pxr"].__file__)))
        if loaded != d:
            print("punk-manager: pxr already imported from %s, not %s" % (loaded, d), file=sys.stderr)
    if d in sys.path:
        sys.path.remove(d)
    sys.path.insert(0, d)
    parts = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p and p != d]
    os.environ["PYTHONPATH"] = os.pathsep.join([d] + parts)
    return d


def child_env(cmd, cfg=None):
    """Environment for a child process started with `cmd`.

    setup() puts our USD build's Python folder on $PYTHONPATH. A command from
    another USD (e.g. ["hython", "$HFS/bin/usdrecord"]) brings its own pxr, and
    with ours ahead of it the child loads two USDs and aborts ("multiple debug
    symbol definitions"). So our folder stays only for commands from our build.
    """
    env = dict(os.environ)
    d = _chosen or find_usd_python(cfg)
    if not d or not cmd:
        return env
    prefix = os.path.dirname(os.path.dirname(d))
    exe = shutil.which(cmd[0]) or cmd[0]
    ours = os.path.realpath(exe).startswith(os.path.realpath(prefix) + os.sep)
    if not ours:
        parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p and os.path.abspath(p) != d]
        if parts:
            env["PYTHONPATH"] = os.pathsep.join(parts)
        else:
            env.pop("PYTHONPATH", None)
    return env
