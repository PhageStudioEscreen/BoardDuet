"""Physical approval and bounded transport for the device's offline package manager."""
import json
import re
import secrets
import subprocess
import threading
import time

from boardduet.access import limit_expiry
from boardduet.adb_files import binary_shell
from boardduet.core import Fault, require

FIELDS = {"deploy.list": (), "deploy.plan": ("pick",), "deploy.submit": ("pick", "request_id"),
          "deploy.receipt": ("request_id",)}
PICK = re.compile(r"install:[0-9a-f]{64}|(?:rollback|launch):[a-zA-Z_][a-zA-Z_0-9]{0,99}")
HEX = re.compile("[0-9a-f]{64}")
VERSION = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,9}){2}")
ERRORS = {"BAD_PACKAGE", "UNTRUSTED_SOURCE", "NOT_STAGED", "BAD_SELECTION", "MISSING_RUNTIME", "NO_SPACE",
          "DEVICE_BUSY", "PLAN_CHANGED", "MENU_REQUIRED", "NOT_INSTALLED", "NO_ROLLBACK", "BAD_SERVICE",
          "VERSION_CONFLICT", "ALREADY_INSTALLED", "TOO_MANY_PACKAGES", "RESULT_UNKNOWN", "APP_RUNNING"}
ACTIVE = ("pending", "writing")


def valid_pick(value):
    return isinstance(value, str) and PICK.fullmatch(value)


def validate(data, pick=None):
    """Check the transport contract, not the publisher policy or package contents."""
    def check(condition):
        require(condition, "BAD_REPLY", "设备部署回执不完整")

    def item(row):
        check(isinstance(row, dict) and valid_pick(row.get("pick"))
              and re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]{0,99}", row["app"])
              and isinstance(row["name"], str) and row["name"].isprintable() and 0 < len(row["name"]) <= 128
              and VERSION.fullmatch(row["version"]) and re.fullmatch("[a-zA-Z0-9_][a-zA-Z0-9_-]{0,63}", row["source"]))
        if not row["pick"].startswith("install:"):
            check(row["pick"].split(":")[1] == row["app"])
        return {k: row[k] for k in ("pick", "app", "name", "version", "source")}

    check(isinstance(data, dict))
    if pick is None:
        check(isinstance(data.get("items"), list) and len(data["items"]) <= 96
              and type(data["skipped"]) is int and data["skipped"] >= 0)
        return dict(items=[item(row) for row in data["items"]], skipped=data["skipped"])
    row = item(data)
    check(row["pick"] == pick and (data["current"] == "" or VERSION.fullmatch(data["current"]))
          and HEX.fullmatch(data["sha256"]) and HEX.fullmatch(data["token"])
          and (data["publisher"] == "" or HEX.fullmatch(data["publisher"]))
          and re.fullmatch("[a-zA-Z0-9_.-]{1,128}", data["core"])
          and type(data["install_runtime"]) is bool and type(data["required"]) is int and data["required"] >= 0
          and isinstance(data["risks"], list) and len(data["risks"]) <= 3
          and all(v in ("unofficial", "downgrade", "replace_previous", "switch_app") for v in data["risks"])
          and len(set(data["risks"])) == len(data["risks"])
          and ("switch_app" not in data["risks"] or pick.startswith("launch:")))
    if pick.startswith("install:"):
        check(pick == "install:" + data["sha256"] and data["publisher"])
    row.update({k: data[k] for k in ("current", "sha256", "token", "publisher", "core", "install_runtime", "required", "risks")})
    return row


def exchange(tool, target, params):
    """Only this recipe is executable. Arguments travel as bounded JSON, not shell text."""
    with binary_shell(tool, target, "exec /usr/bin/pgs-pkg deploy", subprocess.PIPE, threading.Event(),
                      45 if params["action"] == "apply" else 20) as proc:
        proc.stdin.write(json.dumps(params, allow_nan=False).encode())
        proc.stdin.close()
        raw = proc.stdout.read(65537)
        require(len(raw) <= 65536, "BAD_REPLY", "设备部署回执过长")
        code = proc.wait()
    require(raw, "PKG_UNAVAILABLE", "设备上的 pgs-pkg 不支持部署，请核对固件版本")
    try:
        reply = json.loads(raw)
        if reply["v"] == 1 and code == 2 and reply["ok"] is False and reply["code"] in ERRORS:
            raise Fault(reply["code"], "设备未确认此次应用操作")
        require(reply["v"] == 1 and not code and reply["ok"] is True, "BAD_REPLY", "设备部署回执无效")
        result = reply["result"]
        if params["action"] == "apply":
            return result
        return validate(result, params.get("pick"))
    except (KeyError, ValueError, TypeError, RecursionError) as exc:
        raise Fault("BAD_REPLY", "设备部署回执无效") from exc


def public(row):
    return {k: row[k] for k in ("state", "plan", "request_id", "job_id", "expires", "verified", "code", "project", "project_id")
            if k in row}


def invoke(board, grant, owner, action, params, preview):
    if preview is not None:
        require(isinstance(preview, dict) and set(preview) == {"recipient", "project", "name"}
                and preview["recipient"] in ("keyboard", "compiler")
                and re.fullmatch("[a-f0-9]{24}", preview["project"]) and re.fullmatch(r"[\w.-]{1,48}", preview["name"])
                and action in ("deploy.list", "deploy.submit"), "BAD_INPUT", "请核对部署来源")
    pick = params.get("pick")
    if action in ("deploy.plan", "deploy.submit"):
        require(valid_pick(pick), "BAD_SELECTION", "请选择已暂存的应用包或已安装的应用")
    if action in ("deploy.submit", "deploy.receipt"):
        key = params.get("request_id")
        if preview is not None:
            require(isinstance(key, str) and re.fullmatch("[a-f0-9]{32}", key) and owner.endswith("/pgsweb-"+key),
                    "BAD_INPUT", "应用方案会话不匹配")
        require(isinstance(key, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", key), "BAD_INPUT", "需要唯一请求号")
        existing = board.journal.operation(key, True)
        if action == "deploy.receipt":
            require(existing and existing["kind"] == "deployment" and existing["owner"] == owner,
                    "NO_JOB", "没有找到本次会话的部署申请")
            return public(existing)
        if existing:
            require(existing["kind"] == "deployment" and existing["owner"] == owner and existing["plan"]["pick"] == pick
                    and existing["preview"] == preview, "REQUEST_CONFLICT", "请求号已用于其他操作")
            return public(existing)
        require(not board.journal.lookup(key), "REQUEST_CONFLICT", "请求号已用于其他任务")
        old = grant.get("deployment")
        require(not old or old.row["state"] not in ACTIVE, "DEPLOY_BUSY", "请先处理上一份应用方案")
    with board.exclusive(params["board"], allow_lease=True):
        target = board.target("adb")
        command = dict(action="list") if action == "deploy.list" else dict(action="plan", pick=pick)
        result = exchange(board.tools["adb"], target, command)
        board.programs.prune()
        require(grant["info"]["id"] in board.programs.grants, "GRANT_EXPIRED", "预检期间授权已结束")
        if action != "deploy.submit":
            return result
        info = grant["info"]
        row = dict(kind="deployment", job_id=secrets.token_hex(16), request_id=key, owner=owner,
                   board=info["board"], user=info["user"], uid=info["uid"], target=target, plan=result,
                   project=preview["name"] if preview else "", project_id=preview["project"] if preview else "",
                   preview=preview, started=time.time(),
                   expires=limit_expiry(info, time.time()+300))
        job = grant["deployment"] = Deployment(board, row)
        if info["scope"] == "full":
            try:
                job.start()
            except Fault as exc:
                job.stop("failed", code=exc.code)
                raise
        return public(job.row)


class Deployment:
    """Approval is the only transition to writing. A disconnected caller cannot replay it."""
    def __init__(self, board, row):
        self.board = board
        self.row = row
        self.until = time.monotonic() + 300
        self.move("pending")

    def move(self, state, **changes):
        row = dict(self.row, state=state, **changes)
        self.board.journal.save_operation(row)
        self.row = row
        self.board.journal.add("system", f"单应用操作 · {row['job_id']} · {state}")

    def stop(self, reason, **details):
        if self.row["state"] == "pending":
            self.move(reason, **details)

    def prune(self):
        if time.monotonic() >= self.until or time.time() >= self.row["expires"]:
            self.stop("expired")

    def decide(self, p, allow):
        row = self.row
        plan = row["plan"]
        require(row["state"] == "pending" and p["job"] == row["job_id"] and p["request_id"] == row["request_id"]
                and p["token"] == plan["token"], "STALE_REQUEST", "请重新核对本次应用方案")
        if not allow:
            self.move("rejected")
        else:
            require(p["accept"] == plan["risks"], "CONFIRM_REQUIRED", "请逐项确认本次操作的风险")
            self.start()
        return public(self.row)

    def start(self):
        b, row = self.board, self.row
        with b.exclusive(row["board"]):
            require(b.target("adb") == row["target"], "TARGET_MISMATCH", "原设备已改变")
            b.programs.prune()
            require(self.row["state"] == "pending", "STALE_REQUEST", "授权或方案已结束")
            self.move("writing")
            b.programs.worker = threading.Thread(target=self.run, daemon=False)
            try:
                b.programs.worker.start()
            except RuntimeError:
                b.programs.worker = None
                self.move("failed", code="START_FAILED")

    def run(self):
        b, row = self.board, self.row
        plan = row["plan"]
        state, detail = "unknown", dict(code="RESULT_UNKNOWN")
        try:
            result = exchange(b.tools["adb"], row["target"], dict(action="apply", pick=plan["pick"],
                              token=plan["token"], accept=plan["risks"]))
            expected = "running" if plan["pick"].startswith("launch:") else "installed"
            if result == dict(token=plan["token"], version=plan["version"], verified=expected):
                state, detail = "succeeded", dict(verified=expected)
        except Fault as exc:
            if exc.code in ERRORS - {"RESULT_UNKNOWN"}:
                state, detail = "failed", dict(code=exc.code)
        except OSError:
            pass
        finally:
            with b.gate:
                b.programs.worker = None
                self.move(state, **detail)
