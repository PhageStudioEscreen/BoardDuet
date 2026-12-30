"""One tab-owned interactive ADB PTY, with bounded I/O and no persistent log."""
import codecs
import queue
import subprocess
import threading
import time
import uuid

from boardduet.core import ROOT, Fault, require


class AdbConsole:
    def __init__(self, tool, target, owner):
        self.owner = owner
        self.token = uuid.uuid4().hex
        self.deadline = time.monotonic() + 30
        self.closed = threading.Event()
        self.inputs = queue.Queue(maxsize=32)
        self.outputs = queue.Queue(maxsize=32)
        # Allocate the PTY on the device, not on the PC. Disable adb's local
        # escape shortcuts; the board is responsible for echo and line editing.
        try:
            self.proc = subprocess.Popen(
                [str(tool), "-s", target, "shell", "-tt", "-e", "none"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                cwd=ROOT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            raise Fault("TOOL_UNAVAILABLE", f"adb: {exc}") from exc
        for fn in (self._read, self._write):
            threading.Thread(target=fn, daemon=True).start()

    def _offer(self, text):
        while not self.closed.is_set():
            try:
                self.outputs.put(text, timeout=.5)
                return
            except queue.Full:
                continue

    def _read(self):
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            with self.proc.stdout as stream:
                while not self.closed.is_set() and (chunk := stream.read1(16384)):
                    self._offer(decoder.decode(chunk))
                self._offer(decoder.decode(b"", final=True))
        except OSError:
            pass
        finally:
            self._offer(None)

    def _write(self):
        try:
            with self.proc.stdin as stream:
                while not self.closed.is_set():
                    try:
                        data = self.inputs.get(timeout=.5)
                    except queue.Empty:
                        continue
                    stream.write(data)
                    stream.flush()
        except OSError:
            self.close()

    def send(self, text):
        require(isinstance(text, str) and 0 < len(text.encode()) <= 65536, "BAD_INPUT", "输入限制为 64 KiB")
        require(not self.closed.is_set(), "SHELL_CLOSED", "ADB Shell 已断开")
        try:
            self.inputs.put_nowait(text.encode())
        except queue.Full:
            raise Fault("SHELL_BUSY", "设备暂未接收输入，请检查设备连接")

    def read(self):
        chunks = []
        while not self.closed.is_set() and len(chunks) < 4:
            try:
                chunk = self.outputs.get(timeout=0 if chunks else 1)
            except queue.Empty:
                break
            if chunk is None:
                self.close()
                break
            chunks.append(chunk)
        return {"text": "".join(chunks), "closed": self.closed.is_set()}

    def close(self):
        self.closed.set()
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
