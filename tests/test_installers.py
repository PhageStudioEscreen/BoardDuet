"""Offline installer tests: no network, host package manager or live user service."""
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from boardduet.core import ROOT

DEB = "BoardDuet-Linux-x86_64.deb"


def release(tag, names=(DEB, "SHA256SUMS"), draft=False, prerelease=False):
    return dict(tag_name=tag, draft=draft, prerelease=prerelease, published_at="2026-12-26", assets=[
        {"name": name, "state": "uploaded"} for name in names])


@unittest.skipUnless(sys.platform == "linux" and platform.machine() == "x86_64" and os.getuid() != 0
                     and Path("/usr/bin/python3").exists(), "Ubuntu installer")
class Installer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.calls = self.home / "calls"
        self.commands = self.home / "bin"
        self.commands.mkdir()
        self.fake("curl", """
while [ "$1" != "-o" ]; do url="$1"; shift; done
echo "$url" >> "$HOME/requests"
case "$url" in
    https://api.github.com/repos/PhageStudioEscreen/BoardDuet/releases*) cp "$HOME/releases" "$2" ;;
    */SHA256SUMS) cp "$HOME/sums" "$2" ;;
    *.deb) printf 'package' > "$2" ;;
    *) exit 1 ;;
esac""")
        self.fake("sudo", 'echo "$*" >> "$HOME/calls"')
        self.fake("systemctl", 'echo "$*" >> "$HOME/systemd"; [ "$2" != is-active ]')
        self.fake("pgrep", "exit 1")
        self.fake("dpkg-deb", """
case "$3" in
    Package) echo boardduet ;;
    Architecture) echo amd64 ;;
    Version) sed -n 's|.*/download/v\\([0-9.]*\\)/.*deb$|\\1|p' "$HOME/requests" | tail -1 ;;
    *) exit 1 ;;
esac""")
        (self.home / "releases").write_text(json.dumps([
            release("v2.0.0", names=(DEB,)), release("v3.0.0", draft=True),
            release("v1.10.0", prerelease=True), release("v1.9.0"),
            release("v5.0.0/other"), release("v4.0.0", names=("SHA256SUMS",)),
        ]))
        digest = hashlib.sha256(b"package").hexdigest()
        (self.home / "sums").write_text(f"{digest}  {DEB}\n")

    def fake(self, name, body):
        path = self.commands / name
        path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
        path.chmod(0o755)

    def install(self, mode="--no-start", *extra):
        return subprocess.run(["bash", "-s", "--", mode, *extra], input=(ROOT / "scripts/install/install.sh").read_text(),
                              env={"PATH": f"{self.commands}:/usr/bin:/bin", "HOME": str(self.home)},
                              text=True, capture_output=True, timeout=15)

    def test_default_stable(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("/download/v1.9.0/" + DEB, (self.home / "requests").read_text())

    def test_no_preview_fallback(self):
        (self.home / "releases").write_text(json.dumps([release("v1.10.0", prerelease=True)]))
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--preview", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_newest_complete_preview(self):
        result = self.install("--no-start", "--preview")
        self.assertIn("unstable", result.stderr)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("/download/v1.10.0/" + DEB, (self.home / "requests").read_text())
        self.assertIn("apt-get install", self.calls.read_text())

    def test_no_install_on_bad_checksum(self):
        (self.home / "sums").write_text("0" * 64 + "  " + DEB + "\n")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256 mismatch", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_user_service_does_not_overwrite_custom_unit(self):
        result = self.install("--server")
        self.assertEqual(result.returncode, 0, result.stderr)
        unit = self.home / ".config/systemd/user/boardduet.service"
        self.assertIn("ExecStart=/usr/bin/boardduet serve\n", unit.read_text())
        self.assertIn("enable --now boardduet.service", (self.home / "systemd").read_text())
        self.calls.unlink()
        unit.write_text("custom")
        self.assertNotEqual(self.install("--server").returncode, 0)
        self.assertEqual(unit.read_text(), "custom")
        self.assertFalse(self.calls.exists())


class PublishedInstallerSmoke(unittest.TestCase):
    def test_only_existing_public_versions_use_their_original_resource_contract(self):
        from scripts.build_native import smoke_routes
        from boardduet.web_assets import WEB_FILES

        for version in ("0.9.0", "0.9.1"):
            role = dict(setup=True, version=version)
            routes = smoke_routes(role, version, published=True)
            self.assertIn("/vendor/xterm.mjs", routes)
            self.assertNotIn("/development.js", routes)
            with self.assertRaises(RuntimeError):
                smoke_routes(role, version, published=False)
            for published in (True, False):
                self.assertIs(smoke_routes(dict(role, github=True), version, published=published), WEB_FILES)

    def test_wrong_version_incomplete_setup_and_missing_login_are_rejected(self):
        from scripts.build_native import smoke_routes

        for role, version in [(dict(setup=True, version="0.9.0"), "0.9.1"),
                              (dict(setup=False, version="0.9.1"), "0.9.1"),
                              (dict(setup=True, version="0.9.2"), "0.9.2"),
                              (dict(setup=True, version="0.9.1", github=False), "0.9.1")]:
            with self.subTest(role=role), self.assertRaises(RuntimeError):
                smoke_routes(role, version, published=True)
