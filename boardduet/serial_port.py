"""One persistent serial reader, independent history cursors and exclusive input."""
import base64
import codecs
import os
import re
import secrets
import sys
import threading
import time
from collections import deque

from boardduet.core import Fault, require

EXPECT_LIMIT = 2_000_000


def ports():
    from serial.tools.list_ports import comports
    return [{"port": p.device, "label": p.description, "hwid": p.hwid} for p in comports()]


class Terminal:
    def __init__(self, events):
        self.events = events
        self.lock = threading.RLock()
        self.device = None
        self.owner = ""
        self.until = 0
        self.generation = 0
        self.port = ""
        self.newline = "\r"
        self.exchange = threading.Lock()

    def state(self):
        with self.lock:
            remaining = max(0, self.until - time.monotonic())
            return {"open": self.device is not None, "port": self.port,
                    "owner": self.owner if remaining else "", "remaining": round(remaining, 1)}

    def open(self, cfg):
        import serial
        with self.lock:
            if self.device:
                return self.state()
            port = cfg["port"]
            entry = next((p for p in ports() if p["port"] == port), None)
            require(entry and entry["hwid"] == cfg["hwid"], "PORT_CHANGED", "请在设置中重新核对串口身份")
            if sys.platform == "linux" and os.path.exists(port):
                require(os.access(port, os.R_OK | os.W_OK), "SERIAL_PERMISSION",
                        f"当前用户不能读写 {port}，请检查串口用户组（如 dialout）和 udev 权限")
            dev = serial.Serial(port, cfg["baud"], bytesize=cfg["bits"], parity=cfg["parity"],
                                stopbits=cfg["stop"], timeout=0.012, write_timeout=2,
                                rtscts=cfg["flow"] == "rtscts", xonxoff=cfg["flow"] == "xonxoff")
            if hasattr(dev, "set_buffer_size"):
                try:
                    dev.set_buffer_size(rx_size=65536)
                except (OSError, NotImplementedError):
                    pass  # Not all USB/serial drivers support resizing.
            self.device, self.port = dev, port
            self.newline = {"CR": "\r", "LF": "\n", "CRLF": "\r\n"}[cfg["newline"]]
            self.events.add("system", f"串口已连接 · {port} / {cfg['baud']}")
            threading.Thread(target=self._reader, args=(dev,), daemon=True).start()
            return self.state()

    def _reader(self, dev):
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while self.device is dev:
                # A short timeout coalesces bursts instead of logging each byte
                # separately, while keeping interactive echo within one frame.
                data = dev.read(4096)
                if data:
                    with self.lock:
                        if self.device is dev:
                            self.events.add("serial", decoder.decode(data),
                                            raw=base64.b64encode(data).decode())
        except (OSError, ValueError, TypeError) as exc:
            with self.lock:
                if self.device is dev:
                    self.close(f"串口断开：{exc}")

    def close(self, reason="串口已关闭"):
        with self.lock:
            dev, self.device = self.device, None
            self.generation += 1
            self.owner, self.until = "", 0
            if dev:
                dev.close()
                self.events.add("system", reason)
            return self.state()

    def acquire(self, owner, ttl=30, force=False):
        with self.lock:
            require(self.device, "SERIAL_CLOSED", "请先连接串口")
            current = self.state()["owner"]
            if current and current != owner and not force:
                raise Fault("DEVICE_BUSY", f"串口输入权由 {current} 持有", True)
            if current != owner or force:
                self.generation += 1
                if force:
                    self.events.add("system", f"{owner} 接管串口输入权")
            self.owner = owner
            self.until = time.monotonic() + ttl
            return self.generation

    def release(self, owner, generation=None):
        with self.lock:
            if owner == self.owner and generation in (None, self.generation):
                self.generation += 1
                self.owner, self.until = "", 0
            return self.state()

    def check(self, owner, generation):
        require(self.generation == generation and self.state()["owner"] == owner,
                "LEASE_REVOKED", "串口输入权已转移或过期，未重发指令")

    def send(self, owner, generation, data):
        with self.lock:
            self.check(owner, generation)
            require(0 < len(data) <= 65536, "BAD_INPUT", "输入长度须为 1–65536 字节")
            cursor = self.events.cursor()
            written = self.device.write(data)
            require(written == len(data), "SHORT_WRITE", "串口仅写入部分字节，请核实设备状态")
            return {"cursor": cursor, "bytes": written}

    def expect(self, after, text, timeout, lease=None, marker=False):
        require(text and len(text) < 4096, "BAD_INPUT", "请提供匹配文本")
        deadline = time.monotonic() + timeout
        chunks, size, overlap, truncated = deque(), 0, "", False
        pattern = re.compile(re.escape(text) + r":(\d+)\r?\n") if marker else None
        while True:
            if lease:
                with self.lock:
                    self.check(*lease)
            batch = self.events.read(after, "serial", include_raw=False)
            require(not batch["gap"], "LOG_GAP", "历史已轮转，请重新取得游标")
            for event in batch["events"]:
                chunk = event["text"]
                chunks.append(chunk)
                size += len(chunk)
                while size > EXPECT_LIMIT and len(chunks) > 1:
                    size -= len(chunks.popleft())
                    truncated = True
                # Scan only the new data and a short overlap for split markers.
                # Retain a bounded tail even if the board never stops printing.
                window = overlap + chunk
                match = pattern.search(window) if pattern else None
                if match or (not pattern and text in window):
                    output = "".join(chunks)
                    result = {"cursor": event["seq"], "text": output, "truncated": truncated}
                    if match:
                        result.update(exit_code=int(match[1]), text=output[:match.start()-len(window)])
                    return result
                overlap = window[-(len(text) + 16):]
            after = batch["cursor"]
            if time.monotonic() >= deadline:
                raise Fault("TIMEOUT", "未在限定时间内匹配到串口输出", True)
            if not batch["events"]:
                time.sleep(0.08)

    def execute(self, owner, args, timeout, begin):
        import shlex
        require(args and all(isinstance(x, str) for x in args), "BAD_INPUT", "缺少设备命令")
        # The command echo does not contain the complete return marker.
        nonce = secrets.token_hex(8)
        command = shlex.join(args) + "; printf '\\n__RK%s:%s\\n' " + nonce + ' "$?"'
        if not self.exchange.acquire(blocking=False):
            raise Fault("DEVICE_BUSY", "另一条串口命令还未完成", True)
        try:
            with begin():
                generation = self.acquire(owner, timeout + 5)
                try:
                    start = self.send(owner, generation, (command + self.newline).encode())
                except Exception:
                    self.release(owner, generation)
                    raise
            try:
                return self.expect(start["cursor"], "__RK" + nonce, timeout, (owner, generation), True)
            finally:
                self.release(owner, generation)
        finally:
            self.exchange.release()
