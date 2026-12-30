"""Resume a digest-pinned SDK archive without sending login credentials."""
import hashlib
from http.client import HTTPException
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request

from boardduet.core import Fault, https_context, require
from boardduet.dev_sources import https_url


class AssetRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        source = urllib.parse.urlsplit(req.full_url).hostname
        target = urllib.parse.urlsplit(newurl).hostname
        # Release assets redirect to a short-lived storage URL. Never log it.
        allowed = source == target or source == "github.com" and target in (
            "release-assets.githubusercontent.com", "objects.githubusercontent.com")
        require(https_url(newurl) and allowed, "SDK_REDIRECT", "SDK 下载地址跳转到未核对的位置，已停止。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def valid_spec(data):
    return (isinstance(data, dict) and data.get("target") == "rk3506" and data.get("version") == 1
            and isinstance(data.get("sha256"), str) and re.fullmatch("[0-9a-f]{64}", data["sha256"])
            and type(data.get("size")) is int and 0 < data["size"] <= 4*1024**3)


def obtain(folder, spec, report=lambda *args: None):
    require(valid_spec(spec), "SDK_MISSING", "缺少有效的 SDK 校验清单。")
    size, sha = spec["size"], spec["sha256"]
    bundled = folder/"rk3506-sdk.tar.zst"
    path = folder/(sha+".tar.zst")
    part = folder/(sha+".part")
    for file in (path, bundled):
        if file.is_file() and not file.is_symlink() and file.stat().st_size == size:
            report("verify", size, size)
            if digest(file) == sha:
                return file
    if (bundled.exists() or path.exists()) and not spec.get("url"):
        raise Fault("SDK_HASH", "离线包与 SDK 清单不匹配，请核对来源后重试。")
    url = spec.get("url")
    require(https_url(url), "SDK_MISSING", "没有可用的 SDK 离线包或 HTTPS 下载地址。")
    require(not part.is_symlink() and (not part.exists() or part.is_file() and part.stat().st_nlink == 1),
            "SDK_CACHE", "下载缓存异常，请检查 SDK 目录。")
    offset = part.stat().st_size if part.exists() else 0
    if offset >= size:
        if offset == size and digest(part) == sha:
            os.replace(part, path)
            return path
        part.unlink()
        offset = 0
    require(shutil.disk_usage(folder).free >= size-offset, "NO_SPACE", "SDK 下载目录空间不足。")
    headers = {"User-Agent": "BoardDuet", "Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    opener = urllib.request.build_opener(AssetRedirect(), urllib.request.HTTPSHandler(context=https_context()))
    report("download", offset, size)
    try:
        with opener.open(urllib.request.Request(url, headers=headers), timeout=45) as src:
            status = getattr(src, "status", 200)
            if status == 206:
                require(src.headers.get("Content-Range") == f"bytes {offset}-{size-1}/{size}",
                        "SDK_RANGE", "服务器返回的续传位置不正确，已保留原有下载。")
            else:
                require(status == 200, "SDK_DOWNLOAD", "服务器未提供完整 SDK 文件。")
                offset = 0
                require(shutil.disk_usage(folder).free + (part.stat().st_size if part.exists() else 0) >= size,
                        "NO_SPACE", "服务器不支持续传，完整下载需要更多空间。")
            with part.open("ab" if offset else "wb") as dest:
                while chunk := src.read(1024*1024):
                    require(dest.tell()+len(chunk) <= size, "SDK_SIZE", "SDK 大小不匹配，未启用。")
                    dest.write(chunk)
                    report("download", dest.tell(), size)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code in (404, 410):
            raise Fault("SDK_NOT_FOUND", "下载源还没有这个版本的 SDK。可稍后重试或使用校验匹配的离线包。") from None
        if exc.code == 429 or (exc.code == 403 and (exc.headers or {}).get("X-RateLimit-Remaining") == "0"):
            raise Fault("SDK_LIMIT", "下载请求过于频繁，请稍后重试。已下载的部分会保留。") from None
        if exc.code in (401, 403):
            raise Fault("SDK_ACCESS", "SDK 下载源拒绝访问，请核对资源权限。") from None
        if exc.code == 416:
            part.unlink(missing_ok=True)
            raise Fault("SDK_RANGE", "下载源不接受原来的续传位置，重试时将重新下载。") from None
        raise Fault("SDK_DOWNLOAD", "SDK 下载服务暂时不可用，请稍后重试。") from None
    except (OSError, HTTPException) as exc:
        raise Fault("SDK_INTERRUPTED", "SDK 下载中断。请检查网络与空间，重试时会尝试续传。") from exc
    require(part.stat().st_size == size, "SDK_INTERRUPTED", "SDK 下载不完整。已保留下载进度，请重试。")
    report("verify", size, size)
    if digest(part) != sha:
        part.unlink()
        raise Fault("SDK_HASH", "SDK 内容校验失败，未启用。请核对来源后重新下载。")
    os.replace(part, path)
    return path
