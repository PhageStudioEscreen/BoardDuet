"""Public release checks must not trust a mutable tag or local Docker login."""
import hashlib
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import verify_dev_image as verify


class Response(io.BytesIO):
    def __init__(self, body, digest=None):
        super().__init__(body)
        self.headers = {"Docker-Content-Digest": digest} if digest else {}


class ReleaseImage(unittest.TestCase):
    manifest = b'{"schemaVersion":2}'
    digest = "sha256:" + hashlib.sha256(manifest).hexdigest()

    @patch("urllib.request.build_opener")
    def test_both_tags_must_match_body_and_release_digest(self, opener):
        for last in (Response(self.manifest, self.digest), Response(b'{"schemaVersion":1}', self.digest),
                     Response(self.manifest, "sha256:"+"1"*64)):
            with self.subTest(headers=last.headers):
                send = opener.return_value.open
                send.reset_mock()
                send.side_effect = [Response(b'{"token":"anonymous"}'), Response(self.manifest), last]
                with patch("builtins.print") as log:
                    if last.getvalue() == self.manifest and last.headers["Docker-Content-Digest"] == self.digest:
                        verify.anonymous_manifests("1.0.0", self.digest)
                    else:
                        with self.assertRaises(ValueError):
                            verify.anonymous_manifests("1.0.0", self.digest)
                    self.assertNotIn("Bearer", str(log.call_args_list))
                self.assertIn("scope=repository:phagestudioescreen/escreen-ubuntu:pull", send.call_args_list[0].args[0])
                self.assertEqual([c.args[0].full_url.rsplit("/",1)[1] for c in send.call_args_list[1:]], ["1.0.0", "22.04"])

    @patch("scripts.verify_dev_image.check_image")
    @patch("scripts.verify_dev_image.anonymous_manifests")
    @patch("subprocess.check_output")
    def test_mismatched_recipe_and_incomplete_verification_do_not_run(self, git, manifests, run):
        git.side_effect = ["a"*40, b"wrong", "b"*40, (verify.ROOT/"environment/Dockerfile").read_bytes().replace(b"\r\n",b"\n")]
        with self.assertRaises(ValueError):
            verify.verify("1.0.0",self.digest,Path("docker"))
        manifests.assert_not_called()
        with patch("builtins.print") as log:
            verify.verify("1.0.0",self.digest,Path("docker"),manifests_only=True)
        self.assertNotIn("Verified image for",str(log.call_args_list))
        run.assert_not_called()

    @patch("subprocess.check_output")
    @patch("subprocess.run")
    def test_pull_ignores_user_context_and_checks_labels_before_smoke(self, run, inspect):
        ref = "ghcr.io/"+verify.REPOSITORY+"@"+self.digest
        revision = "c"*40
        labels = {"org.opencontainers.image.source":verify.SOURCE,"org.opencontainers.image.revision":revision}
        info = {"Os":"linux","Architecture":"amd64","Config":{"Labels":labels}}
        inspect.return_value = json.dumps([info])
        with patch.dict(os.environ, DOCKER_HOST="tcp://unrelated.invalid:2345", DOCKER_CONFIG="private"):
            verify.check_image(ref, revision, b"check")
        pull, smoke = run.call_args_list
        self.assertNotIn("DOCKER_HOST", pull.kwargs["env"])
        self.assertNotIn("DOCKER_CONFIG", pull.kwargs["env"])
        self.assertNotIn("private", pull.args[0])
        self.assertEqual(pull.args[0][-1],ref)
        self.assertIn("--network=none",smoke.args[0])
        self.assertIn("--pull=never",smoke.args[0])
        self.assertIn(ref,smoke.args[0])
        self.assertEqual(smoke.kwargs["input"],b"check")
        run.reset_mock()
        with self.assertRaises(ValueError):
            verify.check_image(ref, "d"*40, b"check")
        self.assertEqual(run.call_count,1)
