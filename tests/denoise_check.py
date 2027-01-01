"""Denoised views in the comp window (ARCHITECTURE.md 4.7), without a display.

  QT_QPA_PLATFORM=offscreen python tests/denoise_check.py [--check quality|texture|live|save] [--device cpu]

quality: two passes with changed light groups, at 4 and 16 samples, against a
         long render: the denoised picture is much closer to it.
texture: the same on a detailed texture, and the guides (albedo, normals) help.
live:    no noisy picture is shown while Denoise is on, through light edits and
         camera moves; switching it renders nothing and off is the same picture as
         before; the difference views don't change; the wipe has both sides clean.
save:    Save EXR writes both, marked; on film, Develop uses the denoised one.
Without --check all run, one after the other. They don't depend on each other, so
they can also run at the same time. Each makes its own test shot.
"""
import argparse
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
CHECKS = ("quality", "texture", "live", "save")
ap = argparse.ArgumentParser()
ap.add_argument("--check", choices=CHECKS)
ap.add_argument("--device", default="cpu")
ap.add_argument("--width", type=int, default=480)
ap.add_argument("--shots", help="save screenshots here")
a = ap.parse_args()
if not a.check:
    sys.exit(max([subprocess.call([sys.executable, __file__, "--check", c] + sys.argv[1:]) for c in CHECKS]))

from punk_manager import config as cfgmod, testshot, usdenv
tmp = tempfile.TemporaryDirectory(prefix="punk-denoise-")
shot = testshot.make(tmp.name, 50, "dn_%s_%d" % (a.check, os.getpid()))
cfg = cfgmod.load_config(shot, None)
usdenv.setup(cfg)
cfg["serve"] = dict(cfg.get("serve") or {}, settings={"pbrt:pixelSamples": 4})
import numpy as np
from pxr import Sdf, Usd, UsdGeom, UsdShade
from punk_manager import app, exrmeta, passes

fails = []


def check(ok, text):
    print("%s  %s: %s" % ("PASS" if ok else "FAIL", a.check, text), flush=True)
    if not ok:
        fails.append(text)


def texture(path):
    """A wall with detail of several sizes behind the rover."""
    import OpenImageIO as oiio
    rng, n = np.random.default_rng(1), 1024
    t = sum(np.kron(rng.random((k, k, 3)), np.ones((n // k, n // k, 1))) for k in (16, 64, 256)) / 3
    t = np.ascontiguousarray((np.clip((t - 0.5) * 2.2 + 0.5, 0.03, 0.95) * 255).astype(np.uint8))
    png = os.path.join(tmp.name, "wall.png")
    out = oiio.ImageOutput.create(png)
    out.open(png, oiio.ImageSpec(n, n, 3, oiio.UINT8))
    out.write_image(t)
    out.close()
    st, T = Usd.Stage.Open(path), Sdf.ValueTypeNames
    wall = UsdGeom.Mesh.Define(st, "/World/Wall")
    wall.CreatePointsAttr([(-9, 0, -3), (9, 0, -3), (9, 9, -3), (-9, 9, -3)])
    wall.CreateFaceVertexCountsAttr([4])
    wall.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
    wall.CreateSubdivisionSchemeAttr("none")
    UsdGeom.PrimvarsAPI(wall).CreatePrimvar("st", T.TexCoord2fArray, "vertex").Set([(0, 0), (2, 0), (2, 1), (0, 1)])
    m = UsdShade.Material.Define(st, "/World/Wall/m")
    s, x, p = (UsdShade.Shader.Define(st, "/World/Wall/m/" + n_) for n_ in "sxp")
    s.CreateIdAttr("UsdPreviewSurface")
    x.CreateIdAttr("UsdUVTexture")
    p.CreateIdAttr("UsdPrimvarReader_float2")
    p.CreateInput("varname", T.String).Set("st")
    x.CreateInput("file", T.Asset).Set("./wall.png")
    x.CreateInput("st", T.Float2).ConnectToSource(p.ConnectableAPI(), "result")
    s.CreateInput("diffuseColor", T.Color3f).ConnectToSource(x.ConnectableAPI(), "rgb")
    m.CreateSurfaceOutput().ConnectToSource(s.ConnectableAPI(), "surface")
    UsdShade.MaterialBindingAPI.Apply(wall.GetPrim()).Bind(m)
    st.GetRootLayer().Save()


if a.check == "texture":
    texture(shot)
stage = Usd.Stage.Open(shot)
lpath = cfgmod.lighting_layer_path(cfg, shot)
layer = passes.open_lighting_layer(stage, lpath)
passes.define_pass(stage, "back", ["/World/Wall" if a.check == "texture" else "/World/Set"])
passes.define_pass(stage, "front", ["/World/Chars"])
layer.Save()
qapp = app.QtWidgets.QApplication([])
win = app.Window(cfg, shot, stage, layer, lpath, "/World/Cam", stage.GetStartTimeCode(), a.width, a.device)
win.show()


def spin(until, timeout=60.0):
    end = time.time() + timeout
    while time.time() < end:
        qapp.processEvents()
        win.pump()
        if until():
            return True
        time.sleep(0.002)
    return False


def settled():
    return not win._making and not win._cleaning and not win._clean_next and not win.dirty and \
        win.film == win.shown_film and all(
            r.msg and r.msg["converged"] and r.session.state == "running" and
            r.msg["editId"] >= r.session.edit and not r.session.pending for r in win.live_runs())


def samples(n):
    for r in win.live_runs():
        r.session.set_settings(renderSettings={"pbrt:pixelSamples": n})
    assert spin(settled), "no finished picture at %d samples" % n


def linear():
    """The linear picture on screen."""
    c = win.shown["clean"]
    return (win.shown["linear"] if c is None else c)[win.view].astype(np.float64).copy()


def error(x, ref):
    d = np.sort(((x - ref) ** 2).mean(axis=2).ravel())
    return np.sqrt(d[:int(d.size * 0.999)].mean()) / ref.mean()


def noise(rgb8):
    """How much neighbouring pixels differ, where the picture itself doesn't have edges."""
    g = rgb8.astype(np.float32).mean(axis=2)
    d = np.abs(g[1:-1, 1:-1] - (g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:]) / 4)
    return float(np.median(d[g[1:-1, 1:-1] > 20]))


def shown():
    return win.shown["display"].copy()


def edits():
    return [(r.session.edit, r.session.server.proc.pid) for r in win.live_runs()]


try:
    assert not win.denoiser.problem, win.denoiser.problem
    assert spin(settled), "no first picture"
    if a.check == "quality" and os.path.exists("/dev/kfd") and not os.environ.get("PUNKRAY_OIDN_DEVICE"):
        win.denoiser(np.zeros((64, 64, 3), np.float32))
        check(win.denoiser.on == "GPU", "this machine has a GPU and it is used (%s)" % win.denoiser.on)
    if a.check in ("quality", "texture"):
        for l in win.state.every("Key"):
            l.stops = 1.0
        for l in win.state.every("Dome"):
            l.stops = -2.0
        samples(512)
        ref = linear()
        for n, limit in ((4, 0.6), (16, 0.75)):
            win.set_denoise(False)
            samples(n)
            rough = linear()
            win.set_denoise(True)
            assert spin(settled)
            check(win.shown["clean"] is not None and error(linear(), ref) < limit * error(rough, ref),
                  "%d samples, adjusted comp: error %.3f, noisy %.3f (%.0f ms on the %s)" % (
                      n, error(linear(), ref), error(rough, ref), win.denoise_ms, win.denoiser.on))
            if a.check == "texture":
                plain = win.denoiser(rough.astype(np.float32))
                check(win._guides() is not None and error(linear(), ref) < error(plain, ref),
                      "the guides help (%.3f without)" % error(plain, ref))
            if a.shots:
                os.makedirs(a.shots, exist_ok=True)
                win.grab().save(os.path.join(a.shots, "denoise_%s_%d.png" % (a.check, n)))

    elif a.check == "live":
        before, pic0, n0 = edits(), shown(), noise(shown())
        win.set_denoise(True)
        assert spin(settled)
        n1 = noise(shown())
        check(n1 < 0.4 * n0, "it looks clean (neighbouring pixels differ %.2f steps, noisy %.2f)" % (n1, n0))
        win.set_denoise(False)
        assert spin(settled)
        check((shown() == pic0).all() and edits() == before, "off again: the same picture, and nothing was rendered")

        win.set_denoise(True)
        assert spin(settled)
        seen, show = [], win.canvas.show_rgb8
        win.canvas.show_rgb8 = lambda img: (seen.append(noise(img)), show(img))
        for k in range(8):
            passes.add_light_exposure(stage, "/World/Lights/Key", 0.25 if k % 2 else -0.25)
            win.lights_edited()
            spin(lambda: False, 0.15)
        for k in range(8):
            win.on_drag_changed(True)
            win.on_drag("orbit", 6 if k % 2 else -6, 0)
            spin(lambda: False, 0.1)
            win.on_drag_changed(False)
            spin(lambda: False, 0.1)
        for k in range(8):
            for l in win.state.every("Key"):
                l.stops = 0.2 * k
            win.dirty = True
            spin(lambda: False, 0.04)
        for l in win.state.every("Key"):
            l.stops = 0.0
        win.dirty = True
        assert spin(settled)
        limit = (n0 + n1) / 2
        # How many there are depends on how busy the machine is.
        check(len(seen) >= 8 and max(seen) < limit, "%d pictures during edits and moves, none noisy (worst %.2f steps)" % (
            len(seen), max(seen)))
        win.canvas.show_rgb8 = show

        for v in (3, 4):
            win.set_denoise(False)
            win.view_box.setCurrentIndex(v)
            assert spin(settled)
            off = shown()
            win.set_denoise(True)
            assert spin(settled)
            spin(lambda: False, 0.1)
            check((shown() == off).all(), '"%s" is the same with it on' % app.VIEWS[v])
        win.view_box.setCurrentIndex(0)
        win._set_wipe(1)     # against Comp itself, then Beauty
        for w in (1, 3):
            win._set_wipe(w)
            assert spin(settled)
            h = shown().shape[1] // 2
            sides = noise(shown()[:, :h - 4]), noise(shown()[:, h + 4:])
            check(set(win.shown["clean"]) == {0, w - 1} and max(sides) < limit,
                  "wipe against %s: both sides clean (%.2f, %.2f)" % ((app.VIEWS[w - 1],) + sides))
        win._set_wipe(0)
        win.view_box.setCurrentIndex(3)
        win._set_wipe(1)
        assert spin(settled)
        check(win.shown["clean"] is not None and 0 in win.shown["clean"], "a difference wiped against Comp: Comp is clean")

    else:
        import OpenImageIO as oiio

        def read(path):
            inp = oiio.ImageInput.open(path)
            img = inp.read_image(oiio.FLOAT)[..., :3]
            inp.close()
            return img

        win.save_comp()
        check(len(win.saved) == 1, "off: one file")
        win.set_denoise(True)
        assert spin(settled)
        path = win.save_comp()
        check(len(win.saved) == 2 and win.saved[0] == path and win.saved[1] == path[:-4] + ".denoised.exr",
              "on: %s" % [os.path.basename(p) for p in win.saved])
        raw, clean = read(win.saved[0]), read(win.saved[1])
        check(np.allclose(raw, win._image(0, {}), rtol=2e-3, atol=1e-4), "the first is the comp as rendered")
        check(np.allclose(clean, linear(), rtol=2e-2, atol=2e-3), "the second is the one on screen")
        m = exrmeta.read(win.saved[1]), exrmeta.read(win.saved[0])
        check(m[0].get("denoised") is True and m[0]["denoisedFrom"] == path and "denoised" not in m[1], "its metadata says so")
        win.set_film("punkray_synthetic_negative")
        assert spin(lambda: settled() and bool(win.shown_film)), "film never settled"
        win.develop_still()
        assert spin(lambda: win.still), "no developed still"
        check(win.still.endswith(".denoised.developed.png"), "Develop: %s" % os.path.basename(win.still))
        win.close()
        win = app.Window(cfg, shot, stage, layer, lpath, "/World/Cam", stage.GetStartTimeCode(), a.width, a.device)
        check(win.denoising() and win.denoise_action.isChecked(), "a new window remembers it")
finally:
    win.close()
    tmp.cleanup()
print("denoise_check %s: %s" % (a.check, "%d failed" % len(fails) if fails else "all passed"))
sys.exit(1 if fails else 0)
