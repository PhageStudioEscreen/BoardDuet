"""USB only. The browser never provides a serial number, host path or executable."""

import base64
import binascii
from contextlib import contextmanager
import hashlib
import json
import re
import tempfile
import threading

from boardduet import adb_files
from boardduet.core import Fault, ROOT, require
from boardduet.backups import MESSAGES

HEX = re.compile(r"[0-9a-f]{64}")
ERRORS = {
    **MESSAGES,
    "PROXY": "无法使用键盘上的代理，请检查代理设置。",
    "VERSION_CONFLICT": "版本或发布者冲突，请重新查询。",
    "NOT_INSTALLED": "应用已变化，请刷新。",
    "HAS_ORIGINAL": "此应用有正式版备份，请先恢复正式版。",
    "REPLAY": "此发布目录已被更新，请选择更新的升级包。",
    "NOT_NEWER": "所选升级包版本不高于当前系统。",
    "BAD_PROFILE": "部分配置不能安全备份，请先检查键盘。",
    "DOWNGRADE": "不允许在简易模式下降级固件。",
    "OLD_MANAGER": "键盘的应用管理器需要先升级系统，未安装应用。",
    "PLAN_CHANGED": "应用或正式版备份已变化，请刷新后重新确认。",
    "TARGET_CHANGED": "键盘已变化，请重新连接并核对。",
    "NOT_PROVISIONED": "系统未配套恢复环境或签名公钥，请使用已核验的升级包。",
    "WRONG_MODEL": "只支持 EScreen 1.91 eMMC 键盘。",
    "UNSUPPORTED": "当前系统不支持该操作，请先升级键盘系统。",
    "SOURCE_CHANGED": "软件源已变更或已添加，请刷新核对。",
    "BAD_CATALOG": "软件源或签名未通过验证，请检查仓库和网络。",
    "CATALOG_NETWORK": "键盘无法连接软件源，请检查网络或代理。",
    "SOURCE_DISABLED": "请先在键盘上启用该软件源。",
    "UNTRUSTED_SOURCE": "键盘未信任此发布者，请先核对软件源和公钥指纹。",
    "DEVICE_BUSY": "键盘正在执行其他任务，请稍后再试。",
    "BAD_PACKAGE": "安装包损坏或签名无效。",
    "MISSING_RUNTIME": "缺少配套运行库，请改用软件源安装。",
    "ALREADY_INSTALLED": "已安装相同内容，请刷新列表。",
    "APP_RUNNING": "应用正在运行，请先在键盘上返回桌面。",
    "RESULT_UNKNOWN": "写入结果未确认，请先重新读取键盘状态，不要重复操作。",
    "NO_CHANNEL": "未找到官方固件发布目录，请稍后重新检查。",
    "NO_KEY": "键盘没有配套的固件公钥，请使用已核验的首次升级包。",
    "CLOCK": "请保持联网，等待键盘校时后重试。",
    "NETWORK": "键盘网络连接失败，请检查网络和代理。",
    "TIMEOUT": "连接超时，请检查网络后重试。",
    "BAD_SIGNATURE": "固件签名无效，已停止。",
    "EXPIRED": "更新目录已过期，请重新检查。",
    "LAYOUT": "键盘分区布局不匹配，未写入。",
    "BAD_RANGE": "下载内容有变化，请重新检查。",
    "INTERRUPTED": "更新曾中断，请重新检查。",
    "NO_SPACE": "升级空间不足。请先保存上版系统并释放升级空间，再重新检查。",
    "NO_PREVIOUS": "没有可清理的上版系统副本。",
    "BAD_BOOT": "启动核验未通过，已保留回退副本。",
    "BAD_BACKUP": "上次升级的保护备份无法核验，未清理。",
    "BAD_RECOVERY": "恢复环境与固件不匹配，未开始安装。",
    "NOT_READY": "请接通 USB 电源，等待键盘就绪。",
    "CONFLICT": "键盘中已有同编号的不同记录，请先核对。",
}


@contextmanager
def _channel(tool, serial, op, device, params):
    source = (ROOT / "boardduet/simple_device.py").read_bytes().replace(b"\r\n", b"\n")
    if op in ("ota", "archivePrevious") or op.startswith("local."):
        # Fixed copy of the SDK module for older compact devices. No code or
        # paths supplied by a project, URL or browser are accepted here.
        helper = (ROOT / "boardduet/ota_upkeep.py").read_bytes().replace(b"\r\n", b"\n")
        source = b"_OTA_HELPER=" + repr(helper).encode("ascii") + b"\n" + source
    # No binary archive in the shell string; the recipe and one JSON frame use stdin.
    recipe = f"exec /usr/bin/python3 -IB -c 'import sys;exec(sys.stdin.buffer.read({len(source)}))'"
    with tempfile.TemporaryFile() as src:
        src.write(source)
        src.write(
            json.dumps(dict(op=op, id=device, params=params or {}), separators=(",", ":")).encode() + b"\n"
        )
        src.seek(0)
        with adb_files.binary_shell(
            tool, serial, recipe, src, threading.Event(), 660 if op != "info" else 10
        ) as proc:
            yield proc


def previous(tool, serial, device, token):
    with _channel(tool, serial, "archivePrevious", device, {"token": token}) as proc:
        # ADB for Windows may expand every LF, including bytes inside zlib.
        require(proc.stdout.readline(32).rstrip() == b"BD-PRIOR-2", "CHANGED", "回退副本已变化，请重新检查。")
        wire = hashlib.sha256()
        total = 0
        while True:
            line = proc.stdout.readline(700000)
            require(line.endswith(b"\n"), "INTERRUPTED", "读取上版系统中断，原副本已保留。")
            line = line.rstrip(b"\r\n")
            if line.startswith(b"END "):
                require(line[4:] == wire.hexdigest().encode("ascii") and not proc.stdout.read(1),
                        "BAD_BACKUP", ERRORS["BAD_BACKUP"])
                break
            try:
                chunk = base64.b64decode(line, validate=True)
            except binascii.Error as exc:
                raise Fault("BAD_BACKUP", ERRORS["BAD_BACKUP"]) from exc
            require(0 < len(chunk) <= 512 * 1024, "BAD_BACKUP", ERRORS["BAD_BACKUP"])
            wire.update(chunk)
            total += len(chunk)
            require(total <= 1700 << 20, "BAD_BACKUP", ERRORS["BAD_BACKUP"])
            yield chunk
        require(total and proc.wait() == 0, "BAD_BACKUP", "未能完整读取上版系统，原副本已保留。")


def exchange(tool, serial, op, device="", params=None):
    with _channel(tool, serial, op, device, params) as proc:
        cap = (32 << 20) if op == "export" else (2 << 20)
        data = proc.stdout.read(cap + 1)
        require(len(data) <= cap, "BAD_REPLY", "设备返回数据过大。")
        status = proc.wait()
    try:
        reply = json.loads(data)
    except ValueError:
        raise Fault("BAD_REPLY", "无法读取键盘状态，请检查系统版本和 USB 连接。") from None
    if not isinstance(reply, dict) or status or reply.get("ok") is not True:
        code = reply.get("code", "UNKNOWN") if isinstance(reply, dict) else "UNKNOWN"
        raise Fault(code if code in ERRORS else "UNKNOWN", ERRORS.get(code, ERRORS["UNKNOWN"]))
    return reply["result"]


def detect(board):
    rows = board.enumerate("adb")
    require(rows, "NO_DEVICE", "请用 USB 连接键盘，并在 VIA 中开启 USB HUB。")
    require(
        len(rows) == 1
        and re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", rows[0]["id"])
        and not rows[0]["id"].startswith("emulator-"),
        "USB_REQUIRED",
        "请只保留一台 USB 键盘，断开其他调试设备。",
    )
    target = rows[0]["id"]
    require(rows[0]["state"] == "device", "ADB_OFFLINE", "键盘尚未就绪，请在设备上允许 USB 调试。")
    tool = board.tools["adb"]
    require(
        board.run([str(tool), "-d", "get-serialno"], timeout=5).strip() == target,
        "USB_REQUIRED",
        "请通过 USB 直接连接键盘。",
    )
    data = exchange(tool, target, "info")
    require(
        data.get("model") == "PhageStudio EScreen 1.91" and re.fullmatch("[0-9a-f]{64}", data["id"]),
        "WRONG_MODEL",
        ERRORS["WRONG_MODEL"],
    )
    capacity = data["sectors"]
    require(type(capacity) is int and 3186721 < capacity < 2**32, "LAYOUT", ERRORS["LAYOUT"])
    first = ["uboot", 8192, 8192]
    last = ["userdata", 3186688, capacity - 3186721]
    legacy = [first, ["boot", 16384, 24576], ["rootfs", 40960, 3145728], last]
    modern = [
        first,
        ["boot", 16384, 65536],
        ["rootfs", 81920, 2818048],
        ["recovery", 2899968, 262144],
        ["misc", 3162112, 24576],
        last,
    ]
    require(data["parts"] in (legacy, modern), "LAYOUT", ERRORS["LAYOUT"])
    layout = "legacy" if data["parts"] == legacy else "compact"
    return dict(
        adb=target,
        device=data["id"],
        layout=layout,
        version=data["version"],
        sectors=capacity,
        apps=bool(data["apps"]),
        backups=bool(data["backups"]),
        ota=bool(data["ota"] and layout == "compact"),
    )
