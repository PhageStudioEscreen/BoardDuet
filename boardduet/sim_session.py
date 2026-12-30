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


def catalog(root, detail=None):
    """Include unfinished application folders, but never run project code."""
    directory = root/"apps"
    if directory.is_symlink() or not directory.is_dir() or not (root/"tools/escreen").is_file():
        fail("NOT_PROJECT")
    apps, metadata, runnable, reserved = {}, {}, [], []
    simulator = (root/"sim/tools/xfocus.c").is_file()
    for folder in sorted(directory.iterdir(), key=lambda path: path.name.casefold()):
        app = folder.name
        if not re.fullmatch("[A-Za-z_][A-Za-z0-9_]{0,99}", app):
            continue
        if detail is not None and app != detail:
            continue
        if len(apps)+len(reserved) >= 512:
            fail("APP_LIMIT")
        if folder.is_symlink() or not folder.is_dir():
            reserved.append(app)
            continue
        apps[app] = app
        meta = folder/"base/info.json"
        if meta.parent.is_symlink() or meta.is_symlink() or not meta.is_file():
            continue
        try:
            with meta.open("rb") as f:
                raw = f.read(65537)
                if len(raw) > 65536:
                    continue
                info = json.loads(raw)
            if info["id"] != app:
                continue
            metadata[app] = {key: value.strip()[:limit] for key, limit in (("version", 32), ("author", 128 if detail else 60))
                             if isinstance(value := info.get(key), str) and value.isprintable() and value.strip()}
            if detail:
                # A focused comparison is read-only even for an unfinished
                # project. Never execute its CLI or return arbitrary JSON.
                for field, prefix, limit in (("name", "name", 128), ("description", "description", 512)):
                    values = info.get(field)
                    if isinstance(values, dict):
                        for lang, suffix in (("zh-cn", ""), ("en", "_en")):
                            value = values.get(lang)
                            if isinstance(value, str):
                                metadata[app][prefix+suffix] = " ".join(value.split())[:limit]
                deps = info.get("dependencies")
                core = deps.get("pgs_core") if isinstance(deps, dict) else None
                if isinstance(core, dict) and isinstance(core.get("version"), str):
                    metadata[app]["core"] = core["version"][:32]
            name = info["name"].get("zh-cn") or info["name"].get("en")
            if isinstance(name, str) and name.isprintable() and name.strip():
                apps[app] = name.strip()[:60]
            if simulator and len(app) <= 64 and (folder/"CMakeLists.txt").is_file():
                runnable.append(app)
        except (OSError, ValueError, AttributeError, TypeError, KeyError, RecursionError):
            continue
    return dict(apps=apps, metadata=metadata, runnable=runnable, reserved=reserved)


def projects(root):
    rows = catalog(root)
    apps = {app: rows["apps"][app] for app in rows["runnable"]}
    if not apps:
        fail("NOT_PROJECT")
    return apps, {app: rows["metadata"][app] for app in apps if rows["metadata"][app]}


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


@contextlib.contextmanager
def audio_sink(work, env):
    """A per-preview virtual sound card. Never open the host's default source."""
    env.update(SDL_AUDIODRIVER="dummy", PGS_SND_CARD="null")
    with contextlib.ExitStack() as stack:
        capture = None
        if shutil.which("pulseaudio") and shutil.which("parec"):
            address = str(work/"pulse.sock")
            private = dict(env, XDG_RUNTIME_DIR=str(work), XDG_CONFIG_HOME=str(work/"config"), PULSE_STATE_PATH=str(work/"pulse-state"),
                           PULSE_RUNTIME_PATH=str(work/"pulse-runtime"), PULSE_SERVER="unix:"+address)
            try:
                daemon = stack.enter_context(child([
                    "pulseaudio", "-n", "--daemonize=no", "--exit-idle-time=-1", "--use-pid-file=no",
                    "--disable-shm=yes", "-L", "module-null-sink sink_name=screen rate=48000 channels=2",
                    "-L", "module-native-protocol-unix socket="+address+" auth-anonymous=1"], private))
                for _ in range(100):
                    if daemon.poll() is not None or os.path.exists(address):
                        break
                    time.sleep(.02)
                if daemon.poll() is None and os.path.exists(address):
                    reader = stack.enter_context(child(["parec", "--raw", "--device=screen.monitor",
                        "--format=s16le", "--channels=1", "--rate=24000", "--latency-msec=40"],
                        private, stdout=subprocess.PIPE))
                    time.sleep(.08)
                    if reader.poll() is None:
                        env.update(private, SDL_AUDIODRIVER="pulseaudio", PGS_SND_CARD="pulse", PULSE_SINK="screen")
                        capture = reader
            except OSError:
                pass  # Visual simulation remains available without the audio packages.
        yield capture


def bridge(sock, app, server, audio):
    # -inetd uses one connected duplex socket, never a listening VNC port.
    report(phase="ready", framed=True, audio=bool(audio))
    if not select.select([sys.stdin], [], [], 10)[0] or os.read(0, 1) != b"1":
        return
    sources = [0, sock]
    if audio:
        sources.append(audio.stdout)
    tail = b""
    while app.poll() is None and server.poll() is None:
        for reader in select.select(sources, [], [], .25)[0]:
            if reader == 0:
                data = os.read(0, 65536)
                if not data:
                    return
                sock.sendall(data)
                continue
            if reader is sock:
                data = sock.recv(65536)
                if not data:
                    return
                kind = b"V"
            else:
                chunk = os.read(reader.fileno(), 4096)
                if not chunk:
                    sources.remove(reader)
                    continue
                tail += chunk
                if len(tail) < 960:
                    continue
                size = len(tail) & ~1
                data, tail = tail[:size], tail[size:]
                if not data.strip(b"\0"):
                    continue
                kind = b"A"
            sys.stdout.buffer.write(struct.pack(">cI", kind, len(data))+data)
            sys.stdout.buffer.flush()


def preview(root, app, work, cache):
    env = {k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "LANG", "USER", "LC_ALL")}
    env.update(PGS_SHARE_DIR=str(root), PGS_DATA_DIR=str(work/"data"), PGS_SIM_BIN_DIR=str(cache/"bin"),
               SDL_VIDEODRIVER="x11", XAUTHORITY=str(work/"auth"))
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
        audio = stack.enter_context(audio_sink(work, env))
        proc = stack.enter_context(child([str(cache/"bin"/("pgs_"+app))], env))
        run([str(work/"focus"), env["DISPLAY"], "LVGL", "--wait", "8"], env, 12, "SIM_DISPLAY")
        left, right = socket.socketpair()
        with left, right:
            vnc = stack.enter_context(child(["x11vnc", "-inetd", "-norc", "-nopw", "-once", "-nosel", "-noremote",
                                             "-nolookup", "-noshm", "-noxdamage", "-display", env["DISPLAY"],
                                             "-clip", "536x240+244+180"], env, stdin=right, stdout=right))
            right.close()
            bridge(left, proc, vnc, audio)


def main(*, attached=False):
    os.umask(0o077)
    params = json.loads(sys.stdin.buffer.readline(8192))
    root = Path.cwd() if attached else Path(params["folder"]).resolve(strict=True)
    os.chdir(root)
    if params.get("checkout"):
        current = os.stat(".")
        if params["checkout"] != dict(root=str(root), device=current.st_dev, inode=current.st_ino):
            fail("PROJECT_OFFLINE")
    if params.get("catalog") is True:
        report(**catalog(root, params.get("detail")))
        return
    apps, metadata = projects(root)
    app = params["app"]
    if not app:
        report(apps=apps, metadata=metadata)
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


def supervise(*, attached=False):
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, lambda *_: sys.exit(0))
    try:
        main(attached=attached)
    except (OSError, ValueError, KeyError):
        with contextlib.suppress(OSError):
            report(code="SIM_FAILED")


if __name__ == "__main__":
    supervise()
