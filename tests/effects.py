"""Effects on one render layer, and on the whole picture.  python tests/effects.py [--device cpu|gpu] [--shots DIR]

Film and Denoise above a render layer change only that one; the film looks on screen as the film's own
look does; the whole picture's effects go before them; a film that fails is taken back.
"""
import argparse
import os
import stat
import sys
import tempfile
import time

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ap = argparse.ArgumentParser()
ap.add_argument("--device", default="cpu")
ap.add_argument("--shots")
a = ap.parse_args()
from punk_manager import config as cfgmod, serve, testshot, usdenv
tmp = tempfile.TemporaryDirectory(prefix="punk-fx-")
shot = testshot.make(tmp.name, 20, "fx_%d" % os.getpid())
cfg = cfgmod.load_config(shot, None)
usdenv.setup(cfg)
cfg["serve"] = {"settings": {"pbrt:pixelSamples": 16}}
# A server that gives up on film while the file "broken" is there.
fake, broken = os.path.join(tmp.name, "punk-serve"), os.path.join(tmp.name, "broken")
with open(fake, "w") as fh:
    fh.write('#!/bin/bash\n[ -f "%s" ] && for x in "$@"; do [ -f "$x" ] && [[ $x == *.live.usda ]] && '
             'grep -q \'pbrt:sensor = "film"\' "$x" && exit 3; done\nexec "%s" "$@"\n' % (broken, serve.binary(cfg)))
os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
cfg["serve"]["binary"] = fake
from pxr import Usd
from punk_manager import app, comp, layers, passes
fails = []


def check(ok, text):
    print("%s  %s" % ("PASS" if ok else "FAIL", text), flush=True)
    if not ok:
        fails.append(text)


st = Usd.Stage.Open(shot)
lp = cfgmod.lighting_layer_path(cfg, shot)
layer = passes.open_lighting_layer(st, lp)
passes.define_pass(st, "back", ["/World/Set"])
passes.define_pass(st, "front", ["/World/Chars"])
layer.Save()
q = app.QtWidgets.QApplication([])


def window():
    w = app.Window(cfg, shot, st, layer, lp, "/World/Cam", 1001.0, 320, a.device)
    w.show()
    return w


def spin(until=lambda: False, t=60):
    end = time.time() + t
    while time.time() < end:
        q.processEvents()
        win.pump()
        if until():
            return True
        time.sleep(0.002)
    return False


def settled():
    return not win.dirty and not win._making and not any(r.making for r in win.runs) and not win._changing() and \
        win.film == win.shown_film and not win._cleaning and not win._clean_next and all(
            r.msg and r.msg["converged"] and r.session.client and not r.session.pending and
            r.msg["editId"] >= r.session.edit for r in win.live_runs())


def parts():
    """{pass: its image in the comp}"""
    spin(t=0.05)
    if not spin(settled):
        check(False, "the picture is finished in time")
    return {r.name: np.array(rgb) for r, (rgb, _) in zip(win._shown_runs(), win._stack(0))}


def apart(x, y):
    return float(np.abs(x - y).mean() / max(1e-9, np.abs(y).mean()))


def shown(name):
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
        win.grab().save(os.path.join(a.shots, name + ".png"))


def on_screen():
    spin(settled)
    win._draw({}, True)
    return win.shown["display"].astype(int)


win = window()
front, back = win.runs
pid = lambda r: r.session.server.proc.pid
plain = parts()
plain_screen = on_screen()
servers = pid(front), pid(back)
order = lambda: [(r.key if isinstance(r, layers.EffectRow) else r.name.text()) for r, _, _ in win.layers.items
                 if isinstance(r, (layers.EffectRow, layers.PassRow))]
check(order() == [("effect", "film"), ("effect", "denoise"), "front", "back"], "the whole picture's effects are at the top of the timeline")

# film on one
stock = "kodak_vision3_250d" if "kodak_vision3_250d" in win.films.stocks else "punkray_synthetic_negative"
win.add_effect("front", "film", stock)
film = parts()
check(order() == [("effect", "film"), ("effect", "denoise"), ("effect", "front", "film"), "front", "back"] and
      win.selected == ("effect", "front", "film"), "film on front has a row above it, and is selected")
check(win.film is None and front.look.film.name == stock and back.look is None and pid(front) != servers[0] and pid(back) == servers[1],
      "only front has a new server")
check(apart(film["front"], plain["front"]) > 0.05 and np.array_equal(film["back"], plain["back"]), "front changes, back doesn't")
row = win.effect_rows["front", "film"]
check(row.on.isChecked() and row.stock.text() == front.want.title and row.desc.text() == "Only on front", "the row says what it does")
screen = on_screen()
r, rgb, alpha = win._layers(0)[0]
want = front.look.rgb8(rgb).astype(int)
solid = alpha >= 1.0
off = np.abs(screen - want).max(axis=2)[solid]
check(solid.any() and np.percentile(off, 99) <= 1 and off.max() <= 3, "where front covers, the screen has the film's own look: "
      "99%% within %d of 255, worst %d" % (np.percentile(off, 99), off.max()))
free = ~(alpha > 0)
check(free.any() and np.array_equal(screen[free], plain_screen[free]), "where it has nothing the picture is as it was")
spin(t=0.2)
shown("film_on_front")
for i in (3,):
    a_, b_ = win._image(2, {}), win._image(1, {})
    check(apart(a_, b_) < 2e-3, "beauty and unadjusted are still the same (%.1g)" % apart(a_, b_))
win.rows["back", "Key"].spin.setValue(1.0)
lit = parts()
check(np.array_equal(lit["front"], film["front"]) and apart(lit["back"], film["back"]) > 0.05, "a light in back leaves front as it is")
win.rows["back", "Key"].spin.setValue(0.0)
win.rows["front", "Key"].spin.setValue(1.0)
check(apart(parts()["front"], film["front"]) > 0.02, "a light in front goes through its film")
win.rows["front", "Key"].spin.setValue(0.0)

# the print, the view
servers = pid(front), pid(back)
prints = [p.name for p in win.films.prints() if not front.want.print or p.name != front.want.print.name]
if front.want.print and prints:
    win.add_effect("front", "film", stock, prints[0])
    other = parts()
    check((pid(front), pid(back)) == servers and front.look.print.name == prints[0] and apart(other["front"], film["front"]) > 0.01,
          "another print needs no render")
    win.add_effect("front", "film", stock)
    parts()
view = win.look
plain_view = next(v for v in win.displays.views(view.display) if v != view.view and v != "Raw")
win.set_look(view.display, plain_view)
parts()
off = np.abs(on_screen() - want).max(axis=2)[solid]
check(np.percentile(off, 99) <= 1, "in the view %s the film looks the same" % plain_view)
win.set_look(view.display, view.view)
parts()

# saved
path = os.path.join(tmp.name, "fx.exr")
win.save_comp(path)
import OpenImageIO as oiio
inp = oiio.ImageInput.open(path)
px = np.asarray(inp.read_image(oiio.FLOAT))[..., :3]
spec = inp.spec()
inp.close()
now = comp.over(win._stack(0))[0]
check(np.abs(px - now).max() <= 2e-3 * max(1.0, now.max()) and spec.getattribute("chromaticities"), "the EXR is the linear comp with the film in it")

# denoise on one
win.add_effect("front", "denoise")
check(spin(lambda: settled() and win.shown.get("clean")), "a denoised picture")
clean = win.shown["clean"][0]
d = np.abs(clean - now).max(axis=2)
check(d[alpha >= 1].mean() > 1e-4 and d[free].max() == 0.0, "only front is denoised")
check(win.effect_rows["front", "denoise"].on.isChecked() and not win.denoising(), "the whole picture's is off")
win.set_denoise(True)
check(spin(lambda: settled() and win.shown.get("clean") and np.abs(win.shown["clean"][0] - now).max(axis=2)[free].max() > 0) and
      win.effect_rows["front", "denoise"].desc.text().startswith("Waits"), "the whole picture's goes before it")
win.set_denoise(False)
win.select(("effect", "front", "denoise"))
app.QtCore.QCoreApplication.sendEvent(win, app.QtGui.QKeyEvent(
    app.QtCore.QEvent.KeyPress, app.QtCore.Qt.Key_Delete, app.QtCore.Qt.NoModifier))
parts()
check("denoise" not in win.state.passes["front"] and ("front", "denoise") not in win.effect_rows and win.selected == ("pass", "front"),
      "Del removes it")

# the whole picture's film
win.set_film(stock)
whole = parts()
check(win.film and front.look is None and back.shown_film == win.film and win.effect_rows["front", "film"].desc.text().startswith("Waits"),
      "film on the whole picture goes before the one on front")
win.set_look(view.display, view.view)
again = parts()
check(win.film is None and front.look.film.name == stock and back.look is None and apart(again["back"], plain["back"]) < 0.02 and
      apart(again["front"], film["front"]) < 0.02, "without it front has its own again")

# off, and a film that fails
win.effect_rows["front", "film"].on.click()
none = parts()
check(front.look is None and apart(none["front"], plain["front"]) < 0.02 and ("front", "film") in win.effect_rows, "its eye turns it off")
open(broken, "w").close()
win.effect_rows["front", "film"].on.click()
check(spin(lambda: win.state.passes["front"]["film"]["on"] is False, 60), "a film that can't be rendered is turned off")
after = parts()
check(apart(after["front"], plain["front"]) < 0.02 and np.array_equal(after["back"], none["back"]) and win._said[0].startswith("Film on front"),
      "with the picture as it was, and a message: %s" % win._said[0])
os.unlink(broken)
win.add_effect("front", "film")
parts()
titles = [x.text().split("\t")[0] for x in win.row_menu(("effect", "front", "film")).actions() if x.text()]
check(titles == ["On", "Remove"] and [(x.text(), x.isEnabled()) for x in win.row_menu(("pass", "front")).actions()][-2:] == [
    ("Film on front", False), ("Denoise on front", True)], "the right-click menus")
menu = app.QtWidgets.QMenu()
win.fill_film_menu(menu, "front")
check(any(x.isChecked() and x.text().startswith(front.want.film.title) for x in menu.actions()), "the stock is marked in its menu")
win.close()
win = window()
front, back = win.runs
last = parts()
check(front.look and front.look.film.name == stock and apart(last["front"], film["front"]) < 0.02 and back.look is None, "a new window remembers it")
win.remove_effect("front", "film")
parts()
check("film" not in win.state.passes["front"] and front.look is None, "removed")
win.close()
print("%d failed" % len(fails) if fails else "all passed")
sys.exit(bool(fails))
