"""The Windows Docker package task uses one disposable container, never an editor."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from boardduet import dev_container, identity_files
from boardduet.core import Fault
from boardduet.developer_identity import fingerprint


class DockerPackageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.task = "b"*64
        self.container = object.__new__(dev_container.Container)
        self.container.folder = self.root/"dev-assets"
        self.container.data = dict(image="sha256:"+"a"*64)
        self.container.args = Mock(return_value=["run","--rm","-i",*dev_container.ISOLATED])
        self.container.execute = Mock(side_effect=self.execute)
        self.identity = Mock()
        self.identity.signing_key.return_value = Ed25519PrivateKey.generate()
        self.files = {n:b"test" for n in identity_files.FILES}
        self.tools = self.enterContext(patch.object(identity_files,"verified_tools",return_value=self.files))
        self.export = self.enterContext(patch.object(dev_container,"export_package",return_value={"version":"0.1.0-dev"}))
        self.failure = ""
        self.steps = []

    def execute(self,args,**kw):
        self.assertNotIn("PRIVATE KEY",str(args))
        if args[0]=="run":
            self.assertIn("--rm",args)
            self.assertIn("--detach",args)
            self.assertIn("--network=none",args)
            self.assertIn("type=volume,dst=/output",args)
            self.assertTrue(any("mode=0700,uid=10002" in x for x in args))
            self.steps.append("start")
            return subprocess.CompletedProcess(args,0,(self.task+"\n").encode())
        if args[0]=="rm":
            self.assertEqual(args,["rm","--force","--volumes",self.task])
            self.steps.append("cleanup")
            return subprocess.CompletedProcess(args,0)
        self.assertEqual(args[0],"exec")
        self.assertIn(self.task,args)
        if "bash" in args:
            self.tools.assert_called_once_with(self.container,self.task)
            step = "build"
        elif dev_container.CHECK_STAGE in args:
            step = "check"
        else:
            self.assertIn(dev_container.SIGN,args)
            self.assertIn("--workdir=/sign",args)
            self.assertIn("--user=10002:10002",args)
            self.assertIn(b"BEGIN PRIVATE KEY",kw["input"])
            self.identity.signing_key.assert_called_once()
            step = "sign"
        if step!="sign":
            self.identity.signing_key.assert_not_called()
            self.assertNotIn("input",kw)
        self.steps.append(step)
        return subprocess.CompletedProcess(args,int(self.failure==step))

    def package(self):
        return self.container.package({},"template",self.identity)

    def test_single_task_and_delayed_key(self):
        self.assertEqual(self.package()["version"],"0.1.0-dev")
        self.assertEqual(self.steps,["start","build","check","sign","cleanup"])
        self.assertEqual(self.export.call_args.args[-1],fingerprint(self.identity.signing_key.return_value))

    def test_build_or_stage_failure_never_requests_key(self):
        for step in ("build","check"):
            with self.subTest(step=step):
                self.failure = step
                self.steps.clear()
                self.tools.reset_mock()
                with self.assertRaises(Fault) as raised:
                    self.package()
                self.assertEqual(raised.exception.code,"BUILD_FAILED")
                self.assertEqual(self.steps[-1],"cleanup")
                self.identity.signing_key.assert_not_called()
                self.export.assert_not_called()

    def test_pinned_tools_failure_stops_before_compilation(self):
        self.tools.side_effect = Fault("SIGNER_CHANGED","test")
        with self.assertRaises(Fault):
            self.package()
        self.assertEqual(self.steps,["start","cleanup"])
        self.identity.signing_key.assert_not_called()

    def test_sign_failure_does_not_export(self):
        self.failure = "sign"
        with self.assertRaises(Fault) as raised:
            self.package()
        self.assertEqual(raised.exception.code,"PACKAGE_FAILED")
        self.export.assert_not_called()
        self.assertEqual(self.steps[-1],"cleanup")

    def test_timeout_removes_task(self):
        self.tools.side_effect = Fault("DOCKER_TIMEOUT","test")
        with self.assertRaises(Fault):
            self.package()
        self.assertEqual(self.steps,["start","cleanup"])
