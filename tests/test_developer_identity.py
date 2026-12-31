"""Only temporary developer keys and a disposable PGS device root are used here."""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
import sys
from unittest.mock import Mock, patch

from boardduet import developer_identity as di, identity_files, registration, signing
from boardduet.backend import Backend
from boardduet.core import Fault
from rkctl_remote import Client, ReplyError
from tests.fakes import FakeTools
from tests.fixtures import enroll, listener
from tests.test_workstation import request


class DeveloperIdentityTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)))
        self.board = Backend(self.home, FakeTools())
        self.addCleanup(self.board.journal.db.close)
        self.addCleanup(self.board.programs.clear)
        self.board.cfg.update(board="desk",adb="ADB1")
        self.server = self.enterContext(listener(self.board))
        self.token = enroll(self.server)
        self.store = self.server.developer_identity
        self.assertTrue(self.store.folder.is_relative_to(self.home))
        self.backup = self.home/"backup.bdidentity"
        self.picker = self.enterContext(patch.object(di,"choose_backup",return_value=self.backup))
        self.fp = ""

    def call(self,op,token=None,**params):
        data=dict(op=op,board="desk",adb="ADB1",fingerprint=self.fp)
        data.update(params)
        row=request(self.server.server_port,"ui.identity",token or self.token,params=data)
        self.assertNotIn("PRIVATE KEY",json.dumps(row))
        return row

    def run_op(self,op,**params):
        row=self.call(op,**params)
        self.assertTrue(row["ok"],row)
        return row["result"]

    def create(self):
        self.fp=self.run_op("create",confirm=True)["fingerprint"]

    def test_owner_only_no_implicit_claim_or_rotation(self):
        self.assertFalse(self.run_op("status")["linked"])
        self.assertFalse(self.store.key_path.exists())
        with self.assertRaises(ReplyError):
            Client(dict(port=self.server.server_port,token=self.server.secret),True,"desk").call("ui.identity",op="status")
        self.assertEqual(self.call("create")["code"],"CONFIRM_REQUIRED")
        self.store.folder.mkdir(mode=0o700,parents=True)
        di.write_new(self.store.key_path,di.private_bytes(di.Ed25519PrivateKey.generate()))
        status=self.run_op("status")
        self.fp=status["fingerprint"]
        self.assertFalse(status["linked"])
        with self.assertRaises(Fault):
            self.store.signing_key()
        self.assertTrue(self.run_op("link",confirm=True)["linked"])
        self.server.auth.account["login"]="AnotherName"
        self.assertEqual(self.run_op("status")["fingerprint"],self.fp)
        self.server.auth.account["id"]+=1
        self.assertEqual(self.call("backup",confirm=True)["code"],"IDENTITY_OWNER")
        with self.assertRaises(Fault):
            self.store.signing_key()

    def test_backup_and_recovery_revalidate_before_writing(self):
        self.create()
        public=self.run_op("application",confirm=True)["public_key"]
        self.run_op("backup",confirm=True)
        self.assertEqual(self.call("backup",confirm=True)["code"],"EXISTS")
        previous=self.fp
        raw=self.backup.read_bytes()
        self.store.key_path.unlink()
        self.fp=""
        self.assertEqual(self.run_op("status")["previous"],previous)
        with self.assertRaises(Fault):
            self.store.signing_key()
        self.assertEqual(self.call("create",confirm=True)["code"],"KEY_CHANGED")
        review=self.run_op("preview",confirm=True)
        self.assertEqual(review["digest"],previous)
        self.backup.write_text("{}")
        self.assertFalse(self.call("restore",confirm=True,review=review["review"])["ok"])
        self.assertFalse(self.store.key_path.exists())
        self.backup.write_bytes(raw)
        self.assertEqual(self.call("restore",confirm=True,review=review["review"])["code"],"STALE_REQUEST")
        review=self.run_op("preview",confirm=True)
        restored=self.run_op("restore",confirm=True,review=review["review"])
        self.assertEqual(restored["fingerprint"],previous)
        self.assertEqual(di.fingerprint(self.store.signing_key()),previous)
        self.fp=restored["fingerprint"]
        self.assertEqual(self.run_op("application",confirm=True)["public_key"],public)

    def test_application_bound_to_github_and_local_key_only(self):
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.serialization import load_der_public_key
        self.create()
        self.assertEqual(self.call("application")["code"],"CONFIRM_REQUIRED")
        self.assertEqual(self.call("application",confirm=True,login="spoof")["code"],"BAD_INPUT")
        self.assertEqual(self.call("application",confirm=True,fingerprint="0"*64)["code"],"KEY_CHANGED")
        data=self.run_op("application",confirm=True)
        self.assertEqual(set(data),{"format","github_id","login","public_key","signature","fingerprint"})
        self.assertEqual((data["login"],data["github_id"],data["fingerprint"]),("TestUser","42",self.fp))
        signature=base64.b64decode(data.pop("signature"))
        key=load_der_public_key(base64.b64decode(data["public_key"]))
        key.verify(signature,registration.canonical(data))
        for field in ("login","github_id","fingerprint","format"):
            with self.subTest(field=field), self.assertRaises(InvalidSignature):
                key.verify(signature,registration.canonical(dict(data,**{field:"changed"})))
        self.assertFalse(self.board.run.writes)

    @unittest.skipUnless(sys.platform=="linux","Linux SSH worker")
    def test_linux_registration_worker_never_exports_or_creates_a_private_key(self):
        user=self.server.auth.account
        def run(expected=""):
            body=json.dumps(dict(user=user,expected=expected,official=di.OFFICIAL)).encode()
            result=subprocess.check_output([sys.executable,"-I","-B",registration.__file__],input=body)
            self.assertNotIn(b"PRIVATE KEY",result)
            return json.loads(result)
        self.assertEqual(run(),dict(error="COMPILER_KEY"))
        self.assertFalse(self.store.key_path.exists())
        self.create()
        self.assertNotIn("signature",run())
        self.assertEqual(run("0"*64),dict(error="KEY_CHANGED"))
        self.assertEqual(run(self.fp),self.run_op("application",confirm=True))
        self.store.key_path.chmod(0o644)
        self.assertEqual(run(self.fp),dict(error="COMPILER_KEY"))

    def test_cross_account_backup_and_changed_backup_blocked(self):
        self.create()
        self.run_op("backup",confirm=True)
        raw=json.loads(self.backup.read_bytes())
        self.backup.write_text(json.dumps(dict(raw,github_id="111111")))
        self.assertEqual(self.call("preview",confirm=True)["code"],"IDENTITY_OWNER")
        self.backup.write_text(json.dumps(dict(raw,fingerprint="0"*64)))
        self.assertEqual(self.call("preview",confirm=True)["code"],"BAD_BACKUP")
        other=di.Ed25519PrivateKey.generate()
        self.backup.write_bytes(self.store._backup(other))
        preview=self.run_op("preview",confirm=True)
        self.assertEqual(self.run_op("status")["fingerprint"],self.fp)
        self.run_op("restore",confirm=True,review=preview["review"])
        self.assertEqual(di.fingerprint(self.store.signing_key()),di.fingerprint(other))
        old,=self.store.folder.glob("previous-*.bdidentity")
        self.assertEqual(di.fingerprint(self.store._load(old)),self.fp)

    def test_trust_review_bound_to_session_device_and_fingerprint(self):
        self.create()
        probe=dict(state="missing",fingerprint=self.fp,revision="b"*64,apps=[],system=[],granted=[],systems=[])
        with patch.object(signing,"_exchange",return_value=probe) as exchange:
            review=self.run_op("check")["review"]
            self.assertNotIn("confirm",exchange.call_args.args[-1])
            self.assertFalse(self.call("trust",token=enroll(self.server),confirm=True,review=review)["ok"])
            self.board.cfg.update(adb="ADB2")
            self.assertFalse(self.call("trust",confirm=True,adb="ADB2",review=review)["ok"])
            self.board.cfg.update(adb="ADB1")
            self.assertFalse(self.call("trust",confirm=True,review=review)["ok"])
            exchange.assert_called_once()

    def test_compiler_link_only_records_proven_fingerprint(self):
        row=dict(fingerprint="a"*64,state="missing")
        self.assertFalse(self.store.compiler_link(row))
        with self.assertRaises(Fault):
            self.store.compiler_link(row,row["fingerprint"])
        row.update(state="trusted")
        with self.assertRaises(Fault):
            self.store.compiler_link(row,"b"*64)
        self.assertTrue(self.store.compiler_link(row,row["fingerprint"]))
        self.assertTrue(self.store.compiler_link(row))
        self.assertFalse(self.store.key_path.exists())
        self.server.auth.account["id"]+=1
        self.assertFalse(self.store.compiler_link(row))
        with self.assertRaises(Fault):
            self.store.compiler_link(row,row["fingerprint"])

    @unittest.skipUnless(os.getenv("ESCREEN_TEST_CLI"),"requires EScreen package manager")
    def test_proof_and_enrollment_real_package_manager(self):
        self.create()
        root=self.home/"device"
        (root/"usr/lib/pgs/apps").mkdir(parents=True)
        def device(op,p):
            self.assertEqual((op,p["args"][:3]),("shell",["/usr/bin/pgs-pkg","source","developer"]))
            cli=Path(os.environ["ESCREEN_TEST_CLI"]).with_name("pgs-pkg")
            return dict(text=subprocess.check_output([cli,"--root",root,*p["args"][1:]],text=True))
        with patch.object(self.board,"adb",side_effect=device):
            status=self.run_op("check")
            self.assertEqual(status["state"],"missing")
            config=root/"etc/pgs/sources.json"
            self.assertFalse(config.exists())
            trusted=self.run_op("trust",confirm=True,review=status["review"])
            self.assertEqual(trusted["state"],"trusted")
            saved=config.read_bytes()
            self.assertNotIn(b"PRIVATE KEY",saved)
            self.assertEqual(self.run_op("check")["state"],"trusted")
            self.assertEqual(config.read_bytes(),saved)
            self.assertFalse(self.board.programs.grants)

    @unittest.skipUnless(os.getenv("ESCREEN_TEST_CLI"),"requires published PGS CLI")
    def test_only_pinned_signing_files(self):
        root=Path(os.environ["ESCREEN_TEST_CLI"]).resolve().parents[1]
        artifacts=Mock()
        def extract():
            artifacts.execute.return_value=subprocess.CompletedProcess([],0,json.dumps(data).encode())
            return identity_files.verified_tools(artifacts,"a"*64)
        snapshots=[]
        for revision in identity_files.TOOLSETS:
            data={n:base64.b64encode(subprocess.check_output(
                ["git","-C",root,"show",revision+":"+n])).decode("ascii") for n in identity_files.FILES}
            files=extract()
            snapshots.append(data.copy())
        data["tools/escreen_cli/device.py"]=snapshots[0]["tools/escreen_cli/device.py"]
        with self.assertRaises(Fault) as mixed:
            extract()
        self.assertEqual(mixed.exception.code,"SIGNER_CHANGED")
        data=snapshots[-1]
        raw=identity_files.payload(files,di.Ed25519PrivateKey.generate())
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            self.assertEqual(set(archive.getnames()),{"pgs/"+n for n in files}|{".config/escreen/development/developer-v1.key"})
        data["tools/escreen"]=base64.b64encode(b"modified").decode()
        with self.assertRaises(Fault) as raised:
            extract()
        self.assertEqual(raised.exception.code,"SIGNER_CHANGED")
