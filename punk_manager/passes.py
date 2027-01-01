"""Render passes and lights, authored on the lighting layer.

Each pass is a UsdRender.Pass prim under /Render/PunkManager/Passes. Its
renderVisibility collection holds the prims it renders, and customData keeps
the Punk-Manager specifics (order, type) so the layer round-trips cleanly.
"""
import math
import os

from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdRender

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
        _keep_keys(attr)
        attr.Set(float(value), Usd.TimeCode(time))
    else:
        attr.Set(float(value))


def _keep_keys(attr):
    """Before a key is written: bring the attribute's keys to the edit target's
    layer. Keys on a stronger layer hide all of those on the layers below."""
    layer = attr.GetStage().GetEditTarget().GetLayer()
    if not layer.GetNumTimeSamplesForPath(attr.GetPath()):
        for t, v in [(t, attr.Get(t)) for t in attr.GetTimeSamples()]:
            attr.Set(v, t)


def _author(attr, value, frame):
    """A plain value, or on an animated attribute a key at the frame."""
    if attr.GetNumTimeSamples() == 0:
        attr.Set(value)
        return
    if frame is None:
        raise ValueError("%s is animated: pass the current frame to key it" % attr.GetPath())
    _keep_keys(attr)
    attr.Set(value, Usd.TimeCode(frame))


# --- one light's settings, for the Properties panel (ARCHITECTURE.md 4.9) -----

LIGHT_ATTRS = {"exposure": "inputs:exposure", "intensity": "inputs:intensity", "color": "inputs:color",
               "temperature": "inputs:colorTemperature", "useTemperature": "inputs:enableColorTemperature",
               "normalize": "inputs:normalize", "width": "inputs:width", "height": "inputs:height",
               "radius": "inputs:radius", "length": "inputs:length", "angle": "inputs:angle"}


def light_sizes(prim):
    """The settings that make up the light's size."""
    for schema, names in ((UsdLux.RectLight, ("width", "height")), (UsdLux.DiskLight, ("radius",)),
                          (UsdLux.SphereLight, ("radius",)), (UsdLux.CylinderLight, ("radius", "length")),
                          (UsdLux.DistantLight, ("angle",))):
        if prim.IsA(schema):
            return names
    return ()


def _rotation(degrees):
    """The matrix of rotations about X, then Y, then Z."""
    r = Gf.Rotation(Gf.Vec3d(1, 0, 0), degrees[0]) * Gf.Rotation(Gf.Vec3d(0, 1, 0), degrees[1]) * \
        Gf.Rotation(Gf.Vec3d(0, 0, 1), degrees[2])
    return Gf.Matrix4d().SetRotate(r)


def _split(m):
    """(stretch, rotation) of a matrix without its translation: m = stretch * rotation."""
    m = Gf.Matrix4d(m).SetTranslateOnly(Gf.Vec3d(0))
    r = m.RemoveScaleShear()
    return m * r.GetTranspose(), r


def _degrees(r):
    return tuple(math.degrees(v) for v in (math.atan2(r[1][2], r[2][2]), math.asin(max(-1.0, min(1.0, -r[0][2]))),
                                           math.atan2(r[0][1], r[0][0])))


def _common(prim):
    """XformCommonAPI when the prim has just translate, rotate (XYZ) and scale, else None."""
    api = UsdGeom.XformCommonAPI(prim)
    if not api or api.GetXformVectors(Usd.TimeCode.Default())[4] != UsdGeom.XformCommonAPI.RotationOrderXYZ:
        return None
    return api


def light_values(stage, path, frame=None, rotate=None):
    """A light's settings at the frame, by name; "sizes" names those of its size,
    "animated" those with keys, "fixed" those that can't be changed here.
    rotate: angles that are kept when they are the light's rotation too (a matrix
    has more than one set of them, and a number being dragged shouldn't jump)."""
    prim = stage.GetPrimAtPath(path)
    t = Usd.TimeCode(frame) if frame is not None else Usd.TimeCode.Default()
    sizes = light_sizes(prim)
    out = {"type": str(prim.GetTypeName()), "sizes": sizes, "animated": set(), "fixed": set()}
    for name, attr in LIGHT_ATTRS.items():
        a = prim.GetAttribute(attr)
        if (name in ("width", "height", "radius", "length", "angle") and name not in sizes) or not a:
            continue
        out[name] = a.Get(t)
        if a.GetNumTimeSamples():
            out["animated"].add(name)
    xf = UsdGeom.Xformable(prim)
    if not xf:
        return out
    has = {} if prim.IsA(UsdLux.DomeLight) or prim.IsA(UsdLux.DistantLight) else {"translate": None}
    has["rotate"] = None
    api, ops = _common(prim), xf.GetOrderedXformOps()
    if api:
        v = api.GetXformVectors(t)
        has.update({k: tuple(v[i]) for i, k in enumerate(("translate", "rotate")) if k in has})
        for op in ops:
            kind = {UsdGeom.XformOp.TypeTranslate: "translate", UsdGeom.XformOp.TypeRotateXYZ: "rotate"}.get(op.GetOpType())
            if kind in has and op.GetNumTimeSamples():
                out["animated"].add(kind)
    else:
        m = xf.GetLocalTransformation(t)
        r = _split(m)[1]
        if rotate is None or not Gf.IsClose(_rotation(rotate), r, 1e-5):
            rotate = _degrees(r)
        has.update({k: v for k, v in (("translate", tuple(m.ExtractTranslation())), ("rotate", tuple(rotate))) if k in has})
        if xf.TransformMightBeTimeVarying():
            # A single matrix can get a key; a stack of animated steps can't be written as one.
            single = len(ops) == 1 and ops[0].GetOpType() == UsdGeom.XformOp.TypeTransform
            out["animated" if single else "fixed"].update(has)
    out.update(has)
    return out


def set_light_value(stage, path, name, value, frame=None):
    """Change one of light_values' settings on the edit target. An animated one
    gets a key at the frame."""
    prim = stage.GetPrimAtPath(path)
    if name in LIGHT_ATTRS:
        attr = prim.GetAttribute(LIGHT_ATTRS[name])
        if name == "color":
            value = Gf.Vec3f(*value)
        _author(attr, value, frame)
        return
    xf, api = UsdGeom.Xformable(prim), _common(prim)
    if api:
        flag = api.OpTranslate if name == "translate" else api.OpRotate
        ops = api.CreateXformOps(flag)
        op = ops[0] if name == "translate" else ops[2]
        _author(op.GetAttr(), (Gf.Vec3d if op.GetPrecision() == UsdGeom.XformOp.PrecisionDouble else
                               Gf.Vec3h if op.GetPrecision() == UsdGeom.XformOp.PrecisionHalf else Gf.Vec3f)(*value), frame)
        return
    t = Usd.TimeCode(frame) if frame is not None else Usd.TimeCode.Default()
    ops, m = xf.GetOrderedXformOps(), xf.GetLocalTransformation(t)
    if name == "rotate":
        m = (_split(m)[0] * _rotation(value)).SetTranslateOnly(m.ExtractTranslation())
    else:
        m = Gf.Matrix4d(m).SetTranslateOnly(Gf.Vec3d(*value))
    if len(ops) == 1 and ops[0].GetOpType() == UsdGeom.XformOp.TypeTransform and not ops[0].IsInverseOp():
        double = ops[0].GetPrecision() == UsdGeom.XformOp.PrecisionDouble
        _author(ops[0].GetAttr(), m if double else Gf.Matrix4f(m), frame)
    elif xf.TransformMightBeTimeVarying():
        raise ValueError("%s has an animated transform of several steps" % path)
    else:
        reset = xf.GetResetXformStack()
        xf.MakeMatrixXform().Set(m)
        xf.SetResetXformStack(reset)


# --- depth of field of the shot's cameras (ARCHITECTURE.md 4.11) ---------------

FSTOP_KEPT = "punk:fStop"    # the lighting layer's own f-stop while depth of field is off
FSTOP_NEW = 2.8              # for a camera that has none


def camera_values(stage, path, frame=None):
    """A camera's depth of field at the frame. "dof" is what is rendered: it takes
    an f-stop and a focus distance. "lens": it has a lens file, whose blur can't be
    turned off (there f-stop 0 is the lens wide open)."""
    prim = stage.GetPrimAtPath(path)
    cam = UsdGeom.Camera(prim)
    t = Usd.TimeCode(frame) if frame is not None else Usd.TimeCode.Default()
    fstop, focus = cam.GetFStopAttr().Get(t) or 0.0, cam.GetFocusDistanceAttr().Get(t) or 0.0
    lens = prim.GetAttribute("pbrt:lensFile")
    lens = bool(lens and lens.Get())
    return {"fstop": fstop, "focus": focus, "focal": cam.GetFocalLengthAttr().Get(t), "lens": lens, "dof": lens or (fstop > 0 and focus > 0),
            "animated": {"focus"} if cam.GetFocusDistanceAttr().GetNumTimeSamples() else set()}


def set_focus_distance(stage, path, value, frame=None):
    _author(UsdGeom.Camera(stage.GetPrimAtPath(path)).CreateFocusDistanceAttr(), float(value), frame)


def set_depth_of_field(stage, path, on, frame=None, focus=None):
    """Off: f-stop 0 on the edit target's layer, over the shot's. On: the f-stop there
    was. A camera without one gets FSTOP_NEW, one without a focus distance gets focus."""
    layer = stage.GetEditTarget().GetLayer()
    fstop, kept = Sdf.Path(path).AppendProperty("fStop"), Sdf.Path(path).AppendProperty(FSTOP_KEPT)
    now = camera_values(stage, path, frame)
    if on == now["dof"]:
        return
    spec = layer.GetPrimAtPath(path)
    if not on:
        if layer.GetAttributeAtPath(fstop):
            Sdf.CopySpec(layer, fstop, layer, kept)
            spec.RemoveProperty(layer.GetAttributeAtPath(fstop))    # with any keys it has
        UsdGeom.Camera(stage.GetPrimAtPath(path)).CreateFStopAttr().Set(0.0)
        return
    if not now["fstop"]:
        if layer.GetAttributeAtPath(fstop):
            spec.RemoveProperty(layer.GetAttributeAtPath(fstop))
        if layer.GetAttributeAtPath(kept):
            Sdf.CopySpec(layer, kept, layer, fstop)
            spec.RemoveProperty(layer.GetAttributeAtPath(kept))
        if not camera_values(stage, path, frame)["fstop"]:
            _author(UsdGeom.Camera(stage.GetPrimAtPath(path)).CreateFStopAttr(), FSTOP_NEW, frame)
    if not now["focus"] and focus:
        set_focus_distance(stage, path, focus, frame)


# --- keys, for the timeline and the diamonds in Properties (ARCHITECTURE.md 4.13) ---

CAMERA_ATTRS = {"focus": "focusDistance", "fstop": "fStop", "focal": "focalLength"}


def _keyed_attrs(prim):
    """{setting: its attributes}, for everything of a light or a camera that can have keys."""
    names = LIGHT_ATTRS if prim.HasAPI(UsdLux.LightAPI) else CAMERA_ATTRS
    out = {name: [prim.GetAttribute(a)] for name, a in names.items() if prim.GetAttribute(a)}
    xf = UsdGeom.Xformable(prim)
    for op in xf.GetOrderedXformOps() if xf else ():
        kind = op.GetOpType()
        where = ("translate",) if kind == UsdGeom.XformOp.TypeTranslate else \
            ("translate", "rotate") if kind == UsdGeom.XformOp.TypeTransform else \
            () if kind == UsdGeom.XformOp.TypeScale else ("rotate",)
        for name in where if not op.IsInverseOp() else ():
            out.setdefault(name, []).append(op.GetAttr())
    return out


def key_times(stage, path):
    """{setting: [frames with a key]} of the animated settings of a light or a camera."""
    prim = stage.GetPrimAtPath(path)
    out = {}
    for name, attrs in _keyed_attrs(prim).items() if prim else ():
        times = sorted({t for a in attrs for t in a.GetTimeSamples()})
        if times:
            out[name] = times
    return out


def toggle_key(stage, path, name, frame):
    """A key at the frame with the value it has there, or the key that is there away.
    Without its last key the setting keeps that value."""
    prim = stage.GetPrimAtPath(path)
    if name in ("translate", "rotate"):
        if name in light_values(stage, path, frame)["fixed"]:
            raise ValueError("%s has an animated transform of several steps" % path)
        if not key_times(stage, path).get(name):      # an op that can hold it, on this layer
            set_light_value(stage, path, name, light_values(stage, path, frame)[name], frame)
        attr = _keyed_attrs(prim)[name][0]
    else:
        attr = _keyed_attrs(prim)[name][0]
    value = attr.Get(Usd.TimeCode(frame))
    if value is None:
        raise ValueError("%s has no value to key" % attr.GetPath())
    times = attr.GetTimeSamples()
    _keep_keys(attr)
    here = [t for t in times if abs(t - frame) < 1e-6]
    if not here:
        attr.Set(value, Usd.TimeCode(frame))
    elif len(times) > 1:
        attr.ClearAtTime(here[0])
    else:
        attr.GetStage().GetEditTarget().GetLayer().GetAttributeAtPath(attr.GetPath()).ClearInfo("timeSamples")
        attr.Set(value)     # over any keys of the shot below


def move_key(stage, path, names, old, new):
    """Move the keys at a frame, of these settings, to another frame. One that is there is replaced."""
    attrs = {a.GetPath(): a for name, found in _keyed_attrs(stage.GetPrimAtPath(path)).items() if name in names for a in found}
    for attr in attrs.values():
        here = [t for t in attr.GetTimeSamples() if abs(t - old) < 1e-6]
        if here and abs(new - old) > 1e-6:
            _keep_keys(attr)
            value = attr.Get(here[0])
            attr.Set(value, Usd.TimeCode(new))
            attr.ClearAtTime(here[0])


# --- moving a camera with the view (ARCHITECTURE.md 4.12) ----------------------

def _single_matrix(xf):
    ops = xf.GetOrderedXformOps()
    return ops[0] if len(ops) == 1 and ops[0].GetOpType() == UsdGeom.XformOp.TypeTransform and \
        not ops[0].IsInverseOp() else None


def camera_movable(stage, path):
    """Can set_camera_matrix write this camera? Not one animated in several steps."""
    prim = stage.GetPrimAtPath(path) if path else None
    xf = UsdGeom.Xformable(prim) if prim else None
    return bool(xf) and bool(_common(prim) or _single_matrix(xf) or not xf.TransformMightBeTimeVarying())


def set_camera_matrix(stage, path, world, frame=None):
    """Put a camera where the matrix (to the world) says, on the edit target. The
    form of its transform stays; an animated one gets a key at the frame."""
    if not camera_movable(stage, path):
        raise ValueError("%s has an animated transform of several steps" % path)
    prim = stage.GetPrimAtPath(path)
    xf, api = UsdGeom.Xformable(prim), _common(prim)
    t = Usd.TimeCode(frame) if frame is not None else Usd.TimeCode.Default()
    m = Gf.Matrix4d(world)
    if not xf.GetResetXformStack():
        m *= xf.ComputeParentToWorldTransform(t).GetInverse()
    if not api:
        op = _single_matrix(xf)
        if op:
            _author(op.GetAttr(), m if op.GetPrecision() == UsdGeom.XformOp.PrecisionDouble else Gf.Matrix4f(m), frame)
        else:
            reset = xf.GetResetXformStack()
            xf.MakeMatrixXform().Set(m)
            xf.SetResetXformStack(reset)
        return
    _, was, _, pivot, _ = api.GetXformVectors(t)
    turn = _split(m)[1]
    # The same rotation has many sets of angles: the nearest, so that keys don't spin round.
    angles = [a + 360.0 * round((w - a) / 360.0) for a, w in zip(_degrees(turn), was)]
    if Gf.IsClose(_rotation(was), turn, 1e-7):
        angles = was
    # x' = (x - pivot) * linear + pivot + translate
    pivot = Gf.Vec3d(pivot)
    place = m.ExtractTranslation() - pivot + m.TransformDir(pivot)
    set_light_value(stage, path, "translate", tuple(place), frame)
    set_light_value(stage, path, "rotate", tuple(angles), frame)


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


def live_prims(stage):
    """What live_layer_text looks for on the stage: (domes, cameras)."""
    return ([str(p.GetPath()) for p in stage.Traverse() if p.IsA(UsdLux.DomeLight)],
            [str(p) for p in parts.camera_paths(stage)])


def live_layer_text(stage, layer, groups, hide_domes=False, camera=None, film=None, prims=None):
    """The lighting layer as a live pass's server gets it: the file's content
    plus each light's group, and, for a pass that lies over another, domes
    the camera doesn't see (so the pass has an alpha; Punk Ray patch 196).
    film: the stock file the cameras record on (4.5); without one, a camera that
    the shot has on film gets the normal sensor. All cameras: a running server
    can go to another one, but not change its sensor. camera None: none of it.
    prims: live_prims(stage) from before, to save looking through a big stage."""
    domes, cameras = prims or live_prims(stage)
    tmp = Sdf.Layer.CreateAnonymous(".usda")
    tmp.TransferContent(layer)
    for group, paths in groups:
        for path in paths:
            spec = Sdf.CreatePrimInLayer(tmp, path)
            a = spec.attributes.get(GROUP_ATTRS[0]) or Sdf.AttributeSpec(
                spec, GROUP_ATTRS[0], Sdf.ValueTypeNames.String)
            a.default = group
    if hide_domes:
        for path in domes:
            spec = Sdf.CreatePrimInLayer(tmp, path)
            a = spec.attributes.get("visibleInPrimaryRay") or Sdf.AttributeSpec(
                spec, "visibleInPrimaryRay", Sdf.ValueTypeNames.Bool)
            a.default = False
    for cam in sorted({str(camera)} | set(cameras)) if camera else ():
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


def _change_all(attr, change, default):
    """A comp setting counts on every frame: change the value, or every key."""
    times = attr.GetTimeSamples()
    if times:
        _keep_keys(attr)
    for t in times or [Usd.TimeCode.Default()]:
        now = attr.Get(t)
        attr.Set(change(default if now is None else now), t)


def add_light_exposure(stage, path, stops):
    """Move a comp adjustment onto the light: exposure += stops."""
    _change_all(UsdLux.LightAPI(stage.GetPrimAtPath(path)).CreateExposureAttr(), lambda v: v + stops, 0.0)


def tint_light(stage, path, tint):
    """Move a comp tint onto the light: color *= tint (an RGB approximation
    of what the renderer does with the light's spectrum)."""
    _change_all(UsdLux.LightAPI(stage.GetPrimAtPath(path)).CreateColorAttr(),
                lambda c: Gf.Vec3f(*[a * b for a, b in zip(c, tint)]), (1.0, 1.0, 1.0))
