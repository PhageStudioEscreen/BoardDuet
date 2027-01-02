"""O2 local package: send only the fixed signed pair. Never accept a key from an archive."""

import base64
import json
import secrets
import shutil
import tempfile
from pathlib import Path
import zipfile

from boardduet.simple_loader import check
from boardduet.core import require
from boardduet.simple_system import check_firmware

NAMES = {part: f"escreen-191-emmc-{part}.img.gz" for part in ("boot", "rootfs")}


def header(z):
    check(sorted(z.namelist()) == sorted(["channel.json", "offline.sig", *NAMES.values()]))
    check(z.getinfo("channel.json").file_size <= 16384 and z.getinfo("offline.sig").file_size == 64)
    return {k: base64.b64encode(z.read(k)).decode() for k in ("channel.json", "offline.sig")}


def prepare(session, path):
    session.probe()
    with zipfile.ZipFile(path) as z:
        data = header(z)
        sizes = {k: z.getinfo(v).file_size for k, v in NAMES.items()}
    request = session.call("local.review", data)
    # The keyboard has authenticated both signatures over this exact header.
    release = json.loads(base64.b64decode(data["channel.json"]))["signed"]["release"]
    check_firmware(rootfs=release["images"]["rootfs"]["raw_sha256"])
    check(request["sizes"] == sizes)
    require(not request["missing_mib"], "NO_SPACE",
            f"键盘可用 {request['free_mib']} MiB，离线升级需要 {request['required_mib']} MiB。"
            "请先在系统更新页面释放升级空间。")

    def send():
        with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(path) as z:
            check(header(z) == data)
            folder = Path(tmp)
            nonce = secrets.token_hex(16)
            payload = dict(data, nonce=nonce)
            session.call("local.begin", payload)
            try:
                for part, name in NAMES.items():
                    check(z.getinfo(name).file_size == sizes[part])
                    target = folder / (part + ".gz")
                    session.update("正在传输启动镜像…" if part == "boot" else "正在传输系统镜像…")
                    with z.open(name) as source, target.open("xb") as out:
                        shutil.copyfileobj(source, out, 512 * 1024)
                    d = session.probe()
                    b = session.board
                    b.run(
                        [
                            str(b.tools["adb"]),
                            "-s",
                            d["adb"],
                            "push",
                            str(target),
                            "/userdata/pgs/ota-v1/incoming-" + nonce + "/" + target.name,
                        ],
                        timeout=1200,
                    )
                session.update("键盘正在验签、核对系统并备份，请勿断电…")
                session.probe()
                return session.call("local.install", payload)
            finally:
                try:
                    session.call("local.clean", {"nonce": nonce})
                except Exception:
                    pass

    return session.prepare("installFirmware", request, send)
