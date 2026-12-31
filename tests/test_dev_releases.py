"""Fixed GitHub metadata, isolated Git worktrees and local Docker doubles."""
import json
from pathlib import Path
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from boardduet import dev_container,dev_host,dev_pull,dev_releases,dev_sources,dev_volume
from boardduet.core import Fault
from boardduet.development import Development
from tests.catalog_fixture import catalog
from tests.test_managed_sdk import release
from tests.test_maintenance import git,make_project


def feeds():
    sources=dict(docker=[],sdk=[],escreen=[])
    for i in (1,2):
        c=catalog()
        version="0.9."+str(i)
        c["image"]=c["image"].replace("4.5.6",version).replace("1"*64,str(i)*64)
        c["sdk"].update(sha256=str(i+2)*64,url=c["sdk"]["url"].replace("2.3.4",version))
        c["full"]=release(str(i+3))
        info=dict(catalog=c,project=str(i+6)*40,version=version,fullVersion=version,layers={"a"*12:103})
        date="2026-12-2"+str(i)+"T01:00:00Z"
        sources["sdk"].extend([
            dict(tag_name="development-v"+version,published_at=date,body=dev_releases.MARKER+json.dumps(info)+"\n-->"),
            dict(tag_name="toolchain-v"+version,published_at=date,assets=[dict(browser_download_url=c["sdk"]["url"],
                 digest="sha256:"+c["sdk"]["sha256"],size=c["sdk"]["size"])])])
        sources["docker"].append(dict(tag_name="v"+version,body=c["image"],published_at=date))
    return sources


class Releases(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.feeds=feeds()
        self.github=self.enterContext(patch.object(dev_releases,"github",side_effect=lambda k:self.feeds[k]))
        self.dev=Development(SimpleNamespace(backend=SimpleNamespace(state=self.home),stations=SimpleNamespace(saved={})))
        self.rows,source=dev_releases.discover(self.dev.asset_dir)
        self.assertEqual(source,"online")

    def test_historical_pairs_offline_and_unapproved_metadata(self):
        self.assertEqual(self.github.call_count,3)
        options=dev_releases.options(self.rows)
        self.assertEqual([r["version"] for r in options["items"]["project"]],["0.9.2","0.9.1"])
        self.assertEqual(options["items"]["sdk"][0]["date"],"2026-12-22T01:00:00Z")
        self.assertTrue(dev_releases.compatible(self.rows,options["pairs"][0]))
        picks=dict(options["pairs"][0],image=options["pairs"][1]["image"])
        self.assertFalse(dev_releases.compatible(self.rows,picks))
        self.feeds["sdk"]=[]
        self.assertEqual(dev_releases.discover(self.dev.asset_dir,True),(self.rows,"offline"))
        self.assertEqual(dev_sources.load(self.dev.asset_dir),self.rows[0]["catalog"])
        with self.assertRaises(Fault):
            dev_releases.discover(self.home/"empty")
        self.feeds=feeds()
        for r in self.feeds["docker"]:
            r["body"]="unverified"
        with self.assertRaises(Fault):
            dev_releases.discover(self.home/"empty")

    def test_mirrors_never_change_pins_or_accept_arbitrary_hosts(self):
        picks=dev_releases.coordinates(self.rows[0])
        c,m=dev_releases.choose(self.rows,picks,list(picks),dict(project="https://github.com/lab/project.git",
                            image="ghcr.io/lab/base",sdk="lab/sdk"))
        self.assertEqual(c,self.rows[0]["catalog"])
        self.assertEqual(m,dict(image="ghcr.io/lab/base",project="https://github.com/lab/project",sdk="https://github.com/lab/sdk"))
        for invalid in ("https://github.com@invalid.test/user/repo","https://invalid.test/a/b","https://github.com/a/r?token=x",
                        "file:///x","a/../b","--upload-pack=x","ghcr.io/user/repo",123):
            with self.subTest(value=invalid),self.assertRaises(Fault):
                dev_releases.choose(self.rows,picks,list(picks),dict(sdk=invalid))

    def test_actual_git_revision_not_moving_tip(self):
        repo=self.home/"upstream"
        first=make_project(repo)
        (repo/"apps/clock/clock.c").write_text("new content")
        git(repo,"commit","-am","change")
        checkout=self.home/"checkout"
        with patch.object(dev_host,"REQUIRED",("tools/escreen",)):
            source=dict(repository=str(repo),revision=first,branch="master",submodules={})
            self.assertEqual(dev_host.clone_into(checkout,source)["revision"],first)
        self.assertEqual((checkout/"apps/clock/clock.c").read_text(),"original")
        self.assertTrue(git(checkout,"branch","--show-current"))

    def test_missing_module_fetches_only_gitlink_and_recovers_without_overwriting(self):
        repo,root=self.home/"module",self.home/"project"
        make_project(repo)
        make_project(root)
        (root/"lvgl").mkdir()
        (repo/"lvgl.h").write_text("pinned")
        git(repo,"add","lvgl.h")
        git(repo,"commit","-qm","pin")
        pin=git(repo,"rev-parse","HEAD")
        (repo/"lvgl.h").write_text("newer")
        git(repo,"commit","-am","unselected")
        src=dict(submodules={"lvgl":repo.as_uri()})
        git(root,"config","-f",".gitmodules","submodule.lvgl.path","lvgl")
        git(root,"config","-f",".gitmodules","submodule.lvgl.url",repo.as_uri())
        git(root,"add",".gitmodules")
        git(root,"update-index","--add","--cacheinfo","160000",pin,"lvgl")
        git(root,"commit","-qm","pin")
        original=dev_host.git
        def interrupt(path,*args,**kw):
            if args[0]=="fetch":
                return subprocess.CompletedProcess(args,128,b"",b"gnutls_handshake() failed")
            return original(path,*args,**kw)
        def competing_edit(path,*args,**kw):
            if args[0]=="fetch":
                (root/"lvgl/local").write_text("mine")
            return original(path,*args,**kw)
        with patch.dict("os.environ",GIT_ALLOW_PROTOCOL="file"),patch.dict(dev_host.MODULES,{"lvgl":"lvgl.h"},clear=True):
            with patch.object(dev_host,"git",side_effect=interrupt):
                self.assertEqual(dev_host.modules(root,src),dict(error="REPO_NETWORK"))
            self.assertEqual(list((root/"lvgl").iterdir()),[])
            self.assertFalse(list(root.glob(".boardduet-module-*")))
            with patch.object(dev_host,"git",side_effect=competing_edit):
                self.assertEqual(dev_host.modules(root,src),dict(error="MODULE_DIRTY"))
            self.assertEqual((root/"lvgl/local").read_text(),"mine")
            (root/"lvgl/local").unlink()
            self.assertTrue(dev_host.modules(root,src)["modules"])
            self.assertEqual(git(root/"lvgl","rev-parse","HEAD"),pin)
            self.assertEqual(git(root/"lvgl","rev-list","--count","HEAD"),"1")
            self.assertEqual((root/"lvgl/lvgl.h").read_text(),"pinned")
            self.assertEqual(git(root,"status","--porcelain"),"")
            (root/"lvgl/lvgl.h").write_text("my changes")
            with patch.object(dev_host,"git",side_effect=AssertionError):
                self.assertTrue(dev_host.modules(root,src)["modules"])
            self.assertEqual((root/"lvgl/lvgl.h").read_text(),"my changes")

    def test_no_confirmation_stale_and_bad_path_never_write(self):
        args=dict(mode="local",scope="app")
        d=self.dev
        with patch("sys.platform","linux"):
            row=d.request(dict(args,op="releaseList"))
            picks={k:row["pairs"][0][k] for k in row["kinds"]}
            apply=dict(args,op="releaseApply",picks=picks,stamp=row["stamp"],parent=str(self.home))
            for extra,reason in [({},"CONFIRM_REQUIRED"),(dict(confirm=True,parent="/tmp/中文"),"BAD_PATH"),
                    (dict(confirm=True,stamp="stale"),"SOURCE_CHANGED"),
                    (dict(confirm=True,picks=dict(picks,sdk=row["pairs"][1]["sdk"])),"COMPATIBILITY")]:
                with self.assertRaises(Fault) as caught:
                    d.request(dict(apply,**extra))
                self.assertEqual(caught.exception.code,reason)
        self.assertIsNone(d.assets.status())

    def test_parallel_versions_switch_reuse_and_only_remove_inactive(self):
        d=self.dev
        c=object.__new__(dev_container.Container)
        c.folder=d.asset_dir
        c.store=c.folder/"installed.json"
        c.data={}
        c.status=Mock(return_value=dict(image=True))
        c._image=Mock(side_effect=lambda *_:dict(image="sha256:"+c.reference.split("@sha256:")[1],source="pull"))
        c._import_sdk=Mock(side_effect=lambda *_:"bd-rk3506-"+c.spec["sha256"][:24])
        def execute(args,**kwargs):
            reply=b""
            if args[:2]==["image","ls"]:
                reply="\n".join("sha256:"+r["image"] for r in dev_releases.options(self.rows)["pairs"]).encode()
            if args[:2]==["volume","ls"]:
                reply="\n".join(prefix+r[k][:24] for r in dev_releases.options(self.rows)["pairs"]
                                for k,prefix in (("sdk","bd-rk3506-"),("project","bd-escreen-"))).encode()
            if args[:2]==["volume","inspect"]:
                reply=json.dumps(dict(Name=args[2],Driver="local",Labels={"io.boardduet.sdk":args[2]})).encode()
            return subprocess.CompletedProcess(args,0,reply)
        c.execute=Mock(side_effect=execute)
        def project(container,p):
            v=p.get("folder") or "bd-escreen-"+p["sources"]["revision"][:24]
            return dict(checkout=dict(volume=v,inode=1,root="/work/escreen"),modules=True)
        self.enterContext(patch("sys.platform","win32"))
        self.enterContext(patch.object(d,"container",return_value=c))
        self.enterContext(patch.object(dev_volume,"run",side_effect=project))
        args=dict(mode="local",scope="app")
        def query():
            return d.request(dict(args,op="releaseList"))
        def run(op="releaseApply",**fields):
            task=d.request(dict(args,op=op,stamp=query()["stamp"],confirm=True,**fields))["job"]
            stop=time.monotonic()+10
            while d.assets.status() and time.monotonic()<stop:
                time.sleep(.01)
            return d.assets.status(task["id"])
        options=query()
        first,second=[{k:p[k] for k in options["kinds"]} for p in options["pairs"]]
        for picks in (first,second,first):
            result=run(picks=picks)
            self.assertEqual(result["phase"],"done",result)
        self.assertEqual(c._import_sdk.call_count,2)
        self.assertTrue(all(sum(bool(v.get("installed")) for v in query()["items"][k])==2 for k in first))
        self.assertEqual(run("releaseRemove",kind="sdk",key=first["sdk"])["code"],"IN_USE")
        self.assertEqual(run("releaseRemove",kind="sdk",key=second["sdk"])["phase"],"done")
        self.assertFalse(query()["items"]["sdk"][1].get("installed"))
        self.assertEqual([v.args[0] for v in c.execute.call_args_list if v.args[0][:2]==["volume","rm"]],
                         [["volume","rm","bd-rk3506-"+second["sdk"][:24]]])
        self.assertTrue(run("releaseRemove",kind="project",key=second["project"])["result"]["kept"])
        self.assertEqual(run(picks=second)["phase"],"done")
        self.assertEqual(dev_volume.run.call_args.args[1]["op"],"inspect")

    def test_pull_counts_network_layers_once(self):
        events=[]
        layers=dev_pull.Layers(lambda *args:events.append(args),{"a"*12:100,"b"*12:200})
        layers.update(dict(id="a"*12,status="Already exists"))
        for n in (20,55,55,30):
            layers.update(dict(id="b"*12,status="Downloading",progressDetail=dict(current=n,total=200)))
        self.assertEqual(events[-1],("pull",55,200))
        layers.update(dict(id="b"*12,status="Download complete"))
        self.assertEqual(events[-1],("extractLayers",0,1))
        layers.update(dict(id="b"*12,status="Extracting",progressDetail=dict(current=15,total=300)))
        self.assertEqual(events[-1],("extract",15,300))
        layers.update(dict(id="b"*12,status="Pull complete"))
        self.assertEqual(events[-1],("extractLayers",1,1))
