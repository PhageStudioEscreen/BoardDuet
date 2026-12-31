"""Fixed Linux SDK operations. Also sent verbatim to the chosen SSH host / firmware container."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

STORE = ".boardduet-sdk"
FULL = "BoardDuet-RK3506"


class Refusal(Exception):
    pass


def need(ok, code="SDK_CHANGED"):
    if not ok:
        raise Refusal(code)


STREAM = False


def transfer(phase,done=0,total=0):
    if STREAM:
        print(json.dumps(dict(transfer=[phase,done,total,"",0])),flush=True)


def digest(path):
    h = hashlib.sha256()
    size=path.stat().st_size
    transfer("verify",0,size)
    with path.open("rb") as stream:
        for part in iter(lambda: stream.read(1024*1024), b""):
            h.update(part)
            transfer("verify",stream.tell(),size)
    return h.hexdigest()


def command(cwd, args, code, timeout=900, *, download=None, archive=None, size=0):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="https",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS="1")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS"):
        env.pop(name, None)
    with subprocess.Popen(args,cwd=cwd,env=env,stdin=archive or subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) as proc:
        try:
            if STREAM and (download or archive):
                deadline=time.monotonic()+timeout
                while True:
                    # tar and its parent share a read offset on Linux.
                    count=archive.tell() if archive else download.stat().st_size if download.exists() else 0
                    need(count<=size,"SDK_INTEGRITY")
                    transfer("import" if archive else "download",count,size)
                    if proc.poll() is not None:
                        break
                    need(time.monotonic()<deadline,code)
                    try:
                        proc.wait(timeout=.25)
                    except subprocess.TimeoutExpired:
                        pass
            need(proc.wait(timeout=timeout)==0,code)
        finally:
            if proc.poll() is None:
                proc.kill()


def key(scope, spec):
    value = spec["revision"] if scope == "full" else spec["sha256"]
    need(re.fullmatch("[0-9a-f]{40}" if scope == "full" else "[0-9a-f]{64}", value))
    return scope+"-"+value


def receipt(base, scope):
    link = base/"sdk"
    if not os.path.lexists(link):
        return None
    need(link.is_symlink(), "SDK_EXTERNAL")
    parts = Path(os.readlink(link)).parts
    need(len(parts) == 3 and parts[0] == STORE and parts[2] == "sdk"
         and re.fullmatch(scope+"-[0-9a-f]{40,64}", parts[1]), "SDK_EXTERNAL")
    dest = base.joinpath(*parts)
    need(dest.is_dir() and dest.resolve() == dest)
    file = dest.parent/"ready.json"
    need(file.is_file() and not file.is_symlink())
    row = json.loads(file.read_bytes())
    need(row["key"] == parts[1] and row["inode"] == dest.stat().st_ino and isinstance(row["version"], str))
    return row


def inspect(base, scope):
    parent = base.parent if scope == "full" else base
    need(parent.is_dir() and parent.resolve() == parent, "SDK_PATH")
    need(not base.is_symlink() and not (base/STORE).is_symlink(), "SDK_EXTERNAL")
    if base.exists() and scope == "full":
        need((base/STORE).is_dir(), "SDK_EXTERNAL")
    if (base/STORE).exists():
        marker = base/STORE/"owner"
        need(marker.is_file() and not marker.is_symlink() and marker.read_text() == scope, "SDK_EXTERNAL")
    found = receipt(base, scope)
    usable = bool(found)
    if scope=="full":
        usable = usable and not (base/"escreen").is_symlink() and all(
            (base/name).is_file() for name in ("escreen/tools/escreen","sdk/build.sh","sdk/buildroot/Makefile"))
    tools = ["curl", "tar", "make", "openssl"] + (["git", "gzip", "python2"] if scope=="full" else ["zstd"])
    missing = [t for t in tools if not shutil.which(t) and not (t=="python2" and shutil.which("python2.7"))]
    return dict(root=str(base), parent=str(parent), current=found, usable=usable, missing=missing,
                writable=os.access(base if base.exists() else parent, os.W_OK),
                free=shutil.disk_usage(parent).free, inode=parent.stat().st_ino,
                compatible=sys.platform=="linux" and platform.machine().lower() in ("amd64","x86_64")
                and sys.version_info >= (3,10))


def bootstrap_files(sdk, spec):
    files = [sdk/name for name in ("prepare.py", "default.xml", "sdk.lock.json")]
    need(all(f.is_file() and not f.is_symlink() and f.stat().st_size <= 1024*1024 for f in files))
    contents = [f.read_bytes() for f in files]
    need(hashlib.sha256(b"".join(hashlib.sha256(b).digest() for b in contents)).hexdigest()==spec["sha256"],
         "SDK_INTEGRITY")
    need(len(ET.fromstring(contents[1]).findall("project")) == spec["projects"], "SDK_INTEGRITY")
    lock = json.loads(contents[2])
    need(sum(p["size"] for p in lock["parts"]) == spec["size"], "SDK_INTEGRITY")
    return lock["parts"]


def fetch_sdk(slot, spec):
    sdk = slot/"sdk"
    if not sdk.exists():
        with tempfile.TemporaryDirectory(dir=slot) as tmp:
            stage = Path(tmp)/"checkout"
            command(tmp, ["git", "init", "-q", "--template=", str(stage)], "SDK_FETCH")
            for args in (["remote", "add", "origin", spec["repository"]],
                         ["fetch", "-q", "--no-tags", "--depth=1", "origin", spec["revision"]],
                         ["checkout", "-q", "--detach", spec["revision"]]):
                command(stage, ["git","-c","core.hooksPath=/dev/null",*args], "SDK_FETCH")
            bootstrap_files(stage, spec)
            need(not os.path.lexists(sdk))
            stage.rename(sdk)
    bootstrap_files(sdk, spec)


def sync_sdk(slot, spec, current):
    sdk = slot/"sdk"
    parts = bootstrap_files(sdk, spec)
    args = [sys.executable, "-IB", "prepare.py", "--sync"]
    if current:
        cache = slot.parent/current["key"]/"sdk/.downloads"
        if all((cache/r["name"]).is_file() and not (cache/r["name"]).is_symlink()
               and (cache/r["name"]).stat().st_size == r["size"] for r in parts):
            # prepare.py rechecks every digest; never copy an old working tree.
            args += ["--assets", str(cache)]
    command(sdk, args, "SDK_SYNC", timeout=7200)


def verify_sdk(slot, spec):
    sdk = slot/"sdk"
    bootstrap_files(sdk, spec)
    need((sdk/".repo/manifest.xml").is_symlink() and os.readlink(sdk/".repo/manifest.xml") == "sdk.xml"
         and (sdk/"build.sh").is_file() and (sdk/"buildroot/Makefile").is_file(), "SDK_VERIFY")
    command(sdk, [sys.executable, "-IB", "prepare.py", "--verify"], "SDK_VERIFY", timeout=240)


def verify_app(sdk):
    transfer("testSdk")
    out = sdk/"buildroot/output/rk3506"
    gcc = out/"host/bin/arm-buildroot-linux-gnueabihf-gcc"
    need((out/"staging/usr/include").is_dir() and (out/"staging/usr/lib").is_dir()
         and gcc.is_file() and (out/"host/bin/cmake").is_file(), "SDK_VERIFY")
    command(out, ["sh", "-ec", 'test "$("$1" -dumpmachine)" = arm-buildroot-linux-gnueabihf && '
                  'test "$("$1" -print-sysroot)" -ef staging && host/bin/cmake --version', "check", str(gcc)],
            "SDK_VERIFY", timeout=30)


def app_sdk(slot, spec):
    sdk = slot/"sdk"
    if sdk.is_dir():
        return verify_app(sdk)
    part = slot/"toolchain.part"
    need(not part.is_symlink() and (not part.exists() or part.is_file() and part.stat().st_nlink == 1))
    if not part.exists() or part.stat().st_size < spec["size"]:
        command(slot, ["curl","-q","-fsSL","--proto","=https","--proto-redir","=https",
                       "--connect-timeout","20","--continue-at","-","-o",str(part),spec["url"]], "SDK_FETCH",
                download=part,size=spec["size"])
    if part.stat().st_size != spec["size"] or digest(part) != spec["sha256"]:
        part.unlink()
        raise Refusal("SDK_INTEGRITY")
    with tempfile.TemporaryDirectory(dir=slot) as tmp:
        stage = Path(tmp)/"sdk"
        stage.mkdir()
        with part.open("rb",buffering=0) as source:
            command(stage,["tar","--zstd","--no-same-owner","-xf","-"],"SDK_VERIFY",
                    archive=source,size=spec["size"])
        verify_app(stage)
        need(not os.path.lexists(sdk))
        stage.rename(sdk)


def operate(p):
    scope, op = p["scope"], p["op"]
    need(scope in ("app","full"))
    base = Path(p["parent"])/(FULL if scope=="full" else "")
    need(base.is_absolute() and ".." not in base.parts, "SDK_PATH")
    facts = inspect(base, scope)
    if op == "probe":
        return facts
    need(facts["compatible"] and not facts["missing"] and facts["writable"], "SDK_TOOLS")
    need(facts["inode"] == p["inode"] and facts["current"] == p["current"])
    store = base/STORE
    if not store.exists():
        need(op=="init")
        if scope == "full":
            base.mkdir()
        store.mkdir(mode=0o700)
        with (store/"owner").open("x") as f:
            f.write(scope)
    with os.fdopen(os.open(store/"lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600),"rb") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = receipt(base, scope)
        need(current == p["current"])
        spec = p["spec"]
        name = key(scope, spec)
        slot = store/name
        need(not slot.is_symlink() and not (slot/"sdk").is_symlink())
        if op == "init":
            if not slot.exists():
                # A lower bound only: expanded sources and build output need extra space.
                need(facts["free"] >= spec["size"], "SDK_SPACE")
            slot.mkdir(mode=0o700,exist_ok=True)
            return dict(root=str(base))
        need(slot.is_dir())
        ready = slot/"ready.json"
        need(not ready.is_symlink())
        if ready.exists():
            previous = json.loads(ready.read_bytes())
            need(previous["key"]==name and (slot/"sdk").is_dir()
                 and (slot/"sdk").stat().st_ino==previous["inode"])
        if op in ("checkRemoval","remove"):
            # Only managed application toolchains are disposable. Full SDK
            # trees, checkouts and the live compiler are never deletion targets.
            need(scope=="app" and ready.is_file() and previous["inode"]==p["installedInode"])
            need(not current or current["key"]!=name, "SDK_IN_USE")
            if op=="remove":
                need(receipt(base,scope)==current)
                shutil.rmtree(slot)
            return {}
        if op == "fetch":
            if scope=="full":
                fetch_sdk(slot,spec)
            else:
                app_sdk(slot,spec)
            return {}
        if op == "sync" and scope=="full":
            if not ready.exists() and not (current and current["key"] == name):
                sync_sdk(slot,spec,current)
            return {}
        need(op=="activate")
        if scope=="full":
            verify_sdk(slot,spec)
            need((base/"escreen/tools/escreen").is_file() and not (base/"escreen").is_symlink(), "SDK_VERIFY")
            # Buildroot resolves physical paths; both paths must see the same checkout.
            peer = slot/"escreen"
            if not os.path.lexists(peer):
                peer.symlink_to("../../escreen")
            need(peer.is_symlink() and peer.resolve(strict=True)==base/"escreen")
        else:
            verify_app(slot/"sdk")
        row = dict(key=name, inode=(slot/"sdk").stat().st_ino,
                   version=spec["revision"][:12] if scope=="full" else spec["url"].split("/")[-2].removeprefix("toolchain-v"))
        need(receipt(base,scope)==current)
        if not current or current["key"] != name:
            with tempfile.TemporaryDirectory(dir=store) as tmp:
                marker = Path(tmp)/"ready"
                marker.write_text(json.dumps(row))
                marker.replace(ready)
                destination = Path(STORE)/name/"sdk"
                if current:
                    link = Path(tmp)/"sdk"
                    link.symlink_to(destination)
                    need(receipt(base,scope)==current)
                    link.replace(base/"sdk")
                else:
                    # A directory or file created since the initial probe must survive.
                    (base/"sdk").symlink_to(destination)
        return dict(root=str(base), current=row)


def run(p):
    try:
        return operate(p)
    except Refusal as exc:
        return dict(error=str(exc))
    except BlockingIOError:
        return dict(error="BUSY")
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired, ET.ParseError):
        return dict(error="SDK_IO")


if __name__ == "__main__":
    request=json.load(sys.stdin)
    STREAM=request.pop("stream",False) is True
    print(json.dumps(run(request)))
