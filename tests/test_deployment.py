"""Single-app jobs are not executable by an Agent, a shared peer or a file grant."""
from concurrent.futures import ThreadPoolExecutor
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from boardduet.backend import Backend
from boardduet.core import Fault
from boardduet.deployment import validate
from boardduet.events import Journal
from tests.fakes import FakeDeployment, FakeTools
from tests.test_programs import request


class Deployment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.b = Backend(Path(tmp.name), FakeTools())
        self.b.cfg.update(board="test", adb="ADB1")
        self.addCleanup(self.b.journal.db.close)
        self.addCleanup(self.b.programs.clear)
        self.device = FakeDeployment()
        self.rpc = self.enterContext(patch("boardduet.deployment.exchange", side_effect=self.device))
        self.auth = self.grant("deploy")

    def grant(self, scope, uid=20001):
        row = self.b.programs.open(request("test", scope, uid=uid), "build")
        self.b.programs.manage("program.approve", dict(board="test", id=row["info"]["id"]))
        return dict(id=row["info"]["id"], ticket=row["ticket"])

    def call(self, action, auth=None, session="cli", **p):
        req = dict(v=1, session=session, action=action, params=dict(board="test", **p))
        return self.b.programs.rpc("program.invoke", dict(auth or self.auth, request=req))

    def submit(self, key="first"):
        return self.call("deploy.submit", request_id=key, pick=self.device.pick)

    def decide(self, row, yes=True, **extra):
        fields = dict(board="test", id=self.auth["id"], job=row["job_id"], request_id=row["request_id"],
                      token=row["plan"]["token"], accept=row["plan"]["risks"] if yes else [])
        return self.b.programs.manage("program.approve_deploy" if yes else "program.reject_deploy", dict(fields, **extra))

    def test_last_hundred_receipts_are_scoped_before_limiting(self):
        journal = self.b.journal
        for i in range(230):
            journal.save_operation(dict(job_id=str(i), request_id="r"+str(i), board="test", started=i,
                                        target="other" if i % 2 else "ADB1", kind="deployment",
                                        state="succeeded", plan=dict(app="demo", version="1", pick="launch")))
        rows = journal.app_receipts("test", "ADB1")
        self.assertEqual([row["started"] for row in rows], list(range(228, 28, -2)))
        self.assertEqual(journal.operation("r0", by_request=True)["state"], "succeeded")

    def test_switch_risk_is_launch_only(self):
        plan = self.device(None, "ADB1", dict(action="plan", pick=self.device.pick))
        plan["risks"] = ["switch_app"]
        with self.assertRaises(Fault):
            validate(plan, self.device.pick)
        plan["pick"] = "launch:clock"
        self.assertEqual(validate(plan, "launch:clock")["risks"], ["switch_app"])
        with self.assertRaises(Fault):
            validate(dict(plan, risks=["switch_app"]*2), "launch:clock")

    def test_isolated_scope_no_implicit_commit_no_paths(self):
        for scope in ("files", "version", "propose", "screen", "read"):
            with self.assertRaises(Fault):
                self.call("deploy.submit", self.grant(scope), request_id="first", pick=self.device.pick)
        for op in ("deploy.apply", "program.approve_deploy", "serial.tail", "adb.shell", "adb.push", "flash.plan",
                   "screen.take", "artifact.begin", "transfer.request"):
            with self.assertRaises(Fault):
                self.call(op)
        for params in (dict(pick="install:/tmp/app"), dict(pick="launch:abc;id"), dict(pick="rollback:../x"),
                       dict(path="/tmp"), dict(command="run"), dict(accept=["unofficial"])):
            with self.assertRaises(Fault):
                self.call("deploy.submit", **dict(dict(request_id="test", pick=self.device.pick), **params))
        self.rpc.assert_not_called()

    def test_approval_bound_to_token_request_risks_and_grant(self):
        pending = self.submit()
        self.assertEqual(self.submit(), pending)
        self.assertEqual(self.rpc.call_count, 1)
        for data in (dict(token="0"*64), dict(job="other"), dict(request_id="other"),
                     dict(accept=[]), dict(id=self.grant("deploy", uid=20002)["id"])):
            with self.assertRaises(Fault):
                self.decide(pending, **data)
        with self.assertRaises(Fault):
            self.call("deploy.receipt", request_id="first", session="other")
        with self.assertRaises(Fault):
            self.call("deploy.submit", pick="launch:clock", request_id="first")
        self.decide(pending, False)
        self.assertEqual(self.submit()["state"], "rejected")
        self.assertFalse(self.device.applied)
        second = self.submit("second")
        with self.assertRaises(Fault):
            self.decide(pending)
        self.decide(second)
        worker = self.b.programs.worker
        if worker:
            worker.join(2)
        self.assertEqual(self.submit("second")["verified"], "installed")
        self.assertEqual(len(self.device.applied), 1)

    def test_expiry_revocation_and_changed_binding(self):
        pending = self.submit()
        self.b.programs.grants[self.auth["id"]]["deployment"].until = 0
        with self.assertRaises(Fault):
            self.decide(pending)
        self.assertEqual(self.submit()["state"], "expired")
        second = self.submit("second")
        self.b.cfg["adb"] = "other"
        with self.assertRaises(Fault):
            self.decide(second)
        self.assertEqual(self.b.journal.operation("second", True)["state"], "invalidated")
        self.assertFalse(self.device.applied)

    def test_lost_reply_duplicate_approval_and_durable_unknown(self):
        pending = self.submit()
        entered, release = threading.Event(), threading.Event()
        def pause(*args):
            entered.set()
            release.wait(3)
            raise OSError("reply lost")
        self.rpc.side_effect = pause
        with ThreadPoolExecutor() as executor:
            first = executor.submit(self.decide, pending)
            self.assertTrue(entered.wait(2))
            self.assertEqual(first.result(2)["state"], "writing")
            with self.assertRaises(Fault):
                self.decide(pending)
            with self.assertRaises(Fault):
                with self.b.exclusive():
                    self.fail("hardware must be reserved")
            worker = self.b.programs.worker
            release.set()
            worker.join(3)
        self.assertEqual(self.submit()["state"], "unknown")
        self.assertEqual(self.rpc.call_count, 2)
        self.b.programs.manage("program.revoke", dict(id=self.auth["id"], board="test"))
        receipt = self.b.dispatch("job.find", dict(request_id="first"))
        self.assertEqual(receipt["state"], "unknown")
        self.assertFalse(self.b.journal.recent())
        self.b.journal.save_operation(dict(receipt, state="writing"))
        restored = Journal(self.b.state)
        self.addCleanup(restored.db.close)
        self.assertEqual(restored.operation("first", True)["state"], "unknown")
        history, = restored.app_receipts("test", "ADB1")
        self.assertEqual(history["state"], "unknown")
        self.assertEqual(history["verified"], "")
        self.assertNotIn("owner", history)
        self.assertNotIn("target", history)
        self.assertFalse(restored.app_receipts("test", "other"))
        self.assertFalse(restored.app_receipts("other", "ADB1"))
