"""Film looks in the comp window (ARCHITECTURE.md 4.5), without a display.

  QT_QPA_PLATFORM=offscreen python tests/film_app.py [--check switch|save|fail] [--device cpu] [--shots DIR]

switch: normal sensor -> film -> another print -> the server killed -> normal
        sensor, two passes. No picture pairs images with the wrong look; the
        print needs no new server; the last picture equals the first.
save:   a shot whose own camera is on film opens on it; the saved EXR through
        Punk Ray's filmsim.py is the picture on screen; a new window opens on
        the look the last one had.
fail:   servers that can't start on film: the old picture and look stay, and the
        menu goes back to them.
Without --check all three run, one after the other; they don't depend on each
other, so they can also run at the same time. Each makes its own test shot.
Uses Kodak Vision3 250D when $PUNKRAY_FILM_DIR has it, else the synthetic stock.
"""
import argparse
import json
import os
import stat
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ap = argparse.ArgumentParser()
ap.add_argument("--check", choices=["switch", "save", "fail"])
ap.add_argument("--width", type=int, default=320)
ap.add_argument("--device", default="cpu")
ap.add_argument("--spp", type=int, default=32)
ap.add_argument("--shots", help="save screenshots here")
a = ap.parse_args()
if not a.check:
    rest = [x for x in sys.argv[1:]]
    sys.exit(max([subprocess.call([sys.executable, __file__, "--check", c] + rest) for c in ("switch", "save", "fail")]))

from punk_manager import config as cfgmod, serve, testshot, usdenv
tmp = tempfile.TemporaryDirectory(prefix="punk-film-app-")
shot = testshot.make(tmp.name, 50, "film_%s_%d" % (a.check, os.getpid()))
cfg = cfgmod.load_config(shot, None)
usdenv.setup(cfg)
cfg["serve"] = dict(cfg.get("serve") or {}, settings={"pbrt:pixelSamples": a.spp})
import numpy as np
from pxr import Sdf, Usd
from punk_manager import app, passes

CAM = "/World/Cam"
fails = []


def check(ok, text):
    print("%s  %s: %s" % ("PASS" if ok else "FAIL", a.check, text), flush=True)
    if not ok:
        fails.append(text)


if a.check == "save":
    st = Usd.Stage.Open(shot)
    cam = st.GetPrimAtPath(CAM)
    cam.CreateAttribute("pbrt:sensor", Sdf.ValueTypeNames.Token).Set("film")
    cam.CreateAttribute("pbrt:filmStock", Sdf.ValueTypeNames.String).Set("punkray_synthetic_negative")
    st.GetRootLayer().Save()
    del st, cam
stage = Usd.Stage.Open(shot)
lpath = cfgmod.lighting_layer_path(cfg, shot)
layer = passes.open_lighting_layer(stage, lpath)
passes.define_pass(stage, "back", ["/World/Set"])
passes.define_pass(stage, "front", ["/World/Chars"])
layer.Save()
flag = os.path.join(tmp.name, "no-film")
if a.check == "fail":
    # A punk-serve that ends at once when it is given a film camera.
    fake = os.path.join(tmp.name, "punk-serve")
    with open(fake, "w") as fh:
        fh.write('#!/bin/bash\nfor x in "$@"; do [ -f "$x" ] && [[ $x == *.live.usda ]] && '
                 'grep -q \'pbrt:sensor = "film"\' "$x" && exit 3; done\nexec "%s" "$@"\n' % serve.binary(cfg))
    os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
    cfg["serve"]["binary"] = fake
qapp = app.QtWidgets.QApplication([])


def window():
    w = app.Window(cfg, shot, stage, layer, lpath, CAM, stage.GetStartTimeCode(), a.width, a.device)
    w.show()
    return w


def spin(until, timeout=60.0, each=None):
    end = time.time() + timeout
    while time.time() < end:
        qapp.processEvents()
        win.pump()
        if each:
            each()
        if until():
            return True
        time.sleep(0.003)
    return False


def settled():
    return not win._making and win.film == win.shown_film and all(
        r.msg and r.msg["converged"] and r.session.state == "running" and
        r.msg["editId"] >= r.session.edit and not r.session.pending for r in win.live_runs())


def picture(name):
    win._draw({}, True)
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
        win.grab().save(os.path.join(a.shots, "%s_%s.png" % (a.check, name)))
    return win.shown["linear"][1].copy(), win.shown["display"].copy()


def balance(linear):
    m = linear.mean(axis=(0, 1))
    return m / m.mean()


def steps(x, y):
    return np.abs(x.astype(int) - y.astype(int)).max(axis=2)


def pids():
    return [r.session.server.proc.pid for r in win.live_runs()]


win = window()
stock = "kodak_vision3_250d" if "kodak_vision3_250d" in win.films.stocks else "punkray_synthetic_negative"
try:
    if a.check == "switch":
        assert spin(settled), "no first picture"
        check(win.film is None and len(win.live_runs()) == 2, "opens on %s, two passes" % win.look.title)
        lin0, pic0 = picture("1_normal")

        seen = []   # (the look on screen has a film, the linear picture's balance)

        def watch():
            if win.shown:
                key = id(win.shown["linear"])
                if not seen or seen[-1][0] != key:
                    img = next((v for k, v in win.shown["linear"].items() if k < 3), None)
                    if img is not None:
                        seen.append((key, bool(win.displays.look.film), balance(img), win.shown["display"]))

        def right(b0, b1):
            """Every picture's balance is that of the sensor its look is for."""
            return all((np.abs(b - b1).max() < np.abs(b - b0).max()) == on for _, on, b, _ in seen)

        t = time.time()
        win.set_film(stock)
        spin(lambda: bool(win.shown_film), each=watch)
        first = time.time() - t
        assert spin(settled, each=watch), "film never settled"
        lin1, pic1 = picture("2_film")
        check(np.abs(balance(lin1) - balance(lin0)).max() > 0.05, "the passes are on %s (balance %s, was %s)" % (
            win.look.title, np.round(balance(lin1), 2), np.round(balance(lin0), 2)))
        check(right(balance(lin0), balance(lin1)), "%d pictures on the way, each with its own look" % len(seen))
        print("      film picked to the first picture on it: %.1f s" % first)
        check(win.props.comp.film and win.layers.effect_rows["film"].on.isChecked() and win.look_button.text() == win.look.title,
              "tint is marked, the button says %s" % win.look_button.text())

        other = next((p for p in win.films.prints() if p is not win.look.print), None)
        if other:
            before, edits = pids(), [r.session.edit for r in win.live_runs()]
            win.set_film(stock, other.name)
            t = time.time()
            assert spin(lambda: not win._making)
            took = time.time() - t
            spin(lambda: False, 0.5)
            lin, pic = picture("3_print")
            check(pids() == before and edits == [r.session.edit for r in win.live_runs()] and np.array_equal(lin, lin1),
                  "on %s: no render (%.2f s)" % (other.title, took))
            check(steps(pic, pic1).max() > 3, "and it looks different (up to %d steps)" % steps(pic, pic1).max())
            win.set_film(stock)
            assert spin(settled)

        win.live_runs()[0].session.server.proc.kill()
        spin(lambda: False, 0.3, watch)
        assert spin(settled, each=watch), "no picture after the kill"
        _, pic = picture("4_after_kill")
        check(steps(pic, pic1).max() <= 1, "a killed server comes back on film (largest difference %d)" % steps(pic, pic1).max())

        seen.clear()
        win.set_look(win.displays.displays()[0], win.displays._first_look(cfg, []).view)
        assert spin(settled, each=watch), "never came back"
        _, pic = picture("5_normal_again")
        check(steps(pic, pic0).max() <= 1, "back on the normal sensor: the first picture (largest difference %d)"
              % steps(pic, pic0).max())
        check(right(balance(lin0), balance(lin1)), "%d pictures on the way back, each with its own look" % len(seen))

        # Quick changes of mind: the last one counts.
        win.set_film(stock)
        spin(lambda: win.film is not None, 5)
        win.set_look(win.look.display if not win.look.film else win.displays.displays()[0], win.displays._first_look(cfg, []).view)
        win.set_film("punkray_synthetic_negative")
        assert spin(lambda: settled() and bool(win.shown_film)), "never settled"
        check(win.shown_film == win.films.stocks["punkray_synthetic_negative"].path, "three changes in a row: the last one shows")

    elif a.check == "save":
        assert spin(settled), "no first picture"
        check(win.shown_film == win.films.stocks["punkray_synthetic_negative"].path,
              "a shot with a film camera opens on it: %s" % win.look.title)
        text = passes.live_layer_text(stage, layer, win.groups, False, CAM, None)
        check('"cie1931"' in text and "pbrt:sensor" not in open(lpath).read(),
              "a view for the normal sensor overrides it for the servers only")
        win.set_film(stock)
        assert spin(lambda: settled() and win.look.film.name == stock), "film never settled"
        _, pic = picture("film")
        path = win.save_comp()
        check(bool(path) and ".film." in os.path.basename(path), "saved %s" % os.path.basename(path or "nothing"))
        import OpenImageIO as oiio
        inp = oiio.ImageInput.open(path)
        meta = json.loads(inp.spec().getattribute("punk:meta"))
        chroma = inp.spec().getattribute("chromaticities")
        rgb = inp.read_image(oiio.FLOAT)[..., :3]
        inp.close()
        check(meta["colorSpace"] == "film layers" and meta["film"]["stock"] == stock and chroma is None,
              "its metadata: %s, %s" % (meta["colorSpace"], meta["film"]))
        pfm, out = os.path.join(tmp.name, "in.pfm"), os.path.join(tmp.name, "out.pfm")
        sys.path.insert(0, win.films.tools)
        import filmsim
        filmsim.write_pfm(pfm, np.ascontiguousarray(rgb, np.float32))
        film, print_ = win.look.film, win.look.print
        subprocess.run([sys.executable, os.path.join(win.films.tools, "filmsim.py"), pfm, out, "--stock", film.path,
                        "--print", print_.path, "--no-grain", "--no-halation", "--no-mtf"], check=True, capture_output=True)
        m = np.array([[1.70505, -0.62179, -0.08326], [-0.13026, 1.14080, -0.01055], [-0.02400, -0.12897, 1.15297]])
        x = np.clip(filmsim.read_pfm(out) @ m.T, 0, 1)
        want = np.where(x <= 0.0031308, 12.92 * x, 1.055 * x ** (1 / 2.4) - 0.055) * 255
        d = np.abs(want - pic).max(axis=2)
        check(np.percentile(d, 99) < 3, "filmsim.py makes the same picture of it (99%% within %.1f steps, worst %.1f)" % (
            np.percentile(d, 99), d.max()))
        win.develop_still()
        assert spin(lambda: win.still), "no developed still"
        still = win.canvas.image.copy()
        mm = json.loads(oiio.ImageInput.open(win.still[:-4] + ".exr").spec().getattribute("punk:meta"))["develop"]
        check(still.width() == pic.shape[1] and mm["effects"] == ["grain", "halation", "sharpness"] and
              abs(mm["filmWidth"] - stage.GetPrimAtPath(CAM).GetAttribute("horizontalAperture").Get()) < 1e-3,
              "Develop shows a still: %s" % mm)
        spin(lambda: False, 0.5)
        check(win.still is not None, "which stays while nothing changes")
        if a.shots:
            win.grab().save(os.path.join(a.shots, "save_developed.png"))
        win.exp_spin.setValue(0.5)
        spin(lambda: False, 0.1)
        check(win.still is None and win.canvas.image != still, "and a change goes back to live")
        win.exp_spin.setValue(0.0)
        win.close()
        win = window()
        check(win.look.film is not None and win.look.film.name == stock and win.film == win.look.film.path,
              "a new window opens on %s" % win.look.title)

    else:
        assert spin(settled), "no first picture"
        old, (_, pic0) = win.look, picture("before")
        win.set_film(stock)
        assert spin(lambda: win.film is not None, 10), "never asked for film"
        t = time.time()
        ok = spin(lambda: win.film is None)
        check(ok and win.displays.look is old and win.look is old, "servers fail on film: back to %s (%.1f s)" % (
            win.look.title, time.time() - t))
        check(win.state.look.get("view") == old.view, "which is what will be remembered")
        assert spin(settled), "no picture afterwards"
        _, pic = picture("after")
        check(steps(pic, pic0).max() <= 1, "and the picture is the one before")
finally:
    win.close()
    tmp.cleanup()
print("film_app %s: %s" % (a.check, "%d failed" % len(fails) if fails else "all passed"))
sys.exit(1 if fails else 0)
