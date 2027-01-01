"""Checks of the comp window (ARCHITECTURE.md 4.3), without a display.

  QT_QPA_PLATFORM=offscreen python tests/comp_check.py SHOT [--width 640] [--device cpu] [--shots DIR]

1. The unadjusted comp equals the renderer's beauty, and the pass below shows
   wherever the front pass has nothing (skipped on a Punk Ray before patch 196,
   which can't hide the dome).
2. +1 stop on a light group in the comp equals the render after "To light",
   and the picture doesn't jump while that render arrives.
3. A pass can be taken out and put back.
4. (split) The parts of a split light add up to it, a part can be changed, and
   the split changes nothing by itself.
5. (save) The saved EXR is the comp, and `rebuild` finds its passes.
--checks picks from: comp split save. They don't depend on each other: give each
its own copy of the shot to run them at the same time.
Exit code 1 when a check fails. It edits the shot's lighting layer and puts it back.
"""
import argparse
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ap = argparse.ArgumentParser()
ap.add_argument("shot")
ap.add_argument("--width", type=int, default=640)
ap.add_argument("--device", default="cpu")
ap.add_argument("--spp", type=int, default=32, help="samples per pixel; enough for these checks")
ap.add_argument("--group", help="the light group to change (default: the brightest but the dome)")
ap.add_argument("--checks", nargs="+", default=["comp", "split", "save"], choices=["comp", "split", "save"])
ap.add_argument("--shots", help="save screenshots here")
a = ap.parse_args()

from punk_manager import config as cfgmod, usdenv
cfg = cfgmod.load_config(a.shot, None)
usdenv.setup(cfg)
_serve = dict(cfg.get("serve") or {})
_serve["settings"] = dict(_serve.get("settings") or {}, **{"pbrt:pixelSamples": a.spp})
cfg["serve"] = _serve
import numpy as np
from pxr import Usd
from punk_manager import app, comp, parts, passes

fails = []


def check(ok, text):
    print("%s  %s" % ("PASS" if ok else "FAIL", text), flush=True)
    if not ok:
        fails.append(text)


stage = Usd.Stage.Open(a.shot, Usd.Stage.LoadNone)
lpath = cfgmod.lighting_layer_path(cfg, a.shot)
layer = passes.open_lighting_layer(stage, lpath)
backup = lpath + ".comp_check"
shutil.copy(lpath, backup)
state_path = os.path.splitext(lpath)[0] + ".comp.json"
if os.path.exists(state_path):
    os.rename(state_path, state_path + ".comp_check")
qapp = app.QtWidgets.QApplication([])
camera = str(parts.camera_paths(stage)[0])
win = app.Window(cfg, a.shot, stage, layer, lpath, camera, stage.GetStartTimeCode(), a.width, a.device)
win.show()


def spin(seconds=0.0, until=None, timeout=180.0):
    end = time.time() + (timeout if until else seconds)
    while time.time() < end:
        qapp.processEvents()
        win.pump()
        if until and until():
            return True
        time.sleep(0.005)
    return not until


def converged():
    live = win.live_runs()
    return all(r.msg and r.msg["converged"] and r.session.state == "running" and
               r.msg["editId"] >= r.session.edit and not r.session.pending for r in live)


def shot(name):
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
        win.grab().save(os.path.join(a.shots, name + ".png"))


def blocks(x):
    h, w = x.shape[0] // 8 * 8, x.shape[1] // 8 * 8
    return x[:h, :w].reshape(h // 8, 8, w // 8, 8, 3).mean(axis=(1, 3))


def image(kind):
    win.dirty = True
    win.recompute()
    return win._image(kind, {}).copy()


try:
    t = time.time()
    check(spin(until=converged), "all live passes converged (%s) in %.1f s" % (
        ", ".join(r.name for r in win.live_runs()), time.time() - t))
    shot("1_comp")
    beauty, plain = image(2), image(1)
    peak = float(beauty.max())
    d = np.abs(beauty - plain)
    check(d.max() < 2e-3 * max(peak, 1.0), "unadjusted comp equals the beauty: max |difference| %.2g, mean %.2g (peak %.2g)" % (
        d.max(), d.mean(), peak))
    for r in win.live_runs():
        al = r.images["color"][..., 3]
        print("      pass %s: alpha %.3f..%.3f, %s" % (r.name, al.min(), al.max(), ", ".join(
            "%s %.4f" % (g, v.mean()) for g, v in r.images["groups"].items())))
    live = win.live_runs()
    if len(live) > 1:
        front, below = live[0], comp.over([(r.images["color"][..., :3], r.images["color"][..., 3]) for r in live[1:]])[0]
        if front.no_alpha:
            print("SKIP  passes over each other: this renderer can't hide the dome (Punk Ray patch 196)")
        else:
            # Away from the front pass's edges, where a pixel is part of both.
            near = front.images["ids"] >= 0
            for _ in range(3):
                m = near.copy()
                m[1:] |= near[:-1]; m[:-1] |= near[1:]; m[:, 1:] |= near[:, :-1]; m[:, :-1] |= near[:, 1:]
                near = m
            free = ~near
            off = float(np.abs(plain - below)[free].max()) if free.any() else 0.0
            check(free.any() and off < 2e-3 * max(peak, 1.0),
                  "the passes below show where %s has nothing (%.0f%% of the image): max |difference| %.2g" % (
                      front.name, 100 * free.mean(), off))
    win.view_box.setCurrentIndex(3)
    spin(0.1)
    shot("2_difference")
    win.view_box.setCurrentIndex(0)

    if "comp" in a.checks:
        # 2. a comp change, then onto the light
        means = {}
        for r in win.live_runs():
            for g, v in r.images["groups"].items():
                means[g] = means.get(g, 0.0) + float(v.mean())
        domes = {g for g, paths in win.groups for p in paths if stage.GetPrimAtPath(p).GetTypeName() == "DomeLight"}
        group = a.group or max((g for g in means if g != comp.OTHER and g not in domes), key=lambda g: means[g])
        rows = [win.rows[r.name, group] for r in win.runs]      # the same in every pass
        t0 = time.perf_counter()
        for row in rows:
            row.spin.setValue(1.0)
        win.recompute()
        ms = 1000 * (time.perf_counter() - t0)
        adjusted = image(0)
        change = float(np.abs(adjusted - plain).mean())
        check(change > 1e-4, "+1 stop on %s changes the comp without a render (mean change %.4f, %.0f ms)" % (group, change, ms))
        shot("3_adjusted")
        win._set_wipe(2)
        spin(0.1)
        shot("4_wipe")
        win._set_wipe(0)

        win.to_light(win.runs[0].name, group)
        jumps = []
        t = time.time()

        def watch():
            img = win._image(0, {})
            # The first images of the new render are noisy: compare overall brightness.
            jumps.append(abs(float(img.mean()) - float(adjusted.mean())))
            return converged() and not win.carry
        check(spin(until=watch), "the render with the light changed arrived (%.1f s)" % (time.time() - t))
        after = image(2)
        # Two renders of the same thing differ by noise; the comp result is the
        # first render's noise scaled, so compare 8x8 block means.
        bd = np.abs(blocks(after) - blocks(adjusted))
        rel = bd.mean() / max(float(blocks(after).mean()), 1e-6)
        check(rel < 0.02, "comp +1 stop equals the render after To light: mean block difference %.2g%% of the mean" % (100 * rel))
        worst = max(jumps) / max(float(adjusted.mean()), 1e-6)
        check(worst < 0.05, "no jump while it arrived: the comp's brightness stayed within %.1f%% of the adjusted image's" % (100 * worst))
        check([r.layer.stops for r in rows] == [0.0] * len(rows), "the group's comp exposure is back at 0 in every pass")
        shot("5_to_light")

        # 3. passes in and out
        if len(win.runs) > 1:
            win.pass_rows[win.runs[0].name].on.setChecked(False)
            spin(0.5)
            check(win.runs[0].session is None, "unticking %s stops its server" % win.runs[0].name)
            check(spin(until=converged), "the passes left converge again")
            shot("6_without_front")
            win.pass_rows[win.runs[0].name].on.setChecked(True)
            check(spin(until=converged), "ticking it again brings it back")
            back = image(2)
            bd = np.abs(blocks(back) - blocks(after))
            check(bd.mean() / max(float(blocks(after).mean()), 1e-6) < 0.02, "and the comp is the same as before")

    if "split" in a.checks:
        group = a.group or win.groups[0][0]
        whole = {r.name: r.images["groups"][group].copy() for r in win.live_runs()}
        before = image(0)
        for p in win.runs:
            win.split_group(p.name, group, True)
        keys = [(group, p) for p, _ in comp.PARTS]
        check(np.array_equal(image(0), before), "splitting %s keeps the picture until the parts arrive" % group)

        def split_done():
            return converged() and all(k in r.images["groups"] for r in win.live_runs() for k in keys)
        t = time.time()
        check(spin(until=split_done), "the parts of %s arrived (%.1f s)" % (group, time.time() - t))
        off = 0.0
        for r in win.live_runs():
            got = sum(r.images["groups"][k] for k in keys)
            off = max(off, float(np.abs(blocks(got) - blocks(whole[r.name])).max()))
            print("      pass %s: %s" % (r.name, ", ".join("%s %.4f" % (k[1], r.images["groups"][k].mean()) for k in keys)))
        check(off < 1e-2 * max(peak, 1.0), "the parts add up to the light: max block difference %.2g" % off)
        d = float(np.abs(image(1) - image(2)).max())
        check(d < 2e-3 * max(peak, 1.0), "the comp with a split light still equals the beauty: max |difference| %.2g" % d)
        same = image(0)
        r = win.live_runs()[0]
        row = win.rows[r.name, group, "Diffuse"]
        row.spin.setValue(1.0)
        # Only where the front pass is alone is the answer one image; check the sum directly.
        want = comp.reconstruct(r.images["groups"], {}) + r.images["groups"][group, "Diffuse"]
        got = comp.reconstruct(r.images["groups"], win.state.gains(r.name))
        check(np.abs(got - want).max() < 1e-4, "+1 stop on its diffuse adds the diffuse once more")
        check(float(np.abs(image(0) - same).mean()) > 1e-4, "and the picture changes")
        shot("7_split")
        row.spin.setValue(0.0)
        win.toggle_solo(row.key)
        got = comp.reconstruct(r.images["groups"], win.state.gains(r.name))
        check(np.array_equal(got, r.images["groups"][group, "Diffuse"]), "solo on a part leaves only that part")
        shot("8_solo_part")
        win.toggle_solo(row.key)
        for p in win.runs:
            win.split_group(p.name, group, False)
        check(spin(until=lambda: converged() and all(group in r.images["groups"] for r in win.live_runs())),
              "joined again")

    if "save" in a.checks:
        import OpenImageIO as oiio
        from punk_manager import exrmeta
        win.rows[win.runs[0].name, a.group or win.groups[0][0]].spin.setValue(0.5)
        path = os.path.join(os.path.dirname(os.path.abspath(a.shot)), "comp_check.%d.exr" % os.getpid())
        try:
            check(win.save_comp(path) == path, "saved an EXR")
            inp = oiio.ImageInput.open(path)
            px = np.asarray(inp.read_image(oiio.FLOAT))
            spec = inp.spec()
            inp.close()
            want = image(0)
            err = float((np.abs(px[..., :3] - want) / np.maximum(want, 1e-3)).max())
            check(px.shape[2] == 4 and str(spec.format) == "half" and err < 1e-3,
                  "it is the linear comp, half float RGBA: max relative difference %.2g" % err)
            chroma = spec.getattribute("chromaticities")
            check(chroma and np.allclose(chroma, comp.CHROMATICITIES[win.space]), "its header says the colour space (%s)" % win.space)
            # Rec.709's red, middle grey and white, written in ACEScg, on an sRGB display.
            patch = np.array([[[0.6131, 0.0702, 0.0206], [0.18, 0.18, 0.18], [1, 1, 1]]], np.float32)
            got = comp.to_display(patch, 0.0, "ACEScg")[0].astype(int)
            check(np.abs(got - [[255, 0, 0], [118, 118, 118], [255, 255, 255]]).max() <= 2,
                  "ACEScg red, grey and white display as they should: %s" % got.tolist())
            # What the window shows: the table while things change, then the exact view.
            look = win.displays.look
            check(look.view.startswith("ACES 2.0 - SDR") and win.look_button.text() == look.view, "it shows %s" % look.view)
            win.dirty = True
            win.pump()
            quick, was_exact = win.shown["display"], win.shown["exact"]
            check(not was_exact and spin(until=lambda: win.shown["exact"], timeout=5), "the exact view follows the quick one")
            r0 = win.live_runs()[0]
            r0.msg["converged"] = False
            win.dirty = True
            spin(0.5)
            held = not win.shown["exact"]
            r0.msg["converged"] = True
            win.dirty = True
            check(held and spin(until=lambda: win.shown["exact"], timeout=5), "but not while a pass renders")
            full = win.shown["display"]
            off = np.abs(full.astype(int) - quick.astype(int)).max(axis=2)
            check(np.array_equal(full, look.rgb8(want)) and off.mean() < 1 and np.percentile(off, 99) <= 4,
                  "quick against exact: %.2f of 255 on average, 99%% within %d, worst %d" % (
                      off.mean(), np.percentile(off, 99), off.max()))
            shot("9_aces2")
            plain_view = next(v for v in win.displays.views(look.display) if v == "Un-tone-mapped")
            next(x for x in win.look_menu.actions() if x.text() == plain_view).trigger()
            spin(0.3)
            check(win.look_button.text() == plain_view and win.shown["exact"]
                  and [x.text() for x in win.look_menu.actions() if x.isChecked()] == [plain_view]
                  and np.abs(win.shown["display"].astype(int) - comp.to_display(want, 0.0, win.space)).max() <= 2,
                  "the menu switches to %s, the same as the old plain sRGB" % plain_view)
            shot("10_untonemapped")
            check(np.array_equal(image(0), want), "the linear comp doesn't depend on the view")
            m = exrmeta.read(path)
            check([p["name"] for p in m["passes"]] == [r.name for r in win.live_runs()]
                  and m["comp"]["passLayers"][win.runs[0].name], "it holds the passes and the comp settings")
            import subprocess
            blank = os.path.join(os.path.dirname(path), "comp_check_rebuild.usda")
            shutil.copy(a.shot, blank)
            made = [blank, cfgmod.lighting_layer_path(cfg, blank)]
            q = subprocess.run([sys.executable, "-m", "punk_manager", "rebuild", path, "--shot", blank],
                               capture_output=True, text=True, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            check(q.returncode == 0 and all("added pass %s" % r.name in q.stdout for r in win.live_runs()),
                  "rebuild makes its passes again")
            if q.returncode:
                print(q.stdout + q.stderr)
            for f in made:
                if os.path.exists(f):
                    os.unlink(f)
        finally:
            if os.path.exists(path):
                os.unlink(path)
finally:
    win.close()
    qapp.processEvents()
    shutil.move(backup, lpath)
    if os.path.exists(state_path):
        os.unlink(state_path)
    if os.path.exists(state_path + ".comp_check"):
        os.rename(state_path + ".comp_check", state_path)
print("comp_check: %s" % ("%d failed" % len(fails) if fails else "all passed"))
sys.exit(1 if fails else 0)
