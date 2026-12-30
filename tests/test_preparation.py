import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from boardduet import contribute, dev_container, dev_tools
from boardduet.core import Fault


class Preparation(unittest.TestCase):
    def test_contribution_only_suggests_git_for_a_repository(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(contribute,"program",return_value=None) as find:
            root = Path(tmp).resolve()
            request = dict(checkout=dict(root=str(root),device=root.stat().st_dev,inode=root.stat().st_ino))
            self.assertEqual(contribute.request(request),dict(error="NOT_GIT"))
            find.assert_not_called()
            (root/".git").mkdir()
            self.assertEqual(contribute.request(request),dict(stage="git"))
            find.assert_called_once_with("git")

    def test_windows_install_needs_consent_and_postcheck(self):
        with patch.object(dev_tools.sys, "platform", "win32"), patch.object(dev_tools, "winget", return_value="winget.exe"), \
                patch.object(dev_tools, "version", side_effect=["", "2.51", "", ""]), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            for name, consent in (("git", False), ("gh", 1), ("other", True)):
                with self.assertRaises(Fault):
                    dev_tools.install(name, consent)
            run.assert_not_called()
            self.assertEqual(dev_tools.install("git", True)["version"], "2.51")
            self.assertIn("Git.Git", run.call_args.args[0])
            self.assertIn("--exact", run.call_args.args[0])
            with self.assertRaises(Fault):
                dev_tools.install("gh", True)
            self.assertIn("GitHub.cli", run.call_args.args[0])

    def test_sdk_rejects_corrupt_or_insecure_download_and_reuses_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = dict(target="rk3506",version=1,sha256=hashlib.sha256(b"test").hexdigest(),size=4)
            (root/"rk3506-sdk.json").write_text(json.dumps(spec))
            self.assertEqual(dev_container.checked_sdk(root),spec)
            with self.assertRaises(Fault):
                dev_container.obtain(root, dict(spec,url="http://example.invalid/sdk"))
            spec["url"] = "https://example.invalid/sdk"
            with patch("urllib.request.build_opener") as opener:
                opener.return_value.open.side_effect = [io.BytesIO(b"oops"), io.BytesIO(b"test")]
                with self.assertRaises(Fault) as failed:
                    dev_container.obtain(root,spec)
                self.assertEqual(failed.exception.code,"SDK_HASH")
                for _ in range(2):
                    self.assertEqual(dev_container.obtain(root,spec).read_bytes(),b"test")
                self.assertEqual(opener.return_value.open.call_count,2)

    def test_contribution_checks_identity_head_and_consent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/".git").mkdir()
            checkout = dict(root=str(root),device=root.stat().st_dev,inode=root.stat().st_ino)
            p = dict(checkout=checkout)
            push, posts = [], []
            state = dict(fork=False, head="a"*40, pushed=False)
            def gh(_, endpoint, payload=None, missing=False):
                if payload is not None:
                    posts.append(endpoint)
                    if endpoint.endswith("forks"):
                        state["fork"]=True
                        return dict(full_name="dev/escreen")
                    return dict(number=31)
                if endpoint=="user":
                    return dict(login="dev")
                if endpoint=="repos/dev/escreen":
                    if not state["fork"]:
                        return None
                    return dict(parent=dict(full_name=contribute.UPSTREAM))
                if "git/ref/" in endpoint:
                    return dict(object=dict(sha=state["head"])) if state["pushed"] else None
                return []
            def git(argv, cwd):
                if "push" in argv:
                    push.append(argv)
                    state["pushed"]=True
                    return ""
                if "--push" in argv:
                    return "https://github.com/dev/escreen.git"
                return {"remote":"https://github.com/PhageStudioEscreen/escreen.git", "branch":"app/demo",
                        "status":"", "rev-parse":state["head"], "merge-base":"f"*40, "rev-list":"1",
                        "diff":"apps/demo/main.c"}[argv[1]]
            with patch.object(contribute,"program",side_effect=lambda name:"/usr/bin/"+name), \
                    patch.object(contribute,"github",side_effect=gh), patch.object(contribute,"invoke",side_effect=git):
                result = contribute.request(p)
                self.assertEqual(result.pop("stage"),"fork")
                self.assertFalse(posts or push)
                self.assertIn("error",contribute.request(dict(p,action="fork",expected=result)))
                self.assertFalse(posts)
                self.assertEqual(contribute.request(dict(p,action="fork",confirm=True,expected=result))["stage"],"creating")
                result = contribute.request(p)
                self.assertEqual(result.pop("stage"),"push")
                state["head"]="c"*40
                self.assertEqual(contribute.request(dict(p,action="push",confirm=True,expected=result))["error"],
                                 "STALE_CONTRIBUTION")
                self.assertFalse(push)
                state["head"]="a"*40
                self.assertEqual(contribute.request(dict(p,action="push",confirm=True,expected=result))["stage"],"pushed")
                self.assertEqual(push[0][-2],"https://github.com/dev/escreen.git")
                self.assertNotIn("--force",push[0])
                self.assertTrue(push[0][-1].endswith(":refs/heads/boardduet/app/demo"))
                result=contribute.request(p)
                self.assertEqual(result.pop("stage"),"pr")
                reply=contribute.request(dict(p,action="pr",title="Demo",body="Verified",expected=result,confirm=True))
                self.assertEqual(reply["number"],31)
                self.assertEqual(posts,["repos/"+contribute.UPSTREAM+"/forks","repos/"+contribute.UPSTREAM+"/pulls"])
