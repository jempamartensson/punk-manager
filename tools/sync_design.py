"""Copy what the app shows from the shared design folder.  python tools/sync_design.py [~/dev/punk-ui]

punk_manager/design/ is a copy: change the design in punk-ui, then run this.
"""
import json
import os
import shutil
import sys

SKIP = ("Punk Wave", "Punk Post")     # icon groups of the other apps
here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else "~/dev/punk-ui")
dst = os.path.join(here, "punk_manager", "design")
with open(os.path.join(src, "icons", "icons.json")) as fh:
    files = ["icons/" + e["file"] for e in json.load(fh) if e["group"] not in SKIP]
shutil.rmtree(dst, ignore_errors=True)
for f in ["tokens.json"] + files:
    os.makedirs(os.path.dirname(os.path.join(dst, f)), exist_ok=True)
    shutil.copyfile(os.path.join(src, f), os.path.join(dst, f))
print("%d files in %s" % (len(files) + 1, dst))
