"""Public official release transport only. The keyboard remains the trust and installation authority."""

import base64
import hashlib
import io
import re
import tempfile
import threading
from pathlib import Path

from boardduet import adb_files, simple_system
from boardduet.core import Fault, require

REPO = "https://github.com/PhageStudioEscreen/escreen/releases/"
INDEX = REPO + "latest/download/index.json"
ASSET = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,230}\.(?:pgsapp|pgslib)")


def get(url, limit, out):
    try:
        simple_system.fetch(url, limit, out, lambda _: None)
    except Fault as exc:
        raise Fault("PC_CATALOG", "电脑无法下载官方应用，请检查电脑网络和 GitHub 连接。") from exc


def catalog(session):
    session.update("正在通过电脑获取官方目录，由键盘验证签名…")
    buf = io.BytesIO()
    get(INDEX, 2 << 20, buf)
    session.probe()
    result = session.call("relay.index", {"data": base64.b64encode(buf.getvalue()).decode("ascii")})
    return dict(result, via="pc")


def download(session, selection):
    # Resolve from the signed, device-verified index, never from browser URLs.
    assets = session.call("relay.assets", selection)
    require(type(assets) is list and len(assets) <= 2, "BAD_CATALOG", "应用清单无效。")
    for asset in assets:
        name, size, sha = asset["file"], asset["bytes"], asset["sha256"]
        url = asset["url"]
        require(
            ASSET.fullmatch(name)
            and re.fullmatch("[0-9a-f]{64}", sha)
            and type(size) is int
            and 0 < size <= adb_files.MAX_BYTES,
            "BAD_CATALOG",
            "请使用键盘联网获取此应用。",
        )
        if url == name:
            url = REPO + "latest/download/" + name
        require(
            re.fullmatch(
                re.escape(REPO)
                + r"(?:download/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}|latest/download)/"
                + re.escape(name),
                url,
            ),
            "BAD_CATALOG",
            "只允许电脑代下官方仓库的发布附件。",
        )
        session.update("正在通过电脑下载" + ("配套运行库" if name.endswith(".pgslib") else "应用") + "…")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / name
            with path.open("xb") as out:
                get(url, size, out)
            with path.open("rb") as stream:
                h = hashlib.sha256()
                for chunk in iter(lambda: stream.read(262144), b""):
                    h.update(chunk)
            require(
                path.stat().st_size == size and h.hexdigest() == sha,
                "BAD_PACKAGE",
                "下载内容已变化，请重新查询。",
            )
            d = session.probe()
            session.update("正在通过 USB 传输并核对签名包…")
            row = dict(
                direction="push",
                target=d["adb"],
                path="/tmp/boardduet/relay-" + sha + path.suffix,
                limit=size,
                size=size,
                sha256=sha,
            )
            try:
                session.board.file_runner(session.board.tools["adb"], row, path, threading.Event())
            except Fault as exc:
                if exc.code != "DESTINATION_EXISTS":
                    raise
            session.call("relay.cache", dict(selection, asset=sha))
