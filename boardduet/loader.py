"""One local, explicitly approved ADB → Loader → ADB round trip. Never flash."""
import re
import sys
import threading
import time
import uuid

from boardduet.core import Fault, require


class LoaderBinding:
    # upgrade_tool rd has no target argument. Only reset a new, stable, unique
    # Loader after we saw an empty bus AND the confirmed ADB device disappear.
    loader_timeout = 30
    adb_timeout = 60
    interval = .5

    def __init__(self, board):
        self.board = board
        self.worker = None
        self.status = None

    def start(self, p):
        b = self.board
        with b.exclusive(p.get("board")):
            target = b.cfg["adb"]
            require(set(p) == {"board", "target", "confirm"} and p["board"] == b.cfg["board"]
                    and target and p["target"] == target and p["confirm"] == "loader:" + target,
                    "CONFIRM_REQUIRED", "请核对已绑定的屏幕并确认重启")
            require(":" not in target and not target.startswith("emulator-"),
                    "USB_REQUIRED", "请通过 USB 连接键盘，不使用网络 ADB")
            require(not b.cfg["rockusb"], "ALREADY_BOUND", "已有下载设备绑定，未覆盖原设置")
            require(not b.pending, "DEVICE_BUSY", "请先处理或取消待执行的烧录方案")
            initial = dict(id=uuid.uuid4().hex, adb=target, phase="checking", busy=True, message="正在核对键盘和下载工具…")
            self.status = initial
            self.worker = threading.Thread(target=self._run, args=(target,), daemon=False)
            try:
                self.worker.start()
            except RuntimeError:
                self.worker = self.status = None
                raise
            return initial

    def _phase(self, phase, message, **extra):
        self.status = dict(self.status, phase=phase, message=message, **extra)

    def _run(self, target):
        b = self.board
        try:
            location = self._round_trip(target)
            # Commit only after a successful return to the original USB device.
            # configure() also invalidates grants that covered a different binding.
            b.configure({"rockusb": location})
            final = dict(phase="done", message="下载设备已绑定，屏幕已恢复 ADB 连接。", rockusb=location)
        except (Fault, OSError) as exc:
            message = str(exc) if isinstance(exc, Fault) else "无法保存配置或访问 USB 工具。"
            final = dict(phase="error", code=getattr(exc, "code", "IO_ERROR"), message=message)
        except Exception:
            final = dict(phase="error", code="LOADER_FAILED", message="检测中断，请检查屏幕和 USB 连接。")
        with b.gate:
            self.status = dict(self.status, busy=False, **final)
            try:
                b.journal.add("system" if final["phase"] == "done" else "error", final["message"])
            finally:
                self.worker = None

    def _rock(self):
        rows = self.board.enumerate("rockusb", strict_empty=True)
        snapshot = dict(self.board.devices, rockusb=rows)
        snapshot.pop("rockusb_error", None)
        snapshot.pop("rockusb_code", None)
        self.board.devices = snapshot
        return rows

    def _screen(self):
        model = self.board.devices.get("identity", {}).get("model", "")
        return re.fullmatch(r"(?:PhageStudio )?EScreen 1\.91", model, re.I)

    def _round_trip(self, target):
        b = self.board
        b.target("adb", update_adb=True)
        require(self._screen(), "WRONG_MODEL", "未能确认是 ESCREEN 1.91 屏幕，未重启。请核对设备编号。")
        require(not self._rock(), "TARGET_AMBIGUOUS", "已有其他下载设备在线，请先断开后再试。未重启屏幕。")
        b.close_console()
        b.journal.add("system", "已确认重启屏幕以检测下载设备，不写入固件")
        self._phase("loader", "正在重启屏幕，等待 Loader 出现…")
        try:
            b.run([str(b.tools["adb"]), "-s", target, "reboot", "loader"], timeout=10)
        except Fault as exc:
            # adbd can disappear before acknowledging the reboot. Observe the
            # bus instead of resending a command with an uncertain outcome.
            if exc.code not in ("TIMEOUT", "TOOL_FAILED"):
                raise
        location = self._wait_loader(target)
        self._phase("restore", "已识别下载设备，正在恢复屏幕的正常启动…")
        try:
            b.run([str(b.tools["rockusb"]), "rd"], gbk=sys.platform == "win32", timeout=12)
        except Fault as exc:
            if exc.code not in ("TIMEOUT", "TOOL_FAILED"):
                raise
        self._phase("adb", "正在等待原来的屏幕重新连接 ADB…")
        end = time.monotonic() + self.adb_timeout
        while True:
            snapshot = b.discover(adb_only=True)
            matches = [d for d in snapshot["adb"] if d["id"] == target]
            if len(matches) == 1 and matches[0]["state"] == "device":
                # adbd may advertise a device before its shell is ready.
                b.identify(snapshot)
                if snapshot.get("identity"):
                    require(self._screen(), "WRONG_MODEL", "重启后屏幕型号不匹配，未保存下载设备绑定。")
                    require(not self._rock(), "TARGET_AMBIGUOUS", "屏幕已恢复，但仍检测到下载设备，未保存绑定。")
                    return location
            require(time.monotonic() < end, "ADB_TIMEOUT", "未等到原屏幕恢复 ADB，未保存下载设备绑定。")
            time.sleep(self.interval)

    def _wait_loader(self, target):
        end = time.monotonic() + self.loader_timeout
        candidate = None
        while True:
            snapshot = self.board.discover(adb_only=True)
            missing = "adb_error" not in snapshot and not any(r["id"] == target for r in snapshot["adb"])
            rows = self._rock()
            if rows:
                require(len(rows) == 1 and rows[0]["id"] and rows[0]["mode"] == "loader",
                        "TARGET_AMBIGUOUS", "无法唯一识别 Loader。为避免操作其他设备，未发送复位指令。")
                require(not candidate or rows[0]["id"] == candidate, "TARGET_CHANGED", "下载设备已变化，未发送复位指令。")
                if missing and candidate:
                    return candidate
                if missing:
                    candidate = rows[0]["id"]
            elif candidate:
                raise Fault("TARGET_CHANGED", "下载设备已断开，未发送复位指令。")
            require(time.monotonic() < end, "LOADER_TIMEOUT", "未检测到匹配的 Loader，请检查 Rockchip 驱动和 USB 连接。")
            time.sleep(self.interval)
