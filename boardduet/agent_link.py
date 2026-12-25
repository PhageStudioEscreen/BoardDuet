"""One managed SSH connection, two restricted loopback forwards, no host shell API."""
import asyncio
import contextlib
import json
import re
import secrets
import threading

from boardduet.core import Fault, atomic_json, require
from boardduet.pairing import COMMAND, activate, payload, profile


def settings(p):
    host = p["host"].strip()
    require(re.fullmatch(r"(?:[\w.][\w.-]{0,63}@)?[\w:][\w.:-]{0,252}", host),
            "BAD_HOST", "请填写 SSH 别名或 用户名@主机，端口请单独填写")
    port = int(p.get("port") or 0)
    rpc = int(p.get("rpc", 18766))
    web = int(p.get("web", 18765))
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


class SSHConnection:
    """Common SSH lifecycle; setup and online monitoring depend on the connection type."""
    def __init__(self, backend):
        self.backend = backend
        self.lock = threading.RLock()
        self.task = None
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
                async with asyncssh.connect(host, port, username=user, password=password,
                        known_hosts=([key], [], []), agent_forwarding=False, connect_timeout=15,
                        keepalive_interval=15, keepalive_count_max=3) as conn:
                    async with contextlib.AsyncExitStack() as stack:
                        await asyncio.wait_for(self._setup(stack, conn, cfg, install, replace), 45)
                        install, retry, delay = False, True, 2
                        self.update("online", "已连接 · 自动保活")
                        self.backend.journal.add("system", "SSH 服务器已连接")
                        await self._monitor(conn)
                        raise ConnectionError("SSH 连接中断")
            except asyncssh.HostKeyNotVerifiable as exc:
                raise Fault("HOST_CHANGED", "SSH 主机指纹已改变，请核对服务器后重新配对") from exc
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


class Link(SSHConnection):
    """Optional legacy Agent installation and reverse tunnel."""
    def __init__(self, backend):
        super().__init__(backend)
        self.file = backend.state / "connection.json"
        self.paired = backend.state / "paired.json"
        if self.file.is_file() and self.paired.is_file():
            try:
                cfg = json.loads(self.file.read_text("utf-8"))
                self.saved = dict(settings(cfg), key=cfg["key"], fingerprint=cfg["fingerprint"])
            except (OSError, ValueError, KeyError, TypeError, Fault):
                self.message = "连接配置无效，请重新配对"

    def status(self):
        with self.lock:
            return dict(phase=self.phase, message=self.message, paired=self.paired.is_file(),
                        saved={k: v for k, v in self.saved.items() if k != "key"},
                        busy=bool(self.thread and self.thread.is_alive()))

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
            await conn.forward_remote_port("127.0.0.1", cfg[name], "127.0.0.1", server.server_port)
        ports = json.dumps([cfg["rpc"], cfg["web"]])
        check = await run("ports", ports)
        require(check.exit_status == 0, "BAD_FORWARD",
                "反向端口未正确绑定到服务器回环地址，请检查 SSH 的 GatewayPorts 设置")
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
        result = await run("verify", ports)
        require(result.exit_status == 0 and result.stdout.strip() == "RK_BENCH_OK", "VERIFY_FAILED",
                "远端回连校验失败，请检查配对、Python 和 Agent 端口")
        with self.lock:
            if self.stopping:
                raise asyncio.CancelledError
            self._save(cfg)
            self.guest.secret = self.code

    def _save(self, cfg):
        if self.saved != cfg:
            atomic_json(self.file, cfg)
            self.saved = cfg.copy()
