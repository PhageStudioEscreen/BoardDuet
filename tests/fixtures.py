"""Shared, isolated HTTP and SSH fixtures for integration and browser tests."""
import asyncio
import contextlib
import os
import secrets
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import asyncssh

from boardduet.agent_link import Link
from boardduet.backend import Backend
from boardduet.core import atomic_json
from boardduet.pairing import COMMAND, INSTALL
from boardduet.server import Listener
from tests.fakes import FakeTools


@contextlib.contextmanager
def listener(backend, guest=None, listen="127.0.0.1", *, port=0):
    with Listener(backend, port, remote=bool(guest), guest=guest, listen=listen) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(2)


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
            server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")], process_factory=self.process,
            sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=os.fsencode(self.home)))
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
        self.assertIn(op, ("check", "ports", "create", "install", "verify", "update-client", "join"))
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
