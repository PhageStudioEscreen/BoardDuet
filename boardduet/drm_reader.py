"""Fixed stdin program for the 1.91 board. No caller arguments, modesets or files."""
from array import array
from contextlib import contextmanager
import errno
import fcntl
import hashlib
import mmap
import os
import struct
import sys
import time

# Linux DRM UAPI (little-endian ARM EABI). Use the kernel's padded structure
# lengths, not the host Python interpreter's default struct alignment.
GET_RESOURCES, GET_CRTC, GET_PROPERTY = 0xA0, 0xA1, 0xAA
GET_PLANES, GET_PLANE, GET_PROPERTIES = 0xB5, 0xB6, 0xB9
GET_FB2, MAP_DUMB, WAIT_VBLANK = 0xCE, 0xB3, 0x3A
GET_SEQUENCE = 0x3B
DROP_MASTER, GEM_CLOSE = 0x641f, 0x40086409
PLANE, CRTC = 0xeeeeeeee, 0xcccccccc
UNAVAILABLE, PERMISSION, MODE, LAYERS, BUSY = range(31, 36)


def query(fd, nr, size, fmt, *values):
    buf = bytearray(size)
    struct.pack_into("<" + fmt, buf, 0, *values)
    fcntl.ioctl(fd, 0xc0006400 | size << 16 | nr, buf)
    return buf


def ids(fd, planes):
    slots = array("I", [0]) * 32
    addr, count = slots.buffer_info()
    if planes:
        buf = query(fd, GET_PLANES, 16, "QI", addr, count)
        offset = 8
    else:
        buf = query(fd, GET_RESOURCES, 64, "4QII", 0, addr, 0, 0, 0, count)
        offset = 36
    n, = struct.unpack_from("<I", buf, offset)
    if not 0 < n <= count:
        raise SystemExit(UNAVAILABLE)
    return slots[:n]


def properties(fd, key, kind):
    keys = array("I", [0]) * 128
    values = array("Q", [0]) * len(keys)
    props = query(fd, GET_PROPERTIES, 32, "QQIII", keys.buffer_info()[0], values.buffer_info()[0],
                  len(keys), key, kind)
    count, = struct.unpack_from("<I", props, 16)
    if not 0 < count <= len(keys):
        raise SystemExit(MODE)
    result = {}
    for prop, value in zip(keys[:count], values):
        desc = query(fd, GET_PROPERTY, 64, "QQI", 0, 0, prop)
        name = bytes(desc[24:56]).split(b"\0", 1)[0]
        result[name] = value
    return result


def active(fd):
    enabled = []
    for plane in ids(fd, True):
        crtc, fb = struct.unpack_from("<II", query(fd, GET_PLANE, 32, "I", plane), 4)
        if crtc and fb:
            enabled.append((plane, crtc, fb))
        elif crtc or fb:
            raise SystemExit(BUSY)
    if not enabled:
        raise SystemExit(UNAVAILABLE)
    if len(enabled) != 1:
        raise SystemExit(LAYERS)
    return enabled[0]


def layout(fd, handles, plane, crtc, fb):
    mode = query(fd, GET_CRTC, 104, "QII", 0, 0, crtc)
    valid, width, height = struct.unpack_from("<I4xH8xH", mode, 32)
    if not valid or properties(fd, crtc, CRTC).get(b"ACTIVE") != 1:
        raise SystemExit(UNAVAILABLE)
    props = properties(fd, plane, PLANE)
    if props.get(b"FB_ID") != fb or props.get(b"CRTC_ID") != crtc:
        raise SystemExit(BUSY)
    rect = {b"SRC_X": 0, b"SRC_Y": 0, b"SRC_W": width << 16, b"SRC_H": height << 16,
            b"CRTC_X": 0, b"CRTC_Y": 0, b"CRTC_W": width, b"CRTC_H": height}
    if ((width, height) != (240, 536) or any(props.get(k) != v for k, v in rect.items())
            or props.get(b"rotation", 1) != 1 or props.get(b"alpha", 65535) != 65535):
        raise SystemExit(MODE)
    info = query(fd, GET_FB2, 104, "I", fb)
    # GETFB2 creates fresh GEM handles even for the same framebuffer. Capture
    # every distinct handle before validation, including on rejected layouts.
    handles.update(h for h in struct.unpack_from("<4I", info, 20) if h)
    w, h, fmt, flags = struct.unpack_from("<II4sI", info, 4)
    handle, pitch = struct.unpack_from("<I12xI", info, 20)
    step = {b"XR24": 4, b"RG16": 2}.get(fmt)
    if not handle:
        raise SystemExit(PERMISSION)
    if ((w, h) != (width, height) or flags & ~2 or not step or not w*step <= pitch <= 1280 or pitch % step
            or any(info[24:36]) or any(info[40:68]) or any(info[72:104])):
        raise SystemExit(MODE)  # no offsets, extra memory planes or tiled/compressed modifiers
    offset, = struct.unpack_from("<Q", query(fd, MAP_DUMB, 16, "I", handle), 8)
    return fmt, pitch, w * step, pitch * h, offset


def read_frame(fd, handles):
    current = active(fd)
    try:
        pipe = ids(fd, False).index(current[1])
    except ValueError:
        raise SystemExit(BUSY)  # CRTC disappeared during handover
    if pipe > 31:
        raise SystemExit(MODE)
    fmt, pitch, visible, size, offset = layout(fd, handles, *current)
    # A nonblocking atomic commit may be queued. Require the same plane/FB
    # across a vblank, then check again after the read, never read fb0.
    vblank = query(fd, WAIT_VBLANK, 16 if struct.calcsize("P") == 4 else 24, "II", 1 | pipe << 1, 1)
    sequence, = struct.unpack_from("<I", vblank, 4)
    if active(fd) != current:
        raise SystemExit(BUSY)
    with mmap.mmap(fd, size, flags=mmap.MAP_SHARED, prot=mmap.PROT_READ, offset=offset) as src:
        if pitch == visible:
            # One contiguous copy fits within a vblank on the RK3506. Hundreds
            # of Python slices can miss that deadline even on a static screen.
            data = src[:]
        else:
            data = bytearray(size)
            for pos in range(0, size, pitch):
                data[pos:pos+visible] = src[pos:pos+visible]  # never export unshown row padding
    if active(fd) != current:
        raise SystemExit(BUSY)
    # Matching IDs alone cannot rule out A -> B -> A reuse while copying.
    enabled, after = struct.unpack_from("<IQ", query(fd, GET_SEQUENCE, 24, "I", current[1]), 4)
    if not enabled or (after & 0xffffffff) != sequence:
        raise SystemExit(BUSY)
    return fmt, pitch, data


def check_model():
    with open("/proc/device-tree/model", "rb") as model:
        if model.read(128).rstrip(b"\0") != b"PhageStudio EScreen 1.91":
            raise SystemExit(MODE)


@contextmanager
def reader():
    check_model()
    # Opening a primary DRM node, even O_RDONLY, can implicitly make the
    # opener master. Surrender only our own implicit ownership immediately.
    # Keep this non-master FD across app switches instead of racing each app
    # to open the card. Never request master or change the display mode.
    fd = os.open("/dev/dri/card0", os.O_RDONLY | os.O_CLOEXEC)
    try:
        try:
            fcntl.ioctl(fd, DROP_MASTER)
        except OSError as exc:
            if exc.errno != errno.EINVAL:  # EINVAL: this FD was not master
                raise
        fcntl.ioctl(fd, 0x4010640d, struct.pack("<QQ", 3, 1))
        yield fd
    finally:
        os.close(fd)


def capture(fd):
    for attempt in range(8):
        handles = set()
        try:
            return read_frame(fd, handles)
        except SystemExit as exc:
            if exc.code != BUSY or attempt == 7:
                raise
        except OSError as exc:
            # A disappearing FB or disabled CRTC can interrupt GET_FB2,
            # WAIT_VBLANK or the map. Never return a partial frame.
            if exc.errno not in (errno.ENOENT, errno.EBUSY, errno.EAGAIN, errno.EINVAL, errno.ENODEV):
                raise
            raise SystemExit(BUSY)
        finally:
            for handle in handles:
                fcntl.ioctl(fd, GEM_CLOSE, struct.pack("<II", handle, 0))


def next_frame(fd, *, preview=False):
    # The live viewer can acknowledge a gap. For an authorized one-shot,
    # wait briefly within this same request for the first verifiable frame.
    # Starting Settings on the 1.91 can leave the CRTC dark for >1 s.
    deadline = time.monotonic() + 2.5 if not preview else None
    while True:
        try:
            return capture(fd)
        except SystemExit as exc:
            if exc.code not in (UNAVAILABLE, BUSY):
                raise
            if preview:
                return None
            if time.monotonic() >= deadline:
                raise
            time.sleep(.06)


def main():
    with reader() as fd:
        fmt, pitch, data = next_frame(fd)
    header = b"BD-FRAME1 240 536 %d %s 1 %s\n" % (pitch, fmt, hashlib.sha256(data).hexdigest().encode())
    sys.stdout.buffer.write(header)
    sys.stdout.buffer.write(data)


if __name__ == "__main__":
    try:
        main()
    except PermissionError:
        sys.exit(PERMISSION)
    except (OSError, ValueError, OverflowError):
        sys.exit(UNAVAILABLE)
