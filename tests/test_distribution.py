"""Release boundary checks: no network, devices, SDK or native build tools needed."""
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from boardduet.core import ROOT, TOOL_DIRS, tool_paths, windows_adb_cache
from boardduet.web_assets import WEB_FILES
from scripts import build_packages as packages


class Distribution(unittest.TestCase):
    @unittest.skipUnless(sys.platform in ("linux", "darwin"), "POSIX desktop launchers")
    def test_launchers_find_source_and_archive_roots(self):
        # Don't touch the user's running service, open a browser or access devices.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "BoardDuet demo"
            module = root / "boardduet"
            module.mkdir(parents=True)
            (module / "__init__.py").touch()
            (module / "__main__.py").write_text("import os; print(os.getcwd())")
            python = root / ".venv/bin/python3"
            python.parent.mkdir(parents=True)
            python.symlink_to(sys.executable)
            for folder in (root / "scripts/launch", root):
                folder.mkdir(parents=True, exist_ok=True)
                for name in ("BoardDuet.sh", "BoardDuet.command"):
                    with self.subTest(folder=folder, name=name):
                        shutil.copy2(packages.package_source(name), folder / name)
                        result = subprocess.run(["sh", str(folder / name)], cwd=tmp, check=True,
                                                capture_output=True, text=True, timeout=10,
                                                env={"HOME": tmp, "PATH": os.defpath})
                        self.assertEqual(Path(result.stdout.strip()), root.resolve())

    def test_web_assets_are_served_and_shipped(self):
        html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        references = set(re.findall(r'(?:src|href)="(/[^"]+)"', html))
        self.assertTrue(references <= WEB_FILES.keys(), references - WEB_FILES.keys())
        for route in WEB_FILES:
            name = "web/" + (route[1:] or "index.html")
            self.assertIn(name, packages.COMMON)
            self.assertTrue((ROOT / name).is_file())

    def test_package_layout(self):
        self.assertEqual(ROOT, packages.ROOT)
        sources = {p.relative_to(ROOT).as_posix() for p in (ROOT / "boardduet").rglob("*.py")}
        bundled = {name for name in packages.COMMON if name.startswith("boardduet/")}
        self.assertEqual(sources, bundled)
        self.assertTrue({"docs/user-guide.md", "docs/agent-guide.md", "VERSION"} <= set(packages.COMMON))
        for platform, extra in packages.DIST_FILES.items():
            with self.subTest(platform=platform):
                files = packages.COMMON + extra
                self.assertTrue(all(packages.package_source(name).is_file() for name in files))
                self.assertFalse(any(name.startswith(("scripts/", "tests/", "packaging/", "legacy/")) for name in files))

    def test_bundled_tools_and_explicit_overrides(self):
        for system, directory in TOOL_DIRS.items():
            with self.subTest(system=system), patch("boardduet.core.platform.machine", return_value="x86_64"):
                suffix = ".exe" if system == "win32" else ""
                bundled = ROOT / "tools" / directory
                paths = tool_paths(system=system)
                self.assertEqual(paths["adb"], bundled / ("adb" + suffix))
                self.assertEqual(paths["fastboot"], bundled / ("fastboot" + suffix))
                self.assertEqual(paths["rockusb"], bundled / ("upgrade_tool" + suffix))
                custom = ROOT / "alternate"
                explicit = tool_paths(str(custom), system=system, rockchip_tools=str(custom))
                self.assertEqual(explicit["adb"].parent, custom)
                self.assertEqual(explicit["fastboot"].parent, custom)
                self.assertEqual(explicit["rockusb"].parent, custom)

    def test_macos_universal_tools(self):
        # Mach-O fat_header and fat_arch are big-endian. Check both slices
        # even on a Linux builder, before PyInstaller thins them for the app.
        for name in ("adb", "fastboot", "upgrade_tool"):
            with self.subTest(name=name):
                data = (ROOT / "tools/macos" / name).read_bytes()
                self.assertEqual(struct.unpack_from(">II", data), (0xCAFEBABE, 2))
                arches = set()
                for index in range(2):
                    cpu, _, offset, size, _ = struct.unpack_from(">5I", data, 8 + index * 20)
                    arches.add(cpu)
                    self.assertLessEqual(offset + size, len(data))
                    self.assertEqual(struct.unpack_from("<II", data, offset), (0xFEEDFACF, cpu))
                    if name == "upgrade_tool":
                        self.assertIn(b"v2.44", data[offset:offset + size])
                self.assertEqual(arches, {0x01000007, 0x0100000C})  # x86_64, arm64

    def test_frozen_windows_adb_outlives_extraction(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            source = ROOT / "tools/windows"
            adb = windows_adb_cache(source, state)
            self.assertTrue(adb.is_relative_to(state))
            self.assertEqual(adb.read_bytes(), (source / "adb.exe").read_bytes())
            self.assertEqual({p.name for p in adb.parent.iterdir()},
                             {"adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll"})
            dll = adb.with_name("AdbWinApi.dll")
            dll.write_bytes(b"changed")
            with patch("boardduet.core.shutil.copyfile", wraps=shutil.copyfile) as copy:
                self.assertEqual(windows_adb_cache(source, state), adb)
                self.assertEqual(copy.call_count, 1)
            self.assertEqual(dll.read_bytes(), (source / dll.name).read_bytes())

    def test_usb_support_files(self):
        windows = ROOT / "tools/windows"
        with ZipFile(windows / "DriverAssitant_v5.13.zip") as z:
            self.assertIsNone(z.testzip())
            self.assertIn("DriverAssitant_v5.13/DriverInstall.exe", z.namelist())
            self.assertIn("DriverAssitant_v5.13/Driver/x64/win10/rockusb.inf", z.namelist())
        with ZipFile(windows / "usb_driver_r13-windows.zip") as z:
            self.assertIsNone(z.testzip())
            self.assertIn("usb_driver/android_winusb.inf", z.namelist())
        with tempfile.TemporaryDirectory() as folder:
            packages.install_linux_resources(Path(folder))
            rule = Path(folder) / "lib/udev/rules.d/70-boardduet.rules"
            self.assertEqual(rule.read_bytes(), (ROOT / "tools/linux-x86_64/70-boardduet.rules").read_bytes())

    def test_changed_tool_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in packages.tool_files("linux"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes((ROOT / name).read_bytes())
            (root / "tools/linux-x86_64/adb").write_bytes(b"changed")
            with patch.object(packages, "ROOT", root), self.assertRaisesRegex(ValueError, "checksums"):
                packages.tool_files("linux")

    def test_only_application_files_are_bundled(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            with (patch.object(packages, "OUT", output),
                  patch.object(packages, "dependencies"),
                  patch.object(packages.shutil, "which", return_value=None)):
                packages.build(output)
            entries = (output / "SHA256SUMS").read_text().splitlines()
            self.assertEqual(len(entries), 4)
            for entry in entries:
                digest, name = entry.split("  ")
                archive = output / name
                self.assertEqual(digest, hashlib.sha256(archive.read_bytes()).hexdigest())
                with ZipFile(archive) as z:
                    files = set(z.namelist())
                    self.assertEqual(z.read("LICENSE"), (packages.ROOT / "LICENSE").read_bytes())
                    self.assertFalse({"GOAL.md", "DONE.md", "TODO.md"}.intersection(Path(f).name for f in files))
                    self.assertFalse(any(f.startswith(("scripts/", "docs/local/", "legacy/")) for f in files))
                    if name == "rkctl-remote.zip":
                        self.assertEqual(files, {"rkctl-remote", "AGENT_GUIDE.md", "boardduet/SKILL.md", "LICENSE"})
                        continue
                    self.assertTrue({"THIRD_PARTY_NOTICES.md", "SECURITY.md", "boardduet/web_auth.py",
                                     "web/folders.js", "web/collaboration.js", "web/session.js",
                                     "web/guide.js", "web/diagnostics.js", "web/via-usb-hub.png",
                                     "web/home.js", "web/home.css", "web/keyboard.svg",
                                     "web/vendor/xterm.LICENSE", "web/vendor/addon-fit.LICENSE",
                                     "licenses/pyserial.LICENSE"} <= files)
                    platform = name.removeprefix("BoardDuet-").removesuffix(".zip")
                    for launcher in packages.DIST_FILES[platform]:
                        if "/" not in launcher:
                            self.assertEqual(z.read(launcher), (ROOT / "scripts/launch" / launcher).read_bytes())
                    system = packages.SYSTEMS[platform]
                    tools = set(packages.tool_files(system))
                    self.assertEqual({f for f in files if f.startswith("tools/")}, tools | {"tools/README.md"})
                    for tool in tools:
                        self.assertEqual(z.read(tool), (ROOT / tool).read_bytes())
                        if packages.is_tool_binary(tool):
                            self.assertTrue((z.getinfo(tool).external_attr >> 16) & 0o111)
                    self.assertEqual([n for n in files if n.endswith("/Dockerfile")],["environment/Dockerfile"])
                    # The packaged public source manifest is the only JSON resource.
                    # Do not ship workstation state, developer keys or local SDK manifests.
                    manifest = "environment/sources.json"
                    self.assertEqual({f for f in files-tools if f.lower().endswith(".json")}, {manifest})
                    self.assertEqual(z.read(manifest), (ROOT/manifest).read_bytes())
                    for recipe in ("Dockerfile","firmware/compose.yaml",".dockerignore"):
                        source = "environment/"+recipe
                        self.assertEqual(z.read(source),(ROOT/source).read_bytes())
                    public = json.loads(z.read(manifest))
                    self.assertEqual(set(public), {"version", "repository", "branch", "submodules", "image", "sdk"})
                    if public["sdk"] is not None:
                        self.assertLessEqual(set(public["sdk"]), {"target", "version", "url", "sha256", "size"})
                    self.assertNotIn("?", z.read(manifest).decode("utf8"))
                    for file in files - tools - {manifest}:
                        self.assertFalse(file.startswith(("Android/", "platform-tools/", ".git/", ".rkctl/")))
                        self.assertNotIn(Path(file).name, {"adb", "fastboot", "upgrade_tool", "web-password.hash", "web-devices.json"})
                        self.assertNotIn(Path(file).suffix.lower(), {".exe", ".dll", ".cat", ".inf", ".ini", ".pdf",
                                                                    ".json", ".pem", ".key", ".sqlite", ".img", ".log"})

    def test_single_file_client_retains_license(self):
        license_text = (packages.ROOT / "LICENSE").read_text(encoding="utf-8").splitlines()
        client = (packages.ROOT / "rkctl_remote.py").read_text(encoding="utf-8")
        self.assertIn("\n".join("# " + line if line else "#" for line in license_text), client)
