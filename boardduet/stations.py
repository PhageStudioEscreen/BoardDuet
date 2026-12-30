"""Device-only routes between workstations. No CLI installation or public listener."""
import asyncio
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

from boardduet.agent_link import SSHConnection, probe, settings
from boardduet.core import Fault, atomic_json, digest, ordered, require
from boardduet.pairing import COMMAND, profile
from rkctl_remote import Client, ReplyError

LOOPBACK = "127.0.0.1"
LEASE = 18


def options(p):
    base = settings({"host": p["host"], "port": p.get("port")})
    return dict(host=base["host"], port=base["port"], auto=p.get("auto") is True,
                share=p.get("share") is True)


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

    def __init__(self, backend):
        super().__init__(backend)
        self.file = backend.state / "station.json"
        self.host = socket.gethostname()
        self.listener = None
        self.sessions = {}
        self.outgoing = None
        if self.file.is_file():
            try:
                cfg = json.loads(self.file.read_text("utf-8"))
                self.saved = dict(options(cfg), key=cfg["key"], fingerprint=cfg["fingerprint"])
                if cfg.get("firmware_dir"):
                    self.saved["firmware_dir"] = cfg["firmware_dir"]
            except (OSError, ValueError, KeyError, TypeError, Fault):
                self.message = "请重新填写服务器连接"

    def restore(self):
        if self.saved.get("auto"):
            self.start(self.saved, None)

    def _drop(self, token):
        entry = self.sessions.pop(token, None)
        if entry:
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

    def _routes(self):
        self.prune()
        routes = {}
        for s in self.sessions.values():
            if s.get("peer") and s.get("ready"):
                routes["shared-" + s["peer"]["pin"]] = s
        if self.outgoing and self.phase == "online":
            routes["server-" + self.outgoing["peer"]["pin"]] = self.outgoing
        return routes

    def status(self):
        with self.lock:
            routes = self._routes()
            return dict(phase=self.phase, message=self.message, busy=bool(self.thread and self.thread.is_alive()),
                        saved={k: v for k, v in self.saved.items() if k != "key"},
                        local=self.backend.cfg["board"], host=self.host,
                        clients=[s["name"] for s in self.sessions.values() if s["role"] == "server" and s.get("ready")],
                        devices=[dict(id=k, name=s["name"], board=s["board"]) for k, s in routes.items()])

    def peer(self, target):
        with self.lock:
            route = self._routes().get(target)
            require(route, "STATION_OFFLINE", "远程设备已离线，未切换至本机")
            return route["peer"]

    def route(self, target, action, params, session):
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
                return dict(board=self.backend.cfg["board"], name=self.host)
            role = access["role"]
        if action == "peer.live":
            cursor = p.get("after")
            journal = self.backend.journal
            with journal.lock:
                require(not closing.is_set(), "STOPPING", "工作台已退出")
                if cursor is not None and cursor > journal.cursor():
                    cursor = None
            return journal.live(cursor, closing=closing)
        return self.backend.dispatch(action, p, session=session, peer=role, peer_tag=access["tag"])

    def dispatch(self, action, p):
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
            super().stop()
            # Stop granting reverse access immediately, including during SSH teardown.
            for key, entry in list(self.sessions.items()):
                if entry["role"] == "shared":
                    self._drop(key)

    def _detach(self, token):
        with self.lock:
            self._drop(token)
            self.outgoing = None

    async def _setup(self, stack, conn, cfg, install, replace):
        share = None
        if cfg["share"]:
            share = self._issue("shared", cfg["host"], "")
            stack.callback(self._detach, share["token"])
            reverse = await conn.forward_remote_port(LOOPBACK, 0, LOOPBACK, share["port"])
            share["port"] = reverse.get_port()
            ports = await conn.run(COMMAND + "ports", input=json.dumps([share["port"]]), timeout=10)
            require(ports.exit_status == 0, "BAD_FORWARD", "服务器必须允许仅回环的 SSH 转发")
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
            self.outgoing = dict(peer=peer, name=cfg["host"], board=info["board"],
                                 shared_token=share["token"] if share else None)

    async def _ping(self, peer):
        try:
            return await asyncio.to_thread(call, peer, "peer.ping", {"label": self.backend.cfg["board"]})
        except Fault as exc:
            raise ConnectionError("服务器设备通道中断") from exc

    async def _monitor(self, conn):
        current = self.outgoing
        closed = asyncio.create_task(conn.wait_closed())
        try:
            while not (await asyncio.wait([closed], timeout=4))[0]:
                info = await self._ping(current["peer"])
                with self.lock:
                    current["board"] = info["board"]
                    token = current["shared_token"]
                    if token:
                        if token not in self.sessions:
                            raise ConnectionError("设备共享已过期")
                        self.sessions[token]["until"] = time.monotonic() + LEASE
        finally:
            closed.cancel()
            if not conn.is_closed():
                with contextlib.suppress(Fault, asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.to_thread(call, current["peer"], "peer.leave", {}), 1)

    def close(self):
        super().close()
        with self.lock:
            for token in list(self.sessions):
                self._drop(token)
            listener, self.listener = self.listener, None
        if listener:
            listener.shutdown()
            listener.server_close()
