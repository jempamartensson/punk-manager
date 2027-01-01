# Punk-Manager

A USD lighting app. **Step 1 is a usdview test bed:** a usdview plugin plus a
command line, to prove the workflow and find out where time and memory
actually go before building the real app.

## What's here

| | |
|---|---|
| `punk-manager usdview SHOT` | usdview with a **Punk-Manager** menu and dock panel; the stage opens unloaded |
| `punk-manager profile SHOT` | times stage open, each part's load, geometry read, and memory; `--trace` writes a Chrome trace; `--render` renders each part with usdrecord; `--imaging` splits a Storm frame per part into compose / UsdImaging populate / Hydra sync / GPU commit (textures) / draw, one process per part |
| `punk-manager pass list/add/rm` | edit passes on the lighting layer without a UI |
| `punk-manager render SHOT` | render passes, one population-masked usdrecord process each, then comp them |
| `punk-manager serve SHOT --pass NAME` | a **render server** for one pass: Punk Ray holds the scene, edits come in over a socket, images go out through shared memory |
| `punk-manager app SHOT` | the main window: live passes over each other, light groups with exposure and tint in the comp |
| `punk-manager view SHOT --pass NAME` | a window on a pass's render server: save the lighting layer and the image follows; drag to tumble |
| `punk-manager meta IMAGE` | show the USD context stored with a render |
| `punk-manager rebuild IMAGE...` | recreate the passes on the lighting layer from renders alone |
| `punk-manager test-shot DIR` | a test shot split into Background / Midground / Foreground payloads |

### The panel (usdview › Punk-Manager › Show Panel)
- **Cache parts:** load or unload Background / Midground / Foreground (payload
  groups from `punk_manager.json`), with usdview's memory against a budget.
- **Render passes:** `UsdRenderPass` prims on the lighting layer, built from the
  current prim selection. The top of the list composites over the ones below,
  and a new pass goes on top (so building background → midground → foreground
  stacks them in the right order).
- **Lights:** exposure as a default value, or keyed at the current frame.
- **Render:** each pass runs in its own `usdrecord` process with a population
  mask (its prims + lights + camera), so the render process only composes
  that pass's part. USD metadata goes into the EXR header (or a
  `.punk.json` sidecar), then multiple passes are composited to `renders/comp/`.

## Setup

Needs a USD build with usdview and usdrecord on `PATH` (PySide6 or PySide2).
`punk-manager` puts that build's `lib/python` first (found next to
`usdview`/`usdrecord` on `PATH`, or set `PUNK_USD_PYTHONPATH` / `"usdPythonPath"`),
so a pip `usd-core` in `~/.local` can't shadow it; see `punk_manager/usdenv.py`.
OpenImageIO (Python module or `oiiotool`) is optional; without it, metadata
goes to sidecars only and there's no comp.

```sh
cd ~/dev/punk-manager
pip install -e .            # or just: python -m punk_manager ...
punk-manager test-shot /tmp/pm --heavy 2000        # with rez: rez env punk_manager -- punk-manager ...
punk-manager profile /tmp/pm/shot_010.usda --trace /tmp/pm/trace.json
punk-manager usdview /tmp/pm/shot_010.usda
```

The part-by-part workflow, in usdview:
1. Punk-Manager › Show Panel. Load **Background**, select `/World/Set`,
   **New from selection** → pass `background`. **Render selected**.
2. Unload Background, load **Midground**, select `/World/Chars/Rover`, make
   pass `midground`, render. Same for Foreground.
3. **Render all** renders every pass and writes `renders/comp/comp.1001.exr`.
   Set `"imageViewer": ["mplay"]` (or `djv`, `rv`) to open it automatically.

A render process composes its own masked stage, so it doesn't need the part
loaded in usdview. When memory is tight, unload the part in usdview before
rendering so the two processes don't hold the same geometry.

### The main window (comp)

```sh
export HOUDINI_PATH="$HOME/dev/pbrt_hydra/houdini;&"
punk-manager app /tmp/pm/shot_010.usda        # --pass NAME to start with only that one, --device gpu
```

The window has two workspaces, in the top bar. **Light** has the cameras at the left, the picture, the
properties, and the render layers and effects with their timeline at the bottom. **Animate** has a taller timeline, with the cameras
in it too. The three buttons beside Save EXR show or hide a panel. Rest the pointer on anything for what it does;
everything else is in the menu under *Punk-Manager*. The look is Punk UI (`~/dev/punk-ui`), in IBM Plex Sans:
`sudo apt install fonts-ibm-plex`. The timeline follows EffectCraft's. Check: `tests/workspaces.py`.

**The timeline** has a row for each render layer (a pass), front first; each that is on has its own render server. A render
layer opens to its lights, a light to groups of values, a group to the values.

- **Each render layer has its own exposure, tint, solo and eye for every light.** They change the picture without a render.
  The values of a light itself (under *Light* and *Transform*) are the same in all render layers, and are rendered.
- Blue numbers are dragged sideways (Shift: faster, Ctrl: finer) or clicked to type. A right-click has Solo, and for a light
  Split into parts (diffuse, specular, refraction, volume and what is seen directly), To light and Reset.
- **Effects** (Film, Denoise) are rows above what they change. The two at the top are for the whole picture. *Add effect*, or a
  right-click on a render layer, puts one right above that layer, and it changes only that layer. The blue name on a Film row
  chooses the stock and the print; Del takes the row away. While the whole picture has an effect, the same one on a layer waits.
  Grain, halation and sharpness need the Film at the top. Check: `tests/effects.py`.
- **Bars:** drag an end to trim a render layer, or Alt+[ and Alt+] for this frame. Outside its bar it isn't in the picture.
- **Keys** are diamonds: click one to go to its frame, drag it to move it, J and K for the one before and after.
- **Zoom** with the bar on top, the slider at the bottom or Ctrl and the wheel; Shift and the wheel moves along.
- **Play** with Space. It plays the work area, the bar under the frame numbers: drag its ends, or B and N for this frame.
  Each frame waits for its first image from every render layer.

**Properties** shows the selected layer. For a light, *In the comp* changes the picture without a render, and **To light**
moves that onto the light and renders it; the other render layers get the opposite, so they look the same. Below are the light's own settings: exposure, intensity, colour, temperature,
shape and transform. They are written to the lighting layer and rendered; Ctrl+Z takes them back. Check:
`tests/light_edit.py`. The diamond beside a setting sets a **key** on this frame or takes it away; an animated setting gets
a key with every change.

Double-click a **camera** to look through it, without starting a server again. It is remembered per shot (`--camera` goes
before that). An orange border shows that the view was moved away from the camera; R goes back. The **padlock** on its
row opens the camera itself: the border is red and moving the view moves the camera, saved in the lighting layer. Its
properties have depth of field and focus. `punk-manager render` doesn't use the choice: that takes `--camera`, or
`"camera"` in `punk_manager.json`. Checks: `tests/camera_menu.py`, `tests/camera_move.py`, `tests/camera_dof.py`.

**Under the picture** are the image shown (the comp, the comp without your changes, the renderer's beauty and two difference
views; beauty − unadjusted should be black), the **wipe** between two of them, the frame, the view's exposure and its
colours. Left and Right step a frame (Shift: ten), Home and End go to the first and last. Check: `tests/frames.py`. Mouse
and keys are as in `view` below, plus `1`–`5` for the images and `F5` for new servers. **Save EXR** (Ctrl+S) writes the
linear comp to `renders/live_comp/`, a new version each time. Comp settings are saved next to the lighting layer
(`*.comp.json`).

Laying passes over each other needs Punk Ray patch 196 or later (a dome the camera doesn't see); on
an older one the front pass covers the rest and a note over the picture says so. Checks: `tests/comp_check.py SHOT`, and
`tests/comp_flicker.py SHOT` for steady brightness while edits render on a busy machine.

The **colour** button under the picture picks how the picture is shown: the views of an OpenColorIO config, ACES 2.0 SDR
first. The config is `$OCIO`, else `"ocio"` in `punk_manager.json`, else Houdini's. `"ocioDisplay"` and
`"ocioView"` set what it starts with, for example `"Display P3 - Display"` for a P3 monitor. While
something changes or renders, ACES views are drawn through a table, mostly within one 8-bit step; the
exact picture follows when the render is done. Saved EXRs stay linear. Check: `tests/display_check.py`.

**Film** is in the same menu and a layer in the list (Punk Ray only). A film stock is rendered, so picking one starts new servers and the
old picture stays until every pass is on it; the **Print** it is shown on changes without a render. The stocks
are those in `$PUNKRAY_FILM_DIR` and Punk Ray's own synthetic ones. The looks are made by Punk Ray's
`tools/filmsim`; set `"filmSim"` to that folder if the app doesn't find it. On film, a tint in the comp (≈) is only
roughly what the light would do, and Save EXR writes the film's layer exposures (`live_comp.film.*`), which
need the film look to be seen right. Grain, halation and sharpness aren't shown. The choice is kept with the
comp settings, not in the shot. Checks: `tests/film_app.py`, `tests/film_groups.py`.

**Denoise** (D; Punk Ray only) shows the comp denoised, from the first samples on, and is remembered per shot. It
renders nothing new, and the difference views stay as rendered. Fine detail can be smoothed away until more
samples are in. Save EXR then also writes a `.denoised.exr`, which Develop uses. The library is Punk Ray's
OpenImageDenoise (`"oidn"` names another). Check: `tests/denoise_check.py`.

**Develop** (Ctrl+D, on film) saves the comp and develops it with grain, halation and sharpness, as an ACEScg EXR and a
PNG next to it. The still stays on screen until something changes, or Esc. `punk-manager develop FILE.exr` does the
same for saved ones, with options. Check: `tests/develop_check.py`.

### Live rendering (render servers)

```sh
export HOUDINI_PATH="$HOME/dev/pbrt_hydra/houdini;&"   # where HdPunkRay's usd_plugins are
punk-manager serve --build                              # once: builds serve/ against $HFS
punk-manager view /tmp/pm/shot_010.usda --pass midground
```

`view` starts `punk-serve` for the pass (the pass's prims, lights and camera, as `render`
masks them) and shows its image. Whenever the lighting layer's file changes it is sent to the
server: edit a light in the panel with **Live** on (Render passes box; it opens this window
for the selected pass and saves the layer as you edit), in a text editor, or from a script.
Left drag orbits, middle drag pans, the wheel dollies (at a third of the size while dragging),
`R` goes back to the camera prim, `+`/`-` change the view's exposure. The status line shows
the time from the last edit to the first image that includes it.

`punk-serve` is a C++ program that links the Houdini install's USD, so the app itself can run
on any USD build. A server that crashes takes nothing with it: the window keeps the last
image, starts a new server, gives it the lighting layer and camera again and carries on
(0.4 s on the test shot). After three servers in a row that end before showing anything it
stops trying; `F5` tries again. Its log is `renders/.punk/serve_<pass>.log`.

For your own tools, `punk_manager/session.py`'s `Session` is that behaviour without the
window: `set_layer`, `set_camera`, `set_drag`, `poll()`, `read()`.

In `punk_manager.json` (all optional):
```json
"serve": {
  "hfs": "/opt/hfs22.0.508",
  "pluginPath": [],
  "device": "",
  "settings": {"pbrt:pixelSamples": 64},
  "aovs": ["key=C.*<L.'key'>"],
  "inProcess": false
}
```
| Key | Meaning |
|---|---|
| `hfs` | the Houdini install; default `$HFS`, then the `usdrecord` command's, then the newest in `/opt` |
| `pluginPath` | extra `usd_plugins` folders; the ones under `$HOUDINI_PATH` are found by themselves |
| `device` | `cpu` or `gpu`; default: the renderer's |
| `settings` | renderer settings for servers, on top of `rendererSettings` |
| `aovs` | extra AOVs into shared memory, `NAME=SOURCE` |
| `inProcess` | pbrt inside the server instead of as its child process (slower to first image today) |

The protocol and the shared-memory layout are in `serve/punk_serve.cpp` and `serve/shm.h`;
`punk_manager/serve.py` is the client. `tests/serve_timing.py SHOT --pass NAME` measures edit
to first image per kind of edit; `tests/serve_respawn.py SHOT --pass NAME` kills servers and
checks the session recovers; `tests/serve_edits.py SHOT --pass NAME` checks that the image said to
include an edit really does.

### Houdini's USD
```sh
export PUNK_USDVIEW="hython $HFS/bin/usdview"
```
and in `punk_manager.json`: `"usdrecord": ["hython", "$HFS/bin/usdrecord"]`.
Renderer names for `"renderer"` are usdrecord's `--renderer` choices
(e.g. `GL`, `Embree`, or your HdPunkRay plugin's display name).

## punk_manager.json (next to the shot)
```json
{
  "parts": {
    "bg": {"name": "Background", "paths": ["/World/Set"]},
    "mg": {"name": "Midground",  "paths": ["/World/Chars"]},
    "fg": {"name": "Foreground", "paths": ["/World/FX"]}
  },
  "memoryBudgetGB": 64,
  "camera": "/World/Cam",
  "renderer": "",
  "imageWidth": 1920,
  "usdrecord": ["usdrecord"],
  "ocio": "", "ocioDisplay": "", "ocioView": "", "filmSim": "", "oidn": "",
  "imageViewer": []
}
```

## Not yet

The target design (render servers, Punk Ray's scene API, the runtime-format scene cache,
light groups in the comp) and its phases are in `ARCHITECTURE.md`.

- The baked mmap cache and the background bake worker (parts are live
  payload loads for now). This test bed's profile numbers decide whether
  that's needed.
- Matte/holdout behaviour in renders (the pass type is stored, not used yet).
- The rest of the After Effects-style app (GPU comp maths, catalog). See the UI prototype;
  `punk-manager app` is its first window.

## License

Apache-2.0 (see `LICENSE` and `NOTICE`), as Punk Ray.
