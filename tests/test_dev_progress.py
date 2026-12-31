"""Bounded setup progress and compatibility evidence without user Git or Docker data."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch

from boardduet import connectivity, dev_host, dev_stream
from boardduet.core import Fault
from boardduet.dev_tasks import AssetTask
from boardduet.dev_library import Library
from boardduet.dev_sdk import Target
from tests.fixtures import SSHFixture, listener
from tests.catalog_fixture import catalog


class Transfers(unittest.TestCase):
    def test_git_progress_only_for_known_formats(self):
        self.assertIsNone(dev_host.git_sample("remote: user-private-code","escreen"))
        self.assertEqual(dev_host.git_sample("Receiving objects:  10% (20/200), 42 MiB | 2.25 MiB/s","lvgl"),
                         ["gitReceive",20,200,"lvgl",2359296,42*1048576])
        self.assertEqual(dev_host.git_sample("Updating files: 100% (8/8), done.","escreen"),
                         ["gitCheckout",8,8,"escreen",0])
        self.assertEqual(dev_host.git_sample("Resolving deltas: 8% (8/100)","cherryrb"),
                         ["gitResolve",8,100,"cherryrb",0])

    def test_progress_parser_rejects_other_messages_or_values(self):
        for data in (["download",15,10,"",0],["download",1,10,"name",0],["gitReceive",-1,5,"lvgl",1],
                     ["gitReceive",0,5,"untrusted",0],["anything",1,2,"",0],
                     ["gitReceive",0,5,"lvgl",0,-1],["gitReceive",0,5,"lvgl",0,True],
                     ["gitResolve",0,5,"lvgl",0,42]):
            with self.subTest(data=data),self.assertRaises(Fault):
                dev_stream.Reader(Mock()).feed(json.dumps(dict(transfer=data)))
        with self.assertRaises(Fault):
            dev_stream.Reader(Mock()).finish(0)

    def test_real_transfer_keeps_late_git_diagnostics_private(self):
        import contextlib
        import io
        errors = {"RPC failed; curl 28 Operation too slow":"REPO_TIMEOUT",
                  "gnutls_handshake() failed":"REPO_NETWORK","early EOF":"REPO_NETWORK",
                  "SSL certificate problem":"REPO_CERT","not our ref":"LVGL_FAILED"}
        for reason, code in errors.items():
            command = [sys.executable, "-IB", "-c",
                       "import sys; sys.stderr.write('remote: private\\r'*100 + "
                       "'Receiving objects:  10% (9892/98913), 7.95 MiB | 1 MiB/s\\r' + "
                       f"'fatal: {reason}\\n'); sys.exit(128)"]
            out=io.StringIO()
            with self.subTest(reason=reason), contextlib.redirect_stdout(out):
                result=dev_host.transfer(command,None,os.environ,"lvgl")
                self.assertEqual(dev_host.git_error(result,"LVGL_FAILED"),code)
                stream=Mock()
                dev_stream.Reader(stream).feed(out.getvalue())
                stream.assert_called_once_with("gitReceive",9892,98913,"lvgl",1048576,int(7.95*1048576))

    def test_idle_uses_received_bytes_and_no_old_eta(self):
        task=AssetTask()
        task.job=dict(phase="checking",id="id",started=0)
        clock=SimpleNamespace(monotonic=Mock(return_value=0))
        def run(report):
            report("gitConnect",0,0,"lvgl")
            clock.monotonic.return_value=14
            self.assertEqual(task.status()["idleSeconds"],14)
            report("gitReceive",9892,98913,"lvgl",100,500)
            clock.monotonic.return_value=15
            report("gitReceive",9893,98913,"lvgl",100,600)
            clock.monotonic.return_value=22
            report("gitReceive",9893,98913,"lvgl",110,1300)
            row=task.status()
            self.assertEqual((row["idleSeconds"],row["byteRate"],row["received"]),(0,110,1300))
            self.assertIsNone(row["remaining"])
            clock.monotonic.return_value=35
            report("gitReceive",9893,98913,"lvgl",110,1300)
            self.assertEqual(task.status()["idleSeconds"],13)
            self.assertIsNone(task.status()["byteRate"])
            report("gitConnect",0,0,"cherryrb")
            self.assertEqual(task.status()["received"],0)
        with patch("boardduet.dev_tasks.time",clock):
            task._run(run)
        self.assertEqual(task.job["phase"],"done")

    def test_bound_probe_after_failure_uses_no_project_or_credentials(self):
        lib=object.__new__(Library)
        lib.full=False
        image="sha256:"+"a"*64
        lib.container=Mock(data={"image":image})
        lib.target=Mock()
        lib.container.execute.return_value.stdout=b'{"status":"ok","ms":235,"extra":"private"}'
        task=AssetTask()
        task.network=connectivity.NetworkLatency({"environment":lib.environment_latency,
                                                  "host":lambda:dict(status="timeout")})
        task.job=dict(id="id",phase="failed",gitStarted=True)
        with self.assertRaises(Fault):
            task.check_network("stale")
        self.assertEqual(task.check_network("id"),dict(host=dict(status="timeout"),environment=dict(status="ok",ms=235)))
        task.check_network("id")
        lib.container.execute.assert_called_once()
        args=lib.container.execute.call_args.args[0]
        self.assertIn(image,args)
        self.assertIn("--pull=never",args)
        self.assertNotIn("--mount",args)
        self.assertNotIn("-e",args)
        self.assertEqual(task.job["phase"],"failed")
        lib.container=None
        lib.target.call.return_value={"status":"ok","ms":-1}
        self.assertEqual(lib.environment_latency(),dict(status="unavailable"))
        lib.target.call.assert_called_once_with("connectivity.py",{},7)
        task.job["phase"]="done"
        with self.assertRaises(Fault):
            task.check_network("id")

    def test_live_transfer_before_worker_exit_and_archive_pipe(self):
        events=[]
        command=[sys.executable,"-IB","-c",
            'import sys;sys.stdin.read();print(\'{"transfer":["download",7,15,"",0]}\',flush=True);print(\'{"ok":true}\')']
        result=dev_stream.local(command,b"{}",10,lambda *v:events.append(v))
        self.assertEqual(events,[("download",7,15,"",0)])
        self.assertEqual(json.loads(result.stdout),dict(ok=True))
        with tempfile.TemporaryFile() as src:
            size=550000
            src.write(b"a"*size)
            result=dev_stream.import_archive([sys.executable,"-IB","-c",
                 f"import sys;assert len(sys.stdin.buffer.read())=={size}"],src,10,lambda *v:events.append(v))
            self.assertEqual(result.returncode,0)
        self.assertEqual(events[-2],("import",size,size))
        self.assertEqual(events[-1],("testSdk",))

    def test_rate_ignores_connection_delay_and_resets_after_stall_or_component_change(self):
        task=AssetTask()
        task.job=dict(phase="checking",id="task",started=0)
        clock=SimpleNamespace(monotonic=Mock(return_value=0))
        def operation(report):
            report("pull")
            clock.monotonic.return_value=4
            report("pull",100,1000)
            self.assertIsNone(task.status()["remaining"])
            clock.monotonic.return_value=5
            report("pull",300,1000)
            self.assertEqual((task.status()["speed"],task.status()["remaining"]),(200,4))
            clock.monotonic.return_value=11
            self.assertIsNone(task.status()["speed"])
            self.assertIsNone(task.status()["remaining"])
            report("gitReceive",10,50,"lvgl",1024)
            clock.monotonic.return_value=12
            report("gitReceive",20,50,"lvgl",1024)
            self.assertEqual((task.status()["byteRate"],task.status()["remaining"]),(1024,3))
            report("gitReceive",30,50,"cherryrb",0)
            self.assertIsNone(task.status()["remaining"])
            return {}
        with patch("boardduet.dev_tasks.time",clock):
            task._run(operation)
        self.assertEqual(task.job["phase"],"done")

    def test_stale_installed_json_is_not_docker_inventory(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            c=Mock(data=dict(volume="bd-rk3506-"+"b"*24,image="sha256:"+"a"*64,reference=catalog()["image"]))
            dev=SimpleNamespace(asset_dir=root,container=lambda:c,data={},endpoint=lambda m,t:(None,dict(mode="local")))
            sources=[dict(catalog=dict(catalog(),full=dict(revision="3"*40)),version="0.9.0",fullVersion="0.9.0",
                          project="a"*40,date="2026-12-01T00:00:00Z")]
            with patch("sys.platform","win32"),patch("boardduet.dev_releases.discover",return_value=(sources,"cache")):
                lib=Library(dev,dict(mode="local",scope="app"))
                c.execute.return_value.stdout=b""
                self.assertEqual(lib.list(False)["external"],[])
                c.execute.side_effect=lambda args:SimpleNamespace(stdout=(c.data["volume"] if args[0]=="volume" else "").encode())
                self.assertEqual(lib.list(False)["external"],["原有应用 SDK 卷"])
                lib.records("sdk")["4"*64]=dict(volume=c.data["volume"])
                self.assertTrue(lib.list(False)["items"]["sdk"][0]["installed"])
                c.execute.side_effect=None
                stale=lib.list(False)["items"]["sdk"][0]
                self.assertTrue(stale["missing"])
                self.assertFalse(stale["installed"] or stale["active"])


@unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0,"isolated Linux SSH fixture")
class RemoteProgress(SSHFixture):
    async def test_streamed_clone_over_ssh(self):
        self.enable_direct()
        service=self.enterContext(listener(self.b))
        self.link=service.stations
        self.link.dispatch("station.connect",dict(self.cfg,direct=True))
        await self.wait("online")
        try:
            src,work=self.home/"seed",self.home/"dest"
            src.mkdir()
            work.mkdir()
            for name in dev_host.REQUIRED:
                path=src/name
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text("test")
            def git(*args):
                return subprocess.check_output(["git","-c","user.name=Fixture","-c","user.email=test@example.invalid",*args],
                                              cwd=src,env=dict(PATH=os.defpath,HOME=str(self.home))).decode().strip()
            git("init","-q","-b","master")
            git("add",".")
            git("commit","-qm","fixture")
            pin=git("rev-parse","HEAD")
            target=Target(service.development,"remote",self.link.direct.tag,False)
            events=[]
            payload=dict(op="clone",folder=str(work),sources=dict(repository=src.as_uri(),branch="master",
                                                                 revision=pin,submodules={}))
            result=await asyncio.to_thread(target.call,"dev_host.py",payload,20,lambda *event:events.append(event))
            self.assertEqual(result["revision"],pin)
            self.assertTrue(any(event[0]=="gitReceive" for event in events),events)
        finally:
            self.link.dispatch("station.disconnect",{})
            await self.wait("idle")
