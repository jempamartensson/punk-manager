"""Develop a still: a comp saved on film (its layer exposures) through Punk Ray's
tools/filmsim with what the live look leaves out, halation, sharpness and grain
(ARCHITECTURE.md 4.6). Takes about a second at 1080p, so it isn't live.
"""
import os
import subprocess
import sys
import tempfile

import numpy as np

from . import comp, exrmeta, film as filmmod

EFFECTS = ("grain", "halation", "sharpness")
FLAGS = {"grain": "--no-grain", "halation": "--no-halation", "sharpness": "--no-mtf"}
SUPER35 = 24.89     # mm, when the camera doesn't say


def _pfm(path, rgb):
    with open(path, "wb") as fh:
        fh.write(b"PF\n%d %d\n-1.0\n" % (rgb.shape[1], rgb.shape[0]))
        fh.write(np.ascontiguousarray(rgb[::-1], "<f4").tobytes())


def _read_pfm(path):
    with open(path, "rb") as fh:
        kind, size, scale = fh.readline().strip(), fh.readline().split(), float(fh.readline())
        w, h = int(size[0]), int(size[1])
        if kind != b"PF":
            raise RuntimeError("%s: not an RGB pfm" % path)
        return np.frombuffer(fh.read(), "<f4" if scale < 0 else ">f4", w * h * 3).reshape(h, w, 3)[::-1]


def film_width(stage, camera, frame=None):
    """The width of the film behind the camera in mm: its horizontal aperture,
    or None when that can't be one (apertures in other units)."""
    prim = stage.GetPrimAtPath(camera) if camera else None
    a = prim.GetAttribute("horizontalAperture") if prim else None
    v = (a.Get(frame) if frame is not None else a.Get()) if a else None
    return float(v) if v and 5.0 <= v <= 100.0 else None


def output_path(path):
    """Next to the still, and never over one that is there."""
    stem, n = os.path.splitext(path)[0], 1
    while True:
        out = "%s.developed%s.exr" % (stem, "" if n == 1 else n)
        if not os.path.exists(out):
            return out
        n += 1


def develop(path, films, out=None, film=None, print_=None, exposure=None, width_mm=None, frame=None,
            effects=EFFECTS):
    """Writes a linear ACEScg EXR and an sRGB PNG of it. What isn't given is what
    the still was saved with. Returns (EXR path, PNG path). RuntimeError when it can't."""
    try:
        import OpenImageIO as oiio
    except ImportError:
        raise RuntimeError("developing needs OpenImageIO's Python module")
    inp = oiio.ImageInput.open(path)
    if not inp:
        raise RuntimeError("could not read %s" % path)
    rgb = inp.read_image(oiio.FLOAT)
    inp.close()
    meta = exrmeta.read(path) or {}
    if meta.get("colorSpace") != filmmod.SPACE or rgb is None or rgb.shape[2] < 3:
        raise RuntimeError("%s isn't a comp saved on film: pick a film in the app and save again" % path)
    if not films.tools:
        raise RuntimeError(films.problem or "no tools/filmsim")
    was = meta.get("film") or {}
    stock, paper = films.find(film or was.get("stock"), print_ or (was.get("print") if not film else None))
    settings = {
        "exposure": float(meta.get("displayExposure", 0.0) if exposure is None else exposure),
        "filmWidth": float(width_mm or meta.get("filmWidth") or SUPER35),
        "grainFrame": int(meta.get("frame", 1) if frame is None else frame),
        "effects": [e for e in EFFECTS if e in effects]}
    out = out or output_path(path)
    png = os.path.splitext(out)[0] + ".png"
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="punk-develop-") as d:
        a, b, c = (os.path.join(d, n) for n in ("in.pfm", "out.pfm", "out.png"))
        _pfm(a, np.nan_to_num(rgb[..., :3], nan=0.0, posinf=65504.0, neginf=0.0))
        cmd = [sys.executable, os.path.join(films.tools, "filmsim.py"), a, b, "--stock", stock.path, "--png", c,
               "--exposure=%r" % settings["exposure"], "--film-width-mm", repr(settings["filmWidth"]),
               "--frame", str(settings["grainFrame"])]
        cmd += ["--print", paper.path] if paper else []
        cmd += [FLAGS[e] for e in EFFECTS if e not in effects]
        try:
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired:
            raise RuntimeError("filmsim.py took more than ten minutes")
        if r.returncode:
            raise RuntimeError("filmsim.py: " + (r.stderr.strip().split("\n") or ["failed"])[-1])
        linear = _read_pfm(b)
        meta.update(kind="developed", colorSpace="ACEScg", developedFrom=os.path.abspath(path), develop=settings,
                    film={"stock": stock.name, "print": paper.name if paper else None})
        comp.write_exr(out, linear, np.ones(linear.shape[:2], np.float32), meta, "ACEScg")
        with open(c, "rb") as src, open(png + ".tmp", "wb") as dst:
            dst.write(src.read())
        os.replace(png + ".tmp", png)
    return out, png


def read_png(path):
    import OpenImageIO as oiio
    inp = oiio.ImageInput.open(path)
    if not inp:
        raise RuntimeError("could not read %s" % path)
    img = inp.read_image(oiio.UINT8)[..., :3]
    inp.close()
    return np.ascontiguousarray(img)
