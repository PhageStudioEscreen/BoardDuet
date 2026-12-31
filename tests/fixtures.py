"""Shared, isolated HTTP and SSH fixtures for integration and browser tests."""
import asyncio
import contextlib
import json
import os
import re
import secrets
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import asyncssh
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from boardduet.agent_link import Link
from boardduet.backend import Backend
from boardduet.core import ROOT, atomic_json
from boardduet.pairing import COMMAND, INSTALL
from boardduet.server import Listener
from tests.fakes import FakeTools


def legacy_password(state, password):
    """Reproduce a pre-GitHub installation; production can no longer create one."""
    record = Argon2id(salt=secrets.token_bytes(16), length=32, iterations=3, lanes=2,
                      memory_cost=65536).derive_phc_encoded(password.encode())
    path = state / "web-password.hash"
    with path.open("xb") as out:
        path.chmod(0o600)
        out.write(record.encode("ascii") + b"\n")


@contextlib.contextmanager
def github_device(service, login="TestUser", uid=42):
    """Stub only GitHub's device exchange; keep real owner and session checks."""
    flow = service.auth.github
    with patch.object(flow, "start", return_value=dict(challenge="test", user_code="TEST-CODE", wait=0)), \
            patch.object(flow, "poll", return_value=dict(login=login, id=uid)):
        yield


def enroll(service):
    with github_device(service):
        return service.auth.github_login(service.launch_url().rstrip("/"),
                                         dict(github="poll", challenge="test"), False)


@contextlib.contextmanager
def listener(backend, guest=None, listen="127.0.0.1", *, port=0):
    with Listener(backend, port, remote=bool(guest), guest=guest, listen=listen) as server:
        # Never start a real ADB subprocess from the simulated UI.
        # Public network availability is not a prerequisite of offline UI QA.
        server.network_latency.check = lambda: dict(github=dict(status="offline"), docker=dict(status="offline"))
        server.mirror_source = None
        if server.device_apps:
            server.device_apps.inventory = lambda target: dict(items=[], skipped=0, legacy=False)
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(2)


class SandboxSSH(asyncssh.SSHServer):
    def __init__(self):
        super().__init__()
        self.reservations = {}

    def reserve_port(self):
        # Keep the OS-assigned port out of other parallel tests' ephemeral
        # ranges until the SSH server is about to create its listener.
        sock = socket.socket()
        try:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            self.reservations[port] = sock
            return port
        except OSError:
            sock.close()
            raise

    def release_ports(self):
        for sock in self.reservations.values():
            sock.close()
        self.reservations.clear()

    def connection_made(self, conn):
        self.conn = conn

    def public_key_auth_supported(self):
        return True

    def validate_public_key(self, username, key):
        return username == getattr(self, "login", "tester") and key == getattr(self, "accepted_key", None)

    def password_auth_supported(self):
        return True

    def validate_password(self, username, password):
        return username == getattr(self, "login", "tester") and password == self.password

    def connection_requested(self, dest_host, dest_port, orig_host, orig_port):
        return dest_host == "127.0.0.1"

    def server_requested(self, host, port):
        if host != "127.0.0.1":
            return False
        reserved = self.reservations.pop(port, None)
        if reserved:
            reserved.close()
        return True

    def unix_server_requested(self, path):
        return (getattr(self, "direct", False)
                and bool(re.fullmatch(r"/tmp/boardduet-[0-9]+-[0-9a-f]{32}/rpc", path))
                and Path(path).parent.stat().st_uid == os.geteuid())


@unittest.skipIf(os.name == "nt", "Simulated POSIX build server")
class SSHFixture(unittest.IsolatedAsyncioTestCase):
    async def start_project(self, folder, grant, name="Lab", expected=True):
        child = await asyncio.create_subprocess_exec(
            sys.executable, ROOT/"rkctl_remote.py", "web", "serve", "--project", name,
            "--board", grant["board"], "--program", grant["handle"], "--json",
            cwd=folder, stdout=-1, stderr=-1, env={"PATH": os.defpath})
        async def stop():
            if child.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    child.terminate()
            await asyncio.wait_for(child.communicate(), 5)
        self.addAsyncCleanup(stop)
        line = await asyncio.wait_for(child.stdout.readline(), 6)
        reply = json.loads(line)
        self.assertIs(reply["ok"], expected, reply)
        return child, reply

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
        def sandbox_connect(*a, **kw):
            kw.setdefault("client_keys", self.keys)
            kw.update(config=None, agent_path=None)
            return original_connect(*a, **kw)
        patches.enter_context(patch("asyncssh.connect", sandbox_connect))
        patches.enter_context(patch("asyncssh.get_server_host_key", lambda *a, **kw: original_probe(
            *a, **kw, config=None)))
        self.ops = []
        server = await asyncssh.create_server(lambda: self.ssh, "127.0.0.1", 0,
            server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")], process_factory=self.process, encoding=None,
            sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=os.fsencode(self.home)))
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        self.addAsyncCleanup(asyncio.to_thread, self.link.close)
        self.addCleanup(self.ssh.release_ports)
        self.cfg = dict(host="tester@127.0.0.1", port=server.get_port(),
                        rpc=self.ssh.reserve_port(), web=self.ssh.reserve_port())
        key = await asyncio.to_thread(self.link.dispatch, "link.probe", self.cfg)
        self.cfg.update(key, password=self.ssh.password)

    def enable_direct(self):
        import pwd
        self.ssh.direct = True
        self.ssh.login = pwd.getpwuid(os.geteuid()).pw_name
        self.cfg["host"] = self.ssh.login + "@127.0.0.1"

    async def process(self, process):
        from boardduet.direct import session_command
        from boardduet.simulator import command
        from boardduet.development import command as dev_command
        import shlex
        from boardduet.ssh_identity import APPEND
        if process.command == "python3 -I -B -c "+shlex.quote(APPEND):
            child = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-B", "-c", APPEND, cwd=self.home,
                env=dict(PATH=os.defpath, HOME=str(self.home)), stdin=-1, stdout=-1)
            public = await process.stdin.read()
            output, _ = await child.communicate(public)
            if not child.returncode:
                self.ssh.accepted_key = asyncssh.import_public_key(public)
            process.stdout.write(output)
            process.exit(child.returncode)
            return
        if process.command == "id -u":
            process.stdout.write(str(os.geteuid()).encode()+b"\n")
            process.exit(0)
            return
        workers = {"python3 -I -B -c "+shlex.quote((ROOT/"boardduet"/worker).read_text("utf8")):worker
                   for worker in ("sdk_host.py","repo_host.py","registration.py")}
        if process.command == dev_command() or process.command in workers:
            worker = workers.get(process.command,"dev_host.py")
            child = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-B", str(ROOT/"boardduet"/worker),
                cwd=self.home, env=dict(PATH=os.defpath, HOME=str(self.home)), stdin=-1, stdout=-1)
            output, _ = await child.communicate(await process.stdin.read())
            process.stdout.write(output)
            process.exit(child.returncode)
            return
        if process.command == command():
            self.ops.append("simulate")
            child = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-B", "-u", str(ROOT/"boardduet/sim_session.py"),
                cwd=self.home, env=dict(PATH=os.defpath, HOME=str(self.home)),
                stdin=-1, stdout=-1, stderr=asyncio.subprocess.DEVNULL)
            async def pump(source, sink):
                while data := await source.read(65536):
                    sink.write(data)
                    await sink.drain()
            tasks = [asyncio.create_task(pump(process.stdin, child.stdin)),
                     asyncio.create_task(pump(child.stdout, process.stdout))]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                child.stdin.close()
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                process.exit(await asyncio.wait_for(child.wait(), 6))
            return
        if process.command == session_command():
            self.ops.append("direct")
            child = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-B", "-u", str(ROOT/"boardduet/ssh_session.py"),
                cwd=self.home, env=dict(PATH=os.defpath, HOME=str(self.home)),
                stdin=-1, stdout=-1, stderr=-1)
            try:
                while line := await child.stdout.readline():
                    process.stdout.write(line)
                    chunk = await process.stdin.readline()
                    if not chunk:
                        break
                    child.stdin.write(chunk)
                    await child.stdin.drain()
            finally:
                child.stdin.close()
                await asyncio.wait_for(child.wait(), 5)
                process.exit(child.returncode)
            return
        op = process.command.removeprefix(COMMAND)
        self.assertIn(op, ("check", "ports", "create", "install", "verify", "update-client", "join"))
        self.ops.append(op)
        child = await asyncio.create_subprocess_exec(sys.executable, "-c", INSTALL, op, cwd=self.home,
            env=dict(os.environ, HOME=str(self.home), RKCTL_HOME=str(self.home / ".rkctl")), stdin=-1, stdout=-1, stderr=-1)
        data = await process.stdin.read() if op != "check" else b""
        out, err = await child.communicate(data)
        process.stdout.write(out)
        process.stderr.write(err)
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

    async def sftp_only_server(self, root):
        ssh = SandboxSSH()
        ssh.password = secrets.token_urlsafe(24)
        key = asyncssh.generate_private_key("ssh-ed25519")
        server = await asyncssh.create_server(lambda: ssh, "127.0.0.1", 0, server_host_keys=[key],
            sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=os.fsencode(root)))
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        return dict(host="tester@127.0.0.1", port=server.get_port(), password=ssh.password,
                    fingerprint=key.get_fingerprint())

    async def connect_legacy_client(self):
        """Exercise an older CLI which can call doctor but has no notify command."""
        self.link.dispatch("link.pair", self.cfg)
        await self.wait("online")
        self.link.dispatch("link.disconnect", {})
        await self.wait("idle")
        program = self.home / ".local/bin/rkctl-remote"
        program.write_bytes(program.read_bytes().replace(b'groups.append("notify")', b'pass'))
        self.link.dispatch("link.connect", self.cfg)
        await self.wait("online")
        return program

    def start_server(self):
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
