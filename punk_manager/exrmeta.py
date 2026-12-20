"""EXR metadata: enough of the USD context to rebuild a render's scene.

Written into the EXR header when OpenImageIO (Python module or oiiotool) is
available, and always into a <image>.punk.json sidecar as a fallback.
"""
import json
import os
import shutil
import subprocess

KEY = "punk:meta"


def sidecar(path):
    return path + ".punk.json"


def write(path, meta):
    data = json.dumps(meta, sort_keys=True)
    with open(sidecar(path), "w") as fh:
        fh.write(json.dumps(meta, indent=2, sort_keys=True))
    return _embed(path, data)


def _embed(path, data):
    try:
        import OpenImageIO as oiio
        buf = oiio.ImageBuf(path)
        spec = buf.specmod()
        spec.attribute(KEY, data)
        tmp = path + ".tmp.exr"
        if buf.write(tmp):
            os.replace(tmp, path)
            return "header"
    except Exception:
        pass
    tool = shutil.which("oiiotool")
    if tool:
        tmp = path + ".tmp.exr"
        r = subprocess.run([tool, path, "--attrib", KEY, data, "-o", tmp], capture_output=True)
        if r.returncode == 0:
            os.replace(tmp, path)
            return "header"
    return "sidecar"


def read(path):
    try:
        import OpenImageIO as oiio
        inp = oiio.ImageInput.open(path)
        if inp:
            val = inp.spec().getattribute(KEY)
            inp.close()
            if val:
                return json.loads(val)
    except Exception:
        pass
    tool = shutil.which("oiiotool")
    if tool:
        r = subprocess.run([tool, "--info", "-v", "--metamatch", KEY, path], capture_output=True, text=True)
        for line in r.stdout.splitlines():
            line = line.strip()
            if line.startswith(KEY):
                val = line.split(":", 2)[-1].strip()
                if val.startswith('"'):
                    val = json.loads(val)
                try:
                    return json.loads(val)
                except ValueError:
                    break
    if os.path.exists(sidecar(path)):
        with open(sidecar(path)) as fh:
            return json.load(fh)
    return None
