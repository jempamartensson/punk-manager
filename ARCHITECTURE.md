# ARCHITECTURE.md: how Punk-Manager renders USD

Written 2026-12-03 from the theory thread.

**Scope.** This document is the shared design for three repos:
- Punk-Manager (this repo);
- Punk Ray (`~/dev/pbrt_hydra/hdPbrt`, PERFPLAN.md);
- Punk Post (`~/dev/punk-post`, PLAN.md).

**Phase ownership.** Phases marked **(PERFPLAN Pn)** are renderer work and are done and logged
in that repo. The A-phases here are Punk-Manager's. Each phase needs Jens's OK on its detailed
design before code, as in the other plans.

## 1. Goals

A lighting tool where these feel immediate:
- **time to first pixel** on a shot;
- **moving a light**;
- **moving the camera**.

It must also be immune to renderer crashes. Karma inside Houdini takes the session down with
it; here a renderer crash must never cost the artist their work.

**What stays in Solaris.** Building and assembling scenes. HdPunkRay stays for the Solaris
viewport and husk.

**What Punk-Manager is for.** Lighting: lights, light linking, passes, exposure and the comp.

## 2. The key observation

During a lighting session the geometry almost never changes. Lights, camera, exposure, linking
and sometimes materials do. So everything that turns USD into something renderable happens once,
ahead of time:
- composition;
- procedural expansion;
- tessellation;
- BVH builds;
- texture conversion.

It must not happen on every session, pass or restart.

Remedy's Northlight does the same for games: a USD-based editor, the game runtime in C++, the
two processes kept in sync over gRPC, and an explicit "conversion to runtime" step
(USDWG talk "USD at Remedy", wiki.aswf.io). USD is where content is authored; a converted form
is what the engine loads.

## 3. The pieces

```
Solaris / Houdini ──USD──► Bake worker ──► Scene cache (runtime format, mmap)
        │                                        │
        └──USD (shot, lighting layer)──┐         │ mmap, shared
                                       ▼         ▼
                         Punk-Manager app ◄──pixels── Render servers (one per pass/view)
                                       └──lighting-layer edits──►
```

### 3.1 Scene API (in the Punk Ray fork)

The renderer gets a C++ API for building and editing its scene in memory. RenderMan's Riley,
which replaced RIB and which hdPrman is built on, is the model.

- Create calls return handles: mesh from buffers, curves, points, volume, prototype, instances
  of a prototype with transforms, material, light, camera.
- `Edit(handle, ...)`, `Delete(handle)`, `Render(...)`, `Stop()`.
- One API for everything: HdPunkRay calls it instead of writing pbrt text and PLY files; live
  edits are API calls; the runtime format is a snapshot of what the API built.
- **PERFPLAN P1** builds it. The detailed design is `SCENEAPI.md` in the Punk Ray repo
  (2026-12-03). **This is the starting point** (Jens, 2026-12-03): the transport and cache
  questions below are answered once the API exists.

### 3.2 Runtime format (the scene cache)

A snapshot of the renderer's own memory after the API calls. Loading is `mmap` plus fixing up
offsets: no parsing, no conversion.

| Property | Detail |
|---|---|
| Composed | No USD composition at load time. |
| Instancing kept | Prototypes once, instance transform tables. Never flatten crowds or forests. |
| In-memory layout | Arrays aligned as pbrt and the GPU read them; offsets instead of pointers. Every render server maps the same file, so the OS shares the physical pages: N passes cost one copy of the geometry. |
| Precomputed | Per-prototype BVH (pbrt's flat `LinearBVHNode` layout), light-sampling data for emissive meshes, tiled and pre-mipped `.tx` textures, compiled materials, spectral uplift coefficients for constant RGB colours. |
| Content-addressed chunks | A chunk per prototype/asset, named by a hash of its inputs (source layers and prims, procedural graph version and inputs, bake settings, renderer build). A shot is a small manifest: chunk references, instance tables, frame range. Rebakes redo only changed chunks; shots and versions share unchanged ones. |
| Static and animated split | Static geometry is one chunk set for the whole shot. Deforming assets get per-frame chunks with their motion samples inside the shutter. |
| Bounds per chunk | So the renderer can later page chunks in on demand (out-of-core geometry). |

**Not stored:** HIPRT acceleration structures (HIPRT can't save them, as far as we know; check).
The GPU rebuilds them per chunk from the stored buffers at load. Builds are fast (0.05 s on the
shaderball) and run in parallel. The CPU BVH is stored.

**Rules:**
- USD stays the source of truth. The runtime format is a disposable cache, always rebuildable
  from USD: never edited by hand, never archived as a master, never given to another tool.
- Every file carries a format version and the renderer build hash. A mismatch means rebake,
  never upgrade in place, so the layout can follow the renderer freely.
- One converter: the bake worker and HdPunkRay both go through the scene API, so a Solaris
  render and a Punk-Manager render can't diverge.

**PERFPLAN P10** builds it.

### 3.3 Bake worker

A separate process.
- **Input:** the shot's USD (with payload groups as in `punk_manager.json`), a frame range and
  bake settings.
- **Work:** composes the stage, expands Punk Post procedurals (HdGp, keyed by graph hash), runs
  HdPunkRay against the scene API, and writes the chunks and the manifest.
- **Timing:** runs in the background when a shot or part is first opened or when its source
  changes (layer mtimes and hashes), and also on the farm.
- **Cache folder:** a configurable cache root, content-addressed, so shots share it. Old chunks
  are cleaned up by last-use time against a size budget.

### 3.4 Render servers

One process per pass or viewport, started and watched by the app.
- **Contents:** HdPunkRay plus Punk Ray linked in. Linking pbrt in is safe here, because the
  process isn't the user's app: the problem was never pbrt in the delegate's process, but pbrt
  in the artist's process.
- **Scene:** maps the shot's runtime format (geometry, textures, baked materials), plus a small
  live USD stage masked (population mask) to lights, cameras, material overrides, collections
  and render settings. Geometry never goes through UsdImaging in a server.
- **Pass masks:** a pass's prim mask becomes visibility and matte flags on chunks and instances,
  not a separate composition. That replaces today's one-usdrecord-per-pass test bed.
- **Crashes:** the app keeps the last image on screen, starts a new server, and it's back
  within about a second (the cache is already in the OS page cache).

### 3.5 Edits: the lighting layer is the protocol

The app owns the lighting layer (a few KB of USD).
- On every edit it sends the server the changed specs, or simply the whole layer, debounced to
  about 16–30 ms.
- The server applies them to its live stage; Hydra marks exactly what changed; HdPunkRay turns
  that into scene API edits.
- There is no custom protocol to keep in sync: USD is the protocol, as in Remedy's synced
  stages.
- Transport: a local socket.
- **Pixels back:** shared memory per AOV, so the app's comp reads them without copying.

### 3.6 Speed by edit type

These are targets to measure against, not measurements.

| Edit | Mechanism | Target |
|---|---|---|
| Light intensity / exposure | Light-group AOVs (one per light or group): a comp change, no re-render. Exact, since the image is linear in each light's power. | Instant |
| Light colour | Light groups give an RGB preview; re-render on release for the exact spectral result (an RGB multiply isn't the sensor's response to a different spectrum). | Instant preview |
| Light move / shape / linking | World kept; only lights and light sampler rebuilt (PERFPLAN P1.3); camera-ray first hits reused; reduced resolution while dragging, refine on release. | ~30–60 ms to first pixel |
| Camera move | L4 B's fast path without the debounce; reduced resolution while orbiting. | ~30–50 ms |
| Material override | Material rebuilt and handle swapped (PERFPLAN P1.4). | ~50–150 ms |
| Open a cached shot | Map the cache, GPU acceleration-structure builds, lights. | < 1–2 s, any scene size |

**PERFPLAN P11** adds light groups.

### 3.7 Punk Post procedurals

**Priority (Jens, 2026-12-03): Punk Ray first.** Punk Post stays usable by other Hydra
delegates (HdGp expansion) where that comes cheaply. When a choice would make the Punk Ray path
slower or more complicated for the sake of other vendors, Punk Ray wins.

- **Now:** expanded at bake time through HdGp, stored as chunks keyed by graph hash, inputs and
  time.
- **Later (deferred procedurals):** Punk Ray calls Punk Post's USD-free cores itself, only when
  a ray reaches the procedural's bounding box, so geometry no ray reaches is never built.
  - This answers Punk Post's open question: a custom Hydra prim type that HdPunkRay
    understands, with HdGp expansion as the fallback for every other delegate.
  - The render server always knows the render camera, so camera-driven LOD is available.
  - **PERFPLAN P12.**

### 3.8 Solaris later

The same render servers can serve Houdini: HdPunkRay in Solaris becomes a thin client that
forwards to a server. A renderer crash then can't take Houdini down either. This is phase A6.

### 3.9 Viewer: the image is reconstructed from AOVs

Added 2026-12-05 (Jens). In Punk-Manager the image a lighter looks at is the **beauty rebuilt
from AOVs**, not the renderer's beauty. That's what makes comp-level lighting edits (light
groups, per-lobe gains) possible, and it means the AOVs have to be right.

- **Reconstruction:** the sum of a decomposition's AOVs, each with the artist's adjustments
  (light-group exposure and tint, per-lobe gain). Done in linear scene-referred sensor RGB.
  OCIO display transforms and the film-stock simulation come *after* the sum. That means
  Punk Ray's film model (patch 59) must be usable as a comp stage in the app (shared code),
  not only inside the renderer.
- **Decompositions to choose from:** light groups (PERFPLAN P11), light-path buckets
  (patch 74), lobe labels and volume components (CLOSUREPLAN 2c), and the offered light group
  × category combinations. Shown as a tree: group → category → label.
- **Difference views:**
  1. **Beauty vs unadjusted reconstruction.** Should be black. Shown as a heat map of
     |difference| relative to the pixel value, with statistics (maximum, mean, share of pixels
     over a threshold) and the renderer's `residual` AOV alongside. A non-black result is a
     renderer bug, so the view has a "report" action that saves the frame, settings and
     residual for a working session.
  2. **Adjusted vs unadjusted:** what the artist's comp changes did.
  3. **Denoised:** denoised AOV sum vs denoised beauty, which differ by nature. Shown
     separately, so it isn't mistaken for (1).
- **Wipe and A/B** between any two of beauty, reconstruction and adjusted reconstruction.
- **See-through utility AOVs** (CLOSUREPLAN 2c.1): masks, ids, albedo and normals of what's
  behind glass and water, carried through transmission the way Weta used constant emissive
  materials. They're usable as comp masks for the reconstruction (a dirt mask seen through a
  window grades the right pixels).
- **Data:** the AOVs come from the render servers through shared memory (3.5), with the
  per-pixel sample counts, so a progressive render's reconstruction is consistent at every
  pass.
- **Renderer-side rules** (the accounting identity, clamping, the residual AOV, linear pre-film
  beauty, the test): CLOSUREPLAN.md 2c in the Punk Ray repo.

### 3.10 Neural render proxies (research, later)

Jens, 2026-12-12: add to the plan. Based on Disney's Neural Render Proxies (EGSR 2026; notes
in the doc "Neural Render Proxies (Disney, EGSR 2026): Feasibility Notes").

- **Idea:** cache camera paths once (BSDF and free-flight sampling only, no lights), then for
  any light rig gather the lights' contribution from the cache exactly (slow), and train a
  network to predict that gather (fast, 30–60 Hz in the paper). The network is differentiable:
  paint a look, solve for the light rig.
- **What it adds over light groups:** light-group AOVs (P11) already give exact intensity and
  colour changes by recombination. The proxy adds moving, resizing and adding lights, and the
  inverse "paint → rig" solve.
- **Principle:** the network is an approximation. It is a preview tool: its error against the
  exact gather is shown in the viewer (a difference view, as 3.9), and final renders always come
  from Punk Ray.
- **Pieces:**
  1. **Path recorder in Punk Ray** (PERFPLAN P14): per vertex position, spectral throughput
     *with its hero wavelengths*, light-link bits; escape direction for escaped paths. Reuses
     the Open PGL record structures (P5). Spectral storage removes the paper's grey-extinction
     limit: coloured media and curve-based light spectra (CLOSUREPLAN 2h) gather exactly.
  2. **Exact gather tool:** any light rig (sphere, quad, dome rotation/intensity, linking applied
     per vertex) from the cache. Useful alone as a slow, exact relight check and as the
     network's training target and reference.
  3. **Network and training:** hashgrid over pixel position, light parameters, albedo/depth/
     normals (existing AOVs); per-light prediction summed (lighting is linear). PyTorch on ROCm;
     tiny-cuda-nn is CUDA-only, so a hashgrid in PyTorch or ported to HIP. The APU's shared
     memory holds caches of tens of GB (the paper's main memory limit).
  4. **Viewer:** light gizmos drive the network live; error view against the gather; "commit"
     writes the rig to the lighting layer and sends it to the render server for the real image.
- **Limits:** one frame and one camera per proxy (a hero frame, not a shot); materials and
  geometry frozen; lights where cached paths rarely reach (inside a shade) predict poorly;
  linking and dome changes beyond rotation/intensity are baked into the network.

## 4. Phases

| Phase | Where | What | Depends on | Estimate |
|---|---|---|---|---|
| A0 | here | Profile today's test bed on the reference shots (`profile --imaging`), plus PERFPLAN P0's numbers | PERFPLAN P0 | 1 day |
| P1 | Punk Ray | Scene API, freeable worlds, HdPunkRay on the API, live edits | | 3–4 weeks (see PERFPLAN) |
| A1 | here | **Render server.** `punk-manager serve`: HdPunkRay + Punk Ray in its own process, live masked stage, lighting-layer edits over a local socket, pixels through shared memory. Replaces the per-pass usdrecord processes. At first it composes geometry live (no cache yet). | P1.0–P1.3 | 1 week |
| A2 | here | **App side.** Server lifecycle (start, watch, respawn, keep last image), sending edits, reduced resolution while dragging. | A1 | 3–5 days |
| P11 | Punk Ray | Light-group AOVs | P1 | 2–3 days |
| A3 | here | **Comp and reconstruction viewer (3.9).** Light groups and AOV decompositions as layers with exposure/colour/gain, the reconstructed image as the main view, difference views (beauty vs reconstruction, adjusted vs unadjusted, denoised), wipe/A-B, the film model as a comp stage, live from shared memory. | P11, CLOSUREPLAN C7, A2 | 5–8 days |
| P10 | Punk Ray | Runtime format: serialize and map the API's scene | P1 | 1–2 weeks |
| A4 | here | **Bake worker** and cache root (hashing, manifests, cleanup); servers map the cache | P10 | 1 week |
| A5 | here | Pass masks as chunk/instance flags (mattes, holdouts) | A4 | 2–3 days |
| P12 | Punk Ray + Punk Post | Deferred procedurals | P10 | 1–2 weeks |
| A6 | Punk Ray | HdPunkRay in Solaris as a thin client of a render server | A1 | 1 week |
| A7 | here + Punk Ray | **Neural render proxies (3.10), research.** Exact gather tool, network and training on ROCm, viewer with error view. Single-frame prototype first. | PERFPLAN P14, P11, A3 | 3–4 weeks (plus P14) |

**Order:** A0 → P1 → A1 → A2 → P11 → A3 → P10 → A4 → A5. P12 and A6 come after.

**Status 2026-12-19.** The renderer phases are done and logged in PERFPLAN: P1 (scene API, live
edits, `libpunkray.so` render-server mode: P1.0–P1.11), P11 (light-group AOVs, with denoising),
P10 (snapshots and cached products: P10.0–P10.4), P12 (deferred procedurals) and P14 (path
recorder). A0, A1 and A2 are done (section 6). **A3** (comp and reconstruction viewer) has its main window;
what is left of it is listed in 4.3. Nothing on the
renderer side blocks A1–A5 any more.

**First milestone, after A3:** lighting edits feel right on the scenes we have, before any cache
exists.

**Estimates** are working days of focused sessions at the projects' pace so far.

### 4.1 A1 design (2026-12-19): for Jens to agree before any code

**What A1 delivers.** `punk-manager serve`: one process that holds a pass's scene in Punk Ray and
keeps it there. The app (for now: the usdview panel and a `punk-manager view` test client) sends
lighting-layer edits and gets pixels back. It replaces a 9–56 s usdrecord process per render
(A0) with a commit on a kept world.

**1. The server is a small C++ program, `punk-serve`.**
- Python can't do it: `UsdImagingGL.Engine` and `UsdAppUtils.FrameRecorder` give Python no
  access to AOV buffers, only image files, and they need a GL context.
- It links Houdini's USD (the same build and toolchain as `hdPunkRay.so`, so the delegate plugin
  loads as it is) and runs Hydra without GL: `Usd.Stage` (population mask) →
  `UsdImagingStageSceneIndex` → `HdRenderIndex` on the HdPunkRay delegate → `HdEngine` with one
  render task that binds the delegate's own `HdRenderBuffer`s as AOVs. husk and testHdPrman
  work this way.
- It sets `PUNKRAY_IN_PROCESS=1`: pbrt is `libpunkray.so` inside the server (P1.8).
  *As built (section 6): off by default; pbrt runs as the server's child process, which shows
  an edit 5–7 times sooner today.*
- `punk-manager serve` (Python) only finds the build and starts `punk-serve`. Source lives in
  this repo under `serve/` with a CMake build against `$HFS`.

**2. The stage in a server.** As today's passes: the lighting layer over the shot, opened with
the pass's population mask (its prims, lights, camera, `/Render`, and the materials, prototypes,
skeletons and volume fields its prims use elsewhere). Geometry is composed live
until A4 gives it the cache. The lighting layer is an anonymous layer in the server; the file
on disk stays the app's.

**3. Protocol.** A Unix socket (`$XDG_RUNTIME_DIR/punk-manager/<shot>-<pass>.sock`),
length-prefixed JSON messages; no gRPC (question 1 below).

| Message | Meaning |
|---|---|
| `hello` → | versions, renderer build, AOV list, shared-memory name |
| `layer {usda}` | the whole lighting layer as text; the server does `ImportFromString`, Hydra finds what changed |
| `camera {path \| matrix, projection}` | a free camera for tumbling, or a camera prim |
| `settings {width, height, frame, aovs, renderSettings, drag}` | `drag: true` renders at reduced resolution until the next `drag: false` |
| `pause` / `resume` / `stop` | |
| → `image {seq, width, height, spp, editId}` | a new image is in shared memory |
| → `status {state, message}` | converging, done, error (pbrt's message) |

Every edit message carries an `editId`; an `image` names the last edit it includes, so the client
can time edit → first pixel exactly (that number is A1's result).

**4. Pixels.** One POSIX shared-memory file per server, laid out as a header plus one
float block per AOV (`color` RGBA32F, `depth`, `primId`, and later the light groups).
- The server writes into a back copy and flips a sequence number in the header (a seqlock): a
  reader that sees the number change during its copy reads again. No locks across processes.
- A resolution change makes a new file; `image` carries its name.
- The Python side maps it with `mmap` + `numpy.frombuffer` (no copy), which is what A3's comp
  needs.

**5. Client for the test.** `punk-manager view SHOT --pass NAME`: a small Qt window (PySide from
the USD build) showing `color` from shared memory with the OCIO-less sRGB curve, the time from
the last edit to its first image, and spp. It watches the lighting-layer file and sends it on
change, so a light can be edited from usdview's panel, a text editor or a script. The usdview
panel gets a **Live** toggle that starts a server for the selected pass and sends the layer on
each edit (debounced 16 ms). The full app-side lifecycle (respawn, keep last image) is A2.

**6. Not in A1.** Respawn and watching (A2); light groups and reconstruction in the viewer (A3);
the cache (A4); pass mattes/holdouts as flags (A5). One GPU server at a time on this machine
(one HIP job at a time); A1 runs CPU servers in parallel and at most one GPU server.

**7. Found in A0 and fixed in A1.** With a dome light a pass has alpha 1 everywhere (HdPunkRay
gives coverage only when no dome is seen), so today's `over` comp shows just the top pass. The
server asks for the coverage AOV always and the dome's camera visibility follows the pass (only
the bottom pass sees it). If the delegate has no setting for "alpha with a dome", that is a
small Punk Ray item.

**Check.**
- Edit → first image, CPU and GPU, on the test shot and the shaderballs: light exposure, light
  move, camera move. Targets: 3.6.
- The converged image equals usdrecord's for the same pass (same settings), within noise.
- `kill -9` of the server leaves the client running with the last image.
- 200 edits in a row: RSS flat, no stale image shown (the `editId` check).

**Steps.** (1) `punk-serve` renders a masked stage to shared memory once, compared with
usdrecord; (2) the socket, `layer` and `camera` edits, `editId` timing; (3) `punk-manager view`;
(4) the panel's Live toggle; (5) the measurements into section 6. About a week, as estimated.

**Questions.**
1. C++ for the server (proposed), with the app staying Python for now?
2. Local socket + shared memory, no gRPC (open question 1 below): agree?
3. Whole lighting layer per edit (simple, a few KB) rather than changed specs?
4. Should the server's source live here (`serve/`) or in the Punk Ray repo next to the delegate
   it links?

### 4.2 A2 design (2026-12-19)

Jens said "keep going" after A1; this is what was built on that, short enough to change.

**What A2 delivers.** `punk_manager/session.py`: a `Session` is the app's handle on one pass's
render server for as long as the app wants that pass live, across any number of server
processes.

- **It keeps the state, the server is disposable.** The session remembers what it last asked
  for: lighting-layer text, camera (prim or free matrix), size, frame, renderer settings, AOVs,
  drag. A new server gets all of it again before anything else.
- **Watch.** A server has ended when its process exits or its socket closes. (A server that
  hangs without exiting isn't detected: a long Hydra sync looks the same from outside. `restart()`
  is the manual way out.)
- **Respawn.** At once the first time, then after 0.5 s and 2 s. Three servers in 60 s that end before showing
  what they were given stop it ("failed", with the log's tail) until `restart()`: a scene or
  an edit that kills the renderer every time shouldn't spin. A server that did show it clears
  the count.
- **Keep the last image.** The dead server's shared memory stays mapped until the new server's
  first image is there, so `read()` never has nothing to give. Stale `/dev/shm` files of dead
  servers are removed at start.
- **Edit ids go on across servers,** so "the first image that includes edit N" still means
  something after a respawn.
- **Sending edits.** `set_layer` / `set_camera` keep only the newest value and go out at most
  every 16 ms (3.5's debounce), layer and camera independently. Settings go at once.
- **Nothing blocks.** `poll()` does the work (connect attempts, messages, respawn timing) and
  returns events; a Qt timer or any loop drives it.

`punk-manager view` and the panel's Live toggle run on a session. The status line says when a
server ended and how long the new one took.

**Check.** `tests/serve_respawn.py`: `kill -9` while converging and while idle → time to the
next image, with the light edit and the free camera from before still in it; a server that
dies at start three times → "failed", no fourth; edits sent while no server is up arrive in
the new one.

### 4.3 A3 design (2026-12-20)

Jens: "we can start building the main ui for the composite view". The choices below were made while
building and are open to change.

- **A window of its own,** `punk-manager app SHOT` (`app.py`), which the later panels dock into.
  `view` stays as the one-server test client.
- **The picture is the comp,** not a beauty: per pass, the sum of its light-group AOVs times the
  panel's exposure and tint, then the passes over each other, front first. The maths is in
  `comp.py` (numpy, no Qt, no USD).
- **One group per light by default** (open question 3): a light's `pbrt:lightGroup` or Karma LPE
  tag if it has one, else its prim name. At most 26 groups; the rest lands in "other".
- **The same light-group settings for every pass:** the passes share the lights.
- **What servers get:** the lighting layer plus each light's group, and for every pass but the
  bottom one `visibleInPrimaryRay = 0` on domes. That text is never saved to the lighting layer; a
  server starts on it from a hidden `.…live.usda` beside the lighting layer, removed on close. A
  change of groups, or of which pass is at the bottom, starts a new server.
- **"To light"** adds a group's exposure and tint to its lights and zeroes them in the comp. Each
  pass keeps the gain until its first image with the edit, so the picture doesn't jump. Exposure
  is exact; tint is an RGB approximation (PERFPLAN P11).
- **Views:** comp, unadjusted, beauty, beauty − unadjusted (should be black), comp − unadjusted;
  wipe between any of the first three and what is shown.
- **Comp settings** are kept in `<lighting layer>.comp.json`. *Since 4.14 each pass has its own.*
- **Splitting a light** (▸ on its row) asks the running servers for five images in place of one:
  diffuse (reflected and transmitted), specular, refraction, volume, seen directly. They add up to
  the light and have the same controls; they have no "To light". The old image stays up until the
  parts arrive. A server holds 32 images, 5 of them its own, so each split costs 4 of the 27 left;
  without room the app says so.
- **Solo:** with any group soloed (itself or a part of it) only those groups show; inside a group
  with a soloed part, only that part.
- **Save EXR** writes the linear comp, half-float premultiplied RGBA, to
  `<outputDir>/live_comp/live_comp.vNNN.FRAME.exr`, always a new version. Its metadata has the
  passes, comp settings and free camera; `punk-manager rebuild` makes the passes from it.
- **Left of A3:** per-pass light settings, denoised views (4.7, built),
  the "report" action, GPU comp maths.

### 4.4 Display design: OCIO and the film model (2026-12-20; step 1 agreed and built)

What the comp goes through on its way to the screen. The comp itself stays linear, and Save EXR
keeps writing the linear comp.

- **What there is.** Punk Ray renders in ACEScg by default. Its film model is two halves already:
  the renderer records the exposure of a stock's three layers (`pbrt:sensor film`,
  `pbrt:filmStock`), and `tools/filmsim` (Python, numpy) develops it: halation, sharpness and grain,
  which need the whole image, and curves, dyes and printing, which are per pixel and which
  `make_ocio.py` also writes as an OCIO config.
- **OCIO for every look.** The app gets a view menu from an OCIO config: `$OCIO`, else `"ocio"` in
  `punk_manager.json`, else Houdini's (`$HFS/packages/ocio/houdini-config-*`; `cg-config` has no ACES
  1.0 view), else one inside the library. It starts on ACES 2.0 SDR (Jens, 2026-12-20). The film looks
  are then just more views, from Punk Ray's own config; no film code is copied here.
- **Library:** PyPI's `opencolorio` (2.6 reads Houdini 22's config; the system's 2.1 doesn't), as a new
  dependency. Without it the window falls back to today's plain sRGB.
- **Speed,** measured on random pixels, 8 threads: ACES 2.0 SDR 28 ms at 960x701 and 85 ms at 1080p,
  ACES 1.0 12 and 35 ms, no tone mapping 2 and 4 ms. ACES 2.0 at 1080p is too slow on top of the
  comp while a slider moves. Proposal: bake the chosen view into a 3D table when it is picked and
  look up in that while something moves, then show the exact result when it stops. Built that way;
  numbers in the progress log.
- **Film needs a film render.** The layer exposures can't be worked out from an ACEScg image, so
  choosing a film look switches the passes' servers to the film sensor and renders again. Light
  groups still add up there (checked 2026-12-20, section 6). A running server ignores a changed
  sensor, so the switch needs new servers.
- **Order:** light groups → passes over each other → exposure → film or ACES view → screen. Grain,
  halation and sharpness only in a "develop" step for a still (it calls `tools/filmsim`), not live.
- **Check:** the app's pixels against `ocioconvert`-style results from the same config within one
  8-bit step, a grey ramp and primaries by eye, and the film view against `filmsim.py` with grain,
  halation and sharpness off.
- **Steps:** (1) OCIO views with the table, (2) film looks: 4.5, built, (3) the develop step: 4.6, built.

### 4.5 Film looks design (2026-12-20; agreed and built)

**What it delivers.** The Colour menu gets film: pick a film stock and a print stock, and the comp is
rendered on that film and shown as that print, live, with the light panel working as before. Grain,
halation and sharpness stay in the develop step (4.4, step 3).

**1. Two choices with different costs.**
- **Film stock** (a negative or a reversal) decides what the renderer records, so it needs new servers.
- **Print stock** comes after the render. Changing it only changes the look: no render.
- A negative starts on the print its file names (`target_print`; Vision3 → Kodak 2383). The
  synthetic one names none and gets the synthetic print. Reversals have no print.

**2. Where stocks come from.** The JSON files in Punk Ray's `data/film` and `$PUNKRAY_FILM_DIR`, the same
places the renderer looks. The app lists what is there and copies none: the converted real stocks
are for local use only. The menu groups them as daylight and tungsten, since a tungsten stock under
daylight is blue (as it should be, but it looks like a fault if you don't expect it).

**3. The look.** The app runs Punk Ray's `tools/filmsim/make_ocio.py` for the chosen pair and opens the
config it writes, through `display.py` like any other. A new setting `"filmSim"` says where that folder
is, because the installed plugin doesn't contain it; without it the menu shows film greyed out with the
reason. Results are cached in `<outputDir>/.punk/film/`, keyed on the content of the stock files and the
tool. Measured today:
- building a look: 0.4–0.7 s (about 1 GB of memory meanwhile), in a worker thread;
- drawing: 3 ms at 960x701, 6 ms at 1080p, 8 threads. So film needs no baked preview table;
- against `filmsim.py` without its spatial steps: median 0.5 of an 8-bit step, 99% within 2.5, worst 8 in
  saturated colours. That is the config's own 33-entry table.

**4. Switching servers.** The sensor goes into the layer text a server starts on (`live_layer_text`:
`pbrt:sensor` and `pbrt:filmStock` on the camera), never into the saved lighting layer. It joins the
"structure" in `sync_sessions`, beside light groups and hidden domes, so a changed stock restarts
every live pass by the path that is there already. (A running server ignores the change: section 6.)
- **An image is always shown through the look of the sensor it was made with.** Film layers through an
  ACES view, or the reverse, are wrong colours. Each image carries its stock.
- **All passes change together.** The old picture stays, in its old look, until every live pass has an
  image on the new film. The status line says "Changing to Kodak Vision3 250D…".
- If the new servers fail, the old picture and look stay, and the menu goes back to them.

**5. The app's choice wins over the shot's camera.** A camera that already has `pbrt:sensor film` sets
the first choice when the app opens. An ACES view then sets `cie1931` for the live servers only.

**6. The light panel on film.**
- **Exposure** is exact (0.01%), on the light groups and for the picture. The toolbar's exposure comes
  before the curves, so on film it is the film's exposure: it changes contrast and colour, not
  only brightness. Its tooltip says so.
- **Tint** stays instant but is marked "≈" while on film, with a tooltip: the red layer was 0.4–0.5 stops off
  in the test. **To light** renders it, and that result is the right one; the colour will shift then.

**7. Save EXR on film** writes the layer exposures, linear, as the comp does now, named
`live_comp.film.vNNN.FRAME.exr`. It gets no chromaticities (they aren't a colour) and its metadata has
`colorSpace: film layers`, the film and the print. That file is the develop step's input. The app also
says on saving that other programs need the film look to show it.

**8. Remembered.** The chosen look goes into `<lighting layer>.comp.json`, which also closes the open
point that the Colour menu isn't remembered.

**Not in this step.** Grain, halation, sharpness; printer lights; a different film per pass (layers of
two stocks can't be added; *4.15 does it another way*); film in `punk-manager view`; film in `punk-manager render`'s final frames.

**Check.**
- `tests/film_groups.py` still passes.
- New, without a window: the app on the test shot goes ACES → Vision3 250D → another print → ACES. No picture
  ever pairs images with the wrong look; the print change starts no server; the last ACES picture
  equals the first; killing a server on film brings film back.
- The app's pixels against `filmsim.py` (no spatial steps): 99% within 3 eight-bit steps.
- The saved EXR through `filmsim.py` gives the picture the app showed.
- By eye on a real display: a daylight and a tungsten stock.

**Steps.** (1) Stocks, the look and its cache in `display.py`; (2) the sensor in the live layer, and all
passes changing together; (3) the menu, "≈", remembering; (4) the EXR; (5) measurements into section 6.

**Agreed (Jens, 2026-12-20).** The film is only the app's choice: it isn't written to the shot's camera,
and final frames from `punk-manager render` stay ACEScg. The menu has the Vision3 stocks and the
reversals at the top and the rest under "More films".

**As built, different from above:** without `"filmSim"` the app also looks for `tools/filmsim` in the source
tree that a linked Punk Ray install belongs to.

### 4.6 The develop step (2026-12-20)

Jens said "go ahead" after the film looks; this is what was built on that, short enough to change.

**What it delivers.** Grain, halation and sharpness for a still. `punk_manager/develop.py` runs Punk Ray's
`tools/filmsim/filmsim.py` on a comp saved on film; no film code is copied here.

- **In the app:** **Develop** (Ctrl+D) beside Save EXR, with the three effects to tick. It waits until the live
  passes are done, saves the comp as Save EXR does, and develops that file beside the window. The still
  stays on screen until anything changes, or Esc. If something changed meanwhile it is only saved.
- **By command:** `punk-manager develop live_comp.film.*.exr`, with other effects, exposure, print or film width.
- **Files:** next to the still, `….developed.exr` (linear ACEScg, opaque) and `.png` (sRGB); a second one is
  `….developed2`, never over the first. The metadata has the settings and the file it came from.
- **What it goes by** is saved in the still: the film and print, the toolbar's exposure, and the film's width, which
  is the camera's horizontal aperture in mm. Grain and blur depend on that width. The frame number picks
  the grain's pattern, so a frame always gets the same one.
- **Two things about filmsim to know:** sharpness does nothing below about 2000 pixels on 21 mm film, where a
  pixel is coarser than the film's blur. Halation is added on top of all light, so flat areas get 0.014 stops more
  red on the Vision3 stocks and 0.06 on the synthetic one.

**Check.** `tests/develop_check.py` (no renderer): each effect on its own, the command, the metadata. The app's
button is in `tests/film_app.py --check save`.

**Not in it.** Printer lights, sequences, and grain in the live view.

### 4.7 Denoised views design (2026-12-20; agreed and built)

**What it delivers.** A **Denoise** switch in the comp window (key D): a clean picture from the first samples on,
while lights, exposures and the camera move.

**1. The app denoises the comp; the renderer's own denoiser stays off.** Punk Ray has `pbrt:denoise`, but:
- it only runs on the *finished* image: while a render converges, the pictures are as noisy as without it;
- switching it renders again from the start, and the noisy images are gone;
- it filters each light group on its own, one more run of the filter per group.

So the app runs the same library (OpenImageDenoise) on the picture: light groups → passes over each other →
**denoise** → exposure → film or ACES view. Once per picture, however many lights and passes there are.

Measured 2026-12-20 on Punk Ray's light-group scene (480x350, CPU servers): RMS error against 256 spp, relative
to the mean, without the worst 0.1% of pixels. "Adjusted": key +2 stops, sky -2 stops, fill
off, as set in the comp.

| | noisy | renderer, per group | app, the comp |
|---|---|---|---|
| 4 spp, as rendered | 0.339 | 0.070 | 0.064 |
| 4 spp, adjusted | 0.655 | 0.170 | 0.162 |
| 16 spp, as rendered | 0.141 | 0.047 | 0.044 |
| 16 spp, adjusted | 0.352 | 0.124 | 0.123 |
| Vision3 250D, 4 spp, as rendered | 0.351 | 0.085 | 0.071 |
| Vision3 250D, 16 spp, adjusted | 0.374 | 0.129 | 0.128 |

Here 4 spp denoised is closer to the finished picture than 16 spp is without.

**2. Speed,** copies included: 11 ms at 960x701 and 32 ms at 1080p on the GPU (8060S); 53 and 161 ms on the CPU. That
was on an idle machine; with servers rendering it will be slower, to be measured first.
- It runs beside the window and the newest picture wins: if pictures come faster than they can be denoised,
  some are skipped. While Denoise is on no noisy picture is shown in between.
- On the GPU when there is one, else the CPU. Whether it should move to the CPU while the servers render on
  the GPU is decided by that measurement.

**3. Guides: not in the first version.** Albedo and normals can help the filter keep textures. In the test they didn't
(0.064 with, 0.062 without), but that scene has no textures. They cost 2 of the 27 images a server has room for.
Step 1 tries them on a textured shot; they go in only if they help there.

**4. The library** is the one Punk Ray is built with, found through its executable and called with `ctypes`; nothing is
copied or added as a dependency. A setting `"oidn"` gives another path. Without it the switch is greyed
out with the reason.

**5. Which views.** Comp, Unadjusted and Beauty, also in the wipe. The two difference views stay as rendered: they are
there to find errors, and a filter would hide them. The "denoised sum against denoised beauty" view in 3.9
isn't needed any more, since the sum isn't made of denoised parts.

**6. Film.** Denoising comes before the film look, on the layer exposures (measured above). **Develop** denoises
first when the switch is on; otherwise the film's grain lies on top of render noise.

**7. Saving.** Save EXR keeps writing the comp as rendered. With Denoise on it also writes
`….denoised.exr` beside it. The metadata says which is which.

**What to expect.** At 1-2 spp the picture is blotchy and changes from image to image. Fine detail, such as
the test shot's dust, can be smoothed away until more samples are in. Very bright single pixels stay (known from Punk Ray's
tests). Alpha isn't filtered.

**Not in it.** Filtering over time, and denoising in `punk-manager view` and `render`.

**Check.**
- Error against a long render at 4 and 16 spp, as in the table, through the app; also on a textured shot.
- Denoise on and off again gives exactly the first picture, and starts no render.
- No noisy picture is shown while it is on, during light edits and a camera move.
- Edit to picture with and without it, on CPU and GPU servers.
- The difference views are the same with it on.

**Steps.** (1) The library, speed beside running servers, guides on a textured shot; (2) the switch and its thread;
(3) saving and developing; (4) the checks, with numbers into section 6.

**Agreed (Jens, 2026-12-20).** Save EXR writes both files; Denoise is off at first and remembered per shot.

**As built, after step 1's measurements** (section 6):
- The guides are in: they help on a texture. The servers are always asked for albedo and normals, so that the
  switch itself renders nothing, but only while two images are free: with many lights or splits it does
  without them.
- The GPU is always first, also while servers render on it. The CPU only when there is no GPU or it fails.

### 4.8 The window's look (2026-12-28; step 1 agreed and built)

*Replaced by 4.13 on 2027-01-01: the look, the panels and where things are. Kept for the reasons.*

Jens: copy how EffectCraft looks (an open-source After Effects-style app, MIT or Apache-2.0). Its colours,
sizes and layout are used, in Qt; no code, icons or branding. `theme.py` has the colours and the small widgets.

- **Shot** (left): passes, cameras and lights. Double-click a camera to look through it.
- **Comp** (middle): the picture, with camera, view, wipe, exposure, colour and denoise under it.
- **Layers** (bottom): passes, front first, then light groups and their parts: on, solo, exposure, tint, To light.
  The bar is the exposure, from -6 to +6 stops. A pass can be soloed too; its servers and the others' stay live.
- **Render** and **Properties** (right): state and timings; the selected layer's comp settings.
- **Blue numbers** are dragged sideways (Shift faster, Ctrl finer) or clicked and typed.
- **Steps:** (1) look and layout, built; (2) edit the selected light in Properties, built: 4.9;
  (3) a frame ruler, built: 4.10.

### 4.9 Changing a light in Properties (2026-12-28; built)

Step 2 of 4.8. Select a light group; under its comp settings are those of the light itself: exposure, intensity,
colour, temperature, size (by type), normalize, position, rotation. Every change is written to the lighting layer and rendered.

- **While a number is dragged** the passes render at reduced size, as for the camera. Changes go out at most once per
  16 ms and the file is written at most every 0.4 s, also on Save EXR and on closing.
- **Undo** (Ctrl+Z, Ctrl+Shift+Z) goes over the lighting layer as text, 50 steps, one per drag. "To light" and a change
  of the file by others clear it.
- **Animated settings** (marked) get a key at the frame. The shot's other keys are first copied to the lighting layer: keys
  there hide all of those below. The usdview panel's exposure keys had that fault too.
- **Transforms:** translate/rotate/scale prims keep their form, a single matrix stays a matrix, any other stack becomes
  one matrix on the lighting layer. An animated stack of several steps can't be changed here.
- **Not in it:** handles in the picture, adding and removing lights, several lights at once.
- **Check:** `tests/light_edit.py`.

### 4.10 The frame ruler (2026-12-28; built)

Step 3 of 4.8, under the picture: the shot's frames, the frame as a number, one back and one on. Drag the ruler to
scrub; Left and Right step (Shift: ten), Home and End go to the ends. Stepping and scrubbing, not playback.

- **The servers stay.** A running one takes a new frame; geometry, lights and camera follow. A server that is replaced
  starts on it.
- **One frame at a time:** the next is asked for when every pass has the last one, so a scrub shows what can be rendered
  and piles nothing up. While scrubbing the passes render at reduced size.
- **All passes change together.** Images of a new frame wait until every pass has one. Until then the old frame stays
  whole, the comp settings work on it, and Save EXR refuses.
- **The camera:** seen through the camera prim, the view goes with it. Moved away from it, it stays; R goes back.
- **Not in it:** playback, a cache of rendered frames, the keys of lights on the ruler, remembering the frame per shot.
- **Check:** `tests/frames.py`.

### 4.11 Depth of field (2026-12-28; built)

Properties shows the camera the shot is seen through, above the selected row: depth of field on or off, and the focus
distance. Both are written to the lighting layer, per camera, so other renders with that layer have them too. Undo, saving
and keys work as in 4.9.

- **Off** is `fStop` 0 on the lighting layer. That changes only the blur; the brightness has its own `exposure:fStop`. An
  f-stop the lighting layer already had, with its keys, waits in `punk:fStop` until depth of field is on again.
- **On, for a camera that has none:** f/2.8, focused on what is in the middle of the picture.
- **A camera with a lens file** (`pbrt:lensFile`) can't be turned off: there f-stop 0 is the lens wide open.
- **Not in it:** the f-stop itself (it is shown), clicking in the picture to focus.
- **Check:** `tests/camera_dof.py`.

### 4.12 The view and the camera (2026-12-28; built)

Moving around with the mouse moves the view, never the shot's camera. While the view is somewhere else the picture has an
orange border (on the screen only, not in saved images). A right-click on a camera, in the Shot panel or on the menu under
the picture, has **Go to camera view** and **Hold view at camera**. Held, the mouse doesn't move the view; the view still
follows an animated camera, and another camera can be chosen. That is kept with the comp settings (`lockView`).

**The padlock** beside the camera's name is closed at first: the shot's camera is safe. Open (red, with a red border),
moving the view moves the camera, and its new place is written to the lighting layer.

- It opens at the camera's own place, never where a free view was, and closes when another camera is chosen. It isn't remembered.
- One edit, and one undo, per drag; turns of the wheel within 0.4 s count as one. A move still waiting is written before
  anything that depends on it: undo, another frame or camera, closing the padlock or the window.
- The transform keeps its form as in 4.9. An animated camera gets a key at the frame. One animated in several steps can't
  be moved, and its padlock doesn't open (Moore Lane's `MASTER_cameraExtended`).
- **Check:** `tests/camera_menu.py`, `tests/camera_move.py`.

### 4.13 Punk UI: workspaces, one layer list, the timeline (2027-01-01; agreed and built)

The window follows `~/dev/punk-ui/DESIGN.md`. Jens: the Light and Animate workspaces now; Solo by right-click and S; no
colour labels on lights; the red and orange warnings stay.

- **Where:** `theme.py` has the tokens, hover descriptions and small widgets, `layers.py` the list and the timeline's rows,
  `properties.py` the right panel, `app.py` the window. `punk_manager/design/` is a copy of the tokens and icons, made by
  `tools/sync_design.py`: change them in punk-ui.
- **One list.** *Replaced by 4.14.* There is no camera menu any more: cameras are layers.
- **Keys.** `passes.key_times` reads them from the stage, for lights and cameras. `passes.toggle_key` writes one on the
  lighting layer, with the shot's own keys copied there first, as in 4.9. When the last key goes, the value stays. Settings
  in the comp have no diamond: they can't be animated.
- **Messages** and the render state are over the picture, bottom left. Timings are in a pass's properties.
- **Not yet:** the Everything workspace (media, tools beside the picture), and keys on a camera's place other than by
  moving it with the padlock open.
- **Check:** `tests/workspaces.py`.

### 4.14 Render layers in an EffectCraft timeline (2027-01-01; agreed and built)

Jens: EffectCraft's layer panel and timeline at the bottom in both workspaces, per render layer, with the same functions and
its full look; each render layer with its own light settings; only cameras and effects at the left. Later that day: the
effects in the timeline too, and the greys of Punk UI in place of EffectCraft's.

- **Where:** `timeline.py` has what draws time (`Span`, `RangeBar`, `FrameRuler`, `Track`), `layers.py` the rows. There are
  two `LayerList`s: one at the left, one in the timeline. The cameras are in the left one, or in the timeline
  while the left panel is hidden (`Window.places`).
- **Comp settings per pass.** `comp.State.sets` is `{pass: {group: Layer}}`, saved as `passLayers`. An older file's `layers`
  go to every pass. What a server is asked for (light images, split parts, guides) is per pass too (`PassRun.specs`).
- **To light** from one pass: a light is shared, so the other passes get minus the stops and one over the tint. The gain that
  carries the picture until the renders arrive is the same for all. A tint with a component under 0.01 is refused when there
  are other passes. It changes every key of an animated light: the comp setting counts on every frame.
- **Trimming** is the comp's (`passes[name]["in"/"out"]`): a trimmed pass still renders. It follows the frame of the images on
  screen (`shown_frame`), not the one asked for.
- **Playing** goes to the next frame when every live pass has an image of this one, and no faster than the shot's rate.
- **Not taken over** from EffectCraft, as there is nothing behind them here: audio, lock, blending modes, track mattes,
  parenting, the switches, the graph editor, and the RAM preview. Keys are moved one frame's worth at a time.
- **Check:** `tests/workspaces.py`.

### 4.15 Effects on one render layer (2027-01-01; agreed and built)

Jens: the effects stack in the timeline too, such as Film as a layer above foreground that changes only foreground.

- **Where:** `State.passes[name]["film"]` and `["denoise"]`. The order is fixed: denoise, then film, as the noise is in the
  film layers. The whole picture's effects stay as they were (4.5, 4.7) and go before a pass's own.
- **Film.** Only that pass's server renders on the film (`Window._film_of`, `PassRun.film`); the others keep theirs. Film
  layers can't be added to ACEScg, so the pass is developed first (`FilmLook.linear`): divided by alpha, through the film's
  look to sRGB, back through the view on screen (`Look.undo`), times alpha. It is then ordinary linear light in the comp, and
  the view shows it as the film's own look does. Undoing ACES 2.0 SDR is exact to 0.05 of an 8-bit step; ACES 1.0 is off by up
  to 2 in most colours and more in the most saturated.
- **So** the linear comp, and a saved EXR, hold that layer for the view it was made in: in another view the saved file looks
  different. White in the film is very bright there (up to 128), which makes edges of blown-out areas hard. The view's
  exposure acts on the developed layer, not on the film.
- **Changing** works per pass as it does for all (4.5.4): the old image stays, in its own look, until the new one is there. When
  the server fails, that pass goes back.
- **Denoise** on one pass runs on its image with its own guides, in the denoiser's thread, before the passes are laid over each
  other. The EXR stays as rendered, with a `.denoised.exr` beside it.
- **Not in it:** grain, halation and sharpness on one pass, and effects with a beginning and an end.
- **Check:** `tests/effects.py`.

## 5. Open questions for Jens

1. Transport between app and servers: a local socket plus shared memory (proposed), or gRPC as
   Remedy uses? gRPC adds a dependency and helps only if servers run on other machines.
   *Deferred until the scene API exists (Jens, 2026-12-03).*
2. Cache root: per user, per show, or shared on the network (farm-baked)? It's content-addressed
   either way.
3. Light groups: one AOV per light by default, or only for lights the artist puts in groups?
   Memory: about 12–16 bytes per pixel per group at 1080p, roughly 30 MB per group.
   *4.3 does one per light unless the light names a group; say if you want it the other way.*
4. Should A6 (Solaris as a client) move earlier? It's the direct fix for crashes taking Houdini
   down.

## 6. Progress

(Log each phase here with date, result and measured numbers; renderer phases are logged in
PERFPLAN.)

- **2026-12-19, A0 baseline: today's test bed through Punk Ray.** `punk-manager test-shot
  --heavy 2000` (an 8M-triangle terrain), `profile --imaging --width 960`, renderer "Punk Ray"
  through Houdini 22.0.508's usdrecord, CPU, default samples, one process per part. Seconds:

  | Part | compose | Hydra sync | render | whole first frame | same frame again |
  |---|---|---|---|---|---|
  | Background | 0.02 | 0.22 | 38.3 | 49.2 | 0.31 |
  | Midground | 0.02 | 0.01 | 7.5 | 9.0 | 0.25 |
  | Foreground | 0.02 | 0.01 | 7.2 | 8.8 | 0.26 |
  | Everything | 0.02 | 0.19 | 45.2 | 56.1 | 0.27 |

  - USD composition and Hydra are not the cost on these shots; a pass costs a whole converged
    render in a new process, 9–56 s, for any edit. That is what A1 removes. For the renderer's
    own per-stage and per-edit numbers see PERFPLAN P0, P1.9 and P9b.
  - The probe's memory figure (0.9–1.4 GB) is the Hydra process alone: pbrt is a child process
    there and isn't counted. A1's server holds both, so its RSS is the honest number.
  - *Corrected in A1:* an earlier note here said `PUNKRAY_IN_PROCESS=1` took a usdrecord pass
    from 6.1 to 2.4 s. That run hadn't loaded the library (this install links to the build
    folder, and the library isn't found next to the link), so the figure meant nothing.
  - **Fixed:** `render` with Houdini's usdrecord aborted ("multiple debug symbol definitions"):
    the system USD's Python folder, which `usdenv.setup` exports, reached hython.
    `usdenv.child_env` now keeps it only for commands from that USD build (CLI and panel).
  - **Fixed:** the test shot's terrain had no `subdivisionScheme`, so it was Catmull-Clark: Punk
    Ray subdivided 4M quads (11 s sync, 26 GB). It is `none` now.
  - **Found, open:** with a dome light every pass has alpha 1, so `renders/comp` is just the top
    pass (4.1, item 7).

- **2026-12-19, A1: the render server.** `serve/punk_serve.cpp` (C++, Houdini 22.0.508's USD,
  no GL), `punk_manager/serve.py` (launcher and client), `shm.py`, `view.py`,
  `punk-manager serve` / `view`, the panel's **Live** toggle, `tests/serve_timing.py`.

  Edit → first complete image, ms (median of 8 or 5; Punk Ray at pbrt `f029a3b`):

  | Shot, size, device | exposure | light move | camera | camera, drag |
  |---|---|---|---|---|
  | test shot midground, 640x467, CPU, image finished before the edit | 58 | 61 | 56 | 13 |
  | same, edits back to back | 118 | 122 | 121 | 122 |
  | heavy background (8M triangles), 960x701, CPU, finished | 242 | 268 | 256 | 31 |
  | same, back to back | 288 | 299 | 333 | 125 |
  | heavy background, 960x701, GPU (8060S), finished | 248 | 256 | 250 | 44 |
  | same, back to back | 407 | 392 | 406 | 133 |

  - **Where the time goes.** The server's own part (message, USD edit, Hydra sync, delegate
    commit) is 3–6 ms. The rest is the renderer's first pass: 1 spp of the heavy shot at
    960x701 is about 155 ms on the CPU, which is why a drag renders at a third of the size.
    3.6's 30–60 ms targets are met at drag size on both shots and at full size on the light one.
  - **Opening a pass:** heavy background, socket open 0.45 s, first image 1.2 s (CPU) / 2.0–2.4 s
    (GPU); A0's first frame of the same pass through usdrecord was 49 s (at the default 256
    spp; the first image is the comparable figure, not convergence).
  - **Checks:** the converged image is identical to usdrecord's for the same pass (mean
    |difference| 0); 200 edits in 24.7 s with RSS flat at 285 MB and every edit shown as its
    own image; `kill -9` of the server leaves the client with its last image and the news that
    the server ended. RSS here is the server alone (Hydra and the delegate): pbrt is its child.

  **Deviations from 4.1.**
  - **pbrt is the server's child process, not in-process** (`"serve": {"inProcess": true}`
    turns it on). In-process the first image comes at 255–290 ms on the test shot: pbrt's
    display thread waits out its 250 ms and patch 189's nudge doesn't reach it there. As a
    child process it is 38 ms on the test shot. Either way a crash stays out of the app.
  - **Houdini's own USD plugins are loaded** (`$HFS/houdini/dso/usd_plugins`): Houdini's
    usdImaging has no camera adapter of its own (it is `HD_CameraAdapter` in hdHoudini), and
    without it no camera reaches Hydra. This also gives the server Houdini's asset resolver.
  - **One shared-memory file sized for the full image**; a drag's smaller image goes into the
    same file with its size in the header. A new file only when the size or the AOV list grows
    (the `image` message names it).
  - **An image is shown when it has stopped changing** between two looks 3 ms apart. The
    renderer's update arrives tile by tile over a cleared image, and showing it half-way
    flashed black (1 edit in 8). Costs about 15–20 ms on the light shot (38 → 58 ms).
  - **Which edit an image includes** is worked out from the delegate's render stats (its clock
    starting again, then first pixels), since Hydra has no way to ask. An edit that starts no
    render (a comment, a pass definition) counts as shown once 0.25 s pass without one.
  - **The panel's Live toggle** opens `punk-manager view` for the selected pass and, while on,
    saves the lighting layer 16 ms after each edit; the view watches the file. So the server
    has one client, and edits from a text editor or a script flow the same way. Frame changes
    in usdview don't reach the server yet.
  - Found on the way: usdrecord wrote sRGB-encoded values into the EXRs (its default), so the
    old pass comp ran on encoded pixels. `render` now passes `--colorCorrectionMode disabled`.

  **For Punk Ray** (not done here; that repo has its own sessions):
  1. In-process, the first pass isn't shown at once (above). Until then in-process costs
     ~250 ms per edit.
  2. The delegate starts a render at most every 0.1 s (`renderPass.cpp`, `_lastStart`): edits
     sent back to back show at ~120 ms instead of ~40–60. 3.6 asks for the drag path without
     the debounce.
  3. Coverage with a dome (4.1 item 7, still open): the `Af` AOV is 1 everywhere when a dome
     light is in the scene, so passes can't be laid over each other yet. The server already
     asks for it (`alpha`). Reported with a repro and the code's
     reason in `~/dev/pbrt_hydra/FIX.md` (entry 1).
  4. `PUNKRAY_IN_PROCESS=1` doesn't find `libpunkray.so` when the install's `punkray` is a link
     into the build folder; the launcher passes the library's real path.

  **Not done from the design:** camera edits carry a matrix and plain float attributes only;
  relative asset paths inside the lighting layer resolve against the server's anonymous copy,
  not the file.

- **2026-12-19, A2: sessions.** `punk_manager/session.py` (design 4.2), `view.py` and the
  panel's Live toggle on it, `tests/serve_respawn.py` (all checks pass on the three runs below).

  `kill -9` of the server, seconds until the session shows an image with the light edit and
  the free camera in it again:

  | Shot, size, device | end seen | new server connected | image with the edits |
  |---|---|---|---|
  | test shot midground, 640x467, CPU | 0.02 | 0.17–0.20 | 0.36 |
  | heavy background (8M triangles), 960x701, CPU | 0.02 | 0.19–0.23 | 1.3 |
  | heavy background, 960x701, GPU | 0.02 | 0.72–0.85 | 2.0 |

  - 3.4's "back within about a second" holds on the CPU with geometry composed live; the GPU
    run pays its HIPRT build again. The cache (A4) is what should take both down.
  - The new server's finished image equals the one from before the kill (max difference 0), an
    edit made while no server was up is in it, the killed servers' shared memory is removed,
    and a server that ends at start is tried three times (0.5 s in all) and then left alone.
  - In the window: the last image stays, the status line says a server is starting again, and
    afterwards "server replaced 1 time, last in 0.4 s". F5 starts a new one by hand.
  - **Changed from 4.2 while building:** only servers that end *before showing what they were
    given* count towards giving up (three kills of healthy servers within a minute had stopped
    it). **Not done:** a server that hangs without exiting isn't detected (F5); frame changes in
    usdview still don't reach the server.
  - **For Punk Ray, item 5:** an edit that arrives well into a render is shown later than one at
    rest or right after a start: test shot at 960x701, light exposure 109 ms at rest, 131 ms
    right after another edit, 180–245 ms one to three seconds into a render (the server's own
    figure). The render already running seems to take that long to stop; I didn't look into
    pbrt for why.

- **2026-12-20, A3, first part: the main window with the comp.** `app.py`, `comp.py`, group helpers
  in `passes.py`, `punk-manager app`; a session now starts its server on the layer the app set.
  `tests/comp_check.py` (offscreen, test shot, two passes, 640x467, 32 spp):

  | | Punk Ray before patch 196, CPU | patch 196 build, CPU | patch 196 build, GPU |
  |---|---|---|---|
  | unadjusted comp − beauty, max | 1.2e-4 | 1.2e-4 | 1.2e-4 |
  | pass below shows where the front one is empty | skipped | yes (max 1.2e-4) | yes (max 1.2e-4) |
  | +1 stop in the comp vs rendered after "To light", 8x8 blocks | 0.002% | 0.002% | 0.002% |
  | brightness change while that render arrives | 0.0% | 0.2% | 0.1% |

  - Comp maths, two passes: 960x701 15 ms with 4 groups, 20 ms with 12; 1080p 47 and 71 ms.
  - The command itself: one server killed and replaced, SIGTERM closes it, nothing left behind.
    `tests/serve_respawn.py` still passes. **Not tested** on a real display.
  - **Passes over each other need Punk Ray patch 196**, merged and installed later the same day
    (the check then passes on the normal install, CPU and GPU). On an older Punk Ray the front pass
    covers the others and the status line says so.
  - Found on the way: fully empty tiles arrive opaque (`FIX.md` entry 2); worked around in
    `comp.fix_empty`. The first version of the check passed with this bug in the picture.
  - A light group sent as a live edit didn't take effect (everything stayed in "other"); in the
    layer a server starts with it does. I haven't looked into whether `punk-serve` or HdPunkRay is
    the cause; new servers on a group change avoid it.

- **2026-12-20, A3, second part: splitting lights, saving an EXR** (4.3). `tests/comp_check.py` now has
  three independent groups (`--checks comp split save`).
  - **Fixed on the way, in `punk-serve`:** on a busy machine the first image of a new render could be
    shown with parts missing (black): "unchanged between two looks 3 ms apart" isn't enough when
    tiles come slowly, and pbrt sends by the clock, also in the middle of the first sample. Four
    apps at once: 17 of 32 edits flickered by 42–73% in brightness. Comparing the image with the
    one before it (tiles gone black, fewer prims) helped but never fully. What works: the server
    also asks for `punkray:sampleCount`, as the last AOV, and shows a new render once every pixel
    has a sample. It clears the old counts when a render starts, because the delegate leaves them
    until new ones come. A first sample that takes over 3 s is shown as far as it is.
    `tests/comp_flicker.py`: 184 edits, four apps at once, worst change 0.7% (noise). Edits at rest
    take about 70 ms on the test shot (56–61 ms measured for A1).
  - A change of AOVs while a server was starting was lost (`session.py`); fixed.
  - **Fixed, in `punk-serve`:** an edit within 0.1 s of the last render's start, when that render was
    already done, was acknowledged with the image from before it (all of them while dragging the test
    shot, some at full size). The delegate says "not converged" as soon as it has a change but holds
    the restart back for up to 0.1 s; the server took that for a new render. Now only the render's
    clock starting again counts. `tests/serve_edits.py` compares the images; 4 of its 7 checks failed
    before, none now, CPU and GPU. Earlier "camera move, drag" times at rest (13 ms, 1 ms) can include
    such acknowledgements; measured again: 13 ms after a 0.2 s pause, 45–93 ms right after a render.

- **2026-12-20, colours and edit confirmations.**
  - **Colours were shown wrong:** both windows took Punk Ray's ACEScg for Rec.709, which looks too
    dull. Checked with a dome of known colour: the numbers come back in the working space. They are
    now converted, and saved EXRs carry their chromaticities. A tint picked in the comp is still used
    as plain multipliers on the ACEScg numbers.
  - **Two more ways `punk-serve` could confirm an edit with the old image, both fixed:** a timer (0.25 s
    without a restart meant "nothing to do") ran out on a busy machine, and pixels arriving between
    copying the image and reading the render's stats counted as copied. Six copies of
    `tests/serve_edits.py` at once, 504 camera moves: none wrong (1 in 180 with only the timer fixed).

- **2026-12-20, OCIO views (4.4, step 1).** `punk_manager/display.py`, the Colour menu in the app, the
  same first view in `view`. New dependency: `opencolorio`; without it, plain sRGB and a message.
  - **Right:** every view of Houdini's config is the same as `hoiiotool`'s result after rounding, on a
    chart of all hues over 16 stops (`tests/display_check.py`).
  - **Fast:** 1080p, 8 threads: ACES 2.0 SDR 67 ms exact, 3.5 ms through the table (65 entries a side,
    log2 from -12 to +10 stops about middle grey, tetrahedral; 17 ms to bake).
  - **Close:** the table against exact, in 8-bit steps: on a render 0.17 on average and never more than
    1; on the chart 0.23 on average, 99% within 1, worst 27 in the most saturated colours.
  - The exact picture waits until every live pass is done: with the cores busy rendering it took
    600 ms, and it runs in the window's own thread.
  - **Open:** the menu's choice isn't remembered (`"ocioView"` sets the first one). HDR views are in the
    menu, but the window is 8-bit and doesn't tell the monitor about HDR, so they won't look right.

- **2026-12-20, before the film looks: light groups on a film sensor add up** (4.4, step 2).
  `tests/film_groups.py`: the test shot through `punk-serve`, one group per light, 320 wide, 64 spp;
  the synthetic negative on CPU and GPU, Kodak Vision3 250D on CPU.
  - Groups against the picture: at most 4.9e-4 off in any pixel, half-float rounding, the same as on the
    normal sensor. No negative layer exposures. A free camera stays a film camera.
  - Exposure in the comp is still exact: key +1 stop differs 0.01% from the light's own.
  - **A changed `pbrt:sensor` doesn't reach a running server:** the picture stays the old sensor's. A new
    server has it. Cause not looked for (the delegate reads it when the camera's parameters are dirty).
  - **Tint is a worse approximation on film:** a key tinted (1, 0.6, 0.3) on the light changes the layers
    by (1.43, 0.60, 0.28) on the synthetic stock and (1.34, 0.57, 0.26) on the Kodak, against
    (1.02, 0.62, 0.29) on the normal sensor. So the red layer is 0.4-0.5 stops brighter than the comp shows.
  - Punk Ray's `lightgroup_aovs.py` with a film camera (glass, metal, an emissive ball, a volume) adds up
    too, CPU and GPU. husk converts its files to Rec.709, which is wrong for film layers (it makes
    some negative); `punk-serve` doesn't.

- **2026-12-20, film looks (4.5).** `punk_manager/film.py` (stocks, looks and their cache), the app's menu and
  the change of all passes at once. `tests/film_app.py` (offscreen, test shot, two passes, 320 wide, 32 spp),
  on CPU, and its `switch` part on the GPU (8060S):
  - Film picked to the first picture on it: 1.4 s, look and new servers included (CPU; small shot).
    Another print: 0.76 s the first time, no render.
  - No picture on the way there or back had the wrong look (with the pairing taken out, the check fails).
    Back on the normal sensor the picture is identical to the first.
  - A killed server comes back on film. Servers that can't start on film: back to the old look in 0.6 s.
  - The saved EXR through `filmsim.py`: 99% of pixels within 2.7 eight-bit steps of the screen, worst 6.4.
  - `comp_check`, `comp_flicker` (20 edits, worst 0.5%), `display_check` and `film_groups` still pass.
  - **Not tested** on a real display, or on a heavy shot, where new servers take longer.

- **2026-12-20, the develop step (4.6).** A 1080p still takes 1.2 s and about 1 GB in `filmsim.py`, on an idle
  machine. Without its effects the result is the live look: 99% of pixels within 1 eight-bit step, worst 3, on
  a made-up test picture. `develop_check`, `film_app` and `comp_check --checks save` pass. **Not tested** on a real display.

- **2026-12-20, denoised views (4.7).** `punk_manager/denoise.py` and the app's **Denoise** (D).
  - **The filter beside a busy server** (no guides, with copies): on the GPU 13 ms at 960x701 and 38 ms at 1080p with the
    server on the CPU, 15 and 41 ms with the server on the same GPU. On the CPU 164 and 400 ms beside a CPU server.
    A new picture size costs up to 0.3 s once.
  - **Guides on a detailed texture** (640 wide, one pass): error 0.159 without and 0.149 with at 4 spp, 0.097 and 0.076 at 16.
  - **In the app,** two passes, 960 wide, 4 spp, on and off: sliders 39 and 81 pictures a second, camera moves 24-26
    either way, light edit to picture about 0.6-0.8 s either way (two servers, few runs: noise is larger than the filter).
  - `tests/denoise_check.py` (480 wide): the adjusted comp at 4 spp has error 0.057 against 0.657 noisy, on a texture 0.194
    against 0.726. Nothing noisy is shown during 24 edits and moves (with a noisy picture let through, the
    check fails), off again is the same picture, the difference views don't change, the saved files are right.
  - **In rez the filter first ran on the CPU** without a word: OpenImageDenoise's GPU part needs ROCm's `libamdhip64`, and
    the Houdini package takes ROCm off `$LD_LIBRARY_PATH`. The app now loads the one `punkray-hip` links to, and the
    status line says GPU or CPU.
  - **Found by the tests and fixed:** the filter's thread told the window before its result was marked done, and a window
    that looked in between showed no more pictures. 2 of 8 runs under load before, none of 20 after.
  - The other app tests still pass, and `denoise_check` does inside rez too. **Not tested** on a real display.

- **2026-12-20, passes lost materials kept outside them.** A pass's mask had only its own prims, so a shot with its
  materials in one place (`/World/Materials`) came out grey, in the app, in final frames and in `profile`, and instancers with
  prototypes elsewhere were missing. The mask is now expanded along material bindings, prototypes, skeletons and volume
  fields, not light links: `punk-serve` does it when it opens the stage, `parts.expand_mask` for usdrecord.
  - `tests/pass_materials.py`: fails with the old server, passes on CPU and GPU. Also seen right in a final frame.
  - `expand_mask` composes the pass once more, with its payloads, in the process that starts the render: not measured on
    a heavy shot.
  - A prototype that is itself a defined, visible prim outside the pass is now drawn in the pass too.

- **2026-12-20, first production scene: Intel's Moore Lane** (13.7 M faces, about 230,000 instances, 52 lights, 395 textures) as one
  pass with the lights in 12 groups, 960 wide, 8 spp, Denoise on.
  - It loads and looks like the scene's own reference render (living room: median 0.004 against 0.006).
  - First picture: 22 s on the CPU, 29-32 s on the GPU. 4.8 GB in the server.
  - Light edit to picture 2.0-2.7 s on the CPU, 2.9-3.6 s on the GPU (the first one 5.6 and 6.0). Comp sliders 45 pictures a second.
  - Camera drag on the CPU: 1.6-2.9 pictures a second in the app, uneven (one gap of 3 s, not explained); the
    server alone gives 4-5, with or without light groups.
  - **On the GPU the renderer crashes when a drag starts** (Punk Ray's FIX.md, 3). Use `--device cpu` for this scene.
  - Missing in the app: a camera menu (the scene has 21), and a server only knows the camera it started with,
    because the pass's mask holds no other.

- **2026-12-20, drags on a heavy scene.** Punk Ray starts again at most every 0.1 s, but didn't wait for a picture: when the first
  one takes longer than that, moves that keep coming cancelled every render. `punk-serve` now holds camera moves
  and layers until the picture of the edit before has been sent (at most 3 s), and keeps only the newest of each. The
  end of a drag and settings go in at once.
  - `tests/serve_drag.py`, a move every 16 ms for 3 s, demo shot on the CPU: 0 -> 7 new pictures at 1280 wide, 1 -> 23 at
    640. Moore Lane's drag: 13 on the CPU, 4 on the GPU; the last move is shown after 0.2 and 1.5 s.
  - In the app, Moore Lane on the CPU, 7 s: 41 pictures with Denoise (was 11), 29 without (was 20), no long gaps.
    This was the 3 s gap noted above.
  - It also hides the GPU crash (Punk Ray's FIX.md, 3), as the first move now waits for the new size's picture. It
    doesn't fix it.

- **2026-12-20, camera menu.** The comp window's **Camera** goes to any camera on the shot and is remembered per shot. A live pass's
  mask now has all cameras, a film stock is put on all of them, and the server takes the picture's height from the
  new camera's aperture. Final renders still take `--camera` or the config's.
  - `tests/camera_menu.py`: same servers, and the same picture as a server started on that camera (0.00% apart).
  - Moore Lane, 21 cameras, CPU, 960 wide: first picture after 0.8-0.9 s, 8 spp after 2.9-3.5 s.

- **2026-12-21, Punk Ray's fixes for `FIX.md` 2 to 6 are installed** (pbrt `ad3ea00`, delegate `b405d5b`).
  - The GPU crash when a drag starts is gone, so Moore Lane no longer needs `--device cpu`: 60 moves at 960 wide, and the demo
    shot's `serve_drag` on the GPU. A GPU move there is still slower than on the CPU; being looked at in Punk Ray.
  - Saturated reds turned magenta on film, most on Kodak's stocks. The camera now has a UV filter at 410 nm
    (`pbrt:filmUvCut`, 0 = as before). The demo's red ball on 250D: hue -11 before, 15 after, 28 on ACES. Film renders
    with reds differ from older ones.
  - `comp.fix_empty` is no longer needed with this Punk Ray. It stays, for renders and builds from before.
  - All of this repository's tests pass on it. On the GPU 2 of about 250 finished pictures weren't the same as the one before (once
    a pixel near 65504 in `serve_respawn`, once 4 pixels by the last digit), 0 of about 246 on the build before: open, in `FIX.md`.

- **2026-12-21, a server that starts slowly is waited for.** `punk-serve` says hello after its first look at the stage. The
  app gave that 30 s, in the window's own loop: a heavy scene with an 8k sky took longer, so the window stood still for 30 s and the
  session then stopped a healthy server and started another, again and again (found in Punk Ray, on Moore Lane). A
  session now joins its server step by step and has no limit while the server runs; an external one still gets 30 s.
  - `tests/serve_slow_start.py`, with a fake server: hello after the limit, one server, longest poll 56 ms. The old
    code with a hello after 33 s: servers restarted without end, one poll of 30.1 s.

- **2026-12-21, faster GPU edits on heavy scenes** (Punk Ray's patches 202-205, installed). Moore Lane on the GPU, 12 light groups, edit to
  picture: move 2.3 -> 1.4 s, a drag's start 3.3 -> 0.3 s and end 3.3 -> 0.8 s, light edit 2.7 -> 2.0 s. `serve_drag`: 4 -> 12
  new moves in 3 s. First picture 33 -> 15 s with nothing else on the GPU; 20 s was measured beside another session, and
  the first starts of a new build take longer.
  - All of this repository's tests pass on it, CPU and GPU.

- **2026-12-28, the window's look, step 1** (4.8). `theme.py`, `app.py`. `camera_menu`, `comp_check`, `comp_flicker`,
  `denoise_check` and `film_app` pass on the CPU. `denoise_check` renders 512 samples and can run out of time when
  other render tests run beside it.

- **2026-12-28, changing a light in Properties** (4.9). `tests/light_edit.py` passes on CPU and GPU: every setting changes the
  picture, and a new server gives the same one. The other window tests pass on the CPU.

- **2026-12-28, the frame ruler** (4.10). `tests/frames.py` passes on CPU and GPU: another frame is the picture a server started
  on it gives. A 48-frame scrub in about 2 s showed 20 frames (test shot, 320 wide, two passes). The other window tests pass on
  the CPU.

- **2026-12-28, depth of field** (4.11). `tests/camera_dof.py` passes on CPU and GPU; the other window tests pass on the CPU.
  On Moore Lane (GPU, 640 wide) the living room fireplace camera, f/8 focused at 0.53 m, is sharp with it off.

- **2026-12-28, the view and the camera** (4.12). `tests/camera_menu.py` passes on CPU and GPU, the other window tests on the CPU.

- **2026-12-28, the padlock: moving a camera with the view** (4.12). `tests/camera_move.py` and the other window tests pass on the
  CPU and GPU. **Found with it, fixed in Punk Ray the same day:** a light-group image that became entirely black kept its old
  content, so a light at intensity 0 or hidden stayed lit in the comp. `tests/light_edit.py` checks it.

- **2027-01-01, Punk UI** (4.13). `tests/workspaces.py` and the other window tests pass on the CPU. **Fixed with it:** with a
  real mouse, a click on a number didn't select it and a drag didn't change it: Qt gave it the focus before the press
  arrived. `tests/light_edit.py` sends its events straight to the field and so never saw it.

- **2027-01-01, EffectCraft timeline** (4.14). **Fixed with it:** To light on an animated light changed only the key of the
  frame shown, and not an animated colour at all. Stops moved to a light leave both passes of the test shot the same; a tint
  of (1, 0.5, 0.25) is 3 to 4% off on average, as RGB only stands in for the light's spectrum.
