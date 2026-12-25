"""Release boundary checks: no network, devices, SDK or native build tools needed."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from boardduet.core import ROOT, TOOL_DIRS, tool_paths
from scripts import build_packages as packages


class Distribution(unittest.TestCase):
    def test_package_layout(self):
        self.assertEqual(ROOT, packages.ROOT)
        sources = {p.relative_to(ROOT).as_posix() for p in (ROOT / "boardduet").rglob("*.py")}
        bundled = {name for name in packages.COMMON if name.startswith("boardduet/")}
        self.assertEqual(sources, bundled)
        self.assertTrue({"docs/user-guide.md", "docs/agent-guide.md", "VERSION"} <= set(packages.COMMON))
        for platform, extra in packages.DIST_FILES.items():
            with self.subTest(platform=platform):
                files = packages.COMMON + extra
                self.assertTrue(all((ROOT / name).is_file() for name in files))
                self.assertFalse(any(name.startswith(("scripts/", "tests/", "packaging/")) for name in files))
                self.assertEqual("legacy/flash_gui.py" in files, platform == "Windows")

    def test_bundled_tools_and_explicit_overrides(self):
        for system, directory in TOOL_DIRS.items():
            with self.subTest(system=system), patch("boardduet.core.platform.machine", return_value="x86_64"):
                suffix = ".exe" if system == "win32" else ""
                bundled = ROOT / "tools" / directory
                paths = tool_paths(system=system)
                self.assertEqual(paths["fastboot"], bundled / ("fastboot" + suffix))
                self.assertEqual(paths["rockusb"], bundled / ("upgrade_tool" + suffix))
                custom = ROOT / "alternate"
                explicit = tool_paths(str(custom), system=system, rockchip_tools=str(custom))
                self.assertEqual(explicit["fastboot"].parent, custom)
                self.assertEqual(explicit["rockusb"].parent, custom)

    def test_changed_tool_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in packages.tool_files("linux"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes((ROOT / name).read_bytes())
            (root / "tools/linux-x86_64/fastboot").write_bytes(b"changed")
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
                    if name == "rkctl-remote.zip":
                        self.assertEqual(files, {"rkctl-remote", "AGENT_GUIDE.md", "LICENSE"})
                        continue
                    self.assertTrue({"THIRD_PARTY_NOTICES.md", "SECURITY.md", "boardduet/web_auth.py",
                                     "web/vendor/xterm.LICENSE", "web/vendor/addon-fit.LICENSE",
                                     "licenses/pyserial.LICENSE"} <= files)
                    system = packages.SYSTEMS[name.removeprefix("BoardDuet-").removesuffix(".zip")]
                    tools = set(packages.tool_files(system))
                    self.assertEqual({f for f in files if f.startswith("tools/")}, tools | {"tools/README.md"})
                    for tool in tools:
                        self.assertEqual(z.read(tool), (ROOT / tool).read_bytes())
                        if packages.is_tool_binary(tool):
                            self.assertTrue((z.getinfo(tool).external_attr >> 16) & 0o111)
                    for file in files - tools:
                        self.assertFalse(file.startswith(("Android/", "platform-tools/", ".git/", ".rkctl/")))
                        self.assertNotIn(Path(file).name, {"adb", "fastboot", "upgrade_tool", "web-password.hash"})
                        self.assertNotIn(Path(file).suffix.lower(), {".exe", ".dll", ".cat", ".inf", ".ini", ".pdf",
                                                                    ".json", ".pem", ".key", ".sqlite", ".img", ".log"})

    def test_single_file_client_retains_license(self):
        license_text = (packages.ROOT / "LICENSE").read_text(encoding="utf-8").splitlines()
        client = (packages.ROOT / "rkctl_remote.py").read_text(encoding="utf-8")
        self.assertIn("\n".join("# " + line if line else "#" for line in license_text), client)
