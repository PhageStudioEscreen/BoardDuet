"""Native-only document selection and authenticated private maintenance archives."""

import json
import os
from pathlib import Path
import secrets
import shutil
import struct
import subprocess
import sys

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from boardduet.core import Fault, require

CHUNK = 512 * 1024
MAGIC = b"BoardDuet Backup v1\n"
TYPES = {"app": "pgsapp", "config": "bdconfig", "system": "bdsystem", "firmware": "zip"}


def choose(kind, save=False):
    ext = TYPES[kind]
    name = "BoardDuet-" + kind + "-" + secrets.token_hex(3) + "." + ext if save else ""
    if sys.platform == "win32":
        exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = """
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms
$d=New-Object System.Windows.Forms.%s
$d.Filter='BoardDuet (*.%s)|*.%s'
$d.DefaultExt='%s'
$d.FileName='%s'
if ($d.ShowDialog() -eq 'OK') { [Console]::Write($d.FileName) }
""" % ("SaveFileDialog" if save else "OpenFileDialog", ext, ext, ext, name)
        args = [str(exe), "-NoProfile", "-STA", "-NonInteractive", "-Command", script]
    elif sys.platform == "darwin":
        dialog = 'choose file name default name "' + name + '"' if save else "choose file"
        args = ["/usr/bin/osascript", "-e", "POSIX path of (" + dialog + ")"]
    elif shutil.which("zenity"):
        args = ["zenity", "--file-selection", "--file-filter=*." + ext]
        if save:
            args += ["--save", "--filename=" + name]
    elif shutil.which("kdialog"):
        args = [
            "kdialog",
            "--getsavefilename" if save else "--getopenfilename",
            str(Path.home()),
            "*." + ext,
        ]
    else:
        raise Fault("PICKER_MISSING", "请在接板电脑上安装 zenity 或 kdialog。")
    result = subprocess.run(
        args,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=240,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    text = result.stdout.decode("utf8").rstrip("\r\n")
    require(result.returncode == 0 and text, "CANCELLED", "未选择文件。")
    p = Path(text)
    require(
        p.is_absolute()
        and not p.drive.startswith("\\\\")
        and p.suffix.lower() == "." + ext
        and not p.is_symlink()
        and (not os.path.lexists(p) if save else p.is_file()),
        "BAD_FILE",
        "请选择本机上的 ." + ext + " 文件；保存时请使用新文件名。",
    )
    return p


def key(state, create=False):
    path = state / "keyboard-backup.key"
    if create and not os.path.lexists(path):
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(secrets.token_bytes(32))
            f.flush()
            os.fsync(f.fileno())
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size == 32,
        "KEY_MISSING",
        "请使用制作备份的电脑和系统账户，保留原工作台数据。",
    )
    return AESGCM(path.read_bytes())


def save_file(state, path, kind, device, blocks):
    """AEAD per chunk, including ordering, end-of-file and the authenticated manifest."""
    cipher = key(state, True)
    nonce = secrets.token_bytes(8)
    header = MAGIC + nonce
    meta = json.dumps(dict(kind=kind, device=device), sort_keys=True).encode()
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        try:
            stream.write(header)

            def emit(index, data):
                require(len(data) <= CHUNK, "BAD_SIZE", "备份分块异常")
                blob = cipher.encrypt(nonce + index.to_bytes(4, "big"), data, header)
                stream.write(struct.pack(">I", len(blob)) + blob)

            emit(0, meta)
            index = 1
            for data in blocks:
                require(bool(data), "BAD_SIZE", "设备返回空数据")
                emit(index, data)
                index += 1
            emit(index, b"")
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            path.unlink(missing_ok=True)
            raise


def load_file(state, path, kind, device, limit, expected=None):
    cipher = key(state)
    with path.open("rb") as stream:
        header = stream.read(len(MAGIC) + 8)
        require(header.startswith(MAGIC), "BAD_BACKUP", "不是 BoardDuet 备份文件。")
        require(expected is None or expected == header, "CHANGED", "所选备份已变化，请重新选择。")
        total = 0
        for index in range(65536):
            (size,) = struct.unpack(">I", stream.read(4))
            require(16 <= size <= CHUNK + 16, "BAD_BACKUP", "备份文件已损坏。")
            data = cipher.decrypt(header[-8:] + index.to_bytes(4, "big"), stream.read(size), header)
            if index == 0:
                require(
                    json.loads(data) == dict(kind=kind, device=device),
                    "MISMATCH",
                    "备份类型或键盘身份不匹配。",
                )
            elif not data:
                require(total and not stream.read(1), "BAD_BACKUP", "备份内容不完整。")
                return
            else:
                total += len(data)
                require(total <= limit, "BAD_SIZE", "备份超出设备容量。")
                yield data
    raise Fault("BAD_BACKUP", "备份内容不完整。")


def original(state, path, device, *, with_pin=False):
    """Inspect only the authenticated header. Decrypt and verify all data before reboot."""
    with path.open("rb") as f:
        header = f.read(len(MAGIC) + 8)
        (size,) = struct.unpack(">I", f.read(4))
        require(header.startswith(MAGIC) and 16 < size < 4096, "BAD_BACKUP", "不是有效的系统备份。")
        meta = json.loads(key(state).decrypt(header[-8:] + bytes(4), f.read(size), header))
    origin = meta["device"]
    require(
        meta["kind"] == "system" and all(origin[k] == device[k] for k in ("device", "layout", "sectors")),
        "MISMATCH",
        "不是同一把键盘或分区布局已变化，不能覆盖。",
    )
    return (origin, header) if with_pin else origin
