"""Build double-click distributions from an allowlist + pinned binary wheels."""
import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from boardduet.core import ROOT, TOOL_DIRS, USB_SUPPORT
from boardduet.pairing import client_program
from boardduet.updates import VERSION
from boardduet.web_assets import WEB_FILES

OUT = ROOT / "dist" / "release"
COMMON = """
boardduet/simple.py boardduet/simple_relay.py boardduet/simple_device.py boardduet/ota_upkeep.py boardduet/simple_loader.py boardduet/simple_system.py boardduet/simple_offline.py boardduet/simple_files.py boardduet/simple_transport.py
boardduet/__init__.py boardduet/__main__.py boardduet/backend.py boardduet/core.py
boardduet/events.py boardduet/serial_port.py boardduet/storage.py boardduet/server.py boardduet/loader.py
boardduet/programs.py boardduet/program_memory.py boardduet/program_bridge.py boardduet/pgs.py boardduet/adb_files.py boardduet/transfers.py
boardduet/screen.py boardduet/drm_reader.py boardduet/deployment.py boardduet/access.py
boardduet/dev_releases.py boardduet/dev_library.py boardduet/dev_pull.py boardduet/maintenance.py boardduet/repo_host.py boardduet/dev_sdk.py boardduet/sdk_host.py boardduet/dev_tools.py boardduet/dev_container.py boardduet/dev_volume.py boardduet/dev_sources.py boardduet/dev_download.py boardduet/dev_tasks.py boardduet/dev_stream.py boardduet/contribute.py
boardduet/windows_host.py boardduet/connectivity.py boardduet/development.py boardduet/dev_host.py boardduet/editor.py boardduet/ssh_identity.py boardduet/registration.py
boardduet/direct.py boardduet/ssh_session.py boardduet/query_store.py boardduet/github_api.py boardduet/github_login.py boardduet/signing.py boardduet/developer_identity.py boardduet/identity_files.py boardduet/workspace.py boardduet/device_apps.py boardduet/official_apps.py boardduet/publisher.py boardduet/publish_host.py
boardduet/mirror.py boardduet/mirror_device.py boardduet/simulator.py boardduet/sim_session.py
boardduet/agent_link.py boardduet/pairing.py boardduet/stations.py boardduet/web_assets.py boardduet/web_auth.py
boardduet/updates.py boardduet/updater.py boardduet/adb_console.py boardduet/firmware.py boardduet/backups.py boardduet/firmware_settings.py boardduet/firmware_device.py boardduet/notices.py VERSION
rkctl.py rkctl_remote.py requirements.txt
docs/user-guide.md docs/agent-guide.md
web/vendor/xterm.LICENSE web/vendor/addon-fit.LICENSE web/vendor/novnc.LICENSE
LICENSE SECURITY.md THIRD_PARTY_NOTICES.md tools/README.md
licenses/pyserial.LICENSE licenses/libffi.LICENSE licenses/OpenSSL.LICENSE
""".split() + ["web/" + (url[1:] or "index.html") for url in WEB_FILES]
COMMON.append("boardduet/escreen-ota.pub")
WINDOWS = ["rkctl.bat", "BoardDuet.bat"]
MAC = ["BoardDuet.command", "BoardDuet.sh"]
LINUX = "Linux-x86_64"
DIST_FILES = {"Windows": WINDOWS, "macOS": MAC, LINUX: ["BoardDuet.sh"]}
SYSTEMS = {"Windows": "win32", "macOS": "darwin", LINUX: "linux"}
PLATFORMS = {"Windows": ["win_amd64"], "macOS": ["macosx_11_0_arm64", "macosx_11_0_x86_64"]}
PLATFORMS[LINUX] = ["manylinux_2_17_x86_64"]
PYTHONS = ("311", "312", "313", "314")


def tool_files(system):
    """Check the pinned inputs before packaging. Never include an entire SDK directory."""
    folder = Path("tools") / TOOL_DIRS[system]
    files = ["config.ini", "platform-tools.NOTICE.txt", *USB_SUPPORT.get(system, ())]
    if system == "win32":
        files += ["adb.exe", "fastboot.exe", "upgrade_tool.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll"]
    else:
        files += ["adb", "fastboot", "upgrade_tool"]
    manifest = folder / "SHA256SUMS"
    pinned = (ROOT / manifest).read_text("ascii").splitlines()
    actual = [f"{hashlib.sha256((ROOT / folder / name).read_bytes()).hexdigest()}  {name}" for name in files]
    if sorted(actual) != sorted(pinned):
        raise ValueError(f"Bundled tool checksums do not match {manifest}")
    return [manifest.as_posix(), *((folder / name).as_posix() for name in files)]


def is_tool_binary(name):
    path = Path(name)
    return path.name in ("adb", "fastboot", "upgrade_tool") or path.suffix in (".exe", ".dll")


def interpreters(system):
    return ("310", *PYTHONS) if system == LINUX else PYTHONS


def download(folder):
    for system, targets in PLATFORMS.items():
        for platform in targets:
            for version in interpreters(system):
                subprocess.run([sys.executable, "-m", "pip", "download", "--disable-pip-version-check",
                                "--only-binary=:all:", "--no-deps", "--platform", platform,
                                "--python-version", version, "-d", str(folder), "-r",
                                str(ROOT / "requirements.txt")], check=True)


def executable(z, name, data):
    entry = ZipInfo(name)
    entry.create_system = 3
    entry.external_attr = 0o100755 << 16
    z.writestr(entry, data, compress_type=ZIP_DEFLATED)


def dependencies(z, folder, system):
    # cryptography uses the stable CPython ABI. Only CFFI needs one module
    # per interpreter, and separate subdirectories for the two Mac CPUs.
    for line in (ROOT / "requirements.txt").read_text().splitlines():
        name, version = line.split("==")
        prefix = name.replace("-", "_") + "-" + version + "-"
        if system == LINUX:
            # Linux includes Ubuntu 22.04's Python 3.10. The cp39 stable ABI
            # wheel covers 3.10–3.14, unlike the cp311 wheel.
            suffix = "*manylinux_2_17_x86_64"
            platforms = [suffix]
        elif system == "macOS":
            suffix = "macosx_*_universal2"
            platforms = ["macosx_*_arm64", "macosx_*_x86_64"]
        else:
            suffix = "win_amd64"
            platforms = [suffix]
        patterns = ["*none-any"]
        if name == "cryptography":
            patterns = [("cp39-abi3-" if system == LINUX else "cp311-abi3-") + suffix]
        if name == "cffi":
            patterns = [f"cp{v}-cp{v}-{target}" for v in interpreters(system) for target in platforms]
        for pattern in patterns:
            files = list(folder.glob(prefix + pattern + ".whl"))
            if len(files) != 1:
                raise ValueError(f"Expected one wheel for {prefix}{pattern}, got {files}")
            with ZipFile(files[0]) as wheel:
                for member in wheel.namelist():
                    path = Path(member)
                    if member.endswith("/") or path.is_absolute() or ".." in path.parts:
                        continue
                    if ".dist-info/" in member and not any(label in member.upper()
                            for label in ("LICENSE", "NOTICE", "COPYRIGHT", "COPYING")):
                        continue
                    dest = member
                    if member.startswith("_cffi_backend") and system == "macOS":
                        arch = "arm64" if "arm64" in pattern else "x86_64"
                        dest = f"native/{arch}/{member}"
                    if dest not in z.NameToInfo:
                        z.writestr(dest, wheel.read(member))


def install_linux_resources(root):
    icon = root / "usr/share/icons/hicolor/scalable/apps/boardduet.svg"
    icon.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "web/boardduet.svg", icon)
    rules = root / "lib/udev/rules.d"
    rules.mkdir(parents=True)
    for name in USB_SUPPORT["linux"]:
        shutil.copyfile(ROOT / "tools" / TOOL_DIRS["linux"] / name, rules / name)
        (rules / name).chmod(0o644)


def debian_package(system, archive):
    """Install the same files under /opt, without maintainer scripts or a root daemon."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "package"
        install_linux_resources(root)
        app = root / "opt/boardduet"
        with ZipFile(archive) as z:
            z.extractall(app)
        for file in app.rglob("*"):
            if file.is_file():
                file.chmod(0o755 if file.name == "BoardDuet.sh" or is_tool_binary(file) else 0o644)
        docs = root / "usr/share/doc/boardduet"
        docs.mkdir(parents=True)
        (docs / "copyright").write_text((ROOT / "LICENSE").read_text(encoding="utf-8")
                                       + "\nThird-party notices and licenses: /opt/boardduet/THIRD_PARTY_NOTICES.md\n",
                                       encoding="utf-8")
        desktop = root / "usr/share/applications/boardduet.desktop"
        desktop.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / "packaging/linux/boardduet.desktop", desktop)
        control = root / "DEBIAN/control"
        control.parent.mkdir()
        control.write_text(f"""Package: boardduet
Version: {VERSION}
Section: devel
Priority: optional
Architecture: amd64
Maintainer: egahp <egahp@qq.com>
Depends: python3 (>= 3.10), python3 (<< 3.15), xdg-utils
Recommends: zenity
Description: BoardDuet device workstation
 Browser-based serial, ADB and firmware workstation with managed SSH forwarding.
""", encoding="utf-8")
        desktop.chmod(0o644)
        control.chmod(0o644)
        for directory in [root, *root.rglob("*")]:
            if directory.is_dir():
                directory.chmod(0o755)
        out = OUT / f"BoardDuet-{system}.deb"
        subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "--build", str(root), str(out)], check=True)
        return out


def package_source(name):
    """Launchers live together in source but stay at the root of the user ZIP."""
    if "/" not in name and name.endswith((".bat", ".sh", ".command")):
        return ROOT / "scripts/launch" / name
    return ROOT / name


def write_package(archive, system, folder):
    with ZipFile(archive, "w", ZIP_DEFLATED) as z:
        for name in COMMON + DIST_FILES[system] + tool_files(SYSTEMS[system]):
            source = package_source(name)
            if name.endswith((".sh", ".command")) or is_tool_binary(name):
                executable(z, name, source.read_bytes())
            else:
                z.write(source, name)
        dependencies(z, folder, system)


def build(folder):
    OUT.mkdir(parents=True, exist_ok=True)
    packages = []
    for system in DIST_FILES:
        archive = OUT / f"BoardDuet-{system}.zip"
        write_package(archive, system, folder)
        packages.append(archive)
        if system == LINUX and shutil.which("dpkg-deb"):
            packages.append(debian_package(system, archive))
    with ZipFile(OUT / "rkctl-remote.zip", "w", ZIP_DEFLATED) as z:
        executable(z, "rkctl-remote", client_program())
        z.write(ROOT / "docs/agent-guide.md", "AGENT_GUIDE.md")
        z.write(ROOT / "integrations/skills/boardduet/SKILL.md", "boardduet/SKILL.md")
        z.write(ROOT / "LICENSE", "LICENSE")
    packages.append(OUT / "rkctl-remote.zip")
    checksums = []
    for package in packages:
        if package.suffix == ".zip":
            with ZipFile(package) as z:
                if z.testzip() is not None:
                    raise ValueError(f"Corrupt archive: {package}")
        checksums.append(f"{hashlib.sha256(package.read_bytes()).hexdigest()}  {package.name}\n")
        print(package.name, package.stat().st_size, "bytes")
    (OUT / "SHA256SUMS").write_bytes("".join(checksums).encode("ascii"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--wheels", type=Path, help="Use an offline wheel directory instead of pip download")
    args = parser.parse_args()
    wheels = args.wheels or ROOT / "dist/wheels"
    if not args.wheels:
        download(wheels)
    build(wheels)
