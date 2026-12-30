"""Agent permission profiles and single-use reviews for bound device commands."""
import copy
import json
import secrets
import shlex
import threading
import time

from boardduet.core import require

PROFILES = ("full", "ask")
SCOPES = (*PROFILES, "read", "propose", "version", "files", "screen", "deploy")
DEFAULT = "full"
# Durations are expressed in minutes; 0 is an explicit permanent grant.
# A revoked/absent permission has an expiry of 0, never None.
DAY = 24 * 60
GRANT_TERMS = (DAY, 7 * DAY, 30 * DAY, 365 * DAY, 0)
COMMANDS = {
    "adb.version": (), "adb.shell": ("args", "timeout"), "adb.reboot": ("target", "timeout"),
    "adb.log": ("lines", "timeout"), "serial.open": (), "serial.close": (),
    "serial.send": ("text", "hex", "no_eol"), "serial.exec": ("args", "timeout"),
}
# Independent pairing has an existing artifact protocol; program access must
# instead use the bounded, digest-checked exchange and its own receipts.
PAIRED = {**COMMANDS, "adb.push": ("path", "artifact_id", "timeout"), "adb.pull": ("path", "timeout")}
REVIEW_SECONDS = 40


def supports(scope, feature):
    return scope in PROFILES or scope == feature


def grant_minutes(value):
    require(type(value) is int and value in GRANT_TERMS,
            "BAD_GRANT", "请选择 1 天、一周、一个月、一年或永久")
    return value


def limit_expiry(info, deadline):
    """A permanent approval never makes an individual operation permanent."""
    return deadline if info["expires"] is None else min(deadline, info["expires"])


def device_command(board, action, params, owner):
    if action == "adb.version":
        return board.adb("shell", dict(board=params["board"], args=["uname", "-r"], timeout=10), owner)
    channel, op = action.split(".")
    if channel == "serial":
        return board.serial(op, params, owner, True)
    return board.adb(op, params, owner)


class CommandReview:
    """Hold the original call, not a reusable capability. Never log payloads."""
    def __init__(self, board, action, params, owner, grant=None):
        fields = (COMMANDS if grant else PAIRED)[action]
        if grant is None:
            # Older paired clients include unset argparse flags on every call.
            params = {k: v for k, v in params.items()
                      if not (v is False and k in ("raw", "follow", "no_eol", "reboot"))}
        require(set(params) <= {"board", *fields}, "BAD_INPUT", "请核对设备操作参数")
        self.board, self.grant, self.cfg = board, grant, board.cfg
        self.action, self.params, self.owner = action, copy.deepcopy(params), owner
        self.event = threading.Event()
        self.allowed = False
        info = grant["info"] if grant else self.cfg
        self.until = time.monotonic() + REVIEW_SECONDS
        target = self.cfg["adb" if action.startswith("adb.") else "port"]
        require(target, "NOT_BOUND", "请先绑定目标设备")
        # Escape control characters and show the exact values to the reviewer.
        detail = {k: self.params[k] for k in fields if k in self.params}
        if action == "adb.version":
            detail = {"args": ["uname", "-r"]}
        command = ""
        if action in ("adb.shell", "adb.version", "serial.exec"):
            args = detail.get("args")
            require(isinstance(args, list) and args and all(isinstance(arg, str) for arg in args),
                    "BAD_INPUT", "请指定设备命令")
            command = shlex.join(args)
        encoded = json.dumps(detail, ensure_ascii=False)
        require(len(encoded) <= 4096 and encoded.isprintable(), "BAD_INPUT", "操作内容过长或含不可显示字符")
        self.row = dict(id=secrets.token_hex(16), board=self.cfg["board"], target=target,
                        action=action, command=command if command.isprintable() else "", detail=encoded,
                        user=info["user"] if grant else "独立配对 Agent",
                        source=info["source"] if grant else "", grant=info["id"] if grant else "",
                        session=owner.rsplit("/", 1)[-1],
                        expires=limit_expiry(info, time.time()+REVIEW_SECONDS))
        board.journal.add("system", f"等待确认设备操作 · {action} · {self.row['id']}")

    def live(self):
        if time.monotonic() >= self.until or time.time() >= self.row["expires"] or self.board.stopping:
            return False
        if self.board.cfg is not self.cfg:
            return False
        if self.grant:
            info = self.grant["info"]
            return (self.board.programs.grants.get(info["id"]) is self.grant
                    and info["status"] == "active" and info["scope"] == "ask")
        return self.cfg["agent_ask"]

    def decide(self, allow):
        require(self.live() and not self.event.is_set(), "STALE_REQUEST", "该操作已结束或已失效")
        self.allowed = allow
        if not allow:
            self.board.journal.add("system", f"已拒绝设备操作 · {self.action} · {self.row['id']}")
        self.event.set()
        return {"approved": allow}

    def receive(self):
        b = self.board
        try:
            self.event.wait(max(0, self.until-time.monotonic()))
            with b.gate:
                b.programs.prune()
                require(self.live(), "APPROVAL_EXPIRED", "等待确认超时或授权已结束，未执行")
                require(self.allowed, "REJECTED", "接板人已拒绝，未执行")
                b.journal.add("system", f"已确认设备操作 · {self.action} · {self.row['id']}")
                result = device_command(b, self.action, self.params, self.owner)
                b.programs.prune()
                if self.grant:
                    require(self.grant["info"]["id"] in b.programs.grants, "GRANT_EXPIRED", "操作期间授权已结束")
                return result
        finally:
            with b.gate:
                b.programs.commands.pop(self.row["id"], None)
