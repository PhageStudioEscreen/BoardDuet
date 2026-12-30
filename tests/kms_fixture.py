"""Run the bundled reader against synthetic DRM ioctls; also works under ARM user-mode QEMU."""
import builtins
import errno
from ctypes import c_uint32, c_uint64
import fcntl
import io
import os
from pathlib import Path
import struct
import sys


def simulate(scenario):
    reader = Path(__file__).resolve().parents[1]/"boardduet/drm_reader.py"
    assert sys.stdin.buffer.read() == reader.read_bytes()
    code = compile(reader.read_bytes(), "reader", "exec")
    fd = os.memfd_create("test-scanout")
    os.write(fd, (b"\x01\x02\x03\x00"*240 + b"\xff"*64)*536)
    props = {b"ACTIVE": 1, b"CRTC_ID": 11, b"FB_ID": 55, b"SRC_X": 0, b"SRC_Y": 0,
             b"CRTC_X": 0, b"CRTC_Y": 0, b"SRC_W": 240 << 16, b"SRC_H": 536 << 16,
             b"CRTC_W": 240, b"CRTC_H": 536, b"rotation": 1, b"alpha": 65535}
    if scenario == "scaled":
        props[b"CRTC_W"] = 200
    waited = False
    opened = dropped = False
    handles = set()

    def ioctl(device, command, buf=None):
        nonlocal waited, dropped
        assert os.path.samestat(os.fstat(device), os.fstat(fd))
        if command == 0x641f:
            assert not dropped
            dropped = True
            if scenario != "implicit":
                raise OSError(errno.EINVAL, "already a non-master")
            return
        assert dropped
        if command == 0x40086409:
            handle, pad = struct.unpack("<II", buf)
            assert not pad
            handles.remove(handle)
            waited = False
            return
        nr = command & 255
        if nr == 13:
            assert command == 0x4010640d and struct.unpack("<QQ", buf) == (3, 1)
            return
        assert command == (0xc0006400 | len(buf) << 16 | nr)
        if nr in (0xa0, 0xb5):
            addr, = struct.unpack_from("<Q", buf, 8 if nr == 0xa0 else 0)
            count = 2 if scenario == "layers" and nr == 0xb5 else 1
            c_uint32.from_address(addr).value = 11 if nr == 0xa0 else 31
            if count == 2:
                c_uint32.from_address(addr+4).value = 32
            struct.pack_into("<I", buf, 36 if nr == 0xa0 else 8, count)
        elif nr == 0xb6:
            fb = 56 if waited and scenario == "flip" else 55
            if scenario != "blank":
                struct.pack_into("<II", buf, 4, 11, fb)
        elif nr == 0xa1:
            assert struct.unpack_from("<I", buf, 12)[0] == 11
            struct.pack_into("<I4xH8xH", buf, 32, 1, 240, 536)
        elif nr == 0xb9:
            keys, values, _, obj, kind = struct.unpack_from("<QQIII", buf)
            assert (obj, kind) in ((11, 0xcccccccc), (31, 0xeeeeeeee))
            for i, value in enumerate(props.values()):
                c_uint32.from_address(keys+i*4).value = i+1
                c_uint64.from_address(values+i*8).value = value
            struct.pack_into("<I", buf, 16, len(props))
        elif nr == 0xaa:
            key, = struct.unpack_from("<I", buf, 16)
            struct.pack_into("<32s", buf, 24, list(props)[key-1])
        elif nr == 0xce:
            assert struct.unpack_from("<I", buf)[0] == 55
            assert not handles
            if scenario != "denied":
                handles.add(19)
            struct.pack_into("<II4sII", buf, 4, 240, 536, b"XR24", 2, 0 if scenario == "denied" else 19)
            struct.pack_into("<I", buf, 36, 1024)
            if scenario == "tiled":
                struct.pack_into("<Q", buf, 72, 1)
        elif nr == 0xb3:
            assert struct.unpack_from("<I", buf)[0] == 19
        elif nr == 0x3a:
            assert struct.unpack_from("<II", buf) == (1, 1)
            struct.pack_into("<I", buf, 4, 100)
            waited = True
        elif nr == 0x3b:
            assert waited and struct.unpack_from("<I", buf)[0] == 11
            struct.pack_into("<IQ", buf, 4, 1, 102 if scenario == "reused" else 100)
        else:
            raise AssertionError("unexpected DRM request")

    def model(path, mode):
        assert (path, mode) == ("/proc/device-tree/model", "rb")
        return io.BytesIO(b"PhageStudio EScreen 1.91\0" if scenario != "model" else b"other")

    def card(path, flags):
        nonlocal waited, opened
        assert not opened
        opened = True
        waited = False
        assert path == "/dev/dri/card0" and flags == os.O_RDONLY | os.O_CLOEXEC
        return os.dup(fd)

    fcntl.ioctl, builtins.open, os.open = ioctl, model, card
    try:
        exec(code, {"__name__": "__main__"})
    finally:
        assert not handles
        if scenario == "model":
            assert not opened
        else:
            assert opened and dropped


if __name__ == "__main__":
    simulate(sys.argv[1])
