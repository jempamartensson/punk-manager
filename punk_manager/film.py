"""Film looks for the comp (ARCHITECTURE.md 4.5): the stocks there are, and a
display look for a film stock and the print it is shown on.

The renderer records the exposure of the film's three layers (the camera's
pbrt:sensor "film"), so the film stock is chosen before a render and the print
after it. Stocks are the JSON files Punk Ray itself finds; none are copied
here. The look is an OpenColorIO config made by Punk Ray's
tools/filmsim/make_ocio.py. Grain, halation and sharpness are not in it.
"""
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

import numpy as np

from . import config as cfgmod, display, serve

SPACE = "film layers"     # make_ocio.py's name for the renderer's film images
TOOLS = ("make_ocio.py", "filmsim.py", "cie_data.py")
SYNTHETIC_PRINT = "punkray_synthetic_print"


class Stock:
    """One film or print stock. name: the file's; title: for people."""

    def __init__(self, path):
        with open(path) as fh:
            d = json.load(fh)
        self.path = os.path.abspath(path)
        self.name = os.path.splitext(os.path.basename(path))[0]
        self.title = d.get("name") or self.name
        self.type = d["type"]
        self.synthetic = bool(d.get("synthetic"))
        light = d.get("reference_illuminant")
        self.tungsten = isinstance(light, dict) and 0 < float(light.get("cct") or 0) < 4000
        self.target_print = d.get("target_print") or (SYNTHETIC_PRINT if self.synthetic else None)

    @property
    def printed(self):
        """Whether it is a negative, which is looked at as a print."""
        return self.type == "negative"


def _plugin_dirs(cfg):
    out = []
    for d in serve.plugin_dirs(cfg, serve.find_hfs(cfg)):
        out += [d] + sorted(glob.glob(os.path.join(d, "hd*")))
    return out


def stocks(cfg):
    """{name: Stock}: $PUNKRAY_FILM_DIR first, then the renderer's own."""
    dirs = [os.environ.get("PUNKRAY_FILM_DIR")] + [os.path.join(d, "data", "film") for d in _plugin_dirs(cfg)]
    out = {}
    for d in dirs:
        for path in sorted(glob.glob(os.path.join(d, "*.json"))) if d else ():
            name = os.path.splitext(os.path.basename(path))[0]
            if name in out or name.startswith("hdpbrt_"):   # the synthetic ones' old names
                continue
            try:
                out[name] = Stock(path)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass   # not a stock
    return out


def tools(cfg):
    """Punk Ray's tools/filmsim: "filmSim" in the config, else the source tree
    an install that links to its build belongs to. None when there is none."""
    want = os.path.expandvars(os.path.expanduser(cfg.get("filmSim") or ""))
    dirs = [want] if want else []
    for d in () if want else _plugin_dirs(cfg):
        exe = os.path.join(d, "punkray")
        up = os.path.dirname(os.path.realpath(exe)) if os.path.exists(exe) else ""
        for _ in range(4):
            if len(up) > 1:
                dirs += [os.path.join(up, "tools", "filmsim"), os.path.join(up, "hdPbrt", "tools", "filmsim")]
                up = os.path.dirname(up)
    return next((d for d in dirs if all(os.path.isfile(os.path.join(d, t)) for t in TOOLS)), None)


class Films:
    """What the app offers: the stocks, and looks made from them."""

    def __init__(self, cfg, shot):
        self.stocks, self.tools, self.problem = {}, None, None
        self.cache = os.path.join(cfgmod.output_dir(cfg, shot), ".punk", "film")
        if (cfg.get("renderer") or "Punk Ray") != "Punk Ray":
            self.problem = "only with Punk Ray"
            return
        self.tools = tools(cfg)
        self.stocks = stocks(cfg)
        if display.ocio is None:
            self.problem = "needs OpenColorIO (pip install opencolorio)"
        elif not self.films():
            self.problem = "no film stocks found ($PUNKRAY_FILM_DIR)"
        elif not self.tools:
            self.problem = 'set "filmSim" to Punk Ray\'s tools/filmsim folder'

    def films(self):
        return [s for s in self.stocks.values() if s.type != "print"]

    def prints(self):
        return [s for s in self.stocks.values() if s.type == "print"]

    def menu(self):
        """(the films to list first, the rest): Vision3 and the reversals,
        or everything when there are only others."""
        films = self.films()
        top = [s for s in films if not s.synthetic and ("vision3" in s.name or not s.printed)]
        return (top, [s for s in films if s not in top]) if top else (films, [])

    def find(self, film, print_=None):
        """(film, print) by name or by path. The print is the film's own when none
        is named, and None for a reversal. RuntimeError when there's no such film."""
        s = next((s for s in self.films() if film in (s.name, s.path)), None)
        if s is None:
            raise RuntimeError("no film stock %s" % film)
        if not s.printed:
            return s, None
        prints = {p.name: p for p in self.prints()}
        p = prints.get(print_) or prints.get(s.target_print) or next(iter(prints.values()), None)
        if p is None:
            raise RuntimeError("no print stock to show %s on" % s.title)
        return s, p

    def look(self, film, print_):
        """The display look of a film on a print: made once, kept on disk.
        Takes about half a second the first time. RuntimeError when it fails."""
        if self.problem:
            raise RuntimeError(self.problem)
        key = hashlib.sha1()
        files = [os.path.join(self.tools, t) for t in TOOLS] + [s.path for s in (film, print_) if s]
        try:
            for path in files:
                with open(path, "rb") as fh:
                    key.update(hashlib.sha1(fh.read()).digest())
            folder = os.path.join(self.cache, "%s-%s" % (film.name, key.hexdigest()[:12]))
            if not os.path.isdir(folder):
                self._make(folder, film, print_)
        except OSError as e:
            raise RuntimeError(str(e))
        try:
            config = display.ocio.Config.CreateFromFile(os.path.join(folder, "punkray-film.ocio"))
            screen = config.getDefaultDisplay()
            view = next(v for v in config.getViews(screen) if v != "Raw")
            return FilmLook(config, screen, view, film, print_)
        except display.ERRORS + (StopIteration,) as e:
            raise RuntimeError("%s: %s" % (folder, str(e).strip().split("\n")[0]))

    def _make(self, folder, film, print_):
        os.makedirs(self.cache, exist_ok=True)
        tmp = tempfile.mkdtemp(prefix=".making-", dir=self.cache)
        try:
            what = ["--pair", film.path, print_.path] if print_ else ["--stock", film.path]
            r = subprocess.run([sys.executable, os.path.join(self.tools, TOOLS[0]), tmp] + what,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
            if r.returncode:
                raise RuntimeError("make_ocio.py: " + (r.stderr.strip().split("\n") or ["failed"])[-1])
            os.chmod(tmp, 0o755)
            try:
                os.rename(tmp, folder)
            except OSError:
                if not os.path.isdir(folder):   # else another window made it first
                    raise
        except subprocess.TimeoutExpired:
            raise RuntimeError("make_ocio.py took more than two minutes")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class FilmLook(display.Look):
    """A film on a print. Only for images rendered on that film."""

    def __init__(self, config, screen, view, film, print_):
        super().__init__(config, SPACE, screen, view, table=False)   # quick enough as it is
        self.film, self.print = film, print_
        self._float = config.getProcessor(display.ocio.DisplayViewTransform(SPACE, screen, view)).getOptimizedCPUProcessor(
            display.ocio.BIT_DEPTH_F32, display.ocio.BIT_DEPTH_F32, display.ocio.OPTIMIZATION_DEFAULT)
        self.title = film.title + (" on " + print_.title if print_ else "")

    def linear(self, rgb, alpha, screen):
        """One layer of a comp on this film (4.15): from film layers to the comp's own
        linear colours, such that the look `screen` shows them as the film does.
        rgb is premultiplied by alpha, before and after."""
        out, here = np.zeros(rgb.shape, np.float32), alpha > 1e-4
        if here.any():
            a = alpha[here][:, None, None]
            code = display._apply(self._float, rgb[here][:, None, :] / a, 1.0, False)
            out[here] = (screen.undo(np.clip(code, 0.0, 1.0)) * a)[:, 0]
        return out
