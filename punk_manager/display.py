"""From the comp to the screen: OpenColorIO views (ARCHITECTURE.md 4.4).

The config is $OCIO, else "ocio" in punk_manager.json, else the one that comes
with Houdini, else one inside the OpenColorIO library. Without the library (pip
package "opencolorio") there is one view, plain sRGB.

ACES views take long per pixel, so each has two ways to draw: exact, and a
baked 3D table for while something moves.
"""
import glob
import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import comp

try:
    import PyOpenColorIO as ocio
except ImportError:
    ocio = None
ERRORS = (RuntimeError,) if ocio is None else (RuntimeError, ocio.Exception, ocio.ExceptionMissingFile)

PLAIN = "Plain sRGB"
PREFERRED = "ACES 2.0 - SDR"    # the default view, where the config has it
BUILTIN = "ocio://cg-config-v4.0.0_aces-v2.0_ocio-v2.5"
SPACES = {   # names of the renderer's working spaces in usual configs
    "ACEScg": ("ACEScg", "lin_ap1_scene", "lin_ap1", "ACES - ACEScg"),
    "Rec.709": ("Linear Rec.709 (sRGB)", "lin_rec709_scene", "lin_rec709", "Utility - Linear - sRGB"),
}
TABLE = 65                  # entries per side
STOPS = (-12.0, 10.0)       # what the table covers, about middle grey
CHEAP = ("MatrixTransform", "ExponentTransform", "ExponentWithLinearTransform", "RangeTransform", "CDLTransform")
_threads = ThreadPoolExecutor(min(8, os.cpu_count() or 1))


def _apply(cpu, rgb, gain, out8):
    """rgb * gain through a processor, in parallel strips."""
    h, w = rgb.shape[:2]
    out = np.empty((h, w, 3), np.uint8 if out8 else np.float32)
    size, depth = (1, ocio.BIT_DEPTH_UINT8) if out8 else (4, ocio.BIT_DEPTH_F32)
    step = max(1, (h + 31) // 32)

    def strip(a):
        n = min(h, a + step) - a
        src = np.nan_to_num(np.multiply(rgb[a:a + n], np.float32(gain), dtype=np.float32, order="C"),
                            copy=False, nan=0.0, posinf=65504.0, neginf=0.0)
        cpu.apply(ocio.PackedImageDesc(src, w, n, 3),
                  ocio.PackedImageDesc(out[a:a + n], w, n, 3, depth, size, 3 * size, 3 * size * w))
    list(_threads.map(strip, range(0, h, step)))
    return out


class Look:
    """One view of one display, for images in the config's colour space `source`.
    table: bake one to draw with while things change, if the view needs it."""
    film = None     # the film.Stock the images must be rendered on (film.FilmLook)

    def __init__(self, config, source, display, view, table=True):
        self.display, self.view, self.title = display, view, view
        self._config, self._source, self._undo = config, source, None
        p = config.getProcessor(ocio.DisplayViewTransform(source, display, view))
        self._exact = p.getOptimizedCPUProcessor(ocio.BIT_DEPTH_F32, ocio.BIT_DEPTH_UINT8, ocio.OPTIMIZATION_DEFAULT)
        self._table = None
        if table and any(type(t).__name__ not in CHEAP for t in p.createGroupTransform()):
            self._table = self._bake(config, p.getOptimizedCPUProcessor(
                ocio.BIT_DEPTH_F32, ocio.BIT_DEPTH_F32, ocio.OPTIMIZATION_DEFAULT))

    @staticmethod
    def _bake(config, full):
        lo, hi = STOPS
        dark = 0.18 * 2.0 ** lo     # added before the log, so that black is the first entry
        x = (0.18 * 2.0 ** np.linspace(lo, hi, TABLE) - dark).astype(np.float32)
        rgb = np.stack(np.meshgrid(x, x, x, indexing="ij"), -1)    # blue fastest, as OCIO has it
        lut = ocio.Lut3DTransform(TABLE)
        lut.setInterpolation(ocio.INTERP_TETRAHEDRAL)
        lut.setData(_apply(full, rgb.reshape(TABLE * TABLE, TABLE, 3), 1.0, False).reshape(-1))
        scale = 1.0 / (hi - lo)
        log = ocio.LogAffineTransform()
        log.setBase(2)
        log.setLinSideOffsetValue([dark] * 3)
        log.setLogSideSlopeValue([scale] * 3)
        log.setLogSideOffsetValue([-(np.log2(0.18) + lo) * scale] * 3)
        return config.getProcessor(ocio.GroupTransform([log, lut])).getOptimizedCPUProcessor(
            ocio.BIT_DEPTH_F32, ocio.BIT_DEPTH_UINT8, ocio.OPTIMIZATION_DEFAULT)

    @property
    def approximate(self):
        """Whether rgb8(exact=False) differs from the exact result."""
        return self._table is not None

    def rgb8(self, rgb, exposure=0.0, exact=True):
        return _apply(self._exact if exact or not self._table else self._table, rgb, 2.0 ** exposure, True)


    def undo(self, code):
        """Images that this view shows as these sRGB values (0 to 1, N x 1 x 3)."""
        if self._undo is None:
            steps = [ocio.DisplayViewTransform(src=self._source, display=self.display, view=self.view,
                                               direction=ocio.TRANSFORM_DIR_INVERSE)]
            srgb = self._config.getColorSpace("sRGB - Display")
            mine = self._config.getDisplayViewColorSpaceName(self.display, self.view)
            mine = self._config.getColorSpace(self.display if mine in ("", "<USE_DISPLAY_NAME>") else mine)
            if srgb and mine and mine.getName() != srgb.getName():      # the same colours on another display
                steps.insert(0, ocio.ColorSpaceTransform(srgb.getName(), mine.getName()))
            self._undo = self._config.getProcessor(ocio.GroupTransform(steps)).getOptimizedCPUProcessor(
                ocio.BIT_DEPTH_F32, ocio.BIT_DEPTH_F32, ocio.OPTIMIZATION_DEFAULT)
        return np.maximum(_apply(self._undo, code, 1.0, False), 0.0)


class PlainLook:
    """sRGB without tone mapping, for when there is no OpenColorIO."""
    display, view, title, approximate, film = "sRGB", PLAIN, PLAIN, False, None

    def __init__(self, space):
        self.space = space

    def rgb8(self, rgb, exposure=0.0, exact=True):
        return comp.to_display(rgb, exposure, self.space)

    def undo(self, code):
        return comp.from_display(code, self.space)


class Displays:
    """The views to choose from, and the chosen one (look)."""

    def __init__(self, cfg, space):
        self.space, self.config, self.path, self.problem = space, None, None, None
        problems = []
        if ocio is None:
            problems.append("no OpenColorIO (pip install opencolorio)")
        for path in self._candidates(cfg) if ocio else ():
            try:
                config = ocio.Config.CreateFromFile(path)
                self._source = self._find_space(config, space)
                self.config, self.path = config, path
                self.look = self._first_look(cfg, problems)
                break
            except ERRORS as e:
                problems.append("%s: %s" % (path, str(e).strip().split("\n")[0]))
                self.config = self.path = None
        if not self.config:
            self.look = PlainLook(space)
        if problems:
            self.problem = "Colour: " + "; ".join(problems)

    @staticmethod
    def _candidates(cfg):
        from . import serve
        out = [os.environ.get("OCIO"), os.path.expandvars(cfg.get("ocio") or "")]
        hfs = serve.find_hfs(cfg)
        if hfs:
            # cg-config, next to it, has the same colour spaces but not the ACES 1.0 views.
            out += sorted(glob.glob(os.path.join(hfs, "packages", "ocio", "houdini-config-*.ocio")), reverse=True)[:1]
        return [p for p in out + [BUILTIN] if p]

    @staticmethod
    def _find_space(config, space):
        for name in SPACES[space]:
            cs = config.getColorSpace(name)
            if cs:
                return cs.getName()
        raise RuntimeError("has no colour space for %s" % space)

    def _first_look(self, cfg, problems):
        display = cfg.get("ocioDisplay") or self.config.getDefaultDisplay()
        if display not in self.displays():
            problems.append('no display "%s"' % display)
            display = self.config.getDefaultDisplay()
        views, want = self.views(display), cfg.get("ocioView")
        if want and want not in views:
            problems.append('"%s" has no view "%s"' % (display, want))
        view = want if want in views else next((v for v in views if v.startswith(PREFERRED)),
                                              self.config.getDefaultView(display))
        return Look(self.config, self._source, display, view)

    def displays(self):
        return list(self.config.getDisplays()) if self.config else [PlainLook.display]

    def views(self, display):
        return list(self.config.getViews(display)) if self.config else [PLAIN]

    def make(self, display, view):
        """The look of one of the config's views. RuntimeError when it can't be made."""
        now = self.look
        if not self.config or (not now.film and (display, view) == (now.display, now.view)):
            return now if not now.film else PlainLook(self.space)
        try:
            return Look(self.config, self._source, display, view)
        except ERRORS as e:
            raise RuntimeError(str(e))

    def choose(self, display, view):
        """Raises RuntimeError, and keeps the look there was, when the config can't make it."""
        self.look = self.make(display, view)
