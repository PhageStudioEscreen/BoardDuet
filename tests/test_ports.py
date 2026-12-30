"""Workstation launch and port conflicts, without touching a running installation."""
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import rkctl
from boardduet import server
from boardduet.agent_link import settings
from boardduet.backend import Backend
from boardduet.core import ROOT
from tests.fixtures import listener


class Ports(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.preference = self.state / "web-port.json"

    def run_once(self, port=None):
        def check(srv):
            info = json.loads((self.state / "local.json").read_text("utf-8"))
            self.assertEqual((info["port"], info["instance"]), (srv.server_port, srv.instance))
            self.assertEqual(srv.server_address, ("127.0.0.1", srv.server_port))
        with patch.object(server.Listener, "serve_forever", check), patch("webbrowser.open") as browser:
            srv = server._serve_once(self.state, port, None, True, "127.0.0.1")
            srv.backend.journal.db.close()
            browser.assert_called_once_with(f"http://127.0.0.1:{srv.server_port}/")
        self.assertFalse((self.state / "local.json").exists())
        return srv.server_port

    def test_occupied_default_and_remembered_origin(self):
        with socket.socket() as other:
            if os.name == "nt":
                other.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            other.bind(("127.0.0.1", 0))
            other.listen()
            occupied = other.getsockname()[1]
            with patch.object(server, "WEB_PORT", occupied):
                port = self.run_once()
                self.assertNotEqual(port, occupied)
                self.assertEqual(json.loads(self.preference.read_text()), port)
                backend = Backend(self.state)
                self.addCleanup(backend.journal.db.close)
                with self.assertRaises(OSError):
                    server.Listener(backend, occupied)
        # Even after the original address is free, preserve the remembered origin.
        with patch.object(server, "WEB_PORT", occupied):
            self.assertEqual(self.run_once(), port)
        self.run_once(0)
        self.assertEqual(json.loads(self.preference.read_text()), port)
        server.clear_configuration(self.state)
        self.assertFalse(self.preference.exists())

    def test_bad_preferences_and_exhausted_candidates(self):
        for bad in ("broken", "null", "true", "29192", "29193", "29194", "65536"):
            self.preference.write_text(bad)
            self.assertEqual(list(server.web_ports(self.state)),
                             [29191, 29195, 29196, 29197, 29198, 29199, 0])
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            occupied = other.getsockname()[1]
            with patch.object(server, "web_ports", return_value=[occupied, 0]):
                port = self.run_once()
                self.assertNotIn(port, (0, occupied))

    def test_stale_instance_never_receives_credentials(self):
        backend = Backend(self.state)
        self.addCleanup(backend.journal.db.close)
        with listener(backend) as srv:
            info = dict(port=srv.server_port, instance="other", token="stale")
            (self.state / "local.json").write_text(json.dumps(info))
            with patch("rkctl.rkctl_remote.Client.call") as call, patch("webbrowser.open") as browser:
                self.assertFalse(rkctl.reopen(self.state))
                call.assert_not_called()
                browser.assert_not_called()

    def test_agent_and_ssh_defaults_and_explicit_overrides(self):
        cfg = settings(dict(host="builder"))
        self.assertEqual((cfg["web"], cfg["rpc"]), (29193, 29194))
        html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        self.assertIn('id="webPort" value="29193"', html)
        self.assertIn('id="rpcPort" value="29194"', html)
        custom = settings(dict(host="builder", web=30123, rpc=30124))
        self.assertEqual((custom["web"], custom["rpc"]), (30123, 30124))
        with patch.dict(os.environ, RKCTL_HOME=str(self.state)):
            with patch("sys.argv", ["rkctl", "serve", "--remote"]), patch("boardduet.server.serve") as serve:
                rkctl.main()
                serve.assert_called_once_with(self.state.resolve(), None, 29192, False, "127.0.0.1")
            with patch("sys.argv", ["rkctl", "tunnel", "builder"]), patch("rkctl.subprocess.call") as tunnel:
                rkctl.main()
                self.assertIn("127.0.0.1:29194:127.0.0.1:29192", tunnel.call_args.args[0])
            with patch("sys.argv", ["rkctl", "pair", "--out", "profile"]), patch("rkctl.pair") as pair:
                rkctl.main()
                self.assertEqual(pair.call_args.args[2], 29194)
