"""ESCREEN 1.91 live preview. Sent over one raw ADB shell after drm_reader.py.

Only a local workstation can open this channel. No files, network listeners,
arbitrary input codes or keyboard reads. This file is not imported by the host.
"""
import contextlib
import json
import os
import re
import select
import socket
import stat
import struct
import sys
import time
import zlib


KEYS = {"ArrowLeft": 105, "ArrowRight": 106, "ArrowUp": 103, "ArrowDown": 108,
        "Enter": 28, "Escape": 1, "Backspace": 14}
PREFIX = "/dev/input/by-path/platform-ff0d0000.serial-event-"
EVENT = struct.Struct("<iiHHi")  # RK3506 armv7 evdev ABI
SYN = EVENT.pack(0, 0, 0, 0, 0)


def open_port(mouse):
    import fcntl
    fd = os.open(PREFIX + ("mouse" if mouse else "kbd"), os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        name = bytearray(128)
        fcntl.ioctl(fd, 0x80804506, name)  # EVIOCGNAME(128)
        expected = b"serial0-0 4152:A401 " + (b"Mouse" if mouse else b"Keyboard")
        if (not stat.S_ISCHR(info.st_mode) or os.major(info.st_rdev) != 13
                or name.split(b"\0", 1)[0] != expected):
            raise OSError("Unexpected UART input")
        return fd
    except BaseException:
        os.close(fd)
        raise


def tap(code):
    # Never hold a key across an ADB round trip.
    return EVENT.pack(0, 0, 1, code, 1) + SYN + EVENT.pack(0, 0, 1, code, 0) + SYN


def send(mouse, events):
    fd = open_port(mouse)
    try:
        if os.write(fd, events) != len(events):
            raise OSError("Incomplete input event")
    finally:
        os.close(fd)


def apply_input(line):
    key, x, y = line.decode("ascii").split()
    if x != "0" or y != "0" or key not in (*KEYS, "-"):
        raise ValueError
    if key in KEYS:
        send(False, tap(KEYS[key]))


class Pointer:
    """The foreground app is replaced on every DRM handover. Never replay
    a gesture into a new process. Without the absolute endpoint, no clicks."""
    def __init__(self):
        self.sock = None
        self.next_probe = 0

    def probe(self, now, producer=None):
        if self.sock and select.select([self.sock], [], [], 0)[0]:
            self.close()
            # Advertise one frame without pointer access on app handover.
            # The browser must release the old gesture before renegotiation.
            return
        if self.sock or now < self.next_probe:
            return
        self.next_probe = now + 1
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            sock.settimeout(.12)
            sock.connect(b"\0pgs.pointer.v1")
            pid, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != 0 or (producer is not None and producer != pid) or sock.recv(3) != b"P1":
                raise OSError
            self.sock = sock
        except OSError:
            sock.close()

    def close(self):
        if self.sock:
            self.sock.close()
            self.sock = None

    def apply(self, line, dark):
        action, sx, sy = line.split()
        x, y = int(sx), int(sy)
        if action in (b"Down", b"Move", b"Hold", b"Up", b"Cancel"):
            if not self.sock or not (0 <= x < 536 and 0 <= y < 240):
                raise ValueError
            if dark and action == b"Down":
                send(True, EVENT.pack(0, 0, 2, 0, 1) + SYN)
            stamp = int(time.monotonic()*1000) & 0xffffffff
            self.sock.sendall(struct.pack("<cHHI", b"C" if dark else action[:1], x, y, stamp))
        else:
            apply_input(line)


def input_flags():
    try:
        os.close(open_port(False))
        return 1
    except OSError:
        return 0


def app_info(pid):
    """Only the verified foreground endpoint can select an installed manifest."""
    try:
        # An atomic development update may replace only the executable
        # while the current process still uses its original inode.
        exe = os.readlink(f"/proc/{pid}/exe").removesuffix(" (deleted)")
        match = re.fullmatch(r"/usr/lib/pgs/apps/([a-zA-Z_][a-zA-Z_0-9]{0,99})/pgs_\1", exe)
        if not match:
            return None
        path = os.path.dirname(exe) + "/info.json"
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as src:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                return None
            manifest = json.loads(src.read(65536))
        if not isinstance(manifest, dict) or manifest.get("id") != match[1]:
            return None
        names = manifest.get("name")
        name = (names.get("zh-cn") or names.get("en")) if isinstance(names, dict) else None

        def field(text):
            return text[:48] if isinstance(text, str) and text.isprintable() else ""

        return dict(id=match[1], name=field(name) or match[1][:48], version=field(manifest.get("version")),
                    author=field(manifest.get("author")))
    except (OSError, ValueError, RecursionError):
        return None


class Preview:
    """Read a single foreground LVGL producer. Older apps have no listener
    and retain the verified DRM path. Never join frames across connections."""
    def __init__(self, fallback):
        self.fallback = fallback
        self.sock = None
        self.last = None
        self.pid = self.app = None
        self.probe_at = 0
        self.legacy_at = 0
        self.quality = 65

    def close(self):
        if self.sock is not None:
            self.sock.close()
            # The old display disappears before the new app binds. Keep
            # probing for LVGL throughout handover instead of briefly
            # resuming raw frames / controls on an unconfirmed display.
            self.legacy_at = time.monotonic() + 1.5
        self.sock = self.last = None
        self.pid = self.app = None

    def connected(self):
        # No bytes are expected between requests: readability means the
        # old foreground process went away (or violated the protocol).
        return self.sock is not None and not select.select([self.sock], [], [], 0)[0]

    def __call__(self):
        if self.sock is None:
            if time.monotonic() < self.probe_at:
                return self.fallback()
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(.6)
            try:
                sock.connect(b"\0pgs.preview.v1")
            except (ConnectionRefusedError, FileNotFoundError):
                sock.close()
                if time.monotonic() < self.legacy_at:
                    return None
                self.probe_at = time.monotonic() + .2
                return self.fallback()
            except OSError:
                sock.close()
                return None
            pid, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != 0:
                sock.close()
                raise PermissionError
            self.sock = sock
            self.pid = pid
            self.app = app_info(pid)
        try:
            self.sock.sendall(bytes([self.quality]))
            size, = struct.unpack("<I", self._read(4))
            if size == 0:
                return self.last if self.last and self.last[1] == self.quality else None
            if not 4 <= size <= 536 * 240 * 4:
                raise ValueError("bad preview size")
            self.last = b"JPEG", self.quality, self._read(size)
            return self.last
        except OSError:
            self.close()
            return None

    def _read(self, size):
        data = bytearray()
        while len(data) < size:
            chunk = self.sock.recv(size - len(data))
            if not chunk:
                raise ConnectionError
            data.extend(chunk)
        return bytes(data)


def run_preview():
    check_model()
    with contextlib.ExitStack() as stack:
        fd = None

        def legacy():
            nonlocal fd
            if fd is None:
                fd = stack.enter_context(reader())
            return next_frame(fd, preview=True)

        source = stack.enter_context(contextlib.closing(Preview(legacy)))
        stream(source)


class FramePacer:
    """Zero selects automatic pacing. Only count busy time, not rate-limit sleep."""

    def __init__(self, limit=30):
        self.limit = limit
        self.rate = limit or 30
        self.reset()

    def reset(self):
        self.samples = self.updates = 0
        self.busy = 0.

    def interval(self, work, changed, idle):
        if idle:
            self.reset()
            return .15
        if not self.limit:
            self.samples += 1
            self.updates += changed
            self.busy += work
            # About a second per window. Upgrade only with headroom at the
            # *next* rate, so small timing fluctuations don't cause oscillation.
            if self.samples >= self.rate:
                usage = self.busy / self.samples
                motion = self.updates / self.samples
                if motion < .45 or usage * self.rate > .82:
                    self.rate = max(15, self.rate - 15)
                elif motion > .82 and usage * (self.rate + 15) < .70:
                    self.rate = min(45, self.rate + 15)
                self.reset()
        return 1 / self.rate


def stream(capture):
    out = sys.stdout.buffer
    flags = input_flags()
    first = True
    waiting = False
    pointer = Pointer()
    pacer = FramePacer()
    previous = None
    idle_since = time.monotonic()
    brightness_at = 0
    dark = False
    while True:
        begin = time.monotonic()
        # When the ACK has already arrived, handle it before encoding. In
        # particular, don't encode twice per drag or quality change. A slow
        # ACK can still overlap a speculative capture, never a queued frame.
        jpeg = previous is not None and previous[0] == b"JPEG"
        early = jpeg and bool(select.select([sys.stdin], [], [], 0)[0])
        frame = previous if early else capture()
        if frame and previous and frame[0] != previous[0]:
            frame = None  # changing producer is a handover, not a content update
        acted = False
        if not first:
            if not early and not select.select([sys.stdin], [], [], 5)[0]:
                return
            line = sys.stdin.buffer.readline(64)
            if not line or not line.endswith(b"\n"):
                return
            refresh = early
            if jpeg:
                if frame and not capture.connected():
                    capture.close()
                    frame = None
                parts = line[:-1].split(b" ")
                if len(parts) in (4, 5):
                    quality = parts[3]
                    if quality not in (b"95", b"85", b"65"):
                        return
                    if len(parts) == 5:
                        if parts[4] not in (b"0", b"30", b"45", b"60"):
                            return
                        if int(parts[4]) != pacer.limit:
                            pacer = FramePacer(int(parts[4]))
                            acted = True
                    line = b" ".join(parts[:3]) + b"\n"
                    capture.quality = int(quality)
                    if frame and frame[1] != capture.quality:
                        refresh = acted = True
                elif len(parts) != 3:
                    return
            if frame is not None and not waiting and line != b"- 0 0\n":
                try:
                    acted = True
                    pointer.apply(line, dark)
                except OSError:
                    if pointer.sock:
                        pointer.close()
                    else:
                        flags = 0  # input disconnected; remain read-only
                else:
                    refresh = True
            if refresh and frame is not None:
                frame = capture()
                if frame and previous and frame[0] != previous[0]:
                    frame = None
        first = False
        if frame is None:
            if not waiting:
                pointer.close()
                previous = None
                waiting = True
                pacer.reset()
                idle_since = begin
            # Keep the existing USB shell alive. Empty heartbeats still use
            # the one-frame/one-ack contract but cannot carry user input.
            out.write(b"BD2 WAIT\n")
            out.flush()
            time.sleep(.08 if begin - idle_since < 2 else .3)
            continue
        if waiting:
            flags = input_flags()
            brightness_at = pointer.next_probe = 0
            waiting = False
        fmt, pitch, data = frame
        if begin >= brightness_at:
            brightness_at = begin + .5
            try:
                with open("/sys/class/backlight/ff640000.dsi.0/actual_brightness", "rb") as value:
                    dark = value.read(16).strip() == b"0"
            except OSError:
                dark = False
        # A Windows ADB client can insert CR before each LF on its stdout.
        # Count line feeds so the next frame always begins at a known offset.
        pointer.probe(begin, capture.pid if fmt == b"JPEG" else None)
        mode = flags | (8 if dark else 0) | (16 if pointer.sock else 0)
        current = fmt, pitch, data
        same = current == previous
        payload = b"" if same else data
        header = b"BD2 %s %d " % (fmt, pitch)
        if fmt == b"JPEG":
            if previous is None and capture.app:
                out.write(b"BD2 APP " + json.dumps(capture.app, ensure_ascii=True).encode("ascii") + b"\n")
            header += b"%d " % len(payload)
        out.write(header + b"%d %d %d\n" % (payload.count(10), zlib.crc32(payload), mode | (32 if same else 0)))
        if not same:
            out.write(data)
            previous = current
            idle_since = begin
        if acted:
            idle_since = begin
        out.flush()
        work = time.monotonic() - begin
        idle = begin - idle_since > 1
        if fmt == b"JPEG":
            interval = pacer.interval(work, not same, idle)
        else:
            interval = .15 if idle else 1/30
        time.sleep(max(0, interval - work))
