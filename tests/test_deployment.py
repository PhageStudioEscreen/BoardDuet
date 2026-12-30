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
    def test_development_channel_and_stable_version_guards(self):
        from boardduet.workspace import can_install
        from boardduet.deployment import VERSION
        for value in ("0.1.1", "0.1.1-dev", "12.34.567-dev"):
            self.assertTrue(VERSION.fullmatch(value))
        for value in ("0.1.1-dev-dev", "0.1.1-beta", "1.02.3-dev", "1.2-dev", "v1.2.3-dev", "1.2.3-dev/other"):
            self.assertFalse(VERSION.fullmatch(value))
        self.assertTrue(can_install("0.1.1-dev", "0.1.1"))
        self.assertTrue(can_install("0.1.1-dev", "0.1.1-dev"))
        self.assertTrue(can_install("0.1.1", "0.1.1-dev"))
        self.assertTrue(can_install("0.1.10-dev", "0.1.2"))
        self.assertFalse(can_install("0.1.1", "0.1.1"))
        self.assertFalse(can_install("0.1.1-dev", "0.1.2"))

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

    def test_older_firmware_cannot_rotate_out_the_original(self):
        plan = self.device(None, "ADB1", dict(action="plan", pick=self.device.pick))
        plan["version"] = "1.1.0-dev"
        for i, fields in enumerate(({}, {"original":None}, {"original":{"version":"0.9.0","source":"builtin"}},
                                    {"current":"1.0.0-dev"})):
            self.rpc.side_effect = None
            self.rpc.return_value = dict(plan, **fields)
            with self.assertRaises(Fault) as error:
                self.submit("legacy-"+str(i))
            self.assertEqual(error.exception.code, "UPGRADE_REQUIRED")
        self.assertFalse(self.b.programs.worker or self.device.applied)
        plan["original"] = dict(version="1.0.0",source="builtin")
        self.rpc.return_value = validate(plan,self.device.pick)
        self.assertEqual(self.submit("supported")["plan"]["original"],plan["original"])

    def test_release_backup_cannot_activate_or_pass_as_installed(self):
        pick = self.device.pick
        legacy = self.device(None, "ADB1", dict(action="plan", pick=pick))
        legacy.update(current="2.0.0-dev")
        with self.assertRaises(Fault) as err:
            validate(legacy, pick)
        self.assertEqual(err.exception.code, "UPGRADE_REQUIRED")
        plan = dict(legacy, backup_only=True, backup_current="1.0.0", risks=["unofficial", "replace_release"])
        self.assertEqual(validate(plan, pick), plan)
        self.assertTrue(validate(dict(plan, backup_current="", risks=["unofficial"]), pick)["backup_only"])
        for changes in (dict(backup_only=1), dict(backup_current="1.0.0-dev"), dict(backup_current=""),
                        dict(current="2.0.0"), dict(version="1.1.0-dev"), dict(risks=["unofficial"]),
                        dict(risks=["exit_app", "replace_release"]), dict(risks=["replace_previous", "replace_release"])):
            with self.assertRaises(Fault):
                validate(dict(plan, **changes), pick)
        for reply, expected in [("installed", "unknown"), ("backed_up", "succeeded")]:
            self.rpc.side_effect = [plan, dict(token=plan["token"], version=plan["version"], verified=reply)]
            pending = self.submit(reply)
            self.decide(pending)
            worker = self.b.programs.worker
            if worker:
                self.assertTrue(worker.backup_only)
                worker.join(2)
            self.assertEqual(self.submit(reply)["state"], expected)
            receipt = self.b.journal.app_receipts("test", "ADB1")[0]
            self.assertEqual(receipt["action"], "backup")
            self.assertEqual(receipt["verified"], reply if expected == "succeeded" else "")

    def test_uninstall_requires_matching_app_version_and_removal_risk(self):
        item = dict(app="clock", name="时钟", version="1.2.3", source="builtin", pick="launch:clock",
                    uninstall="uninstall:clock", system=True)
        self.assertEqual(validate(dict(items=[item], skipped=0))["items"], [item])
        with self.assertRaises(Fault):
            validate(dict(items=[dict(item,uninstall="uninstall:menu")],skipped=0))
        pick = "uninstall:clock"
        plan = dict(item, pick=pick, current="1.2.3", risks=["remove_system"], sha256="a"*64,
                    publisher="", token="b"*64, core="test", required=0, install_runtime=False)
        self.assertEqual(validate(plan, pick)["pick"],pick)
        for changes in (dict(current="1.2.2"), dict(app="other"), dict(risks=[]),
                        dict(risks=["remove_system","remove_app"]), dict(required=1024)):
            with self.assertRaises(Fault):
                validate(dict(plan, **changes), pick)

    def test_restore_receipt_cannot_claim_another_app_or_dev_version(self):
        pick="restore:clock"
        plan=dict(app="clock", name="时钟", version="1.0.0", current="1.0.0-dev", source="builtin",pick=pick,
                  sha256="e"*64, token="f"*64, publisher="", core="test", install_runtime=False,required=0,risks=[])
        self.assertEqual(validate(plan,pick)["version"],"1.0.0")
        for changes in (dict(version="1.0.0-dev"),dict(current="1.1.0"),dict(app="other"),dict(install_runtime=True)):
            with self.assertRaises(Fault):
                validate(dict(plan,**changes),pick)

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
