"""Limited, local USB maintenance. No manager session, developer grants or RPC forwarding."""

import contextlib
import hashlib
import json
import re
import secrets
import threading
import time

from boardduet import (
    backups,
    deployment,
    simple_files as files,
    simple_relay as relay,
    simple_transport as usb,
    simple_system as system,
)
from boardduet.core import Fault, require

ID = re.compile(r"[A-Za-z_][A-Za-z_0-9]{0,99}")
SOURCE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
HEX = deployment.HEX
PROJECT = re.compile(r"(?:https://github\.com/)?([A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100})/?")
FIELDS = {
    "detect": set(),
    "presence": set(),
    "syncClock": set(),
    "apps": set(),
    "sources": set(),
    "catalog": {"source"},
    "subscribe": {"project"},
    "install": {"app", "version", "source", "publisher", "sha256"},
    "localApp": set(),
    "remove": {"app", "version", "source"},
    "restoreApp": {"app", "version", "source"},
    "confirm": {"review"},
    "confirmUsbErase": {"review"},
    "cancel": {"review"},
    "history": {"request"},
    "export": {"id"},
    "import": set(),
    "systemBackup": set(),
    "systemRestore": set(),
    "archivePrevious": set(),
    "releaseSpace": set(),
    "localFirmware": set(),
    "check": set(),
    "download": {"token"},
    "installFirmware": {"token", "version"},
    "status": set(),
    "restart": set(),
}


def plan_view(plan):
    return {
        k: plan[k]
        for k in (
            "app",
            "name",
            "version",
            "current",
            "source",
            "publisher",
            "sha256",
            "risks",
            "install_runtime",
            "backup_only",
            "backup_current",
            "original",
        )
        if k in plan
    }


class Session:
    def __init__(self, server):
        self.server = server
        self.board = server.backend
        self.connected = None
        self.network = {}
        self.relay_source = False
        self.review = None
        self.last = time.monotonic()
        self.gate = threading.Lock()
        self.progress = ""

    def update(self, text):
        self.progress = text

    def probe(self):
        found = usb.detect(self.board)
        if found != self.connected:
            self.connected = None
            self.review = None
            raise Fault("TARGET_CHANGED", usb.ERRORS["TARGET_CHANGED"])
        return found

    def call(self, op, params=None):
        d = self.connected
        return usb.exchange(self.board.tools["adb"], d["adb"], op, d["device"], params)

    def deploy(self, **req):
        return deployment.exchange(self.board.tools["adb"], self.connected["adb"], req)

    def prepare(self, kind, details, callback, cancel=None):
        key = secrets.token_hex(16)
        self.review = (key, time.monotonic() + 600, self.connected.copy(), callback, cancel, kind)
        return dict(review=key, kind=kind, details=details)

    def connect(self):
        self.review = None
        self.connected = None
        d = usb.detect(self.board)
        self.connected = d
        self.relay_source = False
        raw = self.call("network")
        self.network = {k: raw[k] for k in ("route", "wlan", "hub_unstable") if type(raw.get(k)) is bool}
        if type(raw.get("epoch")) is int:
            self.network["clock_missing"] = raw["epoch"] < 1704067200
        return dict(
            network=self.network, **{k: d[k] for k in ("layout", "version", "apps", "ota", "backups")}
        )

    def request(self, op, p):
        require(
            type(op) is str and op in FIELDS and type(p) is dict and set(p) == FIELDS[op],
            "BAD_INPUT",
            "不支持此操作。",
        )
        require(self.gate.acquire(False), "DEVICE_BUSY", "请等待当前操作完成。")
        self.progress = "正在核对键盘…"
        try:
            with self.board.exclusive():
                if op == "detect":
                    return self.connect()
                if op == "presence":
                    # Cheap USB-only probe. Never switch a connected session to another board.
                    rows = self.board.enumerate("adb")
                    return {
                        "online": len(rows) == 1
                        and rows[0]["state"] == "device"
                        and (not self.connected or rows[0]["id"] == self.connected["adb"])
                    }
                require(self.connected, "NO_DEVICE", "请先连接键盘。")
                d = self.probe()
                if op in ("cancel", "confirm", "confirmUsbErase"):
                    pending = self.review
                    require(
                        pending
                        and pending[0] == p["review"]
                        and time.monotonic() < pending[1]
                        and pending[2] == d,
                        "STALE_REQUEST",
                        "操作已过期或已提交，请重新读取键盘。",
                    )
                    self.review = None
                    if op == "cancel":
                        if pending[4]:
                            pending[4]()
                        return {}
                    # A stale page offering the old, data-preserving operation cannot consent to a reset.
                    require(
                        (op == "confirmUsbErase") == (pending[5] == "upgrade"),
                        "STALE_REQUEST",
                        "请刷新页面，重新确认操作和数据清空提示。",
                    )
                    self.progress = "正在执行，请保持键盘连接…"
                    try:
                        return pending[3]()
                    except Fault as exc:
                        if exc.code == "RESULT_UNKNOWN" and pending[5] in ("upgrade", "systemRestore"):
                            # The pre-flash layout and version are no longer evidence of current state.
                            self.connected = None
                        raise
                if op not in ("status", "apps", "history"):
                    self.review = None
                if op == "apps":
                    return self.server.device_apps.inventory(d["adb"])
                if op in ("sources", "catalog", "subscribe", "install", "localApp", "remove", "restoreApp"):
                    return self.app(op, p, d)
                if op == "history":
                    require(isinstance(p["request"], dict), "BAD_INPUT", "请检查备份操作。")
                    payload = backups.validate(dict(p["request"], board="usb", adb=d["adb"]))
                    return backups.public(
                        payload, backups.exchange(self.board.tools["adb"], d["adb"], payload)
                    )
                if op in ("export", "import"):
                    return self.config(op, p, d)
                if op == "syncClock":
                    require(
                        self.network.get("clock_missing") and 1704067200 <= time.time() < 4102444800,
                        "CHANGED",
                        "请重新核对电脑和键盘时间。",
                    )
                    return self.prepare(
                        op,
                        dict(time=time.strftime("%Y-%m-%d %H:%M:%S %Z")),
                        lambda: self.call("syncClock", {"epoch": int(time.time())}),
                    )
                if op == "restart":
                    return self.prepare(op, {}, lambda: system.restart(self))
                return system.request(self, op, p, d)
        finally:
            self.last = time.monotonic()
            self.progress = ""
            self.gate.release()

    def app(self, op, p, d):
        if op == "sources":
            return self.call("catalog", {"source": ""})
        if op == "catalog":
            require(
                type(p["source"]) is str and SOURCE.fullmatch(p["source"]), "BAD_INPUT", "请选择软件源。"
            )
            self.progress = "键盘正在获取并验证应用目录…"
            self.relay_source = False
            official = p["source"] == "official"
            if not official or (self.network.get("route", True) and not self.network.get("clock_missing")):
                try:
                    return self.call("catalog", p)
                except Fault as exc:
                    if not official or exc.code not in ("CATALOG_NETWORK", "PROXY", "TIMEOUT", "NETWORK"):
                        raise
            result = relay.catalog(self)
            self.relay_source = True
            return result
        if op == "subscribe":
            project = PROJECT.fullmatch(p["project"].strip())
            require(
                project and project[1].split("/")[1] not in (".", ".."),
                "BAD_INPUT",
                "请输入 GitHub 用户名/仓库名。",
            )
            data = self.call("inspect", {"project": project[1]})
            require(
                SOURCE.fullmatch(data["id"])
                and data["id"] != "official"
                and HEX.fullmatch(data["fingerprint"]),
                "BAD_CATALOG",
                "无法核对发布者。",
            )
            return self.prepare(
                op,
                data,
                lambda: self.call(
                    "subscribe", dict(project=project[1], source=data["id"], publisher=data["fingerprint"])
                ),
            )
        if op != "localApp":
            require(
                ID.fullmatch(p["app"])
                and p["app"] != "menu"
                and deployment.VERSION.fullmatch(p["version"])
                and SOURCE.fullmatch(p["source"]),
                "BAD_INPUT",
                "请选择有效的应用。",
            )
        if op == "install":
            require(
                HEX.fullmatch(p["sha256"])
                and HEX.fullmatch(p["publisher"])
                and not p["version"].endswith("-dev"),
                "BAD_INPUT",
                "请重新查询应用版本。",
            )
            plan = self.call("offer", p)
            require(
                plan["id"] == p["app"]
                and all(plan[k] == p[k] for k in ("sha256", "source", "version", "publisher"))
                and HEX.fullmatch(plan["state_token"]),
                "PLAN_CHANGED",
                "目录已变化，请重新检查。",
            )
            details = plan_view(dict(plan, app=plan["id"], current=plan["installed"]))

            cached = self.relay_source and p["source"] == "official"

            def install():
                if cached:
                    relay.download(self, p)
                    self.probe()
                self.progress = "键盘正在验证并安装应用…"
                r = self.call(
                    "apply", dict(p, state_token=plan["state_token"], risks=plan["risks"], cached=cached)
                )
                require(
                    r.get("verified") == ("backed_up" if plan.get("backup_only") else "installed")
                    and r["sha256"] == p["sha256"],
                    "RESULT_UNKNOWN",
                    usb.ERRORS["RESULT_UNKNOWN"],
                )
                return {"verified": r["verified"]}

            return self.prepare(op, details, install)
        discard = None
        if op == "localApp":
            path = files.choose("app")
            self.probe()
            n = path.stat().st_size
            require(0 < n <= 64 << 20, "BAD_SIZE", "请选择不超过 64 MiB 的 .pgsapp 包。")
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            self.progress = "正在传输并核对本地安装包…"
            row = dict(
                direction="push",
                path="/tmp/boardduet/" + sha + ".pgsapp",
                limit=n,
                size=n,
                sha256=sha,
                target=d["adb"],
            )
            try:
                self.board.file_runner(self.board.tools["adb"], row, path, threading.Event())

                def discard():
                    self.call("discard", {"sha256": sha})
            except Fault as exc:
                if exc.code != "DESTINATION_EXISTS":
                    raise
            pick = "install:" + sha
        else:
            pick = ("uninstall:" if op == "remove" else "restore:") + p["app"]
        try:
            plan = self.deploy(action="plan", pick=pick)
        except Exception:
            if discard:
                with contextlib.suppress(Fault, OSError):
                    discard()
            raise
        if op != "localApp":
            require(
                plan["app"] == p["app"]
                and plan["current"] == p["version"]
                and (op != "remove" or plan["source"] == p["source"]),
                "PLAN_CHANGED",
                usb.ERRORS["PLAN_CHANGED"],
            )

        def apply():
            args = dict(action="apply", pick=pick, token=plan["token"], accept=plan["risks"])
            if op == "localApp":
                args["consume"] = True
            r = self.deploy(**args)
            expected = {
                "remove": "removed",
                "restoreApp": "restored",
                "localApp": "backed_up" if plan.get("backup_only") else "installed",
            }
            require(
                r.get("verified") == expected[op] and r.get("token") == plan["token"],
                "RESULT_UNKNOWN",
                usb.ERRORS["RESULT_UNKNOWN"],
            )
            return {"verified": r["verified"]}

        return self.prepare(op, plan_view(plan), apply, discard)

    def config(self, op, p, d):
        if op == "export":
            legacy = not d["backups"] and p["id"] == "preferences"
            require(legacy or backups.ID.fullmatch(p["id"]), "BAD_INPUT", "请选择备份。")
            path = files.choose("config", True)
            self.probe()
            data = json.dumps(
                self.call("legacy.export" if legacy else "export", p), separators=(",", ":")
            ).encode()
            files.save_file(
                self.board.state,
                path,
                "config",
                d["device"],
                (data[i : i + files.CHUNK] for i in range(0, len(data), files.CHUNK)),
            )
            return {"verified": "exported"}
        path = files.choose("config")
        self.probe()
        payload = json.loads(
            b"".join(files.load_file(self.board.state, path, "config", d["device"], 32 << 20))
        )
        if payload.get("format") == "preferences-1":
            preview = self.call("legacy.preview", payload)
            key = preview.pop("token", "")
            return self.prepare(op, preview, lambda: self.call("legacy.import", dict(payload, token=key)))
        require(d["backups"], "UNSUPPORTED", "请先升级系统，再导入机内备份。")
        preview = self.call("preview", payload)
        return self.prepare(op, preview, lambda: self.call("import", payload))


class Simple:
    def __init__(self, server):
        self.server = server
        self.sessions = {}
        self.lock = threading.Lock()

    def dispatch(self, body):
        require(
            type(body) is dict
            and set(body) == {"op", "params", "session"}
            and type(body["session"]) is str
            and type(body["op"]) is str,
            "BAD_INPUT",
            "请求无效。",
        )
        token, op = body["session"], body["op"]
        with self.lock:
            now = time.monotonic()
            self.sessions = {
                k: v for k, v in self.sessions.items() if v.gate.locked() or v.last + 3600 > now
            }
            if op == "open":
                require(
                    not token and body["params"] == {} and len(self.sessions) < 32,
                    "DEVICE_BUSY",
                    "请关闭多余页面后重试。",
                )
                key = secrets.token_urlsafe(32)
                self.sessions[key] = Session(self.server)
                return {"session": key}
            s = self.sessions.get(token)
            require(s, "EXPIRED", "简易模式已过期，请刷新页面。")
            if op == "progress":
                return {"message": s.progress}
            if op == "close" and not s.gate.locked():
                self.sessions.pop(token)
                return {}
        return s.request(op, body["params"])
