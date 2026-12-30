"""Cross-platform regression: ephemeral SSH server, real TLS/HTTP, no USB or user's SSH files."""
import asyncio
import contextlib
import http.client
import json
import os
import secrets
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import asyncssh

from boardduet.agent_link import Link, settings
from boardduet.backend import Backend
from boardduet.core import ROOT, Fault, commands, instance_lock, rock_targets, tool_paths
from boardduet.server import Handler, Listener
from rkctl import reopen
from rkctl_remote import Client, ReplyError
from tests.fakes import PARAMETER, FakeTools
from tests.fixtures import SSHFixture, listener


def request(port, action, code="", host=None, origin=True, params=None):
    address = f"127.0.0.1:{host or port}"
    headers = {"Host": address, "X-RK-UI": "1", "Authorization": "Bearer " + code}
    if origin:
        headers["Origin"] = "http://" + address
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=4)) as c:
        c.request("POST", "/v1", json.dumps(dict(v=1, action=action, params=params or {})), headers)
        return json.loads(c.getresponse().read())


class Workstation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.b = Backend(self.root)
        self.addCleanup(self.b.journal.db.close)

    @unittest.skipIf(os.name == "nt", "POSIX lock")
    def test_posix_lock(self):
        with patch("boardduet.core.Path.home", return_value=self.root), instance_lock():
            with self.assertRaises(Fault), instance_lock():
                self.fail()

    @unittest.skipUnless(sys.platform == "linux", "Linux server")
    def test_silent_lan_listener(self):
        with Listener(self.b, 0, listen="0.0.0.0") as srv:
            self.assertEqual(srv.server_address[0], "0.0.0.0")
            threading.Thread(target=srv.serve_forever, args=(.05,), daemon=True).start()
            try:
                port = srv.server_port
                # Exercise the non-admin address without requiring a physical NIC.
                host = "127.0.0.2"
                origin = f"https://{host}:{port}"
                local = Client(dict(port=port, token=srv.secret), True)
                self.assertTrue(local.call("doctor")["ok"])
                ctx = ssl.create_default_context(cafile=str(self.root / "server.pem"))
                ctx.check_hostname = False

                def send(method, path, body=None, headers=None, tls=True):
                    conn = (http.client.HTTPSConnection(host, port, context=ctx, timeout=3) if tls
                            else http.client.HTTPConnection(host, port, timeout=3))
                    with contextlib.closing(conn):
                        conn.request(method, path, json.dumps(body) if body else None, headers or {})
                        response = conn.getresponse()
                        return response.status, response.read()

                self.assertEqual(send("GET", "/", tls=False)[0], 302)
                self.assertEqual(send("GET", "/")[0], 200)
                self.assertEqual(send("GET", "/", headers={"Host":"untrusted.invalid"})[0], 403)
                body = dict(v=1, action="doctor")
                headers = {"Origin":origin, "X-RK-UI":"1"}
                self.assertEqual(send("POST", "/v1", body, headers, False)[0], 403)
                self.assertEqual(send("POST", "/v1", body, headers)[0], 403)
                self.assertEqual(send("POST", "/v1", body, {"Authorization":"Bearer "+srv.secret})[0], 403)
                password = secrets.token_urlsafe(18)
                credentials = dict(v=1, password=password, confirm=password, setup=True)
                self.assertEqual(send("POST", "/unlock", credentials, {}, True)[0], 403)
                self.assertEqual(send("POST", "/unlock", credentials, headers, False)[0], 403)
                self.assertTrue(json.loads(send("GET", "/role")[1])["setup"])
                for invalid in (dict(v=1, password=password), dict(v=1, passcode=password),
                                dict(v=1, setup=True, password=password), dict(credentials, confirm="mismatch"),
                                dict(credentials, password="short", confirm="short")):
                    self.assertFalse(json.loads(send("POST", "/unlock", invalid, headers)[1])["ok"])
                status, raw = send("POST", "/unlock", credentials, headers)
                self.assertEqual(status, 200)
                self.assertFalse(json.loads(send("GET", "/role")[1])["setup"])
                self.assertFalse(json.loads(send("POST", "/unlock", credentials, headers)[1])["ok"])
                headers["Authorization"] = "Bearer " + json.loads(raw)["result"]
                self.assertTrue(json.loads(send("POST", "/v1", body, headers)[1])["ok"])
                headers["Origin"] = "https://untrusted.invalid"
                self.assertEqual(send("POST", "/v1", body, headers)[0], 403)
            finally:
                srv.shutdown()

    def test_password_hash_only_and_session_expiry(self):
        legacy = self.root / "web-code.txt"
        legacy.write_bytes(secrets.token_urlsafe(24).encode()+b"\n")
        password = "  工作台 " + secrets.token_urlsafe(24) + " "
        path = self.root / "web-password.hash"
        with listener(self.b) as srv:
            self.assertFalse(legacy.exists())
            self.assertTrue(srv.auth.setup)
            old = srv.auth.unlock("test", dict(setup=True, password=password, confirm=password))
            self.assertFalse(srv.auth.setup)
            self.assertTrue(srv.auth.valid(old))
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            record = path.read_text()
            self.assertTrue(record.startswith("$argon2id$"))
            self.assertNotIn(password, record)
            self.assertFalse(legacy.exists())
            self.assertNotIn(old, record)
            for _ in range(10):
                with self.assertRaisesRegex(Fault, "不正确"):
                    srv.auth.unlock("test", dict(password=password.strip()))
            with self.assertRaisesRegex(Fault, "稍后"):
                srv.auth.unlock("test", dict(password=password))
            new = srv.auth.unlock("another", dict(password=password))
            self.assertNotEqual(new, old)
            srv.auth.logout(new)
            self.assertFalse(srv.auth.valid(new))
            self.assertTrue(srv.auth.valid(old))
            with patch("boardduet.web_auth.time.monotonic", return_value=float("inf")):
                self.assertFalse(srv.auth.valid(old))
        with listener(self.b) as srv:
            self.assertFalse(srv.auth.setup)
            self.assertFalse(request(srv.server_port, "doctor", old)["ok"])
            session = srv.auth.unlock("test", dict(password=password))
            self.assertTrue(request(srv.server_port, "doctor", session)["ok"])
            self.assertEqual(path.read_text(), record)
        path.write_text("invalid")
        with self.assertRaisesRegex(Fault, "哈希"):
            Listener(self.b, 0)

    def test_concurrent_setup_is_single_use(self):
        from concurrent.futures import ThreadPoolExecutor
        with listener(self.b) as srv:
            def enroll(secret):
                try:
                    srv.auth.unlock("test", dict(setup=True, password=secret, confirm=secret))
                    return True
                except Fault as exc:
                    self.assertEqual(exc.code, "ALREADY_SET")
                    return False

            passwords = [secrets.token_urlsafe(24) for _ in range(2)]
            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(enroll, passwords))
            self.assertEqual(sum(outcomes), 1)
            srv.auth.unlock("test", dict(password=passwords[outcomes.index(True)]))
            with self.assertRaises(Fault):
                srv.auth.unlock("test", dict(password=passwords[outcomes.index(False)]))

    def test_platform_tools(self):
        # Explicit settings work; dropping binaries beside the launcher is not configuration.
        for name in ("adb", "fastboot", "upgrade_tool", "adb.exe", "fastboot.exe", "upgrade_tool.exe", "Android/adb.exe"):
            file = self.root / name
            file.parent.mkdir(exist_ok=True)
            file.touch(mode=0o755)
        with patch("boardduet.core.shutil.which", return_value=None), patch.dict(
                os.environ, {"ANDROID_HOME": str(self.root / "no-sdk")}):
            paths = tool_paths(system="win32", root=self.root)
            self.assertEqual(paths["adb"], self.root / "tools/windows/adb.exe")
            self.assertEqual(paths["fastboot"], self.root / "tools/windows/fastboot.exe")
            self.assertEqual(paths["rockusb"], self.root / "tools/windows/upgrade_tool.exe")
        self.b.configure({"platform_tools": str(self.root)})
        self.assertEqual(self.b.tools["adb"].parent, self.root)
        with self.assertRaises(Fault):
            self.b.configure({"platform_tools": "missing"})

    def test_linux_arch_and_sdk_paths(self):
        sdk = self.root / "Android" / "Sdk" / "platform-tools"
        tool = self.root / "tools" / "linux-x86_64" / "upgrade_tool"
        sdk.mkdir(parents=True)
        tool.parent.mkdir(parents=True)
        for path in (tool, sdk / "adb", sdk / "fastboot"):
            path.touch(mode=0o755)
        with patch.dict(os.environ, {"ANDROID_HOME": str(sdk.parent)}), patch("boardduet.core.shutil.which", return_value=None):
            with patch("boardduet.core.platform.machine", return_value="x86_64"):
                self.assertEqual(tool_paths(system="linux", root=self.root),
                                 {"adb": sdk / "adb", "fastboot": sdk / "fastboot", "rockusb": tool})
            with patch("boardduet.core.platform.machine", return_value="aarch64"):
                with self.assertRaisesRegex(Fault, "x86_64"):
                    tool_paths(system="linux", root=self.root)

    def test_external_rockchip_tools(self):
        folder = self.root / "vendor tools"
        folder.mkdir()
        with self.assertRaisesRegex(Fault, "upgrade_tool"):
            self.b.configure({"rockchip_tools": str(folder)})
        self.assertEqual(self.b.cfg["rockchip_tools"], "")
        name = "upgrade_tool.exe" if os.name == "nt" else "upgrade_tool"
        tool = folder / name
        tool.touch(mode=0o755)
        self.b.configure({"rockchip_tools": str(folder)})
        self.assertEqual(self.b.tools["rockusb"], tool)
        self.assertNotIn("rockchip_tools", self.b.workspace())
        self.assertEqual(self.b.status(remote=True)["tool_paths"], {})
        self.b.configure({"rockchip_tools": ""})
        self.assertNotEqual(self.b.tools["rockusb"], tool)

    def test_windows_sdk_without_bundled_tools(self):
        folder = self.root / "Android/Sdk/platform-tools"
        folder.mkdir(parents=True)
        for name in ("adb.exe", "fastboot.exe"):
            (folder / name).touch(mode=0o755)
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)}, clear=True):
            paths = tool_paths(system="win32", root=self.root)
        self.assertEqual(paths["adb"], folder / "adb.exe")
        self.assertEqual(paths["fastboot"], folder / "fastboot.exe")

    def test_unix_upgrade_tool_format(self):
        targets = rock_targets("List of rockusb connected(1)\n"
                               "DevNo=1 Vid=0x2207,Pid=0x3506,LocationID=14100000 Mode=Loader SerialNo=abc")
        self.assertEqual(targets, ["14100000/abc"])
        for system in ("linux", "darwin"):
            with self.subTest(system=system), patch("boardduet.core.sys.platform", system):
                steps = commands("rockusb", "upgrade_tool", targets[0],
                             {"loader": "loader.bin", "uboot": "u.img", "trust": "t.img"}, True)
            self.assertEqual([args[1:] for _, args in steps],
                         [["ul", "loader.bin", "-noreset"], ["di", "-u", "u.img"],
                          ["di", "-t", "t.img"], ["rd"]])

    @unittest.skipIf(os.name == "nt", "POSIX socket reuse")
    def test_restart_after_http_connection(self):
        with listener(self.b) as server:
            port = server.server_port
            self.assertTrue(Client(dict(port=port, token=server.secret), True).call("doctor")["ok"])
            with self.assertRaises(OSError), Listener(self.b, port):
                self.fail("Two listeners should not share an active port")
        with Listener(self.b, port) as restarted:
            self.assertEqual(restarted.server_port, port)

    def test_stop_sends_reply_before_shutdown(self):
        sent = threading.Event()
        send = Handler.send_content
        stopped = threading.Event()
        observed = []

        def reply(handler, *args, **kwargs):
            send(handler, *args, **kwargs)
            sent.set()

        with listener(self.b) as server:
            shutdown = server.shutdown

            def stop():
                observed.append(sent.is_set())
                stopped.set()
                shutdown()

            with patch.object(Handler, "send_content", reply), patch.object(server, "shutdown", stop):
                client = Client(dict(port=server.server_port, token=server.secret), True)
                self.assertEqual(client.call("service.stop")["result"], {"stopping": True})
                self.assertTrue(stopped.wait(2))
            self.assertEqual(observed, [True])

    def test_usb_download_requires_login_and_allowlist(self):
        with listener(self.b) as server:
            port = server.server_port
            self.assertFalse(request(port, "ui.usb", params={"name": "70-boardduet.rules"})["ok"])
            password = secrets.token_urlsafe(18)
            token = server.auth.unlock("test", dict(password=password, confirm=password, setup=True))
            for name in ("adb", "../../VERSION", "SHA256SUMS"):
                result = request(port, "ui.usb", token, params={"name": name})
                self.assertEqual(result["code"], "BAD_TOOL")

    def test_update_needs_local_manager_and_idle_device(self):
        with listener(self.b) as server, patch("boardduet.updater.prepare") as prepare:
            port = server.server_port
            password = secrets.token_urlsafe(18)
            token = server.auth.unlock("test", dict(password=password, confirm=password, setup=True))
            self.assertFalse(request(port, "ui.upgrade")["ok"])
            with self.assertRaises(ReplyError) as exc:
                Client(dict(port=port, token=server.secret), True).call("ui.upgrade")
            self.assertEqual(exc.exception.response["code"], "DENIED")
            self.b.active = "flash"
            self.assertEqual(request(port, "ui.upgrade", token)["code"], "DEVICE_BUSY")
            self.b.active = None
            self.b.term.owner = "test"
            self.b.term.until = time.monotonic() + 30
            self.assertEqual(request(port, "ui.upgrade", token)["code"], "DEVICE_BUSY")
            prepare.assert_not_called()
            self.b.term.owner = ""
            def start_flash(*args):
                self.b.active = "just-started"
                folder = self.root / "staging"
                folder.mkdir()
                return folder
            prepare.side_effect = start_flash
            self.assertEqual(request(port, "ui.upgrade", token)["code"], "DEVICE_BUSY")
            self.assertFalse(self.b.stopping)
            self.assertFalse((self.root / "staging").exists())
            self.b.active = None

    def test_update_check_needs_a_management_session(self):
        with listener(self.b) as server, patch("boardduet.server.check_update", return_value={"newer": False}) as check:
            self.assertFalse(request(server.server_port, "ui.update")["ok"])
            check.assert_not_called()
            password = secrets.token_urlsafe(18)
            token = server.auth.unlock("test", dict(password=password, confirm=password, setup=True))
            result = request(server.server_port, "ui.update", token)
            self.assertEqual(result["result"], {"newer": False})
            check.assert_called_once_with()

    def test_launcher_cannot_bypass_password(self):
        with listener(self.b) as server:
            port = server.server_port
            self.assertFalse(request(port, "doctor")["ok"])
            self.assertFalse(request(port, "doctor", server.secret)["ok"])
            info = dict(port=port, token=server.secret, private_ui=True)
            (self.root / "local.json").write_text(json.dumps(info))
            self.assertEqual(server.launch_url(), f"http://127.0.0.1:{port}/")
            with patch.dict(os.environ, BROWSER="test"), patch("rkctl.webbrowser.open") as browser:
                self.assertTrue(reopen(self.root))
                browser.assert_called_once_with(server.launch_url())
            self.assertTrue(server.auth.setup)
            password = secrets.token_urlsafe(20)
            credentials = dict(password=password, confirm=password, setup=True)
            session = server.auth.unlock("test", credentials)
            self.assertTrue(request(port, "doctor", session)["ok"])
            self.assertTrue(request(port, "ui.logout", session)["ok"])
            self.assertFalse(request(port, "doctor", session)["ok"])
            self.assertFalse(request(port, "doctor", server.secret)["ok"])
            with self.assertRaisesRegex(Fault, "已经设置"):
                server.auth.unlock("test", credentials)

    @unittest.skipUnless(sys.platform == "linux", "Linux PTY")
    def test_native_serial(self):
        import select
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        port = {"port": os.ttyname(slave), "hwid": "fixture"}
        with patch("boardduet.serial_port.ports", return_value=[port]):
            self.b.configure({"port": port["port"]})
            self.b.term.open(self.b.cfg)
            self.addCleanup(self.b.term.close)
            params = {"board": self.b.cfg["board"], "text": "test"}
            cursor = self.b.dispatch("serial.send", params)["cursor"]
            self.assertTrue(select.select([master], [], [], 2)[0])
            self.assertEqual(os.read(master, 32), b"test\r")
            os.write(master, b"native serial OK\n")
            self.assertIn("native serial", self.b.term.expect(cursor, "OK", 2)["text"])

    def test_linux_permissions(self):
        with patch("boardduet.backend.sys.platform", "linux"):
            self.b.run = lambda *a, **kw: "?????????? no permissions (missing udev rules)"
            with self.assertRaisesRegex(Fault, "udev"):
                self.b.enumerate("adb")

    def test_local_folder_browser(self):
        (self.root / "sdk 目录").mkdir()
        (self.root / "sdk 目录" / "child").mkdir()
        (self.root / "parameter.txt").write_text(PARAMETER)
        (self.root / "boot.img").write_bytes(b"boot")
        with patch("boardduet.firmware.Path.home", return_value=self.root):
            data = self.b.dispatch("flash.browse", {})
        self.assertEqual(data["path"], str(self.root))
        self.assertEqual(data["parameter"], "parameter.txt")
        self.assertIn("sdk 目录", data["folders"])
        self.assertFalse({"boot.img", "parameter.txt", "child"}.intersection(data["folders"]))
        self.assertEqual(data["trail"][-2]["path"], str(self.root.parent))
        with self.assertRaises(Fault):
            self.b.dispatch("flash.browse", {"folder": str(self.root)}, peer="shared")
        for folder in ("relative", str(self.root / "boot.img"), str(self.root / "missing")):
            with self.assertRaises(Fault):
                self.b.dispatch("flash.browse", dict(folder=folder))

    def test_guest_privileges(self):
        with listener(self.b, 18765) as s:
            s.secret = secrets.token_urlsafe(24)
            def call(action, **kw):
                return request(s.server_port, action, s.secret, host=18765, **kw)
            self.assertFalse(request(s.server_port, "doctor", host=18765)["ok"])
            self.assertFalse(call("doctor", origin=False)["ok"])
            self.assertFalse(request(s.server_port, "doctor", s.secret, host=8765)["ok"])
            self.assertTrue(call("doctor")["ok"])
            self.assertNotIn("source", call("workspace.info")["result"])
            for action in ("service.stop", "ui.update", "ui.upgrade", "link.status", "link.code", "link.revoke",
                           "link.client_update", "link.client_check",
                           "program.request", "program.list", "program.approve", "program.revoke", "program.open",
                           "config.get", "config.set", "serial.takeover", "adb.shell"):
                self.assertFalse(call(action, params={"board": self.b.cfg["board"]})["ok"], action)

    def test_grant_revocation_releases_input(self):
        self.b.configure(dict(agent_control=True, minutes=1440))
        self.b.term.device = object()
        self.b.term.acquire("Agent/old")
        key = self.b.dispatch("artifact.browser", {"board": "escreen-191", "size": 3}, True, "old")["upload"]
        self.b.configure(dict(agent_control=False, minutes=0))
        self.assertNotIn(key, self.b.storage.uploads)
        self.assertFalse(self.b.term.state()["owner"])
        self.b.term.device = None

    def test_validate(self):
        for p in (dict(host="-R"), dict(host="server && exit"), dict(host="a", port=-1),
                  dict(host="user@host", web=18766)):
            with self.assertRaises(Fault):
                settings(p)

    def test_browser_chunks(self):
        def call(op, session="local", **kwargs):
            return self.b.dispatch("artifact." + op, dict(board=self.b.cfg["board"], **kwargs), session=session)
        key = call("browser", size=3)["upload"]
        with self.assertRaises(Fault):
            call("chunk", "other", upload=key, offset=0, data="YWJj")
        call("chunk", upload=key, offset=0, data="YWJj")
        info = call("finish", upload=key)
        self.assertEqual(self.b.storage.file(info["artifact_id"]).read_bytes(), b"abc")
        key = call("browser", size=1)["upload"]
        call("abort", upload=key)
        self.assertFalse(list(self.b.storage.root.glob("*.part")))


class DeviceStations(SSHFixture):
    async def test_two_directions_and_isolation(self):
        server, client = self.start_server()
        self.link.dispatch("station.connect", dict(self.cfg, share=True))
        await self.wait("online")
        self.assertEqual(self.ops, ["ports", "join"])
        self.assertFalse(self.link.file.with_name("paired.json").exists())
        self.assertFalse((self.home / ".local/bin/rkctl-remote").exists())
        station = self.link.status()["devices"][0]["id"]
        reverse = server.stations.status()["devices"][0]["id"]

        async def run(action, **p):
            return await asyncio.to_thread(self.link.route, station, action, dict(board="linux", **p), "test")

        cfg = await run("config.get")
        self.assertEqual(cfg["board"], "linux")
        self.assertIn("workstation", (await run("flash.browse", folder=str(self.home)))["folders"])
        self.assertNotIn("rockchip_tools", cfg)
        with self.assertRaises(Fault) as denied:
            await run("config.set", rockchip_tools=str(self.home))
        self.assertEqual(denied.exception.code, "DENIED")
        self.assertEqual((await run("adb.shell", args=["uname", "-r"]))["text"], "6.1.test\n")
        self.assertEqual((await run("devices.list"))["fastboot"][0]["id"], "FB1")
        other = await asyncio.to_thread(server.stations.route, reverse, "config.get", {}, "test")
        self.assertEqual(other["board"], "escreen-191")
        self.assertEqual(other["source"], self.server_board.cfg["source"])
        self.assertNotIn("agent_control", other)
        for action in ("service.stop", "station.attach", "link.revoke", "serial.takeover", "config.set"):
            with self.assertRaises(Fault, msg=action):
                await run(action, agent_control=True)
        self.server_board.journal.add("serial", "server output")
        data = await run("peer.live", after=0)
        self.assertIn("server output", [e["text"] for e in data["events"]])
        self.assertFalse(self.b.journal.read(kind="serial")["events"])
        self.ssh.conn.abort()
        await self.wait("retrying")
        with self.assertRaisesRegex(Fault, "离线"):
            await run("doctor")
        await self.wait("online")
        self.assertEqual((await run("doctor"))["board"], "linux")
        self.link.dispatch("station.disconnect", {})
        await self.wait("idle")
        self.assertFalse(self.link.status()["devices"])
        self.assertFalse(server.stations.status()["devices"])

    async def test_shared_board_uses_linux_images(self):
        server, _ = self.start_server()
        self.b.run = FakeTools()
        self.b.cfg.update(rockusb="123", source="not-an-available-folder")
        self.server_board.cfg["source"] = str(self.home)
        (self.home / "parameter.txt").write_text(PARAMETER)
        image = self.home / "boot.img"
        image.write_bytes(b"linux-build"*60000)
        self.link.dispatch("station.connect", dict(self.cfg, share=True))
        await self.wait("online")
        target = server.stations.status()["devices"][0]["id"]

        async def run(action, **params):
            return await asyncio.to_thread(server.stations.route, target, action,
                                           dict(board="escreen-191", **params), "qa")

        layout = await run("flash.scan", mode="rockusb")
        self.assertEqual((await run("flash.browse", folder=str(self.home)))["parameter"], "parameter.txt")
        plan = await run("flash.plan", mode="rockusb", parts=["boot"],
                         parameter_sha256=layout["parameter"]["sha256"])
        self.assertFalse(self.b.run.writes)
        await run("flash.run", plan=plan["plan_id"], confirm=plan["plan_id"], request_id="test")
        await asyncio.to_thread(self.b.run.started.wait, 2)
        self.assertEqual(Path(self.b.run.writes[0][-1]).read_bytes(), image.read_bytes())
        self.assertFalse(self.server_board.run.writes)
        self.assertEqual(self.b.cfg["source"], "not-an-available-folder")
        while self.b.active:
            await asyncio.sleep(.01)
        risk = await run("flash.plan", mode="rockusb", parts=["userdata"],
                         images={"userdata": plan["images"]["boot"]["artifact_id"]})
        with self.assertRaisesRegex(Fault, "本机"):
            await run("flash.run", plan=risk["plan_id"], confirm=risk["plan_id"], request_id="danger")
        self.assertEqual(self.b.status()["pending"][0]["requested_id"], "danger")
        self.assertEqual(len(self.b.run.writes), 1)

    async def test_disconnect_drops_shared_input_and_incomplete_upload(self):
        server, client = self.start_server()
        self.link.dispatch("station.connect", dict(self.cfg, share=True))
        await self.wait("online")
        target = server.stations.status()["devices"][0]["id"]
        self.b.term.device = object()
        await asyncio.to_thread(server.stations.route, target, "serial.claim", {"board":"escreen-191"}, "tab")
        await asyncio.to_thread(server.stations.route, target, "artifact.browser", {"board":"escreen-191","size":2}, "tab")
        self.assertTrue(self.b.term.state()["owner"].startswith("远程/"))
        self.assertTrue(self.b.storage.uploads)
        self.link.dispatch("station.disconnect", {})
        self.assertFalse(self.b.term.state()["owner"])
        self.assertFalse(self.b.storage.uploads)
        self.b.term.device = None
        await self.wait("idle")

    async def test_no_implicit_sharing(self):
        server, client = self.start_server()
        self.link.dispatch("station.connect", self.cfg)
        await self.wait("online")
        self.assertEqual(self.ops, ["join"])
        self.assertFalse(server.stations.status()["devices"])
        self.assertEqual(len(self.link.status()["devices"]), 1)
        self.assertNotIn(self.ssh.password, self.link.file.read_text())
        self.assertFalse(self.b.stopping)

    async def test_missing_server_does_not_install(self):
        with listener(self.b) as client:
            self.link = client.stations
            self.link.dispatch("station.connect", self.cfg)
            await self.wait("error")
            self.assertIn("Linux", self.link.message)
            self.assertEqual(self.ops, ["join"])


class Connection(SSHFixture):
    async def test_update_only_cli_preserves_pairing_and_grants(self):
        program = await self.connect_legacy_client()
        self.b.configure(dict(agent_control=True, agent_parts=["boot"], minutes=1440))
        profile = self.home / ".config/rkctl/client.json"
        saved = {p: (p.stat().st_ino, p.read_bytes()) for p in
                 (profile, self.link.paired, self.link.file, self.b.file)}
        guest_code = self.link.dispatch("link.code", {})["code"]
        client = Client(json.loads(profile.read_text()), board=self.b.cfg["board"])
        old = self.link.status()["client"]
        self.assertFalse(old["notify"])
        self.assertTrue(old["can_update"])
        with self.assertRaises(ReplyError):
            await asyncio.to_thread(client.call, "link.client_update", confirm=old["check_id"])
        with self.assertRaises(Fault):
            self.link.manage_client(True, {})
        refreshed = (await asyncio.to_thread(self.link.manage_client, False, {}))["client"]
        with self.assertRaises(Fault):
            self.link.manage_client(True, dict(confirm=old["check_id"]))
        status = await asyncio.to_thread(self.link.manage_client, True, dict(confirm=refreshed["check_id"]))
        self.assertTrue(status["client"]["current"] and status["client"]["notify"])
        self.assertFalse(status["client"]["can_update"])
        self.assertEqual(program.read_bytes(), (ROOT / "rkctl_remote.py").read_bytes())
        self.assertEqual(program.stat().st_mode & 0o777, 0o700)
        self.assertEqual(saved, {p: (p.stat().st_ino, p.read_bytes()) for p in saved})
        self.assertEqual(guest_code, self.link.dispatch("link.code", {})["code"])
        self.assertEqual(self.ops.count("create"), 1)
        self.assertEqual(self.ops.count("install"), 0)
        self.assertTrue((await asyncio.to_thread(client.call, "notify", text="测试"))["ok"])

    async def test_client_update_refuses_changes_and_failing_candidate(self):
        program = await self.connect_legacy_client()
        original = program.read_bytes()
        confirm = self.link.status()["client"]["check_id"]
        program.write_bytes(original + b"\n# local edit\n")
        with self.assertRaises(Fault) as error:
            await asyncio.to_thread(self.link.manage_client, True, dict(confirm=confirm))
        self.assertEqual(error.exception.code, "CLIENT_CHANGED")
        self.assertTrue(program.read_bytes().endswith(b"# local edit\n"))
        program.write_bytes(original)
        checked = (await asyncio.to_thread(self.link.manage_client, False, {}))["client"]
        with patch("boardduet.agent_link.client_program", return_value=b"raise SystemExit(1)\n"), self.assertRaises(Fault):
            await asyncio.to_thread(self.link.manage_client, True, dict(confirm=checked["check_id"]))
        self.assertEqual(list(program.parent.iterdir()), [program])
        self.assertEqual(program.read_bytes(), original)
        self.assertFalse(self.link.status()["client_busy"])
        original_path = program.with_name("private-script")
        program.rename(original_path)
        program.symlink_to(original_path)
        checked = (await asyncio.to_thread(self.link.manage_client, False, {}))["client"]
        self.assertFalse(checked["can_update"])
        with self.assertRaises(Fault):
            self.link.manage_client(True, dict(confirm=checked["check_id"]))
        self.assertEqual(original_path.read_bytes(), original)

    async def test_pair_reconnect_revoke(self):
        self.b.configure(dict(agent_control=True, minutes=1440))
        self.link.dispatch("link.pair", self.cfg)
        await self.wait("online")
        self.assertFalse(self.b.status()["control"])
        self.assertNotIn(self.ssh.password, self.link.file.read_text() + json.dumps(self.link.status()))
        code = self.link.dispatch("link.code", {})["code"]
        self.assertTrue((await asyncio.to_thread(request, self.cfg["web"], "doctor", code))["ok"])
        client = Client(json.loads((self.home / ".config/rkctl/client.json").read_text()))
        self.assertTrue((await asyncio.to_thread(client.call, "doctor"))["ok"])
        self.ssh.conn.abort()
        await self.wait("retrying")
        await self.wait("online")
        self.assertEqual(self.ops, ["check", "ports", "create", "verify", "ports", "verify"])
        self.link.dispatch("link.disconnect", {})
        await self.wait("idle")
        self.assertTrue(self.link.paired.exists())
        self.link.dispatch("link.connect", self.cfg)
        await self.wait("online")
        self.assertFalse((await asyncio.to_thread(request, self.cfg["web"], "doctor", code))["ok"])
        self.link.dispatch("link.revoke", {})
        await self.wait("idle")
        self.assertFalse(self.link.paired.exists() or self.link.file.exists())

    async def test_key_only_restart_restores_tunnel(self):
        key = asyncssh.generate_private_key("ssh-ed25519")
        self.keys = [key]
        self.ssh.accepted_key = key.convert_to_public()
        self.link.dispatch("link.pair", dict(self.cfg, password="", auto=True))
        await self.wait("online")
        await asyncio.to_thread(self.link.close)
        self.link = Link(self.b)
        self.addAsyncCleanup(asyncio.to_thread, self.link.close)
        self.link.restore()
        await self.wait("online")
        self.assertEqual(self.ops.count("create"), 1)
        self.assertEqual(self.ops.count("verify"), 2)

    async def test_old_pair_and_manual_disconnect(self):
        self.link.dispatch("link.pair", dict(self.cfg, auto=True))
        await self.wait("online")
        await asyncio.to_thread(self.link.close)
        restored = Link(self.b)
        self.assertTrue(restored.saved["auto"])
        self.link.file.unlink()
        self.link = Link(self.b)
        self.addAsyncCleanup(asyncio.to_thread, self.link.close)
        self.link.dispatch("link.pair", dict(self.cfg, existing=True))
        await self.wait("online")
        self.assertEqual(self.ops.count("create"), 1)
        self.link.dispatch("link.disconnect", {})
        await self.wait("idle")
        self.assertFalse(Link(self.b).saved["auto"])

    async def test_failed_replace_does_not_revoke(self):
        self.link.dispatch("link.pair", self.cfg)
        await self.wait("online")
        self.link.dispatch("link.disconnect", {})
        await self.wait("idle")
        original = self.link.paired.read_bytes()
        self.link.dispatch("link.pair", dict(self.cfg, replace=True, password=self.ssh.password + "-invalid"))
        await self.wait("error")
        self.assertEqual(self.link.paired.read_bytes(), original)
        self.assertEqual(self.ops.count("install"), 0)

    async def test_occupied_agent_port_leaves_profiles_untouched(self):
        with socket.socket() as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen()
            port = occupied.getsockname()[1]
            self.link.dispatch("link.pair", dict(self.cfg, rpc=port))
            await self.wait("error")
            self.assertIn(str(port), self.link.message)
            self.assertFalse(self.link.paired.exists() or (self.home / ".config/rkctl/client.json").exists())
            self.assertEqual(self.ops, ["check"])

    async def test_wrong_key_and_existing_install(self):
        key = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
        self.link.dispatch("link.pair", dict(self.cfg, key=key))
        await self.wait("error")
        self.assertIn("指纹", self.link.message)
        path = self.home / ".config/rkctl/client.json"
        path.parent.mkdir(parents=True)
        path.write_text("keep")
        self.link.dispatch("link.pair", self.cfg)
        await self.wait("error")
        self.assertEqual(path.read_text(), "keep")
        self.assertFalse(self.link.paired.exists())
        self.assertEqual(self.ops, ["check"])
