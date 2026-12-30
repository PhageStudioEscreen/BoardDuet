"""Device-only routes between workstations. No CLI installation or public listener."""
import asyncio
import concurrent.futures
import contextlib
import http.client
import json
import re
import secrets
import socket
import tempfile
import threading
import time
from pathlib import Path

from boardduet import access as permissions, deployment, pgs
from boardduet.agent_link import SSHConnection, probe, reverse_port, settings
from boardduet.core import Fault, atomic_json, digest, ordered, require
from boardduet.direct import DirectSession
from boardduet.pairing import COMMAND, profile
from boardduet.program_bridge import ProgramBridge
from boardduet.program_memory import identity as issuer_id
from boardduet.program_memory import local_issuer
from rkctl_remote import Client, ReplyError

LOOPBACK = "127.0.0.1"
LEASE = 18
PROGRAM_VERSION = 1


def options(p):
    base = settings({"host": p["host"], "port": p.get("port")})
    require(isinstance(p.get("direct", False), bool) and not (p.get("direct") and p.get("share")),
            "BAD_INPUT", "直连编译机不能同时开启工作台共享")
    return dict(host=base["host"], port=base["port"], auto=p.get("auto") is True,
                share=p.get("share") is True, direct=p.get("direct") is True)


def endpoint(data):
    """Only accept a pinned endpoint on the SSH tunnel's local loopback."""
    require(data.get("v") == 1 and re.fullmatch("[a-f0-9]{64}", data["pin"])
            and re.fullmatch("[A-Za-z0-9_-]{32,128}", data["token"])
            and 0 < int(data["port"]) <= 65535, "BAD_PEER", "远程工作台信息无效")
    return {k: data[k] for k in ("v", "pin", "token", "port")}


@contextlib.contextmanager
def translate_errors():
    try:
        yield
        return
    except ReplyError as exc:
        if exc.response["code"] not in ("WRONG_INSTANCE", "UNAUTHORIZED"):
            raise Fault(exc.response["code"], str(exc), exc.response.get("retryable", False)) from exc
    except (OSError, ValueError, http.client.HTTPException):
        pass
    # Never retry a hardware write here or fall back to the computer next to the user.
    raise Fault("STATION_OFFLINE", "设备连接已断开，请重连后核对任务状态")


def call(peer, action, params, session="web"):
    with translate_errors():
        return Client(peer, session=session).call(action, **params)["result"]


class Stations(SSHConnection):
    source_id = "station"

    def __init__(self, backend, auth):
        super().__init__(backend)
        self.auth = auth
        self.file = backend.state / "station.json"
        self.host = socket.gethostname()
        self.listener = None
        self.sessions = {}
        self.program_bridge = ProgramBridge(backend.state)
        self.direct = None
        self.outgoing = None
        if self.file.is_file():
            try:
                cfg = json.loads(self.file.read_text("utf-8"))
                self.saved = dict(options(cfg), key=cfg["key"], fingerprint=cfg["fingerprint"])
                if cfg.get("dedicated") and self.saved["direct"]:
                    self.saved["dedicated"] = True
                if cfg.get("firmware_dir"):
                    self.saved["firmware_dir"] = cfg["firmware_dir"]
            except (OSError, ValueError, KeyError, TypeError, Fault):
                self.message = "请重新填写服务器连接"

    def restore(self):
        if self.auth and not self.auth.setup:
            for row in self.backend.programs.restorable(local_issuer(self.host)):
                params = {k: row[k] for k in ("user", "scope", "minutes", "board")}
                try:
                    self.request_program(dict(params, target="local"), restore=row["id"])
                except (Fault, OSError) as exc:
                    self.backend.journal.add("error", f"本机程序授权未恢复 · {getattr(exc, 'code', 'IO_ERROR')}")
        if self.saved.get("auto"):
            self.start(self.saved, None)

    def _drop(self, token):
        entry = self.sessions.pop(token, None)
        if entry:
            entry["until"] = 0
            self.backend.prune_plans()
            if entry["role"] == "program":
                return  # No workstation console, input lease, or workstation uploads.
            prefix = "远程/" + entry["tag"] + "/"
            term = self.backend.term
            owner = term.state()["owner"]
            if owner.startswith(prefix):
                term.release(owner)
            self.backend.close_console(prefix)
            self.backend.storage.forget_remote(prefix)

    def prune(self):
        with self.lock:
            now = time.monotonic()
            for token, entry in list(self.sessions.items()):
                if entry["until"] <= now:
                    self._drop(token)
                elif entry.get("program") and entry["program_until"] <= now:
                    # A lost disable reply must not leave a target advertised
                    # forever just because the main workstation is still online.
                    entry.pop("program")
                    entry.pop("program_id")

    def _routes(self):
        self.prune()
        routes = {}
        for s in self.sessions.values():
            if s.get("peer") and s.get("ready"):
                routes["shared-" + s["peer"]["pin"]] = s
        if self.outgoing and self.phase == "online":
            routes["server-" + self.outgoing["peer"]["pin"]] = self.outgoing
        return routes

    def _program_routes(self):
        # Never add these to _routes(): even a trusted Linux manager cannot
        # use this credential to select the board in a terminal or flash panel.
        self.prune()
        return {"program-" + s["identity"]: s for s in self.sessions.values()
                if s.get("ready") and s.get("program")}

    def _program_link(self):
        if self.direct and self.phase == "online" and self.direct.live():
            return self.direct.status()
        current = self.outgoing
        if not current or self.phase != "online":
            return None
        mode = ("unsupported" if not current["program_v"] else "shared" if current["shared_token"]
                else "program" if current.get("program_token") else "off")
        return dict(mode=mode, connection=current["connection"], pgs=current["pgs"], screen=current["screen"], deploy=current["deploy"],
                    profiles=current["profiles"],
                    busy=current.get("program_busy", False),
                    message=current.get("program_message", ""))

    def status(self):
        with self.lock:
            routes = self._routes()
            return dict(phase=self.phase, message=self.message, busy=bool(self.thread and self.thread.is_alive()),
                        saved={k: v for k, v in self.saved.items() if k != "key"},
                        local=self.backend.cfg["board"], host=self.host,
                        clients=[s["name"] for s in self.sessions.values() if s["role"] == "server" and s.get("ready")],
                        program_link=self._program_link(), supports_direct=True,
                        program_targets=[dict(id=k, name=s["name"], board=s["board"])
                                         for k, s in self._program_routes().items()],
                        devices=[dict(id=k, name=s["name"], board=s["board"]) for k, s in routes.items()])

    def peer(self, target):
        with self.lock:
            route = self._routes().get(target)
            require(route, "STATION_OFFLINE", "远程设备已离线，未切换至本机")
            return route["peer"]

    def program_targets(self):
        status = self.status()
        targets = [dict(id="local", name=self.host, board=status["local"])]
        for row in status["program_targets"] + status["devices"]:
            targets.append(dict(row, name=row["name"].rpartition("@")[2]))
        return dict(targets=targets)

    def _program_peer(self, target):
        if not target.startswith("program-"):
            return self.peer(target)
        with self.lock:
            entry = self._program_routes().get(target)
            require(entry, "STATION_OFFLINE", "受限通道未开启或已断开，请接板人重新开启")
            return entry["program"]

    def request_program(self, p, *, expected=None, restore=None):
        """Resolve once. A reconnect always needs a new socket and ticket."""
        target = p["target"]
        require(isinstance(target, str) and target, "BAD_INPUT", "请选择完整站点 ID 或 local")
        peer = None if target == "local" else self._program_peer(target)
        require(expected is None or peer is expected, "STATION_OFFLINE", "原程序通道已结束")

        def send(action, params):
            if peer is None:
                if action == "program.open":
                    return self.backend.programs.open(params, self.host, restore=restore)
                return self.backend.programs.rpc(action, params)
            require(self._program_peer(target) is peer, "STATION_OFFLINE", "原站点连接已结束，请重新申请")
            try:
                if action == "program.open" and restore is not None:
                    params = dict(params, restore=restore)
                result = call(peer, action, params)
                require(self._program_peer(target) is peer, "STATION_OFFLINE", "操作期间站点连接已改变")
                return result
            except Fault as exc:
                if action == "program.open" and exc.code in ("BAD_ACTION", "DENIED"):
                    raise Fault("UPGRADE_REQUIRED", "请升级接板端以支持独立程序授权") from exc
                raise

        result = self.program_bridge.request(p, send, peer=peer)
        if peer is None:
            self.backend.programs.handoff(p, result)
        return result

    def route(self, target, action, params, session):
        require(not action.startswith(("peer.program_", "peer.pgs_")), "DENIED", "程序通道只能由连接管理器协商")
        peer = self.peer(target)
        if target.startswith("shared-"):
            # A shared board uses the Linux build directory just like a local
            # board. Only the selected immutable snapshots cross the tunnel.
            cfg = self.backend.cfg
            if action == "flash.browse":
                return self.backend.dispatch(action, params, session=session)
            if action == "flash.scan":
                return self.backend.storage.partitions(cfg, params["mode"], params.get("build"),
                                                       params.get("parameter_path"))
            if action in ("config.get", "config.set"):
                p = dict(params)
                source = p.pop("source", cfg["source"])
                settings = call(peer, action, p, session)
                if action == "config.set" and source != cfg["source"]:
                    self.backend.configure({"source": source})
                return dict(settings, source=source)
            if action == "flash.plan" and ("parameter_sha256" in params or params.get("build")):
                params = self._upload_plan(cfg, peer, params, session)
        return call(peer, action, params, session)

    def relay_plan(self, target, source, p, session):
        """The SSH source stays here. Only the chosen files and layout go to the device owner."""
        peer = self.peer(target)
        parts = ordered(p["mode"], p["parts"])
        task = dict(board=p["board"], mode=p["mode"], parts=parts)
        try:
            task["target"] = call(peer, "snapshot.check", task, session)
        except Fault as exc:
            if exc.code in ("DENIED", "BAD_ACTION"):
                raise Fault("UPGRADE_REQUIRED", "接板端尚不支持一次性快照，请更新接板端工作台") from exc
            raise
        client = Client(peer, board=p["board"], session=session)
        require(self.backend.downloading.acquire(False), "DEVICE_BUSY", "正在获取另一份固件快照")
        uploads = {}
        try:
            with tempfile.TemporaryDirectory(dir=self.backend.snapshots, prefix="relay-") as tmp:
                folder = Path(tmp)
                images = source.firmware(p, parts, folder, relay=True)
                require(self.peer(target) is peer, "STATION_OFFLINE", "接板端已重新连接，请重新预览")
                with translate_errors():
                    for key in dict.fromkeys(["parameter", *parts]):
                        sha = images[key]["artifact_id"] if key in images else digest(folder / key)
                        uploads[key] = client.stage(folder / key, sha)
                task.update(uploads=uploads, reboot=p.get("reboot", False), abort=p.get("abort", True))
                plan = call(peer, "snapshot.plan", task, session)
                uploads.clear()
                plan["sftp"] = dict(host=p["server"][0], folder=p["folder"])
                return plan
        finally:
            self.backend.downloading.release()
            for upload in uploads.values():
                with contextlib.suppress(Fault):
                    call(peer, "artifact.abort", dict(board=p["board"], upload=upload), session)

    def _upload_plan(self, cfg, peer, params, session):
        parts = ordered(params["mode"], params["parts"])
        snapshots = self.backend.prepare_images(cfg, params, parts, False)
        client = Client(peer, board=params["board"], session=session)
        images, names = {}, {}
        for part, item in snapshots.items():
            sha = item["artifact_id"]
            with translate_errors():
                result = client.upload(self.backend.storage.file(sha))["result"]
            require(result["artifact_id"] == sha, "IMAGE_CHANGED", "远程镜像校验失败")
            images[part], names[part] = sha, item["name"]
        return dict(board=params["board"], mode=params["mode"], parts=parts, images=images, names=names,
                    reboot=params.get("reboot", False), build=params.get("build", ""))

    def _issue(self, role, name, board, peer=None):
        from boardduet.server import Listener
        with self.lock:
            require(not self.backend.stopping, "STOPPING", "服务正在退出")
            self.prune()
            descriptor = profile(self.backend.state, 1)
            require(not peer or descriptor["pin"] != peer["pin"], "SAME_STATION", "不能连接自身")
            if not self.listener:
                listener = Listener(self.backend, 0, remote=True)
                listener.station_rpc = self
                threading.Thread(target=listener.serve_forever, args=(.1,), daemon=True).start()
                self.listener = listener
            descriptor["port"] = self.listener.server_port
            self.sessions[descriptor["token"]] = dict(role=role, peer=peer, tag=secrets.token_hex(5),
                                                       until=time.monotonic()+LEASE,
                                                       name=str(name)[:128], board=str(board)[:64])
            return descriptor

    def attach(self, p):
        """Called by the signed-in Linux account, not by a device or guest session."""
        peer = endpoint(p["share"]) if p.get("share") else None
        identity = p["identity"]
        require(re.fullmatch("[0-9a-f]{64}", identity) and (not peer or peer["pin"] == identity),
                "BAD_PEER", "设备端标识无效")
        with self.lock:
            descriptor = self._issue("server", p["name"], p["board"], peer)
            if identity == descriptor["pin"]:
                del self.sessions[descriptor["token"]]
                raise Fault("SAME_STATION", "不能连接自身")
            self.sessions[descriptor["token"]]["identity"] = identity
            return descriptor

    def authorize(self, token):
        with self.lock:
            self.prune()
            return token in self.sessions

    def rpc(self, token, action, p, session, closing):
        with self.lock:
            self.prune()
            access = self.sessions.get(token)
            require(access, "STATION_OFFLINE", "设备连接已过期")
            role = access["role"]
            if role == "program":
                if action == "program.probe":
                    return dict(version=PROGRAM_VERSION, board=self.backend.cfg["board"])
                require(action in ("program.open", "program.invoke", "program.check", "program.release"),
                        "DENIED", "该通道只接受受限程序申请和已授权操作")
            if action == "peer.leave":
                self._drop(token)
                return {}
            if action == "peer.ping":
                if access["role"] == "server":
                    if not access.get("ready"):
                        # Replace the old tunnel atomically, even when its leave
                        # message was lost during a network interruption.
                        for key, other in list(self.sessions.items()):
                            if key != token and other.get("identity") == access["identity"]:
                                self._drop(key)
                    access.update(until=time.monotonic()+LEASE, ready=True, board=str(p["label"])[:64])
                    if access.get("program") and p.get("program_id") == access["program_id"]:
                        access["program_until"] = access["until"]
                return dict(board=self.backend.cfg["board"], name=self.host, pgs_version=pgs.PROTOCOL, screen_version=1, deploy_version=1,
                            profiles_version=1, terms_version=1,
                            program_id=access.get("program_id"),
                            program_version=PROGRAM_VERSION if role == "server" else 0)
            if action.startswith(("peer.program_", "peer.pgs_")):
                require(role == "server" and access.get("ready"), "DENIED", "只能复用当前已核验的工作台连接")
        if action in ("peer.pgs_list", "peer.pgs_check", "peer.pgs_screen", "peer.pgs_deploy"):
            # An SSH initiator may check its own keyboard, not another
            # desktop's grants or a device on the Linux host.
            with self.lock:
                peer = access.get("program") or access.get("peer")
                require(peer and self.sessions.get(token) is access, "STATION_OFFLINE", "接板端未开放程序申请")
                target = ("program-" if access.get("program") else "shared-") + access["identity"]
            if action == "peer.pgs_list":
                require(set(p) == {"board"}, "BAD_INPUT", "只允许查询本机项目")
                return self.program_bridge.projects(target, peer)
            capture = action == "peer.pgs_screen"
            deploy = action == "peer.pgs_deploy"
            self._validate_check(p, capture, deploy)
            require(p["target"] == target, "WRONG_STATION", "不能调用其他工作台的项目")
            return self.program_bridge.projects(target, peer, p, "keyboard" if capture or deploy else None)
        if action == "peer.program_offer":
            return self._accept_program_route(token, access, p)
        if action == "peer.program_request":
            require(not self.auth.setup, "SETUP_REQUIRED", "请先在 Linux 工作台完成首次登录")
            # A connected desktop can only ask for its OWN keyboard. Never
            # accept a station, UID, or broker handle chosen by the peer.
            restore = p.pop("restore", None)
            require(set(p) == {"board", "user", "scope", "minutes"}, "BAD_INPUT", "程序申请参数错误")
            with self.lock:
                peer = access.get("program") or access.get("peer")
                require(peer and self.sessions.get(token) is access, "STATION_OFFLINE", "接板端未开放程序申请")
                target = ("program-" if access.get("program") else "shared-") + access["identity"]
            return self.request_program(dict(p, target=target), expected=peer, restore=restore)
        if action == "program.open":
            restore = p.pop("restore", None)
            return self.backend.programs.open(p, access["name"], access, restore=restore)
        if action in ("program.invoke", "program.check", "program.release"):
            return self.backend.programs.rpc(action, p, access)
        if action == "peer.live":
            cursor = p.get("after")
            journal = self.backend.journal
            with journal.lock:
                require(not closing.is_set(), "STOPPING", "工作台已退出")
                if cursor is not None and cursor > journal.cursor():
                    cursor = None
            return journal.live(cursor, closing=closing)
        return self.backend.dispatch(action, p, session=session, peer=role, peer_tag=access["tag"])

    def _accept_program_route(self, token, access, p):
        """Linux side: bind the reverse endpoint to this signed-in desktop only."""
        require(not access["peer"], "DENIED", "已有工作台共享，不能再添加一条反向路由")
        channel = endpoint(p["channel"]) if p["channel"] is not None else None
        if channel:
            require(channel["pin"] == access["identity"], "BAD_PEER", "接板端身份与工作台连接不符")
            require(re.fullmatch(r"[0-9a-f]{24}", p.get("program_id", "")), "BAD_PEER", "受限通道标识无效")
            # Test the reverse round trip before listing it. A workstation
            # credential does not implement this restricted-only probe.
            check = call(channel, "program.probe", {})
            require(check.get("version") == PROGRAM_VERSION, "UPGRADE_REQUIRED", "受限通道版本不兼容")
        with self.lock:
            self.prune()
            require(self.sessions.get(token) is access, "STATION_OFFLINE", "工作台连接已改变")
            if channel:
                access.update(board=check["board"], program=channel, program_id=p["program_id"],
                              program_until=time.monotonic()+LEASE)
            elif access.get("program_id") == p.get("program_id"):
                access.pop("program", None)
                access.pop("program_id", None)
            return dict(enabled=bool(channel))

    def _connection(self, p):
        current = self.outgoing
        require(current and self.phase == "online" and self.connection and not self.stopping
                and current["connection"] == p.get("connection"),
                "SOURCE_CHANGED", "工作台连接已改变，请重新核对编译服务器")
        require(current["program_v"], "UPGRADE_REQUIRED", "请升级并重启 Linux 工作台，原配对不会改变")
        require(not current.get("program_busy"), "LINK_BUSY", "正在切换受限通道")
        return current

    @staticmethod
    def _validate_check(p, capture=False, deploy=False):
        fields = {"board", "target", "grant", "project"}
        if capture or deploy:
            fields.update(("step", "request_id"))
            if p.get("policy") in permissions.PROFILES:
                fields.add("policy")
        if deploy and p.get("step") == "submit":
            fields.add("pick")
            if isinstance(p.get("pick"), str) and p["pick"].startswith("uninstall:"):
                fields.add("installed")
                require(isinstance(p.get("installed"), str) and deployment.VERSION.fullmatch(p["installed"]),
                        "BAD_SELECTION", "请先核对要卸载的实机版本")
            elif isinstance(p.get("pick"), str) and p["pick"].startswith("install:") and "installed" in p:
                fields.add("installed")
                require(isinstance(p["installed"], str) and deployment.VERSION.fullmatch(p["installed"]),
                        "BAD_SELECTION", "请重新读取实机版本")
        require(set(p) == fields
                and all(isinstance(v, str) for v in p.values())
                and re.fullmatch("[0-9a-f]{32}", p["grant"]) and re.fullmatch("[0-9a-f]{24}", p["project"]),
                "BAD_INPUT", "请指定接板端、授权和已接入项目")
        if capture:
            require(p["step"] in ("request", "capture", "cancel") and re.fullmatch("[0-9a-f]{32}", p["request_id"]),
                    "BAD_INPUT", "请核对截图请求和操作")
        if deploy:
            require(p["step"] in ("list", "submit") and re.fullmatch("[0-9a-f]{32}", p["request_id"])
                    and ("pick" not in p or deployment.valid_pick(p["pick"])), "BAD_SELECTION", "请核对应用选项")

    def _home_projects(self, rows, target, *, direct=False):
        """Intersect advertised projects with this board's current grants."""
        grants = {g["id"]: g for g in self.backend.programs.summary()}
        result = []
        for item in rows:
            grant = grants.get(item["id"])
            if not (grant and grant["user"] == item["user"] and grant["board"] == item["board"]
                    and item["target"] == target and re.fullmatch(r"[0-9]{1,10}:"+grant["id"], item["handle"])):
                continue
            projects = [dict(id=p["id"], name=p["name"], **(dict(remembered=True, entry=p["entry"])
                             if direct and p.get("remembered") is True else {})) for p in item["projects"]
                        if re.fullmatch("[a-f0-9]{24}", p["id"]) and re.fullmatch(r"[\w.-]{1,48}", p["name"])]
            result.append(dict({k: grant[k] for k in ("id", "user", "scope", "expires", "board", "status", "source")},
                               approval_id=grant.get("approval_id"), restored=grant.get("restored", False),
                               target=target, handle=item["handle"], projects=projects, screen=grant.get("screen"),
                               deployment=grant.get("deployment")))
            if direct and item.get("restore_error"):
                result[-1]["restore_error"] = item["restore_error"]
            elif direct and item.get("checkout_saved") and not any(p.get("remembered") for p in projects):
                result[-1]["recovering"] = True
        return result

    def compiler(self, action, params, local):
        """The UI selects opaque, live objects. No CLI arguments come from the browser."""
        require(action in ("pgs.list", "pgs.check", "pgs.screen", "pgs.deploy", "pgs.attach",
                           "pgs.forget", "pgs.signing") and isinstance(params, dict), "DENIED", "不支持该操作")
        p = dict(params)
        source, connection = p.pop("compiler", None), p.pop("connection", None)
        if action == "pgs.forget":
            require(source == "connected" and set(p) == {"board", "target", "grant", "project"}
                    and all(isinstance(v, str) for v in p.values()), "BAD_INPUT", "请核对当前项目")
            direct = self._direct(connection)
            return direct.run(direct.forget_checkout, p)
        if action == "pgs.signing":
            from boardduet.signing import enrollment
            confirm = p.pop("confirm", None)
            self._validate_check(p)
            if source == "connected":
                direct = self._direct(connection)
                with direct.lock:
                    web = direct.route(p)
                return enrollment(self.backend, web, direct.parent, p, confirm)
            require(local and source == "local" and connection == "" and p["target"] == "local",
                    "DENIED", "请在接板机上核对开发签名")
            with self.program_bridge.lock:
                web = next((g for g in self.program_bridge.web.values()
                            if g.peer is None and g.info["id"] == p["grant"]), None)
            require(web, "GRANT_EXPIRED", "原授权已失效")
            return enrollment(self.backend, web, None, p, confirm)
        if action == "pgs.attach":
            require(source == "connected" and set(p) == {"board", "target", "grant", "folder"}
                    and all(isinstance(v, str) for v in p.values()), "BAD_INPUT", "请选择编译机和工程")
            direct = self._direct(connection)
            return direct.run(direct.attach, p)
        checking = action != "pgs.list"
        capture = action == "pgs.screen"
        deploy = action == "pgs.deploy"
        if checking:
            self._validate_check(p, capture, deploy)
        else:
            require(set(p) == {"board"}, "BAD_INPUT", "请只选择编译端")
        if source == "local":
            require(local and connection == "", "NO_COMPILER", "本机不是 Linux 编译端")
            if not checking:
                targets = self.program_targets()["targets"]
                for row in targets:
                    peer = None if row["id"] == "local" else self._program_peer(row["id"])
                    row["grants"] = self.program_bridge.projects(row["id"], peer)
                    if peer is None:
                        row["grants"] = self._home_projects(row["grants"], row["id"])
                return dict(targets=targets)
            peer = None if p["target"] == "local" else self._program_peer(p["target"])
            return self.program_bridge.projects(p["target"], peer, p, "compiler" if capture or deploy else None)

        require(source == "connected", "NO_COMPILER", "请选择编译端")
        if self.direct:
            direct = self._direct(connection)
            if not checking:
                rows = self._home_projects(direct.projects(), direct.target, direct=True)
                return dict(targets=[dict(id=direct.target, name=self.host, board=self.backend.cfg["board"],
                                          grants=[dict(row, direct=True) for row in rows])])
            require(p["board"] == self.backend.cfg["board"] and p["target"] == direct.target,
                    "TARGET_CHANGED", "请选择当前直连的键盘")
            return direct.projects(p, "keyboard" if capture or deploy else None)
        with self.lock:
            current = self._connection(params)
            require(current["pgs"], "UPGRADE_REQUIRED", "请升级编译端工作台")
            require(not capture or current["screen"], "UPGRADE_REQUIRED", "请升级编译端以支持截图")
            require(not deploy or current["deploy"], "UPGRADE_REQUIRED", "请升级编译端以支持部署")
            require(current.get("program_token") or current["shared_token"], "NO_CHANNEL", "请先开启受限通道")
            target = ("shared-" if current["shared_token"] else "program-") + current["identity"]
            if checking:
                require(p["target"] == target and p["board"] == self.backend.cfg["board"],
                        "TARGET_CHANGED", "当前编译端只能核对本机键盘")
        result = call(current["peer"], "peer." + action.replace(".", "_"), p)
        with self.lock:
            require(self._connection(params) is current, "SOURCE_CHANGED", "检查期间工作台连接已改变")
        # Approval, revocation and binding belong to this physical workstation.
        if checking:
            grant = next((g for g in self.backend.programs.summary() if g["id"] == p["grant"]), None)
            require(grant and grant["status"] == "active" and grant["board"] == p["board"]
                    and all(result.get(k) == v for k, v in p.items()), "TARGET_CHANGED", "检查期间目标或授权已改变")
            if capture:
                return self.backend.programs.confirm_screen(p, result)
            if deploy:
                require(permissions.supports(grant["scope"], "deploy"), "DENIED", "当前模式不允许部署")
                if p["step"] == "list":
                    return dict(p, deployment=deployment.validate(result["deployment"]))
                job = grant.get("deployment")
                require(job and job["request_id"] == p["request_id"] and job["plan"]["pick"] == p["pick"]
                        and job["preview"] and job["preview"]["recipient"] == "keyboard"
                        and job["preview"]["project"] == p["project"], "STALE_REQUEST", "本机部署申请不匹配")
                return dict(p, deployment=deployment.public(job))
            return dict(pgs.project_result(result), checked_at=time.time(), **p)
        rows = self._home_projects(result, target)
        return dict(targets=[dict(id=target, name=self.host, board=self.backend.cfg["board"], grants=rows)])

    def _restore_connected(self, current):
        if not self.auth or self.auth.setup or not current.get("terms"):
            return
        for row in self.backend.programs.restorable(current["issuer"]):
            try:
                self.request_connected(dict(connection=current["connection"],
                                            **{k: row[k] for k in ("board", "user", "scope", "minutes")}),
                                       restore=row["id"])
            except Fault as exc:
                self.backend.journal.add("error", f"已连接的程序授权未恢复 · {exc.code}")

    def request_connected(self, p, *, restore=None):
        """Desktop convenience: the Linux broker still resolves and verifies the account."""
        p = dict(p)
        p.setdefault("scope", permissions.DEFAULT)
        permissions.grant_minutes(p.setdefault("minutes", 0))
        if self.direct:
            direct = self._direct(p.get("connection"))
            require(set(p) == {"board", "connection", "user", "scope", "minutes"}, "BAD_INPUT", "程序申请参数错误")
            require(not self.auth.setup, "SETUP_REQUIRED", "请先在管理工作台完成首次登录")
            return direct.run(direct.request, p)
        with self.lock:
            current = self._connection(p)
            require(current["terms"], "UPGRADE_REQUIRED", "编译端不支持所选授权期限，请更新工作台")
            require(p["scope"] not in permissions.PROFILES or current["profiles"], "UPGRADE_REQUIRED", "请升级两端工作台以支持授权模式")
            require(p.get("scope") != "screen" or current["screen"], "UPGRADE_REQUIRED", "请升级并重启编译端工作台")
            require(p.get("scope") != "deploy" or current["deploy"], "UPGRADE_REQUIRED", "请升级并重启编译端工作台")
            require(current.get("program_token") or current["shared_token"], "OFFLINE", "请先开启受限通道")
            require(p["board"] == self.backend.cfg["board"], "WRONG_BOARD", "本机绑定已改变")
            require(set(p) == {"board", "connection", "user", "scope", "minutes"}, "BAD_INPUT", "程序申请参数错误")
        request = {k: v for k, v in p.items() if k != "connection"}
        if restore is not None:
            request["restore"] = restore
        result = call(current["peer"], "peer.program_request", request)
        with self.lock:
            require(self._connection(p) is current, "SOURCE_CHANGED", "工作台连接已改变")
            parent = self.sessions.get(current.get("program_token") or current["shared_token"])
            require(parent, "STATION_OFFLINE", "受限通道已关闭")
            target = ("shared-" if current["shared_token"] else "program-") + current["identity"]
        return self.backend.programs.handoff(p, result, parent, target=target)

    def set_program_channel(self, p):
        """Enable only for this SSH session. Never persist the option or restore it on reconnect."""
        with self.lock:
            current = self._connection(p)
            enable = p.get("enabled")
            require(not enable or not self.auth.setup, "SETUP_REQUIRED", "请先在本机工作台完成首次登录")
            require(isinstance(enable, bool) and not current["shared_token"]
                    and enable != bool(current.get("program_token")), "BAD_INPUT", "请刷新并核对当前共享状态")
            conn, loop = self.connection, self.task.get_loop()
            previous = current["connection"]
            current.update(program_busy=True, connection=secrets.token_hex(12), program_message="")
            if not enable:
                # Deny immediately, even if the other end is already unreachable.
                self._drop(current.pop("program_token"))
                loop.call_soon_threadsafe(current.pop("forward").close)
        descriptor = forward = None
        try:
            if enable:
                descriptor = self._issue("program", current["name"], "")
                with self.lock:
                    self.sessions[descriptor["token"]]["issuer"] = current["issuer"]
                future = asyncio.run_coroutine_threadsafe(reverse_port(conn, descriptor["port"]), loop)
                try:
                    forward = future.result(timeout=15)
                except (concurrent.futures.CancelledError, concurrent.futures.TimeoutError) as exc:
                    future.cancel()
                    raise Fault("BAD_FORWARD", "建立受限通道超时或连接已断开") from exc
                descriptor["port"] = forward.get_port()
            result = call(current["peer"], "peer.program_offer",
                          dict(channel=descriptor, program_id=current["connection"] if enable else previous))
            with self.lock:
                require(self.outgoing is current and not self.stopping and result.get("enabled") is enable,
                        "STATION_OFFLINE", "工作台连接已改变，请重新核对")
                if enable:
                    require(descriptor["token"] in self.sessions, "STATION_OFFLINE", "程序通道建立超时")
                    current.update(program_token=descriptor["token"], forward=forward)
                    descriptor = forward = None
        finally:
            with self.lock:
                current["program_busy"] = False
                if descriptor:
                    self._drop(descriptor["token"])
                if forward:
                    with contextlib.suppress(RuntimeError):
                        loop.call_soon_threadsafe(forward.close)
        if enable:
            self._restore_connected(current)
        return self.status()

    def dispatch(self, action, p):
        if action == "station.program":
            return self.set_program_channel(p)
        if action == "station.probe":
            try:
                return asyncio.run(probe(options(p)))
            except asyncio.TimeoutError as exc:
                raise Fault("TIMEOUT", "SSH 连接超时，请核对地址和端口") from exc
        with self.lock:
            if action == "station.list":
                return self.status()
            if action in ("station.disconnect", "station.forget"):
                self.stop()
                if action == "station.forget":
                    if self.saved:
                        self.backend.programs.forget_source(self.saved["host"])
                    self.file.unlink(missing_ok=True)
                    self.saved = {}
                elif self.saved:
                    self.saved["auto"] = False
                    atomic_json(self.file, self.saved)
                return self.status()
            require(action == "station.connect", "BAD_ACTION", "未知工作台操作")
            cfg = options(p)
            if p.get("key"):
                import asyncssh
                key = asyncssh.import_public_key(p["key"])
                cfg.update(key=key.export_public_key().decode().strip(), fingerprint=key.get_fingerprint())
            else:
                require(self.saved and all(cfg[k] == self.saved[k] for k in ("host", "port")),
                        "CHECK_HOST", "请先核对服务器指纹")
                cfg.update(key=self.saved["key"], fingerprint=self.saved["fingerprint"])
            return self.start(cfg, p.get("password"), install=bool(p.get("key")))

    def stop(self):
        with self.lock:
            if self.direct:
                self.direct.invalidate()
            super().stop()
            # Stop granting reverse access immediately, including during SSH teardown.
            for key, entry in list(self.sessions.items()):
                if entry["role"] in ("shared", "program"):
                    self._drop(key)

    def _detach(self, token):
        with self.lock:
            if self.outgoing:
                self._drop(self.outgoing.get("program_token"))
            self._drop(token)
            self.outgoing = None

    def _direct(self, tag):
        with self.lock:
            direct = self.direct
            require(direct and self.phase == "online" and direct.tag == tag and direct.live(),
                    "SOURCE_CHANGED", "直连的编译机已改变，请重新选择")
            return direct

    async def _close_direct(self, session):
        with self.lock:
            if self.direct is session:
                self.direct = None
        await session.close()

    async def _setup(self, stack, conn, cfg, install, replace):
        # Bind approvals to the actual host key verified by SSH, not merely a
        # saved display name, an editable fingerprint string or a route ID.
        ssh_identity = issuer_id(cfg["host"], cfg["port"] or 22, conn.get_extra_info("username"),
                                 conn.get_server_host_key().get_fingerprint())
        if cfg.get("direct"):
            session = DirectSession(self.backend, conn, cfg["host"])
            stack.push_async_callback(self._close_direct, session)
            await session.start()
            session.parent["issuer"] = issuer_id("direct", ssh_identity)
            if not self.auth.setup:
                await session.restore()
            with self.lock:
                if self.stopping:
                    raise asyncio.CancelledError
                self.save_endpoint(cfg)
                self.direct = session
            return
        share = None
        if cfg["share"]:
            share = self._issue("shared", cfg["host"], "")
            stack.callback(self._detach, share["token"])
            reverse = await reverse_port(conn, share["port"])
            share["port"] = reverse.get_port()
        identity = (share or profile(self.backend.state, 1))["pin"]
        request = dict(name=self.host, board=self.backend.cfg["board"], identity=identity, share=share)
        result = await conn.run(COMMAND + "join", input=json.dumps(request), timeout=15)
        if result.exit_status != 0:
            if not install:
                raise ConnectionError("等待服务器工作台启动")
            raise Fault("NO_STATION", "请先在该 SSH 账户下启动 Linux 版 BoardDuet，并确认版本一致")
        peer = endpoint(json.loads(result.stdout))
        local = await conn.forward_local_port(LOOPBACK, 0, LOOPBACK, peer["port"])
        peer["port"] = local.get_port()
        stack.callback(self._detach, None)
        info = await self._ping(peer)
        with self.lock:
            if self.stopping:
                raise asyncio.CancelledError
            self.save_endpoint(cfg)
            issuer = issuer_id("shared" if share else "program", ssh_identity, peer["pin"])
            if share:
                self.sessions[share["token"]]["issuer"] = issuer
            self.outgoing = dict(peer=peer, name=cfg["host"], board=info["board"], identity=identity, issuer=issuer,
                                 pgs=info.get("pgs_version") == pgs.PROTOCOL,
                                 screen=info.get("screen_version") == 1,
                                 deploy=info.get("deploy_version") == 1,
                                 profiles=info.get("profiles_version") == 1, terms=info.get("terms_version") == 1,
                                 connection=secrets.token_hex(12), program_v=info.get("program_version") == PROGRAM_VERSION,
                                 shared_token=share["token"] if share else None)

    async def _ping(self, peer):
        params = {"label": self.backend.cfg["board"]}
        with self.lock:
            current = self.outgoing
            if current and current["peer"] is peer and current.get("program_token"):
                params["program_id"] = current["connection"]
        try:
            return await asyncio.to_thread(call, peer, "peer.ping", params)
        except Fault as exc:
            raise ConnectionError("服务器设备通道中断") from exc

    async def _monitor(self, conn):
        if self.direct:
            return await self.direct.monitor()
        current = self.outgoing
        if current["shared_token"]:
            await asyncio.to_thread(self._restore_connected, current)
        closed = asyncio.create_task(conn.wait_closed())
        try:
            while not (await asyncio.wait([closed], timeout=4))[0]:
                revision = current["connection"]
                program = current.get("program_token")
                info = await self._ping(current["peer"])
                with self.lock:
                    current["board"] = info["board"]
                    token = current["shared_token"]
                    if token:
                        # A delayed ping may beat the periodic prune tick after
                        # sleep. Never revive a share or grants bound to it.
                        now = time.monotonic()
                        if token not in self.sessions or self.sessions[token]["until"] <= now:
                            self._drop(token)
                            raise ConnectionError("设备共享已过期")
                        self.sessions[token]["until"] = now + LEASE
                    if program and current["connection"] == revision and not current.get("program_busy"):
                        if (program in self.sessions and self.sessions[program]["until"] > time.monotonic()
                                and info.get("program_id") == revision):
                            self.sessions[program]["until"] = time.monotonic() + LEASE
                        else:
                            self._drop(current.pop("program_token"))
                            current.pop("forward").close()
                            current.update(connection=secrets.token_hex(12),
                                           program_message="受限通道已失效。请重新开启，核对已记住的授权。")
        finally:
            closed.cancel()
            if not conn.is_closed():
                with contextlib.suppress(Fault, asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.to_thread(call, current["peer"], "peer.leave", {}), 1)

    def close(self):
        self.program_bridge.close()
        self.backend.programs.clear()
        super().close()
        with self.lock:
            for token in list(self.sessions):
                self._drop(token)
            listener, self.listener = self.listener, None
        if listener:
            listener.shutdown()
            listener.server_close()
