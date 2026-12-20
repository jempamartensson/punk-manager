"""Cache parts: groups of payloads loaded and unloaded together.

Live mode only for now: parts map to USD payload load rules on the open stage
(UsdStage.LoadAndUnload). The baked mmap cache from the architecture plan
slots in behind the same interface later.
"""
import os
import resource

from pxr import Sdf, Usd, UsdGeom, UsdLux


def part_ids(cfg):
    return list(cfg["parts"].keys())


def part_roots(cfg, pid):
    return [Sdf.Path(p) for p in cfg["parts"][pid]["paths"]]


def part_of(cfg, path):
    """Return the part id a prim path belongs to, or None (lights, cameras...)."""
    path = Sdf.Path(str(path))
    for pid in part_ids(cfg):
        for root in part_roots(cfg, pid):
            if path.HasPrefix(root):
                return pid
    return None


def parts_of(cfg, paths):
    out = []
    for p in paths:
        pid = part_of(cfg, p)
        if pid and pid not in out:
            out.append(pid)
    return out


def _loadable(stage, root):
    prim = stage.GetPrimAtPath(root)
    if not prim:
        # A root under an unloaded payload is not composed yet, so ask the
        # stage for every loadable path under it.
        return [p for p in stage.FindLoadable(Sdf.Path.absoluteRootPath) if p.HasPrefix(root) or root.HasPrefix(p)]
    return list(stage.FindLoadable(root))


def is_loaded(stage, cfg, pid):
    """A part is loaded when every payload under its roots is loaded."""
    loaded = set(stage.GetLoadSet())
    any_payload = False
    for root in part_roots(cfg, pid):
        for p in _loadable(stage, root):
            any_payload = True
            if p not in loaded:
                return False
    return True if any_payload else bool(any(stage.GetPrimAtPath(r) for r in part_roots(cfg, pid)))


def set_loaded(stage, cfg, load=(), unload=()):
    """Load and unload parts in one recomposition."""
    load_set = set()
    unload_set = set()
    for pid in load:
        load_set.update(part_roots(cfg, pid))
    for pid in unload:
        unload_set.update(part_roots(cfg, pid))
    with Sdf.ChangeBlock():
        stage.LoadAndUnload(load_set, unload_set, Usd.LoadWithDescendants)


def rss_gb():
    """Current resident memory of this process in GB (Linux), else peak RSS."""
    try:
        with open("/proc/self/statm") as fh:
            pages = int(fh.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE") / 1024.0 ** 3
    except (OSError, ValueError):
        kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return kb / 1024.0 ** 2


def light_paths(stage):
    out = []
    for prim in stage.Traverse():
        if prim.HasAPI(UsdLux.LightAPI):
            out.append(prim.GetPath())
    return out


def camera_paths(stage):
    return [p.GetPath() for p in stage.Traverse() if p.IsA(UsdGeom.Camera)]


# Relationships to what a prim is drawn with, by the start of their names. Not
# light links: their targets are other passes' geometry. punk-serve has the same list.
USED = ("material:binding", "prototypes", "skel:", "field:")


def expand_mask(stage, mask):
    """The mask with what its prims use elsewhere in the shot: materials most of
    all, instancers' prototypes, skeletons, volume fields. Composes the pass
    once, with its payloads. For usdrecord; punk-serve does this itself."""
    m = Usd.StagePopulationMask()
    for p in mask:
        m.Add(p)
    masked = Usd.Stage.OpenMasked(stage.GetRootLayer(), stage.GetSessionLayer(),
                                  stage.GetPathResolverContext(), m)
    # Undefined prims count too: prototypes are often kept under an "over".
    masked.ExpandPopulationMask(Usd.PrimIsActive & Usd.PrimIsLoaded,
                                relationshipPredicate=lambda rel: rel.GetName().startswith(USED))
    have = Usd.StagePopulationMask()
    for p in mask:
        have.Add(p)
    return list(mask) + [p for p in masked.GetPopulationMask().GetPaths() if not have.Includes(p)]


def pass_mask(stage, prim_paths, camera=None):
    """Population mask for rendering one pass in its own process: the pass's
    prims, every light, the camera and the render prims. Everything else is
    never composed, so the render process only holds that pass's part."""
    mask = [Sdf.Path(str(p)) for p in prim_paths]
    mask += light_paths(stage)
    if camera:
        mask.append(Sdf.Path(str(camera)))
    else:
        mask += camera_paths(stage)
    if stage.GetPrimAtPath("/Render"):
        mask.append(Sdf.Path("/Render"))
    seen, out = set(), []
    for p in mask:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out
