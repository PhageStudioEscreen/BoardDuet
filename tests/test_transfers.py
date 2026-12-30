"""Exercise the device stream, one-shot approval, immutable receipts and CLI independently."""
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from boardduet import adb_files
from boardduet.backend import Backend
from boardduet.core import ROOT, Fault, atomic_json
from boardduet.storage import CHUNK
from tests.fakes import FakeFiles, FakeTools
from tests.fixtures import enroll, listener
from tests.test_programs import request
from tests.test_station_cli import cli


REMOTE = "/tmp/boardduet/frame.bin"
SHA = hashlib.sha256(FakeFiles.data).hexdigest()


@unittest.skipUnless(sys.platform == "linux", "Linux board shell simulation")
class BinaryStream(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.dir = root / "device"
        self.path = root / "snapshot"
        self.tool = root / "adb"
        self.row = dict(target="TEST", direction="pull", path=REMOTE, limit=len(FakeFiles.data))
        self.cancel = threading.Event()
        self.script("""import os, shlex, sys
assert sys.argv[1:7] == ["-s","TEST","shell","-T","-e","none"]
device = os.path.dirname(os.path.abspath(__file__))+"/device"
command = sys.argv[7].replace("dir=/tmp/boardduet;", "dir="+shlex.quote(device)+";")
print("adb warning on stderr",file=sys.stderr)
os.execv("/bin/sh", ["sh", "-c", command])
""")

    def script(self, code):
        self.tool.write_text("#!/usr/bin/env python3\n" + code)
        self.tool.chmod(0o700)

    def exchange(self, **params):
        return adb_files.exchange(self.tool, dict(self.row, **params), self.path, self.cancel)

    def test_fixed_device_recipes_binary_exact_and_no_overwrite(self):
        self.path.write_bytes(FakeFiles.data)
        push = dict(direction="push", size=len(FakeFiles.data), sha256=SHA)
        self.assertEqual(self.exchange(**push), (len(FakeFiles.data), SHA))
        self.assertEqual((self.dir / "frame.bin").read_bytes(), FakeFiles.data)
        with self.assertRaises(Fault) as exc:
            self.exchange(**push)
        self.assertEqual(exc.exception.code, "DESTINATION_EXISTS")
        with self.assertRaises(Fault):
            self.exchange(**dict(push, path="/tmp/boardduet/different", sha256="0"*64))
        self.assertEqual(list(self.dir.iterdir()), [self.dir / "frame.bin"])
        self.path.unlink()
        self.assertEqual(self.exchange(), (len(FakeFiles.data), SHA))
        self.assertEqual(self.path.read_bytes(), FakeFiles.data)

    @patch.object(adb_files, "_WINDOWS", True)
    def test_windows_text_mode_round_trip_every_byte_and_padding(self):
        self.script("""import os, shlex, subprocess, sys
device = os.path.dirname(os.path.abspath(__file__))+"/device"
command = sys.argv[7].replace("dir=/tmp/boardduet;", "dir="+shlex.quote(device)+";")
data = sys.stdin.buffer.read().split(bytes([26]), 1)[0]
proc = subprocess.run(["/bin/sh", "-c", command], input=data, stdout=-1)
sys.stdout.buffer.write(proc.stdout.replace(b'\\n', b'\\r\\n'))
sys.exit(proc.returncode)
""")
        for extra in range(3):
            data = bytes(range(256))*385 + b"X"*extra
            digest = hashlib.sha256(data).hexdigest()
            self.path.write_bytes(data)
            self.assertEqual(self.exchange(direction="push", limit=len(data), size=len(data), sha256=digest),
                             (len(data), digest))
            self.path.unlink()
            self.assertEqual(self.exchange(limit=len(data)), (len(data), digest))
            self.assertEqual(self.path.read_bytes(), data)
            (self.dir/"frame.bin").unlink()

    def test_reject_device_links_directory_size_and_non_private_folder(self):
        self.dir.mkdir(mode=0o700)
        source = self.dir / "frame.bin"
        other = self.dir / "elsewhere"
        other.write_bytes(b"not for export")
        source.symlink_to(other)
        with self.assertRaises(Fault):
            self.exchange()
        source.unlink()
        os.link(other, source)
        with self.assertRaises(Fault):
            self.exchange()
        source.unlink()
        source.mkdir()
        with self.assertRaises(Fault):
            self.exchange()
        source.rmdir()
        source.write_bytes(b"abc")
        with self.assertRaises(Fault):
            self.exchange(limit=2)
        self.dir.chmod(0o755)
        with self.assertRaises(Fault):
            self.exchange()
        self.assertFalse(self.path.exists())

    def test_short_long_corrupt_timeout_and_process_failure(self):
        header = b"BD1 3 "+hashlib.sha256(b"abc").hexdigest().encode()+b"\n"
        for body, status in [(b"ab", 0), (b"abcd", 0), (b"xbc", 0), (b"abc", 1)]:
            self.script(f"import sys\nsys.stdout.buffer.write({header+body!r})\nsys.exit({status})")
            with self.assertRaises(Fault):
                self.exchange()
            self.path.unlink(missing_ok=True)
        self.script("import time\ntime.sleep(10)")
        with patch.object(adb_files, "TIMEOUT", .12), self.assertRaises(Fault) as exc:
            self.exchange()
        self.assertEqual(exc.exception.code, "TIMEOUT")


class FileAuthority(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.files = FakeFiles()
        self.b = Backend(Path(tmp.name), FakeTools(), file_runner=self.files)
        self.addCleanup(self.b.journal.db.close)
        self.addCleanup(self.b.programs.clear)
        self.b.cfg.update(adb="ADB1", board="test", agent_control=True, expires=time.time()+3600)
        self.auth = self.issue("files")

    def issue(self, scope, uid=20001):
        reply = self.b.programs.open(request("test", scope, uid=uid), "compiler")
        key = reply["info"]["id"]
        self.b.programs.manage("program.approve", dict(id=key, board="test"))
        return dict(id=key, ticket=reply["ticket"])

    def call(self, action, session="qa", auth=None, **params):
        body = dict(v=1, session=session, action=action, params=dict(board="test", **params))
        return self.b.programs.rpc("program.invoke", dict(auth or self.auth, request=body))

    def create(self, request_id="r1", push=False, approve=False):
        spec = (dict(direction="push", size=3, sha256=hashlib.sha256(b"abc").hexdigest())
                if push else dict(direction="pull", limit=2000000))
        row = self.call("transfer.request", request_id=request_id, path=REMOTE, **spec)
        key = dict(request_id=request_id, job=row["job_id"])
        if approve:
            self.decide(key)
        return key

    def decide(self, key, approve=True):
        return self.b.programs.manage("program.approve_file" if approve else "program.reject_file",
                                      dict(key, id=self.auth["id"], board="test"))

    def wait(self):
        worker = self.b.programs.worker
        if worker:
            worker.join(3)
            self.assertFalse(worker.is_alive())

    def assert_clean(self):
        self.assertFalse(list(self.b.storage.exchange.iterdir()))
        self.assertFalse(list(self.b.storage.root.iterdir()))
        self.assertFalse(self.b.storage.uploads or self.b.storage.exports)

    def test_denies_before_approval_and_wrong_request_session_or_source(self):
        for scope in ("read", "propose", "version"):
            with self.assertRaises(Fault):
                self.call("transfer.request", auth=self.issue(scope), path=REMOTE, direction="pull",
                          limit=1024, request_id="other")
        for path in ("/etc/passwd", "/tmp/boardduet/foo/bar", REMOTE+"/..", REMOTE+";ls",
                     REMOTE+"\n", "/tmp/boardduet/..", "/tmp/boardduet/.incoming-secret"):
            with self.assertRaises(Fault):
                self.call("transfer.request", path=path, direction="pull", limit=10000, request_id="other")
        for limit in (0, True, -1, adb_files.MAX_BYTES+1):
            with self.assertRaises(Fault):
                self.call("transfer.request", path=REMOTE, direction="pull", limit=limit, request_id="other")
        key = self.create()
        self.assertEqual(key, self.create())
        with self.assertRaises(Fault):
            self.call("adb.pull", **key)
        with self.assertRaises(Fault):
            self.decide(dict(key, job="other"))
        with self.assertRaises(Fault):
            self.call("transfer.request", path=REMOTE+".other", direction="pull", limit=2000000, request_id="r1")
        with self.assertRaises(Fault):
            self.call("program.approve_file", **key)
        with self.assertRaises(Fault):
            self.b.dispatch("job.find", dict(request_id="r1"), peer="server")
        self.decide(key, False)
        self.assertEqual(self.call("job.find", request_id="r1")["state"], "rejected")
        with self.assertRaises(Fault):
            self.decide(key)
        with self.assertRaises(Fault):
            self.call("adb.pull", **key)
        self.assertFalse(self.files.calls)
        self.assert_clean()

    def test_one_reader_no_cache_offset_replay_or_cross_session_access(self):
        key = self.create(approve=True)
        with self.assertRaises(Fault):
            self.call("adb.push", **key)
        with self.assertRaises(Fault):
            self.call("adb.pull", path="/tmp/boardduet/other", **key)
        self.call("adb.pull", **key)
        self.wait()
        other = self.issue("files", uid=20002)
        for args in [dict(session="other"), dict(auth=other)]:
            for action, params in [("transfer.read", dict(key, offset=0)), ("job.get", dict(job=key["job"])),
                                   ("job.find", dict(request_id="r1")), ("events", dict(job=key["job"]))]:
                with self.assertRaises(Fault):
                    self.call(action, **params, **args)
        with self.assertRaises(Fault):
            self.call("artifact.read", artifact_id=SHA, offset=0)
        first = self.call("transfer.read", **key, offset=0)
        self.assertEqual(first["offset"], CHUNK)
        with self.assertRaises(Fault):
            self.call("transfer.read", **key, offset=0)
        with self.assertRaises(Fault):
            self.call("transfer.finish", **key, size=len(FakeFiles.data), sha256=SHA)
        with self.assertRaises(Fault):
            self.call("adb.pull", **key)
        self.b.configure(dict(adb="OTHER"))
        with self.assertRaises(Fault):
            self.call("transfer.read", **key, offset=CHUNK)
        self.assertEqual(self.b.dispatch("job.find", {"request_id":"r1"})["state"], "invalidated")
        self.assert_clean()

    def test_offline_device_before_publication_disposes_the_snapshot(self):
        key = self.create(approve=True)
        self.call("adb.pull", **key)
        self.wait()
        offset = 0
        while offset < len(self.files.data):
            offset = self.call("transfer.read", **key, offset=offset)["offset"]
        self.b.run.adb = ""
        with self.assertRaises(Fault) as exc:
            self.call("transfer.finish", **key, size=offset, sha256=SHA)
        self.assertEqual(exc.exception.code, "TARGET_MISMATCH")
        self.assertEqual(self.call("job.find", request_id="r1")["state"], "failed")
        self.assert_clean()

    def test_push_bad_hash_expiry_and_simultaneous_commits(self):
        key = self.create(push=True, approve=True)
        self.call("adb.push", **key)
        self.call("transfer.chunk", **key, offset=0, data="eHl6")
        with self.assertRaises(Fault):
            self.call("transfer.commit", **key)
        self.assert_clean()
        key = self.create("r2", push=True, approve=True)
        self.call("adb.push", **key)
        self.b.programs.grants[self.auth["id"]]["file"].idle = 0
        self.b.prune_plans()
        self.assertEqual(self.call("job.find", request_id="r2")["state"], "expired")
        self.assert_clean()
        self.assertFalse(self.files.calls)
        key = self.create("r3", push=True, approve=True)
        self.call("adb.push", **key)
        self.call("transfer.chunk", **key, offset=0, data="YWJj")
        def commit(_):
            try:
                return self.call("transfer.commit", **key)["state"]
            except Fault as exc:
                return exc.code
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(commit, range(2)), ["writing", "BAD_UPLOAD"])
        self.wait()
        self.assertEqual(self.files.written, [b"abc"])
        self.assertEqual(self.call("job.find", request_id="r3")["state"], "succeeded")
        self.assertEqual(key, self.create("r3", push=True))
        with self.assertRaises(Fault):
            self.call("adb.push", **key)
        self.assert_clean()

    def test_revoke_interrupts_device_operation_and_never_replays_unknown_write(self):
        started = threading.Event()
        def wait(tool, row, path, cancelled):
            started.set()
            cancelled.wait(3)
            raise Fault("INTERRUPTED", "cancelled")
        self.b.file_runner = wait
        key = self.create(push=True, approve=True)
        self.call("adb.push", **key)
        self.call("transfer.chunk", **key, offset=0, data="YWJj")
        self.call("transfer.commit", **key)
        self.assertTrue(started.wait(2))
        with self.assertRaisesRegex(Fault, "传输"):
            self.b.dispatch("adb.shell", dict(board="test", args=["uname"]))
        self.b.programs.manage("program.revoke", dict(board="test", id=self.auth["id"]))
        self.wait()
        self.assert_clean()
        self.assertEqual(self.b.dispatch("job.find", dict(request_id="r1"))["state"], "unknown")
        self.auth = self.issue("files")
        with self.assertRaisesRegex(Fault, "请求号"):
            self.create(push=True)

    def test_restart_keeps_receipt_but_discards_incomplete_data(self):
        key = self.create(approve=True)
        self.call("adb.pull", **key)
        self.wait()
        self.assertTrue(list(self.b.storage.exchange.iterdir()))
        self.b.journal.save_operation(dict(job_id="prior-write", request_id="unconfirmed", state="writing",
                                      owner="program", board="test", direction="push", kind="transfer"))
        fresh = Backend(self.b.state, FakeTools())
        self.addCleanup(fresh.journal.db.close)
        self.assertEqual(fresh.dispatch("job.find", dict(request_id="r1"))["state"], "invalidated")
        self.assertEqual(fresh.dispatch("job.find", dict(request_id="unconfirmed"))["state"], "unknown")
        self.assertFalse(fresh.journal.recent())
        self.assert_clean()

    def test_no_file_transfer_without_free_space_or_after_timeout(self):
        key = self.create(approve=True)
        with patch.object(self.b.storage, "require_space", side_effect=Fault("NO_SPACE", "full")):
            with self.assertRaises(Fault):
                self.call("adb.pull", **key)
        self.assertEqual(self.call("job.find", request_id="r1")["code"], "NO_SPACE")
        key = self.create("timeout")
        self.b.programs.grants[self.auth["id"]]["file"].until = 0
        with self.assertRaises(Fault):
            self.decide(key)
        self.assertEqual(self.call("job.find", request_id="timeout")["state"], "expired")
        self.assertFalse(self.files.calls)
        self.assert_clean()


@unittest.skipUnless(sys.platform == "linux", "Linux program client")
class LocalCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.files = FakeFiles()
        self.b = Backend(self.home, FakeTools(), file_runner=self.files)
        self.b.cfg.update(board="test", adb="ADB1")
        self.addCleanup(self.b.journal.db.close)
        self.host = self.enterContext(listener(self.b))
        enroll(self.host)
        atomic_json(self.home/"local.json", dict(port=self.host.server_port, token=self.host.secret))
        self.enterContext(patch("boardduet.program_bridge.program_uid", return_value=20001))
        self.enterContext(patch("boardduet.program_bridge.peer_uid", return_value=20001))
        self.info = cli(self.home, "program", "request", "--station", "local", "--board", "test",
                        "--user", "builder", "--scope", "files")["result"]
        cli(self.home, "program", "approve", "--id", self.info["id"], "--board", "test")
        self.args = ("--program", self.info["handle"], "--board", "test")

    def invoke(self, *args, expected=0):
        return cli(self.home, *self.args, *args, remote=True, expected=expected)

    def approve(self, row):
        cli(self.home, "program", "approve-file", "--id", self.info["id"], "--board", "test",
            "--job-id", row["job_id"], "--request-id", row["request_id"])

    def test_same_file_round_trip_receipt_and_no_duplicate_push(self):
        dest = self.home/"from-board.bin"
        pull = ("adb", "pull", REMOTE, str(dest), "--request-id", "read-1")
        self.approve(self.invoke(*pull, "--submit-only")["result"])
        self.assertFalse(dest.exists() or self.files.calls)
        row = self.invoke(*pull)["result"]
        self.assertEqual((row["state"], row["size"], row["sha256"]), ("succeeded", len(self.files.data), SHA))
        self.assertEqual(dest.read_bytes(), self.files.data)
        self.assertEqual(dest.stat().st_mode & 0o077, 0)
        self.assertEqual(self.invoke(*pull, expected=2)["code"], "CLIENT_ERROR")
        push = ("adb", "push", str(dest), REMOTE+".new", "--request-id", "write-1")
        self.approve(self.invoke(*push, "--submit-only")["result"])
        dest.write_bytes(b"changed")
        self.assertEqual(self.invoke(*push, expected=2)["code"], "REQUEST_CONFLICT")
        dest.write_bytes(self.files.data)
        receipt = self.invoke(*push)["result"]
        self.assertEqual(self.invoke(*push)["result"], receipt)
        self.assertEqual(self.invoke("job", "find", "--request-id", "write-1")["result"], receipt)
        logs = self.invoke("job", "logs", receipt["job_id"])["result"]["events"]
        self.assertTrue(all(e["job"] == receipt["job_id"] for e in logs))
        self.assertTrue(logs)
        watch = subprocess.run([sys.executable, ROOT/"rkctl_remote.py", *self.args, "--session", "station-test",
                                "job", "watch", receipt["job_id"], "--jsonl"], capture_output=True, timeout=5)
        self.assertEqual(watch.returncode, 0, watch.stdout)
        history = [json.loads(line) for line in watch.stdout.splitlines()]
        self.assertEqual(history[:-1], logs)
        self.assertEqual(history[-1]["result"], receipt)
        self.assertEqual(self.files.written, [self.files.data])
        self.assertEqual(self.files.calls, ["pull", "push"])
        self.assertFalse(list(self.b.storage.exchange.iterdir()) or list(self.b.storage.root.iterdir()))

    def test_client_cleans_corrupted_download_and_aborts_wait(self):
        dest = self.home/"result.bin"
        pull = ("adb", "pull", REMOTE, str(dest), "--request-id", "read-2")
        self.assertEqual(self.invoke(*pull, "--timeout", ".1", expected=2)["code"], "TIMEOUT")
        self.assertFalse(self.files.calls)
        self.assertEqual(self.invoke("job", "find", "--request-id", "read-2")["result"]["state"], "cancelled")
        pull = (*pull[:-1], "read-3")
        self.approve(self.invoke(*pull, "--submit-only")["result"])
        original = self.b.programs.rpc
        def corrupt(action, p, parent=None):
            r = original(action, p, parent)
            if "data" in r:
                r["data"] = base64.b64encode(b"!"*len(base64.b64decode(r["data"]))).decode()
            return r
        with patch.object(self.b.programs, "rpc", corrupt):
            self.assertEqual(self.invoke(*pull, expected=2)["code"], "CLIENT_ERROR")
        self.assertFalse(dest.exists() or list(self.home.glob("*.part")) or list(self.b.storage.exchange.iterdir()))

    def test_lost_begin_reply_does_not_leave_an_upload_or_block_new_request(self):
        src = self.home/"input.bin"
        src.write_bytes(b"payload")
        args = ("adb", "push", str(src), REMOTE, "--request-id", "lost-begin")
        self.approve(self.invoke(*args, "--submit-only")["result"])
        real = self.b.programs.rpc

        def lose_start(action, p, parent=None):
            result = real(action, p, parent)
            if p.get("request", {}).get("action") == "adb.push":
                raise OSError("start acknowledgement lost")
            return result

        with patch.object(self.b.programs, "rpc", lose_start):
            self.invoke(*args, expected=2)
        receipt = self.invoke("job", "find", "--request-id", "lost-begin")["result"]
        self.assertEqual(receipt["state"], "cancelled")
        self.assertFalse(self.b.storage.uploads or list(self.b.storage.exchange.iterdir()) or self.files.calls)
        self.assertEqual(self.invoke(*args[:-1], "fresh", "--submit-only")["result"]["state"], "pending")

    def test_intermediate_reply_must_stay_on_original_station_and_session(self):
        bridge = self.host.stations.program_bridge
        original = bridge.reply
        for field, value in (("station", "shared-"+"a"*64), ("program_id", "0"*32), ("session", "other")):
            dest = self.home/field
            args = ("adb", "pull", REMOTE, str(dest), "--request-id", field)
            self.approve(self.invoke(*args, "--submit-only")["result"])

            def mismatch(*a):
                reply = original(*a)
                if "data" in reply.get("result", {}):
                    reply[field] = value
                return reply

            with patch.object(bridge, "reply", mismatch):
                self.invoke(*args, expected=2)
            self.assertFalse(dest.exists())
            self.assertEqual(self.invoke("job", "find", "--request-id", field)["result"]["state"], "cancelled")

    def test_lost_commit_reply_only_checks_existing_job(self):
        src = self.home/"input.bin"
        src.write_bytes(self.files.data)
        push = ("adb", "push", str(src), REMOTE, "--request-id", "lost")
        self.approve(self.invoke(*push, "--submit-only")["result"])
        real = self.b.programs.rpc
        actions = []
        def lost(action, p, parent=None):
            reply = real(action, p, parent)
            operation = p.get("request", {}).get("action")
            actions.append(operation)
            if operation == "transfer.commit" or (operation == "job.find" and "transfer.commit" in actions):
                raise OSError("lost reply")
            return reply
        with patch.object(self.b.programs, "rpc", lost):
            self.assertEqual(self.invoke(*push, expected=2)["code"], "RESULT_UNKNOWN")
        self.assertEqual(actions[actions.index("transfer.commit"):], ["transfer.commit", "job.find"])
        worker = self.b.programs.worker
        if worker:
            worker.join(3)
        self.assertEqual(self.invoke("job", "find", "--request-id", "lost")["result"]["state"], "succeeded")
        self.assertEqual(self.invoke(*push)["result"]["state"], "succeeded")
        self.assertEqual(self.files.written, [self.files.data])

    def test_lost_ack_recovers_by_request_id_and_never_resubmits(self):
        src = self.home/"safe.bin"
        src.write_bytes(b"abc")
        push = ("adb", "push", str(src), REMOTE, "--request-id", "recover")
        row = self.invoke(*push, "--submit-only")["result"]
        self.approve(row)
        real = self.b.programs.rpc
        def lose_ack(action, p, parent=None):
            reply = real(action, p, parent)
            if p.get("request", {}).get("action") == "transfer.commit":
                raise OSError("no reply")
            return reply
        with patch.object(self.b.programs, "rpc", lose_ack):
            result = self.invoke(*push)["result"]
        self.assertEqual(result["job_id"], row["job_id"])
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(self.files.written, [b"abc"])
