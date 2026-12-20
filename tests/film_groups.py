"""Do light groups still add up on a film sensor (ARCHITECTURE.md 4.4, step 2)?

  python tests/film_groups.py [--stock NAME] [--device cpu|gpu] [--out DIR]

Starts one render server on a small test shot as the app does, one group per
light, and switches its camera to film (pbrt:sensor film): live if the server
takes that, else with a new server (it says which). Film
pixels are the exposures of the stock's three layers, not a colour. Checks:
- the groups add up to the picture, on the normal sensor and on film;
- the switch to film and back changes the picture;
- no layer exposure is negative;
- a group's exposure in the comp is the same as the light's own;
- a moved free camera is still a film camera.
Also prints how far off a comp tint is on film (no check: it's approximate).
Needs Punk Ray on $HOUDINI_PATH, as the app does; stocks other than the built-in
synthetic ones also need $PUNKRAY_FILM_DIR.
"""
import argparse
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ap = argparse.ArgumentParser()
ap.add_argument("--stock", default="punkray_synthetic_negative")
ap.add_argument("--device", default="cpu")
ap.add_argument("--width", type=int, default=320)
ap.add_argument("--samples", type=int, default=64)
ap.add_argument("--out", help="keep the test shot and the images (.npz) here")
a = ap.parse_args()
tmp = None if a.out else tempfile.TemporaryDirectory(prefix="punk-film-")
out = a.out or tmp.name

from punk_manager import config as cfgmod, testshot, usdenv
shot = testshot.make(out, 50)
cfg = cfgmod.load_config(shot, None)
usdenv.setup(cfg)
cfg["serve"] = dict(cfg.get("serve") or {}, settings={"pbrt:pixelSamples": a.samples})
from pxr import Sdf, Usd
from punk_manager import comp, passes, session

CAM, KEY = "/World/Cam", "/World/Lights/Key"
stage = Usd.Stage.Open(shot)
lpath = cfgmod.lighting_layer_path(cfg, shot)
layer = passes.open_lighting_layer(stage, lpath)
groups = passes.light_groups(stage)
images = [g for g, _ in groups] + [comp.OTHER]
specs, names = passes.group_aovs(groups, images)
fails = []


def check(ok, text):
    print("%s  %s" % ("PASS" if ok else "FAIL", text), flush=True)
    if not ok:
        fails.append(text)


def text(film):
    """The layer the app would send, with the camera's sensor on top."""
    tmp_layer = Sdf.Layer.CreateAnonymous(".usda")
    tmp_layer.ImportFromString(passes.live_layer_text(stage, layer, groups))
    if film:
        spec = Sdf.CreatePrimInLayer(tmp_layer, CAM)
        Sdf.AttributeSpec(spec, "pbrt:sensor", Sdf.ValueTypeNames.Token).default = "film"
        Sdf.AttributeSpec(spec, "pbrt:filmStock", Sdf.ValueTypeNames.String).default = a.stock
    return tmp_layer.ExportToString()


def finished():
    ses.flush(force=True)
    assert ses.wait_edit(ses.edit, 90, True), "no finished image: %s" % ses.message
    got, _ = ses.read(["color"] + list(names.values()))
    beauty = got["color"][..., :3].astype(np.float64)
    return beauty, {g: got[n][..., :3].astype(np.float64) for g, n in names.items()}


def switch(film, before):
    """Change the sensor; a new server if the running one doesn't take it."""
    ses.set_layer(text(film))
    beauty, parts = finished()
    if off(beauty, before) < 0.02:
        print("      the running server ignores the sensor change: starting a new one")
        ses.restart()
        beauty, parts = finished()
    return beauty, parts


def blocks(x, k=8):
    h, w = x.shape[0] // k * k, x.shape[1] // k * k
    return x[:h, :w].reshape(h // k, k, w // k, k, -1).mean(axis=(1, 3))


def off(x, ref):
    """Largest difference of 8x8 block means, relative to the picture's mean."""
    return (np.abs(blocks(x) - blocks(ref)) / ref.mean(axis=(0, 1))).max()


def adds_up(what, beauty, parts):
    err = np.abs(sum(parts.values()) - beauty)
    rel = (err / np.maximum(np.abs(beauty), 1e-3 * beauty.mean(axis=(0, 1)))).max()
    # The images are half floats: each of the few terms is off by up to 4.9e-4.
    check(rel < 2e-3, "%s: groups add up to the picture (largest relative error of any pixel %.1e)" % (what, rel))
    print("      mean %s, lowest %s" % (np.round(beauty.mean(axis=(0, 1)), 4), np.round(beauty.min(axis=(0, 1)), 6)))
    for g, img in parts.items():
        print("      %-6s %s" % (g, np.round(img.mean(axis=(0, 1)), 4)))


ses = session.Session(cfg, shot, "film_%d" % os.getpid(), [], CAM, stage.GetStartTimeCode(), a.width, a.device, lpath)
try:
    ses.set_settings(aovs=specs)
    ses.set_layer(text(False))
    ses.start()
    digital, d_parts = finished()
    adds_up("normal sensor", digital, d_parts)
    film, f_parts = switch(True, digital)
    check(off(film, digital) > 0.05, "the picture changed to film (block difference %.2f)" % off(film, digital))
    adds_up("film", film, f_parts)
    low = min(film.min(), min(p.min() for p in f_parts.values()))
    check(low >= 0, "no negative layer exposure (lowest %.2g)" % low)

    matrix = list(ses.hello["cameraMatrix"])
    matrix[12] += 1.0
    ses.set_camera(matrix=matrix)
    moved, m_parts = finished()
    adds_up("film, free camera", moved, m_parts)
    # What is in frame changes the brightness; the balance between the channels
    # tells film from the normal sensor.
    bal = [x.mean(axis=(0, 1)) / x.mean() for x in (moved, film, digital)]
    to_film, to_digital = np.abs(bal[0] - bal[1]).max(), np.abs(bal[0] - bal[2]).max()
    check(off(moved, film) > 0.01 and to_film < 0.1 * to_digital,
          "a moved camera is still film (channel balance %.3f from film, %.3f from the normal sensor)" % (
              to_film, to_digital))
    ses.set_camera(matrix=None)

    key = next(g for g, paths in groups if KEY in paths)
    want = film + f_parts[key]
    passes.add_light_exposure(stage, KEY, 1.0)
    ses.set_layer(text(True))
    brighter, _ = finished()
    check(off(brighter, want) < 0.02, "key +1 stop: comp and light agree (largest block difference %.2f%% of the mean)"
          % (100 * off(brighter, want)))
    passes.add_light_exposure(stage, KEY, -1.0)
    tint = (1.0, 0.6, 0.3)
    passes.tint_light(stage, KEY, tint)
    ses.set_layer(text(True))
    _, t_parts = finished()
    true = t_parts[key].mean(axis=(0, 1)) / f_parts[key].mean(axis=(0, 1))
    print("      key tinted %s: on the light, film layers change by %s" % (tint, np.round(true, 3)))
    passes.tint_light(stage, KEY, [1 / t for t in tint])

    back, _ = switch(False, film)
    check(off(back, digital) < 0.02, "and back to the normal sensor (block difference %.2f%%)" % (100 * off(back, digital)))
    if a.out:
        np.savez_compressed(os.path.join(out, "film_groups.npz"), digital=digital, film=film, moved=moved,
                            **{"film_" + g: p for g, p in f_parts.items()})
finally:
    ses.close()
    if tmp:
        tmp.cleanup()
print("film_groups: %s" % ("%d failed" % len(fails) if fails else "all passed"))
sys.exit(1 if fails else 0)
