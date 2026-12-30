"""Decisions can persist; session tickets, approvals of operations and input cannot."""
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from boardduet.backend import Backend
from boardduet.core import Fault, atomic_json
from boardduet.program_memory import identity
from rkctl_remote import ProgramClient, ReplyError
from tests.fakes import FakeTools
from tests.fixtures import enroll, github_device, legacy_password, listener
from tests.test_programs import request


class Decisions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.board = self.start()
        self.board.configure(dict(board="test", adb="ADB1"))
        self.params = dict(request("test", "full"), minutes=1440)
        self.issuer = identity("direct", "host-key-1")
        self.parent = dict(issuer=self.issuer, until=time.monotonic()+60)

    def start(self):
        board = Backend(self.root, FakeTools())
        self.addCleanup(board.journal.db.close)
        self.addCleanup(board.programs.clear)
        return board

    def approve(self, **updates):
        item = self.board.programs.open(dict(self.params, **updates), "compiler", self.parent)
        self.board.programs.manage("program.approve", dict(board="test", id=item["info"]["id"]))
        return item

    def test_restarts_never_extend_term_or_reuse_tickets(self):
        original = self.approve()
        deadline = original["info"]["expires"]
        self.board.programs.clear()
        with patch("time.time", return_value=deadline-10):
            current = self.start().programs
            record, = current.restorable(self.issuer)
            grant = current.open(self.params, "compiler", self.parent.copy(), restore=record["id"])
            self.assertEqual(grant["info"]["status"], "active")
            self.assertEqual(grant["info"]["expires"], deadline)
            self.assertNotEqual(grant["ticket"], original["ticket"])
            self.assertNotEqual(grant["info"]["id"], original["info"]["id"])
            self.assertAlmostEqual(current.grants[grant["info"]["id"]]["until"], time.monotonic()+10, delta=1)
        with patch("time.time", return_value=deadline):
            current.prune()
            self.assertFalse(current.grants or current.offline())
            self.assertFalse(self.start().programs.restorable(self.issuer))

    def test_approval_keeps_only_checkout_identity_and_public_pin_on_restart(self):
        item = self.approve()["info"]
        programs = self.board.programs
        checkout = dict(root="/home/user/项目", device=3, inode=4201)
        saved = programs.approval(item["id"], self.parent, checkout=checkout, signer="a"*64)
        programs.saved.save(programs.binding(), self.issuer, dict(item, scope="ask"), saved["id"])
        after = self.start().programs
        row, = after.restorable(self.issuer)
        self.assertEqual((row["scope"], row["checkout"], row["signer"]), ("ask", checkout, "a"*64))
        public, = after.offline()
        self.assertNotIn("checkout", public)
        self.assertNotIn("signer", public)
        with self.assertRaises(Fault):
            programs.approval(item["id"], self.parent, checkout=dict(checkout, root="/etc/../tmp"))
        self.assertEqual(programs.saved.rows[saved["id"]]["checkout"], checkout)
        doc = json.loads(programs.saved.path.read_text())
        doc["development"][saved["id"]]["checkout"]["root"] = "/../wrong"
        atomic_json(programs.saved.path, doc)
        recovered, = self.start().programs.restorable(self.issuer)
        self.assertNotIn("checkout", recovered)
        self.assertEqual(recovered["signer"], "a"*64)

    def test_password_removal_keeps_policy_dormant_until_github_sign_in(self):
        approved = self.approve()["info"]
        legacy_password(self.root, "old-password")
        current = self.start()
        with listener(current) as service, patch.object(service.stations, "start") as connect:
            service.link = Mock()
            service.stations.saved = {"auto": True}
            service.restore_pending = True
            service.restore_connections()
            self.assertTrue(service.auth.setup)
            self.assertFalse(current.programs.grants)
            self.assertEqual(current.programs.offline()[0]["expires"], approved["expires"])

            def unlock(**fields):
                conn = http.client.HTTPConnection("127.0.0.1", service.server_port, timeout=4)
                try:
                    conn.request("POST", "/unlock", json.dumps(dict(v=1, **fields)),
                                 {"Origin": service.launch_url().rstrip("/"), "X-RK-UI": "1"})
                    return json.load(conn.getresponse())
                finally:
                    conn.close()

            self.assertEqual(unlock(password="old-password")["code"], "GITHUB_REQUIRED")
            with github_device(service):
                self.assertTrue(unlock(github="start")["ok"])
                connect.assert_not_called()
                self.assertTrue(unlock(github="poll", challenge="test")["ok"])
            service.restore_connections()
            connect.assert_called_once_with(service.stations.saved, None)
            service.link.restore.assert_called_once_with()
            self.assertEqual(len(current.programs.restorable(self.issuer)), 1)

    def test_only_same_endpoint_uid_user_binding_scope_and_term(self):
        self.approve()
        self.board.programs.clear()
        current = self.start().programs
        record, = current.restorable(self.issuer)
        for change in (dict(uid=12345), dict(user="changed"), dict(scope="ask"), dict(minutes=0)):
            with self.subTest(change=change), self.assertRaises(Fault):
                current.open(dict(self.params, **change), "compiler", self.parent, restore=record["id"])
        for other in (dict(self.parent, issuer=identity("direct", "host-key-2")),
                      dict(self.parent, issuer=identity("shared", "host-key-1")), None):
            with self.assertRaises(Fault):
                current.open(self.params, "compiler", other, restore=record["id"])
        self.assertFalse(current.grants)
        current.board.configure(dict(adb="other"))
        current.board.configure(dict(adb="ADB1"))
        self.assertFalse(self.start().programs.offline())

    def test_one_shot_and_short_requests_never_regain_authority(self):
        with self.assertRaises(Fault):
            self.approve(minutes=30)
        self.assertFalse(self.board.programs.saved.rows)
        item = self.approve(scope="version", minutes=0)
        key = item["info"]["id"]
        req = dict(v=1, action="adb.version", session="check", params={"board": "test"})
        self.board.programs.rpc("program.invoke", dict(id=key, ticket=item["ticket"], request=req), self.parent)
        self.assertFalse(self.start().programs.offline())
        self.assertTrue(self.board.programs.grants[key]["info"]["used"])

    def test_failed_save_and_racing_decisions_do_not_silently_enable_full(self):
        first, second = [self.board.programs.open(self.params, "compiler", self.parent)["info"] for _ in range(2)]
        def decide(row, op):
            return self.board.programs.manage("program."+op, dict(board="test", id=row["id"]))
        with patch("boardduet.program_memory.atomic_json", side_effect=OSError("full")), self.assertRaises(OSError):
            decide(first, "approve")
        self.assertEqual(self.board.programs.summary()[0]["status"], "pending")
        decide(first, "approve_ask")
        with self.assertRaises(Fault):
            decide(second, "approve")
        decide(second, "revoke")
        restored, = self.start().programs.offline()
        self.assertEqual(restored["scope"], "ask")
        self.board.programs.manage("program.mode", {"board": "test", "id": first["id"], "from": "ask", "mode": "full"})
        updated, = self.start().programs.offline()
        self.assertEqual(updated["scope"], "full")
        self.assertEqual(updated["expires"], restored["expires"])
        decide(first, "revoke")
        self.assertFalse(self.start().programs.offline())

    def test_corrupt_approval_cannot_turn_timed_access_into_permanent_access(self):
        self.approve()
        file = self.board.programs.saved.path
        if os.name == "posix":
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        data = json.loads(file.read_text())
        data["approvals"][0]["expires"] = None
        atomic_json(file, data)
        self.assertFalse(self.start().programs.offline())
        file.write_text("{")
        self.assertFalse(self.start().programs.offline())

    @unittest.skipUnless(sys.platform == "linux", "Linux Unix socket broker")
    def test_local_restart_rechecks_login_and_opens_a_new_usable_socket(self):
        def ready(service):
            atomic_json(self.root/"local.json", dict(port=service.server_port, token=service.secret))
            service.stations.restore()
        with patch("boardduet.program_bridge.program_uid", return_value=20001), listener(self.board) as service:
            enroll(service)
            ready(service)
            grant = service.stations.request_program(dict(user="builder", board="test", target="local", scope="read"))
            self.board.programs.manage("program.approve", dict(board="test", id=grant["id"]))
        other = self.start()
        with patch("boardduet.program_bridge.program_uid", return_value=20002), listener(other) as service:
            ready(service)
            self.assertFalse(other.programs.grants)
            self.assertEqual(len(other.programs.offline()), 1)
        restored = self.start()
        with patch("boardduet.program_bridge.program_uid", return_value=20001), \
                patch("boardduet.program_bridge.peer_uid", return_value=20001), listener(restored) as service:
            ready(service)
            fresh, = restored.programs.summary()
            self.assertNotEqual(grant["handle"], fresh["handle"])
            with self.assertRaises(ReplyError):
                ProgramClient(grant["handle"], "test").call("doctor")
            self.assertFalse(ProgramClient(fresh["handle"], "test").call("doctor")["result"]["control"])
            restored.programs.manage("program.revoke", dict(board="test", id=fresh["id"]))
        self.assertFalse(self.start().programs.offline())
