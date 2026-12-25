"""Local execution authority. No browser or remote client opens a hardware handle."""
import contextlib
import json
import re
import sys
import threading
import time
import uuid
from pathlib import Path

from boardduet import serial_port
from boardduet.core import (
    DEFAULT_PARTITIONS,
    ESCREEN_191,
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
    rock_targets,
    tool_paths,
    windows_adb_cache,
)
from boardduet.events import Journal
from boardduet.storage import Storage


def defaults():
    legacy = ROOT / "flash_gui_config.json"
    try:
        old = json.loads(legacy.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        old = {}
    return dict(platform_tools="", rockchip_tools="", board="escreen-191", port="", hwid="", baud=1500000, bits=8, parity="N", stop=1,
                flow="none", newline="CR", adb="", fastboot="", rockusb="",
                source=old.get("unc_path" if old.get("source_mode") == "net" else "local_dir", ""),
                agent_control=False, agent_parts=[], expires=0, boot_text="login:",
                reboot=old.get("fb_reboot", True), reset=old.get("rd", True),
                abort=old.get("abort_on_fail", True), paths=old.get("paths", {}),
                fb_paths=old.get("fb_paths", {}))


def validate(cfg):
    require(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", cfg["board"]), "BAD_BOARD", "板卡别名仅限字母、数字、- 和 _")
    require(50 <= int(cfg["baud"]) <= 12000000 and cfg["bits"] in (5, 6, 7, 8) and
            cfg["parity"] in ("N", "O", "E", "M", "S") and cfg["stop"] in (1, 1.5, 2) and
            cfg["flow"] in ("none", "rtscts", "xonxoff") and cfg["newline"] in ("CR", "LF", "CRLF"),
            "BAD_PORT", "串口参数无效")
    require(isinstance(cfg["agent_parts"], list) and set(cfg["agent_parts"]) <= DEFAULT_PARTITIONS,
            "BAD_PARTS", "仅 boot 和 rootfs 可自动授权，其他操作须在接板端确认")
    for key in ("adb", "fastboot", "rockusb", "port", "source", "boot_text", "platform_tools", "rockchip_tools"):
        require(isinstance(cfg[key], str) and len(cfg[key]) <= 2048, "BAD_CONFIG", key)


def timeout_for(p):
    timeout = float(p.get("timeout", 15))
    require(0 < timeout <= 3600, "BAD_TIMEOUT", "超时范围为 0–3600 秒（不含 0）")
    return timeout


class Backend:
    def __init__(self, state, runner=invoke):
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.state = state
        self.file = state / "board.json"
        self.cfg = defaults()
        if self.file.exists():
            self.cfg.update(json.loads(self.file.read_text(encoding="utf-8")))
        # Older profiles could grant automatic access to bootloader partitions.
        if isinstance(self.cfg["agent_parts"], list):
            self.cfg["agent_parts"] = [k for k in self.cfg["agent_parts"] if k in DEFAULT_PARTITIONS]
        validate(self.cfg)
        self.tools = self.resolve_tools(self.cfg)
        self.run = runner
        self.journal = Journal(state)
        self.storage = Storage(state)
        self.term = serial_port.Terminal(self.journal)
        self.gate = threading.RLock()
        self.stopping = False
        self.active = None
        self.pending = {}
        self.devices = {}
        self.cancel = threading.Event()
        self.journal.add("system", "本机服务已启动 · " + self.cfg["board"])

    def resolve_tools(self, cfg):
        tools = tool_paths(cfg["platform_tools"], rockchip_tools=cfg["rockchip_tools"])
        if (sys.platform == "win32" and getattr(sys, "frozen", False) and not cfg["platform_tools"]
                and tools["adb"] == ROOT / "tools/windows/adb.exe"):
            tools["adb"] = windows_adb_cache(tools["adb"].parent, self.state)
        legacy = ROOT / "flash_gui_config.json"
        if sys.platform == "win32" and legacy.exists():
            try:
                old = json.loads(legacy.read_text(encoding="utf-8-sig"))
                for mode, name, key in (("fastboot", "fb_path", "platform_tools"),
                                        ("rockusb", "tool_path", "rockchip_tools")):
                    if not cfg[key] and old.get(name) and executable(Path(old[name])):
                        tools[mode] = Path(old[name]).resolve()
            except (ValueError, OSError):
                pass
        return tools

    def workspace(self):
        # Only public device information. Never expose workstation paths or admin settings.
        cfg = self.cfg
        return {k: cfg[k] for k in ("board", "port", "baud", "bits", "parity", "stop", "newline",
                                     "adb", "fastboot", "rockusb", "boot_text", "reset", "reboot")}

    def status(self, remote=False):
        cfg = self.cfg
        return {"profile": ESCREEN_191, "board": cfg["board"], "workspace": self.workspace(), "serial": self.term.state(), "active": self.active,
                "devices": self.devices, "jobs": self.journal.recent(),
                "control": bool(cfg["agent_control"] and cfg["expires"] > time.time()),
                "agent_parts": cfg["agent_parts"] if cfg["expires"] > time.time() else [],
                "pending": [] if remote else [v for v in list(self.pending.values())
                                                if v["expires"] > time.time() and v.get("requested_id")],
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
            for key in ("board", "port", "baud", "bits", "parity", "stop", "flow", "newline",
                        "adb", "fastboot", "rockusb", "source", "platform_tools", "rockchip_tools", "agent_control", "agent_parts",
                        "boot_text", "reboot", "reset", "abort"):
                if key in p:
                    new[key] = p[key]
            if "minutes" in p:
                minutes = int(p["minutes"])
                require(0 <= minutes <= 1440, "BAD_INPUT", "有效期限为 0–1440 分钟")
                new["expires"] = time.time() + minutes * 60 if minutes else 0
            validate(new)
            if new["port"] and (new["port"] != self.cfg["port"] or not new["hwid"] or p.get("rebind")):
                match = next((item for item in serial_port.ports() if item["port"] == new["port"]), None)
                require(match, "PORT_CHANGED", "串口不在当前设备列表中")
                new["hwid"] = match["hwid"]
            if not new["port"]:
                new["hwid"] = ""
            if any(new[k] != self.cfg[k] for k in ("board", "port", "hwid", "adb", "fastboot",
                                                      "rockusb", "platform_tools", "rockchip_tools")):
                new.update(expires=0, agent_control=False, agent_parts=[])
            if any(new[k] != self.cfg[k] for k in ("port", "hwid", "baud", "bits", "parity", "stop",
                                                     "flow", "newline", "board")):
                require(not self.term.device, "DEVICE_BUSY", "修改绑定或串口参数前请先断开串口")
            if new["source"] != self.cfg["source"]:
                new["paths"], new["fb_paths"] = {}, {}
            tools = self.tools
            if any(new[k] != self.cfg[k] for k in ("platform_tools", "rockchip_tools")):
                tools = self.resolve_tools(new)
                for key, modes, label in (("platform_tools", ("adb", "fastboot"), "adb 和 fastboot"),
                                          ("rockchip_tools", ("rockusb",), "upgrade_tool")):
                    if new[key] and new[key] != self.cfg[key]:
                        require(Path(new[key]).is_absolute() and all(executable(tools[m]) for m in modes),
                                "BAD_TOOLS", f"请选择包含 {label} 的可信工具目录（绝对路径）")
            atomic_json(self.file, new)
            self.tools = tools
            self.cfg = new
            self.pending.clear()
            if not new["agent_control"] or new["expires"] <= time.time():
                self.release_remote()
            self.journal.add("system", "本机已更新板卡配置与授权 · " + new["board"])
            return new

    def clear_access(self):
        """A fresh pairing must never inherit the previous peer's permissions."""
        with self.gate:
            new = dict(self.cfg, expires=0, agent_parts=[], agent_control=False)
            atomic_json(self.file, new)
            self.cfg = new
            self.pending = {k: v for k, v in self.pending.items() if not v["remote"]}
            self.release_remote()

    def release_remote(self):
        owner = self.term.state()["owner"]
        if owner.startswith("Agent/"):
            self.term.release(owner)
        self.storage.forget_remote()

    def enumerate(self, mode):
        args = {"fastboot": ["devices"], "rockusb": ["ld"], "adb": ["devices", "-l"]}[mode]
        out = self.run([str(self.tools[mode]), *args], gbk=mode == "rockusb" and sys.platform == "win32", timeout=8)
        if sys.platform == "linux" and re.search(r"no permissions|permission denied|LIBUSB_ERROR_ACCESS", out, re.I):
            raise Fault("USB_PERMISSION", "USB 访问被拒绝，请检查 Linux udev 规则和当前用户的设备权限，重新插拔后再试")
        if mode == "rockusb":
            return [{"id": key, "state": "rockusb"} for key in rock_targets(out)]
        return parse_devices(out, mode == "fastboot")

    def discover(self):
        result = {}
        for mode in ("adb", "fastboot", "rockusb", "serial"):
            try:
                result[mode] = serial_port.ports() if mode == "serial" else self.enumerate(mode)
            except (Fault, OSError) as exc:
                result[mode] = []
                result[mode + "_error"] = str(exc)
        self.devices = result
        return result

    def target(self, mode):
        target = self.cfg[mode]
        require(target, "NOT_BOUND", f"请先在本机设置中绑定 {mode} 设备")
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
        if not remote and "overrides" not in p:
            p = dict(p, overrides=cfg["fb_paths" if mode == "fastboot" else "paths"])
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
                            f"{part} 镜像超过 191 分区容量 {limit} 字节")
                    item["capacity"] = limit
                if part == "parameter":
                    require(item["size"] <= 256 * 1024, "BAD_PARAMETER", "parameter 文件过大")
                    check_escreen_layout(decode(self.storage.file(item["artifact_id"]).read_bytes()))
        if not remote and "parameter_sha256" in p and "parameter" in images:
            require(images["parameter"]["artifact_id"] == p["parameter_sha256"], "LAYOUT_CHANGED",
                    "暂存时 parameter 已改变，请重新扫描")
        return images

    def plan(self, p, remote):
        mode = p["mode"]
        parts = ordered(mode, p["parts"])
        target = self.flash_target(mode, parts)
        images = self.prepare_images(self.cfg, p, parts, remote)
        reboot = bool(p.get("reboot", False)) and parts not in (["erase"], ["update"])
        plan = dict(plan_id=uuid.uuid4().hex, board=self.cfg["board"], mode=mode,
                    target=target, parts=parts, images=images, reboot=reboot,
                    abort=True if remote else bool(p.get("abort", True)),
                    build=p.get("build", ""), expires=time.time() + 900, remote=remote,
                    profile=ESCREEN_191["model"], risks=sorted(set(parts) - DEFAULT_PARTITIONS))
        self.pending = {k: v for k, v in self.pending.items() if v["expires"] > time.time()}
        self.pending[plan["plan_id"]] = plan
        self.journal.add("plan", f"{'Agent' if remote else '本机'} 预览 {mode}: {', '.join(parts)}")
        return plan

    def submit(self, p, remote, owner, peer=False):
        request = p["request_id"]
        require(re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", request), "BAD_INPUT", "请提供唯一请求号")
        with self.gate:
            previous = self.journal.find(request, True)
            if previous:
                require(previous["plan_id"] == p["plan"] and previous["board"] == p["board"],
                        "REQUEST_CONFLICT", "请求号已绑定其他计划")
                return previous
            with self.exclusive(p["board"]):
                plan = self.pending.get(p["plan"])
                require(plan and plan["expires"] > time.time(), "STALE_PLAN", "计划已失效，请重新预览")
                if peer:
                    require(plan.get("operator") == owner and p.get("confirm") == plan["plan_id"],
                            "CONFIRM_REQUIRED", "请确认本会话预览的烧录计划")
                if remote or (peer and plan["risks"]):
                    if plan["remote"]:
                        require(plan.get("requested_id", request) == request, "REQUEST_CONFLICT",
                                "已提交审批，请使用原请求号查询")
                        plan["requested_id"] = request
                    require(plan["remote"] and self.cfg["expires"] > time.time() and
                            set(plan["parts"]) <= set(self.cfg["agent_parts"]) and not plan["risks"],
                            "APPROVAL_REQUIRED", "请在本机 Web 核对并执行此计划")
                else:
                    require(p.get("confirm") == plan["plan_id"], "CONFIRM_REQUIRED", "请确认计划编号")
                job = dict(plan, request_id=request, job_id=uuid.uuid4().hex, state="queued",
                           owner=owner, started=time.time(), serial_cursor=self.journal.cursor(),
                           done=[], failed=[], current="", verification={})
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
                files[key] = self.storage.file(sha)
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
                self.journal.save(job)
                try:
                    self.run(args, log=log, gbk=mode == "rockusb" and sys.platform == "win32")
                    job["done"].append(part)
                except Fault as exc:
                    job["failed"].append(part)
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

    def serial(self, op, p, owner, remote):
        term = self.term
        if op == "tail":
            n = max(1, min(int(p.get("lines", 100)), 2000))
            result = self.journal.read(p.get("after"), "serial", limit=2000 if "after" not in p else 300,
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
            result.update(ok=False, error=str(e))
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
            require(action in ("doctor", "workspace.info", "events", "devices.list", "devices.wait", "config.get", "config.set",
                               "flash.plan", "flash.run", "flash.scan") or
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
        if action == "doctor":
            result = self.status(remote or bool(peer))
            if peer:
                result["operator"] = owner
            return result
        if action == "devices.list":
            with self.exclusive(allow_lease=True):
                return self.discover()
        if action == "events":
            return self.journal.read(p.get("after"), job=p.get("job", ""), timeline=not p.get("job"),
                                     include_raw=False)
        if action == "job.list":
            return self.journal.recent()
        if action in ("job.get", "job.find", "job.cancel"):
            by_request = action == "job.find"
            job = self.journal.find(p["request_id"] if by_request else p["job"], by_request)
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
        if action == "flash.plan":
            with self.exclusive(p["board"]):
                plan = self.plan(p, remote or peer == "shared")
                if peer:
                    plan.update(remote=True, operator=owner)
                return plan
        if action == "flash.run":
            return self.submit(p, remote, owner, peer)
        if action == "job.verify":
            return self.verify(p)
        control = not remote or (self.cfg["expires"] > time.time() and self.cfg["agent_control"])
        if action.startswith("artifact.") and (control or (self.cfg["expires"] > time.time()
                                                             and self.cfg["agent_parts"])):
            require(control or action != "artifact.read", "DENIED", "取回文件需要交互授权")
            return self.storage.transfer(action, p, owner)
        if action.startswith("serial.") and (control or action in ("serial.tail", "serial.expect")):
            return self.serial(action.split(".")[1], p, owner, remote or bool(peer))
        if action.startswith("adb.") and (control or action == "adb.wait"):
            if action not in ("adb.shell", "adb.log", "adb.wait"):
                self.journal.add("adb", f"{owner} · {action}")
            return self.adb(action.split(".")[1], p, owner)
        raise Fault("DENIED", "无此命令或未在本机授权此操作")
