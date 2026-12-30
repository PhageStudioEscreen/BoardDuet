"""One approval, one device file, one receiver. All transitions run under Backend.gate."""
import base64
import re
import threading
import time
import uuid

from boardduet import access, adb_files
from boardduet.core import Fault, digest, require
from boardduet.storage import CHUNK, identifier

PENDING = ("pending", "approved", "uploading", "reading", "downloading", "writing")
KEYS = ("job", "request_id")
FIELDS = {
    "transfer.request": ("direction", "path", "limit", "size", "sha256", "purpose", "request_id"),
    "adb.pull": KEYS, "adb.push": KEYS, "transfer.abort": KEYS,
    "transfer.chunk": (*KEYS, "offset", "data"), "transfer.commit": KEYS,
    "transfer.read": (*KEYS, "offset"), "transfer.finish": (*KEYS, "size", "sha256"),
}


def request_file(b, grant, owner, p):
    request = p["request_id"]
    require(isinstance(request, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", request),
            "BAD_INPUT", "请指定唯一请求号")
    adb_files.filename(p["path"])
    purpose = p.get("purpose", "")
    require(isinstance(purpose, str) and purpose.isprintable() and len(purpose) <= 160,
            "BAD_INPUT", "用途限 160 字单行文字")
    direction = p["direction"]
    require(direction in ("pull", "push"), "BAD_INPUT", "请选择文件传输方向")
    if direction == "push":
        require("limit" not in p, "BAD_INPUT", "发送只使用已核对的文件大小")
        limit, sha = p["size"], identifier(p["sha256"])
    else:
        require("size" not in p and "sha256" not in p, "BAD_INPUT", "取回文件的长度和摘要由设备报告")
        limit = p["limit"]
    require(type(limit) is int and 0 < limit <= adb_files.MAX_BYTES, "BAD_SIZE", "单文件须非空且不超过 64 MiB")
    require(b.cfg["adb"], "NOT_BOUND", "请先在接板电脑绑定 ADB")
    spec = dict(owner=owner, board=p["board"], target=b.cfg["adb"], direction=direction,
                path=p["path"], limit=limit, purpose=purpose)
    if direction == "push":
        spec.update(size=limit, sha256=sha)
    previous = b.journal.operation(request, by_request=True)
    if previous:
        require(all(previous.get(k) == v for k, v in spec.items()), "REQUEST_CONFLICT", "请求号已被使用")
        return previous
    require(not b.journal.lookup(request), "REQUEST_CONFLICT", "请求号已用于其他任务")
    old = grant.get("file")
    require(not old or old.row["state"] not in PENDING, "TRANSFER_BUSY", "请先处理该授权下的文件申请")
    job = dict(spec, request_id=request, job_id=uuid.uuid4().hex, kind="transfer",
               user=grant["info"]["user"], uid=grant["info"]["uid"],
               started=time.time(), expires=access.limit_expiry(grant["info"], time.time()+300))
    transfer = FileTransfer(b, job)
    transfer.move("approved" if grant["info"]["scope"] == "full" else "pending")
    grant["file"] = transfer
    return transfer.row.copy()


class FileTransfer:
    def __init__(self, board, job):
        self.board = board
        self.row = job
        self.path = board.storage.exchange / (job["job_id"] + ".part")
        self.cancel = threading.Event()
        self.until = time.monotonic() + 300
        self.idle = self.until
        self.offset = 0
        self.upload = None
        self.worker = None

    def move(self, state, **details):
        row = dict(self.row, state=state, **details)
        if state == "unknown":
            row["error"] = "写入结果未知，请检查原请求及设备文件，不要重试"
        elif state == "failed":
            row["error"] = adb_files.FAILURE_HINTS.get(row.get("code"), "传输失败，请检查设备和暂存空间")
        if state not in PENDING:
            row["finished"] = time.time()
        self.board.journal.save_operation(row)
        self.row = row
        # Logs are also visible to other observers. Keep paths and hashes private.
        self.board.journal.add("file", f"ADB {row['direction']} · {state}", row["job_id"])
        if state not in PENDING and not self.worker:
            self.cleanup()

    def cleanup(self):
        try:
            if self.upload:
                self.board.storage.discard_upload(self.upload, self.row["owner"])
                self.upload = None
            self.path.unlink(missing_ok=True)
        except OSError:
            self.board.journal.add("error", "临时文件清理失败，将在服务重启时清理")

    def stop(self, reason):
        if self.row["state"] in PENDING:
            self.cancel.set()
            # Once ADB has been dispatched we cannot promise nothing changed.
            self.move("unknown" if self.row["state"] == "writing" else reason, code=reason.upper())

    def prune(self):
        if time.monotonic() >= min(self.idle, self.until) or time.time() >= self.row["expires"]:
            self.stop("expired")

    def decide(self, allow, p):
        require(self.row["request_id"] == p["request_id"] and self.row["job_id"] == p["job"]
                and self.row["state"] == "pending", "STALE_REQUEST", "文件申请已处理、已更换或失效")
        self.move("approved" if allow else "rejected")
        return self.row.copy()

    def call(self, action, p, owner):
        b, row = self.board, self.row
        require(row["owner"] == owner and row["job_id"] == p["job"] and row["request_id"] == p["request_id"],
                "DENIED", "文件申请与本次会话不匹配")
        state = row["state"]
        if action == "transfer.abort":
            self.stop("cancelled")
        elif action in ("adb.pull", "adb.push"):
            require(state == "approved" and action == "adb." + row["direction"],
                    "NOT_APPROVED", "请先由接板人核对该文件，已执行的请求不能再次使用")
            if action == "adb.pull":
                self.device_step()
            else:
                self.upload = b.storage.transfer("artifact.begin", row, owner, snapshot=self.path)["upload"]
                self.move("uploading")
                self.idle = time.monotonic()+30
        elif action == "transfer.chunk":
            require(state == "uploading" and type(p["offset"]) is int and p["data"],
                    "BAD_UPLOAD", "没有可用的上传")
            result = b.storage.transfer("artifact.chunk", dict(p, upload=self.upload), owner)
            self.idle = time.monotonic()+30
            return result
        elif action == "transfer.commit":
            require(state == "uploading", "BAD_UPLOAD", "没有可用的上传")
            try:
                b.storage.transfer("artifact.finish", {"upload": self.upload}, owner, snapshot=self.path)
            except (Fault, OSError) as exc:
                self.move("failed", code=getattr(exc, "code", "STAGING_FAILED"))
                raise
            self.upload = None
            self.device_step()
        elif action == "transfer.read":
            require(state == "downloading" and type(p["offset"]) is int
                    and p["offset"] == self.offset < row["size"], "BAD_OFFSET", "取回会话或分块位置无效")
            with self.path.open("rb") as source:
                source.seek(self.offset)
                block = source.read(min(CHUNK, row["size"]-self.offset))
            require(block, "INTERRUPTED", "文件取回中断")
            self.offset += len(block)
            self.idle = time.monotonic()+30
            return dict(offset=self.offset, data=base64.b64encode(block).decode("ascii"))
        elif action == "transfer.finish":
            require(state == "downloading" and type(p["size"]) is int and self.offset == row["size"] == p["size"]
                    and row["sha256"] == p["sha256"], "BAD_RECEIPT", "文件尚未完整取回或摘要不符")
            self.device_step(finish=True)
        else:
            raise Fault("DENIED", "未获准的文件操作")
        return self.row.copy()

    def device_step(self, *, finish=False):
        b, row = self.board, self.row
        push = row["direction"] == "push"
        try:
            with b.exclusive(row["board"]):
                require(b.target("adb") == row["target"], "TARGET_MISMATCH", "ADB 绑定已改变")
                b.programs.prune()
                require(not self.cancel.is_set(), "GRANT_EXPIRED", "核对设备期间申请已失效")
                if finish:
                    # Revalidate once more before the client publishes the file.
                    self.move("succeeded")
                    return
                if not push:
                    b.storage.require_space(row["limit"])
                self.idle = self.until
                # Persist intent BEFORE issuing the write. No retry path from this state.
                self.move("writing" if push else "reading")
                self.worker = b.programs.worker = threading.Thread(target=self.run, daemon=False)
                try:
                    self.worker.start()
                except RuntimeError as exc:
                    self.worker = b.programs.worker = None
                    raise Fault("START_FAILED", "无法启动文件传输") from exc
        except Fault as exc:
            if not self.cancel.is_set():
                self.move("failed", code=exc.code)
            raise

    def run(self):
        # Do not hold the board gate over binary I/O. Its worker slot keeps
        # other hardware users out while revoke/expiry can interrupt the tool.
        b, row = self.board, self.row
        push = row["direction"] == "push"
        state, result = ("unknown" if push else "failed"), dict(code="INTERRUPTED")
        try:
            size, sha = b.file_runner(b.tools["adb"], row.copy(), self.path, self.cancel)
            require(0 < size <= row["limit"], "BAD_SIZE", "文件大小超出授权范围")
            require((not push or (size == row["size"] and sha == row["sha256"]))
                    and self.path.stat().st_size == size and digest(self.path) == sha,
                    "HASH_MISMATCH", "文件传输校验失败")
            state = "succeeded" if push else "downloading"
            result = dict(size=size, sha256=sha, exit_code=0)
        except Exception as exc:
            code = getattr(exc, "code", "TRANSFER_FAILED")
            state = "unknown" if push and code not in ("TOOL_UNAVAILABLE", "BAD_DIRECTORY",
                                                       "DESTINATION_EXISTS") else "failed"
            result = dict(code=code, exit_code=getattr(exc, "exit_code", None))
        finally:
            with b.gate:
                try:
                    b.programs.prune()
                finally:
                    self.worker = b.programs.worker = None
                if self.cancel.is_set():
                    self.cleanup()
                else:
                    self.idle = time.monotonic()+30
                    self.move(state, **result)
