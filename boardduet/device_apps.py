"""Installed apps on the USB host. No project, SSH connection or agent grant."""
import re
import secrets
import threading
import time

from boardduet import deployment, official_apps
from boardduet.core import Fault, require
from boardduet.program_memory import identity


class DeviceApps:
    """One short-lived device review per signed-in tab; changes under the device gate."""

    def __init__(self, board):
        self.board = board
        self.reviews = {}
        self.catalog_gate = threading.Lock()

    def inventory(self, target):
        tool = self.board.tools["adb"]
        try:
            data = deployment.exchange(tool, target, dict(action="inventory"))
            return dict(data, legacy=False)
        except Fault as exc:
            if exc.code != "BAD_SELECTION":
                raise
        # Older package managers expose less metadata. Never present a
        # staged package or rollback slot as an installed application.
        data = deployment.exchange(tool, target, dict(action="list"))
        rows = [r for r in data["items"] if r["pick"] == "launch:"+r["app"] and r["app"] != "menu"]
        return dict(items=rows, skipped=0 if data.get("installed_complete") else data["skipped"], legacy=True)

    def official(self, p, owner, preparing):
        # Downloads may take minutes. Never hold the workstation gate during
        # network I/O. Recheck the original physical binding before publishing.
        board = self.board
        command = dict(action="official-list")
        if preparing:
            require(all(isinstance(p[k], str) for k in ("app", "version", "sha256", "publisher"))
                    and deployment.HEX.fullmatch(p["sha256"]) and deployment.HEX.fullmatch(p["publisher"])
                    and deployment.VERSION.fullmatch(p["version"]) and not p["version"].endswith("-dev")
                    and re.fullmatch("[A-Za-z_][A-Za-z_0-9]{0,99}", p["app"]) and p["app"] != "menu",
                    "BAD_SELECTION", "请重新选择官方应用")
            command = dict(action="official-prepare", pick="install:"+p["sha256"])
        require(self.catalog_gate.acquire(blocking=False), "DEVICE_BUSY", "请等待当前目录操作结束")
        try:
            with board.exclusive(p["board"], allow_lease=True):
                target = board.target("adb")
                require(target == p["adb"] == board.cfg["adb"] and p["board"] == board.cfg["board"],
                        "TARGET_CHANGED", "请重新选择实机")
                binding = board.programs.binding()
                self.reviews.pop(owner, None)
            result = deployment.exchange(board.tools["adb"], target, command)
            with board.exclusive(p["board"], allow_lease=True):
                require(binding == board.programs.binding() and board.target("adb") == target == board.cfg["adb"]
                        and p["board"] == board.cfg["board"], "TARGET_CHANGED", "请重新选择实机")
                if not preparing:
                    return result
                require(result["source"] == "official" and result["pick"] == command["pick"]
                        and all(result[k] == p[k] for k in ("app", "version", "publisher", "sha256"))
                        and "unofficial" not in result["risks"], "PLAN_CHANGED", "官方目录已变化，请刷新")
                key = self.remember(owner, result)
                return dict(request_id=key, **{k: result[k] for k in ("name", "version", "current", "risks",
                            "backup_only", "backup_current", "install_runtime") if k in result})
        finally:
            self.catalog_gate.release()

    def remember(self, owner, plan):
        now = time.monotonic()
        self.reviews = {k: v for k, v in self.reviews.items() if v["until"] > now}
        self.reviews.pop(owner, None)
        require(len(self.reviews) < 32, "DEVICE_BUSY", "等待核对的操作过多，请稍后再试")
        key = secrets.token_hex(16)
        self.reviews[owner] = dict(key=key, plan=plan, binding=self.board.programs.binding(), until=now+300)
        return key

    def request(self, action, p, login, session):
        restore = action in ("ui.device.restore.review", "ui.device.restore")
        preparing = action.endswith(".review")
        official = action in official_apps.ACTIONS
        kind = "install" if official else "restore" if restore else "uninstall"
        extra = {**official_apps.ACTIONS, "ui.device.apps": set(), "ui.device.review": {"app", "version", "source", "system"},
                 "ui.device.restore.review": {"app", "version", "original"},
                 "ui.device.restore": {"request_id", "accept"},
                 "ui.device.uninstall": {"request_id", "accept"}}[action]
        require(isinstance(p, dict) and set(p) == {"board", "adb"} | extra
                and isinstance(session, str) and re.fullmatch(r"[\w-]{1,64}", session),
                "BAD_INPUT", "请核对本机应用操作")
        board = self.board
        owner = "本机应用/" + identity(login, session)
        if official and (preparing or action == "ui.device.official"):
            return self.official(p, owner, preparing)
        if not preparing and action != "ui.device.apps":
            key = p["request_id"]
            require(isinstance(key, str) and re.fullmatch("[0-9a-f]{32}", key), "BAD_INPUT", "请先核对本次操作")
            # A repeated request only reads its receipt, including during a
            # write. The original review is consumed under the device gate.
            previous = board.journal.operation(key, True)
            if previous:
                require(previous.get("owner") == owner and previous["kind"] == "deployment"
                        and previous["plan"]["pick"].startswith(kind+":")
                        and previous["target"] == p["adb"] == board.cfg["adb"]
                        and previous["board"] == p["board"] == board.cfg["board"],
                        "STALE_REQUEST", "申请已失效")
                return deployment.public(previous)
        with board.exclusive(p["board"], allow_lease=preparing or action == "ui.device.apps"):
            require(p["board"] == board.cfg["board"] and p["adb"] and p["adb"] == board.cfg["adb"],
                    "TARGET_CHANGED", "设备绑定已改变，请重新读取实机应用")
            if action == "ui.device.apps":
                return self.inventory(board.target("adb"))
            now = time.monotonic()
            self.reviews = {k: v for k, v in self.reviews.items() if v["until"] > now}
            if preparing:
                app = p["app"]
                require(isinstance(app, str) and re.fullmatch("[A-Za-z_][A-Za-z_0-9]{0,99}", app)
                        and app != "menu" and (restore or type(p["system"]) is bool), "BAD_SELECTION", "请选择已安装的应用")
                self.reviews.pop(owner, None)
                target = board.target("adb")
                plan = deployment.exchange(board.tools["adb"], target, dict(action="plan", pick=kind+":"+app))
                if restore:
                    require(plan["current"] == p["version"] and p["original"] ==
                            dict(version=plan["version"], source=plan["source"]),
                            "PLAN_CHANGED", "实机版本或正式版备份已改变，请重新核对")
                else:
                    require(plan["version"] == p["version"] and plan["source"] == p["source"]
                            and ("remove_system" in plan["risks"]) == p["system"],
                            "PLAN_CHANGED", "应用来源或版本已变化，请刷新后再试")
                key = self.remember(owner, plan)
                return dict(request_id=key, name=plan["name"], version=plan["version"], risks=plan["risks"])

            review = self.reviews.get(owner)
            require(review and review["key"] == key and review["binding"] == board.programs.binding()
                    and review["plan"]["pick"].startswith(kind+":"),
                    "STALE_REQUEST", "本次确认已过期，请重新核对")
            plan = review["plan"]
            require(p["accept"] == plan["risks"], "CONFIRM_REQUIRED", "请确认本次操作的影响")
            target = board.target("adb")
            self.reviews.pop(owner)
            # Deployment.start rechecks the binding. The package manager
            # recomputes the exact plan token under its lock before removal.
            row = dict(kind="deployment", job_id=secrets.token_hex(16), request_id=key, owner=owner,
                       board=p["board"], target=target, plan=plan, started=time.time(), expires=time.time()+300,
                       project="", project_id="", preview=None, official=official)
            job = deployment.Deployment(board, row)
            try:
                job.start()
            except Fault as exc:
                job.stop("failed", code=exc.code)
                raise
            return deployment.public(job.row)
