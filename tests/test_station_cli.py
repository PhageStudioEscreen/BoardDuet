"""Station selection is a trusted, read-only CLI feature, not an Agent grant."""
import asyncio
import http.client
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from boardduet.backend import Backend
from boardduet.core import ROOT, Fault, atomic_json
from rkctl_remote import Client
from tests.fakes import FakeTools
from tests.fixtures import SSHFixture, listener


def cli(state, *args, remote=False, board=None, expected=0):
    env = dict(os.environ, RKCTL_HOME=str(state), RKCTL_PROFILE=str(state / "missing.json"),
               RK_SESSION="station-test", PYTHONIOENCODING="utf-8")
    env.pop("RK_BOARD", None)
    if board is not None:
        env["RK_BOARD"] = board
    script = "rkctl_remote.py" if remote else "rkctl.py"
    result = subprocess.run([sys.executable, ROOT / script, "--json", *args], env=env,
                            capture_output=True, timeout=15)
    if result.returncode != expected:
        raise AssertionError((args, result.returncode, result.stderr, result.stdout))
    return json.loads(result.stdout)


class StationInput(unittest.TestCase):
    def test_rejects_bad_selectors_and_side_effects_before_opening_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            for args in [
                ["--station", "", "--board", "board", "doctor"],
                ["--station", "local", "doctor"],
                ["--station", "local", "--board", "a", "--board", "b", "doctor"],
                ["--station", "a", "--station", "b", "--board", "board", "devices", "list"],
                ["station", "disconnect"], ["station", "list", "accidental-arg"],
                ["--station", "local", "--board", "board", "station", "list"],
                ["--station", "remote", "--board", "board", "adb", "push", "missing", "/tmp/file"],
                ["--station", "remote", "--board", "board", "adb", "shell", "--", "uname"],
                ["--station", "remote", "--board", "board", "flash", "plan", "--image", "boot=missing"],
                ["--station", "remote", "--board", "board", "serial", "send", "data"],
                ["--station", "remote", "--board", "board", "devices", "bind_adb"],
            ]:
                with self.subTest(args=args):
                    self.assertEqual(cli(state, *args, expected=2)["code"], "BAD_INPUT")
            for args in (["--station", "local", "doctor"], ["station", "list"]):
                self.assertEqual(cli(state, *args, remote=True, expected=2)["code"], "BAD_INPUT")
            self.assertEqual(cli(state, "doctor", remote=True, expected=2)["code"], "NO_PROFILE")
            self.assertEqual(list(state.iterdir()), [])

    def test_single_file_client_does_not_route_a_paired_call(self):
        remote = Client({"pin": "x", "v": 1}, board="fixture")
        with self.assertRaises(ValueError):
            remote.call("doctor", station="local")
        with self.assertRaises(ValueError):
            Client({}, local=True, board="fixture").call("adb.shell", station="test")

    def test_explicit_local_and_unscoped_compatibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            b = Backend(state, FakeTools())
            try:
                b.cfg.update(board="test", source="PRIVATE_FOLDER", boot_text="PRIVATE_BOOT")
                with listener(b) as host, patch("boardduet.serial_port.ports", return_value=[]):
                    atomic_json(state / "local.json", dict(port=host.server_port, token=host.secret))
                    self.assertEqual(cli(state, "doctor")["result"]["board"], "test")
                    rows = cli(state, "station", "list")["result"]["stations"]
                    self.assertEqual(rows, [dict(id="local", kind="local", name=host.stations.host, board="test")])
                    check = cli(state, "doctor", "--station", "local", board="test")
                    self.assertEqual(check["result"]["station"], rows[0])
                    self.assertNotIn("PRIVATE_", str(check))
                    self.assertNotIn(host.secret, str(check))
                    self.assertNotIn("tool_paths", check["result"])
                    result = cli(state, "devices", "list", "--station=local", "--board=test")["result"]
                    self.assertEqual(result["adb"][0]["id"], "ADB1")
                    self.assertNotIn("workspace", b.devices)
                    self.assertNotIn("operator", b.devices)
                    with patch.object(b, "enumerate", side_effect=Fault("TOOL_FAILED", "PRIVATE_PATH")):
                        inventory = cli(state, "--board", "test", "--station", "local", "devices", "list")
                    self.assertEqual(inventory["result"]["adb_code"], "TOOL_FAILED")
                    self.assertNotIn("PRIVATE_PATH", str(inventory))
                    bad = cli(state, "--station", "local", "--board", "wrong", "doctor", expected=2)
                    self.assertEqual(bad["code"], "WRONG_BOARD")
                    with patch.object(b, "discover") as scan, self.assertRaises(Fault) as exc:
                        b.dispatch("devices.list", dict(board="wrong", verify_board=True))
                    self.assertEqual(exc.exception.code, "WRONG_BOARD")
                    scan.assert_not_called()
            finally:
                b.journal.db.close()


class StationRoutes(SSHFixture):
    async def connect_stations(self):
        self.server, self.desktop = self.start_server()
        # Both aliases and display names intentionally collide.
        self.b.run = FakeTools()
        self.b.run.adb = "USB-DESKTOP device"
        self.b.cfg.update(adb="USB-DESKTOP", boot_text="PRIVATE_BOOT")
        self.server_board.cfg.update(board=self.b.cfg["board"])
        self.link.host = self.server.stations.host = self.cfg["host"].rpartition("@")[2]
        atomic_json(self.b.state / "local.json", dict(port=self.desktop.server_port, token=self.desktop.secret))
        self.link.dispatch("station.connect", dict(self.cfg, share=True))
        await self.wait("online")
        self.shared = self.server.stations.status()["devices"][0]["id"]
        self.outgoing = self.link.status()["devices"][0]["id"]

    async def test_both_directions_same_alias_and_no_fallback(self):
        await self.connect_stations()
        alias = self.b.cfg["board"]
        for host, target, kind, adb in [(self.server, self.shared, "shared", "USB-DESKTOP"),
                                        (self.desktop, self.outgoing, "server", "ADB1")]:
            async def run(*args, expected=0):
                return await asyncio.to_thread(cli, host.backend.state, *args, expected=expected)

            directory = await run("station", "list")
            self.assertEqual(set(directory["result"]), {"stations"})
            self.assertNotIn(self.cfg["host"], str(directory))
            local, other = directory["result"]["stations"]
            self.assertEqual((local["name"], local["board"]), (other["name"], other["board"]))
            self.assertEqual((other["id"], other["kind"]), (target, kind))
            options = ["--station", target, "--board", alias]
            status = await run(*options, "doctor")
            self.assertEqual(status["board"], alias)
            self.assertEqual(status["result"]["station"], other)
            self.assertEqual(status["result"]["workspace"]["adb"], adb)
            self.assertEqual(status["result"]["capabilities"], ["doctor", "devices.list"])
            for key in ("saved", "jobs", "pending", "operator", "link", "tool_paths", "token"):
                self.assertNotIn(key, status["result"])
            self.assertNotIn("PRIVATE_BOOT", str(status))
            with patch("boardduet.serial_port.ports", return_value=[dict(port="COM1", hwid="PRIVATE_SERIAL")]):
                scan = await run(*options, "devices", "list")
            self.assertEqual(scan["result"]["station"], other)
            self.assertEqual(scan["result"]["adb"][0]["id"], adb)
            self.assertEqual(scan["result"]["serial"], [{"port": "COM1"}])
            self.assertNotIn("PRIVATE_SERIAL", str(scan))
            self.assertNotIn(host.secret, str((directory, status, scan)))
            for bad in (local["name"], "shared-" + "0"*64):
                reply = await run("--station", bad, "--board", alias, "doctor", expected=2)
                self.assertEqual(reply["code"], "STATION_OFFLINE")
        self.link.dispatch("station.disconnect", {})
        await self.wait("idle")
        for state, target in [(self.server_board.state, self.shared), (self.b.state, self.outgoing)]:
            err = await asyncio.to_thread(cli, state, "--station", target, "--board", alias, "devices", "list",
                                          expected=2)
            self.assertEqual(err["code"], "STATION_OFFLINE")
        self.assertFalse(self.b.run.writes or self.server_board.run.writes)

    async def test_expired_share_and_same_alias_cannot_resolve_locally(self):
        await self.connect_stations()
        stations = self.server.stations
        with stations.lock:
            for entry in stations.sessions.values():
                entry["until"] = 0
        reply = await asyncio.to_thread(cli, self.server_board.state, "--station", self.shared,
                                        "--board", self.b.cfg["board"], "doctor", expected=2)
        self.assertEqual(reply["code"], "STATION_OFFLINE")
        self.assertNotIn("result", reply)

    async def test_relay_does_not_echo_requested_alias(self):
        await self.connect_stations()

        def read():
            conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
            try:
                conn.request("POST", "/v1", json.dumps(dict(v=1, action="doctor", station=self.shared,
                                                           params={"board": "stale"})),
                             {"Authorization": "Bearer " + self.server.secret})
                return json.loads(conn.getresponse().read())
            finally:
                conn.close()

        answer = await asyncio.to_thread(read)
        self.assertTrue(answer["ok"])
        self.assertEqual(answer["board"], self.b.cfg["board"])
        self.assertEqual(answer["board"], answer["result"]["workspace"]["board"])

    async def test_reject_misdirected_or_replaced_route(self):
        await self.connect_stations()
        args = (self.server_board.state, "--station", self.shared, "--board", self.b.cfg["board"], "devices", "list")
        dispatch = self.b.dispatch

        def missing_peer(action, params, **kwargs):
            return dispatch(action, params)  # A relay answering from its own local backend.

        with patch.object(self.b, "dispatch", side_effect=missing_peer), patch.object(self.b, "discover") as scan:
            reply = await asyncio.to_thread(cli, *args, expected=2)
            self.assertEqual(reply["code"], "UNVERIFIED_STATION")
            scan.assert_not_called()

        def replaced_peer(action, params, **kwargs):
            if action == "devices.list":
                kwargs["peer_tag"] = "replacement"
            return dispatch(action, params, **kwargs)

        with patch.object(self.b, "dispatch", side_effect=replaced_peer), patch("boardduet.serial_port.ports", return_value=[]):
            reply = await asyncio.to_thread(cli, *args, expected=2)
        self.assertEqual(reply["code"], "TARGET_CHANGED")
        self.assertNotIn("result", reply)

    async def test_legacy_peer_and_rebind_during_scan(self):
        await self.connect_stations()
        alias = self.b.cfg["board"]
        args = (self.server_board.state, "--station", self.shared, "--board", alias, "devices", "list")
        dispatch = self.b.dispatch

        def legacy(action, params, **kwargs):
            params.pop("verify_board", None)
            return dispatch(action, params, **kwargs)

        with patch.object(self.b, "dispatch", side_effect=legacy), patch("boardduet.serial_port.ports", return_value=[]):
            self.assertEqual((await asyncio.to_thread(cli, *args))["result"]["workspace"]["adb"], "USB-DESKTOP")
            with patch.object(self.b, "discover") as scan:
                bad = await asyncio.to_thread(cli, self.server_board.state, "--station", self.shared,
                                              "--board", "wrong", "devices", "list", expected=2)
                self.assertEqual(bad["code"], "WRONG_BOARD")
                scan.assert_not_called()

        def rebind(action, params, **kwargs):
            result = legacy(action, params, **kwargs)
            if action == "devices.list":
                self.b.cfg.update(adb="REPLACED")
            return result

        with patch.object(self.b, "dispatch", side_effect=rebind), patch("boardduet.serial_port.ports", return_value=[]):
            reply = await asyncio.to_thread(cli, *args, expected=2)
        self.assertEqual(reply["code"], "TARGET_CHANGED")
        self.assertNotIn("result", reply)
