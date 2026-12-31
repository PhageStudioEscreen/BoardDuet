"""Locally initiated, fixed-package installs. No UI-supplied executable or install flags."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading

from boardduet.core import Fault, require
from boardduet.dev_host import executable

PACKAGES = {"git": "Git.Git", "gh": "GitHub.cli"}
_install = threading.Lock()


def version(name):
    path = executable(name)
    if path:
        try:
            result = subprocess.run([path, "--version"], stdin=subprocess.DEVNULL, capture_output=True, timeout=6,
                                    creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            text = result.stdout.decode("utf8", "replace").splitlines()
            if result.returncode == 0 and text and text[0].startswith(name+" version "):
                return text[0].split()[2][:48]
        except (OSError, subprocess.TimeoutExpired, IndexError):
            pass
    return ""


def winget():
    if sys.platform == "win32":
        path = Path(os.environ["LOCALAPPDATA"])/"Microsoft/WindowsApps/winget.exe"
        if path.is_file():
            return str(path)
        return shutil.which("winget.exe")
    return None


def install(name, confirm):
    require(sys.platform == "win32" and name in PACKAGES and confirm is True,
            "CONFIRM_REQUIRED", "请先确认要安装的工具。")
    require(_install.acquire(blocking=False), "INSTALL_BUSY", "已有安装任务，请等待完成。")
    try:
        if current := version(name):
            return dict(version=current)
        exe = winget()
        require(exe, "WINGET_MISSING", "未找到 Windows 应用安装程序，请从官网安装后重新检测。")
        try:
            proc = subprocess.run([exe, "install", "--id", PACKAGES[name], "--exact", "--source", "winget",
                                   "--silent", "--accept-package-agreements", "--accept-source-agreements",
                                   "--disable-interactivity", "--no-upgrade"], stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=900, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Fault("INSTALL_UNKNOWN", "没有收到安装结果，请先重新检测，或从官网下载。") from exc
        current = version(name)
        require(current, "INSTALL_FAILED", f"安装未完成（{proc.returncode}）。请检查系统提示或从官网下载后重新检测。")
        return dict(version=current)
    finally:
        _install.release()


def login():
    gh = executable("gh")
    require(sys.platform == "win32" and gh, "GH_MISSING", "请先安装 GitHub CLI。")
    try:
        proc = subprocess.Popen([gh, "auth", "login", "--hostname", "github.com", "--git-protocol", "https", "--web"],
                                creationflags=subprocess.CREATE_NEW_CONSOLE)
        threading.Thread(target=proc.wait, daemon=True).start()
    except OSError as exc:
        raise Fault("GH_LOGIN", "请在终端中运行 gh auth login。") from exc
    return {}
