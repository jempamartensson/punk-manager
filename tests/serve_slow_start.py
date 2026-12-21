"""A render server that takes long to say hello isn't given up on, and doesn't block the window.

  python tests/serve_slow_start.py [--hello 3] [--limit 1]

punk-serve says hello after its first look at the stage; a heavy scene with an 8k sky took longer than the 30 s the
app gave it, and it stopped healthy servers one after the other. No renderer is needed: the server here is a fake
that only opens the socket, waits, and says hello. --limit is what the app's time limit is set to.
"""
import argparse
import json
import os
import socket
import stat
import struct
import sys
import tempfile
import time

if "--socket" in sys.argv:   # the fake server
    sock, wait = sys.argv[sys.argv.index("--socket") + 1], float(os.environ["FAKE_HELLO"])
    if os.path.exists(sock):
        os.unlink(sock)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(sock)
    s.listen(1)
    if wait < 0:             # one that ends before its hello, the first time
        flag = os.environ["FAKE_FLAG"]
        if not os.path.exists(flag):
            open(flag, "w").close()
            time.sleep(-wait)
            sys.exit(5)
        wait = 0.2
    time.sleep(wait)
    c, _ = s.accept()
    data = json.dumps({"type": "hello", "pid": os.getpid()}).encode()
    c.sendall(struct.pack("<I", len(data)) + data)
    while c.recv(1 << 16):
        pass
    sys.exit(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from punk_manager import config as cfgmod, serve, session  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--hello", type=float, default=3.0)
ap.add_argument("--limit", type=float, default=1.0)
a = ap.parse_args()
failures = 0


def check(ok, text):
    global failures
    print("%s  %s" % ("PASS" if ok else "FAIL", text), flush=True)
    failures += not ok


with tempfile.TemporaryDirectory() as tmp:
    fake = os.path.join(tmp, "fake-serve")
    with open(fake, "w") as fh:
        fh.write("#!/bin/sh\nexec '%s' '%s' \"$@\"\n" % (sys.executable, os.path.abspath(__file__)))
    os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
    serve.binary = lambda cfg: fake
    serve.HELLO_TIMEOUT = a.limit
    os.environ["FAKE_FLAG"] = os.path.join(tmp, "ended-once")
    shot = os.path.join(tmp, "shot.usda")
    with open(shot, "w") as fh:
        fh.write("#usda 1.0\n")
    cfg = cfgmod.load_config(shot, None)

    def run(name, hello, seconds):
        """(the session's states, the longest poll, seconds until it ran)"""
        os.environ["FAKE_HELLO"] = str(hello)
        ses = session.Session(cfg, shot, name, ["/"], "/cam")
        states, longest, t0, ran = [], 0.0, time.time(), None
        try:
            ses.start()
            while time.time() - t0 < seconds and ran is None:
                t = time.time()
                events = ses.poll()
                longest = max(longest, time.time() - t)
                states += [e["state"] for e in events if e["type"] == "session"]
                if ses.state == "running":
                    ran = time.time() - t0
                time.sleep(0.005)
            return states, longest, ran, ses.respawns
        finally:
            ses.close()

    states, longest, ran, respawns = run("slow", a.hello, a.hello + 10)
    check(states == ["starting", "running"] and respawns == 0,
          "hello after %.0f s with a limit of %.0f s: one server, %s" % (a.hello, a.limit, " -> ".join(states)))
    check(ran is not None and ran < a.hello + 1.5, "and it runs as soon as it has said hello (%s s)" % (
        "%.1f" % ran if ran else "never"))
    check(longest < 0.2, "the window is never held up: longest poll %.0f ms" % (1000 * longest))
    states, longest, ran, respawns = run("ends", -0.5, 15)
    check(states == ["starting", "ended", "starting", "running"] and respawns == 1,
          "a server that ends before its hello is replaced: " + " -> ".join(states))

print("serve_slow_start: %s" % ("all passed" if not failures else "%d FAILED" % failures))
sys.exit(1 if failures else 0)
