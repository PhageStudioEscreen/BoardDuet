"""Strict, same-device Loader operations for the two known 1.91 eMMC layouts."""

import hashlib
import json
import secrets
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zlib

from boardduet import simple_files as files
from boardduet.core import Fault, digest, require

MIB = 1024 * 1024
SIZES = {"legacy": (12 * MIB, 1536 * MIB), "compact": (32 * MIB, 1376 * MIB)}
USERDATA_START = 3186688
OLD = [(8192, 8192, "uboot"), (16384, 24576, "boot"), (40960, 3145728, "rootfs")]
NEW = [
    (8192, 8192, "uboot"),
    (16384, 65536, "boot"),
    (81920, 2818048, "rootfs"),
    (2899968, 262144, "recovery"),
    (3162112, 24576, "misc"),
]


def check(ok):
    require(ok, "BAD_IMAGE", "系统镜像或分区表不匹配，已停止。")


def tables(primary, secondary, count, legacy=True):
    """Keep GPT identifiers and extents. USB migration replaces the userdata filesystem separately."""
    check(len(primary) == 34 * 512 and len(secondary) == 33 * 512 and primary[510:512] == b"\x55\xaa")
    a = primary[1024:]
    check(a == secondary[:-512])
    heads = bytearray(primary[512:1024]), bytearray(secondary[-512:])

    def put(h, i, x):
        struct.pack_into("<I", h, i, x)

    for h, x, y, z in ((heads[0], 1, count - 1, 2), (heads[1], count - 1, 1, count - 33)):
        check(h[:8] == b"EFI PART" and struct.unpack_from("<I", h, 12)[0] == 92)
        check(struct.unpack_from("<QQQQ", h, 24) == (x, y, 34, count - 34))
        check(struct.unpack_from("<QIII", h, 72) == (z, 128, 128, zlib.crc32(a)))
        crc = struct.unpack_from("<I", h, 16)[0]
        put(h, 16, 0)
        check(zlib.crc32(h[:92]) == crc)
    layout = (OLD if legacy else NEW) + [(USERDATA_START, count - USERDATA_START - 33, "userdata")]
    rows = []
    for i, (pos, size, name) in enumerate(layout):
        row = bytearray(a[i * 128 : i * 128 + 128])
        check(
            row[56:].decode("utf-16le").rstrip("\0") == name
            and struct.unpack_from("<QQ", row, 32) == (pos, pos + size - 1)
        )
        rows.append(row)
    check(not any(a[len(layout) * 128 :]))
    if not legacy:
        return primary, secondary
    new = []
    for i, (pos, size, name) in enumerate(NEW):
        row = rows[i] if i < 3 else rows[2].copy()
        if i >= 3:
            row[16:32] = uuid.uuid4().bytes_le
            row[48:56] = bytes(8)
            row[56:] = name.encode("utf-16le").ljust(72, b"\0")
        struct.pack_into("<QQ", row, 32, pos, pos + size - 1)
        new.append(row)
    entries = b"".join(new + [rows[-1]]).ljust(len(a), b"\0")
    for h in heads:
        put(h, 88, zlib.crc32(entries))
        put(h, 16, zlib.crc32(h[:92]))
    result = primary[:512] + heads[0] + entries, entries + heads[1]
    return tables(*result, count, False)


def check_ext4(root):
    with root.open("rb") as f:
        f.seek(1024)
        sb = f.read(1024)
    check(sb[56:58] == b"\x53\xef")
    check(struct.unpack_from("<I", sb, 24)[0] <= 6)
    blocks = struct.unpack_from("<I", sb, 4)[0]
    check(0 < blocks * (1024 << struct.unpack_from("<I", sb, 24)[0]) <= root.stat().st_size)


def verify_images(folder, layout):
    boot = folder / "boot.img"
    with boot.open("rb") as f:
        head = f.read(4096)
    magic, n = struct.unpack_from(">II", head)
    check(magic == 0xD00DFEED and 40 <= n < 4096 and n % 512 == 0)
    root = folder / "rootfs.img"
    check_ext4(root)
    for path, limit in zip((boot, root), SIZES[layout]):
        check(0 < path.stat().st_size <= limit and not path.stat().st_size % 512)
    return (b"PGSOK001" + hashlib.sha256(head[:n]).digest()).ljust(512, b"\0")


def stream(board, d, args, length):
    command = [str(board.tools["adb"]), "-s", d["adb"], "exec-out", *args]
    with subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as child:
        timer = threading.Timer(1800, child.kill)
        timer.start()
        try:
            while length:
                chunk = child.stdout.read(min(length, files.CHUNK))
                require(chunk, "INTERRUPTED", "读取系统中断，请检查 USB 连接。")
                length -= len(chunk)
                yield chunk
            check(not child.stdout.read(1) and child.wait() == 0)
        finally:
            timer.cancel()
            if child.poll() is None:
                child.kill()


def snapshot(session, d, path):
    session.probe()
    b = session.board
    b.run([str(b.tools["adb"]), "-s", d["adb"], "shell", "sync"], timeout=45)

    def compressed():
        stream_zip = zlib.compressobj(1)
        for index, n in enumerate(SIZES[d["layout"]], 2):
            done = 0
            for raw in stream(b, d, ["cat", f"/dev/mmcblk0p{index}"], n):
                done += len(raw)
                session.update(("备份启动分区" if index == 2 else "备份系统分区") + f" · {done * 100 // n}%")
                data = stream_zip.compress(raw)
                if data:
                    yield data
        yield stream_zip.flush()

    def blocks():
        for data in compressed():
            for i in range(0, len(data), files.CHUNK):
                yield data[i : i + files.CHUNK]

    files.save_file(b.state, path, "system", d, blocks())
    session.update("正在回读并验证系统备份…")
    with tempfile.TemporaryDirectory() as tmp:
        unpack_backup(b, path, d, Path(tmp))
    session.probe()
    return {"verified": "saved"}


def unpack_backup(board, path, d, folder, pin=None):
    # A version change is allowed, but never a different board or partition layout.
    unpack = zlib.decompressobj()
    chunks = iter(files.load_file(board.state, path, "system", d, 1700 * MIB, pin))
    pending = b""
    for part, total in zip(("boot", "rootfs"), SIZES[d["layout"]]):
        with (folder / (part + ".img")).open("xb") as f:
            while total:
                data = pending or next(chunks)
                raw = unpack.decompress(data, min(total, files.CHUNK))
                pending = unpack.unconsumed_tail
                check(not unpack.unused_data and (raw or not pending))
                f.write(raw)
                total -= len(raw)
    check(not pending and not any(chunks) and unpack.eof)
    return verify_images(folder, d["layout"])


def usb_read(board, d, part, n):
    return b"".join(stream(board, d, ["head", "-c", str(n), "/dev/mmcblk0" + part], n))


def reboot_wait(board, d, expected, update):
    from boardduet.simple_transport import detect

    started = time.monotonic()
    while (elapsed := time.monotonic() - started) < 360:
        update(f"等待键盘重新连接 · 已等待 {int(elapsed)} 秒。请保持供电，正在核对系统版本。")
        time.sleep(2)
        try:
            now = detect(board)
        except Fault:
            continue
        require(
            now["device"] == d["device"] and now["adb"] == d["adb"],
            "TARGET_CHANGED",
            "重启后键盘身份已变化。",
        )
        if now["layout"] == expected["layout"] and now["version"] == expected["version"]:
            return {"verified": "booted", "version": now["version"]}
    raise Fault("RESULT_UNKNOWN", "未能确认键盘重新启动，请重新连接核对，勿重复写入。")


def pending_message(d, envelope):
    """No completion seal: only the checked recovery is allowed to publish it."""
    record = dict(
        phase="bootstrap", revision=1, device=d["device"], accepted=int(time.time()), envelope=envelope
    )
    data = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    check(len(data) <= 4096 - 40)
    block = (b"PGSTXN01" + hashlib.sha256(data).digest() + data).ljust(4096, b"\0")
    misc = bytearray(12 * MIB)
    misc[16384 : 16384 + 13] = b"boot-recovery"
    for offset in (3 * MIB, 4 * MIB):
        misc[offset : offset + 4096] = block
    return bytes(misc)


def flash(session, d, folder, expected, *, migration=None):
    migrate = migration is not None
    b = session.board
    check(not b.pending and not b.enumerate("rockusb", strict_empty=True))
    session.probe()
    seal = verify_images(folder, expected["layout"])
    before = usb_read(b, d, "", 34 * 512)
    original = usb_read(b, d, "p1", 4 * MIB)
    if migrate:
        check(d["layout"] == "legacy" and expected["layout"] == "compact")
        # exec-out merges stderr and quotes each argument after the command.
        # Pass the script as one raw argument to sh, without extra shell quotes.
        tail = b"".join(
            stream(
                b,
                d,
                ["sh", "-c", f"dd if=/dev/mmcblk0 bs=512 skip={d['sectors'] - 33} count=33 2>/dev/null"],
                33 * 512,
            )
        )
        primary, secondary = tables(before, tail, d["sectors"])
        # Backup may take minutes. Recheck the exact reviewed authorization before rebooting.
        from boardduet.simple_system import verify_manifest

        raw = (folder / "boardduet.json").read_bytes()
        check(verify_manifest(raw, d) == migration and migration["wipe_userdata"] is True)
        check(migration["version"] == expected["version"])
        for part, row in migration["images"].items():
            image = folder / (part + ".img")
            check(image.stat().st_size == row["bytes"] and digest(image) == row["sha256"])
        userdata = folder / "userdata.img"
        template = migration["images"]["userdata"]
        check(template["bytes"] <= (d["sectors"] - 33 - USERDATA_START) * 512)
        check_ext4(userdata)
        message = pending_message(d, json.loads(raw))
    else:
        check(d["layout"] == expected["layout"])
    session.update("正在从 USB 连接切换到刷机模式…")
    session.probe()
    b.close_console()
    b.run([str(b.tools["adb"]), "-s", d["adb"], "shell", "sync"], timeout=45)
    try:
        b.run([str(b.tools["adb"]), "-s", d["adb"], "reboot", "loader"], timeout=15)
    except Fault as e:
        if e.code not in ("TIMEOUT", "TOOL_FAILED"):
            raise
    location = b.loader._wait_loader(d["adb"])

    def tool(*args):
        rows = b.enumerate("rockusb", strict_empty=True)
        require(
            len(rows) == 1 and rows[0]["mode"] == "loader" and rows[0]["id"] == location,
            "TARGET_CHANGED",
            "下载设备已变化，已停止。",
        )
        return b.run([str(b.tools["rockusb"]), *map(str, args)], timeout=1800, gbk=sys.platform == "win32")

    def compare(sector, data):
        f = folder / ("read-" + secrets.token_hex(5))
        tool("rl", hex(sector), hex(len(data) // 512), f)
        check(f.read_bytes() == data)

    def write(sector, data):
        if isinstance(data, bytes):
            f = folder / ("write-" + secrets.token_hex(5))
            f.write_bytes(data)
        else:
            f = data
        n = f.stat().st_size
        check(
            n
            and n % 512 == 0
            and (
                sector + n // 512 <= USERDATA_START
                or (migrate and sector == d["sectors"] - 33 and n == 33 * 512)
                or (
                    migrate
                    and sector == USERDATA_START
                    and f == userdata
                    and n == template["bytes"]
                    and sector + n // 512 <= d["sectors"] - 33
                )
            )
        )
        tool("wl", hex(sector), hex(n // 512), f)

    compare(0, before)
    compare(8192, original)
    if migrate:
        session.update("正在准备独立恢复环境，请勿断电…")
        write(3162112, message)
        write(2899968, folder / "recovery.img")
    elif d["layout"] == "compact":
        write(3162112 + 2048, bytes(512))
        write(3162112 + 4096, bytes(512))
    session.update("正在写入系统分区，请勿断电…")
    write(81920 if expected["layout"] == "compact" else 40960, folder / "rootfs.img")
    write(16384, folder / "boot.img")
    compare(16384, (folder / "boot.img").read_bytes()[: 8 * MIB])
    if migrate:
        write(8192, folder / "uboot.img")
        compare(8192, (folder / "uboot.img").read_bytes())
        session.update("正在清空键盘用户数据并初始化新分区，请勿断电…")
        check(digest(userdata) == template["sha256"])
        write(USERDATA_START, userdata)
        write(d["sectors"] - 33, secondary)
        write(0, primary)
        compare(0, primary)
    if not migrate and expected["layout"] == "compact":
        write(3162112 + 2048, seal)
        write(3162112 + 4096, seal)
    tool("rd")
    return reboot_wait(b, d, expected, session.update)
