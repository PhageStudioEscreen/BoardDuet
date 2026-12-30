"""Content-addressed staging for local/UNC builds, tunnel uploads and ADB pulls."""
import base64
import hashlib
import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from boardduet.core import (
    DEFAULT_PARTITIONS,
    FASTBOOT_PARTS,
    ROCKUSB_PARTS,
    check_escreen_layout,
    decode,
    digest,
    parse_parameter,
    require,
    scan,
)

CHUNK = 512 * 1024


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value),
            "BAD_ARTIFACT", "镜像摘要无效")
    return value


def inside(root, name):
    root = Path(root).resolve(strict=True)
    require(isinstance(name, str) and name and ":" not in name and not Path(name).is_absolute()
            and not name.startswith(("/", "\\")), "BAD_PATH", "只接受来源中的相对路径")
    target = (root / name).resolve(strict=True)
    require(target.is_relative_to(root), "BAD_PATH", "路径越出固件目录")
    return target


def partition_layout(mode, content):
    """Use the same layout and partition allowlist for local and SFTP sources."""
    require(mode in ("fastboot", "rockusb"), "BAD_MODE", "请选择烧录模式")
    require(len(content) <= 256 * 1024, "BAD_PARAMETER", "parameter 文件过大")
    text = decode(content)
    names = parse_parameter(text)
    if mode == "rockusb":
        check_escreen_layout(text)
    result = {}
    for key in ["parameter", *names]:
        # A partition name must never become a tool option or special operation.
        supported = key in (FASTBOOT_PARTS if mode == "fastboot" else ROCKUSB_PARTS) and key not in (
            "loader", "update", "erase")
        result[key] = {"supported": supported, "checked": supported and key in DEFAULT_PARTITIONS}
    result["parameter"]["sha256"] = hashlib.sha256(content).hexdigest()
    return result


class Storage:
    def __init__(self, state):
        self.root = state / "cache"
        self.root.mkdir(exist_ok=True)
        # A one-shot transfer is never an artifact addressable by its digest.
        self.exchange = state / "transfers"
        self.exchange.mkdir(mode=0o700, exist_ok=True)
        for path in self.exchange.iterdir():
            if re.fullmatch(r"[a-f0-9]{32}\.part", path.name):
                path.unlink(missing_ok=True)
        self.lock = threading.RLock()
        self.uploads = {}
        self.exports = set()
        self.clean()

    def clean(self, protected=()):
        with self.lock:
            cutoff = time.time() - 86400
            for path in self.root.iterdir():
                abandoned = re.fullmatch(r"[a-f0-9]{32}\.part", path.name) and path.stem not in self.uploads
                if path.is_file() and path.name not in protected and (abandoned or path.stat().st_mtime < cutoff):
                    path.unlink(missing_ok=True)

    def file(self, sha):
        path = self.root / identifier(sha)
        require(path.is_file(), "MISSING_ARTIFACT", "未找到本机缓存，请重新上传")
        return path

    def temp(self):
        return self.root / (uuid.uuid4().hex + ".part")

    def require_space(self, size):
        require(0 <= size < shutil.disk_usage(self.root).free - 64 * 1024**2,
                "NO_SPACE", "暂存区空间不足")

    def commit(self, tmp, expected=None, export=False):
        sha = digest(tmp)
        require(not expected or sha == expected, "IMAGE_CHANGED", "文件摘要不匹配，请检查构建产物")
        file = self.root / sha
        with self.lock:
            if not file.exists() or digest(file) != sha:
                tmp.replace(file)
            file.touch()
            tmp.unlink(missing_ok=True)
            if export:
                self.exports.add((export, sha))
        return {"artifact_id": sha, "size": file.stat().st_size}

    def forget_remote(self, prefix="Agent/"):
        with self.lock:
            self.exports = {(owner, sha) for owner, sha in self.exports if not owner.startswith(prefix)}
            for key, (tmp, _, _, owner) in list(self.uploads.items()):
                if owner.startswith(prefix):
                    del self.uploads[key]
                    tmp.unlink(missing_ok=True)

    def discard_upload(self, key, owner):
        """An unsuccessful seal may already have removed the staged file."""
        with self.lock:
            if key in self.uploads:
                self.transfer("artifact.abort", {"upload": key}, owner)

    def transfer(self, action, params, owner="", *, snapshot=None):
        with self.lock:
            if action == "artifact.read":
                sha = identifier(params["artifact_id"])
                require((owner, sha) in self.exports, "DENIED", "仅能取回本次会话的 ADB 导出文件")
                with self.file(sha).open("rb") as f:
                    f.seek(int(params["offset"]))
                    return {"data": base64.b64encode(f.read(CHUNK)).decode()}
            if action in ("artifact.begin", "artifact.browser"):
                # A browser streams large images without buffering them for WebCrypto.
                # Hash the sealed snapshot on the workstation and show it before confirmation.
                sha = identifier(params["sha256"]) if action == "artifact.begin" else None
                size = int(params["size"])
                self.require_space(size)
                tmp = self.temp() if snapshot is None else self.exchange / (uuid.uuid4().hex + ".part")
                tmp.touch()
                self.uploads[tmp.stem] = (tmp, size, sha, owner)
                return {"upload": tmp.stem}
            key = params["upload"]
            require(key in self.uploads, "BAD_UPLOAD", "上传会话失效")
            tmp, size, sha, sender = self.uploads[key]
            require(sender == owner, "BAD_UPLOAD", "上传会话不匹配")
            if action == "artifact.abort":
                del self.uploads[key]
                tmp.unlink(missing_ok=True)
                return {}
            offset = tmp.stat().st_size
            if action == "artifact.chunk":
                block = base64.b64decode(params["data"], validate=True)
                require(offset == params["offset"] and offset + len(block) <= size and len(block) <= CHUNK,
                        "BAD_OFFSET", "上传位置或大小不一致")
                with tmp.open("ab") as out:
                    out.write(block)
                return {"offset": offset + len(block)}
            require(action == "artifact.finish" and size == offset, "INCOMPLETE", "文件尚未完整上传")
            del self.uploads[key]
            try:
                if snapshot is not None:
                    # Only the receiving workstation constructs this destination.
                    require(sha and size > 0 and digest(tmp) == sha, "IMAGE_CHANGED", "快照传输校验失败")
                    tmp.replace(snapshot)
                    return {"artifact_id": sha, "size": size}
                return self.commit(tmp, sha)
            finally:
                tmp.unlink(missing_ok=True)

    def source(self, cfg, build):
        root = cfg["source"]
        if not build:
            require(root, "NO_SOURCE", "请先在本机设置固件目录")
            return {key: (path, None, None) for key, path in scan(root).items()}
        require(root, "NO_SOURCE", "请先在本机设置固件目录")
        require(re.fullmatch(r"[\w-][\w.-]{0,100}", build), "BAD_BUILD", "构建编号无效")
        folder = inside(root, build)
        manifest = inside(folder, "manifest.json")
        require(manifest.stat().st_size < 1024**2, "BAD_BUILD", "清单过大")
        info = json.loads(manifest.read_text(encoding="utf-8-sig"))
        require(info["build"] == build, "BAD_BUILD", "构建编号与清单不一致")
        return {k: (inside(folder, row["file"]), identifier(row["sha256"]), int(row["size"]))
                for k, row in info["images"].items() if k in ROCKUSB_PARTS}

    def partitions(self, cfg, mode, build=None, parameter_path=None):
        """Web partition list, in parameter order. Never infer partitions from stray .img files."""
        require(mode in ("rockusb", "fastboot"), "BAD_MODE", "请选择烧录模式")
        sources = self.source(cfg, build)
        if not build and parameter_path:
            path = Path(parameter_path)
            require(path.is_absolute() and path.is_file(), "NO_PARAMETER", "指定的 parameter 文件不存在")
            sources["parameter"] = (path, None, None)
        require("parameter" in sources, "NO_PARAMETER", "固件目录中未找到 parameter.txt 或 parameter")
        path, expected_hash, expected_size = sources["parameter"]
        with path.open("rb") as f:
            content = f.read(256 * 1024 + 1)
        require(len(content) <= 256 * 1024, "BAD_PARAMETER", "parameter 文件过大")
        sha = hashlib.sha256(content).hexdigest()
        require(expected_hash in (None, sha) and expected_size in (None, len(content)),
                "IMAGE_CHANGED", "parameter 与构建清单不一致")
        result = partition_layout(mode, content)
        for key, item in result.items():
            source = sources.get(key)
            if source and (item["supported"] or key == "parameter"):
                file = source[0]
                item.update(name=file.name, size=file.stat().st_size, path=str(file))
        return result

    def stage(self, cfg, parts, p, remote):
        uploads = p.get("images", {})
        require(isinstance(uploads, dict) and set(uploads).issubset(parts),
                "BAD_PARTS", "上传镜像与选择的分区不匹配")
        sources = {}
        if len(uploads) < len(parts):
            require(p.get("source", "rockdev") == "rockdev", "NO_SOURCE", "未知固件源")
            require(not remote or p.get("build"), "BAD_BUILD", "远端请提供构建清单编号或上传带摘要的镜像")
            overrides = {} if remote or p.get("build") else p.get("overrides", {})
            for key in parts:
                if key not in uploads and overrides.get(key):
                    file = Path(overrides[key])
                    require(file.is_absolute() and file.is_file(),
                            "MISSING_IMAGE", f"{key} 指定的镜像不存在，未回退到默认文件")
                    sources[key] = (file, None, None)
            if len(sources) + len(uploads) < len(parts):
                sources = {**self.source(cfg, p.get("build")), **sources}
        images = {}
        for key in parts:
            if key in uploads:
                sha = identifier(uploads[key])
                file = self.file(sha)
                require(digest(file) == sha, "IMAGE_CHANGED", "缓存已损坏")
                name = p.get("names", {}).get(key, ROCKUSB_PARTS[key].filename)
                require(isinstance(name, str) and 0 < len(name) <= 255 and
                        not re.search(r"[\\/\x00-\x1f]", name), "BAD_IMAGE", "镜像文件名无效")
                item = {"artifact_id": sha, "size": file.stat().st_size, "name": name}
            else:
                require(key in sources, "MISSING_IMAGE", f"未找到 {key} 对应文件")
                file, sha, size = sources[key]
                require(file.is_file() and size in (None, file.stat().st_size),
                        "IMAGE_CHANGED", f"{key} 大小与清单不一致")
                tmp = self.temp()
                try:
                    shutil.copyfile(file, tmp)
                    item = self.commit(tmp, sha)
                    item["name"] = file.name
                finally:
                    tmp.unlink(missing_ok=True)
            require(item["size"] > 0, "MISSING_IMAGE", f"{key} 镜像为空")
            images[key] = item
        return images
