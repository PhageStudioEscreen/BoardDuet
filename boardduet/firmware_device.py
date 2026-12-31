"""Fixed, device-only upgrade recipe. No config bytes or device identifiers on stdout."""
import contextlib
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

DEFAULT_WLAN = "6f8fea10094091e6292c9ae4735b8b5f881daabce0c30f7362dbfc9471a809e4"
LIMIT = 2 * 1024 * 1024


class Refused(Exception):
    pass


def check(ok, error="UNSAFE"):
    if not ok:
        raise Refused(error)


def private_path(path, private=False, folder=False):
    st = path.lstat()
    check(st.st_uid == os.geteuid() and not st.st_mode & (0o077 if private else 0o022))
    check(stat.S_ISDIR(st.st_mode) if folder else stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
    return st


def read(path, *, private=False, limit=LIMIT):
    try:
        before = private_path(path, private)
    except FileNotFoundError:
        return None
    check(0 < before.st_size <= limit)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        check(os.path.samestat(before, os.fstat(src.fileno())))
        data = src.read(limit + 1)
    check(len(data) == before.st_size)
    return data


def sync(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def staged(dest, data):
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as f:
        path = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            yield path
        finally:
            path.unlink(missing_ok=True)


@contextlib.contextmanager
def profile_lock(root, kind, candidate):
    if kind == "sources":
        # Use the firmware's own policy parser AND its exclusive package lock.
        from pgs_pkg.client import Client
        lock = root / "userdata/pgs/cache/.lock"
        if os.path.lexists(lock):
            private_path(lock)
        client = Client(root)
        client.config = candidate
        with client.locked():
            yield
    else:
        # Setting serializes SAVE_CONFIG with radio; init also owns the interface lock.
        radio = root / "run/pgs-radio"
        locks = [root / "run/pgs-wlan0.lock"]
        if os.path.lexists(radio):
            private_path(radio, private=True, folder=True)
            locks.insert(0, radio / "wlan.lock")
        with contextlib.ExitStack() as stack:
            for lock in locks:
                handle = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
                fd = stack.enter_context(os.fdopen(handle, "wb"))
                private_path(lock)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield


def migrate(root, cid, kind, receipt):
    """An empty receipt means backup. Restore can only fill a factory configuration."""
    check(kind in ("wlan", "sources") and re.fullmatch("[0-9a-f]{32}", cid))
    pgs = root / "userdata/pgs"
    folder = pgs / "backups"
    device = private_path(root / "userdata", folder=True).st_dev
    for directory in (pgs, folder, pgs / "cache"):
        check(private_path(directory, private=True, folder=True).st_dev == device)
    private_path(root / "etc", folder=True)
    snapshot = folder / ("boardduet-v1-" + kind)
    binding = ("boardduet-v1:" + cid + ":" + kind).encode()
    if kind == "sources":
        private_path(root / "etc/pgs", folder=True)
        target = root / "etc/pgs/sources.json"
        key = read(root / "usr/lib/pgs/tools/pgs_pkg/official.pub")
        check(key)
        binding += hashlib.sha256(key).digest()
    else:
        target = root / "etc/wpa_supplicant.conf"

    def token(blob):
        return hashlib.sha256(binding + blob).hexdigest()

    def empty(data):
        return data is None if kind == "sources" else data and hashlib.sha256(data).hexdigest() == DEFAULT_WLAN

    if not receipt:
        with profile_lock(root, kind, target):
            data = read(target)
            check(data and not empty(data), "NO_CONFIG")
            if os.path.lexists(snapshot):
                private_path(snapshot, private=True)
            # Salt the local receipt. Never send the configuration or an unsalted password hash.
            blob = os.urandom(32) + data
            with staged(snapshot, blob) as tmp:
                check(read(target) == data, "CHANGED")
                tmp.replace(snapshot)
            sync(folder)
            check(read(snapshot, private=True, limit=LIMIT+32) == blob, "UNKNOWN")
            return token(blob)

    blob = read(snapshot, private=True, limit=LIMIT+32)
    check(blob and len(blob) > 32 and token(blob) == receipt, "MISMATCH")
    data = blob[32:]
    with staged(target, data) as tmp, profile_lock(root, kind, tmp):
        check(read(snapshot, private=True, limit=LIMIT+32) == blob, "MISMATCH")
        current = read(target)
        if current == data:
            return "SAME"
        check(empty(current), "CHANGED")
        if kind == "sources":
            # Do not replace a new trust file, even if created during the operation.
            os.link(tmp, target)
            tmp.unlink()
        else:
            tmp.replace(target)
        sync(target.parent)
        check(read(target, private=True) == data, "UNKNOWN")
        snapshot.unlink()
        sync(folder)
    return "RESTORED"


def device_id():
    check(os.geteuid() == 0, "UNSUPPORTED")
    check(subprocess.run(["/etc/init.d/S06escreen-data", "status"], timeout=5,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0, "NOT_MOUNTED")
    dev = Path("/userdata").stat().st_dev
    part = Path("/sys/dev/block", f"{os.major(dev)}:{os.minor(dev)}").resolve(strict=True)
    check((part / "start").read_text().strip() == str(0x30a000)
          and (part.parent / "device/type").read_text().strip() == "MMC", "UNSUPPORTED")
    return (part.parent / "device/cid").read_text().strip().lower()


if __name__ == "__main__":
    sys.path.insert(0, "/usr/lib/pgs/tools")
    os.umask(0o077)
    try:
        print(migrate(Path("/"), device_id(), sys.argv[1], sys.argv[2]))
    except Refused as exc:
        print(str(exc))
    except BlockingIOError:
        print("BUSY")
    except Exception:
        # No exception text, tracebacks, source paths or personal data on the wire.
        print("UNKNOWN")
