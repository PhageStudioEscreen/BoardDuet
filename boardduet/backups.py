"""Local owner's typed requests to the keyboard backup service. Never transfer archives."""

import json
import re
import tempfile
import threading

from boardduet.adb_files import binary_shell
from boardduet.core import Fault, require

ID = re.compile(r"[0-9]{12}-[0-9a-f]{16}")
HEX = re.compile(r"[0-9a-f]{64}")
GROUPS = (
    "system",
    "clock",
    "proxy",
    "wifi",
    "sources",
    "app.menu",
    "app.keyboard",
    "app.pomodoro",
    "app.quota",
    "app.nes",
    "app.flappybird",
    "app.sushi",
    "app.helloworld",
    "saves",
)
FIELDS = {
    "list": {"before"},
    "verify": {"id"},
    "create": {"name", "groups"},
    "protect": {"id", "value"},
    "delete": {"id", "confirm"},
    "preview": {"id", "index"},
    "queue": {"id", "index", "token", "confirm"},
    "cancel": {"id"},
    "configure": {"enabled", "days", "minute", "keep", "token"},
}
MESSAGES = {
    "UNSUPPORTED": "键盘固件没有机内备份服务。可使用固件下载页的单次配置迁移。",
    "NOT_MOUNTED": "键盘用户分区未就绪，请检查存储，暂时不要升级。",
    "UNSAFE": "存储路径或权限异常，已停止操作。",
    "LIMIT": "本次配置或存档过大，请分开备份。",
    "NO_SPACE": "键盘空间不足，请先检查存储。原有备份不会自动删除。",
    "CHANGED": "配置或计划已经变化，请刷新后重新核对。",
    "MISMATCH": "无法核对备份与这把键盘的关系，已拒绝恢复。",
    "INCOMPATIBLE": "应用版本或官方公钥与备份不一致，不能直接恢复。",
    "TRUST_EXISTS": "已存在其他软件源或授权，不会覆盖。请在键盘上重新核对。",
    "PROTECTED": "这份备份已锁定或正在用于恢复。",
    "INVALID_CONFIG": "选中的配置格式无法识别，请在键盘上检查对应设置。",
    "CORRUPT": "备份已损坏或校验不通过，未恢复。",
    "MISSING": "找不到对应备份，请刷新列表。",
    "BUSY": "键盘正忙或已有待恢复项目，请稍后刷新。",
    "SAME": "当前内容与备份相同，无需恢复。",
    "EMPTY": "选择的项目没有可用数据，请刷新后重选。",
    "BAD_INPUT": "请重新核对备份项目和选项。",
    "UNKNOWN": "结果尚未确认，请先刷新备份历史，不要重复提交。",
}
COMMAND = (
    "if [ -x /usr/bin/pgs-backup ]; then exec /usr/bin/pgs-backup request; else echo NO_BACKUP_SERVICE; fi"
)


def valid_item(value):
    return (
        isinstance(value, str)
        and value.isprintable()
        and (value in GROUPS or re.fullmatch(r"save:(?:bundle|user|external):[^/\\]{1,160}\.srm", value))
    )


def validate(p):
    def check(ok):
        require(ok, "BAD_INPUT", MESSAGES["BAD_INPUT"])

    check(isinstance(p, dict) and isinstance(p.get("op"), str) and p["op"] in FIELDS)
    op = p["op"]
    check(set(p) == FIELDS[op] | {"board", "adb", "op"})
    for key in ("board", "adb"):
        check(isinstance(p[key], str) and p[key])
    if "id" in p:
        check(isinstance(p["id"], str) and ID.fullmatch(p["id"]))
    if "token" in p:
        check(isinstance(p["token"], str) and HEX.fullmatch(p["token"]))
    if "index" in p:
        check(type(p["index"]) is int and 0 <= p["index"] < 128)
    if op == "queue":
        check(valid_item(p["confirm"]))
    elif op == "delete":
        check(p["id"] == p["confirm"])
    elif op == "protect":
        check(type(p["value"]) is bool)
    elif op == "create":
        check(
            isinstance(p["name"], str) and len(p["name"]) <= 48 and (not p["name"] or p["name"].isprintable())
        )
        groups = p["groups"]
        check(
            isinstance(groups, list)
            and 0 < len(groups) <= len(GROUPS)
            and all(x in GROUPS for x in groups)
            and len(set(groups)) == len(groups)
        )
    elif op == "list":
        check(isinstance(p["before"], str) and (not p["before"] or ID.fullmatch(p["before"])))
    elif op == "configure":
        days = p["days"]
        check(
            type(p["enabled"]) is bool
            and isinstance(days, list)
            and 1 <= len(days) <= 7
            and all(type(x) is int and 0 <= x <= 6 for x in days)
            and len(set(days)) == len(days)
            and type(p["minute"]) is int
            and 0 <= p["minute"] < 1440
            and type(p["keep"]) is int
            and 1 <= p["keep"] <= 30
        )
    return {k: v for k, v in p.items() if k not in ("board", "adb")}


def exchange(tool, target, payload):
    with tempfile.TemporaryFile() as source:
        source.write(json.dumps(payload, separators=(",", ":")).encode() + b"\n")
        source.seek(0)
        with binary_shell(tool, target, COMMAND, source, threading.Event(), 45) as proc:
            data = proc.stdout.read(131073)
            require(len(data) <= 131072, "UNKNOWN", MESSAGES["UNKNOWN"])
            status = proc.wait()
    if not status and data.strip() == b"NO_BACKUP_SERVICE":
        raise Fault("UNSUPPORTED", MESSAGES["UNSUPPORTED"])
    reply = json.loads(data)
    if reply.get("ok") is False:
        error = reply.get("error")
        code = error if isinstance(error, str) and error in MESSAGES else "UNKNOWN"
        raise Fault(code, MESSAGES[code])
    require(not status and reply.get("ok") is True, "UNKNOWN", MESSAGES["UNKNOWN"])
    return reply["result"]


def public(payload, reply):
    """Explicitly select response fields: no raw files, package data or stderr to the browser."""

    def check(ok):
        require(ok, "UNKNOWN", MESSAGES["UNKNOWN"])

    def number(x):
        check(type(x) is int and 0 <= x < 2**53)
        return x

    def row(item):
        check(ID.fullmatch(item["id"]))
        if item["kind"] == "damaged":
            return dict(id=item["id"], kind="damaged")
        check(item["kind"] in ("auto", "manual", "undo") and type(item["protected"]) is bool)
        check(isinstance(item["name"], str) and len(item["name"]) <= 48)
        check(re.fullmatch(r"[0-9.]{0,32}", item["firmware"]))
        return dict(
            id=item["id"],
            kind=item["kind"],
            created=number(item["created"]),
            bytes=number(item["bytes"]),
            name=item["name"],
            protected=item["protected"],
            firmware=item["firmware"],
        )

    op = payload["op"]
    if op == "list":
        check(reply["format"] == 1 and len(reply["rows"]) <= 20 and type(reply["more"]) is bool)
        job = reply["restore"]
        if job:
            check(
                ID.fullmatch(job["id"])
                and job["status"] in ("queued", "applying", "restored", "failed", "cancelled")
            )
            check("key" not in job or valid_item(job["key"]))
            job = dict(
                id=job["id"],
                key=job.get("key"),
                status=job["status"],
                error=MESSAGES.get(job.get("error"), ""),
            )
        policy = reply["schedule"]
        cfg = {k: policy[k] for k in ("enabled", "minute", "keep", "days", "token")}
        validate(dict(op="configure", board="local", adb="bound", **cfg))
        upcoming = policy["next"]
        check(upcoming in ("", "clock", "due") or re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", upcoming))
        cfg["next"] = upcoming
        for field in ("attempt", "lastSuccess"):
            if field in policy:
                cfg[field] = number(policy[field])
        cfg["result"] = (
            policy.get("result")
            if policy.get("result") in ("saved", "failed", "unchanged", "cleanup_pending")
            else ""
        )
        return dict(
            rows=[row(r) for r in reply["rows"]],
            restore=job,
            free=number(reply["free"]),
            more=reply["more"],
            groups=[k for k in GROUPS if k in reply["groups"]],
            invalid=[k for k in GROUPS if k in reply["invalid"]],
            schedule=cfg,
        )
    if op in ("create", "protect"):
        item = row(reply)
        check(item["kind"] != "damaged")
        if op == "protect":
            check(item["id"] == payload["id"] and item["protected"] == payload["value"])
        return item
    if op == "verify":
        check(reply["id"] == payload["id"] and 0 < len(reply["items"]) <= 128)
        check(all(valid_item(i["key"]) for i in reply["items"]))
        return dict(items=[dict(key=i["key"], size=number(i["size"])) for i in reply["items"]])
    if op == "preview":
        check(
            valid_item(reply["key"])
            and HEX.fullmatch(reply["token"])
            and type(reply["same"]) is bool
            and type(reply["replace"]) is bool
            and len(reply["trust"]) <= 16
        )
        check(
            all(
                re.fullmatch("[A-Za-z0-9_-]{1,64}", t["id"]) and HEX.fullmatch(t["fingerprint"])
                for t in reply["trust"]
            )
        )
        trust = []
        for t in reply["trust"]:
            check(type(t["enabled"]) is bool and type(t["allow_new"]) is bool)
            for field in ("apps", "systems"):
                check(
                    isinstance(t[field], list)
                    and len(t[field]) <= 64
                    and all(re.fullmatch("[A-Za-z_][A-Za-z0-9_]{0,99}", v) for v in t[field])
                )
            trust.append({k: t[k] for k in ("id", "fingerprint", "enabled", "allow_new", "apps", "systems")})
        return dict(
            key=reply["key"], token=reply["token"], same=reply["same"], replace=reply["replace"], trust=trust
        )
    check(
        reply["status"]
        == {"configure": "saved", "delete": "deleted", "cancel": "cancelled", "queue": "queued"}[op]
    )
    return {"status": reply["status"]}


def request(board, p):
    command = validate(p)
    with board.exclusive(p["board"], allow_lease=True):
        target = board.target("adb")
        require(
            target == board.cfg["adb"] == p["adb"] and board.cfg["board"] == p["board"],
            "TARGET_CHANGED",
            "绑定的键盘已更换，请重新打开备份历史。",
        )
        try:
            return public(command, exchange(board.tools["adb"], target, command))
        except (AttributeError, KeyError, TypeError, ValueError, OSError, RecursionError) as exc:
            raise Fault("UNKNOWN", MESSAGES["UNKNOWN"]) from exc
