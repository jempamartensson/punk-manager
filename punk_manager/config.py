"""Per-shot configuration: cache parts, renderer, camera, output paths.

Looked up in this order:
  1. an explicit --config path
  2. punk_manager.json next to the shot file
  3. the defaults below
"""
import copy
import json
import os

DEFAULTS = {
    # Cache parts: each part is one or more prim paths whose payloads load and
    # unload together. A lighter works part by part when the full layout does
    # not fit in memory.
    "parts": {
        "bg": {"name": "Background", "paths": ["/World/Set"]},
        "mg": {"name": "Midground", "paths": ["/World/Chars"]},
        "fg": {"name": "Foreground", "paths": ["/World/FX"]},
    },
    # Memory budget in GB, used for warnings in the panel.
    "memoryBudgetGB": 64,
    # Command used to render a pass. usdrecord ships with USD; in a Houdini
    # install use e.g. ["hython", "$HFS/bin/usdrecord"].
    "usdrecord": ["usdrecord"],
    # Folder holding the USD build's pxr package. Empty means <prefix>/lib/python
    # next to usdview/usdrecord on PATH (see usdenv.py).
    "usdPythonPath": "",
    # Hydra renderer for usdrecord --renderer (display name, e.g. "GL",
    # "Embree", "PunkRay"). Empty means usdrecord's default.
    "renderer": "",
    # Profiling only (profile --imaging): Python that runs the probe, e.g.
    # ["$HFS/bin/hython"] to use Houdini's delegates (Cycles, Karma, PunkRay),
    # and renderer settings for it, e.g. {"cycles:samples": 1}. Settings make
    # the probe drive UsdImagingGL.Engine directly (timing only, no image).
    "probePython": [],
    "rendererSettings": {},
    # Render servers (punk-manager serve / view; see serve.py and the README):
    # "hfs", "pluginPath", "device", "settings", "aovs", "inProcess", "binary".
    "serve": {},
    # Colours on screen (display.py): an OCIO config ($OCIO comes first; empty means
    # Houdini's), and the display and view to start with, by the names in it. Empty
    # means the config's default display, and its ACES 2.0 SDR view if it has one.
    "ocio": "",
    "ocioDisplay": "",
    "ocioView": "",
    # Film looks (film.py): Punk Ray's tools/filmsim folder. Empty: looked for next to
    # the renderer's build.
    "filmSim": "",
    # Denoising in the comp window (denoise.py): OpenImageDenoise's library or its
    # folder. Empty: the one Punk Ray uses.
    "oidn": "",
    # Camera prim path. Empty means usdview's current camera, else usdrecord's default.
    "camera": "",
    "imageWidth": 1920,
    # Extra UsdGeom purposes to render (usdrecord --purposes). Final renders
    # want "render" (e.g. ALab's fur and cloth); usdrecord's own default is
    # "proxy", which draws the light stand-ins instead.
    "purposes": ["render"],
    # Output folder, relative to the shot file.
    "outputDir": "renders",
    # Lighting layer file name, relative to the shot file. {stem} = shot file stem.
    "lightingLayer": "{stem}_lighting.usda",
    # Optional external image viewer for finished renders, e.g. ["mplay"], ["djv"], ["rv"].
    "imageViewer": [],
}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k != "parts":
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_config(shot_path, explicit=None):
    path = explicit
    if not path and shot_path:
        cand = os.path.join(os.path.dirname(os.path.abspath(shot_path)), "punk_manager.json")
        if os.path.exists(cand):
            path = cand
    over = {}
    if path:
        with open(path) as fh:
            over = json.load(fh)
    cfg = _merge(DEFAULTS, over)
    cfg["_source"] = path or "<defaults>"
    return cfg


def shot_stem(shot_path):
    return os.path.splitext(os.path.basename(shot_path))[0]


def lighting_layer_path(cfg, shot_path):
    name = cfg["lightingLayer"].format(stem=shot_stem(shot_path))
    return os.path.join(os.path.dirname(os.path.abspath(shot_path)), name)


def output_dir(cfg, shot_path):
    d = cfg["outputDir"]
    if not os.path.isabs(d):
        d = os.path.join(os.path.dirname(os.path.abspath(shot_path)), d)
    return d


def usdrecord_cmd(cfg):
    return [os.path.expandvars(x) for x in cfg["usdrecord"]]
