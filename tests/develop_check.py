"""Developing stills (ARCHITECTURE.md 4.6). No renderer, no window; takes seconds.

  python tests/develop_check.py

A made-up film comp (a grey ramp, a flat grey, a hard edge and a small bright
light) is developed with each effect on its own: each does its own thing and
nothing else, and without any it is the app's live film look. Needs
$HOUDINI_PATH or "filmSim" to lead to Punk Ray.
"""
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
from punk_manager import comp, config as cfgmod, develop, exrmeta, film

fails = []


def check(ok, text):
    print("%s  %s" % ("PASS" if ok else "FAIL", text), flush=True)
    if not ok:
        fails.append(text)


tmp = tempfile.TemporaryDirectory(prefix="punk-develop-")
shot = os.path.join(tmp.name, "shot.usda")
films = film.Films(cfgmod.load_config(shot, None), shot)
assert not films.problem, films.problem
stock, paper = films.find("punkray_synthetic_negative")
H, W = 270, 480
img = np.full((H, W, 3), 0.18, np.float32)
img[:60] *= (2.0 ** np.linspace(-6, 5, W))[None, :, None]   # ramp
img[200:, W // 2:] = 0.02                                   # edge
img[128:132, 358:362] = 400.0                                # light
meta = {"colorSpace": film.SPACE, "frame": 7, "stage": shot, "displayExposure": 0.5, "filmWidth": 16.0,
        "film": {"stock": stock.name, "print": paper.name}, "passes": []}
src = os.path.join(tmp.name, "live_comp.film.v001.0007.exr")
comp.write_exr(src, img, np.ones((H, W), np.float32), meta, film.SPACE)


def run(name, **kw):
    out, png = develop.develop(src, films, out=os.path.join(tmp.name, name + ".exr"), **kw)
    return develop.read_png(png).astype(int)


jobs = {"none": dict(effects=()), "grain": dict(effects=("grain",)), "grain_again": dict(effects=("grain",)),
        "grain_8": dict(effects=("grain",), frame=8), "grain_65mm": dict(effects=("grain",), width_mm=52.0),
        "halation": dict(effects=("halation",)), "none_2mm": dict(effects=(), width_mm=2.0), "sharpness_2mm": dict(effects=("sharpness",), width_mm=2.0),
        "sharpness": dict(effects=("sharpness",))}
with ThreadPoolExecutor(4) as pool:
    got = dict(zip(jobs, pool.map(lambda j: run(j[0], **j[1]), jobs.items())))
none = got["none"]
live = films.look(stock, paper).rgb8(img, 0.5).astype(int)
d = np.abs(none - live).max(axis=2)
check(np.percentile(d, 99) <= 3, "without effects it is the live look at the saved exposure (99%% within %d steps, worst %d)"
      % (np.percentile(d, 99), d.max()))
flat = (slice(70, 115), slice(20, 220))
noise = {k: v[flat].std(axis=(0, 1)).mean() for k, v in got.items()}
check(noise["none"] == 0 and noise["grain"] > 0.5, "grain: %.1f steps on flat grey, none without" % noise["grain"])
check(abs(got["grain"][flat].mean() - none[flat].mean()) < 1, "grain keeps the brightness")
check((got["grain"] == got["grain_again"]).all() and (got["grain"] != got["grain_8"]).any(),
      "grain is the same for the same frame and different for another")
check(noise["grain_65mm"] < 0.6 * noise["grain"], "wider film has less grain (%.1f steps)" % noise["grain_65mm"])
ring = (slice(126, 134), slice(363, 366))
glow = got["halation"][ring].mean(axis=(0, 1)) - none[ring].mean(axis=(0, 1))
check(glow[0] > 2 and glow[0] > glow[2], "halation: a red glow beside the light (%s steps)" % np.round(glow, 1))
# filmsim adds a blurred copy of all the light, so flat areas get a little too (4% red on this stock).
far = (got["halation"][flat] - none[flat]).mean(axis=(0, 1))
check(np.abs(far).max() < 4 and far[0] < 0.1 * glow[0], "far from it only what the stock adds everywhere (%s steps)" % np.round(far, 1))
row = [got[k][240, W // 2 - 6:W // 2 + 6].mean(axis=1) for k in ("none_2mm", "sharpness_2mm")]
jump = [np.abs(np.diff(r)).max() for r in row]
check((got["sharpness"] == none).all(), "sharpness: nothing while a pixel is coarser than the film's own blur")
check(jump[1] < 0.95 * jump[0], "on film small enough to show it the edge is softer (largest jump %.0f steps, was %.0f)" % (jump[1], jump[0]))

# The command, twice: next to the still, and never over the first one.
for _ in range(2):
    r = subprocess.run([sys.executable, "-m", "punk_manager", "develop", src, "--no-halation"],
                       cwd=REPO, capture_output=True, text=True)
names = sorted(n for n in os.listdir(tmp.name) if ".developed" in n and n.endswith(".exr"))
check(r.returncode == 0 and names == ["live_comp.film.v001.0007.developed.exr", "live_comp.film.v001.0007.developed2.exr"],
      "punk-manager develop: %s%s" % (names, r.stderr[-200:]))
m = exrmeta.read(os.path.join(tmp.name, names[0])) if names else {}
check(m.get("colorSpace") == "ACEScg" and m.get("develop", {}).get("effects") == ["grain", "sharpness"] and
      m["develop"]["filmWidth"] == 16.0 and m["develop"]["exposure"] == 0.5, "its metadata: %s" % m.get("develop"))
plain = os.path.join(tmp.name, "plain.exr")
comp.write_exr(plain, img, np.ones((H, W), np.float32), {"colorSpace": "ACEScg"}, "ACEScg")
try:
    develop.develop(plain, films)
    check(False, "a comp that isn't on film is refused")
except RuntimeError as e:
    check("isn't a comp saved on film" in str(e), "a comp that isn't on film is refused")
tmp.cleanup()
print("develop_check: %s" % ("%d failed" % len(fails) if fails else "all passed"))
sys.exit(1 if fails else 0)
