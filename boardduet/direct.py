"""One desktop, one authenticated SSH transport. No Linux BoardDuet listener.

The desktop owns tickets. The remote login gets a private, session-bound
Unix socket per grant; it never receives desktop credentials or a TCP port.
"""
import asyncio
import base64
import concurrent.futures
import contextlib
import json
import re
import secrets
import shlex
import socket
import threading
import time

import asyncssh

from boardduet import firmware, pgs
from boardduet.core import ROOT, Fault, require
from boardduet.pairing import client_program
from boardduet.program_bridge import invoke_program
from boardduet.program_memory import identity, valid_checkout

LEASE = 25
LIMIT = 1024**2


def session_command():
    # Constant script; no browser input is interpolated in the SSH command.
    source = (ROOT / "boardduet/ssh_session.py").read_text(encoding="utf-8")
    return "python3 -I -B -u -c " + shlex.quote(source)


async def _pipe(reader, writer):
    while True:
        data = await reader.read(65536)
        if not data:
            return
        writer.write(data)
        await writer.drain()


async def _attach(web, request, reader, writer):
    # Project uses a blocking socket from the HTTP worker. Adapt the SSH
    # stream without exposing a listening address or blocking the SSH loop.
    local, other = socket.socketpair()
    with local, other:
        await asyncio.to_thread(web.attach, local, request)
        local.close()  # WebGrant owns its duplicate.
        incoming, outgoing = await asyncio.open_connection(sock=other)
        tasks = [asyncio.create_task(_pipe(reader, outgoing)), asyncio.create_task(_pipe(incoming, writer))]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            outgoing.close()


async def _request(reader):
    data = bytearray()
    while len(data) <= LIMIT:
        part = await reader.read(min(65536, LIMIT+1-len(data)))
        if not part:
            break
        data.extend(part)
        if b"\n" in part:
            break
    require(len(data) <= LIMIT and data.endswith(b"\n"), "BAD_SIZE", "程序请求不完整或过大")
    request = json.loads(data)
    require(isinstance(request, dict), "BAD_INPUT", "无效的程序请求")
    return request


class DirectSession:
    def __init__(self, board, conn, host):
        self.board, self.conn, self.host = board, conn, host
        self.loop = asyncio.get_running_loop()
        self.tag = secrets.token_hex(12)
        self.target = "program-" + secrets.token_hex(32)
        self.parent = {"until": time.monotonic() + LEASE}
        self.control = asyncio.Lock()
        self.checkout_lock = asyncio.Lock()
        self.autorestore = False
        self.routes = {}
        self.lock = threading.Lock()
        self.process = None
        self.channels = set()
        self.closed = False
        self.forward_error = ""

    def live(self):
        return not self.closed and not self.conn.is_closed() and self.parent["until"] > time.monotonic()

    def check(self):
        require(self.live(), "STATION_OFFLINE", "直连会话已结束，请重新连接并授权")

    def invalidate(self):
        self.closed = True
        self.parent["until"] = 0
        self.board.prune_plans()

    async def start(self):
        self.process = await self.conn.create_process(session_command(), encoding="utf-8", stderr=asyncssh.DEVNULL)
        try:
            data = json.loads(await asyncio.wait_for(self.process.stdout.readline(), 10))
        except (ValueError, asyncio.TimeoutError) as exc:
            raise Fault("NO_COMPILER", "请使用支持 SSH 命令的 Linux 普通账户和 Python 3.10+") from exc
        require(isinstance(data, dict), "NO_COMPILER", "无法核对 SSH 登录账户")
        self.user, self.uid = data.get("user"), data.get("uid")
        require(isinstance(self.user, str) and re.fullmatch(r"[\w.-]{1,64}", self.user)
                and type(self.uid) is int and self.uid not in (0, 65534) and 0 < self.uid < 2**32-1,
                "UNSAFE_ACCOUNT", "直连需要 Linux 普通账户及 Python 3.10+，不能使用 root 或匿名账户")
        require(self.conn.get_extra_info("username") == self.user,
                "WRONG_ACCOUNT", "SSH 登录账户与实际运行账户不一致，请核对编译机")
        await self.command("init", client=base64.b64encode(client_program()).decode())

    async def command(self, op, **params):
        # Serialize the helper's stdin/response pairs. An interrupted response
        # makes the entire channel ambiguous; do not reuse it for another grant.
        async with self.control:
            self.check()
            try:
                self.process.stdin.write(json.dumps(dict(op=op, **params)) + "\n")
                await self.process.stdin.drain()
                data = json.loads(await asyncio.wait_for(self.process.stdout.readline(), 10))
                if not isinstance(data, dict):
                    raise ValueError
            except asyncio.CancelledError:
                self.invalidate()
                raise
            except (ValueError, OSError, asyncssh.Error, asyncio.TimeoutError) as exc:
                self.invalidate()
                raise Fault("STATION_OFFLINE", "编译机通道中断，请检查 SSH 和临时目录权限") from exc
            self.check()
            if data.get("code"):
                if data["code"] == "PROJECT_CHANGED":
                    raise Fault("PROJECT_CHANGED", "原项目目录已被替换，请重新选择并核对")
                if data["code"] == "CLI_MISSING":
                    raise Fault("CLI_MISSING", "当前目录不是可用的 EScreen 工程，请选择包含 tools/escreen 的目录")
                if data["code"] == "PROJECT_EXISTS":
                    raise Fault("PROJECT_EXISTS", "已接入同名工程，请选择当前项目或重新申请")
                raise Fault("PROJECT_OFFLINE", "项目未能接入，请检查目录、权限及授权状态")
            return data

    def run(self, operation, *args, wait=35):
        self.check()
        work = operation(*args)
        try:
            future = asyncio.run_coroutine_threadsafe(work, self.loop)
        except RuntimeError as exc:
            work.close()
            raise Fault("STATION_OFFLINE", "编译机已断开") from exc
        try:
            result = future.result(timeout=wait)
        except (concurrent.futures.CancelledError, concurrent.futures.TimeoutError, OSError, asyncssh.Error) as exc:
            future.cancel()
            self.invalidate()
            raise Fault("STATION_OFFLINE", "直连请求中断，请重新核对连接和授权") from exc
        self.check()
        return result

    def status(self):
        return dict(mode="program", direct=True, connection=self.tag, user=self.user, uid=self.uid,
                    screen=True, deploy=True, pgs=True, profiles=True, busy=False, message=self.forward_error)

    async def forward(self, web, reader, writer):
        # Bound both idle channels and input size before dispatching hardware.
        if len(self.channels) >= 32 or not self.live() or web.closed:
            writer.close()
            return
        task = asyncio.current_task()
        self.channels.add(task)
        try:
            writer.write(b"1")
            try:
                req = await asyncio.wait_for(_request(reader), 8)
                self.check()
                if req.get("action") == "web.attach":
                    await _attach(web, req, reader, writer)
                    return
                reply = await asyncio.to_thread(invoke_program, web, req)
            except Fault as exc:
                reply = dict(v=1, ok=False, code=exc.code, error=str(exc), retryable=exc.retry)
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError, asyncio.TimeoutError):
                reply = dict(v=1, ok=False, code="BAD_REQUEST", error="请核对程序请求")
            except Exception as exc:
                # A failed device operation must not tear down the SSH transport
                # or expose host diagnostics, paths or grant tickets to a caller.
                self.board.journal.add("error", f"直连程序请求失败 · {type(exc).__name__}")
                reply = dict(v=1, ok=False, code="OPERATION_FAILED", error="请核对接板端记录，不要自动重试")
            if self.live() and not web.closed:
                writer.write(json.dumps(reply).encode()+b"\n")
                await writer.drain()
        except (OSError, asyncssh.Error):
            pass
        finally:
            self.channels.discard(task)
            writer.close()

    async def restore(self):
        """Issue new tickets. Only the saved, verified checkout may follow them."""
        self.autorestore = True
        decisions = await asyncio.to_thread(self.board.programs.restorable, self.parent["issuer"])
        for row in decisions:
            if (row["user"], row["uid"]) != (self.user, self.uid):
                continue
            try:
                await self.request(dict(row, connection=self.tag), restore=row["id"])
            except Fault as exc:
                self.check()
                self.board.journal.add("error", f"直连程序授权未恢复 · {exc.code}")
        for key in list(self.routes):
            await self.restore_checkout(key)

    async def restore_checkout(self, key):
        async with self.checkout_lock:
            if key not in self.routes:
                return
            web = self.routes[key][0]
            try:
                row = await asyncio.to_thread(self.board.programs.approval, key, self.parent)
                expected = row.get("checkout")
                if not expected:
                    return
                with web.lock:
                    if any(p.remembered and p.checkout == expected for p in web.projects.values()):
                        return
                await self._attach(web, key, expected["root"], expected)
                self.board.journal.add("system", "已恢复可信项目，等待重新检查设备")
            except Fault as exc:
                self.check()
                if exc.code != "GRANT_EXPIRED" and web.info.get("restore_error") != exc.code:
                    web.info["restore_error"] = exc.code
                    self.board.journal.add("error", f"可信项目暂未恢复 · {exc.code}")

    async def request(self, p, *, restore=None):
        require(p["user"] == self.user and p["connection"] == self.tag, "WRONG_ACCOUNT", "只能授权当前 SSH 登录账户")
        params = dict(board=p["board"], user=self.user, uid=self.uid, scope=p["scope"], minutes=p["minutes"])
        issued = await asyncio.to_thread(self.board.programs.open, params, self.host, self.parent, direct=True, restore=restore)
        info = issued["info"]
        key = info["id"]
        auth = dict(id=key, ticket=issued["ticket"])
        handle = f"{self.uid}:{key}"

        def verify():
            self.check()
            return self.board.programs.rpc("program.check", auth, self.parent)

        def invoke(req, preview):
            self.check()
            return self.board.programs.rpc("program.invoke", dict(auth, request=req, preview=preview), self.parent)

        web = pgs.WebGrant(dict(info, handle=handle), self.target, self, verify, invoke)
        listener = None
        try:
            await self.command("create", id=key, target=self.target, board=params["board"])
            path = f"/tmp/boardduet-{self.uid}-{key}/rpc"
            try:
                listener = await asyncio.wait_for(self.conn.start_unix_server(
                    lambda: lambda r, w: self.forward(web, r, w), path, encoding=None), 10)
            except (OSError, asyncssh.ChannelListenError, asyncssh.Error, asyncio.TimeoutError) as exc:
                self.forward_error = "SSH 已连接，但设备回程未建立。请检查 Linux 的 Unix 套接字转发权限。"
                raise Fault("BAD_FORWARD", self.forward_error) from exc
            await self.command("verify", id=key)
            self.forward_error = ""
            result = await asyncio.to_thread(self.board.programs.handoff, params,
                                             dict(id=key, handle=handle, target=self.target), self.parent,
                                             target=self.target)
            self.check()
            web.info.update(result)
            with self.lock:
                self.routes[key] = (web, listener)
            return result
        except BaseException:
            if listener:
                listener.close()
            web.close()
            with contextlib.suppress(Fault):
                await asyncio.to_thread(self.board.programs.rpc, "program.release", auth, self.parent)
            if self.live():
                with contextlib.suppress(Fault):
                    await self.command("drop", id=key)
            raise

    def projects(self, p=None, recipient=None):
        self.check()
        with self.lock:
            routes = dict(self.routes)
        if p is None:
            return [web.summary() for web, _ in routes.values()]
        require(p["grant"] in routes, "GRANT_EXPIRED", "请重新选择已批准的程序")
        result = routes[p["grant"]][0].check(p, recipient)
        self.check()
        return result

    async def attach(self, p):
        async with self.checkout_lock:
            web = self.route(p)
            path = str(firmware.directory_path(p["folder"], remote=True))
            return await self._attach(web, p["grant"], path)

    def route(self, p):
        require(p["target"] == self.target and p["board"] == self.board.cfg["board"]
                and p["grant"] in self.routes, "TARGET_CHANGED", "目标或授权已改变")
        return self.routes[p["grant"]][0]

    async def _attach(self, web, key, path, expected=None):
        await asyncio.to_thread(web.approved)
        result = await self.command("attach", id=key, folder=path, expected=expected)
        checkout = result.pop("checkout", None)
        require(valid_checkout(checkout) and (expected is None or checkout == expected),
                "PROJECT_CHANGED", "未能确认原项目目录")
        root = str(firmware.directory_path(checkout["root"], remote=True))
        await asyncio.to_thread(web.approved)
        with web.lock:
            project = web.projects.get(result["project"])
            require(project, "PROJECT_OFFLINE", "工程未成功接入")
        try:
            if expected:
                row = await asyncio.to_thread(self.board.programs.approval, key, self.parent)
                require(row.get("checkout") == expected, "PROJECT_CHANGED", "项目选择已变化")
            else:
                row = await asyncio.to_thread(self.board.programs.approval, key, self.parent, checkout=checkout)
            alias = identity("entry", row["id"], root, checkout["device"], checkout["inode"])[:32]
            published = await self.command("publish", id=key, entry=alias, project=project.id, checkout=checkout)
        except BaseException:
            project.close()
            raise
        with web.lock:
            for other in web.projects.values():
                other.remembered = other is project
            project.sim_folder, project.checkout = root, checkout
            project.entry = alias if published.get("entry") == alias else ""
            web.info["checkout_saved"] = True
            web.info.pop("restore_error", None)
        return result

    async def forget_checkout(self, p):
        async with self.checkout_lock:
            web = self.route(p)
            await asyncio.to_thread(web.approved)
            with web.lock:
                active = next((pr for pr in web.projects.values() if pr.remembered), None)
                require((active.id if active else "") == p["project"], "PROJECT_CHANGED", "项目选择已变化")
                require(not active or not active.busy.locked(), "CHECK_BUSY", "请等待项目操作结束")
            await asyncio.to_thread(self.board.programs.approval, p["grant"], self.parent, checkout=None)
            await self.command("unpublish", id=p["grant"])
            with web.lock:
                web.info.pop("restore_error", None)
                web.info.pop("checkout_saved", None)
                if active:
                    active.close()
            return {}

    async def monitor(self):
        ping = time.monotonic()
        recover = ping + 8
        recovery = None
        while self.live():
            if self.process.stdout.at_eof():
                break
            if time.monotonic() >= ping:
                try:
                    data = await self.command("ping", active=list(self.routes))
                except Fault as exc:
                    raise ConnectionError("SSH 会话中断，原授权已结束") from exc
                self.check()
                require(data.get("uid") == self.uid, "WRONG_ACCOUNT", "SSH 账户已改变")
                self.parent["until"] = time.monotonic() + LEASE
                ping = time.monotonic() + 6
            if self.autorestore and time.monotonic() >= recover and (not recovery or recovery.done()):
                if recovery:
                    recovery.result()
                recovery = asyncio.create_task(self.restore())
                self.channels.add(recovery)
                recovery.add_done_callback(self.channels.discard)
                recover = time.monotonic() + 8
            for key in list(self.routes):
                if key not in self.board.programs.grants:
                    with self.lock:
                        web, listener = self.routes.pop(key)
                    listener.close()
                    web.close()
                    await self.command("drop", id=key)
                else:
                    await asyncio.to_thread(self.routes[key][0].prune)
            await asyncio.sleep(.4)
        raise ConnectionError("直连会话已断开，原授权已失效")

    async def close(self):
        self.invalidate()
        with self.lock:
            routes, self.routes = self.routes, {}
        for web, listener in routes.values():
            listener.close()
            web.close()
        for task in list(self.channels):
            task.cancel()
        if self.process:
            with contextlib.suppress(OSError, asyncssh.Error, asyncio.TimeoutError):
                self.process.stdin.write_eof()
                await asyncio.wait_for(self.process.wait_closed(), 2)
