"""Read-only stable release check. Never execute or install downloaded files."""
import json
import platform
import re
import ssl
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from boardduet.core import ROOT, Fault, require

VERSION = (ROOT / "VERSION").read_text("ascii").strip()
RELEASES = "https://github.com/PhageStudioEscreen/BoardDuet/releases"
LATEST = "https://api.github.com/repos/PhageStudioEscreen/BoardDuet/releases/latest"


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


def release_info(data, current, system, machine):
    tag = data.get("tag_name")
    require(not data.get("draft") and not data.get("prerelease")
            and isinstance(tag, str) and tag.startswith("v"), "NO_STABLE", "暂时没有可用的正式版")
    version = tag[1:]
    newer = version_tuple(version) > version_tuple(current)
    assets = {a["name"] for a in data["assets"] if a.get("state") == "uploaded"}
    # Only link to known release filenames on our own GitHub repository.
    downloads = []
    if newer and "SHA256SUMS" in assets:
        for name in asset_names(system, machine):
            if name in assets:
                downloads.append({"name": name, "url": f"{RELEASES}/download/{tag}/{name}"})
    return {"current": current, "latest": version, "newer": newer, "downloads": downloads}


def check_update():
    request = Request(LATEST, headers={"Accept": "application/vnd.github+json", "User-Agent": "BoardDuet"})
    context = ssl.create_default_context()
    if getattr(sys, "frozen", False):
        import certifi
        context.load_verify_locations(cafile=certifi.where())
    try:
        with urlopen(request, timeout=8, context=context) as response:
            data = json.loads(response.read(1024 * 1024))
        return release_info(data, VERSION, sys.platform, platform.machine())
    except HTTPError as exc:
        if exc.code == 404:
            raise Fault("NO_RELEASE", "尚无公开正式版，私有仓库请登录 GitHub 查看") from exc
        raise Fault("UPDATE_HTTP", f"GitHub 暂时不可用（HTTP {exc.code}），请稍后再试") from exc
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Fault("UPDATE_CHECK", "无法获取版本信息，请检查网络或稍后再试") from exc
