"""Local owner only. Keep opaque receipts here and all profile data on the keyboard."""
import hashlib
import json
import re
import tempfile
import threading

from boardduet.adb_files import binary_shell
from boardduet.core import ROOT, Fault, atomic_json, require

RECEIPTS = "firmware-receipts.json"
TOKEN = re.compile("[0-9a-f]{64}")
HINTS = {
    "NO_CONFIG": "键盘没有可备份的自定义配置。已有备份未被替换。",
    "UNSUPPORTED": "此操作只支持使用标准 eMMC 分区的 EScreen 键盘，请检查固件和 ADB 权限。",
    "NOT_MOUNTED": "用户分区未就绪，不能安全保存配置。请先检查键盘存储。",
    "UNSAFE": "配置路径、文件类型或权限不符合要求，已停止操作。",
    "MISMATCH": "备份缺失或与本机记录、键盘、官方公钥不匹配，不能恢复。",
    "CHANGED": "检测到新的或不同的配置，未覆盖。请在键盘上核对。",
    "BUSY": "键盘正在修改配置，请退出相关设置后再操作。",
    "UNKNOWN": "未能确认操作结果。请检查键盘和存储状态，不要直接开始烧录。",
}


def exchange(tool, target, kind, receipt):
    code = (ROOT / "boardduet/firmware_device.py").read_bytes()
    command = (f"python3 -IB -c 'import sys;exec(sys.stdin.buffer.read({len(code)}))' "
               f"{kind} '{receipt}'")
    with tempfile.TemporaryFile() as src:
        src.write(code)
        src.seek(0)
        with binary_shell(tool, target, command, src, threading.Event(), 30) as proc:
            raw = proc.stdout.read(96)
            require(len(raw) < 96 and proc.wait() == 0, "UNKNOWN", HINTS["UNKNOWN"])
    return raw.strip().decode("ascii", errors="replace")


def request(board, p):
    require(isinstance(p, dict) and set(p) == {"board", "adb", "op", "kind", "confirm"}
            and p["kind"] in ("wlan", "sources") and p["op"] in ("backup", "restore")
            and p["confirm"] == p["op"] + ":" + p["kind"],
            "BAD_INPUT", "请明确选择并确认要操作的配置")
    with board.exclusive(p["board"], allow_lease=True):
        target = board.target("adb")
        require(p["adb"] == target == board.cfg["adb"] and p["board"] == board.cfg["board"],
                "TARGET_CHANGED", "键盘绑定已变化，请重新核对")
        path = board.state / RECEIPTS
        try:
            records = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            require(isinstance(records, dict), "BAD_RECEIPT", "本机备份记录无效")
            key = hashlib.sha256((target + ":" + p["kind"]).encode()).hexdigest()
            backup = p["op"] == "backup"
            receipt = "" if backup else records.get(key)
            require(backup or (isinstance(receipt, str) and TOKEN.fullmatch(receipt)),
                    "NO_RECEIPT", "请使用备份时的电脑、用户和同一把键盘恢复，本机没有对应记录。")
            reply = exchange(board.tools["adb"], target, p["kind"], receipt)
            if reply in HINTS:
                raise Fault(reply, HINTS[reply])
            if backup:
                require(TOKEN.fullmatch(reply), "UNKNOWN", HINTS["UNKNOWN"])
                records[key] = reply
                status = "saved"
            else:
                require(reply in ("RESTORED", "SAME"), "UNKNOWN", HINTS["UNKNOWN"])
                if reply == "SAME":
                    return {"status": "same"}
                del records[key]
                status = "restored"
            atomic_json(path, records)
            return {"status": status}
        except (OSError, ValueError) as exc:
            raise Fault("RECEIPT_FAILED", "本机备份记录读写失败，请检查磁盘并核实键盘状态。") from exc
