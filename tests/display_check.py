"""Are the display views right? No renderer, no window; takes seconds.

  python tests/display_check.py [--image linear_acescg.exr]

Compares display.py with Houdini's hoiiotool (its own OpenColorIO) on the same
config, the baked table with the exact result, and tries the ways a config can
be missing or wrong.
"""
import argparse
import os
import subprocess
import sys
import tempfile
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from punk_manager import config as cfgmod, display, serve

ap = argparse.ArgumentParser()
ap.add_argument("--image", help="a linear ACEScg EXR to use as well, such as a saved comp")
a = ap.parse_args()
os.environ.pop("OCIO", None)
fails = []


def check(ok, text):
    print("%s  %s" % ("PASS" if ok else "FAIL", text), flush=True)
    if not ok:
        fails.append(text)


def displays(settings, space):
    return display.Displays(dict(cfgmod.load_config(None), **settings), space)


def chart(h=270, w=480):
    """Every hue from grey to fully saturated, over 16 stops."""
    y, x = np.mgrid[0:h, 0:w] / np.array([h, w], float)[:, None, None]
    hue = np.stack([np.cos(2 * np.pi * (6 * y + k / 3)) * 0.5 + 0.5 for k in range(3)], -1)
    sat = y[..., None]
    return ((hue * sat + 1 - sat) * 0.18 * 2.0 ** (16 * x[..., None] - 9)).astype(np.float32)


def step(p, q):
    return np.abs(p.astype(int) - q.astype(int)).max(axis=2)


images = {"chart": chart()}
if a.image:
    import OpenImageIO as oiio
    inp = oiio.ImageInput.open(a.image)
    images["render"] = np.ascontiguousarray(np.asarray(inp.read_image(oiio.FLOAT))[..., :3])
    inp.close()

check(display.ocio is not None, "OpenColorIO is installed")
d = displays({}, "ACEScg")
check(d.problem is None, "Houdini's config loads: %s (%s)" % (d.path, d.problem))
check(d.look.view.startswith("ACES 2.0 - SDR"), "the first view is ACES 2.0 SDR: %s / %s" % (d.look.display, d.look.view))

hfs = serve.find_hfs(cfgmod.load_config(None))
tool = os.path.join(hfs or "", "bin", "hoiiotool")
if not os.path.exists(tool):
    print("SKIP  no hoiiotool to compare with")
main = d.look.display
with tempfile.TemporaryDirectory() as tmp:
    for name, img in images.items():
        raw = os.path.join(tmp, name + ".exr")
        if os.path.exists(tool):
            import OpenImageIO as oiio
            out = oiio.ImageOutput.create(raw)
            out.open(raw, oiio.ImageSpec(img.shape[1], img.shape[0], 3, oiio.FLOAT))
            out.write_image(img)
            out.close()
        for view in d.views(main):
            d.choose(main, view)
            exact = d.look.rgb8(img)
            if os.path.exists(tool):
                png = os.path.join(tmp, "out.tif")
                q = subprocess.run([tool, "--colorconfig", d.path, raw, "--iscolorspace", "ACEScg",
                                    "--ociodisplay", main, view, "-d", "float", "-o", png], capture_output=True, text=True)
                inp = oiio.ImageInput.open(png)
                if q.returncode or not inp:
                    check(False, "hoiiotool made %s: %s" % (view, (q.stdout + q.stderr)[-300:]))
                    continue
                want = np.clip(np.asarray(inp.read_image(oiio.FLOAT)), 0, 1) * 255
                inp.close()
                off = float(np.abs(exact - want).max())
                check(off <= 1.0, "%s, %s: at most %.2f of 255 from hoiiotool" % (name, view, off))
            if d.look.approximate:
                e = step(d.look.rgb8(img, exact=False), exact)
                check(e.mean() < 1.0 and np.percentile(e, 99) <= 8, "%s, %s: the table is off by %.2f on average, 99%% within %d, worst %d" % (
                    name, view, e.mean(), np.percentile(e, 99), e.max()))

d.choose(main, next(v for v in d.views(main) if v.startswith("ACES 2.0 - SDR")))
img = images["chart"]
check(step(d.look.rgb8(img, 1.5), d.look.rgb8(img * np.float32(2 ** 1.5))).max() <= 1, "exposure is applied before the view")
grey = np.tile((0.18 * 2.0 ** np.linspace(-10, 8, 400)).astype(np.float32)[None, :, None], (4, 1, 3))
for exact in (True, False):
    g = d.look.rgb8(grey, exact=exact).astype(int)
    check((np.diff(g[0, :, 1]) >= 0).all() and np.ptp(g, axis=2).max() <= 1 and g[0, 0].max() <= 3 and g[0, -1].min() >= 250,
          "a grey ramp stays grey and only rises, %d to %d (%s)" % (g[0, 0, 1], g[0, -1, 1], "exact" if exact else "table"))
bad = np.array([[[np.nan] * 3, [np.inf] * 3, [-np.inf] * 3, [-5.0] * 3, [0.0] * 3]], np.float32)
for exact in (True, False):
    g = d.look.rgb8(bad, exact=exact)[0].tolist()
    check(g[0] == g[2] == g[3] == g[4] == [0, 0, 0] and min(g[1]) >= 250, "nan, inf and negative pixels: %s" % g)
check(d.look.rgb8(np.ones((7, 5, 4), np.float32)[..., :3]).shape == (7, 5, 3), "small images and RGBA slices work")
# The same colours, written in either working space, have to look the same.
to709 = display.comp.TO_REC709["ACEScg"]
soft = 0.2 + 0.5 * chart(64, 64) / chart(64, 64).max()
other = displays({}, "Rec.709").look.rgb8((soft @ to709.T).astype(np.float32))
check(step(d.look.rgb8(soft.astype(np.float32)), other).max() <= 1, "ACEScg and Rec.709 working spaces agree")

big = np.resize(img, (1080, 1920, 3)).copy()
for exact in (True, False):
    t = []
    for _ in range(5):
        t0 = time.perf_counter()
        d.look.rgb8(big, 0.5, exact)
        t.append(1000 * (time.perf_counter() - t0))
    print("      1080p %s: %.1f ms" % ("exact" if exact else "table", np.median(t)))

# Choosing the config.
p = displays({"ocioView": "Un-tone-mapped", "ocioDisplay": "Display P3 - Display"}, "ACEScg")
check((p.look.display, p.look.view, p.problem) == ("Display P3 - Display", "Un-tone-mapped", None), "the config file picks display and view")
p = displays({"ocioView": "nope"}, "ACEScg")
check(p.look.view == d.look.view and "nope" in p.problem, "an unknown view is reported: %s" % p.problem)
p = displays({"ocio": "/nowhere.ocio"}, "ACEScg")
check(p.path == d.path and "/nowhere.ocio" in p.problem, "a missing config is reported and Houdini's used")
os.environ["OCIO"] = display.BUILTIN
check(displays({"ocio": d.path}, "ACEScg").path == display.BUILTIN, "$OCIO comes first")
del os.environ["OCIO"]
keep, display.ocio = display.ocio, None
p = displays({}, "ACEScg")
px = p.look.rgb8(np.full((2, 2, 3), 0.18, np.float32))
check(p.look.view == display.PLAIN and p.problem and abs(int(px[0, 0, 0]) - 118) <= 1, "without the library: plain sRGB, and it says so")
display.ocio = keep
print("display_check: %s" % ("%d failed" % len(fails) if fails else "all passed"))
sys.exit(1 if fails else 0)
