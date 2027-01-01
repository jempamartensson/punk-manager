"""The comp: the image rebuilt from a pass's light-group AOVs, with the
artist's adjustments, and passes laid over each other (ARCHITECTURE.md 3.9, 4.3).

No Qt and no USD here: arrays in, arrays out, so it can be checked on its own.
Everything is linear scene-referred RGB, float32, rows top-down.
"""
import json
import os

import numpy as np

# The renderer's RGB (its "working space") -> linear Rec.709, the display's.
# ACEScg (AP1, D60) with Bradford adaptation to D65.
TO_REC709 = {
    "ACEScg": np.array([[1.70505, -0.62179, -0.08326],
                        [-0.13026, 1.14080, -0.01055],
                        [-0.02400, -0.12897, 1.15297]], np.float32),
    "Rec.709": None,
}
CHROMATICITIES = {  # for EXR headers: red, green, blue, white as x, y
    "ACEScg": (0.713, 0.293, 0.165, 0.830, 0.128, 0.044, 0.32168, 0.33767),
    "Rec.709": (0.64, 0.33, 0.30, 0.60, 0.15, 0.06, 0.3127, 0.3290),
}

OTHER = "other"   # light that belongs to no group (punkray:lightgroupOther)


# What a light's image can be split into: (name shown, the renderer's light-path
# AOV). A path belongs to the first thing it meets, so the parts of a light add
# up to the light.
PARTS = (("Diffuse", "anyDiffuse"), ("Specular", "specular"), ("Refraction", "transmission"),
         ("Volume", "volume"), ("Seen directly", "directEmission"))


def working_space(cfg):
    """The colour space of the images a pass's server makes. Punk Ray works in
    ACEScg unless pbrt:workingSpace says otherwise; others are taken as Rec.709."""
    if (cfg.get("renderer") or "Punk Ray") != "Punk Ray":
        return "Rec.709"
    settings = dict(cfg.get("rendererSettings") or {}, **((cfg.get("serve") or {}).get("settings") or {}))
    name = str(settings.get("pbrt:workingSpace", "acescg")).lower()
    return "Rec.709" if name in ("lin_rec709", "lin_srgb", "srgb", "rec709") else "ACEScg"


class Layer:
    """One light group in the comp, or (part=True) one part of it. A group's
    image is stored under its name, a part's under (group, part name)."""

    def __init__(self, name, lights=(), part=False):
        self.name = name
        self.split = False           # its parts are separate layers
        self.parts = {} if part else {p: Layer(p, part=True) for p, _ in PARTS}
        self.lights = list(lights)   # the light prims in the group
        self.stops = 0.0             # exposure added in the comp
        self.tint = (1.0, 1.0, 1.0)
        self.on = True
        self.solo = False

    def adjusted(self):
        return (self.stops != 0.0 or tuple(self.tint) != (1.0, 1.0, 1.0) or not self.on or self.solo
                or (self.split and any(p.adjusted() for p in self.parts.values())))

    def reset(self):
        self.stops, self.tint, self.on, self.solo = 0.0, (1.0, 1.0, 1.0), True, False
        for p in self.parts.values():
            p.reset()

    def soloed(self):
        return self.solo or (self.split and any(p.solo for p in self.parts.values()))

    def gain(self):
        k = 2.0 ** self.stops
        return tuple(k * t for t in self.tint)

    def to_json(self):
        d = {"stops": self.stops, "tint": list(self.tint), "on": self.on, "solo": self.solo}
        if self.parts:
            d["split"] = self.split
            d["parts"] = {n: p.to_json() for n, p in self.parts.items() if p.adjusted()}
        return d

    def from_json(self, d):
        self.stops = float(d.get("stops", 0.0))
        self.tint = tuple(float(v) for v in d.get("tint", (1, 1, 1)))[:3]
        self.on = bool(d.get("on", True))
        self.solo = bool(d.get("solo", False))
        self.split = bool(d.get("split", False)) and bool(self.parts)
        for n, pd in (d.get("parts") or {}).items():
            if n in self.parts:
                self.parts[n].from_json(pd)


class State:
    """What the artist set in the comp. Each pass (render layer) has its own
    set of layers, one for every light group."""

    def __init__(self):
        self.sets = {}        # pass name -> {group name: Layer}, in the order shown
        self._kept = {}       # the same as read from the file, until set_groups
        self._shared = {}     # group name -> settings, from a file older than the sets: every pass starts with them
        self.passes = {}      # pass name -> {"on": bool, "solo": bool, "in": frame, "out": frame,
                              #  "film": {"on", "film", "print"}, "denoise": {"on"}}: the effects on it alone
        self.work = None      # (first, last) frame that is played; None: the whole shot
        self.opened = None    # the keys of the open rows of the timeline; None: never chosen
        self.denoise = False  # the comp window shows denoised pictures
        self.camera = ""      # the one picked in the comp window's menu
        self.lock_view = False    # the mouse doesn't move the view away from the camera
        self.workspace = "Light"  # the set of panels shown
        self.look = {}        # the chosen {"film", "print"} or {"display", "view"}; empty: never chosen

    def set_groups(self, groups, names):
        """groups: [(name, [light paths])], names: the passes. Keeps the settings of groups that stay."""
        before, self.sets = self.sets, {}
        for p in names:
            old, kept, self.sets[p] = before.get(p, {}), self._kept.get(p, self._shared), {}
            for name, lights in list(groups) + [(OTHER, [])]:
                layer = old.get(name)
                if layer is None:
                    layer = Layer(name)
                    if p not in before and name in kept:
                        layer.from_json(kept[name])
                layer.lights = list(lights)
                self.sets[p][name] = layer

    def every(self, group=None):
        """The layers of all passes, or those of one group."""
        return [l for s in self.sets.values() for g, l in s.items() if group in (None, g)]

    def gains(self, name, adjusted=True):
        """A pass's RGB multipliers (None: left out) by group name and by (group, part).
        Both are always there: after a split or a join, the images of the
        other kind are still shown until the servers have rendered the new one."""
        layers = self.sets[name]
        solo = adjusted and any(l.soloed() for l in layers.values())
        out = {}
        for name, l in layers.items():
            if not adjusted:
                g = (1.0, 1.0, 1.0)
            elif not l.on or (solo and not l.soloed()):
                g = None
            else:
                g = l.gain()
            out[name] = g
            part_solo = any(p.solo for p in l.parts.values())
            for pname, p in l.parts.items():
                if g is None or not adjusted or not l.split:
                    out[name, pname] = g
                elif not p.on or (part_solo and not p.solo):
                    out[name, pname] = None
                else:
                    out[name, pname] = tuple(a * b for a, b in zip(g, p.gain()))
        return out

    def images(self, name):
        """The images the comp needs of a pass: group names, and (group, part) for split ones."""
        out = []
        for name, l in self.sets[name].items():
            out += [(name, p) for p in l.parts] if l.split else [name]
        return out

    def to_json(self):
        out = {"passLayers": {p: {n: l.to_json() for n, l in s.items() if l.adjusted() or l.split} for p, s in self.sets.items()},
               "passes": self.passes}
        if self.work:
            out["workArea"] = list(self.work)
        if self.opened is not None:
            out["opened"] = sorted(list(k) for k in self.opened)
        if self.denoise:
            out["denoise"] = True
        if self.lock_view:
            out["lockView"] = True
        if self.camera:
            out["camera"] = self.camera
        if self.workspace != "Light":
            out["workspace"] = self.workspace
        if self.look:
            out["look"] = self.look
        return out

    def trimmed(self, name, frame):
        """Is the frame outside the layer's bar?"""
        p = self.passes.get(name, {})
        return frame is not None and not p.get("in", frame) <= frame <= p.get("out", frame)

    def pass_shown(self, name, frame=None):
        solo = any(p.get("solo") for p in self.passes.values())
        p = self.passes.get(name, {})
        if self.trimmed(name, frame):
            return False
        return bool(p.get("solo")) if solo else p.get("on", True)

    def is_adjusted(self):
        return any(l.adjusted() for l in self.every())

    # -- kept next to the lighting layer ------------------------------------
    def save(self, path):
        data = self.to_json()
        tmp = path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, path)

    def load(self, path):
        try:
            with open(path) as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        self._shared = dict(data.get("layers") or {})
        self._kept = dict(data.get("passLayers") or {})
        work, opened = data.get("workArea"), data.get("opened")
        self.work = tuple(float(v) for v in work) if work else None
        self.opened = {tuple(k) for k in opened} if opened is not None else None
        self.passes = dict(data.get("passes") or {})
        self.look = dict(data.get("look") or {})
        self.denoise = bool(data.get("denoise"))
        self.camera = str(data.get("camera") or "")
        self.lock_view = bool(data.get("lockView"))
        self.workspace = str(data.get("workspace") or "Light")


def state_path(lighting_path):
    """Where a shot's State is kept: beside its lighting layer."""
    return os.path.splitext(lighting_path)[0] + ".comp.json"


def reconstruct(groups, gains):
    """The sum of a pass's group images, each times its gain.
    groups: {name: (h, w, 3) array}; gains: {name: (r, g, b) or None}."""
    out = None
    for name, img in groups.items():
        g = gains.get(name, (1.0, 1.0, 1.0))
        if g is None:
            continue
        if out is None:
            out = np.zeros(img.shape, np.float32)
        if g == (1.0, 1.0, 1.0):
            out += img
        elif g[0] == g[1] == g[2]:
            out += img * np.float32(g[0])
        else:
            out += img * np.asarray(g, np.float32)
    if out is None:
        any_img = next(iter(groups.values()))
        out = np.zeros(any_img.shape, np.float32)
    return out


def fit(img, height, width):
    """Nearest-neighbour resize: a pass that is at drag resolution for a
    moment still lines up with the others."""
    h, w = img.shape[:2]
    if (h, w) == (height, width):
        return img
    ys = (np.arange(height) * h // height).clip(0, h - 1)
    xs = (np.arange(width) * w // width).clip(0, w - 1)
    return img[ys][:, xs]


def over(stack):
    """stack: [(rgb, alpha)] front first, rgb premultiplied by alpha (what a
    renderer gives when escaped camera rays are black). Returns (rgb, alpha)."""
    if not stack:
        return None, None
    h, w = stack[0][0].shape[:2]
    rgb = np.zeros((h, w, 3), np.float32)
    alpha = np.zeros((h, w), np.float32)
    for c, a in stack:
        c, a = fit(c, h, w), fit(a, h, w)
        if not alpha.any():       # the front pass: nothing over it yet
            rgb += c
            alpha += a
            continue
        if alpha.min() >= 1.0:    # fully covered already
            break
        k = 1.0 - alpha
        rgb += c * k[..., None]
        alpha += a * k
    return rgb, alpha


def fix_empty(rgba, prim_ids):
    """Alpha for pixels nothing covers. pbrt doesn't send image tiles that are
    all zero and HdPunkRay starts its alpha at 1, so fully empty tiles arrive
    opaque (Punk Ray's FIX.md, entry 2). A pixel with no prim, no light and
    alpha 1 is one of those. Changes and returns rgba."""
    empty = (prim_ids < 0) & (rgba[..., 3] >= 1.0) & ~rgba[..., :3].any(axis=2)
    rgba[..., 3][empty] = 0.0
    return rgba


def opaque_background(rgba, prim_ids):
    """True when a pass has pixels without a prim that are still opaque: the
    renderer shows the dome to the camera, so the pass hides those below."""
    return bool(((prim_ids < 0) & (rgba[..., 3] >= 1.0)).any())


def difference(a, b, threshold=0.01):
    """|a - b| relative to the pixel's value, as a heat map, with statistics.
    For beauty against its unadjusted reconstruction this should be black."""
    d = np.abs(a - b).max(axis=2)
    ref = np.maximum(np.maximum(a.max(axis=2), b.max(axis=2)), 1e-3)
    rel = d / ref
    stats = {"max": float(d.max()), "mean": float(d.mean()),
             "relMax": float(rel.max()), "relMean": float(rel.mean()),
             "over": float((rel > threshold).mean()), "threshold": threshold}
    return heat(rel / (10 * threshold)), stats


def heat(x):
    """0..1 -> black, blue, red, yellow, white. Already display values."""
    x = np.clip(x, 0.0, 1.0)
    r = np.clip(3 * x - 1, 0, 1)
    g = np.clip(3 * x - 2, 0, 1)
    b = np.clip(np.where(x < 1 / 3, 3 * x, 2 - 3 * x), 0, 1) + np.clip(3 * x - 2, 0, 1)
    return np.stack([r, g, np.clip(b, 0, 1)], axis=2).astype(np.float32)


def write_exr(path, rgb, alpha, meta=None, space="Rec.709"):
    """The comp as a half-float EXR: linear, premultiplied RGBA. A space that
    isn't a colour (film layers) gets no chromaticities."""
    try:
        import OpenImageIO as oiio
    except ImportError:
        raise RuntimeError("saving an EXR needs OpenImageIO's Python module")
    from . import exrmeta
    h, w = rgb.shape[:2]
    spec = oiio.ImageSpec(w, h, 4, oiio.HALF)
    spec.attribute("compression", "zip")
    if space in CHROMATICITIES:
        spec.attribute("chromaticities", oiio.TypeDesc("float[8]"), CHROMATICITIES[space])
    if meta:
        spec.attribute(exrmeta.KEY, json.dumps(meta, sort_keys=True))
    pixels = np.ascontiguousarray(np.concatenate([rgb, alpha[..., None]], axis=2).astype(np.float32))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp.exr"
    out = oiio.ImageOutput.create(tmp)
    ok = out and out.open(tmp, spec) and out.write_image(pixels)
    ok = bool(out and out.close() and ok)
    if not ok:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise RuntimeError("could not write %s: %s" % (path, out.geterror() if out else oiio.geterror()))
    os.replace(tmp, path)


def from_display(code, space="Rec.709"):
    """What to_display shows as these sRGB values (0 to 1)."""
    x = np.where(code <= 0.04045, code / 12.92, np.power((np.maximum(code, 0.0) + 0.055) / 1.055, 2.4))
    if TO_REC709[space] is not None:
        x = np.maximum(x @ np.linalg.inv(TO_REC709[space]).T, 0.0)
    return x.astype(np.float32)


def to_display(rgb, exposure=0.0, space="Rec.709"):
    """Linear scene-referred RGB -> 8-bit sRGB, no tone mapping: what the windows
    show without OpenColorIO (display.py)."""
    x = rgb if exposure == 0.0 else rgb * np.float32(2.0 ** exposure)
    if TO_REC709[space] is not None:
        x = x @ TO_REC709[space].T
    x = np.clip(x, 0.0, 1.0)
    x = np.where(x <= 0.0031308, 12.92 * x, 1.055 * np.power(x, 1 / 2.4) - 0.055)
    return np.ascontiguousarray((x * 255.0 + 0.5).astype(np.uint8))
