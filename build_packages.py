"""Build double-click distributions from an allowlist + pinned binary wheels."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED, ZipInfo

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "dist" / "release"
COMMON = """
rkcore.py rkbackend.py rkserial.py rkstorage.py rkevents.py rkserver.py rkctl.py
rkctl_remote.py rkpair.py rklink.py rkstations.py rkwebauth.py rkdesktop.py rkupdate.py VERSION requirements.txt
web/app.css web/app.js web/workstation.js web/index.html USER_GUIDE.md AGENT_GUIDE.md
web/vendor/xterm.css web/vendor/xterm.mjs web/vendor/addon-fit.mjs
web/vendor/xterm.LICENSE web/vendor/addon-fit.LICENSE
LICENSE SECURITY.md THIRD_PARTY_NOTICES.md
licenses/pyserial.LICENSE licenses/libffi.LICENSE licenses/OpenSSL.LICENSE
""".split()
WINDOWS = ["rkctl.bat", "BoardDuet.bat", "flash_gui.py", "flash_gui.bat"]
MAC = ["BoardDuet.command", "BoardDuet.sh"]
LINUX = "Linux-x86_64"
DIST_FILES = {"Windows": WINDOWS, "macOS": MAC, LINUX: ["BoardDuet.sh"]}
PLATFORMS = {"Windows": ["win_amd64"], "macOS": ["macosx_11_0_arm64", "macosx_11_0_x86_64"]}
PLATFORMS[LINUX] = ["manylinux_2_17_x86_64"]
PYTHONS = ("311", "312", "313", "314")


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


def debian_package(system, archive):
    """Install the same files under /opt, without maintainer scripts or a root daemon."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "package"
        app = root / "opt/boardduet"
        with ZipFile(archive) as z:
            z.extractall(app)
        for file in app.rglob("*"):
            if file.is_file():
                file.chmod(0o755 if file.name == "BoardDuet.sh" else 0o644)
        docs = root / "usr/share/doc/boardduet"
        docs.mkdir(parents=True)
        (docs / "copyright").write_text((ROOT / "LICENSE").read_text(encoding="utf-8")
                                       + "\nThird-party notices and licenses: /opt/boardduet/THIRD_PARTY_NOTICES.md\n",
                                       encoding="utf-8")
        desktop = root / "usr/share/applications/boardduet.desktop"
        desktop.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / "linux/boardduet.desktop", desktop)
        control = root / "DEBIAN/control"
        control.parent.mkdir()
        control.write_text("""Package: boardduet
Version: 1.0.0
Section: devel
Priority: optional
Architecture: amd64
Maintainer: egahp <egahp@qq.com>
Depends: python3 (>= 3.10), python3 (<< 3.15), xdg-utils, adb, fastboot
Recommends: android-sdk-platform-tools-common, zenity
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


def build(folder):
    OUT.mkdir(parents=True, exist_ok=True)
    packages = []
    for system, extra in DIST_FILES.items():
        archive = OUT / f"BoardDuet-{system}.zip"
        with ZipFile(archive, "w", ZIP_DEFLATED) as z:
            for name in COMMON + extra:
                if name.endswith((".sh", ".command")):
                    executable(z, name, (ROOT / name).read_bytes())
                else:
                    z.write(ROOT / name, name)
            dependencies(z, folder, system)
        packages.append(archive)
        if system == LINUX and shutil.which("dpkg-deb"):
            packages.append(debian_package(system, archive))
    with ZipFile(OUT / "rkctl-remote.zip", "w", ZIP_DEFLATED) as z:
        executable(z, "rkctl-remote", (ROOT / "rkctl_remote.py").read_bytes().replace(b"\r\n", b"\n"))
        z.write(ROOT / "AGENT_GUIDE.md", "AGENT_GUIDE.md")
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
