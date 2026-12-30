"""In-memory device tools and sample partition data used by the test suites."""
import threading
from pathlib import Path

PARAMETER = (
    "TYPE: GPT\r\n"
    "CMDLINE: mtdparts=rk29xxnand:0x00002000@0x00002000(uboot),"
    "0x00006000@0x00004000(boot),0x00300000@0x0000a000(rootfs),"
    "-@0x0030a000(userdata:grow)\r\nuuid:rootfs=some-id\r\n"
)


class FakeTools:
    def __init__(self):
        self.writes = []
        self.fb = "FB1\tfastboot\n"
        self.ld = "List of rockusb connected(1)\nDevNo=1 LocationID=123 Mode=Loader\n"
        self.sizes = "(bootloader) partition-size:boot: 0x100000\npartition-size:uboot: 1234"
        self.adb = "List of devices attached\nADB1\tdevice usb:1-2\n"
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
        if args[1:4] == ["-s", "ADB1", "shell"]:
            return "6.1.test\n"
        if "pull" in args:
            Path(args[-1]).write_bytes(b"device data")
            return "OK"
        if "push" in args:
            return "OK"
        raise AssertionError(args)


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
