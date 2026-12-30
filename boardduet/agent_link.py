"""Managed SSH sessions for workstations, Agent tunnels and read-only SFTP."""
import asyncio
import base64
import concurrent.futures
import contextlib
import hashlib
import json
import re
import secrets
import threading
import time

from boardduet import firmware
from boardduet.core import SSH_RPC_PORT, SSH_WEB_PORT, Fault, atomic_json, require
from boardduet.pairing import COMMAND, activate, client_program, payload, profile


def settings(p):
    host = p["host"].strip()
    require(re.fullmatch(r"(?:[\w.][\w.-]{0,63}@)?[\w:][\w.:-]{0,252}", host),
            "BAD_HOST", "请填写 SSH 别名或 用户名@主机，端口请单独填写")
    port = int(p.get("port") or 0)
    rpc = int(p.get("rpc", SSH_RPC_PORT))
    web = int(p.get("web", SSH_WEB_PORT))
    require(0 <= port <= 65535 and 1 <= rpc <= 65535 and 1 <= web <= 65535 and rpc != web,
            "BAD_PORT", "端口须在 1–65535 范围，网页和 Agent 端口不能相同")
    return dict(host=host, port=port, rpc=rpc, web=web, auto=p.get("auto") is True)


def endpoint(cfg):
    user, _, host = cfg["host"].rpartition("@")
    return host, cfg["port"] or (), user or ()


async def probe(cfg):
    import asyncssh
    host, port, _ = endpoint(cfg)
    key = await asyncio.wait_for(asyncssh.get_server_host_key(host, port), 12)
    require(key, "NO_HOST_KEY", "服务器未提供 SSH 主机密钥")
    return dict(key=key.export_public_key().decode().strip(), fingerprint=key.get_fingerprint())


async def check_forward(conn, ports):
    """sshd may ignore a requested loopback bind. Check before publishing any credentials."""
    check = await conn.run(COMMAND + "ports", input=json.dumps(ports), timeout=10)
    require(check.exit_status == 0, "BAD_FORWARD",
            "未能确认反向端口仅监听服务器回环地址，请检查 SSH 转发权限和 GatewayPorts")


async def reverse_port(conn, local_port):
    """Allocate an ephemeral listener on the *existing*, host-key-verified SSH transport."""
    import asyncssh
    try:
        listener = await conn.forward_remote_port("127.0.0.1", 0, "127.0.0.1", local_port)
        try:
            await check_forward(conn, [listener.get_port()])
            return listener
        except BaseException:
            listener.close()
            raise
    except (OSError, asyncssh.ChannelListenError, asyncssh.Error, asyncio.TimeoutError) as exc:
        raise Fault("BAD_FORWARD", "无法分配反向端口，可能端口被占用或 SSH 禁止转发。未开启新通道。") from exc


class SSHConnection:
    """Common SSH lifecycle; setup and online monitoring depend on the connection type."""
    def __init__(self, backend):
        self.backend = backend
        self.lock = threading.RLock()
        self.task = None
        self.connection = None
        self.sftp_state = "untested"
        self.guest = None
        self.thread = None
        self.stopping = False
        self.code = ""
        self.saved = {}
        self.phase, self.message = "idle", "未连接"

    def update(self, phase, message):
        with self.lock:
            self.phase, self.message = phase, message

    def start(self, cfg, password, install=False, replace=False):
        with self.lock:
            require(not self.backend.stopping and not (self.thread and self.thread.is_alive()),
                    "LINK_BUSY", "请先断开当前连接")
            self.stopping = False
            self.update("connecting", "正在连接 SSH…")
            self.thread = threading.Thread(target=self._worker,
                args=(cfg, install, replace, password or None), daemon=True)
            self.thread.start()
            return self.status()

    def stop(self):
        # Don't join while holding the lock. A cancelled attempt cannot commit after stop().
        with self.lock:
            self.stopping = True
            self.code = ""
            if self.guest:
                self.guest.secret = ""
            if self.task and not self.task.done():
                with contextlib.suppress(RuntimeError):
                    self.task.get_loop().call_soon_threadsafe(self.task.cancel)
            self.update("idle", "已断开")

    def close(self):
        self.stop()
        if self.thread:
            self.thread.join(timeout=5)

    def _worker(self, *args):
        try:
            asyncio.run(self._maintain(*args))
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            with self.lock:
                if not self.stopping:
                    self.update("error", str(exc) or type(exc).__name__)
        finally:
            with self.lock:
                self.code = ""
                self.task = self.guest = None
                if self.stopping:
                    self.update("idle", "已断开")

    async def _maintain(self, cfg, install, replace, password):
        import asyncssh
        host, port, user = endpoint(cfg)
        key = asyncssh.import_public_key(cfg["key"])
        with self.lock:
            if self.stopping:
                return
            self.task = asyncio.current_task()
            self.code = secrets.token_urlsafe(18)
        delay = 2
        retry = not install and bool(self.saved)
        while not self.stopping:
            try:
                options = {}
                if cfg.get("direct") and self.saved.get("dedicated") and all(
                        self.saved.get(k) == cfg[k] for k in ("host", "port", "fingerprint")):
                    from boardduet.ssh_identity import key_path
                    path = key_path(self.backend.state, cfg)
                    if path.is_file():
                        options["client_keys"] = [str(path)]
                        cfg["dedicated"] = True
                async with asyncssh.connect(host, port, username=user, password=password, **options,
                        known_hosts=([key], [], []), agent_forwarding=False, connect_timeout=15,
                        keepalive_interval=15, keepalive_count_max=3) as conn:
                    async with contextlib.AsyncExitStack() as stack:
                        await asyncio.wait_for(self._setup(stack, conn, cfg, install, replace), 45)
                        install, retry, delay = False, True, 2
                        self.connection = conn
                        self.sftp_state = "untested"
                        stack.callback(setattr, self, "connection", None)
                        self.update("online", "已连接 · 自动保活")
                        self.backend.journal.add("system", "SSH 服务器已连接")
                        await self._monitor(conn)
                        raise ConnectionError("SSH 连接中断")
            except asyncssh.HostKeyNotVerifiable as exc:
                raise Fault("HOST_CHANGED", "SSH 主机指纹已改变，连接已停止。请核对服务器身份，不要覆盖原配对。") from exc
            except asyncssh.PermissionDenied as exc:
                raise Fault("SSH_LOGIN", "SSH 登录失败，请检查用户名、密码或 SSH 密钥") from exc
            except (OSError, asyncio.TimeoutError, asyncssh.Error) as exc:
                if not retry:
                    raise Fault("SSH_FAILED", f"连接失败：{exc or '超时'}，请检查主机和转发端口") from exc
                self.update("retrying", f"{exc or '连接超时'} · {delay} 秒后重连")
                await asyncio.sleep(delay)
                delay = min(60, delay * 2)

    async def _monitor(self, conn):
        await conn.wait_closed()

    def usable(self):
        return True

    def source_status(self):
        with self.lock:
            saved = {key: self.saved[key] for key in ("host", "port", "fingerprint", "firmware_dir")
                     if key in self.saved}
            return dict(id=self.source_id, saved=saved, phase=self.phase if self.usable() else "idle",
                        sftp=self.sftp_state if self.phase == "online" else "untested",
                        message=self.message, busy=bool(self.thread and self.thread.is_alive()))

    def save_endpoint(self, cfg):
        if self.saved.get("firmware_dir") and all(
                cfg[k] == self.saved[k] for k in ("host", "port", "fingerprint")):
            cfg["firmware_dir"] = self.saved["firmware_dir"]
        self._save(cfg)

    def _save(self, cfg):
        if self.saved != cfg:
            atomic_json(self.file, cfg)
            self.saved = cfg.copy()

    def firmware(self, p, parts=(), destination=None, *, browse=False, relay=False):
        import asyncssh

        folder = p.get("folder", "")
        if not browse:
            firmware.directory_path(folder, remote=True)
        with self.lock:
            conn = self.connection
            require(self.phase == "online" and conn and not self.stopping and self.usable(),
                    "OFFLINE", "请先连接所选固件服务器")
            server = [self.saved[k] for k in ("host", "port", "fingerprint")]
            require(p.get("server") == server, "SOURCE_CHANGED", "编译服务器已更换，请重新扫描")
            if browse:
                work = firmware.remote_folders(conn, folder)
            else:
                work = firmware.fetch(conn, [self.source_id, *server], folder, p["mode"], parts,
                                      p.get("version"), destination, relay=relay)
            future = asyncio.run_coroutine_threadsafe(asyncio.wait_for(work, 30 if browse else 3600),
                                                      self.task.get_loop())
        try:
            result = future.result()
        except (asyncssh.Error, OSError, asyncio.TimeoutError, concurrent.futures.CancelledError) as exc:
            with self.lock:
                if self.connection is conn:
                    self.sftp_state = "error"
            if browse:
                raise Fault("SFTP_FAILED", "无法打开服务器目录，请检查 SFTP 连接、路径和读取权限") from exc
            raise Fault("SFTP_FAILED", f"读取固件失败，请检查 SFTP、目录和连接：{exc or '连接中断或超时'}") from exc
        with self.lock:
            require(self.connection is conn and not self.stopping, "OFFLINE", "编译服务器连接已改变，请重新扫描")
            self.sftp_state = "readable"
            if not browse and destination is None and self.saved.get("firmware_dir") != folder:
                self._save(dict(self.saved, firmware_dir=folder))
            return result


class FirmwareSSH(SSHConnection):
    """Optional SFTP-only login: no installed agent, remote command or forwarding."""
    source_id = "ssh"

    def __init__(self, backend):
        super().__init__(backend)
        self.file = backend.state / "sftp.json"
        if self.file.is_file():
            try:
                cfg = json.loads(self.file.read_text("utf-8"))
                self.saved = {k: cfg[k] for k in ("host", "port", "key", "fingerprint")}
                if cfg.get("firmware_dir"):
                    self.saved["firmware_dir"] = cfg["firmware_dir"]
            except (OSError, ValueError, KeyError, TypeError):
                self.message = "固件服务器配置无效，请重新连接"

    def status(self):
        return self.source_status()

    def dispatch(self, action, p):
        if action == "sftp.probe":
            try:
                return asyncio.run(probe(settings(p)))
            except asyncio.TimeoutError as exc:
                raise Fault("TIMEOUT", "SSH 检查超时，请核对服务器和端口") from exc
        with self.lock:
            if action in ("sftp.disconnect", "sftp.forget"):
                self.stop()
                if action == "sftp.forget":
                    self.file.unlink(missing_ok=True)
                    self.saved = {}
                return self.status()
            require(action == "sftp.connect", "BAD_ACTION", "未知固件连接操作")
            login = settings(p)
            cfg = dict(host=login["host"], port=login["port"])
            if p.get("key"):
                import asyncssh
                key = asyncssh.import_public_key(p["key"])
                cfg.update(key=key.export_public_key().decode().strip(), fingerprint=key.get_fingerprint())
            else:
                require(all(self.saved.get(k) == v for k, v in cfg.items()), "CHECK_HOST", "请先核对 SSH 指纹")
                cfg.update(key=self.saved["key"], fingerprint=self.saved["fingerprint"])
            return self.start(cfg, p.get("password"), install=True)

    async def _setup(self, stack, conn, cfg, install, replace):
        async with conn.start_sftp_client() as client:
            await client.realpath(".")
        with self.lock:
            if self.stopping:
                raise asyncio.CancelledError
            self.save_endpoint(cfg)


class Link(SSHConnection):
    """Paired Agent client and reverse tunnel."""
    source_id = "agent"

    def usable(self):
        return self.paired.is_file()

    def __init__(self, backend):
        super().__init__(backend)
        self.file = backend.state / "connection.json"
        self.paired = backend.state / "paired.json"
        self.client = None
        self.client_busy = False
        if self.file.is_file() and self.paired.is_file():
            try:
                cfg = json.loads(self.file.read_text("utf-8"))
                self.saved = dict(settings(cfg), key=cfg["key"], fingerprint=cfg["fingerprint"])
                if cfg.get("firmware_dir"):
                    self.saved["firmware_dir"] = cfg["firmware_dir"]
            except (OSError, ValueError, KeyError, TypeError, Fault):
                self.message = "连接配置无效，请重新配对"

    def status(self):
        with self.lock:
            client = self.client if self.phase == "online" else None
            return dict(phase=self.phase, message=self.message, paired=self.paired.is_file(),
                        client={k: v for k, v in client.items() if k != "sha256"} if client else None,
                        client_busy=self.client_busy,
                        saved={k: v for k, v in self.saved.items() if k != "key"},
                        busy=bool(self.thread and self.thread.is_alive()))

    async def _verify_client(self, conn, cfg, before=None):
        program = client_program()
        expected = hashlib.sha256(program).hexdigest()
        ports = [cfg["rpc"], cfg["web"]]
        op = "update-client" if before else "verify"
        data = (dict(ports=ports, before=before, after=expected, program=base64.b64encode(program).decode())
                if before else ports)
        result = await conn.run(COMMAND + op, input=json.dumps(data), timeout=25)
        if result.exit_status:
            if before and result.stderr.strip() == "Client changed":
                raise Fault("CLIENT_CHANGED", "远端文件有变化，未替换。请重新检查后再确认")
            raise Fault("VERIFY_FAILED", "客户端回连校验失败，请检查配对、Python 环境和 Agent 端口")
        try:
            info = json.loads(result.stdout)
            sha = info["sha256"]
            require(re.fullmatch("[0-9a-f]{64}", sha), "VERIFY_FAILED", "客户端摘要无效")
            require(not before or sha == expected, "CLIENT_CHANGED", "更新后文件已变化，请重新检查")
            current = sha == expected
            return dict(sha256=sha, current=current, notify=info["notify"] is True,
                        can_update=not current and info["replaceable"] is True,
                        check_id=secrets.token_hex(12), checked_at=time.time())
        except (TypeError, ValueError, KeyError) as exc:
            raise Fault("VERIFY_FAILED", "客户端检查结果异常，请重新检查") from exc

    def manage_client(self, update, p):
        """Run only on the verified Agent tunnel. Never accept a program or path from the page."""
        import asyncssh
        with self.lock:
            conn = self.connection
            require(self.phase == "online" and conn and self.usable() and not self.stopping,
                    "OFFLINE", "请先连接已配对的 Agent")
            require(not self.client_busy, "LINK_BUSY", "正在检查或更新客户端")
            if update:
                require(self.client and self.client["can_update"] and p.get("confirm") == self.client["check_id"],
                        "CONFIRM_REQUIRED", "请重新检查并确认本次客户端更新")
            before = self.client["sha256"] if update else None
            future = asyncio.run_coroutine_threadsafe(
                self._verify_client(conn, self.saved, before), self.task.get_loop())
            self.client_busy = True
        try:
            try:
                client = future.result(timeout=30)
            except (OSError, asyncio.TimeoutError, asyncssh.Error, concurrent.futures.CancelledError,
                    concurrent.futures.TimeoutError) as exc:
                future.cancel()
                raise Fault("SSH_FAILED", "通信中断，结果尚未确认。请重新连接并检查客户端") from exc
            with self.lock:
                require(self.connection is conn and not self.stopping, "OFFLINE", "连接已改变，请重新检查")
                self.client = client
        except Exception:
            with self.lock:
                if self.connection is conn:
                    self.client = None
            raise
        finally:
            with self.lock:
                self.client_busy = False
        if update:
            self.backend.journal.add("system", "Agent 客户端已更新，原配对已验证")
        return self.status()

    def restore(self):
        if self.saved.get("auto"):
            self.dispatch("link.connect", {})

    def dispatch(self, action, p):
        if action == "link.probe":
            try:
                return asyncio.run(probe(settings(p)))
            except asyncio.TimeoutError as exc:
                raise Fault("TIMEOUT", "SSH 检查超时，请核对主机和端口") from exc
        with self.lock:
            if action == "link.status":
                return self.status()
            if action == "link.code":
                require(self.phase == "online" and self.code, "OFFLINE", "请先连接服务器")
                return {"code": self.code}
            if action in ("link.disconnect", "link.revoke"):
                self.stop()
                if action == "link.revoke":
                    self.paired.unlink(missing_ok=True)
                    self.file.unlink(missing_ok=True)
                    self.saved = {}
                    self.backend.clear_access()
                    self.backend.journal.add("system", "已撤销远程配对与授权")
                elif self.saved:
                    self.saved["auto"] = False
                    atomic_json(self.file, self.saved)
                return self.status()
            require(action in ("link.pair", "link.connect"), "BAD_ACTION", "未知连接操作")
            require(not self.backend.stopping and not self.status()["busy"], "LINK_BUSY", "请先断开当前连接")
            if action == "link.pair":
                cfg = settings(p)
                import asyncssh
                key = asyncssh.import_public_key(p["key"])
                cfg.update(key=key.export_public_key().decode().strip(), fingerprint=key.get_fingerprint())
                install = not p.get("existing")
                if install:
                    require(not self.paired.exists() or p.get("replace") is True,
                            "ALREADY_PAIRED", "已有配对，请选择沿用或确认替换")
                else:
                    require(self.paired.is_file(), "NOT_PAIRED", "本机尚未配对")
            else:
                require(self.paired.is_file() and self.saved, "NOT_PAIRED", "请先配对")
                cfg = dict(self.saved, auto=p.get("auto", self.saved["auto"]) is True)
                install = False
            return self.start(cfg, p.get("password"), install, p.get("replace") is True)

    async def _setup(self, stack, conn, cfg, install, replace):
        import asyncssh
        from boardduet.server import Listener

        async def run(op, data=""):
            return await conn.run(COMMAND + op, input=data, timeout=20)

        if install and not replace:
            check = await run("check")
            require(not check.exit_status, "REMOTE_EXISTS",
                    "远端已有客户端，请确认替换" if "Existing rkctl" in check.stderr
                    else "远端需要可用的 Python 3.9+ 和 SSH 命令权限")
        client = profile(self.backend.state, cfg["rpc"]) if install else None
        for name in ("rpc", "web"):
            server = stack.enter_context(Listener(self.backend, 0, remote=True,
                                                 guest=cfg["web"] if name == "web" else None))
            if server.guest:
                self.guest = server
                server.secret = ""  # Unlock only after the authenticated round-trip succeeds.
            threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True).start()
            stack.callback(server.shutdown)
            stack.callback(setattr, server, "secret", "")
            try:
                await conn.forward_remote_port("127.0.0.1", cfg[name], "127.0.0.1", server.server_port)
            except (OSError, asyncssh.ChannelListenError) as exc:
                raise Fault("BAD_FORWARD", f"端口 {cfg[name]} 被占用或 SSH 禁止反向转发，请检查已有隧道") from exc
        await check_forward(conn, [cfg["rpc"], cfg["web"]])
        if install:
            self.update("connecting", "正在安装远端客户端…")
            result = await run("install" if replace else "create", payload(client))
            require(result.exit_status == 0, "INSTALL_FAILED", "安装失败，请检查远端 Python 版本、已有文件和目录权限")
            with self.lock:
                if self.stopping:
                    raise asyncio.CancelledError
                self.backend.clear_access()
                activate(self.backend.state, client)
                self._save(cfg)
        verified = await self._verify_client(conn, cfg)
        with self.lock:
            if self.stopping:
                raise asyncio.CancelledError
            self.save_endpoint(cfg)
            self.client = verified
            self.guest.secret = self.code
