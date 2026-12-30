"""Local execution authority. No browser or remote client opens a hardware handle."""
import contextlib
import json
import math
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path

from boardduet import access, adb_files, serial_port
from boardduet.adb_console import AdbConsole
from boardduet.core import (
    DEFAULT_PARTITIONS,
    ESCREEN_191,
    ROCKUSB_PARTS,
    ROOT,
    Fault,
    atomic_json,
    check_escreen_layout,
    commands,
    decode,
    digest,
    executable,
    invoke,
    ordered,
    parse_devices,
    parse_getvar,
    require,
    rock_devices,
    tool_paths,
    windows_adb_cache,
)
from boardduet.events import Journal
from boardduet.firmware import local_folders
from boardduet.loader import LoaderBinding
from boardduet.notices import Notices
from boardduet.programs import BINDING, ProgramGrants
from boardduet.storage import Storage, partition_layout


def defaults():
    return dict(platform_tools="", rockchip_tools="", board="escreen-191", port="", hwid="",
                baud=1500000, bits=8, parity="N", stop=1, flow="none", newline="CR",
                adb="", fastboot="", rockusb="", source="", agent_propose=False, agent_ask=False, agent_control=False, agent_parts=[],
                agent_minutes=None, expires=0, boot_text="login:", reboot=True, reset=True, abort=True)


def agent_active(cfg):
    expiry = cfg["expires"]
    return cfg["agent_minutes"] == 0 if expiry is None else expiry > time.time()


def validate(cfg):
    term, end = cfg["agent_minutes"], cfg["expires"]
    require((term is None or type(term) is int and term in access.GRANT_TERMS)
            and (end is None and term == 0 or type(end) in (float, int) and math.isfinite(end)),
            "BAD_GRANT", "授权期限无效")
    require(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", cfg["board"]), "BAD_BOARD", "板卡别名仅限字母、数字、- 和 _")
    require(50 <= int(cfg["baud"]) <= 12000000 and cfg["bits"] in (5, 6, 7, 8) and
            cfg["parity"] in ("N", "O", "E", "M", "S") and cfg["stop"] in (1, 1.5, 2) and
            cfg["flow"] in ("none", "rtscts", "xonxoff") and cfg["newline"] in ("CR", "LF", "CRLF"),
            "BAD_PORT", "串口参数无效")
    require(isinstance(cfg["agent_parts"], list) and all(isinstance(k, str) and k in DEFAULT_PARTITIONS
                                                       for k in cfg["agent_parts"]),
            "BAD_PARTS", "仅 boot 和 rootfs 可自动授权，其他操作须在接板端确认")
    require(isinstance(cfg["agent_propose"], bool) and isinstance(cfg["agent_control"], bool)
            and isinstance(cfg["agent_ask"], bool) and not (cfg["agent_ask"] and cfg["agent_propose"])
            and not ((cfg["agent_propose"] or cfg["agent_ask"]) and (cfg["agent_control"] or cfg["agent_parts"])),
            "BAD_GRANT", "每次询问、仅提交方案与直接控制或自动烧录不可同时启用")
    for key in ("adb", "fastboot", "rockusb", "port", "source", "boot_text", "platform_tools", "rockchip_tools"):
        require(isinstance(cfg[key], str) and len(cfg[key]) <= 2048, "BAD_CONFIG", key)


def timeout_for(p):
    timeout = float(p.get("timeout", 15))
    require(0 < timeout <= 3600, "BAD_TIMEOUT", "超时范围为 0–3600 秒（不含 0）")
    return timeout


class Backend:
    def __init__(self, state, runner=invoke, *, file_runner=adb_files.exchange):
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.state = state
        self.file = state / "board.json"
        self.cfg = defaults()
        if self.file.exists():
            saved = json.loads(self.file.read_text(encoding="utf-8"))
            self.cfg.update((k, v) for k, v in saved.items() if k in self.cfg)
        # Enforce the same partition allowlist on disk as on API input.
        if isinstance(self.cfg["agent_parts"], list):
            self.cfg["agent_parts"] = [k for k in self.cfg["agent_parts"] if k in DEFAULT_PARTITIONS]
        validate(self.cfg)
        self.tools = self.resolve_tools(self.cfg)
        self.run = runner
        self.file_runner = file_runner
        self.console = None
        self.journal = Journal(state)
        self.notices = Notices()
        self.storage = Storage(state)
        self.term = serial_port.Terminal(self.journal)
        self.gate = threading.RLock()
        self.mirror_lock = threading.Lock()
        self.stopping = False
        self.active = None
        self.pending = {}
        self.programs = ProgramGrants(self)
        self.loader = LoaderBinding(self)
        self.expired_grant = 0
        self.snapshots = state / "snapshots"
        self.snapshots.mkdir(mode=0o700, exist_ok=True)
        # Plans only live in memory. Never resume a snapshot after a crash.
        for path in self.snapshots.iterdir():
            if re.fullmatch(r"[a-f0-9]{32}|relay-[a-z0-9_]{8}", path.name) and path.is_dir():
                shutil.rmtree(path)
        self.downloading = threading.Lock()
        self.devices = {}
        self.cancel = threading.Event()
        self.journal.add("system", "本机服务已启动 · " + self.cfg["board"])

    def resolve_tools(self, cfg):
        tools = tool_paths(cfg["platform_tools"], rockchip_tools=cfg["rockchip_tools"])
        if (sys.platform == "win32" and getattr(sys, "frozen", False) and not cfg["platform_tools"]
                and tools["adb"] == ROOT / "tools/windows/adb.exe"):
            tools["adb"] = windows_adb_cache(tools["adb"].parent, self.state)
        return tools

    def workspace(self):
        # Only public device information. Never expose workstation paths or admin settings.
        cfg = self.cfg
        return {k: cfg[k] for k in ("board", "port", "baud", "bits", "parity", "stop", "newline",
                                     "adb", "fastboot", "rockusb", "boot_text", "reset", "reboot")}

    def can_stage(self):
        cfg = self.cfg
        return agent_active(cfg) and bool(cfg["agent_ask"] or cfg["agent_propose"] or cfg["agent_control"] or cfg["agent_parts"])

    def pending_reviews(self):
        now = time.time()
        return [v for v in list(self.pending.values()) if v["expires"] > now and v.get("requested_id")]

    def status(self, remote=False):
        cfg = self.cfg
        granted = agent_active(cfg)
        return {"profile": ESCREEN_191, "board": cfg["board"], "workspace": self.workspace(), "serial": self.term.state(), "active": self.active,
                "devices": self.devices, "jobs": self.journal.recent(),
                "control": granted and cfg["agent_control"], "agent_propose": granted and cfg["agent_propose"],
                "agent_ask": granted and cfg["agent_ask"],
                "agent_parts": cfg["agent_parts"] if granted else [],
                "approvals": [] if remote else self.journal.approvals(),
                "pending": [] if remote else self.pending_reviews(),
                "tools": {k: executable(p) for k, p in self.tools.items()},
                "tool_paths": {} if remote else {k: str(p) for k, p in self.tools.items()},
                "system": sys.platform,
                "source_configured": bool(cfg["source"]), "baud": cfg["baud"]}

    @contextlib.contextmanager
    def exclusive(self, board=None, allow_lease=False):
        if not self.gate.acquire(blocking=False):
            raise Fault("DEVICE_BUSY", "设备正在执行其他操作", True)
        try:
            require(not self.stopping, "STOPPING", "本机服务正在退出")
            require(not self.loader.worker or self.loader.worker is threading.current_thread(),
                    "DEVICE_BUSY", "正在检测下载设备，请等待屏幕恢复")
            require(not self.programs.worker, "DEVICE_BUSY", "正在传输数据或执行应用操作")
            require(not self.active, "DEVICE_BUSY", "烧录期间只可观察输出")
            if board:
                require(board == self.cfg["board"], "WRONG_BOARD", "板卡绑定已改变")
            if not allow_lease:
                require(not self.term.state()["owner"], "DEVICE_BUSY", "请先释放串口输入权")
            yield
        finally:
            self.gate.release()

    def configure(self, p):
        with self.exclusive(allow_lease=True):
            new = dict(self.cfg)
            if "agent_mode" in p:
                mode = p["agent_mode"]
                require(mode in ("ask", "full", "read") and set(p) <= {"board", "agent_mode", "minutes"}
                        and type(p.get("minutes")) is int and (mode != "read" or p["minutes"] == 0),
                        "BAD_GRANT", "请选择授权模式和有效期")
                require(p.get("board", new["board"]) == new["board"], "WRONG_BOARD", "设备已改变")
                new.update(agent_control=mode == "full", agent_propose=False, agent_ask=mode == "ask",
                           agent_parts=sorted(DEFAULT_PARTITIONS) if mode == "full" else [])
            elif any(k in p for k in ("agent_control", "agent_propose", "agent_parts")):
                # Custom permissions replace the entire previous policy.
                require("minutes" in p or not any(p.get(k) for k in ("agent_control", "agent_propose", "agent_parts")),
                        "BAD_GRANT", "请选择授权时长")
                new.update(agent_ask=False, agent_control=False, agent_propose=False, agent_parts=[])
            for key in ("board", "port", "baud", "bits", "parity", "stop", "flow", "newline",
                        "adb", "fastboot", "rockusb", "source", "platform_tools", "rockchip_tools",
                        "agent_propose", "agent_control", "agent_parts",
                        "boot_text", "reboot", "reset", "abort"):
                if key in p:
                    new[key] = p[key]
            if "minutes" in p:
                minutes = access.grant_minutes(p["minutes"])
                # A bare zero must not turn an expired grant into permanent access.
                require(any(k in p for k in ("agent_mode", "agent_propose", "agent_control", "agent_parts")),
                        "BAD_GRANT", "请选择授权模式")
                new["agent_minutes"] = minutes
                new["expires"] = time.time() + minutes * 60 if minutes else None
            if not any(new[k] for k in ("agent_control", "agent_propose", "agent_ask", "agent_parts")):
                new.update(agent_minutes=None, expires=0)
            validate(new)
            if new["port"] and (new["port"] != self.cfg["port"] or not new["hwid"] or p.get("rebind")):
                match = next((item for item in serial_port.ports() if item["port"] == new["port"]), None)
                require(match, "PORT_CHANGED", "串口不在当前设备列表中")
                new["hwid"] = match["hwid"]
            if not new["port"]:
                new["hwid"] = ""
            rebound = any(new[k] != self.cfg[k] for k in BINDING)
            if rebound:
                new.update(agent_minutes=None, expires=0, agent_propose=False, agent_ask=False, agent_control=False, agent_parts=[])
            if any(new[k] != self.cfg[k] for k in ("port", "hwid", "baud", "bits", "parity", "stop",
                                                     "flow", "newline", "board")):
                require(not self.term.device, "DEVICE_BUSY", "修改绑定或串口参数前请先断开串口")
            tools = self.tools
            if any(new[k] != self.cfg[k] for k in ("platform_tools", "rockchip_tools")):
                tools = self.resolve_tools(new)
                for key, modes, label in (("platform_tools", ("adb", "fastboot"), "adb 和 fastboot"),
                                          ("rockchip_tools", ("rockusb",), "upgrade_tool")):
                    if new[key] and new[key] != self.cfg[key]:
                        require(Path(new[key]).is_absolute() and all(executable(tools[m]) for m in modes),
                                "BAD_TOOLS", f"请选择包含 {label} 的可信工具目录（绝对路径）")
            if rebound:
                # Never let switching back to an old device revive its approvals.
                self.programs.saved.clear()
            atomic_json(self.file, new)
            if rebound:
                self.programs.clear()
            if any(self.cfg[k] != new[k] for k in ("board", "adb", "rockusb", "fastboot", "port", "hwid")):
                self.notices.clear()
            if any(self.cfg[k] != new[k] for k in ("board", "adb", "platform_tools")):
                self.close_console()
                self.devices = {}
            self.tools = tools
            self.cfg = new
            self.prune_plans(clear=True)
            if not new["agent_control"] or not agent_active(new):
                self.release_remote()
            self.journal.add("system", "本机已更新板卡配置与授权 · " + new["board"])
            return new

    def clear_access(self):
        """A fresh pairing must never inherit the previous peer's permissions."""
        with self.gate:
            new = dict(self.cfg, agent_minutes=None, expires=0, agent_parts=[], agent_control=False, agent_propose=False, agent_ask=False)
            atomic_json(self.file, new)
            self.cfg = new
            for plan in list(self.pending.values()):
                if plan["remote"]:
                    self.drop_plan(plan, "invalidated")
            self.notices.clear()
            self.release_remote()

    def close_console(self, prefix=""):
        with self.gate:
            if self.console and self.console.owner.startswith(prefix):
                self.console.close()
                self.console = None

    def prune_console(self):
        # The HTTP accept loop must not wait for a long-running device operation.
        if not self.console or not self.gate.acquire(blocking=False):
            return
        try:
            shell = self.console
            if shell and (shell.closed.is_set() or time.monotonic() >= shell.deadline or
                          (shell.owner.startswith("Agent/") and not agent_active(self.cfg))):
                self.close_console()
        finally:
            self.gate.release()

    def console_io(self, action, p, owner, remote):
        # Never hold the board lock during a long poll or a blocked pipe write.
        with self.gate:
            self.prune_console()
            require(not remote or (self.cfg["agent_control"] and agent_active(self.cfg)),
                    "DENIED", "ADB Shell 需要交互授权")
            require(p["board"] == self.cfg["board"], "WRONG_BOARD", "板卡绑定已改变")
            if action == "adb.console.open":
                with self.exclusive(p["board"]):
                    require(not self.console, "DEVICE_BUSY", "另一个窗口正在使用 ADB Shell")
                    require(p.get("target") == self.cfg["adb"], "TARGET_MISMATCH", "ADB 绑定已改变，请刷新")
                    self.console = AdbConsole(self.tools["adb"], self.target("adb"), owner)
                    return {"token": self.console.token}
            shell = self.console
            require(shell and shell.owner == owner and p.get("token") == shell.token,
                    "SHELL_CLOSED", "ADB Shell 已结束，请重新连接")
            if action == "adb.console.close":
                self.close_console()
                return {}
            if action == "adb.console.write":
                with self.exclusive(p["board"]):
                    shell.send(p["text"])
                    return {}
            require(action == "adb.console.read", "BAD_ACTION", "未知终端操作")
            shell.deadline = time.monotonic() + 30
        return shell.read()

    def release_remote(self):
        for review in self.programs.commands.values():
            if review.grant is None:
                review.allowed = False
                review.event.set()
        self.close_console("Agent/")
        owner = self.term.state()["owner"]
        if owner.startswith("Agent/"):
            self.term.release(owner)
        self.storage.forget_remote()

    def enumerate(self, mode, *, strict_empty=False):
        args = {"fastboot": ["devices"], "rockusb": ["ld"], "adb": ["devices", "-l"]}[mode]
        try:
            out = self.run([str(self.tools[mode]), *args], gbk=mode == "rockusb" and sys.platform == "win32", timeout=8)
        except Fault as exc:
            if exc.code != "TOOL_FAILED" or not self.usb_denied(str(exc)):
                raise
            raise Fault("USB_PERMISSION", "USB 访问被拒绝，请检查设备权限和 udev 规则") from exc
        if self.usb_denied(out):
            raise Fault("USB_PERMISSION", "USB 访问被拒绝，请检查 Linux udev 规则和当前用户的设备权限，重新插拔后再试")
        if mode == "rockusb":
            rows = rock_devices(out)
            if strict_empty and not rows:
                require(re.search(r"connected\s*\(\s*0\s*\)", out, re.I),
                        "DETECTION_FAILED", "无法确认下载设备数量，请检查 Rockchip 工具和驱动。")
            return rows
        return parse_devices(out, mode == "fastboot")

    @staticmethod
    def usb_denied(text):
        return sys.platform == "linux" and re.search(r"no permissions|permission denied|LIBUSB_ERROR_ACCESS", text, re.I)

    def identify(self, result, probe=True):
        """Keep detected identity separate from the alias and flash layout."""
        result.pop("identity", None)
        target = self.cfg["adb"]
        matches = [d for d in result.get("adb", []) if d["id"] == target]
        if not target or len(matches) != 1 or matches[0]["state"] != "device":
            return
        if not probe:
            cached = self.devices.get("identity")
            if cached and cached["adb"] == target:
                result["identity"] = cached
            return
        # Query only the explicitly bound device. A missing DT on another
        # platform or a failed model query must not block ADB or preview.
        try:
            raw = self.run([str(self.tools["adb"]), "-s", target, "shell", "cat",
                            "/proc/device-tree/model"], timeout=2)
            model = raw.strip("\x00\r\n ")
        except (Fault, OSError):
            model = ""
        if not model or len(model) > 80 or not model.isprintable():
            model = matches[0].get("model", "")
        if model:
            result["identity"] = {"adb": target, "model": model}

    def discover(self, *, adb_only=False, identify=False):
        result = self.devices.copy() if adb_only else {}
        for mode in (("adb",) if adb_only else ("adb", "fastboot", "rockusb", "serial")):
            result.pop(mode + "_error", None)
            result.pop(mode + "_code", None)
            try:
                result[mode] = serial_port.ports() if mode == "serial" else self.enumerate(mode)
            except (Fault, OSError) as exc:
                result[mode] = []
                result[mode + "_error"] = str(exc)
                result[mode + "_code"] = getattr(exc, "code", "DETECTION_FAILED")
        self.identify(result, identify)
        if not adb_only:
            result["scanned_at"] = time.time()
        self.devices = result
        return result

    def bind_adb(self, p):
        """First-run shortcut: only bind an explicitly confirmed, still-online ADB device."""
        with self.exclusive(p["board"]):
            require(not self.cfg["adb"], "ALREADY_BOUND", "已有 ADB 绑定。更换设备请使用设备设置。")
            target = p.get("target")
            require(isinstance(target, str) and target and p.get("confirm") == target,
                    "CONFIRM_REQUIRED", "请核对并确认设备编号")
            previous = self.devices.get("adb", [])
            rows = self.enumerate("adb")
            matches = [row for row in rows if row["id"] == target]
            require(rows == previous and len(matches) == 1 and matches[0]["state"] == "device",
                    "DEVICES_CHANGED", "检测结果已变化或编号不唯一，请重新检测并核对")
            snapshot = dict(self.devices)
            self.configure({"adb": target})
            self.identify(snapshot)
            self.devices = snapshot
            return {"adb": target}

    def target(self, mode, *, update_adb=False):
        target = self.cfg[mode]
        require(target, "NOT_BOUND", f"请先在本机设置中绑定 {mode} 设备")
        if update_adb and mode == "adb":
            snapshot = self.discover(adb_only=True, identify=True)
            if "adb_error" in snapshot:
                raise Fault(snapshot["adb_code"], snapshot["adb_error"])
            rows = snapshot["adb"]
        else:
            rows = self.enumerate(mode)
        if mode == "rockusb":
            require(rows, "NO_DEVICE", "未发现 Rockusb 设备")
            require(len(rows) == 1 and rows[0]["id"], "TARGET_AMBIGUOUS",
                    "Rockusb 必须仅有一台，且 ld 输出须包含可核对的位置或序列号")
        matched = [r for r in rows if r["id"] == target]
        require(len(matched) == 1, "TARGET_MISMATCH", f"未唯一匹配绑定的 {mode} 设备")
        if mode == "adb":
            require(matched[0]["state"] != "unauthorized", "ADB_UNAUTHORIZED", "请在设备上允许 USB 调试")
            require(matched[0]["state"] == "device", "ADB_OFFLINE", "ADB 设备未就绪")
        return target

    def flash_target(self, mode, parts):
        target = self.target(mode)
        if mode == "fastboot":
            out = self.run([str(self.tools[mode]), "-s", target, "getvar", "all"])
            sizes = parse_getvar(out)
            require(all(sizes.get(k, 0) > 0 for k in parts), "MISSING_PARTITION",
                    "所选分区不存在或未能读取实际分区表")
        return target

    def prepare_images(self, cfg, p, parts, remote):
        mode = p["mode"]
        # Bind the Web selection to the layout actually read at scan time.
        # CLI uploads without a source directory still use their explicit parts.
        if not remote and "parameter_sha256" in p:
            layout = self.storage.partitions(cfg, mode, p.get("build"), p.get("parameter_path"))
            require(layout["parameter"]["sha256"] == p["parameter_sha256"], "LAYOUT_CHANGED",
                    "parameter 已改变，请重新扫描并核对分区")
            require(all(layout.get(k, {}).get("supported") for k in parts), "BAD_PARTS",
                    "所选分区不在当前 parameter 中或当前模式不支持")
            p = dict(p, overrides={**p.get("overrides", {}), "parameter": layout["parameter"]["path"]})
        if mode == "rockusb" and p.get("build") and set(parts) - set(p.get("images", {})):
            # A manifest may contain only boot.img. If it declares a layout, verify it too.
            if "parameter" in self.storage.source(cfg, p["build"]):
                self.storage.partitions(cfg, mode, p["build"])
        images = self.storage.stage(cfg, parts, p, remote)
        if mode == "rockusb":
            for part, item in images.items():
                limit = ESCREEN_191["capacities"].get(part)
                if limit:
                    require(item["size"] <= limit, "IMAGE_TOO_LARGE",
                            f"{part} 镜像超过 {ESCREEN_191['model']} 分区容量 {limit} 字节")
                    item["capacity"] = limit
                if part == "parameter":
                    require(item["size"] <= 256 * 1024, "BAD_PARAMETER", "parameter 文件过大")
                    check_escreen_layout(decode(self.storage.file(item["artifact_id"]).read_bytes()))
        if not remote and "parameter_sha256" in p and "parameter" in images:
            require(images["parameter"]["artifact_id"] == p["parameter_sha256"], "LAYOUT_CHANGED",
                    "暂存时 parameter 已改变，请重新扫描")
        return images

    def remove_snapshot(self, plan):
        if plan.get("sftp"):
            path = self.snapshots / plan["plan_id"]
            try:
                shutil.rmtree(path)
            except FileNotFoundError:
                pass
            except OSError as exc:
                self.journal.add("error", f"快照清理失败：{exc}")

    def drop_plan(self, plan, state):
        request = plan.get("requested_id")
        if request:
            self.journal.close_approval(request, state)
            label = {"rejected": "已拒绝", "withdrawn": "已撤回", "expired": "已过期", "invalidated": "已失效"}
            self.journal.add("plan", f"审批 {request} · {label[state]} · 未执行")
        del self.pending[plan["plan_id"]]
        self.remove_snapshot(plan)

    def prune_plans(self, clear=False):
        if not self.gate.acquire(blocking=clear):
            return
        try:
            self.programs.prune()
            now = time.time()
            expires = self.cfg["expires"]
            if expires and expires <= now and self.expired_grant != expires:
                self.release_remote()
                self.expired_grant = expires
            for plan in list(self.pending.values()):
                if plan["expires"] <= now:
                    self.drop_plan(plan, "expired")
                elif clear or (plan.get("operator", "").startswith("Agent/") and not self.can_stage()):
                    self.drop_plan(plan, "invalidated")
        finally:
            self.gate.release()

    def firmware_plan(self, link, p, session):
        require(isinstance(session, str) and re.fullmatch(r"[\w-]{1,64}", session), "BAD_INPUT", "会话名无效")
        parts = ordered(p["mode"], p["parts"])
        with self.exclusive(p["board"]):
            cfg = self.cfg
            target = self.flash_target(p["mode"], parts)
            require(self.downloading.acquire(False), "DEVICE_BUSY", "正在获取另一份固件快照")
        plan_id = uuid.uuid4().hex
        folder = self.snapshots / plan_id
        try:
            folder.mkdir(mode=0o700)
            # A large SFTP transfer must not block ADB, serial or the SSH worker's teardown.
            images = link.firmware(p, parts, folder)
            with self.exclusive(p["board"]):
                require(self.cfg is cfg and target == self.flash_target(p["mode"], parts),
                        "TARGET_MISMATCH", "下载期间设备或配置已变化，请重新预览")
                return self.save_plan(p, False, parts, target, images, plan_id,
                                      sftp={"host": p["server"][0], "folder": p["folder"]},
                                      operator="本机/" + session)
        except Exception:
            self.remove_snapshot(dict(sftp=True, plan_id=plan_id))
            raise
        finally:
            self.downloading.release()

    def received_snapshot(self, p, owner, peer):
        """Seal station uploads directly into a one-use plan, never the reusable cache."""
        mode = p["mode"]
        parts = ordered(mode, p["parts"])
        target = self.flash_target(mode, parts)
        require(target == p["target"], "TARGET_MISMATCH", "固件传输期间设备已改变")
        uploads = p["uploads"]
        require(isinstance(uploads, dict) and set(uploads) == set(parts) | {"parameter"},
                "BAD_PARTS", "快照与分区不匹配")
        plan_id = uuid.uuid4().hex
        folder = self.snapshots / plan_id
        folder.mkdir(mode=0o700)
        try:
            images = {}
            for key in ["parameter", *(k for k in parts if k != "parameter")]:
                item = self.storage.transfer("artifact.finish", {"upload": uploads[key]}, owner, snapshot=folder / key)
                if key == "parameter":
                    require(item["size"] <= 256 * 1024, "BAD_PARAMETER", "parameter 文件过大")
                    layout = partition_layout(mode, (folder / key).read_bytes())
                    require(all(layout.get(k, {}).get("supported") for k in parts),
                            "BAD_PARTS", "所选分区不在当前分区表中或不支持")
                    if key not in parts:
                        (folder / key).unlink()
                        continue
                limit = ESCREEN_191["capacities"].get(key) if mode == "rockusb" else None
                if limit:
                    require(item["size"] <= limit, "IMAGE_TOO_LARGE", f"{key} 超过 {ESCREEN_191['model']} 分区容量")
                    item["capacity"] = limit
                item["name"] = ROCKUSB_PARTS[key].filename
                images[key] = item
            plan = self.save_plan(p, peer == "shared", parts, target, images, plan_id, operator=owner, sftp=True)
            plan["remote"] = True
            return plan
        except Exception:
            self.remove_snapshot(dict(sftp=True, plan_id=plan_id))
            raise

    def plan(self, p, remote):
        mode = p["mode"]
        parts = ordered(mode, p["parts"])
        target = self.flash_target(mode, parts)
        images = self.prepare_images(self.cfg, p, parts, remote)
        return self.save_plan(p, remote, parts, target, images, uuid.uuid4().hex)

    def save_plan(self, p, remote, parts, target, images, plan_id, **extra):
        mode = p["mode"]
        purpose = p.get("purpose", "")
        require(isinstance(purpose, str) and len(purpose) <= 160 and purpose.isprintable(),
                "BAD_INPUT", "用途请填写不超过 160 个字符的单行文字")
        reboot = bool(p.get("reboot", False)) and parts not in (["erase"], ["update"])
        plan = dict(plan_id=plan_id, board=self.cfg["board"], mode=mode,
                    target=target, parts=parts, images=images, reboot=reboot, purpose=purpose.strip(),
                    abort=True if remote else bool(p.get("abort", True)),
                    build="" if "sftp" in extra else p.get("build", ""), expires=time.time() + 900, remote=remote,
                    profile=ESCREEN_191["model"], risks=sorted(set(parts) - DEFAULT_PARTITIONS), **extra)
        self.prune_plans()
        self.pending[plan["plan_id"]] = plan
        self.journal.add("plan", f"{'Agent' if remote else '本机'} 预览 {mode}: {', '.join(parts)}")
        return plan

    def close_request(self, action, p, owner, local):
        state = "rejected" if action == "flash.reject" else "withdrawn"
        require(local == (state == "rejected"), "DENIED", "仅接板端可拒绝，仅提交者可撤回")
        with self.gate:
            self.prune_plans()
            request = p["request_id"]
            receipt = self.journal.lookup(request, None if local else owner)
            require(receipt and receipt.get("kind") == "approval" and receipt["plan_id"] == p["plan"]
                    and receipt["board"] == p["board"], "NO_REQUEST", "没有匹配的待审批方案")
            if receipt["state"] == state:
                return receipt
            plan = self.pending.get(p["plan"])
            require(receipt["state"] == "pending" and plan and plan.get("requested_id") == request,
                    "STALE_PLAN", "该方案已处理或失效，请查询原请求号")
            self.drop_plan(plan, state)
            return dict(receipt, state=state)

    def submit(self, p, remote, owner, peer=False, request_only=False):
        request = p["request_id"]
        require(isinstance(request, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", request),
                "BAD_INPUT", "请提供唯一请求号")
        local = not (remote or peer)
        require(not request_only or not local, "DENIED", "仅远端可提交审批")
        with self.gate:
            self.prune_plans()
            require(not self.journal.operation(request, True), "REQUEST_CONFLICT", "请求号已用于程序任务")
            previous = self.journal.lookup(request)
            if previous:
                require(previous["plan_id"] == p["plan"] and previous["board"] == p["board"],
                        "REQUEST_CONFLICT", "请求号已绑定其他计划")
                require(local or previous.get("operator", previous["owner"]) == owner,
                        "DENIED", "不是当前会话提交的方案")
                if previous.get("kind") != "approval" or request_only:
                    return previous
                require(previous["state"] == "pending", "STALE_PLAN", "审批已结束，请查询原请求号")
            with self.exclusive(p["board"]):
                plan = self.pending.get(p["plan"])
                require(plan and plan["expires"] > time.time(), "STALE_PLAN", "计划已失效，请重新预览")
                require(plan.get("requested_id", request) == request, "REQUEST_CONFLICT", "请使用原请求号")
                # Recheck even at the final local approval. The operator is set
                # on the stored plan by the authority, never from request params.
                program = self.programs.proposal_scope(plan.get("operator", ""))
                if not local:
                    require(plan.get("operator") == owner, "DENIED", "请使用创建方案的远程会话")
                    require(not program or (remote and (request_only or program in access.PROFILES) and not peer),
                            "DENIED", "程序只能提交方案")
                    require(not remote or program or self.can_stage(), "DENIED", "请先在接板电脑授权提交方案")
                    if (peer or program) and not request_only:
                        require(p.get("confirm") == plan["plan_id"], "CONFIRM_REQUIRED", "请确认本会话预览的烧录计划")
                    automatic = not plan["risks"] and (bool(peer) or program == "full"
                                                       or (not program and set(plan["parts"]) <= set(self.cfg["agent_parts"])))
                    # A proposal stays pending even if a later retry asks to run it.
                    if request_only or previous or not automatic:
                        if not previous:
                            previous = self.journal.request_approval(plan, request, owner)
                            plan["requested_id"] = request
                            self.journal.add("plan", f"{owner} 提交审批 · {request}")
                        if request_only:
                            return previous
                        raise Fault("APPROVAL_REQUIRED", "请在本机 Web 核对并执行此计划")
                else:
                    require(not plan["remote"] or (previous and plan.get("requested_id") == request),
                            "DENIED", "远程方案必须先提交审批")
                    if plan.get("sftp") and not plan["remote"]:
                        require(plan["operator"] == owner, "DENIED", "请在创建快照的窗口确认")
                    require(p.get("confirm") == plan["plan_id"], "CONFIRM_REQUIRED", "请确认计划编号")
                self.close_console()
                job = dict(plan, request_id=request, job_id=uuid.uuid4().hex, state="queued",
                           owner=owner, started=time.time(), serial_cursor=self.journal.cursor(),
                           attempted=[], done=[], failed=[], current="", verification={})
                # Free-form explanations are for the reviewer, not shared job history.
                job.pop("purpose", None)
                if plan.get("sftp"):
                    # Job history is shared with observers. Keep SSH paths in the local preview only.
                    job["sftp"] = True
                self.journal.save(job)
                self.active = job["job_id"]
                self.cancel.clear()
                del self.pending[p["plan"]]
                threading.Thread(target=self._flash, args=(dict(job),), daemon=False).start()
                return job

    def _flash(self, job):
        jid = job["job_id"]
        mode = job["mode"]

        def log(text, kind="flash"):
            self.journal.add(kind, text, jid)

        try:
            job["state"] = "running"
            self.journal.save(job)
            files = {}
            for key, item in job["images"].items():
                sha = item["artifact_id"]
                files[key] = (self.snapshots / job["plan_id"] / key if job.get("sftp")
                              else self.storage.file(sha))
                require(digest(files[key]) == sha, "IMAGE_CHANGED", f"缓存摘要已改变：{key}")
            steps = commands(mode, self.tools[mode], job["target"], files, job["reboot"])
            log(f"{job['owner']} · {job['board']} · {mode} · 启动 {len(steps)} 步")
            for i, (part, args) in enumerate(steps, 1):
                if self.cancel.is_set():
                    job["state"] = "cancelled"
                    break
                require(job["target"] == self.flash_target(mode, job["parts"]),
                        "TARGET_MISMATCH", "目标已改变")
                if self.cancel.is_set():
                    job["state"] = "cancelled"
                    break
                job["current"] = part
                log(f"[{i}/{len(steps)}] {part}")
                if part == "reboot":
                    job["serial_cursor"] = self.journal.cursor()
                # Persist intent before starting the tool: a failed or interrupted
                # command may already have changed the device even without 'done'.
                job["attempted"].append(part)
                self.journal.save(job)
                try:
                    self.run(args, log=log, gbk=mode == "rockusb" and sys.platform == "win32")
                    job["done"].append(part)
                except Fault as exc:
                    job["failed"].append(part)
                    job.setdefault("code", exc.code)
                    log(str(exc), "error")
                    if job["abort"]:
                        raise
            else:
                job["state"] = "failed" if job["failed"] else "succeeded"
        except Exception as exc:
            job.update(state="failed", error=str(exc), code=getattr(exc, "code", "FAILED"))
            log(str(exc), "error")
        finally:
            with self.gate:
                self.remove_snapshot(job)
                job.update(finished=time.time(), current="")
                log("任务结束 · " + job["state"])
                self.journal.save(job)
                self.active = None

    def wait_for_rockusb(self, p):
        deadline = time.monotonic() + timeout_for(p)
        with self.exclusive(p["board"], True):
            bound = self.cfg["rockusb"]
            require(bound, "NOT_BOUND", "请先在接板端绑定 Rockusb 设备")
        while True:
            try:
                with self.exclusive(p["board"], True):
                    require(self.cfg["rockusb"] == bound, "TARGET_MISMATCH", "等待期间绑定已改变")
                    return {"mode": "rockusb", "id": self.target("rockusb")}
            except Fault as exc:
                if exc.code != "NO_DEVICE":
                    raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Fault("TIMEOUT", "等待 Rockusb 超时，未执行烧录", True)
            time.sleep(min(.5, remaining))

    def adb(self, op, p, owner=""):
        import shlex
        timeout = timeout_for(p)
        board = p["board"]
        if op == "wait":
            deadline = time.monotonic() + timeout
            while True:
                try:
                    with self.exclusive(board, True):
                        return {"id": self.target("adb")}
                except Fault as e:
                    if e.code not in ("ADB_OFFLINE", "TARGET_MISMATCH", "DEVICE_BUSY"):
                        raise
                    if time.monotonic() >= deadline:
                        raise Fault("TIMEOUT", "等待 ADB 超时", True)
                    time.sleep(0.5)
        with self.exclusive(board):
            adb = str(self.tools["adb"])
            if op in ("connect", "disconnect"):
                address = self.cfg["adb"]
                require(re.fullmatch(r"[\w.-]+:\d{1,5}", address), "NOT_BOUND", "请绑定 host:port 地址")
                if op == "disconnect":
                    self.close_console()
                return {"text": self.run([adb, op, address], timeout=timeout)}
            args = [adb, "-s", self.target("adb")]
            if op == "shell":
                require(isinstance(p["args"], list) and p["args"], "BAD_INPUT", "请指定设备命令")
                args += ["shell", shlex.join(p["args"])]
            elif op == "log":
                args += ["logcat", "-d", "-t", str(max(1, min(5000, int(p.get("lines", 200)))))]
            elif op == "reboot":
                target = p.get("target", "")
                require(target in ("", "bootloader", "loader", "recovery", "fastboot"), "BAD_MODE", "无效重启目标")
                self.close_console()
                args += ["reboot"] + ([target] if target else [])
            elif op in ("push", "pull"):
                path = p["path"]
                require(path.startswith("/") and not path.endswith("/") and "\x00" not in path,
                        "BAD_PATH", "请指定设备上单个文件的绝对路径")
                if op == "pull":
                    temp = self.storage.temp()
                    try:
                        temp.touch()
                        self.run([*args, "pull", path, str(temp)], timeout=timeout)
                        return self.storage.commit(temp, export=owner)
                    finally:
                        temp.unlink(missing_ok=True)
                source = self.storage.file(p["artifact_id"])
                require(digest(source) == p["artifact_id"], "IMAGE_CHANGED", "文件摘要不符")
                args += ["push", str(source), path]
            else:
                raise Fault("BAD_ACTION", "未知 ADB 操作")
            return {"text": self.run(args, timeout=timeout)}

    def serial(self, op, p, owner, remote, *, since=None):
        term = self.term
        if op == "tail":
            n = max(1, min(int(p.get("lines", 100)), 2000))
            after = p.get("after")
            if since is not None:
                after = max(since, int(p.get("after", 0)))
            result = self.journal.read(after, "serial", limit=2000 if "after" not in p else 300,
                                       latest=since is not None and "after" not in p,
                                       include_raw=bool(p.get("raw")))
            result["text"] = "".join(e["text"] for e in result["events"])
            if "after" not in p:
                result["text"] = "".join(result["text"].splitlines(keepends=True)[-n:])
            if not p.get("raw"):
                del result["events"]
            return result
        if op == "expect":
            return term.expect(int(p.get("after", self.journal.cursor())), p["text"], timeout_for(p))
        if op == "exec":
            return term.execute(owner, p["args"], timeout_for(p), lambda: self.exclusive(p["board"], True))
        with self.exclusive(p["board"], True):
            if op == "open":
                return term.open(self.cfg)
            if op == "close":
                require(not remote or term.state()["owner"] in ("", owner), "DEVICE_BUSY", "不能关闭他人使用的串口")
                return term.close()
            if op in ("claim", "takeover"):
                require(not remote or op != "takeover", "DENIED", "只有本机可以接管")
                term.acquire(owner, force=op == "takeover")
                return term.state()
            if op == "release":
                return term.release(owner)
            if op == "send":
                require(not term.exchange.locked() or term.state()["owner"] != owner,
                        "DEVICE_BUSY", "本会话正在等待串口命令结果")
                data = bytes.fromhex(p["hex"]) if "hex" in p else (
                    p["text"] + ("" if p.get("no_eol") else term.newline)).encode()
                held = term.state()["owner"] == owner
                if p.get("held"):
                    require(held, "LEASE_REVOKED", "请重新获取输入权")
                interactive = not remote and p.get("interactive") is True
                generation = term.acquire(owner)
                try:
                    result = term.send(owner, generation, data)
                except Exception:
                    if not held:
                        term.release(owner, generation)
                    raise
                if not held and not interactive:
                    term.release(owner, generation)
                return result
        raise Fault("BAD_ACTION", "未知串口操作")

    def verify(self, p):
        job = self.journal.find(p["job"])
        require(job and job["state"] == "succeeded" and job["board"] == self.cfg["board"],
                "BAD_JOB", "请选择本板已成功完成的烧录任务")
        require("reboot" in job["done"], "BAD_JOB", "任务未执行重启，不能作为启动验证依据")
        require(self.journal.recent()[0]["job_id"] == job["job_id"], "BAD_JOB", "不能用本次启动验证历史任务")
        result = {}
        try:
            text = p.get("text", self.cfg["boot_text"])
            if text:
                self.term.expect(job["serial_cursor"], text, timeout_for(p))
                result["boot"] = True
            if p.get("version"):
                self.adb("wait", p)
                output = self.adb("shell", dict(p, args=["uname", "-r"]))["text"].strip()
                result.update(kernel=output, match=p["version"] == output)
                require(result["match"], "VERSION_MISMATCH", "内核版本不符合预期")
            require(result, "BAD_INPUT", "请指定启动标志或期望版本")
            require(self.journal.recent()[0]["job_id"] == job["job_id"] and self.cfg["board"] == job["board"],
                    "BAD_JOB", "验证期间任务或板卡已改变")
            result["ok"] = True
            return result
        except Fault as e:
            result.update(ok=False, code=e.code, error=str(e))
            raise
        finally:
            job["verification"] = result
            self.journal.save(job)
            self.journal.add("verify", json.dumps(result, ensure_ascii=False), job["job_id"])

    def dispatch(self, action, p, remote=False, session="cli", peer=None, peer_tag=""):
        require(isinstance(p, dict) and isinstance(action, str), "BAD_INPUT", "命令格式不正确")
        require(re.fullmatch(r"[\w-]{1,64}", session), "BAD_INPUT", "会话名无效")
        owner = (f"远程/{peer_tag}/" if peer else "Agent/" if remote else "本机/") + session
        if peer:
            # SSH-account sessions operate the Linux device. A reverse share
            # exposes hardware, never workstation paths, grants, or service APIs.
            require(action in ("doctor", "workspace.info", "events", "devices.list", "devices.wait", "devices.bind_adb",
                               "config.get", "config.set",
                               "flash.plan", "flash.run", "flash.request", "flash.withdraw", "flash.scan", "flash.discard",
                               "snapshot.check", "snapshot.plan") or (peer == "server" and action == "flash.browse") or
                    action.startswith(("serial.", "adb.", "artifact.", "job.")), "DENIED", "仅允许设备操作")
            require(action != "serial.takeover", "DENIED", "接管输入权须在接板电脑操作")
            if action in ("config.get", "config.set"):
                keys = {"board", "baud", "port", "bits", "parity", "stop", "newline", "flow",
                        "boot_text", "adb", "fastboot", "rockusb", "reboot", "reset", "abort"}
                if peer == "server":
                    keys.add("source")
                if action == "config.set":
                    require(set(p) <= keys, "DENIED", "远程只能修改设备绑定和串口参数")
                    self.configure(p)
                return {k: self.cfg[k] for k in keys}
            require(peer == "server" or action != "flash.scan", "DENIED", "共享设备请使用上传或构建清单")
        if action == "workspace.info":
            return self.workspace()
        if action == "flash.browse":
            require(not remote, "DENIED", "受限访问不能浏览工作台目录")
            return local_folders(p.get("folder", ""))
        if action == "doctor":
            self.prune_plans()
            result = self.status(remote or bool(peer))
            if p.get("verify_board"):
                require(p.get("board") == result["board"] == result["workspace"]["board"],
                        "WRONG_BOARD", "板卡绑定与 --board 不符")
            result["can_bind_adb"] = not remote
            if remote or peer:
                result["approvals"] = self.journal.approvals(owner)
            if peer:
                result["operator"] = owner
            return result
        if action == "devices.list":
            with self.exclusive(allow_lease=True):
                if not p.get("verify_board"):
                    return self.discover(adb_only=p.get("adb_only") is True, identify=not remote)
                require(p.get("board") == self.cfg["board"], "WRONG_BOARD", "板卡绑定与 --board 不符")
                # Capture the binding under the same lock as enumeration. Do not
                # put per-caller metadata in the device cache shared with the UI.
                return dict(self.discover(), board=self.cfg["board"], workspace=self.workspace(),
                            operator=owner if peer else None)
        if action == "events":
            return self.journal.read(p.get("after"), job=p.get("job", ""), timeline=not p.get("job"),
                                     include_raw=False)
        if action == "job.list":
            return self.journal.recent()
        if action in ("job.get", "job.find", "job.cancel"):
            if action == "job.find":
                self.prune_plans()
                job = self.journal.lookup(p["request_id"], owner if remote or peer else None)
            else:
                job = self.journal.find(p["job"])
            if not job and not remote and not peer and action != "job.cancel":
                job = (self.journal.operation(p["request_id"], True) if action == "job.find"
                       else self.journal.operation(p["job"]))
            require(job, "NO_JOB", "未找到任务")
            if action == "job.cancel":
                with self.gate:
                    require(not (remote or peer) or job["owner"] == owner, "DENIED", "不能取消其他会话的任务")
                    require(self.active == job["job_id"], "BAD_JOB", "任务已结束")
                    self.cancel.set()
                    self.journal.add("system", "取消已请求，将在当前步骤完成后停止", self.active)
                    return {"state": "cancelling"}
            return job
        if not remote:
            if action == "serial.ports":
                return serial_port.ports()
            if action == "config.get":
                return self.cfg
            if action == "config.set":
                return self.configure(p)
            if action == "flash.scan":
                return self.storage.partitions(self.cfg, p["mode"], p.get("build"), p.get("parameter_path"))
        require(p.get("board") == self.cfg["board"], "WRONG_BOARD", "请明确指定与本机绑定一致的 --board")
        if action == "devices.wait":
            require(p.get("mode") == "rockusb", "BAD_MODE", "使用 --mode rockusb；ADB 请用 adb wait")
            return self.wait_for_rockusb(p)
        if action == "devices.bind_adb":
            require(not remote, "DENIED", "请在接板电脑上确认设备绑定")
            return self.bind_adb(p)
        if action == "flash.plan":
            with self.exclusive(p["board"]):
                require(not remote or self.can_stage(), "DENIED", "请先在接板电脑授权「仅提交方案」")
                plan = self.plan(p, remote or peer == "shared")
                if peer or remote:
                    plan.update(remote=True, operator=owner)
                if remote:
                    plan["expires"] = access.limit_expiry(self.cfg, plan["expires"])
                    if not self.can_stage():
                        self.drop_plan(plan, "expired")
                        raise Fault("DENIED", "暂存期间授权已到期，请重新授权")
                return plan
        if peer and action in ("snapshot.check", "snapshot.plan"):
            with self.exclusive(p["board"]):
                if action == "snapshot.check":
                    return self.flash_target(p["mode"], ordered(p["mode"], p["parts"]))
                return self.received_snapshot(p, owner, peer)
        if action == "flash.discard" and not remote:
            with self.gate:
                plan = self.pending.get(p["plan"])
                if plan:
                    require(plan.get("sftp") and plan["operator"] == owner and not plan.get("requested_id"),
                            "DENIED", "仅可丢弃本窗口未提交的快照，已提交的方案请撤回")
                    self.drop_plan(plan, "invalidated")
                return {}
        if action in ("flash.run", "flash.request"):
            return self.submit(p, remote, owner, peer, request_only=action == "flash.request")
        if action in ("flash.withdraw", "flash.reject"):
            return self.close_request(action, p, owner, local=not (remote or peer))
        if action == "job.verify":
            return self.verify(p)
        if remote and action in access.PAIRED:
            with self.gate:
                if self.cfg["agent_ask"] and agent_active(self.cfg):
                    require(p.get("board") == self.cfg["board"], "WRONG_BOARD", "设备已改变")
                    review = self.programs.review_command(action, p, owner)
                else:
                    review = None
            if review:
                return review.receive()
        control = not remote or (agent_active(self.cfg) and self.cfg["agent_control"])
        if action.startswith("artifact."):
            with self.storage.lock:
                require(not remote or self.can_stage(), "DENIED", "请先在接板电脑授权「仅提交方案」")
                require(not remote or self.cfg["agent_control"] or self.cfg["agent_ask"] or action != "artifact.read",
                        "DENIED", "取回文件需要交互授权")
                return self.storage.transfer(action, p, owner)
        if action.startswith("serial.") and (control or action in ("serial.tail", "serial.expect")):
            return self.serial(action.split(".")[1], p, owner, remote or bool(peer))
        if action.startswith("adb.console."):
            return self.console_io(action, p, owner, remote)
        if action.startswith("adb.") and (control or action == "adb.wait"):
            if action not in ("adb.shell", "adb.log", "adb.wait"):
                self.journal.add("adb", f"{owner} · {action}")
            return self.adb(action.split(".")[1], p, owner)
        raise Fault("DENIED", "无此命令或未在本机授权此操作")
