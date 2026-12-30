"""Single-frame grants on the physical workstation. No file or artifact cache."""
import base64
import hashlib
import re
import secrets
import subprocess
import threading
import time

from boardduet.access import limit_expiry
from boardduet.adb_files import binary_shell
from boardduet.core import ROOT, Fault, require

FIELDS = {name: ("request_id",) for name in ("screen.request", "screen.status", "screen.take", "screen.cancel")}
ACTIVE = ("pending", "approved", "reading")
ERRORS = {
    31: ("FRAME_UNAVAILABLE", "未找到可读取的活动显示层"),
    32: ("FRAME_PERMISSION", "设备未开放显示帧读取权限"),
    33: ("FRAME_MODE", "当前显示设备或布局暂不支持"),
    34: ("FRAME_LAYERS", "检测到多层显示，未取回不完整的画面"),
    35: ("FRAME_BUSY", "显示帧正在切换，请等画面稳定后再申请"),
}


def read_frame(tool, target, cancelled):
    # The only stdin is the reader shipped with this workstation. Neither a
    # workstation peer nor a project can provide code, filenames or options.
    source = (ROOT / "boardduet/drm_reader.py").read_bytes()
    with binary_shell(tool, target, "exec /usr/bin/python3 -I -S -B -", subprocess.PIPE, cancelled, 12) as proc:
        proc.stdin.write(source)
        proc.stdin.close()
        line = proc.stdout.readline(128)
        match = re.fullmatch(rb"BD-FRAME1 240 536 ([0-9]{3,4}) (XR24|RG16) 1 ([0-9a-f]{64})\r?\n", line)
        if not line:
            raise Fault(*ERRORS.get(proc.wait(), ("FRAME_UNAVAILABLE", "请检查设备 Python 3 和 DRM 支持")))
        require(match, "FRAME_MODE", "设备没有返回受支持的单层显示帧")
        stride, fmt, sha = int(match[1]), match[2].decode(), match[3].decode()
        step = 4 if fmt == "XR24" else 2
        require(240*step <= stride <= 1280 and stride % step == 0, "FRAME_STRIDE", "显示帧行跨度不正确")
        size = stride * 536
        # Some Windows adb builds translate LF even with a non-PTY shell.
        translated = line.endswith(b"\r\n")
        data = proc.stdout.read(size*(2 if translated else 1) + 1)
        if translated:
            data = data.replace(b"\r\n", b"\n")
        require(len(data) == size and proc.wait() == 0, "FRAME_SIZE", "设备返回的帧长度或退出状态异常")
        require(hashlib.sha256(data).hexdigest() == sha, "FRAME_HASH", "显示帧摘要不一致")
        return dict(width=240, height=536, planes=1, stride=stride, format=fmt, bytes=size, sha256=sha,
                    data=base64.b64encode(data).decode("ascii"))


class Request:
    """The ID shown to the reviewer is not the private browser request key."""
    def __init__(self, board, grant, owner, key, preview):
        self.board = board
        self.owner = owner
        self.key = key
        self.preview = preview
        self.cancel = threading.Event()
        self.until = time.monotonic() + 120
        info = grant["info"]
        self.row = dict(id=secrets.token_hex(16), target=board.cfg["adb"], state="pending",
                        expires=limit_expiry(info, time.time()+120),
                        recipient=preview["recipient"] if preview else "agent",
                        project=preview["name"] if preview else "", request_id="" if preview else key)
        self.move("approved" if info["scope"] == "full" else "pending")

    def move(self, state):
        self.row = dict(self.row, state=state)
        self.board.journal.add("system", f"单次截图 · {self.row['id']} · {state}")

    def stop(self, state):
        if self.row["state"] in ACTIVE:
            self.cancel.set()
            self.move(state)

    def prune(self):
        if time.monotonic() >= self.until or time.time() >= self.row["expires"]:
            self.stop("expired")

    def decide(self, key, allow):
        require(self.row["id"] == key and self.row["state"] == "pending", "STALE_REQUEST", "本次截图申请已结束")
        self.move("approved" if allow else "rejected")
        return self.row.copy()

    def start(self):
        require(self.row["state"] == "approved", "NOT_APPROVED", "截图未获批准或本次权限已消耗")
        b = self.board
        # Consume before the first device access. Only the waiting RPC owns bytes.
        self.move("reading")
        try:
            with b.exclusive(allow_lease=True):
                require(b.target("adb") == self.row["target"], "TARGET_MISMATCH", "设备绑定已改变")
                b.programs.prune()
                require(not self.cancel.is_set(), "SCREEN_EXPIRED", "截图申请已失效")
                worker = Capture(self)
                worker.start()
                b.programs.worker = worker
                return worker
        except Exception:
            self.stop("failed")
            raise


class Capture(threading.Thread):
    def __init__(self, request):
        super().__init__(daemon=False)
        self.request = request
        self.frame = None
        self.error = Fault("FRAME_UNAVAILABLE", "读取设备显示帧失败")

    def run(self):
        shot = self.request
        try:
            self.frame = read_frame(shot.board.tools["adb"], shot.row["target"], shot.cancel)
        except Fault as exc:
            self.error = exc
        except OSError:
            pass

    def receive(self):
        self.join()
        shot = self.request
        b = shot.board
        with b.gate:
            b.programs.worker = None
            b.programs.prune()
            require(not b.stopping and not shot.cancel.is_set(), "SCREEN_EXPIRED", "取帧过程中授权已结束")
            if self.frame is None:
                shot.move("failed")
                raise self.error
            shot.frame_sha = self.frame["sha256"]
            shot.move("delivered")
            return dict(self.frame, recipient=shot.row["recipient"], request_id=shot.key)


def invoke(board, grant, owner, action, p, preview):
    key = p.get("request_id")
    require(isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key),
            "BAD_INPUT", "请提供唯一截图请求号")
    if preview is not None:
        require(isinstance(preview, dict) and set(preview) == {"recipient", "project", "name"}
                and preview["recipient"] in ("keyboard", "compiler")
                and re.fullmatch("[a-f0-9]{24}", preview["project"]) and re.fullmatch(r"[\w.-]{1,48}", preview["name"])
                and re.fullmatch("[a-f0-9]{32}", key) and owner.endswith("/pgsweb-" + key),
                "BAD_INPUT", "截图来源或接收方无效")
    shot = grant.get("screen")
    if action == "screen.request":
        require(board.cfg["adb"], "NOT_BOUND", "请先绑定 ADB 设备")
        seen = grant.setdefault("screen_ids", set())
        require(key not in seen, "REQUEST_CONFLICT", "此截图请求号已使用")
        require(len(seen) < 128, "TOO_MANY", "请重新申请截图授权")
        require(not shot or shot.row["state"] not in ACTIVE, "SCREEN_BUSY", "请先处理上一次截图申请")
        seen.add(key)
        shot = grant["screen"] = Request(board, grant, owner, key, preview)
    else:
        require(shot and (shot.owner, shot.key, shot.preview) == (owner, key, preview),
                "STALE_REQUEST", "原截图申请与本次调用不匹配")
        if action == "screen.cancel":
            shot.stop("cancelled")
        if action == "screen.take":
            return shot.start()
    return dict(id=shot.row["id"], state=shot.row["state"])
