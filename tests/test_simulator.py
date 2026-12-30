"""No user display, host profiles or hardware. Exercise the private noVNC bootstrap."""
import contextlib
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from boardduet import simulator
from boardduet.core import Fault


class Simulation(unittest.TestCase):
    def setUp(self):
        self.server = SimpleNamespace(linux_server=True, closing=threading.Event(), sim_lock=threading.Lock(),
                                      auth=SimpleNamespace(valid=lambda value: value == "token"))
        self.messages = []
        self.ws = SimpleNamespace(connected=True, send=self.messages.append,
                                  receive=lambda timeout: threading.Event().wait(.03) or None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # The simulated compiler path is POSIX even for a Windows viewer.
        self.start = dict(folder=str(self.root) if sys.platform=="linux" else "/fixture", app="", code="token", connection="")

    def test_deny_without_session_and_no_arbitrary_destination(self):
        with patch.object(simulator, "channel") as transport:
            for bad in (dict(code="expired"), dict(port=5900), dict(app="../demo"), dict(folder="relative"),
                        dict(app="--help"), dict(url="vnc://localhost")):
                with self.assertRaises(Fault):
                    simulator.serve(self.server, self.ws, dict(self.start, **bad))
            self.server.sim_lock.acquire()
            with self.assertRaises(Fault) as busy:
                simulator.serve(self.server, self.ws, self.start)
            self.assertEqual(busy.exception.code, "SIM_BUSY")
            transport.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "PC simulator runs on Linux")
    def test_catalog_does_not_execute_project_or_follow_external_app(self):
        for name in ("tools/escreen", "sim/tools/xfocus.c", "apps/example/CMakeLists.txt"):
            path = self.root / name
            path.parent.mkdir(parents=True)
            path.touch()
        (self.root/"Makefile").write_text("sim:\n\ttouch executed\n")
        meta = self.root/"apps/example/base"
        meta.mkdir()
        (meta/"info.json").write_text(json.dumps(dict(id="example", name={"zh-cn": "示例"},
                                                     version="1.2.3", author="Studio", private="hidden")))
        (self.root/"apps/alias").symlink_to(meta.parent)
        simulator.serve(self.server, self.ws, self.start)
        listing = json.loads(self.messages.pop())
        self.assertEqual(listing["apps"], {"example": "示例"})
        self.assertEqual(listing["metadata"], {"example": {"version": "1.2.3", "author": "Studio"}})
        self.assertEqual(listing["runnable"], ["example"])
        simulator.serve(self.server, self.ws, dict(self.start, app="unknown"))
        self.assertEqual(json.loads(self.messages.pop()), {"code": "SIM_APP"})
        self.assertFalse(self.server.sim_lock.locked())
        self.assertFalse((self.root/"executed").exists())

    def test_catalog_whitelists_metadata_and_rejects_wrong_runnable_id(self):
        data = dict(apps={"test": "Test"}, metadata={"test": dict(version="1.0.0", author="bad\nline", token="private")})
        self.assertEqual(simulator.catalog_fields(data)["metadata"], {"test":{"version":"1.0.0"}})
        for bad in (dict(runnable=["other"]), dict(metadata={"other":{}}), dict(metadata={"test":"string"})):
            with self.assertRaises(Fault):
                simulator.catalog_fields(dict(data, **bad))

    def test_private_bridge_only_forwards_binary_after_ready(self):
        @contextlib.contextmanager
        def opened(_, local_project=None):
            with contextlib.ExitStack() as stack:
                conn, peer = socket.socketpair()
                stack.enter_context(conn)
                stack.enter_context(peer)
                def send():
                    params = json.loads(peer.recv(8192))
                    self.assertEqual(set(params), {"folder", "app"})
                    peer.sendall(b'{"phase":"ready"}\n')
                    self.assertEqual(peer.recv(1), b"1")
                    peer.sendall(b"RFB 003.008\n")
                    peer.shutdown(socket.SHUT_WR)
                t = threading.Thread(target=send)
                t.start()
                yield conn
                t.join(2)
        def receive(timeout):
            if self.messages and not getattr(self.ws, "sent", False):
                self.ws.sent = True
                return b"1"
            threading.Event().wait(.01)
        self.ws.receive = receive
        with patch.object(simulator, "channel", opened):
            simulator.serve(self.server, self.ws, dict(self.start, app="demo"))
        self.assertEqual(self.messages[-1], b"RFB 003.008\n")
        self.assertFalse(self.server.sim_lock.locked())
