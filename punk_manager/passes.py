"""Render passes and lights, authored on the lighting layer.

Each pass is a UsdRender.Pass prim under /Render/PunkManager/Passes. Its
renderVisibility collection holds the prims it renders, and customData keeps
the Punk-Manager specifics (order, type) so the layer round-trips cleanly.
"""
import os

from pxr import Gf, Sdf, Usd, UsdLux, UsdRender

from . import comp, parts

PASS_ROOT = Sdf.Path("/Render/PunkManager/Passes")
PASS_TYPES = ("beauty", "matte", "holdout")


def open_lighting_layer(stage, path):
    """Open or create the lighting layer, put it on top of the session layer
    stack and make it the edit target."""
    layer = Sdf.Layer.FindOrOpen(path)
    if layer is None:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        layer = Sdf.Layer.CreateNew(path)
        layer.comment = "Punk-Manager lighting layer"
    session = stage.GetSessionLayer()
    ident = layer.identifier
    if ident not in session.subLayerPaths and path not in session.subLayerPaths:
        session.subLayerPaths.insert(0, ident)
    stage.SetEditTarget(stage.GetEditTargetForLocalLayer(layer))
    return layer


def _valid_name(name):
    clean = "".join(c if (c.isalnum() or c == "_") else "_" for c in name)
    if not clean or clean[0].isdigit():
        clean = "_" + clean
    return clean


def list_passes(stage):
    root = stage.GetPrimAtPath(PASS_ROOT)
    if not root:
        return []
    out = []
    for prim in root.GetChildren():
        rp = UsdRender.Pass(prim)
        if not rp:
            continue
        cd = prim.GetCustomData().get("punk", {})
        coll = rp.GetRenderVisibilityCollectionAPI()
        prims = [str(p) for p in coll.GetIncludesRel().GetTargets()]
        out.append({
            "name": prim.GetName(),
            "path": str(prim.GetPath()),
            "prims": prims,
            "type": cd.get("type", "beauty"),
            "order": cd.get("order", 0),
        })
    # Front first: a higher order composites over a lower one, and the list
    # (CLI and panel) shows the front pass at the top.
    out.sort(key=lambda p: p["order"], reverse=True)
    return out


def _target_paths(prim_paths):
    """Absolute prim paths for a pass collection; the pseudo-root and
    duplicates are dropped (a relationship cannot target "/")."""
    out = []
    for p in prim_paths:
        p = Sdf.Path(str(p))
        if p.IsAbsolutePath() and p.IsPrimPath() and p not in out:
            out.append(p)
    if not out:
        raise ValueError("a pass needs at least one prim path, got %r" % (list(prim_paths),))
    return out


def define_pass(stage, name, prim_paths, pass_type="beauty", order=None):
    targets = _target_paths(prim_paths)
    name = _valid_name(name)
    current = list_passes(stage)
    existing = {p["name"] for p in current}
    base, i = name, 2
    while name in existing:
        name = "%s_%d" % (base, i)
        i += 1
    path = PASS_ROOT.AppendChild(name)
    rp = UsdRender.Pass.Define(stage, path)
    coll = rp.GetRenderVisibilityCollectionAPI()
    coll.CreateIncludeRootAttr(False)
    coll.CreateIncludesRel().SetTargets(targets)
    if order is None:
        # A new pass goes in front of the ones already there, so building
        # passes background -> midground -> foreground stacks them right.
        order = max([p["order"] for p in current] + [-1]) + 1
    rp.GetPrim().SetCustomDataByKey("punk:type", pass_type)
    rp.GetPrim().SetCustomDataByKey("punk:order", order)
    return name


def set_pass_prims(stage, name, prim_paths):
    rp = UsdRender.Pass(stage.GetPrimAtPath(PASS_ROOT.AppendChild(name)))
    rp.GetRenderVisibilityCollectionAPI().CreateIncludesRel().SetTargets(_target_paths(prim_paths))


def set_pass_type(stage, name, pass_type):
    assert pass_type in PASS_TYPES, pass_type
    stage.GetPrimAtPath(PASS_ROOT.AppendChild(name)).SetCustomDataByKey("punk:type", pass_type)


def remove_pass(stage, name):
    stage.RemovePrim(PASS_ROOT.AppendChild(name))


def get_pass(stage, name):
    for p in list_passes(stage):
        if p["name"] == name:
            return p
    return None


# --- lights -----------------------------------------------------------------

def list_lights(stage, time=Usd.TimeCode.Default()):
    out = []
    for prim in stage.Traverse():
        if not prim.HasAPI(UsdLux.LightAPI):
            continue
        light = UsdLux.LightAPI(prim)
        exp = light.GetExposureAttr()
        out.append({
            "path": str(prim.GetPath()),
            "type": prim.GetTypeName(),
            "exposure": exp.Get(time) or 0.0,
            "animated": exp.GetNumTimeSamples() > 0,
            "intensity": light.GetIntensityAttr().Get(time),
        })
    return out


def set_light_exposure(stage, path, value, time=None, frame=None):
    """Author exposure on the edit target. With a time, write a key there.
    Without one, a light that already has keys gets a key at `frame` (the
    current frame), so its animation is never flattened; an unanimated light
    gets a plain default value."""
    light = UsdLux.LightAPI(stage.GetPrimAtPath(path))
    attr = light.CreateExposureAttr()
    if time is None and attr.GetNumTimeSamples() > 0:
        if frame is None:
            raise ValueError("%s is animated: pass the current frame to key it" % path)
        time = frame
    if time is not None:
        attr.Set(float(value), Usd.TimeCode(time))
    else:
        attr.Set(float(value))


def remove_light_key(stage, path, time):
    attr = UsdLux.LightAPI(stage.GetPrimAtPath(path)).GetExposureAttr()
    attr.ClearAtTime(Usd.TimeCode(time))


# --- light groups and the layer a live pass renders (ARCHITECTURE.md 4.3) -----

GROUP_ATTRS = ("pbrt:lightGroup", "karma:light:lpetag")
MAX_IMAGES = 27   # a server image holds 32 AOVs, 5 of them its own (serve/shm.h)
MAX_GROUPS = 26   # leaves room for "other"


def light_groups(stage):
    """[(group, [light paths])] in stage order. A light's group is the one
    authored on it (pbrt:lightGroup, or Karma's LPE tag), else the light on
    its own under its prim name. Lights past MAX_GROUPS stay ungrouped: the
    renderer files their light under "other"."""
    groups, names = {}, {}
    for prim in stage.Traverse():
        if not prim.HasAPI(UsdLux.LightAPI):
            continue
        group = ""
        for attr in GROUP_ATTRS:
            a = prim.GetAttribute(attr)
            if a and a.Get():
                group = str(a.Get())
                break
        if not group:
            group = prim.GetName()
            # Two lights with one prim name are still two groups.
            while names.get(group, prim.GetPath()) != prim.GetPath():
                group += "_"
            names[group] = prim.GetPath()
        if group not in groups and len(groups) >= MAX_GROUPS:
            continue
        groups.setdefault(group, []).append(str(prim.GetPath()))
    return list(groups.items())


def group_aovs(groups, images):
    """Server AOV requests for the images the comp needs (comp.State.images()),
    and the AOV name of each."""
    number = {g: "lg%d" % i for i, (g, _) in enumerate(groups)}
    category = dict(comp.PARTS)
    specs, names = [], {}
    for key in images:
        group, part = key if isinstance(key, tuple) else (key, None)
        name = number.get(group, "other")
        source = "punkray:lightgroupOther" if group not in number else "punkray:lightgroup:" + group
        if part:
            name += "_" + category[part]
            source += ":" + category[part]
        names[key] = name
        specs.append("%s=%s" % (name, source))
    return specs, names


def live_layer_text(stage, layer, groups, hide_domes=False, camera=None, film=None):
    """The lighting layer as a live pass's server gets it: the file's content
    plus each light's group, and, for a pass that lies over another, domes
    the camera doesn't see (so the pass has an alpha; Punk Ray patch 196).
    film: the stock file the cameras record on (4.5); without one, a camera that
    the shot has on film gets the normal sensor. All cameras: a running server
    can go to another one, but not change its sensor. camera None: none of it."""
    tmp = Sdf.Layer.CreateAnonymous(".usda")
    tmp.TransferContent(layer)
    for group, paths in groups:
        for path in paths:
            spec = Sdf.CreatePrimInLayer(tmp, path)
            a = spec.attributes.get(GROUP_ATTRS[0]) or Sdf.AttributeSpec(
                spec, GROUP_ATTRS[0], Sdf.ValueTypeNames.String)
            a.default = group
    if hide_domes:
        for prim in stage.Traverse():
            if prim.IsA(UsdLux.DomeLight):
                spec = Sdf.CreatePrimInLayer(tmp, prim.GetPath())
                a = spec.attributes.get("visibleInPrimaryRay") or Sdf.AttributeSpec(
                    spec, "visibleInPrimaryRay", Sdf.ValueTypeNames.Bool)
                a.default = False
    for cam in sorted({str(camera)} | {str(p) for p in parts.camera_paths(stage)}) if camera else ():
        sensor = {"pbrt:sensor": "film", "pbrt:filmStock": film} if film else \
            {"pbrt:sensor": "cie1931"} if camera_film(stage, cam) is not None else {}
        for name, value in sensor.items():
            spec = Sdf.CreatePrimInLayer(tmp, cam)
            a = spec.attributes.get(name) or Sdf.AttributeSpec(
                spec, name, Sdf.ValueTypeNames.Token if name == "pbrt:sensor" else Sdf.ValueTypeNames.String)
            a.default = value
    return tmp.ExportToString()


def camera_film(stage, camera):
    """The film stock the shot itself has on the camera ("": the renderer's
    default one), or None when it isn't a film camera."""
    prim = stage.GetPrimAtPath(camera) if camera else None
    if not prim or str(prim.GetAttribute("pbrt:sensor").Get() if prim.HasAttribute("pbrt:sensor") else "") != "film":
        return None
    a = prim.GetAttribute("pbrt:filmStock")
    return str(a.Get() or "") if a else ""


def add_light_exposure(stage, path, stops, frame=None):
    """Move a comp adjustment onto the light: exposure += stops."""
    light = UsdLux.LightAPI(stage.GetPrimAtPath(path))
    attr = light.GetExposureAttr()
    t = Usd.TimeCode(frame) if (attr and attr.GetNumTimeSamples() > 0 and frame is not None) else Usd.TimeCode.Default()
    now = (attr.Get(t) if attr else None) or 0.0
    set_light_exposure(stage, path, now + stops, frame=frame)


def tint_light(stage, path, tint):
    """Move a comp tint onto the light: color *= tint (an RGB approximation
    of what the renderer does with the light's spectrum)."""
    attr = UsdLux.LightAPI(stage.GetPrimAtPath(path)).CreateColorAttr()
    c = attr.Get() or (1.0, 1.0, 1.0)
    attr.Set(Gf.Vec3f(c[0] * tint[0], c[1] * tint[1], c[2] * tint[2]))
