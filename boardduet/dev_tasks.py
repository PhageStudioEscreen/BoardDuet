"""One setup task per workstation, observable after page reload without replay."""
import secrets
import threading
import time

from boardduet.core import Fault, require


class AssetTask:
    def __init__(self):
        self.lock = threading.Lock()
        self.job = None

    def status(self, key=None):
        with self.lock:
            row = self.job
            if key is None and (not row or row["phase"] in ("failed", "done")):
                return None
            require(row and key in (None, row["id"]), "STALE_TASK", "准备任务已变化，请重新检测。")
            return dict(row, seconds=int(time.monotonic() - row["started"]))

    def start(self, container, asset, local):
        return self.submit(asset, lambda report: container.prepare(asset, local=local, report=report))

    def submit(self, asset, operation, *, context=None):
        with self.lock:
            require(not self.job or self.job["phase"] in ("failed", "done"),
                    "BUSY", "已有准备任务，请先检查当前进度。")
            key = secrets.token_hex(12)
            self.job = dict(id=key, asset=asset, phase="checking", started=time.monotonic())
            if context:
                self.job["context"] = context
            worker = threading.Thread(target=self._run, args=(operation,), daemon=True)
            try:
                worker.start()
            except RuntimeError:
                self.job = None
                raise
            return dict(job=self.job.copy())

    def _run(self, operation):
        def report(phase, downloaded=0, total=0):
            with self.lock:
                self.job.update(phase=phase, downloaded=downloaded, total=total)
        try:
            result = operation(report)
        except Fault as exc:
            outcome = dict(phase="failed", code=exc.code, error=str(exc))
        except Exception:
            outcome = dict(phase="failed", code="PREPARE_FAILED", error="准备中断，请核对磁盘空间、网络和 Docker 后重试。")
        else:
            outcome = dict(phase="done", result=result)
        with self.lock:
            self.job.update(outcome)
