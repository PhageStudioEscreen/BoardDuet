"""No real remotes, pushes, device sessions or user Git configuration."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from boardduet import dev_sources
from boardduet.core import Fault
from boardduet.development import Development
from tests.catalog_fixture import catalog


def git(root, *args):
    return subprocess.check_output(["git","-c","user.name=Fixture","-c","user.email=test@example.invalid",
                                    "-c","init.defaultBranch=master",*args],cwd=root,
                                   env=dict(HOME=str(root.parent),PATH=os.defpath,GIT_CONFIG_NOSYSTEM="1",
                                            GIT_CONFIG_GLOBAL=os.devnull),stderr=subprocess.DEVNULL).decode().strip()


def make_project(root):
    (root/"tools").mkdir(parents=True)
    (root/"tools/escreen").write_text("test")
    (root/"apps/clock").mkdir(parents=True)
    (root/"apps/clock/clock.c").write_text("original")
    git(root,"init","-q")
    git(root,"add",".")
    git(root,"commit","-qm","initial")
    return git(root,"rev-parse","HEAD")


def ref(sha):
    return json.dumps(dict(ref="refs/heads/master",object=dict(type="commit",sha=sha))).encode()


@unittest.skipUnless(sys.platform=="linux","Linux checkout worker")
class ReadOnly(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root=self.home/"EScreen project"
        self.head=make_project(self.root)
        self.dev=Development(SimpleNamespace(backend=SimpleNamespace(state=self.home),stations=SimpleNamespace(saved={})))
        profile=self.dev.request(dict(op="select",mode="local",folder=str(self.root),trust=True,stage=True))["profile"]
        self.dev.save(active="local",local=profile,candidate=None)
        self.params=dict(op="repository",scope="app",mode="local",id=profile["id"])
        self.fetch=self.enterContext(patch.object(dev_sources,"fetch",return_value=ref(self.head)))

    def inspect(self, **kw):
        return self.dev.request(dict(self.params,**kw))

    def test_staged_untracked_and_dirty_without_index_refresh_or_credentials(self):
        root=self.root
        git(root,"remote","add","origin","https://example.invalid/private-origin.git")
        (root/"apps/clock/clock.c").write_text("private-file-content")
        git(root,"add","apps/clock/clock.c")
        (root/"apps/clock/clock.c").write_text("more-private-content")
        (root/"apps/clock/中文 名.c").touch()
        (root/"tools/escreen").write_text("changes")
        index=root/".git/index"
        before=index.stat(),index.read_bytes()
        r=self.inspect()
        self.fetch.assert_not_called()
        self.assertEqual((r["head"],r["branch"],r["count"],r["staged"],r["untracked"]),(self.head,"master",3,1,1))
        self.assertIn(dict(path="apps/clock/中文 名.c",code="??"),r["files"])
        self.assertIn(dict(path="apps/clock/clock.c",code="MM"),r["files"])
        self.assertNotIn("private",json.dumps(r))
        self.assertEqual(self.inspect(refresh=True)["officialOnly"],0)
        self.fetch.assert_called_once_with("https://api.github.com/repos/PhageStudioEscreen/escreen/git/ref/heads/master")
        self.assertEqual(index.stat().st_mtime_ns,before[0].st_mtime_ns)
        self.assertEqual(index.read_bytes(),before[1])
        self.assertFalse((root/".git/FETCH_HEAD").exists())
        self.assertEqual(git(root,"rev-parse","HEAD"),self.head)

    def test_upstream_unknown_is_not_a_clean_or_behind_result(self):
        git(self.root,"commit","--allow-empty","-qm","change")
        r=self.inspect(refresh=True)
        self.assertEqual((r["localOnly"],r["differing"]),(1,0))
        (self.root/"apps/clock/clock.c").write_text("changed")
        git(self.root,"commit","-am","app update")
        (self.root/"apps/clock/extra.c").touch()
        r=self.inspect(refresh=True)
        self.assertEqual((r["count"],r["differing"],r["comparison"]),(1,1,["apps/clock/clock.c"]))
        self.fetch.return_value=ref("f"*40)
        r=self.inspect(refresh=True)
        self.assertEqual(r["official"],"f"*40)
        self.assertNotIn("officialOnly",r)
        self.fetch.side_effect=Fault("OFFLINE","offline")
        self.assertNotIn("official",self.inspect(refresh=True))
        self.assertEqual(self.dev.request(dict(op="versions",mode="local",refresh=True))["source"],"offline")

    def test_untrusted_params_and_replaced_project_are_refused(self):
        for unsafe in (dict(id="other"),dict(action="push"),dict(folder="/tmp"),dict(command="pull"),
                       dict(url="https://example.invalid"),dict(inventory=True),dict(mode="remote")):
            with self.subTest(fields=unsafe), self.assertRaises(Fault):
                self.inspect(**unsafe)
        self.root.rename(self.home/"old")
        make_project(self.root)
        with self.assertRaises(Fault) as changed:
            self.inspect()
        self.assertEqual(changed.exception.code,"PROJECT_CHANGED")
        self.fetch.assert_not_called()

    def test_submodule_pin_and_changes(self):
        sub=self.root/"lvgl"
        old=make_project(sub)
        (self.root/".gitmodules").write_text('[submodule "lvgl"]\n path = lvgl\n url = https://example.invalid/lvgl\n')
        git(self.root,"add",".gitmodules","lvgl")
        git(self.root,"commit","-qm","pin")
        self.assertEqual(self.inspect()["modules"],[dict(name="LVGL",current=old,pinned=old,dirty=False)])
        (sub/"apps/clock/local.c").touch()
        self.assertTrue(self.inspect()["modules"][0]["dirty"])
        git(sub,"add",".")
        git(sub,"commit","-qm","local")
        module=self.inspect()["modules"][0]
        self.assertNotEqual(module["current"],module["pinned"])
        self.assertFalse(module["dirty"])

    def test_managed_sdk_only_reads_bound_manifest_on_demand(self):
        base=self.home/"BoardDuet-RK3506"
        key="full-"+"9"*40
        sdk=base/".boardduet-sdk"/key/"sdk"
        (sdk/".repo").mkdir(parents=True)
        (sdk.parent.parent/"owner").write_text("full")
        receipt=dict(key=key,inode=sdk.stat().st_ino,version="9"*12)
        (sdk.parent/"ready.json").write_text(json.dumps(receipt))
        (base/"sdk").symlink_to(".boardduet-sdk/"+key+"/sdk")
        make_project(base/"escreen")
        rev=make_project(sdk/"buildroot")
        (sdk/"buildroot/local").touch()
        xml=sdk/".repo/sdk.xml"
        xml.write_text('<manifest><project path="buildroot" revision="'+rev+'"/></manifest>')
        self.dev.save(full=dict(local=dict(parent=str(self.home),root=str(base),current=receipt,id="full",mode="local")))
        r=self.inspect(id="full",scope="full")
        self.assertNotIn("projects",r)
        self.assertEqual(r["sdk"],receipt)
        inventory=self.inspect(id="full",scope="full",inventory=True)
        self.assertEqual(inventory["projects"],[dict(path="buildroot",pinned=rev,current=rev,dirty=True)])
        xml.write_text('<manifest><project path="../escape" revision="'+rev+'"/></manifest>')
        with self.assertRaises(Fault):
            self.inspect(id="full",scope="full",inventory=True)
        self.fetch.assert_not_called()

    def test_only_verified_release_changes_are_shown(self):
        from boardduet import maintenance
        import hashlib
        xml = ('<manifest><project path="kernel-6.1" revision="'+"8"*40+'"/>'+
               '<project path="buildroot" revision="'+"5"*40+'"/></manifest>').encode()
        files=[b"not executed",xml,b"lock"]
        digest=hashlib.sha256(b"".join(hashlib.sha256(f).digest() for f in files)).hexdigest()
        full=dict(repository="https://github.com/PhageStudioEscreen/sdk.git",revision="a"*40,
                  sha256=digest,projects=2,size=100)
        cat=dict(catalog(),full=full)
        current=dict(key="full-"+"4"*40)
        projects=[dict(path="kernel-6.1",pinned="1"*40),dict(path="old",pinned="3"*40)]
        row=dict(projects=projects)
        with patch.object(dev_sources,"load", return_value=cat):
            self.fetch.side_effect=files
            maintenance.compare_release(self.dev,current,row)
            self.assertEqual([(c["path"],bool(c["old"]),bool(c["new"])) for c in row["changes"]],
                             [("buildroot",False,True),("kernel-6.1",True,True),("old",True,False)])
            self.fetch.side_effect=[files[0],xml+b" ",files[2]]
            bad=dict(projects=projects)
            maintenance.compare_release(self.dev,current,bad)
            self.assertTrue(bad["comparisonUnavailable"])
            self.assertNotIn("changes",bad)

    def test_windows_status_uses_only_bound_readonly_volume(self):
        from boardduet import dev_volume
        from unittest.mock import Mock
        volume="bd-escreen-"+"b"*24
        c=Mock(data=dict(image="sha256:"+"1"*64))
        c.status.return_value=dict(image=True)
        profile=dict(self.dev.data["local"],checkout=dict(volume=volume,root="/work/escreen",inode=43))
        self.dev.save(local=profile)
        def execute(args,**kw):
            if args[:2]==["volume","inspect"]:
                reply=dict(Name=volume,Driver="local",Labels={dev_volume.LABEL:volume})
            else:
                self.assertEqual(args[0],"run")
                self.assertIn("--network=none",args)
                self.assertIn("--read-only",args)
                self.assertIn("type=volume,src="+volume+",dst=/work/escreen,volume-nocopy,readonly",args)
                self.assertEqual(json.loads(kw["input"])["checkout"],profile["checkout"])
                reply=dict(count=0)
            return subprocess.CompletedProcess(args,0,json.dumps(reply).encode())
        c.execute.side_effect=execute
        with patch("sys.platform","win32"),patch.object(self.dev,"container",return_value=c):
            self.assertEqual(self.inspect()["count"],0)
            self.assertEqual(c.execute.call_count,2)
            for bad in ({},{"confirm":True,"url":"untrusted","updateId":"a"}):
                with self.assertRaises(Fault):
                    self.dev.request(dict(op="imageUpdate",**bad))
        c.update_image.assert_not_called()

    def test_version_query_uses_only_public_channel_and_cache(self):
        self.fetch.return_value=json.dumps(catalog()).encode()
        args=dict(op="versions",mode="remote")
        self.assertNotIn("sdk",self.dev.request(args))
        self.fetch.assert_not_called()
        row=self.dev.request(dict(args,refresh=True))
        self.assertEqual(row["source"],"online")
        self.assertEqual(row["sdk"]["version"],"2.3.4")
        self.fetch.assert_called_once_with(dev_sources.CHANNEL)
        self.fetch.side_effect=Fault("NETWORK","offline")
        self.assertEqual(self.dev.request(dict(args,refresh=True))["source"],"offline")
        with self.assertRaises(Fault):
            self.dev.request(dict(args,url="untrusted"))
