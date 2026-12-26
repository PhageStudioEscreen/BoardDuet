"""Discover official releases and verify a selected asset before installation."""
import hashlib
import http.client
import io
import json
import platform
import re
import ssl
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from boardduet.core import ROOT, Fault, require

VERSION = (ROOT / "VERSION").read_text("ascii").strip()
RELEASES = "https://github.com/PhageStudioEscreen/BoardDuet/releases"
LATEST = "https://api.github.com/repos/PhageStudioEscreen/BoardDuet/releases?per_page=100"


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,7})(?:\.(?:0|[1-9][0-9]{0,7})){2}", value):
        raise ValueError("需要 major.minor.patch 格式的稳定版本号")
    return tuple(map(int, value.split(".")))


def asset_names(system, machine):
    arch = {"amd64": "x86_64", "aarch64": "arm64"}.get(machine.lower(), machine.lower())
    if system == "win32" and arch == "x86_64":
        return ["BoardDuet-Windows-x86_64.exe"]
    if system == "darwin" and arch in ("x86_64", "arm64"):
        return [f"BoardDuet-macOS-{arch}.zip"]
    if system == "linux" and arch == "x86_64":
        return ["BoardDuet-Linux-x86_64.tar.gz", "BoardDuet-Linux-x86_64.deb"]
    return []


def release_info(data, current, system, machine, preview=False):
    tag = data.get("tag_name")
    require(not data.get("draft") and data.get("prerelease", False) is preview
            and isinstance(tag, str) and tag.startswith("v"), "NO_STABLE", "发布通道不匹配")
    version = tag[1:]
    newer = version_tuple(version) > version_tuple(current)
    assets = {a["name"] for a in data["assets"] if a.get("state") == "uploaded"}
    downloads = []
    if newer and "SHA256SUMS" in assets:
        for name in asset_names(system, machine):
            if name in assets:
                downloads.append({"name": name, "url": f"{RELEASES}/download/{tag}/{name}"})
    return {"current": current, "latest": version, "newer": newer, "downloads": downloads,
            "notes": str(data.get("body") or "")[:2000], "channel": "preview" if preview else "stable"}


def catalog():
    try:
        with open_official(LATEST, 10) as response:
            data = json.loads(response.read(8 * 1024 * 1024))
        require(isinstance(data, list), "UPDATE_CHECK", "GitHub 发布列表格式无效")
        result = []
        for row in data:
            if (not isinstance(row, dict) or row.get("draft") is not False
                    or not row.get("published_at") or not isinstance(row.get("prerelease"), bool)):
                continue
            tag = row.get("tag_name")
            if not isinstance(tag, str) or not tag.startswith("v"):
                continue
            try:
                version_tuple(tag[1:])
            except ValueError:
                continue
            result.append(row)
        return sorted(result, key=lambda row: version_tuple(row["tag_name"][1:]), reverse=True)
    except HTTPError as exc:
        if exc.code == 404:
            raise Fault("NO_RELEASE", "尚无公开版本或仓库不可访问") from exc
        raise Fault("UPDATE_HTTP", f"GitHub 暂时不可用（HTTP {exc.code}），请稍后再试") from exc
    except (OSError, ValueError, TypeError, http.client.HTTPException) as exc:
        raise Fault("UPDATE_CHECK", "无法获取版本信息，请检查网络或稍后再试") from exc


def open_official(url, timeout):
    context = ssl.create_default_context()
    if getattr(sys, "frozen", False):
        import certifi
        context.load_verify_locations(cafile=certifi.where())
    return urlopen(Request(url, headers={"User-Agent": "BoardDuet"}), timeout=timeout, context=context)


def select(rows, preview, filename=None):
    """Return the highest ready release; keep an unfinished one for the UI if necessary."""
    pending = None
    for row in rows:
        if row["prerelease"] is not preview:
            continue
        info = release_info(row, VERSION, sys.platform, platform.machine(), preview)
        if not info["newer"]:
            return pending or (info, row)
        if any(not filename or d["name"] == filename for d in info["downloads"]):
            return info, row
        pending = pending or (info, row)
    return pending or (None, None)


def check_update():
    from boardduet.updater import installer_name
    rows = catalog()
    filename = installer_name()
    stable, _ = select(rows, False, filename)
    preview, _ = select(rows, True, filename)
    result = stable or {"current": VERSION, "latest": None, "newer": False, "downloads": [], "channel": "stable"}
    return dict(result, preview=preview, installer=filename)


def download(row, name, dest):
    """No client URLs, paths or checksums. Verify the release marker and GitHub digest."""
    tag = row["tag_name"]
    version_tuple(tag[1:])
    require(tag.startswith("v") and name in asset_names(sys.platform, platform.machine()),
            "BAD_UPDATE", "不支持的更新包")
    assets = {a["name"]: a for a in row["assets"] if a["state"] == "uploaded"}
    require(name in assets and "SHA256SUMS" in assets, "BAD_UPDATE", "更新包尚未就绪")
    base = f"{RELEASES}/download/{tag}/"

    def read_asset(file, limit, output):
        with open_official(base + file, 60) as response:
            url = urlsplit(response.geturl())
            require(url.scheme == "https" and (url.hostname == "github.com" or
                    (url.hostname or "").endswith(".githubusercontent.com")), "BAD_UPDATE", "非官方更新地址")
            total = 0
            sha = hashlib.sha256()
            while block := response.read(256 * 1024):
                total += len(block)
                require(total <= limit, "BAD_UPDATE", "更新文件超过限制")
                sha.update(block)
                output.write(block)
        advertised = assets[file].get("digest")
        require(total > 0 and total == assets[file]["size"] and
                (not advertised or advertised == "sha256:" + sha.hexdigest()),
                "BAD_UPDATE", "GitHub 附件大小或摘要不符")
        return sha.hexdigest()

    sums = io.BytesIO()
    read_asset("SHA256SUMS", 65536, sums)
    hashes = [line.split()[0] for line in sums.getvalue().decode("ascii").splitlines()
              if len(line.split()) == 2 and line.split()[1] == name]
    require(len(hashes) == 1 and re.fullmatch("[0-9a-f]{64}", hashes[0]), "BAD_UPDATE", "缺少唯一的校验和")
    with dest.open("xb") as out:
        actual = read_asset(name, 512 * 1024**2, out)
    require(actual == hashes[0], "BAD_UPDATE", "更新包 SHA-256 校验失败，未安装")
    return actual
