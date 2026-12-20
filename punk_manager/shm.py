"""Read a render server's image from shared memory.

The layout is serve/shm.h (keep the two in step): a 128-byte header, a table
of AOVs, then one block of pixels per AOV. The server marks an image as being
written by making the header's sequence number odd, so a reader copies and
then checks the number hasn't moved.
"""
import mmap
import os
import struct
import time

import numpy as np

MAGIC = b"PUNKSHM1"
VERSION = 1
_HEADER = struct.Struct("<8sIIQIIIIIIQIIdQ")
_FIELDS = ("magic", "version", "headerSize", "seq", "width", "height", "capWidth", "capHeight",
           "numAovs", "flags", "editId", "spp", "converged", "seconds", "images")
_AOV = struct.Struct("<40sIIQQ")
_TABLE_AT = 128


class Image:
    """One server's shared-memory file, mapped read-only."""

    def __init__(self, name):
        self.name = name
        path = name if os.path.isabs(name) and os.path.exists(name) else "/dev/shm/" + name.lstrip("/")
        with open(path, "rb") as fh:
            self._map = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
        head = self.header()
        if head["magic"] != MAGIC or head["version"] != VERSION:
            raise RuntimeError("%s is not a version %d render server image" % (path, VERSION))
        self.aovs = {}
        for i in range(head["numAovs"]):
            name_, fmt, comps, offset, _ = _AOV.unpack_from(self._map, _TABLE_AT + i * _AOV.size)
            self.aovs[name_.split(b"\0")[0].decode()] = {
                "dtype": np.dtype("<i4") if fmt == 1 else np.dtype("<f4"),
                "components": comps, "offset": offset}

    def close(self):
        self._map.close()

    def header(self):
        return dict(zip(_FIELDS, _HEADER.unpack_from(self._map, 0)))

    def seq(self):
        return struct.unpack_from("<Q", self._map, 16)[0]

    def read(self, aovs=("color",), timeout=1.0):
        """Copies of the named AOVs from one image, rows top-down, with that
        image's header: ({name: array (h, w, components)}, header)."""
        deadline = time.time() + timeout
        while True:
            before = self.header()
            if before["seq"] % 2 == 0:
                w, h = before["width"], before["height"]
                out = {}
                for name in aovs:
                    a = self.aovs[name]
                    n = a["components"]
                    arr = np.frombuffer(self._map, dtype=a["dtype"], count=w * h * n, offset=a["offset"])
                    # Hydra's rows are bottom-up; the copy is what makes this ours.
                    out[name] = arr.reshape(h, w, n)[::-1].copy()
                if self.seq() == before["seq"]:
                    return out, before
            if time.time() > deadline:
                raise TimeoutError("the server kept writing %s for %.1f s" % (self.name, timeout))
            time.sleep(0.0005)
