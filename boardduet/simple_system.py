"""Maintenance workflows. No arbitrary partitions, shell arguments, URLs or keys in web requests."""

import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, build_opener
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from boardduet import simple_files as files, simple_loader as loader, simple_transport as usb
from boardduet.core import ROOT, Fault, https_context, require
from boardduet.updates import version_tuple

BASE = "https://github.com/PhageStudioEscreen/sdk/releases/download/"
STABLE = BASE + "ota-191-stable/"
CHANNEL = STABLE + "boardduet.json"
USB_PACKAGE = STABLE + "escreen-191-emmc-usb.zip"
DOMAIN = b"BoardDuet USB migration v2\n"
LIMITS = {
    "uboot": 4 << 20,
    "recovery": 128 << 20,
    "boot": 32 << 20,
    "rootfs": 1376 << 20,
    "userdata": 128 << 20,
}
TRUST = ROOT / "boardduet/escreen-ota.pub"

# The first signed 0.9.5 rootfs lacks modules.dep. Withdrawing the channel
# cannot revoke local copies. Do not block repaired builds or device backups
# by version. For online updates the device exposes only the signed feed ID.
BROKEN_ROOTFS = "4451b775e87abc1d24f0de60a49be443e4e2ee387bbec464da5ec4e71f0f2a8f"
BROKEN_FEED = "8d5244070d91b7830c362c04510e32198f77cfb96c7eeab23a71df69912d4ce9"


def check_firmware(*, rootfs=None, feed=None):
    require(
        rootfs != BROKEN_ROOTFS and feed != BROKEN_FEED,
        "BLOCKED_FIRMWARE",
        "这份固件缺少驱动，安装后会导致 USB 和键盘通信中断。已停止安装，请选择新版固件。",
    )


def safe_url(url):
    p = urlsplit(url)
    require(
        p.scheme == "https"
        and p.netloc
        in {"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"},
        "REDIRECT",
        "升级文件地址不受支持。",
    )


class Redirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        safe_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, limit, output, progress):
    safe_url(url)
    try:
        opener = build_opener(HTTPSHandler(context=https_context()), Redirects())
        with opener.open(url, timeout=30) as stream:
            safe_url(stream.url)
            total = int(stream.headers.get("Content-Length", 0))
            loader.check(0 <= total <= limit and stream.status == 200)
            n = 0
            while chunk := stream.read(files.CHUNK):
                n += len(chunk)
                loader.check(n <= limit)
                output.write(chunk)
                if n > 16384:
                    progress(
                        f"正在下载首次升级包 · {n // 1048576} MiB"
                        + (f" / {total // 1048576} MiB" if total else "")
                    )
            loader.check(n and (not total or n == total))
    except HTTPError as err:
        raise Fault("NO_CHANNEL", "未找到适合这把键盘的正式升级包。") from err
    except OSError as err:
        raise Fault("NETWORK", "无法获取固件，请检查电脑网络或代理设置。") from err


def verify_manifest(raw, device):
    require(TRUST.is_file(), "NO_KEY", "此工作台未配置正式固件公钥，请使用配套的官方 BoardDuet，未重启键盘。")
    loader.check(len(raw) <= 16384)
    envelope = json.loads(raw)
    obj = envelope["signed"]
    require(
        obj.get("format") == "boardduet.usb.v2",
        "BAD_IMAGE",
        "请选择配套的 USB 首次升级包。本次升级将清空键盘上的数据。",
    )
    key = load_pem_public_key(TRUST.read_bytes())
    loader.check(isinstance(key, Ed25519PublicKey))
    key.verify(
        base64.b64decode(envelope["signature"], validate=True),
        DOMAIN + json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
    )
    loader.check(
        obj.get("usb_verify") == 2
        and obj.get("wipe_userdata") is True
        and obj["model"] == "escreen-191-emmc"
        and obj["layout"] == "emmc-191-r1-1376"
        and obj["channel"] == "stable"
        and obj["issued"] <= time.time() < obj["expires"] <= obj["issued"] + 31 * 86400
    )
    version = version_tuple(obj["version"])
    require(
        version and (not device["version"] or version > version_tuple(device["version"])),
        "NOT_NEWER",
        "此固件不高于当前系统版本，已停止。",
    )
    loader.check(set(obj["images"]) == set(LIMITS))
    for part, limit in LIMITS.items():
        row = obj["images"][part]
        loader.check(
            type(row["bytes"]) is int
            and 0 < row["bytes"] <= limit
            and row["bytes"] % 512 == 0
            and usb.HEX.fullmatch(row["sha256"])
        )
    check_firmware(rootfs=obj["images"]["rootfs"]["sha256"])
    return obj


def extract(path, folder, device, expected=None):
    loader.check(path.stat().st_size <= 1700 << 20)
    with zipfile.ZipFile(path) as z:
        loader.check(sorted(z.namelist()) == sorted(["boardduet.json", *(n + ".img" for n in LIMITS)]))
        loader.check(z.getinfo("boardduet.json").file_size <= 16384)
        raw = z.read("boardduet.json")
        meta = verify_manifest(raw, device)
        (folder / "boardduet.json").write_bytes(raw)
        require(not expected or meta == expected, "CHANGED", "升级包已变更，请重新查询。")
        for part, row in meta["images"].items():
            name = part + ".img"
            loader.check(z.getinfo(name).file_size == row["bytes"])
            h = hashlib.sha256()
            with z.open(name) as src, (folder / name).open("xb") as dest:
                for buf in iter(lambda: src.read(files.CHUNK), b""):
                    h.update(buf)
                    dest.write(buf)
            loader.check(h.hexdigest() == row["sha256"])
    loader.verify_images(folder, "compact")
    loader.check_ext4(folder / "userdata.img")
    return meta


def inspect_file(path, d):
    with zipfile.ZipFile(path) as z:
        require(
            "boardduet.json" in z.namelist(),
            "BAD_IMAGE",
            "请选择官方签名的 USB 升级包，不接受出厂包或散装镜像。",
        )
        loader.check(z.getinfo("boardduet.json").file_size <= 16384)
        return verify_manifest(z.read("boardduet.json"), d)


def restart(session):
    b = session.board
    b.run([str(b.tools["adb"]), "-s", session.connected["adb"], "reboot"], timeout=15)
    return {"verified": "restarting"}


def upgrade(session, d, path, meta):
    session.update("请保存旧系统备份（不含用户分区，不能直接恢复到新布局）…")
    backup = files.choose("system", True)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        if not path:
            path = folder / "firmware.zip"
            # A renewed authorization has a new embedded receipt, even for the same version.
            with path.open("xb") as out:
                fetch(USB_PACKAGE, 1700 << 20, out, session.update)
        session.update("正在核对固件签名和全部镜像…")
        extract(path, folder, d, meta)
        loader.snapshot(session, d, backup)
        return loader.flash(
            session, d, folder, dict(layout="compact", version=meta["version"]), migration=meta
        )


def archive_previous(session, d, plan):
    path = files.choose("system", True)
    session.probe()
    previous = dict(d, version=plan["source"])
    session.update("正在加密保存上版系统，键盘上的副本会保留…")
    stream = usb.previous(session.board.tools["adb"], d["adb"], d["device"], plan["token"])
    # Never expose a selectable backup until the authenticated stream has
    # been unpacked and checked against both hashes from this transaction.
    with tempfile.TemporaryDirectory(dir=path.parent) as staging, tempfile.TemporaryDirectory() as tmp:
        saved = Path(staging) / "previous.partial"
        files.save_file(session.board.state, saved, "system", previous, stream)
        session.update("正在解密回读，核对两个分区的内容…")
        folder = Path(tmp)
        loader.unpack_backup(session.board, saved, previous, folder)
        for name in ("boot", "rootfs"):
            require(loader.digest(folder / (name + ".img")) == plan["hashes"][name],
                    "BAD_BACKUP", "机外副本回读不一致，键盘上的原副本已保留。")
        if os.name == "nt":
            saved.rename(path)  # Windows rename never replaces an existing destination.
        else:
            os.link(saved, path)
    return {"verified": "archived"}


def request(session, op, p, d):
    if op in ("archivePrevious", "releaseSpace"):
        require(d["layout"] == "compact" and d["ota"], "UNSUPPORTED", "这把键盘没有可管理的升级副本。")
        plan = session.call("ota", {"op": "storage"})
        require(usb.HEX.fullmatch(plan["token"]) and version_tuple(plan["source"]),
                "BAD_REPLY", "无法确认上版系统，未清理。")
        details = {k: plan[k] for k in ("source", "reclaim_mib", "archivable")}
        if op == "archivePrevious":
            require(plan["archivable"], "NO_PREVIOUS", "上版副本已进入清理阶段，不能再导出。")
            return session.prepare(op, details, lambda: archive_previous(session, d, plan))
        return session.prepare(op, details, lambda: session.call("ota", {"op": "release", "token": plan["token"]}))
    if op == "systemBackup":
        return loader.snapshot(session, d, files.choose("system", True))
    if op == "systemRestore":
        path = files.choose("system")
        session.probe()
        original, pin = files.original(session.board.state, path, d, with_pin=True)

        def restore():
            session.update("正在解密并核对系统备份…")
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                loader.unpack_backup(session.board, path, original, folder, pin)
                return loader.flash(session, d, folder, original)

        return session.prepare(op, {"version": original["version"]}, restore)
    if d["layout"] == "legacy":
        require(op in ("check", "localFirmware"), "UNSUPPORTED", "旧系统需要先通过 USB 升级。")
        path = files.choose("firmware") if op == "localFirmware" else None
        if path:
            meta = inspect_file(path, d)
        else:
            with tempfile.TemporaryFile() as out:
                fetch(CHANNEL, 16384, out, session.update)
                out.seek(0)
                meta = verify_manifest(out.read(), d)
        return session.prepare(
            "upgrade",
            dict(version=meta["version"], wipe_userdata=True),
            lambda: upgrade(session, d, path, meta),
        )
    require(d["ota"], "UNSUPPORTED", "此键盘没有在线更新服务，请使用配套系统。")
    if op == "localFirmware":
        from boardduet.simple_offline import prepare

        return prepare(session, files.choose("firmware"))
    if op in ("check", "status"):
        row = session.call("ota", {"op": op})
        if row.get("phase") == "error":
            raise Fault("UPDATE_FAILED", usb.ERRORS.get(row.get("code"), "暂时无法核对固件，请稍后重试。"))
        check_firmware(feed=row.get("token"))
        return row
    require(usb.HEX.fullmatch(p["token"]), "BAD_INPUT", "请重新检查更新。")
    check_firmware(feed=p["token"])
    if op == "download":
        return session.call("ota", dict(op="download", token=p["token"]))
    require(op == "installFirmware" and version_tuple(p["version"]), "BAD_INPUT", "请重新核对版本。")
    return session.prepare(
        op,
        {"version": p["version"]},
        lambda: session.call("ota", dict(op="install", token=p["token"], confirm=p["version"])),
    )
