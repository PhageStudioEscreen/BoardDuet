"""Browse firmware directories and read fixed SDK filenames. No remote commands."""
import asyncio
import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
from pathlib import Path, PurePosixPath

from boardduet.core import ESCREEN_191, ROCKUSB_PARTS, Fault, require
from boardduet.storage import partition_layout


def directory_path(folder, remote=False):
    """Use the source machine's path rules, not the browser computer's."""
    require(isinstance(folder, str) and len(folder) <= 2048 and not re.search(r"[\x00-\x1f]", folder),
            "BAD_PATH", "目录路径无效")
    path = PurePosixPath(folder) if remote else Path(folder)
    require(path.is_absolute() and ".." not in path.parts, "BAD_PATH", "请使用绝对目录路径")
    return path


def listing(path, folders, parameter, separator):
    trail = [dict(name=p.name or p.anchor, path=str(p)) for p in [*reversed(path.parents), path]]
    return dict(path=str(path), trail=trail, separator=separator, parameter=parameter,
                folders=sorted(folders, key=str.casefold))


def local_folders(folder):
    path = directory_path(folder) if folder != "" else Path.home()
    folders = []
    parameter = ""
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                if re.search(r"[\x00-\x1f\ud800-\udfff]", entry.name):
                    continue
                try:
                    if entry.is_dir():
                        folders.append(entry.name)
                    elif entry.name.lower() in ("parameter.txt", "parameter") and entry.is_file():
                        parameter = entry.name
                except OSError:
                    continue  # An inaccessible link shouldn't hide its siblings.
    except OSError as exc:
        raise Fault("NO_DIRECTORY", "无法打开目录，请检查目录是否存在并确认读取权限") from exc
    result = listing(path, folders, parameter, os.sep)
    if os.name == "nt":
        if hasattr(os, "listdrives"):
            result["drives"] = os.listdrives()
        else:  # Python 3.11
            import ctypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            result["drives"] = [chr(65 + i) + ":\\" for i in range(26) if mask & (1 << i)]
    return result


async def remote_folders(conn, folder):
    import asyncssh

    async with conn.start_sftp_client() as sftp:
        path = directory_path(await sftp.realpath(".") if folder == "" else folder, remote=True)
        folders = []
        parameter = ""
        async for entry in sftp.scandir(str(path)):
            name = entry.filename
            if name in ("", ".", "..") or re.search(r"[/\x00-\x1f]", name):
                continue
            kind = entry.attrs.type
            is_dir = kind == asyncssh.FILEXFER_TYPE_DIRECTORY
            if kind in (asyncssh.FILEXFER_TYPE_SYMLINK, asyncssh.FILEXFER_TYPE_UNKNOWN):
                # Keep the lexical path so "up" works even for SDK symlinks.
                try:
                    is_dir = await sftp.isdir(str(path / name))
                except asyncssh.SFTPFailure:
                    continue
            if is_dir:
                folders.append(name)
            elif name in ("parameter.txt", "parameter"):
                parameter = name
        return listing(path, folders, parameter, "/")


async def metadata(sftp, folder, name):
    import asyncssh
    path = posixpath.join(folder, name)
    try:
        attrs = await sftp.stat(path)
        if not stat.S_ISREG(attrs.permissions or 0):
            return None
        # SDK rockdev entries are often symlinks to build outputs.
        target = await sftp.realpath(path)
    except (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath):
        return None
    return dict(path=path, name=name, size=attrs.size, target=target,
                mtime=attrs.mtime, mtime_ns=attrs.mtime_ns)


async def inspect_folder(sftp, folder, mode, server):
    parameter = (await metadata(sftp, folder, "parameter.txt") or
                 await metadata(sftp, folder, "parameter"))
    require(parameter, "NO_PARAMETER", "编译服务器目录中未找到 parameter.txt 或 parameter")
    async with sftp.open(parameter["path"], "rb") as f:
        content = await f.read(256 * 1024 + 1)
    layout = partition_layout(mode, content)
    layout["parameter"].update(parameter)
    for key, item in layout.items():
        if key == "parameter" or not item["supported"]:
            continue
        info = await metadata(sftp, folder, ROCKUSB_PARTS[key].filename)
        if info:
            item.update(info)
        else:
            item["checked"] = False
    version = json.dumps([server, folder, mode, layout], sort_keys=True).encode()
    return layout, hashlib.sha256(version).hexdigest(), content


async def fetch(conn, server, folder, mode, parts=(), version=None, destination=None, *, relay=False):
    """Scan metadata only, or freeze just this selection and recheck the entire scan."""
    async with conn.start_sftp_client() as sftp:
        async def inspect():
            return await asyncio.wait_for(inspect_folder(sftp, folder, mode, server), 30)

        layout, current, parameter = await inspect()
        if destination is None:
            return dict(layout=layout, version=current)
        require(version == current, "SOURCE_CHANGED", "服务器、目录或固件已变化，请重新扫描")
        total = 0
        for key in parts:
            item = layout.get(key, {})
            require(item.get("supported"), "BAD_PARTS", "所选分区不在当前分区表中或不支持")
            require(item.get("size", 0) > 0, "MISSING_IMAGE", f"服务器缺少有效的 {key} 镜像")
            limit = ESCREEN_191["capacities"].get(key) if mode == "rockusb" else None
            require(not limit or item["size"] <= limit, "IMAGE_TOO_LARGE", f"{key} 镜像超过 {ESCREEN_191['model']} 分区容量")
            total += item["size"]
        require(total <= shutil.disk_usage(destination).free, "NO_SPACE", "本机空间不足，无法创建快照")
        images = {}
        # The receiving board validates the layout independently, even if not writing it.
        if relay and "parameter" not in parts:
            (destination / "parameter").write_bytes(parameter)
        for key in parts:
            item = layout[key]
            sha = hashlib.sha256()
            with (destination / key).open("xb") as out:
                if key == "parameter":
                    out.write(parameter)
                    sha.update(parameter)
                else:
                    async with sftp.open(item["path"], "rb") as f:
                        remaining = item["size"]
                        while remaining:
                            chunk = await asyncio.wait_for(f.read(min(1024 * 1024, remaining)), 60)
                            require(chunk, "IMAGE_CHANGED", f"{key} 传输中断，请重新扫描")
                            out.write(chunk)
                            sha.update(chunk)
                            remaining -= len(chunk)
                require(out.tell() == item["size"], "IMAGE_CHANGED", f"{key} 大小已改变，请重新扫描")
            images[key] = dict(name=item["name"], size=item["size"], artifact_id=sha.hexdigest())
            if mode == "rockusb" and key in ESCREEN_191["capacities"]:
                images[key]["capacity"] = ESCREEN_191["capacities"][key]
        require((await inspect())[1] == current, "SOURCE_CHANGED", "下载期间固件已变化，请重新扫描")
        return images
