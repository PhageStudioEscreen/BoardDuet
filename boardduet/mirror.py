"""One authenticated local home preview. No Agent RPC, pairing or image cache."""
import contextlib
import json
import re
import struct
import subprocess
import threading
import time
import zlib

from boardduet.core import ROOT, Fault, require
from boardduet.screen import ERRORS

HEADER = re.compile(rb"BD2 (XR24|RG16) ([0-9]{3,4}) ([0-9]{1,6}) ([0-9]{1,10}) ([0-9]{1,2})\r?\n")
JPEG_HEADER = re.compile(rb"BD2 JPEG (95|85|65) ([0-9]{1,6}) ([0-9]{1,6}) ([0-9]{1,10}) ([0-9]{1,2})\r?\n")
KEYS = ("ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Enter", "Escape", "Backspace")
IDLE = b"- 0 0\n"
ABSOLUTE, UNCHANGED = 16, 32
WAITING, DEVICE_TASK = 64, 128
JPEG = 256  # websocket: the stride field now carries the applied quality
POINTER = ("Down", "Move", "Hold", "Up", "Cancel")


def valid_jpeg(data):
    """Accept only the producer's baseline 536x240 JPEG before browser decode."""
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        return False
    pos = 2
    while pos + 4 <= len(data):
        marker, length = struct.unpack_from(">HH", data, pos)
        if length < 2 or pos + 2 + length > len(data):
            return False
        if marker == 0xffc0:
            return length == 17 and data[pos+4:pos+10] == struct.pack(">BHHB", 8, 240, 536, 3)
        if marker not in (0xffe0, 0xffdb, 0xffc4):  # JFIF, quantization, Huffman tables
            return False
        pos += 2 + length
    return False


def frame(stream, previous=None):
    line = stream.readline(2048)
    app = None
    if line.startswith(b"BD2 APP "):
        require(previous is None and line.endswith(b"\n"), "FRAME_MODE", "应用信息与画面不匹配")
        try:
            app = json.loads(line[8:])
        except (ValueError, RecursionError):
            raise Fault("FRAME_MODE", "应用信息无效") from None
        fields = {"name", "version", "author"}
        require(isinstance(app, dict) and set(app) in (fields, fields | {"id"}) and app["name"]
                and all(type(app[k]) is str and len(app[k]) <= 48 and app[k].isprintable() for k in fields)
                and ("id" not in app or isinstance(app["id"], str)
                     and re.fullmatch("[A-Za-z_][A-Za-z0-9_]{0,99}", app["id"])),
                "FRAME_MODE", "应用信息无效")
        line = stream.readline(96)
        require(line.startswith(b"BD2 JPEG "), "FRAME_MODE", "应用信息缺少新画面")
    if not line:
        raise EOFError
    if line in (b"BD2 WAIT\n", b"BD2 WAIT\r\n"):
        return 0, WAITING, b""
    jpeg = JPEG_HEADER.fullmatch(line)
    if jpeg:
        stride, size, extra, checksum, inputs = map(int, jpeg.groups())
        require((size == 0 if inputs & UNCHANGED else 4 <= size <= 536*240*4) and extra <= size,
                "FRAME_STRIDE", "设备返回的 JPEG 长度无效")
        encoding = JPEG
    else:
        header = HEADER.fullmatch(line)
        require(header, "FRAME_MODE", "设备返回的预览格式无效")
        stride, extra, checksum, inputs = map(int, header.groups()[1:])
        step = 4 if header[1] == b"XR24" else 2
        size = stride * 536
        require(240*step <= stride <= 1280 and stride % step == 0 and extra <= size,
                "FRAME_STRIDE", "设备返回的预览尺寸无效")
        encoding = 4 if step == 2 else 0
    require(not inputs & ~(1 | 2 | 8 | ABSOLUTE | UNCHANGED), "FRAME_MODE", "设备返回的预览标志无效")
    flags = inputs | encoding
    if flags & UNCHANGED:
        require(previous == (stride, encoding) and not extra and not checksum,
                "FRAME_MODE", "缺少可复用的上一帧")
        return stride, flags, b""
    translated = line.endswith(b"\r\n")
    data = stream.read(size + extra if translated else size)
    if translated:
        data = data.replace(b"\r\n", b"\n")
    require(len(data) == size and zlib.crc32(data) == checksum, "FRAME_HASH", "画面传输不完整")
    require(not jpeg or valid_jpeg(data), "FRAME_MODE", "设备返回的 JPEG 格式无效")
    return (stride, flags, data, app) if app else (stride, flags, data)


def command(message, seq, flags):
    # Only exact navigation gestures and bounded coordinates/deltas.
    # No free text, device filenames, raw evdev data or shell parameters.
    require(isinstance(message, list) and len(message) in (4, 5, 6), "BAD_INPUT", "无效的预览回执")
    number, key, dx, dy = message[:4]
    suffix = ""
    if len(message) >= 5:
        quality = message[4]
        require(flags & JPEG and type(quality) is int and quality in (95, 85, 65),
                "BAD_INPUT", "未知预览画质")
        suffix = f" {quality}"
        if len(message) == 6:
            fps = message[5]
            require(type(fps) is int and fps in (0, 30, 45, 60), "BAD_INPUT", "未知预览帧率")
            suffix += f" {fps}"
    require(type(number) is int and number == seq and type(dx) is int and type(dy) is int and isinstance(key, str),
            "BAD_INPUT", "画面已变化或不支持此操作")
    ok = (flags & ABSOLUTE and key in POINTER and 0 <= dx < 536 and 0 <= dy < 240) or (
        not dx and not dy and (key == "-" or flags & 1 and key in KEYS))
    require(ok, "BAD_INPUT", "操作不在当前画面范围内")
    return f"{key} {dx} {dy}{suffix}\n".encode("ascii")


@contextlib.contextmanager
def adb_stream(tool, target):
    # Load the fixed reader into an isolated interpreter. Keep stdin available
    # for acknowledgements. Neither the source nor frames are written to disk.
    source = b"\n".join((ROOT/"boardduet"/name).read_bytes().replace(b"\r\n", b"\n")
                        for name in ("drm_reader.py", "mirror_device.py"))
    source += (b"\ntry:\n    run_preview()\n"
               b"except PermissionError:\n    sys.exit(PERMISSION)\n"
               b"except (OSError, ValueError, OverflowError):\n    sys.exit(UNAVAILABLE)\n")
    recipe = "exec /usr/bin/python3 -I -S -B -c 'import sys;exec(sys.stdin.buffer.read(%d),{})'" % len(source)
    args = [str(tool), "-s", target, "shell", "-T", "-e", "none", recipe]
    with subprocess.Popen(args, cwd=ROOT, stdin=-1, stdout=-1, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        # Unblock a read even when USB stalls mid-frame. The board requires
        # a fresh acknowledgement before sending another frame.
        stop = threading.Event()
        deadline = time.monotonic() + 6

        def watchdog():
            while not stop.wait(.2):
                if time.monotonic() > deadline:
                    proc.kill()
                    return

        previous = None

        def read(action):
            nonlocal deadline, previous
            deadline = time.monotonic() + 5
            if action:
                proc.stdin.write(action)
                proc.stdin.flush()
            try:
                result = frame(proc.stdout, previous)
                previous = None if result[1] == WAITING else (result[0], result[1] & (JPEG | 4))
                return result
            except EOFError:
                raise Fault(*ERRORS.get(proc.wait(), ("FRAME_UNAVAILABLE", "设备已断开或无法读取画面")))

        guard = threading.Thread(target=watchdog, daemon=True)
        guard.start()
        try:
            proc.stdin.write(source)
            proc.stdin.flush()
            yield read
        finally:
            stop.set()
            if proc.poll() is None:
                proc.kill()
            guard.join()


def serve(server, ws, start):
    b = server.backend
    require(isinstance(start, dict) and set(start) == {"board", "target", "code"}
            and server.auth.valid(start["code"]), "UNAUTHORIZED", "请在本机登录")
    require(b.mirror_lock.acquire(blocking=False), "PREVIEW_BUSY", "另一个窗口正在预览")
    try:
        cfg = b.cfg
        require(start["board"] == cfg["board"] and start["target"] == cfg["adb"] and cfg["adb"],
                "TARGET_CHANGED", "设备绑定已改变")

        def valid():
            return (ws.connected and not server.closing.is_set() and server.auth.valid(start["code"])
                    and b.cfg is cfg and not b.active and not b.loader.worker and not b.stopping)

        def interrupts_preview():
            # A release backup never replaces the foreground executable.
            worker = b.programs.worker
            return worker is not None and not getattr(worker, "backup_only", False)

        with contextlib.ExitStack() as source:
            seq, action, read = 0, None, None
            while valid():
                if read is None and not b.programs.worker:
                    try:
                        with b.exclusive(start["board"], allow_lease=True):
                            if not valid():
                                return
                            target = b.target("adb", update_adb=True)
                            tool = b.tools["adb"]
                    except Fault as exc:
                        if exc.code != "DEVICE_BUSY":
                            raise
                    else:
                        read = source.enter_context(server.mirror_source(tool, target))
                        action = None
                sample = read(action) if read is not None and not interrupts_preview() else None
                app = None
                if sample is None or interrupts_preview():
                    # A task can start mid-read. Drop both that frame and its
                    # input; never run the previous command twice on resume.
                    source.close()
                    read = None
                    stride, flags, pixels = 0, DEVICE_TASK, b""
                else:
                    stride, flags, pixels = sample[:3]
                    if len(sample) == 4:
                        app = sample[3]
                del sample
                if not valid():
                    return
                seq += 1
                sent = time.monotonic()
                if app:
                    ws.send(json.dumps({"app": app}))
                ws.send(struct.pack("<IHH", seq, stride, flags) + pixels)
                del pixels
                # Stop-and-wait: a hidden/frozen browser never accumulates
                # frames, and delayed input never reaches the next session.
                reply = ws.receive(timeout=3)
                if not isinstance(reply, str) or not valid():
                    return
                action = command(json.loads(reply), seq, flags)
                if flags == DEVICE_TASK:
                    time.sleep(.15)
                if action != IDLE and time.monotonic() - sent > (.3 if flags & ABSOLUTE else .8):
                    return
    finally:
        b.mirror_lock.release()
