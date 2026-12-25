"""Cross-platform regression: ephemeral SSH server, real TLS/HTTP, no USB or user's SSH files."""
import asyncio
import contextlib
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from rkbackend import Backend
from rkcore import Fault, commands, instance_lock, rock_targets, tool_paths
from rklink import Link, settings
from rkpair import COMMAND, INSTALL
from rkserver import Listener
from rkctl import reopen
from rkctl_remote import Client
import asyncssh


@contextlib.contextmanager
def listener(backend, guest=None, listen="127.0.0.1"):
    with Listener(backend, 0, remote=bool(guest), guest=guest, listen=listen) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(2)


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
        with patch("rkcore.Path.home", return_value=self.root), instance_lock():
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
            with patch("rkwebauth.time.monotonic", return_value=float("inf")):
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
        for name in ("adb", "fastboot", "upgrade_tool", "adb.exe", "fastboot.exe", "upgrade_tool.exe", "Android/adb.exe"):
            file = self.root / name
            file.parent.mkdir(exist_ok=True)
            file.touch(mode=0o755)
        for system in ("darwin", "win32", "linux"):
            with patch("rkcore.platform.machine", return_value="x86_64"):
                paths = tool_paths(system=system, root=self.root)
            self.assertTrue(all(p.is_file() and (p.suffix == ".exe") == (system == "win32")
                                for p in paths.values()))
        self.assertEqual(tool_paths(system="win32", root=self.root)["adb"], self.root / "Android/adb.exe")
        self.b.configure({"platform_tools": str(self.root)})
        self.assertEqual(self.b.tools["adb"].parent, self.root)
        with self.assertRaises(Fault):
            self.b.configure({"platform_tools": "missing"})

    def test_linux_arch_and_sdk_paths(self):
        sdk = self.root / "Android" / "Sdk" / "platform-tools"
        tool = self.root / "linux" / "x86_64" / "upgrade_tool"
        sdk.mkdir(parents=True)
        tool.parent.mkdir(parents=True)
        for path in (tool, sdk / "adb", sdk / "fastboot"):
            path.touch(mode=0o755)
        with patch.dict(os.environ, {"ANDROID_HOME": str(sdk.parent)}), patch("rkcore.shutil.which", return_value=None):
            with patch("rkcore.platform.machine", return_value="x86_64"):
                self.assertEqual(tool_paths(system="linux", root=self.root),
                                 {"adb": sdk / "adb", "fastboot": sdk / "fastboot", "rockusb": tool})
            with patch("rkcore.platform.machine", return_value="aarch64"):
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
            with self.subTest(system=system), patch("rkcore.sys.platform", system):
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

    def test_update_check_needs_a_management_session(self):
        with listener(self.b) as server, patch("rkserver.check_update", return_value={"newer": False}) as check:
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
        with patch("rkserial.ports", return_value=[port]):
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
        with patch("rkbackend.sys.platform", "linux"):
            self.b.run = lambda *a, **kw: "?????????? no permissions (missing udev rules)"
            with self.assertRaisesRegex(Fault, "udev"):
                self.b.enumerate("adb")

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
            for action in ("service.stop", "ui.update", "link.status", "link.code", "link.revoke",
                           "config.get", "config.set", "serial.takeover", "adb.shell"):
                self.assertFalse(call(action, params={"board": self.b.cfg["board"]})["ok"], action)

    def test_grant_revocation_releases_input(self):
        self.b.configure(dict(agent_control=True, minutes=30))
        self.b.term.device = object()
        self.b.term.acquire("Agent/old")
        key = self.b.dispatch("artifact.browser", {"board": "bench-1", "size": 3}, True, "old")["upload"]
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


class SandboxSSH(asyncssh.SSHServer):
    def connection_made(self, conn):
        self.conn = conn

    def public_key_auth_supported(self):
        return True

    def validate_public_key(self, username, key):
        return username == "tester" and key == getattr(self, "accepted_key", None)

    def password_auth_supported(self):
        return True

    def validate_password(self, username, password):
        return username == "tester" and password == self.password

    def connection_requested(self, dest_host, dest_port, orig_host, orig_port):
        return dest_host == "127.0.0.1"

    def server_requested(self, host, port):
        return host == "127.0.0.1"


@unittest.skipIf(os.name == "nt", "Simulated POSIX build server")
class SSHFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.b = Backend(self.home / "workstation")
        self.addCleanup(self.b.journal.db.close)
        self.link = Link(self.b)
        self.ssh = SandboxSSH()
        self.ssh.password = secrets.token_urlsafe(24)
        # Do not use keys, agents, proxy commands or host aliases from the developer's machine.
        self.keys = None
        original_connect = asyncssh.connect
        original_probe = asyncssh.get_server_host_key
        patches = contextlib.ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch("asyncssh.connect", lambda *a, **kw: original_connect(
            *a, **kw, config=None, client_keys=self.keys, agent_path=None)))
        patches.enter_context(patch("asyncssh.get_server_host_key", lambda *a, **kw: original_probe(
            *a, **kw, config=None)))
        self.ops = []
        server = await asyncssh.create_server(lambda: self.ssh, "127.0.0.1", 0,
            server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")], process_factory=self.process)
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        self.addAsyncCleanup(asyncio.to_thread, self.link.close)
        with socket.socket() as a, socket.socket() as b:
            a.bind(("127.0.0.1", 0))
            b.bind(("127.0.0.1", 0))
            self.cfg = dict(host="tester@127.0.0.1", port=server.get_port(),
                            rpc=a.getsockname()[1], web=b.getsockname()[1])
        key = await asyncio.to_thread(self.link.dispatch, "link.probe", self.cfg)
        self.cfg.update(key, password=self.ssh.password)

    async def process(self, process):
        op = process.command.removeprefix(COMMAND)
        self.assertIn(op, ("check", "ports", "create", "install", "verify", "join"))
        self.ops.append(op)
        child = await asyncio.create_subprocess_exec(sys.executable, "-c", INSTALL, op, cwd=self.home,
            env=dict(os.environ, HOME=str(self.home), RKCTL_HOME=str(self.home / ".rkctl")), stdin=-1, stdout=-1, stderr=-1)
        data = (await process.stdin.read()).encode() if op != "check" else b""
        out, err = await child.communicate(data)
        process.stdout.write(out.decode())
        process.stderr.write(err.decode())
        process.exit(child.returncode)

    async def wait(self, phase):
        for _ in range(300):
            status = self.link.status()
            if status["phase"] == phase and (phase not in ("idle", "error") or not status["busy"]):
                return
            if status["phase"] == "error" and phase != "error":
                break
            await asyncio.sleep(.025)
        self.fail((phase, self.link.status(), self.ops))

    def start_server(self):
        from test_rkbench import FakeTools
        from rkcore import atomic_json
        self.server_board = Backend(self.home / ".rkctl", FakeTools())
        self.server_board.cfg.update(board="linux", fastboot="FB1", adb="ADB1", rockusb="123")
        self.addCleanup(self.server_board.journal.db.close)
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        server = stack.enter_context(listener(self.server_board))
        server.linux_server = True  # Simulated Linux SSH host
        atomic_json(self.server_board.state / "local.json", dict(port=server.server_port, token=server.secret))
        client = stack.enter_context(listener(self.b))
        self.link = client.stations
        self.addAsyncCleanup(asyncio.to_thread, self.link.close)
        return server, client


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
        self.assertNotIn("rockchip_tools", cfg)
        with self.assertRaises(Fault) as denied:
            await run("config.set", rockchip_tools=str(self.home))
        self.assertEqual(denied.exception.code, "DENIED")
        self.assertEqual((await run("adb.shell", args=["uname", "-r"]))["text"], "6.1.test\n")
        self.assertEqual((await run("devices.list"))["fastboot"][0]["id"], "FB1")
        other = await asyncio.to_thread(server.stations.route, reverse, "config.get", {}, "test")
        self.assertEqual(other["board"], "bench-1")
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
        from test_rkbench import FakeTools, PARAMETER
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
                                           dict(board="bench-1", **params), "qa")

        layout = await run("flash.scan", mode="rockusb")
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
        await asyncio.to_thread(server.stations.route, target, "serial.claim", {"board":"bench-1"}, "tab")
        await asyncio.to_thread(server.stations.route, target, "artifact.browser", {"board":"bench-1","size":2}, "tab")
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
    async def test_pair_reconnect_revoke(self):
        self.b.configure(dict(agent_control=True, minutes=10))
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
