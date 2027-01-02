"""Build a self-contained BoardDuet on the target OS, then smoke test it."""
import argparse
import importlib.metadata
import json
import os
import platform
import plistlib
import secrets
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

from boardduet.core import TOOL_DIRS, USB_SUPPORT
from boardduet.updates import VERSION, asset_names, version_tuple
from boardduet.web_assets import WEB_FILES
from rkctl_remote import Client
from scripts.build_packages import COMMON, ROOT, install_linux_resources, is_tool_binary, tool_files

OUT = ROOT / "dist/native"


def collect_files(folder, version):
    """Copy only runtime resources and license files, never the checkout or state."""
    for name in COMMON:
        if name.endswith(".py") and name not in ("rkctl_remote.py", "boardduet/simple_device.py", "boardduet/ota_upkeep.py", "boardduet/firmware_device.py", "boardduet/drm_reader.py", "boardduet/ssh_session.py",
                                                "boardduet/mirror_device.py", "boardduet/sim_session.py", "boardduet/dev_host.py", "boardduet/sdk_host.py", "boardduet/repo_host.py", "boardduet/contribute.py",
                                                "boardduet/publish_host.py", "boardduet/connectivity.py", "boardduet/registration.py"):
            continue
        dest = folder / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    (folder / "VERSION").write_text(version, encoding="ascii")
    licenses = folder / "licenses"
    python_license = next(p for p in (Path(sys.base_prefix) / "LICENSE.txt",
                                      Path(sysconfig.get_path("stdlib")) / "LICENSE.txt") if p.is_file())
    shutil.copyfile(python_license, licenses / "Python.LICENSE")
    deps = [r.split("==")[0] for r in (ROOT / "requirements.txt").read_text().splitlines()]
    for name in [*deps, "certifi", "pyinstaller"]:
        if name == "pyserial":  # The wheel omits the license; supplied in COMMON.
            continue
        dist = importlib.metadata.distribution(name)
        notices = [f for f in dist.files if ".dist-info/" in str(f)
                   and f.name.upper().startswith(("LICENSE", "COPYRIGHT", "NOTICE", "COPYING"))]
        if not notices:
            raise ValueError(f"No license found for {name}")
        for f in notices:
            shutil.copyfile(dist.locate_file(f), licenses / f"{name}-{f.name}")


def smoke_routes(role, version, *, published):
    """Only the two existing public binaries predate GitHub enrollment."""
    if role.get("setup") is not True or role.get("version") != version:
        raise RuntimeError("Incorrect first-run state or version")
    if published and version in ("0.9.0", "0.9.1") and "github" not in role:
        return ("/", "/boardduet.svg", "/app.css", "/app.js", "/workstation.js",
                "/vendor/xterm.mjs", "/vendor/addon-fit.mjs", "/vendor/xterm.css")
    if role.get("github") is not True:
        raise RuntimeError("Expected GitHub enrollment on a fresh workstation")
    return WEB_FILES


def smoke_test(executable, version, *, published=False):
    """Exercise the frozen HTTP service and its actual bundled resources, without USB."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        state = home / "state"
        env = dict(os.environ, HOME=tmp, USERPROFILE=tmp, RKCTL_HOME=str(state))
        opener = build_opener(ProxyHandler({}))
        proc = subprocess.Popen([str(executable), "serve", "--port", "0"], cwd=tmp, env=env)
        client = None
        try:
            for _ in range(600):
                if (state / "local.json").is_file():
                    break
                if proc.poll() is not None:
                    raise RuntimeError(f"Service exited with {proc.returncode}")
                time.sleep(.1)
            info = json.loads((state / "local.json").read_text("utf-8"))
            client = Client(info, True)
            address = f"http://127.0.0.1:{info['port']}"
            with opener.open(address + "/role", timeout=8) as response:
                role = json.load(response)
            for path in smoke_routes(role, version, published=published):
                with opener.open(address + path, timeout=8) as response:
                    if not response.read():
                        raise RuntimeError(f"Empty resource: {path}")
            if role.get("github"):
                # Keep the smoke offline. The packaged app must not accept local signup.
                password = secrets.token_urlsafe(20)
                body = json.dumps({"v": 1, "setup": True, "password": password, "confirm": password}).encode()
                request = Request(address + "/unlock", body, {"Origin": address, "Content-Type": "application/json"})
                with opener.open(request, timeout=15) as response:
                    if json.load(response).get("code") != "GITHUB_REQUIRED":
                        raise RuntimeError("Expected GitHub enrollment on a fresh workstation")
            status = client.call("doctor")["result"]
            for mode, flag in (("adb", "version"), ("fastboot", "--version"), ("rockusb", "-v")):
                tool = Path(status["tool_paths"][mode])
                if not status["tools"][mode] or tool.parent.parts[-2:] != ("tools", TOOL_DIRS[sys.platform]):
                    raise RuntimeError(f"Bundled {mode} not found: {tool}")
                # Version queries do not enumerate or write connected hardware.
                query = subprocess.run([tool, flag], cwd=tmp, env=env, check=True, timeout=15,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                print(query.stdout.decode("utf-8", "replace").strip())
                if sys.platform == "darwin" and mode == "rockusb" and b"v2.44" not in query.stdout:
                    raise RuntimeError("Expected macOS upgrade_tool v2.44")
            client.call("service.stop")
            client = None
            if proc.wait(20):
                raise RuntimeError("Service failed to stop")
        finally:
            # A one-file launcher can have a child holding state open on Windows.
            if client is not None and proc.poll() is None:
                try:
                    client.call("service.stop")
                    proc.wait(20)
                except Exception:
                    pass
            if proc.poll() is None:
                proc.terminate()
                proc.wait(15)


def build_deb(exe, root, data, version, output):
    install_linux_resources(root)
    app = root / "opt/boardduet"
    app.mkdir(parents=True)
    shutil.copy2(exe, app / "BoardDuet")
    (root / "usr/bin").mkdir(parents=True)
    (root / "usr/bin/boardduet").symlink_to("/opt/boardduet/BoardDuet")
    desktop = root / "usr/share/applications/boardduet.desktop"
    desktop.parent.mkdir(parents=True)
    desktop.write_text((ROOT / "packaging/linux/boardduet.desktop").read_text("utf-8").replace(
        "Exec=/opt/boardduet/BoardDuet.sh", "Exec=/opt/boardduet/BoardDuet"), encoding="utf-8")
    docs = root / "usr/share/doc/boardduet"
    docs.mkdir(parents=True)
    shutil.copyfile(ROOT / "LICENSE", docs / "copyright")
    shutil.copyfile(ROOT / "THIRD_PARTY_NOTICES.md", docs / "THIRD_PARTY_NOTICES.md")
    shutil.copytree(data / "licenses", docs / "licenses")
    control = root / "DEBIAN/control"
    control.parent.mkdir()
    control.write_text(f"""Package: boardduet
Version: {version}
Architecture: amd64
Section: devel
Priority: optional
Maintainer: egahp <egahp@qq.com>
Depends: libc6 (>= 2.35), xdg-utils
Description: BoardDuet embedded device workbench
 Shared serial, ADB and firmware workstation for developers and agents.
""", encoding="utf-8")
    subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "--build", root, output], check=True)


def windows_version(work, version):
    numbers = (*version_tuple(version), 0)
    if max(numbers) > 65535:
        raise ValueError("Windows version components must fit in 16 bits")
    path = work / "windows-version.txt"
    path.write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=63, flags=0,
                    OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904B0', [
    StringStruct('ProductName', 'BoardDuet'),
    StringStruct('FileDescription', 'BoardDuet embedded workbench'),
    StringStruct('FileVersion', '{version}'),
    StringStruct('ProductVersion', '{version}')
  ])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])
""", encoding="utf-8")
    return path


def build(version):
    version_tuple(version)
    names = asset_names(sys.platform, platform.machine())
    if not names:
        raise SystemExit("Unsupported build platform")
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        data = work / "data"
        data.mkdir()
        collect_files(data, version)
        mac = sys.platform == "darwin"
        win = sys.platform == "win32"
        options = ["--onedir", "--windowed", "--osx-bundle-identifier", "io.github.phagestudioescreen.boardduet"] if mac else ["--onefile"]
        for name in tool_files(sys.platform):
            # PyInstaller must preserve execute permissions and sign nested Mach-O files.
            kind = "--add-binary" if is_tool_binary(name) else "--add-data"
            options.extend([kind, f"{ROOT / name}:{Path(name).parent.as_posix()}"])
        if win:
            options.extend(["--windowed", "--version-file", windows_version(work, version)])
        # AsyncSSH registers SSH modules by name at import time, before the login page opens.
        subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--noupx",
                        "--collect-submodules", "asyncssh",
                        "--name", "BoardDuet", "--distpath", work / "dist", "--workpath", work / "build",
                        "--specpath", work, "--add-data", f"{data}:.", "--log-level", "WARN",
                        "--paths", ROOT, *options, ROOT / "scripts/native_launcher.py"], cwd=ROOT, check=True)
        app = work / "dist/BoardDuet.app"
        exe = app / "Contents/MacOS/BoardDuet" if mac else work / "dist" / ("BoardDuet.exe" if win else "BoardDuet")
        if mac:
            plist = app / "Contents/Info.plist"
            info = plistlib.loads(plist.read_bytes())
            info.update(CFBundleShortVersionString=version, CFBundleVersion=version)
            plist.write_bytes(plistlib.dumps(info))
            # Refresh PyInstaller's ad-hoc signature after the plist change.
            subprocess.run(["codesign", "--force", "--sign", "-", app], check=True)
            subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
        smoke_test(exe, version)
        dest = OUT / names[0]
        if win:
            shutil.copy2(exe, dest)
        elif mac:
            subprocess.run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", app, dest], check=True)
        else:
            with tarfile.open(dest, "w:gz") as tar:
                tar.add(exe, arcname="BoardDuet")
                tar.add(work / "data/tools/README.md", arcname="tools/README.md")
                for name in USB_SUPPORT["linux"]:
                    tar.add(ROOT / "tools" / TOOL_DIRS["linux"] / name, arcname=name)
                for name in ("LICENSE", "THIRD_PARTY_NOTICES.md", "licenses"):
                    tar.add(data / name, arcname=name)
            if shutil.which("dpkg-deb"):
                build_deb(exe, work / "deb", data, version, OUT / names[1])
        print(f"Built and tested BoardDuet {version}: {dest}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default=VERSION, help="Stable X.Y.Z version embedded in the executable")
    build(parser.parse_args().version)
