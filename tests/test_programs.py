"""Program privileges must not depend on the workstation or independent Agent grants."""
import asyncio
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from boardduet.backend import Backend
from boardduet.core import Fault, atomic_json
from rkctl_remote import Client, ProgramClient, ReplyError, program_socket
from tests.fakes import FakeDeployment, FakeTools
from tests.fixtures import SSHFixture, listener
from tests.test_station_cli import cli


def request(board, scope="read", *, uid=20001):
    return dict(board=board, user="builder" if uid == 20001 else "other", uid=uid, scope=scope, minutes=1440)


def enroll(service):
    service.auth.unlock("127.0.0.1", dict(setup=True, password="test-only", confirm="test-only"))


class Grants(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tools = FakeTools()
        self.b = Backend(Path(self.tmp.name), self.tools)
        self.addCleanup(self.b.journal.db.close)
        self.b.cfg.update(board="test", adb="ADB1", fastboot="FB1", rockusb="123",
                          agent_control=True, expires=time.time()+3600, agent_parts=["boot"])
        self.grants = self.b.programs

    def issue(self, scope="read", *, approve=True, parent=None, uid=20001):
        grant = self.grants.open(request("test", scope, uid=uid), "compiler", parent)
        key = grant["info"]["id"]
        if approve:
            self.manage(key, "approve")
        return dict(id=key, ticket=grant["ticket"])

    def manage(self, key, op):
        return self.grants.manage("program." + op, dict(id=key, board="test"))

    def call(self, auth, action, session="cli", parent=None, **params):
        params.setdefault("board", "test")
        req = dict(v=1, action=action, session=session, params=params)
        return self.grants.rpc("program.invoke", dict(auth, request=req), parent)

    def test_only_approved_binding_and_ticket_on_original_connection(self):
        parent = dict(until=time.monotonic()+60)
        auth = self.issue(approve=False, parent=parent)
        public = self.grants.manage("program.list", {})
        self.assertNotIn(auth["ticket"], str(public))
        self.assertEqual(public[0]["status"], "pending")
        with self.assertRaisesRegex(Fault, "等待接板人"):
            self.call(auth, "doctor", parent=parent)
        with self.assertRaises(Fault):
            self.grants.manage("program.approve", dict(id=auth["id"], board="elsewhere"))
        self.manage(auth["id"], "approve")
        for other in (None, parent.copy()):
            with self.assertRaises(Fault):
                self.call(auth, "doctor", parent=other)
        with self.assertRaises(Fault):
            self.call(dict(auth, ticket="forged"), "doctor", parent=parent)
        with self.assertRaises(Fault):
            self.call(auth, "doctor", parent=parent, board="elsewhere")
        self.assertFalse(self.call(auth, "doctor", parent=parent)["control"])
        parent["until"] = 0
        with self.assertRaises(Fault):
            self.call(auth, "doctor", parent=parent)
        self.assertFalse(self.grants.grants)

    def test_program_terms_and_permanent_child_deadlines(self):
        for minutes in (True, False, -1, None, "1440", 1.5, 1, 30, 60, 61, 120, 480, 525601):
            with self.subTest(minutes=minutes), self.assertRaises(Fault):
                self.grants.open(dict(request("test"), minutes=minutes), "compiler")
        for days in (1, 7, 30, 365):
            before = time.time()
            info = self.grants.open(dict(request("test"), minutes=days*1440), "compiler")["info"]
            self.assertAlmostEqual(info["expires"], before+days*86400, delta=2)
            self.manage(info["id"], "revoke")
        self.assertFalse(self.grants.saved.path.exists())
        args = request("test", "ask")
        del args["minutes"]
        issued = self.grants.open(args, "compiler")
        auth = dict(id=issued["info"]["id"], ticket=issued["ticket"])
        self.assertFalse(self.grants.saved.path.exists())
        self.manage(auth["id"], "approve")
        now = time.time()
        with patch("time.time", return_value=now+20*365*86400):
            self.assertIsNone(self.call(auth, "doctor")["program"]["expires"])
        grant = self.grants.grants[auth["id"]]
        device = FakeDeployment()
        with patch("boardduet.deployment.exchange", side_effect=device):
            self.call(auth, "deploy.submit", request_id="deploy", pick=device.pick)
        self.call(auth, "transfer.request", request_id="file", direction="pull", path="/tmp/boardduet/a", limit=32)
        self.call(auth, "screen.request", request_id="shot")
        review = self.grants.review_command("adb.version", {}, "user", grant)
        self.assertAlmostEqual(review.row["expires"], now+40, delta=2)
        for kind, seconds in (("screen", 120), ("deployment", 300), ("file", 300)):
            self.assertAlmostEqual(grant[kind].row["expires"], now+seconds, delta=2)
        self.manage(auth["id"], "revoke")
        self.assertTrue(review.event.is_set())
        self.assertFalse(self.grants.saved.path.exists())
        self.assertFalse(device.applied or self.tools.writes)

    def test_permanent_proposal_does_not_extend_flash_deadline(self):
        issued = self.grants.open(dict(request("test", "propose"), minutes=0), "compiler")
        auth = dict(id=issued["info"]["id"], ticket=issued["ticket"])
        self.manage(auth["id"], "approve")
        plan = self.prepare(auth)
        self.assertAlmostEqual(self.b.pending[plan["plan"]]["expires"], time.time()+900, delta=3)
        self.manage(auth["id"], "revoke")
        self.assertFalse(self.b.pending)

    def test_no_inherited_control_impersonation_or_preapproval_history(self):
        self.b.journal.add("serial", "old secret")
        auth = self.issue()
        self.b.journal.add("serial", "new data")
        result = self.call(auth, "serial.tail", after=0, raw=True)
        self.assertEqual(result["text"], "new data")
        self.assertNotIn("old secret", str(result))
        self.b.journal.add("serial", "\nlast line")
        self.assertEqual(self.call(auth, "serial.tail", lines=1)["text"], "last line")
        self.assertEqual(self.b.dispatch("adb.shell", dict(board="test", args=["uname"]), True)["text"],
                         "6.1.test\n")
        for action in ("adb.shell", "adb.version", "adb.console.open", "adb.push", "serial.send", "serial.open",
                       "artifact.begin", "artifact.read", "flash.run", "flash.request", "program.approve",
                       "config.set", "station.list", "job.list", "events", "notices.list", "notices.clear"):
            with self.subTest(action=action), self.assertRaises(Fault):
                self.call(auth, action, session="admin")
        for key in ("role", "station", "peer", "owner"):
            with self.assertRaises(Fault):
                self.call(auth, "doctor", **{key: "server"})
            with self.assertRaises(Fault):
                self.grants.rpc("program.invoke", dict(auth, request=dict(v=1, action="doctor", session="web",
                                                                         params={"board": "test"}, **{key: "server"})))
        self.tools.adb += "PRIVATE device\n"
        with patch("boardduet.serial_port.ports", return_value=[]):
            scan = self.call(auth, "devices.list")
        self.assertEqual(scan["adb"], [dict(id="ADB1", state="device")])
        self.assertNotIn("PRIVATE", str(scan))
        self.b.configure(dict(adb="OTHER"))
        self.b.configure(dict(adb="ADB1"))
        with self.assertRaises(Fault):
            self.call(auth, "doctor")

    def test_version_is_exact_and_consumed_once_even_if_reply_is_lost(self):
        auth = self.issue("version")
        with self.assertRaises(Fault):
            self.call(auth, "adb.version", args=["other"])
        with self.assertRaises(Fault):
            self.call(auth, "adb.shell", args=["uname", "-r"])
        def query(_):
            try:
                return self.call(auth, "adb.version")["text"]
            except Fault as exc:
                return exc.code
        with patch.object(self.b, "run", wraps=self.tools) as run, ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(query, range(2)), ["6.1.test\n", "ALREADY_USED"])
            self.assertEqual(run.call_args.args[0][1:], ["-s", "ADB1", "shell", "uname -r"])
        self.assertNotIn("adb.version", self.call(auth, "doctor")["capabilities"])
        auth = self.issue("version")
        with patch.object(self.b, "adb", side_effect=Fault("TIMEOUT", "timeout")):
            self.assertEqual(query(0), "TIMEOUT")
        self.assertEqual(query(0), "ALREADY_USED")

    def prepare(self, auth):
        sha = hashlib.sha256(b"img").hexdigest()
        upload = self.call(auth, "artifact.begin", size=3, sha256=sha)["upload"]
        with self.assertRaises(Fault):
            self.call(auth, "artifact.finish", session="other", upload=upload)
        self.call(auth, "artifact.chunk", upload=upload, data="aW1n", offset=0)
        self.assertEqual(self.call(auth, "artifact.finish", upload=upload)["artifact_id"], sha)
        params = dict(mode="rockusb", parts=["boot"], images={"boot": sha})
        separate = self.issue("propose", uid=20002)
        for other, session in [(auth, "other"), (separate, "cli")]:
            with self.assertRaises(Fault):
                self.call(other, "flash.plan", session=session, **params)
            with self.assertRaises(Fault):
                self.call(other, "artifact.read", session=session, artifact_id=sha, offset=0)
        with self.assertRaises(Fault):
            self.call(auth, "flash.plan", build="server", **params)
        self.manage(separate["id"], "revoke")
        plan = self.call(auth, "flash.plan", **params)
        request_id = plan["plan_id"] + "-one"
        submit = dict(plan=plan["plan_id"], request_id=request_id)
        with self.assertRaises(Fault):
            self.call(auth, "flash.run", **submit)
        with self.assertRaises(Fault):
            self.call(auth, "flash.request", session="other", **submit)
        result = self.call(auth, "flash.request", **submit)
        self.assertEqual(result["state"], "pending")
        self.assertEqual(self.call(auth, "flash.request", **submit), result)
        self.assertEqual(self.call(auth, "job.find", request_id=request_id), result)
        with self.assertRaises(Fault):
            self.call(auth, "job.find", session="other", request_id=request_id)
        self.assertFalse(self.tools.writes)
        return dict(submit, board="test", confirm=plan["plan_id"])

    def mode(self, auth, before, after):
        return self.grants.manage("program.mode", {"id": auth["id"], "board": "test", "from": before, "mode": after})

    def wait_review(self):
        for _ in range(150):
            if rows := self.grants.command_summary():
                return rows[0]
            time.sleep(.01)
        self.fail("No command to approve")

    def test_same_grant_switch_policy_and_bind_approval_to_one_exact_command(self):
        auth = self.issue("full")
        status = self.call(auth, "doctor")
        self.assertTrue(status["control"])
        self.assertEqual(status["agent_parts"], ["boot", "rootfs"])
        self.assertEqual(self.call(auth, "adb.version"), self.call(auth, "adb.shell", args=["uname", "-r"]))
        for op in ("program.mode", "program.approve_command", "config.set", "adb.console.open"):
            with self.assertRaises(Fault):
                self.call(auth, op)
        self.assertEqual(self.mode(auth, "full", "ask")["expires"], status["program"]["expires"])
        self.assertFalse(self.call(auth, "doctor")["control"])
        with self.assertRaises(Fault):
            self.mode(auth, "full", "ask")
        with self.assertRaises(Fault):
            self.mode(self.issue("read"), "read", "full")
        with ThreadPoolExecutor() as pool, patch.object(self.b, "adb", return_value={"text": "ok"}) as adb:
            args = ["echo", "once"]
            task = pool.submit(self.call, auth, "adb.shell", args=args)
            row = self.wait_review()
            self.assertEqual(json.loads(row["detail"]), {"args": args})
            self.assertEqual(row["target"], "ADB1")
            args[1] = "changed"
            with self.assertRaises(Fault):
                self.mode(auth, "ask", "full")
            with self.assertRaises(Fault):
                self.call(auth, "adb.version")
            with self.assertRaises(Fault):
                self.grants.manage("program.approve_command", dict(id=row["id"], board="other"))
            adb.assert_not_called()
            self.manage(row["id"], "approve_command")
            self.assertEqual(task.result(2)["text"], "ok")
            adb.assert_called_once_with("shell", {"args": ["echo", "once"], "board": "test"},
                                        f"程序/{auth['id']}/cli")
            task = pool.submit(self.call, auth, "adb.reboot", target="loader")
            current = self.wait_review()
            with self.assertRaises(Fault):
                self.manage(row["id"], "approve_command")
            self.manage(current["id"], "reject_command")
            with self.assertRaisesRegex(Fault, "拒绝"):
                task.result(2)
            self.assertEqual(adb.call_count, 1)
            self.mode(auth, "ask", "full")
            self.call(auth, "adb.reboot", target="loader")
            self.assertEqual(adb.call_count, 2)

    def test_downgrade_at_approval_never_activates_full_access(self):
        auth = self.issue("full", approve=False)
        self.manage(auth["id"], "approve_ask")
        self.assertEqual(self.call(auth, "doctor")["program"]["scope"], "ask")
        with self.assertRaises(Fault):
            self.manage(auth["id"], "approve")
        with self.assertRaises(Fault):
            self.manage(self.issue("read", approve=False)["id"], "approve_ask")

    def test_cancel_review_on_timeout_revocation_and_rebinding(self):
        with ThreadPoolExecutor() as pool, patch.object(self.b, "adb") as adb:
            auth = self.issue("ask")
            with patch("boardduet.access.REVIEW_SECONDS", .05), self.assertRaisesRegex(Fault, "超时"):
                self.call(auth, "adb.version")
            self.manage(auth["id"], "revoke")
            for abort in ("revoke", "rebind"):
                auth = self.issue("ask")
                task = pool.submit(self.call, auth, "adb.version")
                row = self.wait_review()
                if abort == "revoke":
                    self.manage(auth["id"], "revoke")
                else:
                    self.b.configure(dict(adb="OTHER"))
                with self.assertRaises(Fault):
                    task.result(2)
                with self.assertRaises(Fault):
                    self.manage(row["id"], "approve_command")
            self.assertFalse(self.grants.commands)
            adb.assert_not_called()

    def test_independent_agent_ask_is_not_an_interactive_lease(self):
        self.b.configure(dict(agent_mode="ask", board="test", minutes=1440))
        self.assertTrue(self.b.status(remote=True)["agent_ask"])
        with self.assertRaises(Fault):
            self.b.dispatch("adb.console.open", dict(board="test", target="ADB1"), remote=True)
        self.b.cfg.update(port="COM12", hwid="fake")
        with ThreadPoolExecutor() as pool, patch.object(self.b, "serial", return_value={}) as serial:
            command = dict(board="test", text="help")
            future = pool.submit(self.b.dispatch, "serial.send", dict(command, raw=False, follow=False,
                                                                      no_eol=False, reboot=False), True)
            row = self.wait_review()
            self.assertEqual(row["target"], "COM12")
            self.assertEqual(json.loads(row["detail"]), {"text": "help"})
            self.manage(row["id"], "approve_command")
            future.result(2)
            self.assertEqual(serial.call_count, 1)
            future = pool.submit(self.b.dispatch, "serial.send", command, True)
            self.wait_review()
            self.b.configure(dict(agent_mode="read", minutes=0))
            with self.assertRaises(Fault):
                future.result(2)
            with self.assertRaises(Fault):
                self.b.dispatch("serial.send", command, remote=True)
            self.b.configure(dict(agent_mode="full", minutes=1440))
            self.b.dispatch("serial.send", command, remote=True)
            self.assertEqual(serial.call_count, 2)
            self.assertFalse(self.grants.command_summary())

    def test_ask_tracks_files_screen_deployment_independently(self):
        auth = self.issue("ask")
        device = FakeDeployment()
        with patch("boardduet.deployment.exchange", side_effect=device):
            self.call(auth, "deploy.submit", request_id="deploy", pick=device.pick)
        self.call(auth, "transfer.request", request_id="file", direction="pull", path="/tmp/boardduet/a", limit=32)
        self.call(auth, "screen.request", request_id="shot")
        grant = self.grants.grants[auth["id"]]
        with self.assertRaises(Fault):
            self.mode(auth, "ask", "full")
        for item in ("screen", "deployment", "file"):
            self.assertEqual(grant[item].row["state"], "pending")
            grant[item].until = 0
        self.call(auth, "doctor")
        for item in ("screen", "deployment", "file"):
            self.assertEqual(grant[item].row["state"], "expired")
        self.assertFalse(device.applied)
        self.mode(auth, "ask", "full")

    def test_combined_flash_run_keeps_plan_confirmation_and_high_risk_review(self):
        for scope, part in (("ask", "boot"), ("full", "uboot"), ("full", "boot")):
            with self.subTest(scope=scope, part=part):
                auth = self.issue(scope)
                sha = hashlib.sha256(b"img").hexdigest()
                upload = self.call(auth, "artifact.begin", size=3, sha256=sha)["upload"]
                if upload:
                    self.call(auth, "artifact.chunk", upload=upload, data="aW1n", offset=0)
                    self.call(auth, "artifact.finish", upload=upload)
                plan = self.call(auth, "flash.plan", mode="rockusb", parts=[part], images={part: sha})
                params = dict(plan=plan["plan_id"], request_id=plan["plan_id"]+"-test")
                with self.assertRaisesRegex(Fault, "确认本会话"):
                    self.call(auth, "flash.run", **params)
                if scope == "ask" or part == "uboot":
                    with self.assertRaisesRegex(Fault, "核对并执行"):
                        self.call(auth, "flash.run", **params, confirm=plan["plan_id"])
                    self.assertFalse(self.tools.writes)
                    self.manage(auth["id"], "revoke")
                    continue
                self.call(auth, "flash.run", **params, confirm=plan["plan_id"])
                for _ in range(150):
                    if not self.b.active:
                        break
                    time.sleep(.02)
                self.assertEqual(self.call(auth, "job.find", request_id=params["request_id"])["state"], "succeeded")
                self.assertEqual(len(self.tools.writes), 1)

    def test_proposal_does_not_inherit_auto_flash_and_requires_local_confirmation(self):
        auth = self.issue("propose")
        params = self.prepare(auth)
        with self.assertRaises(Fault):
            self.b.dispatch("flash.run", params, peer="shared")
        result = self.b.dispatch("flash.run", params)
        for _ in range(100):
            if not self.b.active:
                break
            time.sleep(.02)
        self.assertFalse(self.b.active)
        self.assertEqual(len(self.tools.writes), 1)
        self.assertEqual(self.call(auth, "job.get", job=result["job_id"])["state"], "succeeded")
        self.b.journal.add("system", "other job", "unrelated")
        logs = self.call(auth, "events", job=result["job_id"], after=0)
        self.assertIn("writing", str(logs))
        self.assertNotIn("other job", str(logs))
        self.assertTrue(all(e["job"] == result["job_id"] for e in logs["events"]))
        for job, session in [("", "cli"), ("unrelated", "cli"), (result["job_id"], "other")]:
            with self.assertRaises(Fault):
                self.call(auth, "events", job=job, session=session)
        with self.assertRaises(Fault):
            self.call(auth, "job.find", session="other", request_id=params["request_id"])

    def test_revoke_expire_and_cleanup_are_enforced_at_final_approval(self):
        self.b.cfg.update(agent_control=False, agent_parts=[], expires=0)
        for reason in ("revoke", "expires", "until"):
            auth = self.issue("propose")
            params = self.prepare(auth)
            key = auth["id"]
            self.call(auth, "artifact.begin", size=123, sha256="0"*64)
            if reason == "revoke":
                self.manage(key, "revoke")
            elif reason == "expires":
                self.grants.grants[key]["info"]["expires"] = 0
            else:
                self.grants.grants[key]["until"] = 0
            with self.assertRaises(Fault):
                self.b.dispatch("flash.run", params)
            with self.assertRaises(Fault):
                self.call(auth, "doctor")
            self.assertFalse(self.b.pending)
            self.assertFalse(self.b.storage.uploads)
            self.assertFalse(self.tools.writes)


@unittest.skipUnless(sys.platform == "linux", "Linux peer credentials")
class Broker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.b = Backend(Path(tmp.name), FakeTools())
        self.addCleanup(self.b.journal.db.close)
        self.b.cfg.update(board="test", adb="ADB1")
        self.host = self.enterContext(listener(self.b))
        self.path = self.b.state / "local.json"
        atomic_json(self.path, dict(port=self.host.server_port, token=self.host.secret))
        self.manager = Client(json.loads(self.path.read_text()), True, "test")

    def test_unenrolled_or_shared_account_or_public_profile_blocked(self):
        import pwd
        user = pwd.getpwuid(os.geteuid()).pw_name
        def code(user):
            return cli(self.b.state, "program", "request", "--station", "local", "--board", "test",
                       "--user", user, expected=2)["code"]
        self.assertEqual(code(user), "SETUP_REQUIRED")
        enroll(self.host)
        for name in (user, "root"):
            self.assertEqual(code(name), "UNSAFE_ACCOUNT")
        self.path.chmod(0o644)
        with patch("boardduet.program_bridge.program_uid", return_value=20001), self.assertRaises(ReplyError) as exc:
            self.manager.call("program.request", target="local", user="builder")
        self.assertEqual(exc.exception.response["code"], "UNSAFE_STATE")
        self.assertFalse(self.b.programs.grants)

    def test_old_service_unknown_program_command_is_not_a_binding_failure(self):
        with patch.object(self.host.stations, "program_targets", side_effect=Fault("WRONG_BOARD", "old server")):
            self.assertEqual(cli(self.b.state, "program", "targets", expected=2)["code"], "UPGRADE_REQUIRED")

    @patch("boardduet.program_bridge.program_uid", return_value=20001)
    def test_local_cli_peer_uid_handshake_and_no_profile_fallback(self, account):
        enroll(self.host)
        result = cli(self.b.state, "program", "request", "--station", "local", "--board", "test",
                     "--user", "builder", "--scope", "read")["result"]
        handle = result["handle"]
        self.assertNotIn("ticket", result)
        self.assertEqual(result["scope"], "read")
        self.assertEqual(cli(self.b.state, "program", "list")["result"][0]["id"], result["id"])
        def run(*args, expected=0):
            return cli(self.b.state, "--program", handle, "--board", "test", *args, remote=True, expected=expected)
        # Real peer credentials: the manager cannot use the program socket.
        self.assertEqual(run("doctor", expected=2)["code"], "WRONG_ACCOUNT")
        with patch("boardduet.program_bridge.peer_uid", return_value=20001):
            self.assertEqual(run("doctor", expected=2)["code"], "PENDING_APPROVAL")
            cli(self.b.state, "program", "approve", "--board", "test", "--id", result["id"])
            status = run("doctor")
            self.assertEqual(status["station"], "local")
            self.assertEqual(status["program_id"], result["id"])
            self.assertEqual(status["session"], "station-test")
            self.assertEqual(status["result"]["program"]["id"], result["id"])
            self.assertEqual(run("adb", "shell", "--", "uname", "-r", expected=2)["code"], "DENIED")
            cli(self.b.state, "program", "revoke", "--board", "test", "--id", result["id"])
            self.assertEqual(run("doctor", expected=2)["code"], "GRANT_EXPIRED")
        self.assertEqual(run("doctor", expected=2)["code"], "GRANT_EXPIRED")
        self.assertFalse(program_socket(handle).exists())
        for args in (["--program", ""], ["--program", handle, "--station", "local"],
                     ["--program", handle, "--program", handle]):
            self.assertEqual(cli(self.b.state, *args, "--board", "test", "doctor",
                                 remote=True, expected=2)["code"], "BAD_INPUT")

    @patch("boardduet.program_bridge.program_uid", return_value=20001)
    @patch("boardduet.program_bridge.peer_uid", return_value=20001)
    def test_new_cli_default_full_still_requires_initial_approval(self, peer, account):
        enroll(self.host)
        result = cli(self.b.state, "program", "request", "--station", "local", "--board", "test",
                     "--user", "builder")["result"]
        self.assertEqual(result["scope"], "full")
        self.assertEqual(result["minutes"], 0)
        self.assertIsNone(result["expires"])
        program = ProgramClient(result["handle"], "test")
        with self.assertRaises(ReplyError) as error:
            program.call("adb.version")
        self.assertEqual(error.exception.response["code"], "PENDING_APPROVAL")
        self.manager.call("program.approve", id=result["id"])
        self.assertEqual(program.call("adb.shell", args=["uname", "-r"])["result"]["text"], "6.1.test\n")
        with self.assertRaises(ReplyError):
            self.manager.call("program.mode", id=result["id"], mode="ask", **{"from": "full"})

    def test_single_file_upload_requires_proposal_and_cannot_run(self):
        if not os.geteuid():
            self.skipTest("Needs a non-root test runner")
        enroll(self.host)
        self.b.cfg.update(rockusb="123", agent_parts=["boot"], expires=time.time()+3600)
        image = self.b.state / "test.img"
        image.write_bytes(b"f" * 600000)
        # Only the mapping from the test account to an allowed UID is simulated.
        # Both endpoints verify the actual kernel credentials of the subprocess.
        with patch("boardduet.program_bridge.program_uid", return_value=os.geteuid()):
            info = self.manager.call("program.request", target="local", user="builder", scope="propose")["result"]
            self.manager.call("program.approve", id=info["id"])
            def run(*args, expected=0):
                return cli(self.b.state, "--program", info["handle"], "--board", "test", *args,
                           remote=True, expected=expected)
            self.assertEqual(run("adb", "push", str(image), "/tmp/other", expected=2)["code"], "DENIED")
            self.assertFalse(list(self.b.storage.root.iterdir()))
            plan = run("flash", "plan", "--mode", "rockusb", "--parts", "boot",
                       "--image", "boot="+str(image))["result"]
            self.assertEqual(plan["images"]["boot"]["artifact_id"], hashlib.sha256(image.read_bytes()).hexdigest())
            args = ("--request-id", "req-1", "--plan", plan["plan_id"])
            self.assertEqual(run("flash", "request", *args)["result"]["state"], "pending")
            self.assertEqual(run("flash", "run", *args, expected=2)["code"], "DENIED")
            self.assertEqual(run("flash", "withdraw", *args)["result"]["state"], "withdrawn")
            self.assertFalse(self.b.run.writes)

    @patch("boardduet.program_bridge.program_uid", return_value=20001)
    def test_socket_setup_failure_leaves_no_pending_or_usable_grant(self, account):
        enroll(self.host)
        with patch("boardduet.program_bridge.program_socket", side_effect=ValueError("unavailable")):
            with self.assertRaises(ReplyError):
                self.manager.call("program.request", target="local", user="builder")
        self.assertFalse(self.b.programs.summary())
        self.assertFalse(self.host.stations.program_bridge.sockets)


@unittest.skipUnless(sys.platform == "linux", "Simulated Linux compile host")
class StationPrograms(SSHFixture):
    async def test_shared_board_requires_its_own_approval_and_disconnect_invalidates(self):
        server, desktop = self.start_server()
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1", agent_control=True, expires=time.time()+3600)
        self.server_board.cfg.update(board=self.b.cfg["board"])
        alias = self.b.cfg["board"]
        await asyncio.to_thread(enroll, server)
        await asyncio.to_thread(enroll, desktop)
        self.link.dispatch("station.connect", dict(self.cfg, share=True))
        await self.wait("online")
        target = server.stations.status()["devices"][0]["id"]
        peer = Client(server.stations.peer(target), board=alias)
        local = Client(dict(port=desktop.server_port, token=desktop.secret), True, alias)
        compiler = Client(dict(port=server.server_port, token=server.secret), True, alias)
        with patch("boardduet.program_bridge.program_uid", return_value=20001), \
                patch("boardduet.program_bridge.peer_uid", return_value=20001):
            reply = await asyncio.to_thread(compiler.call, "program.request", target=target, user="builder", scope="version")
            info = reply["result"]
            self.assertNotIn("ticket", str(reply))
            program = ProgramClient(info["handle"], alias)
            self.assertFalse(self.server_board.programs.grants)
            self.assertIn(info["id"], self.b.programs.grants)
            for caller in (compiler, peer):
                with self.assertRaises(ReplyError):
                    await asyncio.to_thread(caller.call, "program.approve", id=info["id"])
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(program.call, "doctor")
            await asyncio.to_thread(local.call, "program.approve", id=info["id"])
            for action in ("adb.shell", "flash.run", "program.request", "program.approve"):
                with self.assertRaises(ReplyError):
                    await asyncio.to_thread(program.call, action)
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(program.call, "doctor", board="wrong")
            self.assertEqual((await asyncio.to_thread(program.call, "adb.version"))["result"]["text"], "6.1.test\n")
            with self.assertRaises(ReplyError) as exc:
                await asyncio.to_thread(program.call, "adb.version")
            self.assertEqual(exc.exception.response["code"], "ALREADY_USED")
            with patch.object(server.stations, "peer", return_value=server.stations.peer(target).copy()):
                with self.assertRaises(ReplyError) as exc:
                    await asyncio.to_thread(program.call, "doctor")
                self.assertEqual(exc.exception.response["code"], "STATION_OFFLINE")
            self.link.dispatch("station.disconnect", {})
            await self.wait("idle")
            self.assertFalse(self.b.programs.grants)
            with self.assertRaises(ReplyError) as exc:
                await asyncio.to_thread(program.call, "doctor")
            self.assertIn(exc.exception.response["code"], ("GRANT_EXPIRED", "STATION_OFFLINE"))
            self.assertFalse(self.server_board.programs.grants)
