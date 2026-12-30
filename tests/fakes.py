"""In-memory device tools and sample partition data used by the test suites."""
import base64
import hashlib
import threading
from pathlib import Path


def fake_frame(tool, target, cancelled):
    """Synthetic DRM corners (landscape: red/green/blue/white) and padded scanlines."""
    assert target == "ADB1" and not cancelled.is_set()
    data = bytearray(1024 * 536)
    for x, y, bgr in [(0, 0, "0000ff"), (535, 0, "00ff00"), (0, 239, "ff0000"), (535, 239, "ffffff")]:
        pos = x * 1024 + (239-y)*4
        data[pos:pos+3] = bytes.fromhex(bgr)
    return dict(width=240, height=536, stride=1024, format="XR24", planes=1, bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(), data=base64.b64encode(data).decode())


class FakeDeployment:
    pick = "install:" + "a"*64

    def __init__(self):
        self.applied = []

    def __call__(self, tool, target, params):
        assert target == "ADB1"
        item = dict(app="clock", name="时钟", version="1.1.0", source="lab", pick=self.pick)
        if params["action"] == "list":
            return dict(items=[item], skipped=0)
        assert params["pick"] == self.pick
        if params["action"] == "plan":
            return dict(item, current="1.0.0", risks=["unofficial"], token="b"*64, sha256="a"*64, publisher="c"*64,
                        core="libpgs_core_2ab798df13cbb31e.so.0.1.1", install_runtime=False, required=2097152)
        assert params == dict(action="apply", pick=self.pick, token="b"*64, accept=["unofficial"])
        self.applied.append(params)
        return dict(token=params["token"], version=item["version"], verified="installed")


def project_fixture(folder, sdk="OK", *, forged=False, pause=False, signing=False):
    """A disposable host CLI speaking the real single-file program protocol."""
    path = folder/"tools/escreen"
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(f"SDK={sdk!r}\nFORGE={forged!r}\nPAUSE={pause!r}\nSIGNING={signing!r}\n" + r'''
import json, os, subprocess, sys, time
from pathlib import Path
argv = sys.argv[1:]
assert argv[-1] == "--json"
assert "RKCTL_HOME" not in os.environ and "RKCTL_PROFILE" not in os.environ
with Path("calls").open("a") as stream:
    print(" ".join(argv[:2]), file=stream)
reply = dict(v=1,cli="escreen",version="0.1.0",status="ok",errors=[],artifacts=[],result={})
def fail(code):
    reply.update(status="error", errors=[dict(code=code,hint="PRIVATE_HINT")])
if argv == ["capabilities","--json"]:
    reply["result"] = dict(commands=["doctor --device","device status","device screenshot","device deploy-list",
                                     "device deploy"],transport="boardduet.program.v1")
    if SIGNING: reply["result"]["commands"].extend(["developer-key", "app-info", "device build-stage"])
elif argv[0]=="app-info":
    import hashlib
    path=Path("apps")/argv[1]/"base/info.json"
    info=json.loads(path.read_bytes())
    if "--update" in argv:
        data=json.load(sys.stdin)
        if data.pop("revision")!=hashlib.sha256(path.read_bytes()).hexdigest():
            fail("MANIFEST_CHANGED")
        else:
            info.update(version=data["version"],author=data["author"])
            for k in ("name","description"):
                info[k]={"zh-cn":data[k+"_zh"],"en":data[k+"_en"]}
            path.write_text(json.dumps(info))
    reply["result"]=dict(app=argv[1],revision=hashlib.sha256(path.read_bytes()).hexdigest(),
        version=info["version"],author=info["author"],name_zh=info["name"]["zh-cn"],name_en=info["name"]["en"],
        description_zh=info["description"]["zh-cn"],description_en=info["description"]["en"])
elif argv == ["doctor","--device","--json"]:
    if SDK != "OK": fail(SDK)
elif argv[0]=="device" and argv[1] in ("status","screenshot","deploy-list","deploy","build-stage"):
    flags = dict(x[2:].split("=",1) for x in argv[2:-1] if x.startswith("--") and x!="--inline")
    if argv[1]=="build-stage":
        import hashlib
        path=Path("apps")/argv[2]/"base/info.json"
        assert flags.pop("manifest")==hashlib.sha256(path.read_bytes()).hexdigest()
        assert flags.pop("fingerprint")=="a"*64
    key = flags.pop("request-id",None)
    pick = flags.pop("pick",None)
    assert set(flags)=={"board","station","program","session"}
    def query(*args):
        cmd=[sys.executable,"-I",os.environ["PGS_RKCTL_REMOTE"],*args,"--json"]
        cmd += ["--"+k+"="+v for k,v in flags.items() if k!="station"]
        return json.loads(subprocess.check_output(cmd))
    if not FORGE:
        status=query("doctor")
        assert status["station"]==flags["station"]
        if not query("devices","list")["result"]["adb"]: fail("ADB_OFFLINE")
        if PAUSE:
            Path("scanned").touch()
            for _ in range(400):
                if Path("release").exists(): break
                time.sleep(.01)
    reply["result"] = dict(board=flags["board"],station=flags["station"],program_id=flags["program"].split(":")[1],
                           session=flags["session"],system="linux",adb="online",secret="PRIVATE_DATA")
    if not FORGE:
        reply["result"]["can_request_screen"] = status["result"]["program"]["scope"] in ("full", "ask", "screen")
        reply["result"]["can_deploy"] = status["result"]["program"]["scope"] in ("full", "ask", "deploy")
        if argv[1]=="deploy-list":
            query("deploy","list")
        if argv[1]=="deploy":
            query("deploy","submit","--pick="+pick,"--request-id="+key)
        if argv[1]=="build-stage":
            sha=hashlib.sha256(path.read_bytes()).hexdigest()
            answer=query("adb","push",str(path),"/tmp/boardduet/"+sha+".pgsapp","--request-id="+key)
            reply["result"]["transfer"]=answer["result"]
    if argv[1]=="screenshot":
        import base64, hashlib, struct, zlib
        assert key and "--inline" in argv
        row=query("adb","frame","--request-id="+key)["result"]
        def chunk(name,data):
            return struct.pack(">I",len(data))+name+data+struct.pack(">I",zlib.crc32(name+data))
        png=b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",536,240,8,2,0,0,0))
        png+=chunk(b"IDAT",zlib.compress((b"\0"+b"\x10\x70\x65"*536)*240))+chunk(b"IEND",b"")
        reply["result"]["screenshot"]=dict(bytes=len(png),png=base64.b64encode(png).decode(),
            sha256=hashlib.sha256(png).hexdigest(),frame_sha256=row["sha256"],request_id=key,recipient=row["recipient"])
else: raise AssertionError(argv)
print(json.dumps(reply))
sys.exit(0 if reply["status"]=="ok" else 2)
''', encoding="utf-8")
    return path

PARAMETER = (
    "TYPE: GPT\r\n"
    "CMDLINE: mtdparts=rk29xxnand:0x00002000@0x00002000(uboot),"
    "0x00006000@0x00004000(boot),0x00300000@0x0000a000(rootfs),"
    "-@0x0030a000(userdata:grow)\r\nuuid:rootfs=some-id\r\n"
)


class FakeFiles:
    """One binary asset which crosses two chunk boundaries, including non-UTF8 and NUL."""
    data = bytes(range(256))*4097

    def __init__(self):
        self.calls = []
        self.written = []

    def __call__(self, tool, row, path, cancelled):
        self.calls.append(row["direction"])
        if row["direction"] == "pull":
            path.write_bytes(self.data)
        else:
            self.written.append(path.read_bytes())
        data = path.read_bytes()
        return len(data), hashlib.sha256(data).hexdigest()


class FakeTools:
    def __init__(self):
        self.writes = []
        self.fb = "FB1\tfastboot\n"
        self.ld = "List of rockusb connected(1)\nDevNo=1 LocationID=123 Mode=Loader\n"
        self.sizes = "(bootloader) partition-size:boot: 0x100000\npartition-size:uboot: 1234"
        self.adb = "List of devices attached\nADB1\tdevice usb:1-2\n"
        self.model = ""
        self.wait = None
        self.started = threading.Event()

    def __call__(self, args, log=None, **kwargs):
        if log:
            self.writes.append(args)
            self.started.set()
            log("writing")
            if self.wait:
                self.wait.wait(3)
            return "OKAY"
        if args[1] == "ld":
            return self.ld
        if args[1] == "devices":
            return self.adb if Path(args[0]).stem == "adb" else self.fb
        if "getvar" in args:
            return self.sizes
        if args[1] == "-s" and args[3:] == ["shell", "cat", "/proc/device-tree/model"]:
            return self.model
        if args[1:4] == ["-s", "ADB1", "shell"]:
            return "6.1.test\n"
        if "pull" in args:
            Path(args[-1]).write_bytes(b"device data")
            return "OK"
        if "push" in args:
            return "OK"
        raise AssertionError(args)


class LoaderTools(FakeTools):
    """Change only the simulated USB inventory, never a physical board."""
    empty = "List of rockusb connected(0)"
    device = "List of rockusb connected(1)\nDevNo=1 LocationID=123 Mode=Loader"

    def __init__(self):
        super().__init__()
        self.model = "PhageStudio EScreen 1.91"
        self.fb = ""
        self.ld = self.empty
        self.loader = self.device
        self.restored = self.adb
        self.operations = []

    def __call__(self, args, **kwargs):
        if args[1:] == ["-s", "ADB1", "reboot", "loader"]:
            self.operations.append("reboot loader")
            self.adb, self.ld = "", self.loader
            return ""
        if args[1:] == ["rd"]:
            self.operations.append("rd")
            self.adb, self.ld = self.restored, self.empty
            return ""
        return super().__call__(args, **kwargs)


def fake_adb_console(folder):
    """PTY-like echo fixture; never interpret input as a host shell command."""
    path = folder / "adb"
    path.write_text(r'''#!/usr/bin/env python3
import os
import sys
assert sys.argv[1:] == ["-s", "ADB1", "shell", "-tt", "-e", "none"]
os.write(1, b"device-ready\r\n$ ")
line = b""
cwd = b"/"
while chunk := os.read(0, 1024):
    for key in chunk:
        if key == 3:
            line = b""
            os.write(1, b"^C\r\n$ ")
        elif key == 13:
            if line.startswith(b"cd "):
                cwd = line[3:]
            result = {b"pwd": cwd, b"uname -r": b"6.1.test"}.get(line, b"")
            os.write(1, b"\r\n" + result + b"\r\n$ ")
            line = b""
        else:
            line += bytes([key])
            os.write(1, bytes([key]))
''', encoding="utf-8")
    path.chmod(0o755)
    return path
