"""PC transport is never a second trusted source or permission to install."""

import base64
import hashlib
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

from boardduet import simple_relay as relay, simple_device as device
from boardduet.core import Fault


class Relay(unittest.TestCase):
    def test_signed_index_transport(self):
        s = Mock()
        s.call.return_value = dict(items=[])
        with patch.object(relay, "get", side_effect=lambda url, n, out: out.write(b"signed index")):
            self.assertEqual(relay.catalog(s)["via"], "pc")
        s.call.assert_called_once_with("relay.index", {"data": base64.b64encode(b"signed index").decode()})

    def test_signed_asset_transport_only(self):
        s = Mock()
        s.probe.return_value = dict(adb="ADB1")
        s.board.tools = {"adb": "adb"}
        blob = b"payload"
        sha = hashlib.sha256(blob).hexdigest()
        asset = dict(
            file="clock.pgsapp",
            url=relay.REPO + "download/v0.9.2/clock.pgsapp",
            bytes=len(blob),
            sha256=sha,
        )

        def push(tool, row, path, cancel):
            self.assertEqual(path.read_bytes(), blob)
            self.assertEqual(row["path"], "/tmp/boardduet/relay-" + sha + ".pgsapp")

        s.board.file_runner.side_effect = push
        selected = dict(source="official", sha256=sha)
        with patch.object(relay, "get", side_effect=lambda url, n, out: out.write(blob)) as download:
            s.call.return_value = [dict(asset, url="https://other.invalid/clock.pgsapp")]
            with self.assertRaises(Fault):
                relay.download(s, selected)
            download.assert_not_called()
            s.call.return_value = [dict(asset, sha256="a" * 64)]
            with self.assertRaises(Fault):
                relay.download(s, selected)
            s.board.file_runner.assert_not_called()
            s.call.return_value = [asset]
            relay.download(s, selected)
            s.call.assert_called_with("relay.cache", dict(selected, asset=sha))
            s.board.file_runner.assert_called_once()

    def test_no_ipv6_or_dns(self):
        def read(path):
            if path == Path("/proc/net/route"):
                return "Iface Destination Flags\nusb0 0000000A 0000 0001"
            if path == Path("/proc/uptime"):
                return "110.0 400"
            raise FileNotFoundError

        with (
            patch.object(Path, "read_text", read),
            patch.object(Path, "exists", return_value=False),
            patch(
                "subprocess.run",
                return_value=SimpleNamespace(
                    stdout=b"[ 109.00] usb 1-1: USB disconnect, device number 9\n" * 3
                ),
            ),
        ):
            s = device.network_state()
            self.assertFalse(s["route"])
            self.assertTrue(s["hub_unstable"])

    def test_clock_does_not_overwrite_ntp(self):
        with patch("time.clock_settime") as setter, patch("time.time", return_value=1800000000):
            with self.assertRaisesRegex(device.Refused, "CHANGED"):
                device.sync_clock(dict(epoch=1799999999))
            setter.assert_not_called()
        with patch("time.clock_settime") as setter, patch("time.time", side_effect=[201, 1800000000]):
            self.assertEqual(device.sync_clock(dict(epoch=1800000000)), {"verified": "clock"})
            setter.assert_called_once()
