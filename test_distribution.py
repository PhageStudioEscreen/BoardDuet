"""Release boundary checks: no network, devices, SDK or native build tools needed."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import build_packages as packages


class Distribution(unittest.TestCase):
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
                    self.assertTrue({"THIRD_PARTY_NOTICES.md", "SECURITY.md", "rkwebauth.py",
                                     "web/vendor/xterm.LICENSE", "web/vendor/addon-fit.LICENSE",
                                     "licenses/pyserial.LICENSE"} <= files)
                    for file in files:
                        self.assertFalse(file.startswith(("Android/", "platform-tools/", ".git/", ".rkctl/")))
                        self.assertNotIn(Path(file).name, {"adb", "fastboot", "upgrade_tool", "web-password.hash"})
                        self.assertNotIn(Path(file).suffix.lower(), {".exe", ".dll", ".cat", ".inf", ".ini", ".pdf",
                                                                    ".json", ".pem", ".key", ".sqlite", ".img", ".log"})

    def test_single_file_client_retains_license(self):
        license_text = (packages.ROOT / "LICENSE").read_text(encoding="utf-8").splitlines()
        client = (packages.ROOT / "rkctl_remote.py").read_text(encoding="utf-8")
        self.assertIn("\n".join("# " + line if line else "#" for line in license_text), client)
