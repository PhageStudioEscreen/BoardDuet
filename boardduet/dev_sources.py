"""Query the SDK project's release channel. No endpoints or commands from the web UI."""
import hashlib
from http.client import HTTPException
import json
import os
import re
import tempfile
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from boardduet import github_api
from boardduet.contribute import UPSTREAM
from boardduet.core import Fault, atomic_json, https_context, require

CHANNEL = "https://raw.githubusercontent.com/PhageStudioEscreen/sdk/main/development.json"
DOCKER = "https://raw.githubusercontent.com/PhageStudioEscreen/docker"
FILES = {"dockerfile": "Dockerfile", "firmware": "firmware/compose.yaml"}
INVALID = "官方开发资源清单无法核验。请重新查询，不会更改已有环境。"
LIMIT = 64 * 1024
LOCK = threading.Lock()
VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"


def https_url(value):
    if not isinstance(value, str) or not value.isprintable():
        return False
    try:
        url = urlsplit(value)
        return (url.scheme == "https" and bool(url.hostname) and url.username is None
                and url.password is None and not url.fragment and url.port in (None, 443))
    except ValueError:
        return False


def image_reference(value):
    if isinstance(value, str) and re.fullmatch(
            r"ghcr\.io/phagestudioescreen/escreen-ubuntu:"+VERSION+r"@sha256:[0-9a-f]{64}", value):
        return value
    return None


def sdk_version(spec):
    url = spec.get("url") if isinstance(spec, dict) else None
    if not isinstance(url, str):
        return ""
    match = re.fullmatch(r"https://github\.com/PhageStudioEscreen/sdk/releases/download/"
                         r"toolchain-v("+VERSION+r")/rk3506-sdk\.tar\.zst", url)
    return match[1] if match else ""


def valid_spec(data):
    return (isinstance(data, dict) and data.get("target") == "rk3506"
            and type(data.get("version")) is int and data["version"] == 1
            and isinstance(data.get("sha256"), str) and re.fullmatch("[0-9a-f]{64}", data["sha256"])
            and type(data.get("size")) is int and 0 < data["size"] <= 4*1024**3)


def validate(catalog):
    try:
        require(isinstance(catalog, dict) and set(catalog) - {"full"} == {
            "version", "repository", "branch", "submodules", "image", "sdk", *FILES}
            and type(catalog["version"]) is int and catalog["version"] == 1
            and image_reference(catalog["image"]), "BAD_SOURCES", INVALID)
        if "full" in catalog:
            full = catalog["full"]
            require(isinstance(full, dict) and set(full) == {"repository","revision","sha256","size","projects"}
                    and full["repository"] == "https://github.com/PhageStudioEscreen/sdk.git"
                    and re.fullmatch("[0-9a-f]{40}", full["revision"])
                    and re.fullmatch("[0-9a-f]{64}", full["sha256"])
                    and type(full["size"]) is int and 0 < full["size"] < 128*1024**3
                    and type(full["projects"]) is int and 0 < full["projects"] <= 4096, "BAD_SOURCES", INVALID)
        sdk = catalog["sdk"]
        require(valid_spec(sdk) and sdk_version(sdk)
                and set(sdk) == {"version", "target", "size", "sha256", "url"}, "BAD_SOURCES", INVALID)
        for key in FILES:
            pin = catalog[key]
            require(isinstance(pin, dict) and set(pin) == {"revision", "sha256"}
                    and re.fullmatch("[a-f0-9]{40}", pin["revision"])
                    and re.fullmatch("[a-f0-9]{64}", pin["sha256"]), "BAD_SOURCES", INVALID)
        branch, modules = catalog["branch"], catalog["submodules"]
        require(catalog["repository"] == f"https://github.com/{UPSTREAM}.git"
                and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]{0,119}", branch)
                and ".." not in branch and "//" not in branch and not branch.endswith(("/", ".", ".lock"))
                and isinstance(modules, dict) and set(modules) == {"lvgl", "modules/cherryrb"}
                and all(re.fullmatch(r"https://github\.com/[\w-]+/[\w.-]+\.git", url, re.ASCII)
                        for url in modules.values()), "BAD_SOURCES", INVALID)
        return catalog
    except (KeyError, TypeError, ValueError, AttributeError):
        raise Fault("BAD_SOURCES", INVALID) from None


def identity(catalog):
    return hashlib.sha256(json.dumps(catalog, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise Fault("BAD_SOURCES", INVALID)


def fetch(url, *, limit=LIMIT):
    body=github_api.metadata(url,limit)
    if body is not None:
        return body
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=https_context()))
    request = urllib.request.Request(url, headers={"User-Agent":"BoardDuet", "Accept-Encoding":"identity"})
    try:
        with opener.open(request, timeout=10) as response:
            require(response.status == 200, "BAD_SOURCES", INVALID)
            body = response.read(limit+1)
            require(0 < len(body) <= limit, "BAD_SOURCES", INVALID)
            return body
    except (OSError, HTTPException) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            exc.close()
            if exc.code in (404, 410):
                raise Fault("SOURCES_MISSING", "官方仓库没有找到所需的开发资源。请稍后重新查询，已有环境不受影响。") from None
            if exc.code in (401, 403, 429):
                raise Fault("SOURCES_ACCESS", "官方仓库暂时拒绝了查询。请稍后重试，或检查网络访问限制。") from None
        raise Fault("SOURCES_NETWORK", "无法查询官方开发资源。请检查 GitHub 连接或代理后重试，已有工程不受影响。") from None


def read_cache(path):
    if not path.is_symlink() and path.is_file():
        with path.open("rb") as stream:
            data = stream.read(LIMIT+1)
        if len(data) <= LIMIT:
            return data
    return b""


def load(folder):
    """Passive status/restore: never access the network."""
    try:
        record = json.loads(read_cache(folder/"catalog.json"), object_pairs_hook=unique)
        catalog = validate(record["catalog"])
        if record["checksum"] == identity(catalog):
            return catalog
    except (Fault, OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    return {}


def query(folder, *, refresh=False):
    """Return an immutable selection and its provenance. Never replace a valid cache on failure."""
    with LOCK:
        cached = load(folder)
        if cached and not refresh:
            return cached, "cache"
        try:
            try:
                catalog = validate(json.loads(fetch(CHANNEL), object_pairs_hook=unique))
            except Fault as exc:
                if exc.code!="SOURCES_MISSING":
                    raise
                from boardduet import dev_releases
                rows,source=dev_releases.discover(folder,refresh=True)
                return rows[0]["catalog"],source
            except (ValueError, RecursionError):
                raise Fault("BAD_SOURCES", INVALID) from None
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_json(folder/"catalog.json", dict(catalog=catalog, checksum=identity(catalog)))
            return catalog, "online"
        except (Fault, OSError) as exc:
            github_api.note(exc)
            if cached:
                return cached, "offline"
            if isinstance(exc, Fault):
                raise
            raise Fault("SOURCES_CACHE", "无法保存资源清单，请检查工作台目录的权限和磁盘空间。") from None


def checkout(folder, *, online=True, refresh=False):
    catalog = query(folder, refresh=refresh)[0] if online else load(folder)
    return project(catalog)


def project(catalog):
    require(catalog, "BAD_SOURCES", INVALID)
    return {k: catalog[k] for k in ("repository", "branch", "submodules")}


def resource(folder, catalog, key):
    """Read only a known Docker repository file at an exact commit; recheck even cached bytes."""
    pin = validate(catalog)[key]
    path = folder/(pin["sha256"]+".resource")
    try:
        body = read_cache(path)
        if hashlib.sha256(body).hexdigest() == pin["sha256"] and body:
            return body
        body = fetch(f"{DOCKER}/{pin['revision']}/{FILES[key]}")
        require(hashlib.sha256(body).hexdigest() == pin["sha256"], "RESOURCE_HASH",
                "开发配方校验失败，已停止。请重新查询官方资源。")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            staged = os.path.join(tmp, "download")
            with open(staged, "xb") as out:
                out.write(body)
            os.replace(staged, path)
        return body
    except OSError:
        raise Fault("SOURCES_CACHE", "无法保存开发配方，请检查工作台目录的权限和磁盘空间。") from None
