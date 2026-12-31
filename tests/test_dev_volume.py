"""Docker desktop data location, volume identity and host-free Git operations."""
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from boardduet import contribute, dev_container, dev_sources, dev_tools, dev_volume, editor, windows_host
from boardduet.core import Fault
from tests.catalog_fixture import project, compose


class VolumeTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.volume = "bd-escreen-"+"a"*24
        self.checkout = dict(volume=self.volume,root="/work/escreen",inode=42)
        self.container = Mock(data={"image":"sha256:"+"b"*64})
        self.container.status.return_value = {"image":True,"sdk":True}
        self.info = dict(Driver="local",Options=None,Name=self.volume,Labels={dev_volume.LABEL:self.volume})

    def test_windows_background_workers_never_request_an_interactive_console(self):
        flag=0x08000000
        self.enterContext(patch.object(subprocess,"CREATE_NO_WINDOW",flag,create=True))
        with patch.object(subprocess,"Popen",side_effect=OSError) as start:
            self.container.cmd=["docker"]
            self.container.args.return_value=["run"]
            with self.assertRaises(OSError),dev_container.Container.simulation(self.container,self.checkout):
                self.fail("unexpected simulation")
            self.assertEqual(start.call_args.kwargs["creationflags"],flag)
            with self.assertRaises(Fault):
                editor.launch(["Code.exe"])
            self.assertEqual(start.call_args.kwargs["creationflags"],flag)
        with patch.object(subprocess,"run",return_value=subprocess.CompletedProcess([],0,b"git version 2.4")) as run:
            with patch.object(dev_tools,"executable",return_value="git"):
                self.assertEqual(dev_tools.version("git"),"2.4")
            contribute.invoke(["git","status"],self.dir)
            with patch("sys.platform","win32"),patch.object(dev_tools,"winget",return_value="winget"), \
                    patch.object(dev_tools,"version",side_effect=["","2.4"]):
                self.assertEqual(dev_tools.install("git",True),dict(version="2.4"))
            self.assertEqual([c.kwargs.get("creationflags") for c in run.call_args_list],[flag]*3)

    def test_docker_disk_only_reports_verified_location(self):
        with patch.dict(os.environ,APPDATA=str(self.dir),LOCALAPPDATA=str(self.dir)):
            user = self.dir/"Docker"
            user.mkdir()
            settings = user/"settings-store.json"
            settings.write_text(json.dumps(dict(EngineTypeWindows="docker-vmm")))
            self.assertFalse(windows_host.storage()["folder"])
            default = user/"vm-data"
            default.mkdir()
            (default/"DockerDesktop.raw").touch()
            self.assertEqual(windows_host.storage()["folder"],str(default))
            custom = self.dir/"different disk"
            settings.write_text(json.dumps(dict(EngineTypeWindows="docker-vmm",DataFolder=str(custom))))
            self.assertFalse(windows_host.storage()["folder"])
            custom.mkdir()
            (custom/"DockerDesktop.raw").touch()
            self.assertEqual(windows_host.storage()["folder"],str(custom))
            settings.write_text("bad json")
            self.assertIsNone(windows_host.storage()["free"])

    def test_missing_or_unrelated_volumes_are_never_created_or_removed(self):
        for row in (None,dict(self.info,Labels={}),dict(self.info,Options={"device":"/"})):
            self.container.execute.return_value = subprocess.CompletedProcess([], int(row is None), json.dumps(row).encode())
            with self.assertRaises(Fault):
                dev_volume.run(self.container,dict(op="inspect",folder=self.volume))
        with self.assertRaises(Fault):
            dev_volume.mount(self.container,"C:/Users/dev")
        self.assertTrue(all(call.args[0][:2]==["volume","inspect"] for call in self.container.execute.call_args_list))

    def test_git_worker_uses_managed_volume_not_windows_folders(self):
        calls = []
        def execute(args,**options):
            calls.append(args)
            if args[:2]==["volume","inspect"]:
                return subprocess.CompletedProcess(args,0,json.dumps(self.info).encode())
            if "python3" in args:
                op = json.loads(options["input"])["op"]
                self.assertEqual("--network=none" in args,op=="inspect")
                return subprocess.CompletedProcess(args,0,json.dumps(dict(checkout=dict(
                    root="/work/escreen",device=123,inode=42))).encode())
            return subprocess.CompletedProcess(args,0,b"")
        self.container.execute.side_effect = execute
        with patch("boardduet.dev_volume.secrets.token_hex",return_value="a"*24):
            for params in [dict(op="clone",sources=project()),dict(op="inspect",folder=self.volume),
                           dict(op="modules",checkout=self.checkout,sources=project())]:
                self.assertEqual(dev_volume.run(self.container,params)["checkout"],self.checkout)
        self.assertNotIn("type=bind",str(calls))
        self.assertNotIn("docker.sock",str(calls))
        self.assertFalse(any(row[:2]==["volume","rm"] for row in calls))

    def test_failed_clone_only_cleans_up_its_new_volume(self):
        self.container.execute.side_effect = [None,subprocess.CompletedProcess([],0,json.dumps(self.info).encode()),None,
                                              subprocess.CompletedProcess([],0,json.dumps(self.info).encode()),
                                              subprocess.CompletedProcess([],0,b'{"error":"REPO_NETWORK"}'),None]
        with patch("boardduet.dev_volume.secrets.token_hex",return_value="a"*24):
            result=dev_volume.run(self.container,dict(op="clone",sources=project()))
        self.assertEqual(result["error"],"REPO_NETWORK")
        self.container.execute.assert_called_with(["volume","rm",self.volume],check=False)

    def test_attached_container_uri_uses_linux_project(self):
        with patch.object(editor,"launch") as launch:
            editor.open_project(Path("Code.exe"),dict(mode="local",checkout=self.checkout,container="bd-editor-example"))
        uri=launch.call_args.args[0][-1]
        self.assertTrue(uri.startswith("vscode-remote://attached-container+"))
        self.assertTrue(uri.endswith("/work/escreen"))
        self.assertEqual(json.loads(bytes.fromhex(uri.split("+")[1].split("/")[0])),{"containerName":"/bd-editor-example"})

    def test_firmware_home_is_reopened_without_recreating_or_syncing(self):
        identifier = "b"*64
        project = dev_volume.FIRMWARE_PROJECT
        self.container.cmd = ["docker"]
        self.container.prepare.return_value = dict(imageId=self.container.data["image"])
        self.container.resource.return_value = json.dumps(compose()).encode()
        row = dict(State={"Running":True}, Name="/"+project+"-ubuntu-1", Image=self.container.data["image"], HostConfig=dict(Privileged=False),
                   Config=dict(User="builder",Labels={"com.docker.compose.project":project,
                                                      "com.docker.compose.service":"ubuntu"}),
                   Mounts=[dict(Type="volume",Name=project+"_home",RW=True,Destination="/home/builder")])
        def execute(args,**kw):
            out = b""
            if args[0]=="ps":
                self.assertIn("--no-trunc", args)
            elif args[0]=="compose":
                self.assertEqual(args[args.index("--file")+1], "-")
                self.assertEqual(json.loads(kw["input"]), compose())
                self.assertEqual(kw["env"]["BOARDDUET_IMAGE"],self.container.data["image"])
                if "up" in args:
                    self.assertIn("--no-recreate",args)
                    self.assertIn("--no-build",args)
                    self.assertEqual(args[args.index("--pull")+1],"never")
                else:
                    self.assertIn("ps",args)
                    out = identifier.encode()
            elif args[:2]==["container","inspect"]:
                out=json.dumps(row).encode()
            else:
                self.assertEqual(args[:2],["exec",identifier])
            return subprocess.CompletedProcess(args,0,out)
        self.container.execute.side_effect=execute
        with patch.object(editor,"launch") as launch, patch.object(editor,"extension_installed",return_value=True):
            self.assertEqual(dev_volume.open_firmware(self.container,None),dict(editor=False))
            launch.assert_called_once_with(["docker","exec","-it",identifier,"bash","-i"],terminal=True)
            self.assertEqual(dev_volume.open_firmware(self.container,Path("Code.exe")),dict(editor=True))
            self.assertTrue(launch.call_args.args[0][-1].endswith("/home/builder/rk3506"))
            row["Image"]="sha256:"+"c"*64
            with self.assertRaises(Fault) as wrong:
                dev_volume.open_firmware(self.container,None)
            self.assertEqual(wrong.exception.code,"IMAGE_CHANGED")
            row["Image"]=self.container.data["image"]
            row["Mounts"][0]["Type"]="bind"
            with self.assertRaises(Fault):
                dev_volume.open_firmware(self.container,None)
            self.assertEqual(launch.call_count,2)
        commands=str(self.container.execute.call_args_list)
        for forbidden in ("volume rm","--force-recreate","git clone","build.sh","prepare.py"):
            self.assertNotIn(forbidden,commands)

    def test_signer_export_rejects_paths_and_links(self):
        for name,kind in (("../bad",tarfile.REGTYPE),("demo.pgsapp",tarfile.SYMTYPE)):
            stream=io.BytesIO()
            with tarfile.open(fileobj=stream,mode="w") as archive:
                item=tarfile.TarInfo(name)
                item.type=kind
                archive.addfile(item)
            stream.seek(0)
            with self.assertRaises(Fault):
                dev_container.export_package(stream,self.dir,"demo","a"*64)
            self.assertEqual(list(self.dir.iterdir()),[])
