"""Private Linux PC preview. Executed locally or on the existing direct SSH transport.

No TCP listeners, shared display, stored VNC password or persistent Linux daemon.
The supervisor owns only the children it created. EOF cancels even a pending build.
"""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time


def report(**values):
    print(json.dumps(values), flush=True)


def fail(code):
    report(code=code)
    raise SystemExit(1)


def projects(root):
    if not (root/"tools/escreen").is_file() or not (root/"sim/tools/xfocus.c").is_file():
        fail("NOT_PROJECT")
    apps = {}
    for folder in sorted((root/"apps").iterdir()):
        app = folder.name
        if not re.fullmatch("[a-zA-Z0-9_]{1,64}", app) or folder.is_symlink() or not (folder/"CMakeLists.txt").is_file():
            continue
        try:
            with (folder/"base/info.json").open("rb") as f:
                info = json.loads(f.read(32768))
            if info["id"] == app:
                apps[app] = str(info["name"].get("zh-cn") or app)[:60]
        except (OSError, ValueError, AttributeError, TypeError, KeyError):
            continue
        if len(apps) == 128:
            break
    if not apps:
        fail("NOT_PROJECT")
    return apps


@contextlib.contextmanager
def child(args, env, **options):
    io = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    proc = subprocess.Popen(args, env=env, start_new_session=True, **{**io, **options})
    try:
        yield proc
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()


def run(args, env, timeout, error):
    until = time.monotonic()+timeout
    with child(args, env) as proc:
        while proc.poll() is None:
            if select.select([sys.stdin], [], [], .2)[0]:
                raise SystemExit  # peer gone (or premature input)
            if time.monotonic() > until:
                fail("SIM_TIMEOUT")
        if proc.returncode:
            fail(error)


def bridge(sock, app, server):
    # -inetd uses one connected duplex socket, never a listening VNC port.
    report(phase="ready")
    if not select.select([sys.stdin], [], [], 10)[0] or os.read(0, 1) != b"1":
        return
    while app.poll() is None and server.poll() is None:
        for reader in select.select([0, sock], [], [], .25)[0]:
            if reader == 0:
                data = os.read(0, 65536)
                if not data:
                    return
                sock.sendall(data)
            else:
                data = sock.recv(65536)
                if not data:
                    return
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()


def preview(root, app, work, cache):
    env = {k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "LANG", "USER", "LC_ALL")}
    env.update(PGS_SHARE_DIR=str(root), PGS_DATA_DIR=str(work/"data"), PGS_SIM_BIN_DIR=str(cache/"bin"),
               SDL_VIDEODRIVER="x11", SDL_AUDIODRIVER="dummy", XAUTHORITY=str(work/"auth"))
    report(phase="building")
    run(["make", "sim", "PGS_APPS="+app, "PGS_JOBS=4", "SIM_BUILD_DIR="+str(cache)], env, 600, "SIM_BUILD")
    run(["gcc", "-O2", "-o", str(work/"focus"), "sim/tools/xfocus.c", "-lX11"], env, 30, "SIM_DEPS")
    # FamilyWild, any display number; only this private X server uses the cookie.
    def field(data):
        return struct.pack(">H", len(data))+data
    (work/"auth").write_bytes(b"\xff\xff"+field(b"")+field(b"")+field(b"MIT-MAGIC-COOKIE-1")+field(os.urandom(16)))
    report(phase="starting")
    with contextlib.ExitStack() as stack:
        x = stack.enter_context(child(["Xvfb", "-displayfd", "1", "-screen", "0", "1024x600x24",
                                       "-nolisten", "tcp", "-auth", env["XAUTHORITY"]], env, stdout=subprocess.PIPE))
        if not select.select([x.stdout], [], [], 8)[0]:
            fail("SIM_DISPLAY")
        display = x.stdout.readline(20).strip()
        if not display.isdigit():
            fail("SIM_DISPLAY")
        env["DISPLAY"] = ":"+display.decode()
        proc = stack.enter_context(child([str(cache/"bin"/("pgs_"+app))], env))
        run([str(work/"focus"), env["DISPLAY"], "LVGL", "--wait", "8"], env, 12, "SIM_DISPLAY")
        left, right = socket.socketpair()
        with left, right:
            vnc = stack.enter_context(child(["x11vnc", "-inetd", "-norc", "-nopw", "-once", "-nosel", "-noremote",
                                             "-nolookup", "-noshm", "-noxdamage", "-display", env["DISPLAY"],
                                             "-clip", "536x240+244+180"], env, stdin=right, stdout=right))
            right.close()
            bridge(left, proc, vnc)


def main():
    os.umask(0o077)
    params = json.loads(sys.stdin.buffer.readline(8192))
    root = Path(params["folder"]).resolve(strict=True)
    os.chdir(root)
    apps = projects(root)
    app = params["app"]
    if not app:
        report(apps=apps)
        return
    if app not in apps:
        fail("SIM_APP")
    if not all(shutil.which(c) for c in ("make", "gcc", "cmake", "Xvfb", "x11vnc")):
        fail("SIM_DEPS")
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:24]
    cache = Path.home()/".cache"/"boardduet"/("sim-"+key)
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = cache.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        fail("SIM_CACHE")
    with (cache/".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fail("SIM_BUSY")
        with tempfile.TemporaryDirectory(prefix="bd-sim-") as work:
            preview(root, app, Path(work), cache)


if __name__ == "__main__":
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, lambda *_: sys.exit(0))
    try:
        main()
    except (OSError, ValueError, KeyError):
        with contextlib.suppress(OSError):
            report(code="SIM_FAILED")
