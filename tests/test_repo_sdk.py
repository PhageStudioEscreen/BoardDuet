"""Small fixtures for the full SDK distribution scripts. No network or vendor code."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from scripts.repo_sdk import pack, prepare


@unittest.skipUnless(sys.platform == "linux", "Repo seed uses Linux Git and relative symlinks")
class RepoSeed(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"))

    def test_only_locked_tree_no_local_history_or_config(self):
        source = self.root/"source"
        source.mkdir()
        def git(*args):
            return subprocess.check_output(["git","-C",source,"-c","user.name=Test",
                                            "-c","user.email=test@example.invalid",*args],text=True).strip()
        git("init","--quiet")
        git("config","remote.private.url","ssh://internal.invalid/project")
        file = source/"tool"
        file.write_text("old")
        git("add","tool")
        git("commit","-qm","old")
        old = git("rev-parse","HEAD")
        file.write_text("release")
        file.chmod(0o755)
        (source/"link").symlink_to("tool")
        git("add","tool","link")
        git("commit","-qm","release")
        rev = git("rev-parse","HEAD")
        file.write_text("local changes")
        (source/"untracked").write_text("local only")
        base = self.root/"seed/.repo"
        store = base/"project-objects/vendor.git"
        pack.snapshot(source/".git",store,[rev])
        prepare.project_dir(base,"sdk/vendor",store,rev)
        project = base/"projects/sdk/vendor.git"
        self.assertEqual(prepare.git(project,"show",rev+":tool"),"release")
        self.assertEqual(prepare.git(project,"show",rev+":link"),"tool")
        self.assertFalse(prepare.git(project,"remote"))
        self.assertFalse((store/"objects/info/alternates").exists())
        self.assertNotIn("untracked",prepare.git(project,"ls-tree",rev))
        self.assertNotEqual(subprocess.run(["git","--git-dir="+str(project),"cat-file","-e",old]).returncode,0)
        self.assertEqual(file.read_text(),"local changes")

    def test_only_explicit_online_paths_allowed(self):
        doc = ET.fromstring('<manifest><default remote="rk"/></manifest>')
        for path,name in prepare.SELECTED.items():
            ET.SubElement(doc,"project",path=path,name=name,remote="github",revision="1"*40)
        p = ET.SubElement(doc,"project",path="tools",name="linux/tools",revision="a"*40)
        self.assertEqual(prepare.split(doc)[0],{"tools":("linux/tools","a"*40)})
        for changes in ({"remote":"github"},{"path":"../outside"},{"revision":"main"},{"path":"tools/../x"}):
            with self.subTest(changes=changes):
                original = p.attrib.copy()
                p.attrib.update(changes)
                with self.assertRaises(ValueError):
                    prepare.split(doc)
                p.attrib=original

    def test_reject_corrupt_archive_before_extraction(self):
        name="rk3506-offline-123456789abc.tar.gz"
        (self.root/name).write_bytes(b"bad")
        lock=dict(parts=[dict(name=name,size=3,sha256="0"*64)])
        with self.assertRaises(ValueError):
            prepare.extract(self.root,lock,self.root)
        self.assertFalse((self.root/".repo").exists())

    def test_refuse_existing_sdk_and_unmanaged_project(self):
        (self.root/".repo").mkdir()
        (self.root/"default.xml").write_text("<manifest/>")
        with self.assertRaises(ValueError):
            prepare.bootstrap(self.root,dict(version=2,tag="sdk-"+"1"*12))
        user=self.root/"tools"
        user.mkdir()
        (user/"work").write_text("mine")
        with self.assertRaises(ValueError):
            prepare.check_tree(self.root,{"tools":("linux/tools","a"*40)},ET.Element("manifest"),False)
        self.assertEqual((user/"work").read_text(),"mine")

    def make_seed(self):
        base = self.root/".repo"
        base.mkdir()
        xml = ET.fromstring('<manifest><default remote="rk"/></manifest>')
        for path,name in prepare.SELECTED.items():
            ET.SubElement(xml,"project",path=path,name=name,remote="github",revision="1"*40)
        ET.SubElement(xml,"project",path="tools",name="linux/tools",revision="2"*40,upstream="internal-tag")
        content = prepare.published_xml(xml)
        self.assertNotIn(b"internal-tag",content)
        (self.root/"default.xml").write_bytes(content)
        rev = pack.manifest_snapshot(base,content)
        self.assertEqual(prepare.git(base/"manifests.git","ls-tree","--name-only","HEAD"),"default.xml")
        self.assertEqual(prepare.git(base/"manifests.git","config","remote.origin.url"),prepare.ORG+"/sdk.git")
        (base/"repo").mkdir()
        (base/"repo/.git").symlink_to("../manifests.git")
        for p in list(xml.findall("project")):
            if p.get("remote") == "github":
                xml.remove(p)
        ET.ElementTree(xml).write(base/"offline.xml")
        (base/"manifest.xml").symlink_to("offline.xml")
        return dict(version=2,tag="sdk-"+rev[:12],seed_manifest=rev,repo=rev,
                    seed_xml=prepare.hash_file(self.root/"default.xml"),offline=1)

    def test_new_online_pin_reuses_seed_and_does_not_follow_later_edits(self):
        lock = self.make_seed()
        path = self.root/"default.xml"
        seed = path.read_bytes()
        path.write_bytes(seed.replace(b"1"*40,b"3"*40,1))
        with patch.object(prepare,"github_project") as fetch, patch.object(prepare,"extract") as extract:
            prepare.bootstrap(self.root,lock)
            extract.assert_not_called()
            self.assertEqual(fetch.call_count,4)
            fetch.assert_any_call(self.root/".repo","u-boot","u-boot","3"*40)
            active = self.root/".repo/manifest.xml"
            self.assertEqual(active.read_bytes(),path.read_bytes())
            path.write_bytes(seed)
            with self.assertRaisesRegex(ValueError,"Active SDK differs"):
                prepare.bootstrap(self.root,lock)
            self.assertIn(b"3"*40,active.read_bytes())
            self.assertEqual(fetch.call_count,4)

    def test_incompatible_manifest_fails_before_fetch(self):
        lock = self.make_seed()
        path = self.root/"default.xml"
        original = path.read_bytes()
        for changed in [original.replace(b"2"*40,b"4"*40),
                        original.replace(b"</manifest>",b'<include name="other.xml"/></manifest>')]:
            path.write_bytes(changed)
            with patch.object(prepare,"github_project") as fetch:
                with self.assertRaisesRegex(ValueError,"does not match"):
                    prepare.bootstrap(self.root,lock)
                fetch.assert_not_called()
            self.assertEqual(os.readlink(self.root/".repo/manifest.xml"),"offline.xml")

    def test_interrupted_fetch_keeps_offline_manifest_and_can_retry(self):
        lock = self.make_seed()
        active = self.root/".repo/manifest.xml"
        with patch.object(prepare,"github_project",side_effect=OSError("disconnected")):
            with self.assertRaises(OSError):
                prepare.bootstrap(self.root,lock)
        self.assertEqual(os.readlink(active),"offline.xml")
        self.assertFalse((self.root/".repo/sdk.xml").exists())
        with patch.object(prepare,"github_project"):
            prepare.bootstrap(self.root,lock)
        self.assertEqual(os.readlink(active),"sdk.xml")
