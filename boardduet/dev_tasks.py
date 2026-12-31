"""One setup task per workstation, observable after page reload without replay."""
import math
import secrets
import threading
import time

from boardduet.core import Fault, require


class AssetTask:
    def __init__(self):
        self.lock = threading.Lock()
        self.job = None
        self.network = None

    def status(self, key=None):
        with self.lock:
            row = self.job
            if key is None and (not row or row["phase"] in ("failed", "done")):
                return None
            require(row and key in (None, row["id"]), "STALE_TASK", "准备任务已变化，请重新检测。")
            now=time.monotonic()
            current=dict(row,seconds=int(now-row["started"]))
            if row["phase"] in ("gitConnect","gitReceive"):
                current["idleSeconds"]=int(now-row["lastProgress"])
            if now-row.get("lastChange",0)>5:
                current.update(speed=None,remaining=None)
            if now-row.get("lastProgress",0)>5:
                current["byteRate"]=None
            return current

    def check_network(self, key):
        # The client cannot choose a host, image, command or URL. A failed
        # transfer may still be diagnosed, without re-submitting the install.
        with self.lock:
            job = self.job
            require(job and job["id"] == key and self.network and job.get("gitStarted")
                    and job["phase"] in ("gitConnect", "gitReceive", "failed"),
                    "STALE_TASK", "下载任务已变化，请重新核对进度。")
            network = self.network
        result = network.check()
        with self.lock:
            require(self.job is job, "STALE_TASK", "下载任务已变化，请重新核对进度。")
        return result

    def start(self, container, asset, local):
        return self.submit(asset, lambda report: container.prepare(asset, local=local, report=report))

    def submit(self, asset, operation, *, context=None, network=None):
        with self.lock:
            require(not self.job or self.job["phase"] in ("failed", "done"),
                    "BUSY", "已有准备任务，请先检查当前进度。")
            key = secrets.token_hex(12)
            self.job = dict(id=key, asset=asset, phase="checking", started=time.monotonic())
            self.network = network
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
        def report(phase, downloaded=0, total=0, source="", byte_rate=0, received=0):
            with self.lock:
                now=time.monotonic()
                row=self.job
                changed=phase!=row["phase"] or source!=row.get("source") or downloaded<row.get("downloaded",0)
                if changed:
                    row.update(sampleTime=now,sampleBytes=downloaded,speed=None,remaining=None,
                               lastChange=now,lastProgress=now,received=0,byteRate=None)
                elif downloaded>row.get("downloaded",0):
                    # Connection negotiation and cache lookup are not transfer time.
                    if not row.get("downloaded") or now-row["lastChange"]>5:
                        row.update(sampleTime=now,sampleBytes=downloaded,speed=None,byteRate=None)
                    row["lastChange"]=now
                    row["lastProgress"]=now
                if phase in ("gitConnect","gitReceive"):
                    row["gitStarted"]=True
                if received>row["received"]:
                    row.update(received=received,lastProgress=now)
                elapsed=now-row["sampleTime"]
                if downloaded>row["sampleBytes"] and elapsed>=.35:
                    rate=(downloaded-row["sampleBytes"])/elapsed
                    speed=(row.get("speed") or rate)*.55+rate*.45
                    row.update(sampleTime=now,sampleBytes=downloaded,speed=speed)
                if byte_rate:
                    row["byteRate"]=byte_rate
                row.update(phase=phase, downloaded=downloaded, total=total,source=source)
                row["remaining"]=(math.ceil((total-downloaded)/row["speed"])
                                  if total>downloaded and row.get("speed") else None)
                if phase in ("imageReady","sdkReady","projectReady"):
                    row["completed"]=[*row.get("completed",[]),phase.removesuffix("Ready")]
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
            if outcome["phase"]=="done" or not self.job.get("gitStarted"):
                self.network=None
