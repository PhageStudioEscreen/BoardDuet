"""Fixed, bounded USB maintenance adapter. This file runs on the keyboard, not on the PC."""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

BASE = Path("/userdata/pgs")
DISK = Path("/sys/block/mmcblk0")
OTA = BASE / "ota-v1"
APP = "/usr/bin/pgs-pkg"
MODEL = "PhageStudio EScreen 1.91"


class Refused(Exception):
    pass


def check(condition, code="UNSUPPORTED"):
    if not condition:
        raise Refused(code)


def network_state():
    # Never expose SSIDs, addresses, DNS servers or kernel logs to the browser.
    routes = set()
    try:
        for line in Path("/proc/net/route").read_text().splitlines()[1:]:
            fields = line.split()
            if len(fields) >= 4 and fields[1] == "00000000" and int(fields[3], 16) & 1:
                routes.add(fields[0])
        if not routes and Path("/proc/net/ipv6_route").exists():
            for line in Path("/proc/net/ipv6_route").read_text().splitlines():
                fields = line.split()
                if len(fields) >= 10 and fields[0] == "0" * 32 and fields[1] == "00" and fields[-1] != "lo":
                    routes.add(fields[-1])
    except (OSError, ValueError):
        return {}
    now = int(time.time())
    unstable = False
    if not routes:
        try:
            uptime = float(Path("/proc/uptime").read_text().split()[0])
            logs = subprocess.run(["/bin/dmesg"], capture_output=True, timeout=2).stdout
            times = re.findall(rb"\[\s*([0-9.]+)\] usb 1-1: USB disconnect,", logs)
            unstable = sum(0 <= uptime - float(t) <= 60 for t in times) >= 3
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    return dict(
        route=bool(routes), wlan=Path("/sys/class/net/wlan0").exists(), hub_unstable=unstable, epoch=now
    )


def sync_clock(p):
    epoch = p["epoch"]
    check(type(epoch) is int and 1704067200 <= epoch < 4102444800, "CLOCK")
    # Never move a calibrated clock backwards. NTP may have caught up during review.
    check(time.time() < 1704067200, "CHANGED")
    time.clock_settime(time.CLOCK_REALTIME, epoch)
    check(abs(time.time() - epoch) < 5, "RESULT_UNKNOWN")
    return {"verified": "clock"}


def relay(op, p):
    from pgs_pkg.client import Client
    from pgs_pkg.sources import fingerprint
    from pgs_pkg.formats import core_key

    if op == "relay.index":
        data = base64.b64decode(p["data"], validate=True)
        check(0 < len(data) <= 2 << 20, "BAD_CATALOG")
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "index.json"
            index.write_bytes(data)
            return catalog("official", index)
    check(p["source"] == "official", "BAD_SELECTION")
    c = Client(Path("/"))
    with c.locked():
        src = c.sources[0]
        check(
            src["id"] == "official" and src["enabled"] and fingerprint(src["public_key"]) == p["publisher"],
            "PLAN_CHANGED",
        )
        apps, libs = c.catalog(src)
        entry = apps.get((p["app"], p["version"]))
        check(entry and entry["asset"]["sha256"] == p["sha256"], "PLAN_CHANGED")
        lib = libs[core_key(entry["manifest"]["dependencies"]["pgs_core"])]
        assets = [entry["asset"]]
        if not c.packages.has_runtime(lib):
            assets.insert(0, lib["asset"])
        if op == "relay.assets":
            from pgs_pkg.formats import sha256

            return [
                a
                for a in assets
                if not c.present(a)
                or sha256(c.objects / (a["sha256"] + Path(a["file"]).suffix)) != a["sha256"]
            ]
        check(op == "relay.cache")
        asset = next((a for a in assets if a["sha256"] == p["asset"]), None)
        check(asset, "PLAN_CHANGED")
        folder = Path("/tmp/boardduet")
        path = folder / ("relay-" + asset["sha256"] + Path(asset["file"]).suffix)
        check(
            folder.is_dir()
            and not folder.is_symlink()
            and folder.stat().st_uid == 0
            and not folder.stat().st_mode & 0o077
        )
        check(
            not path.is_symlink()
            and path.is_file()
            and path.stat().st_nlink == 1
            and path.stat().st_uid == 0
            and path.stat().st_size == asset["bytes"],
            "BAD_PACKAGE",
        )
        # PGS validates the signed asset size and digest and publishes the cache atomically.
        try:
            c.cached(
                dict(src, url=str(folder / "index.json")),
                dict(asset, file=path.name, url=path.name),
                False,
                quiet=True,
            )
        finally:
            path.unlink(missing_ok=True)
        return {"verified": "cached"}


def info():
    check(Path("/proc/device-tree/model").read_bytes().rstrip(b"\0").decode() == MODEL, "WRONG_MODEL")
    check((DISK / "device/type").read_text().strip() == "MMC", "WRONG_MODEL")
    cid = (DISK / "device/cid").read_text().strip()
    check(re.fullmatch("[0-9a-fA-F]{32}", cid))
    parts = []
    for p in sorted(DISK.glob("mmcblk0p*")):
        label = next(
            (s[9:] for s in (p / "uevent").read_text().splitlines() if s.startswith("PARTNAME=")), ""
        )
        parts.append([label, int((p / "start").read_text()), int((p / "size").read_text())])
    version = ""
    stamp = Path("/etc/escreen-firmware.json")
    if stamp.is_file():
        meta = json.loads(stamp.read_text())
        if meta.get("model") == "escreen-191-emmc":
            version = meta.get("version", "")
    return dict(
        model=MODEL,
        id=hashlib.sha256(cid.encode()).hexdigest(),
        parts=parts,
        sectors=int((DISK / "size").read_text()),
        version=version,
        apps=os.access(APP, os.X_OK),
        backups=os.access("/usr/bin/pgs-backup", os.X_OK),
        ota=os.access("/usr/bin/pgs-ota", os.X_OK),
    )


def cli(*args, timeout=300, failure="PACKAGE_FAILED"):
    p = subprocess.run([APP, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    try:
        data = json.loads(p.stdout)
    except ValueError:
        raise Refused(failure) from None
    if p.returncode:
        raise Refused(data.get("code", failure) if isinstance(data, dict) else failure)
    return data


def sources(client):
    from pgs_pkg import developer

    return [
        s for s in client.sources if not developer.reserved(s["id"]) and s["url"].startswith("https://")
    ]


def catalog(name, index=None):
    from pgs_pkg.client import Client
    from pgs_pkg.sources import label, fingerprint
    from pgs_pkg.formats import core_key, version
    from pgs_pkg import developer

    client = Client(Path("/"))
    with client.locked():
        opts = sources(client)
        if not name:
            return [
                dict(
                    id=s["id"], name=label(s), enabled=s["enabled"], publisher=fingerprint(s["public_key"])
                )
                for s in opts
            ]
        src = next((s for s in opts if s["id"] == name and s["enabled"]), None)
        check(src, "SOURCE_DISABLED")
        try:
            apps, libs = client.catalog(dict(src, url=str(index)) if index else src, refresh=True)
        except (ValueError, KeyError, TypeError):
            raise Refused("BAD_CATALOG") from None
        except OSError:
            raise Refused("CATALOG_NETWORK") from None
        rows = []
        for (app, v), entry in apps.items():
            if app == "menu" or v.endswith("-dev"):
                continue
            m = entry["manifest"]
            lib = libs[core_key(m["dependencies"]["pgs_core"])]
            if lib["version"].endswith("-dev") or not developer.permitted(src, client.packages, app, lib):
                continue
            target = client.packages.install_target(app, v)
            rows.append(
                dict(
                    app=app,
                    name=m["name"]["zh-cn"],
                    version=v,
                    source=name,
                    sha256=entry["asset"]["sha256"],
                    current=target.active or "",
                    update=bool(target.version and version(v) > version(target.version)),
                    older=bool(target.version and version(v) < version(target.version)),
                    same=target.matches(v, name, entry["asset"]["sha256"]),
                    **target.backup_fields(),
                )
            )
        check(len(rows) <= 512, "TOO_MANY_PACKAGES")
        rows.sort(key=lambda r: version(r["version"]), reverse=True)
        rows.sort(key=lambda r: (not r["update"], r["app"]))
        return dict(items=rows, publisher=fingerprint(src["public_key"]))


def app_action(op, p):
    if op == "catalog":
        return catalog(p["source"])
    if op == "inspect":
        return cli("source", "inspect-github", p["project"], failure="BAD_CATALOG")
    if op == "subscribe":
        args = ["source", "add-github", p["project"], "--id", p["source"], "--fingerprint", p["publisher"]]
        r = subprocess.run(
            [APP, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=180,
        )
        check(not r.returncode, "SOURCE_CHANGED")
        check(
            any(x["id"] == p["source"] and x["publisher"] == p["publisher"] for x in catalog("")),
            "RESULT_UNKNOWN",
        )
        return {"verified": "subscribed"}
    args = [
        "install",
        p["app"],
        "--source",
        p["source"],
        "--version",
        p["version"],
        "--expect",
        p["sha256"],
    ]
    if op == "offer":
        data = cli(*args, "--plan", failure="OLD_MANAGER")
        check(data["ok"] and data["result"]["publisher"] == p["publisher"], "PLAN_CHANGED")
        return data["result"]
    check(op == "apply")
    args += ["--expect-state", p["state_token"]]
    if p.get("cached"):
        args.append("--offline")
    if "unofficial" in p["risks"]:
        args.append("--allow-unofficial")
    if "downgrade" in p["risks"]:
        args.append("--allow-downgrade")
    data = cli(*args, failure="RESULT_UNKNOWN")
    check(data["ok"], "RESULT_UNKNOWN")
    return data["result"]


def legacy_config(op, p):
    """Only signed-by-host, same-device preferences. Never accept a path or key from the browser."""
    import stat
    import fcntl
    import contextlib

    fields = {"system": "settings.json", "clock": "clock.json", "proxy": "proxy.json"}
    check(os.path.ismount("/userdata"), "NOT_MOUNTED")
    root = BASE / "system"
    for folder in (BASE, root):
        s = folder.lstat()
        check(
            stat.S_ISDIR(s.st_mode)
            and s.st_uid == 0
            and s.st_dev == Path("/userdata").stat().st_dev
            and not s.st_mode & 0o022,
            "UNSAFE",
        )

    def capture():
        current = {}
        for name, file in fields.items():
            path = root / file
            if not os.path.lexists(path):
                continue
            s = path.lstat()
            check(
                stat.S_ISREG(s.st_mode) and s.st_uid == 0 and s.st_nlink == 1 and s.st_size <= 65536,
                "UNSAFE",
            )
            raw = path.read_bytes()
            check(json.loads(raw).get("schema_version") == 1, "INVALID_CONFIG")
            current[name] = base64.b64encode(raw).decode()
        return current

    if op == "legacy.export":
        items = capture()
        check(items, "EMPTY")
        return dict(format="preferences-1", items=items)
    items = p["items"]
    check(
        p.get("format") == "preferences-1"
        and type(items) is dict
        and items
        and set(items) <= fields.keys(),
        "CORRUPT",
    )
    values = {k: base64.b64decode(v, validate=True) for k, v in items.items()}
    check(
        all(len(v) <= 65536 and json.loads(v).get("schema_version") == 1 for v in values.values()),
        "BAD_INPUT",
    )
    if os.access("/usr/bin/pgs-backup", os.X_OK):
        import service
        from storage import locked

        with locked(BASE / "backups"):
            store = service.Service(Path("/"), (DISK / "device/cid").read_text().strip().lower()).store
            if op == "legacy.preview":
                return dict(name="旧系统偏好", count=len(items))
            obj = store.create("manual", "旧系统偏好", sorted(items), lambda k: (values[k], "1"), "")
            store.verify(obj["id"])
            return {"verified": "imported"}
    # Old systems have no boot restore hook. Preserve an undo copy, apply
    # only the selected preferences and refuse concurrent config changes.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        old = capture()
        digest = hashlib.sha256(json.dumps(old, sort_keys=True).encode()).hexdigest()
        if op == "legacy.preview":
            return dict(name="旧系统偏好", count=len(items), token=digest, direct=True)
        check(digest == p.get("token"), "CHANGED")
        saved = Path(tempfile.mkdtemp(prefix=".before-import-", dir=root))
        with contextlib.ExitStack() as stack:
            writes = []
            for k, v in values.items():
                if k in old:
                    with (saved / fields[k]).open("xb") as f:
                        f.write(base64.b64decode(old[k]))
                        f.flush()
                        os.fsync(f.fileno())
                out = stack.enter_context(tempfile.NamedTemporaryFile(dir=root, delete=False))
                tmp = Path(out.name)
                stack.callback(tmp.unlink, missing_ok=True)
                out.write(v)
                out.flush()
                os.fsync(out.fileno())
                writes.append((tmp, root / fields[k]))
            check(capture() == old, "CHANGED")
            os.sync()
            for src, dst in writes:
                src.replace(dst)
            os.fsync(fd)
            check(capture() == {**old, **items}, "RESULT_UNKNOWN")
        return {"verified": "preferences"}
    finally:
        os.close(fd)


def archive(op, p):
    # Only the device knows its history authentication key. Import is an
    # authenticated addition to history, never an immediate config write.
    import service
    from storage import locked, read, ID, atomic, publish_new, sync

    cid = (DISK / "device/cid").read_text().strip().lower()
    check(
        subprocess.run(["/etc/init.d/S06escreen-data", "status"], capture_output=True).returncode == 0,
        "NOT_MOUNTED",
    )
    with locked(BASE / "backups"):
        store = service.Service(Path("/"), cid).store
        ident = p["id"]
        check(ID.fullmatch(ident), "CORRUPT")
        if op == "export":
            meta = store.verify(ident)
            folder = store.folder(ident)
            names = ["manifest", *map(str, range(len(meta["items"])))]
            return dict(
                id=ident,
                data=[
                    base64.b64encode(read(folder / n, (2 << 20) + 4096, private=True)).decode()
                    for n in names
                ],
            )
        check(isinstance(p["data"], list) and 2 <= len(p["data"]) <= 129, "CORRUPT")
        with tempfile.TemporaryDirectory(dir=store.path) as name:
            folder = Path(name)
            for i, b in enumerate(p["data"]):
                atomic(folder / ("manifest" if i == 0 else str(i - 1)), base64.b64decode(b, validate=True))
            meta = store.verify(ident, folder)
            check(len(meta["items"]) + 1 == len(p["data"]), "CORRUPT")
            if op == "preview":
                return dict(id=ident, name=meta["name"], created=meta["created"], count=len(meta["items"]))
            check(op == "import")
            dest = store.path / ident
            if os.path.lexists(dest):
                check(store.verify(ident) == meta, "CONFLICT")
                return {"verified": "existing"}
            store.save("sequence", max(int(ident[:12]), store.load("sequence")))
            publish_new(folder, dest)
            sync(store.path)
            store.verify(ident)
            return {"verified": "imported"}


def upkeep_module():
    # 0.9.5/6 do not ship storage management. Load only the frozen adapter
    # attached by simple_transport; newer firmware owns its own policy.
    if Path("/usr/libexec/pgs/ota/upkeep.py").is_file() or "_OTA_HELPER" not in globals():
        import upkeep
        return upkeep
    import types

    helper = types.ModuleType("upkeep")
    exec(_OTA_HELPER, helper.__dict__)
    return helper


def export_previous(token):
    import updater
    import transaction as tx
    import zlib

    check(isinstance(token, str) and re.fullmatch("[a-f0-9]{64}", token), "BAD_INPUT")
    with upkeep_module().reviewed(updater.device(), token) as (plan, folder, *_):
        check(plan["archivable"], "BAD_BACKUP")
        out = sys.stdout.buffer
        out.write(b"BD-PRIOR-2\n")
        stream = zlib.compressobj(1)
        wire = hashlib.sha256()

        def emit(blob):
            if blob:
                wire.update(blob)
                out.write(base64.b64encode(blob) + b"\n")

        for part in ("boot", "rootfs"):
            h = hashlib.sha256()
            with os.fdopen(os.open(folder / (part + ".old"), os.O_RDONLY | os.O_NOFOLLOW), "rb") as src:
                check(os.fstat(src.fileno()).st_size == tx.SIZES[part], "CHANGED")
                while block := src.read(256 * 1024):
                    h.update(block)
                    emit(stream.compress(block))
            check(h.hexdigest() == plan["hashes"][part], "BAD_BACKUP")
        emit(stream.flush())
        out.write(b"END " + wire.hexdigest().encode("ascii") + b"\n")
        out.flush()


def ota_request(p):
    import updater

    helper = upkeep_module()
    client = updater.device()
    if p == {"op": "storage"}:
        return helper.review(client)
    if p.get("op") == "release" and set(p) == {"op", "token"}:
        return helper.release(client, p["token"])
    if p.get("op") in ("install", "download"):
        row = helper.decorate(client, client.status())
        check(not row.get("missing_mib"), "NO_SPACE")
    if p.get("op") == "install":
        # The 0.9.6 launcher lacks the package client's import path. Invoke
        # the same locked updater with the adapter's complete system path.
        return client.request(p)
    r = subprocess.run(
        ["/usr/bin/pgs-ota", "request"], input=json.dumps(p).encode() + b"\n",
        capture_output=True, timeout=600,
    )
    data = json.loads(r.stdout)
    check(r.returncode == 0 and data["ok"], data.get("error", "UNKNOWN"))
    return helper.decorate(client, data["result"])


def local_update(op, p):
    import updater
    import transfer
    import manifest
    import handoff
    from storage import read, atomic, locked, directory

    c = updater.device()
    check(c.current and handoff.recovery_config(c.channel), "NOT_PROVISIONED")
    nonce = p.get("nonce", "")
    check(op == "local.review" or re.fullmatch("[0-9a-f]{32}", nonce), "BAD_INPUT")
    staging = c.folder / ("incoming-" + nonce)
    if op == "local.clean":
        if staging.exists():
            directory(staging, private=True, device=c.folder.stat().st_dev)
            for k in ("boot.gz", "rootfs.gz"):
                (staging / k).unlink(missing_ok=True)
            staging.rmdir()
        return {}
    raw = base64.b64decode(p["channel.json"], validate=True)
    sig = base64.b64decode(p["offline.sig"], validate=True)

    # Explicit offline release authorization is distinct from a cached online feed.
    class Offline(updater.Updater):
        def fetch(self):
            body, token = manifest.verify(raw, int(time.time()), self.key, self.channel)
            with tempfile.TemporaryDirectory() as tmp:
                msg = Path(tmp) / "authorization"
                msg.write_bytes(b"EScreen offline installation v1\n" + hashlib.sha256(raw).digest())
                signed = Path(tmp) / "signature"
                signed.write_bytes(sig)
                check(
                    subprocess.run(
                        [
                            "/usr/bin/openssl",
                            "pkeyutl",
                            "-verify",
                            "-rawin",
                            "-pubin",
                            "-inkey",
                            self.key,
                            "-in",
                            msg,
                            "-sigfile",
                            signed,
                        ],
                        capture_output=True,
                        timeout=8,
                    ).returncode
                    == 0,
                    "BAD_SIGNATURE",
                )
            if self.checkpoint.exists():
                last = manifest.decode(read(self.checkpoint, 1024, private=True))
                check(
                    body["sequence"] > last["sequence"]
                    or (body["sequence"] == last["sequence"] and last["token"] == token),
                    "REPLAY",
                )
            return raw, body, token

    local = Offline(c.folder, c.state, c.current, c.key, c.channel)
    with locked(c.folder):
        _, body, token = local.fetch()
        r = body["release"]
        check(r and manifest.version(r["version"]) > manifest.version(c.current), "NOT_NEWER")
        sizes = {k: v["bytes"] for k, v in r["images"].items()}
        helper = upkeep_module()
        if op == "local.review":
            return dict(version=r["version"], notes=r["notes"], sizes=sizes,
                        **helper.capacity(c, r["images"], offline=True))
        if op == "local.begin":
            helper.check_space(c, r["images"], offline=True)
            staging.mkdir(mode=0o700)
            return {}
        check(op == "local.install")
        directory(staging, private=True, device=c.folder.stat().st_dev)
        for part, img in r["images"].items():
            path = staging / (part + ".gz")
            check(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1)
            path.chmod(0o600)
            transfer.verify(path, img)
        helper.check_space(c)
        (c.folder / "verified.json").unlink(missing_ok=True)
        for part in sizes:
            (staging / (part + ".gz")).replace(c.folder / (part + ".gz"))
        staging.rmdir()
        atomic(c.checkpoint, encode_record(body["sequence"], token))
        atomic(c.folder / "verified.json", raw)
        c.save(
            "verified",
            token=token,
            version=r["version"],
            total=sum(sizes.values()),
            done=sum(sizes.values()),
            notes=r["notes"],
            expires=body["expires"],
            installable=True,
        )
    return handoff.confirm(local, dict(op="install", token=token, confirm=r["version"]))


def encode_record(sequence, token):
    return json.dumps(dict(sequence=sequence, token=token)).encode()


def use_proxy():
    # adb is not a child of the graphical session. Respect its saved choice
    # for just this process and its PGS children; do not change routing.
    import stat

    file = BASE / "system/proxy.json"
    if not os.path.lexists(file):
        return
    info = file.lstat()
    check(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == 0
        and info.st_size <= 2048
        and not info.st_mode & 0o022,
        "PROXY",
    )
    value = json.loads(file.read_bytes())
    if value.get("enabled") is not True:
        return
    port = value.get("port")
    kind = value.get("type")
    host = value.get("host")
    check(
        kind in (0, 1, 2)
        and type(port) is int
        and 1 <= port <= 65535
        and type(host) is str
        and re.fullmatch("[A-Za-z0-9.-]{1,253}", host),
        "PROXY",
    )
    url = ("socks5h" if kind == 1 else "http") + f"://{host}:{port}"
    os.environ.update(http_proxy=url, https_proxy=url, HTTP_PROXY=url, HTTPS_PROXY=url)
    if kind == 1:
        os.environ["PGS_SOCKS5"] = "1"
        import pgs_proxy

        pgs_proxy.install()


def main(req):
    sys.path[:0] = ["/usr/lib/pgs/tools", "/usr/libexec/pgs/history", "/usr/libexec/pgs/ota"]
    os.umask(0o077)
    current = info()
    op = req["op"]
    if op == "info":
        return current
    check(req["id"] == current["id"], "TARGET_CHANGED")
    p = req["params"]
    if op == "network":
        return network_state()
    if op == "syncClock":
        return sync_clock(p)
    if op in ("relay.index", "relay.assets", "relay.cache"):
        return relay(op, p)
    if op in ("legacy.export", "legacy.preview", "legacy.import"):
        return legacy_config(op, p)
    if op in ("export", "preview", "import"):
        return archive(op, p)
    if op == "discard":
        token = p["sha256"]
        check(re.fullmatch("[0-9a-f]{64}", token))
        path = Path("/tmp/boardduet") / (token + ".pgsapp")
        if path.exists():
            check(
                not path.parent.is_symlink()
                and not path.is_symlink()
                and path.is_file()
                and path.stat().st_nlink == 1
                and path.stat().st_size <= 64 << 20
            )
            h = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(262144), b""):
                    h.update(block)
            if h.hexdigest() == token:
                path.unlink()
        return {}
    if op.startswith("local."):
        return local_update(op, p)
    if op == "archivePrevious":
        export_previous(p["token"])
        raise SystemExit(0)
    if op == "ota":
        return ota_request(p)
    if op in ("catalog", "inspect", "subscribe", "offer", "apply"):
        if (
            op in ("inspect", "subscribe")
            or (op == "catalog" and p["source"])
            or (op == "apply" and not p.get("cached"))
        ):
            use_proxy()
        return app_action(op, p)
    raise Refused("UNSUPPORTED")


if __name__ == "__main__":
    try:
        reply = main(json.loads(sys.stdin.buffer.readline(32 << 20)))
        print(json.dumps(dict(ok=True, result=reply), separators=(",", ":")))
    except Exception as e:
        print(
            json.dumps(
                dict(
                    ok=False,
                    code=str(e) if isinstance(e, Refused) or type(e).__name__ == "Problem" else "UNKNOWN",
                )
            )
        )
        sys.exit(1)
