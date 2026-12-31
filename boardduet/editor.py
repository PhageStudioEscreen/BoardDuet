"""Local editor discovery and explicit launches. No editor account or token access."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from urllib.parse import quote

from boardduet.core import Fault, require


def windows_installs():
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for flag in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            for suffix, prop in ((r"App Paths\Code.exe", ""),
                                 (r"Uninstall\{771FD6B0-FA20-440A-A002-3B3BAC16DC50}_is1", "InstallLocation"),
                                 (r"Uninstall\{EA457B21-F73E-494C-ACAB-524FDE069978}_is1", "InstallLocation")):
                try:
                    with winreg.OpenKey(hive, "Software\\Microsoft\\Windows\\CurrentVersion\\"+suffix,
                                        0, winreg.KEY_READ | flag) as key:
                        yield Path(winreg.QueryValueEx(key, prop)[0].strip('"'))
                except OSError:
                    continue
    for name in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        if os.getenv(name):
            yield Path(os.environ[name]) / ("Programs" if name == "LOCALAPPDATA" else "") / "Microsoft VS Code"


def candidates():
    if sys.platform == "win32":
        yield from windows_installs()
    elif sys.platform == "darwin":
        for base in (Path("/Applications"), Path.home()/"Applications"):
            yield base/"Visual Studio Code.app"
    else:
        yield from map(Path, ("/usr/bin/code", "/usr/local/bin/code", "/snap/bin/code"))
    path = shutil.which("code") or (sys.platform == "win32" and shutil.which("code.exe"))
    if path:
        yield Path(path)


def executable(path):
    if not path.is_absolute():
        return None
    if sys.platform == "win32":
        if path.is_file() and path.name.lower() in ("code.cmd", "code"):
            path = path.parent.parent
        if path.is_dir():
            path /= "Code.exe"
        if path.name.lower() != "code.exe":
            return None
    else:
        if path.is_dir():
            path /= "Contents/Resources/app/bin/code" if sys.platform == "darwin" else "bin/code"
        if path.name != "code":
            return None
    if path.is_file() and os.access(path, os.X_OK):
        return path
    return None


def discover(preferred="", manual=False):
    if preferred:
        path = executable(Path(preferred))
        if path:
            return path
        require(not manual, "EDITOR_MISSING", "所选位置没有可执行的 VS Code，请选择安装目录。")
    return next((exe for path in candidates() if (exe := executable(path))), None)


def extension_installed(editor, name='remote-ssh'):
    # Remote SSH runs on the editor host, not in ~/.vscode-server on Linux.
    root = Path.home()/".vscode/extensions"
    portable = editor.parent/"data/extensions"
    if portable.is_dir():
        root = portable
    try:
        obsolete = json.loads((root/".obsolete").read_text("utf8")) if (root/".obsolete").is_file() else {}
        for path in root.glob("ms-vscode-remote."+name+"-*"):
            if path.name in obsolete:
                continue
            try:
                data = json.loads((path/"package.json").read_text("utf8"))
                if data.get("publisher") == "ms-vscode-remote" and data.get("name") == name:
                    return True
            except (OSError, ValueError, AttributeError):
                continue
    except (OSError, ValueError, TypeError):
        pass
    return False


def tools(editor, remote):
    result = dict(editor=str(editor or ""))
    if remote:
        result.update(ssh=bool(shutil.which("ssh")), extension=bool(editor and extension_installed(editor)))
    return result


def launch(args, *, terminal=False):
    try:
        if terminal:
            proc = subprocess.Popen(args, creationflags=subprocess.CREATE_NEW_CONSOLE)
        else:
            proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        try:
            require(proc.wait(timeout=.7) == 0, "OPEN_FAILED", "程序启动失败，请手动打开。")
        except subprocess.TimeoutExpired:
            threading.Thread(target=proc.wait, daemon=True).start()
    except OSError as exc:
        raise Fault("OPEN_FAILED", "未能启动程序，请核对安装位置和权限。") from exc


def open_project(editor, profile):
    require(editor, "EDITOR_MISSING", "请先安装 VS Code 或选择安装位置。")
    root = profile["checkout"]["root"]
    if profile.get("container"):
        authority = json.dumps({"containerName":"/"+profile["container"]},separators=(",",":")).encode().hex()
        uri = "vscode-remote://attached-container+" + authority + quote(root,safe="/")
    elif profile["mode"] == "remote":
        user, port = profile["user"], profile["port"]
        host = profile["host"].split("@")[-1]
        # Remote - SSH encodes a structured authority when username or port is explicit.
        authority = json.dumps(dict(hostName=host, user=user, port=port), separators=(",", ":")).encode().hex()
        uri = "vscode-remote://ssh-remote+" + authority + quote(root, safe="/")
    else:
        uri = Path(root).as_uri()
    launch([str(editor), "--new-window", "--folder-uri", uri])
