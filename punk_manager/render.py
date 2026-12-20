"""Render passes in separate processes.

Each pass renders through usdrecord in its own process, opening the shot with
a population mask, so only that pass's part is ever composed. The lighting
layer comes in through a small wrapper stage. Metadata goes into the EXR
afterwards, so the catalog can rebuild the scene from the image alone.
"""
import json
import os
import shutil
import subprocess
import time

from pxr import Sdf

from . import config as cfgmod
from . import exrmeta, parts, usdenv

VERSION = 1


def wrapper_path(cfg, shot_path, pass_name):
    d = os.path.join(cfgmod.output_dir(cfg, shot_path), ".punk")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "%s_%s.usda" % (cfgmod.shot_stem(shot_path), pass_name))


def write_wrapper(cfg, shot_path, lighting_path, pass_name):
    """A tiny stage: the lighting layer over the shot."""
    path = wrapper_path(cfg, shot_path, pass_name)
    layer = Sdf.Layer.FindOrOpen(path) or Sdf.Layer.CreateNew(path)
    layer.Clear()
    subs = []
    if lighting_path and os.path.exists(lighting_path):
        subs.append(os.path.abspath(lighting_path))
    subs.append(os.path.abspath(shot_path))
    layer.subLayerPaths[:] = subs
    layer.Save()
    return path


def image_path(cfg, shot_path, pass_name, frame):
    d = os.path.join(cfgmod.output_dir(cfg, shot_path), pass_name)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "%s.%04d.exr" % (pass_name, int(frame)))


def build_command(cfg, wrapper, out_image, mask, frame, camera=None):
    pattern = out_image.rsplit(".", 2)[0] + ".####.exr"
    cmd = cfgmod.usdrecord_cmd(cfg)
    cmd += ["--mask", ",".join(str(p) for p in mask)]
    cmd += ["--frames", "%d" % int(frame)]
    cmd += ["--imageWidth", str(cfg["imageWidth"])]
    # usdrecord's default writes sRGB-encoded values, also into an EXR: the
    # passes are composited and compared as linear images.
    cmd += ["--colorCorrectionMode", "disabled"]
    if cfg.get("purposes"):
        cmd += ["--purposes", ",".join(cfg["purposes"])]
    cam = camera or cfg.get("camera")
    if cam:
        cmd += ["--camera", str(cam)]
    if cfg.get("renderer"):
        cmd += ["--renderer", cfg["renderer"]]
    cmd += [wrapper, pattern]
    return cmd


def pass_job(stage, cfg, shot_path, lighting_path, pass_def, frame, camera=None):
    """Everything needed to render one pass, as plain data. Running it is up
    to the caller: subprocess here, QProcess in the usdview panel."""
    cam = camera or cfg.get("camera") or None
    if cam and not stage.GetPrimAtPath(str(cam)):
        # usdrecord quietly falls back to its own camera for a bad path, and
        # the metadata would then name a camera the image was not shot from.
        raise ValueError("camera %s is not on the stage" % cam)
    wrapper = write_wrapper(cfg, shot_path, lighting_path, pass_def["name"])
    mask = parts.expand_mask(stage, parts.pass_mask(stage, pass_def["prims"], cam))
    out = image_path(cfg, shot_path, pass_def["name"], frame)
    meta = {
        "version": VERSION,
        "stage": os.path.abspath(shot_path),
        "lightingLayer": os.path.abspath(lighting_path) if lighting_path else "",
        "frame": int(frame),
        "camera": str(camera or cfg.get("camera") or ""),
        "renderer": cfg.get("renderer") or "default",
        "pass": dict(pass_def),
        "parts": parts.parts_of(cfg, pass_def["prims"]),
        "mask": [str(p) for p in mask],
    }
    return {"cmd": build_command(cfg, wrapper, out, mask, frame, camera), "image": out, "meta": meta}


def _from_output(output, label):
    for line in (output or "").splitlines():
        if line.strip().startswith(label + ":"):
            return line.split(":", 1)[1].strip()
    return None


def finish_job(job, seconds, output=""):
    # usdrecord prints what it actually used; record that over what was asked.
    plugin = _from_output(output, "Renderer plugin")
    if plugin:
        job["meta"]["renderer"] = plugin
    cam = _from_output(output, "Camera")
    if cam:
        job["meta"]["camera"] = cam
    job["meta"]["renderSeconds"] = round(seconds, 3)
    job["meta"]["renderedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    return exrmeta.write(job["image"], job["meta"])


def run_job(job, log=print):
    log("render: " + " ".join(job["cmd"]))
    exe = job["cmd"][0]
    if not shutil.which(exe) and not os.path.exists(exe):
        raise RuntimeError("Cannot find %r. Set \"usdrecord\" in punk_manager.json." % exe)
    t0 = time.time()
    r = subprocess.run(job["cmd"], capture_output=True, text=True, env=usdenv.child_env(job["cmd"]))
    dt = time.time() - t0
    if r.returncode != 0 or not os.path.exists(job["image"]):
        raise RuntimeError("usdrecord failed (%d):\n%s" % (r.returncode, r.stderr[-4000:]))
    where = finish_job(job, dt, r.stdout + r.stderr)
    log("wrote %s in %.1fs (metadata in %s)" % (job["image"], dt, where))
    return job["image"]


def composite(images, out_path):
    """Composite rendered passes front to back (images[0] is the front).
    Uses OpenImageIO; returns None if it is not available."""
    if not images:
        return None
    try:
        import OpenImageIO as oiio
        from OpenImageIO import ImageBufAlgo
        acc = oiio.ImageBuf(images[-1])
        for img in reversed(images[:-1]):
            acc = ImageBufAlgo.over(oiio.ImageBuf(img), acc)
        acc.write(out_path)
        return out_path
    except ImportError:
        pass
    tool = shutil.which("oiiotool")
    if tool:
        # "a b --over" is a over b, so ((f0 over f1) over f2) ...
        cmd = [tool, images[0]]
        for img in images[1:]:
            cmd += [img, "--over"]
        cmd += ["-o", out_path]
        if subprocess.run(cmd).returncode == 0:
            return out_path
    return None


def dump(job):
    return json.dumps({k: v for k, v in job.items()}, indent=2)
