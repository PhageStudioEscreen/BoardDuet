"""Linux broker. Only this trusted process can use the station connection and grant ticket."""
import contextlib
import json
import os
import socket
import stat
import sys
import threading
import time

from boardduet import access
from boardduet.core import Fault, require
from boardduet.pgs import WEB_SESSION, WebGrant
from boardduet.programs import MAX_GRANTS
from rkctl_remote import peer_uid, program_socket


def private_state(state):
    for path, expected in ((state, stat.S_ISDIR), (state / "local.json", stat.S_ISREG)):
        try:
            info = path.lstat()
        except OSError as exc:
            raise Fault("UNSAFE_STATE", "无法核对工作台管理凭据") from exc
        require(expected(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                "UNSAFE_STATE", "请确保管理目录及管理凭据仅工作台账户可读写")


def program_uid(user):
    require(sys.platform == "linux" and hasattr(socket, "SO_PEERCRED"),
            "UNSUPPORTED", "请在 Linux 编译端申请程序授权")
    import pwd
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError as exc:
        raise Fault("UNKNOWN_ACCOUNT", "请指定已有的独立 Linux 账户") from exc
    require(uid not in (os.geteuid(), 0, 65534), "UNSAFE_ACCOUNT", "不能使用工作台自身、root 或匿名账户")
    return uid


class ProgramBridge:
    """One session-bound Unix socket per grant. No network listener or saved secret."""

    def __init__(self, state):
        self.state = state
        self.lock = threading.Lock()
        self.sockets = {}
        self.web = {}
        self.rejected = {}
        self.closing = threading.Event()

    def request(self, p, send, *, peer=None):
        require(set(p) <= {"target", "board", "user", "minutes", "scope"},
                "BAD_INPUT", "请只指定工作台、设备、账户、范围和有效期")
        uid = program_uid(p["user"])
        private_state(self.state)
        params = dict(user=p["user"], uid=uid, board=p["board"],
                      minutes=access.grant_minutes(p.get("minutes", 0)), scope=p.get("scope", access.DEFAULT))
        with self.lock:
            require(not self.closing.is_set() and len(self.sockets) < MAX_GRANTS,
                    "TOO_MANY", "程序入口已关闭或已达到上限")
        # No bridge lock across the SSH round trip. A failed local bind must
        # not leave an actionable orphan request on the physical workstation.
        issued = send("program.open", params)
        info = issued["info"]
        auth = dict(id=info["id"], ticket=issued["ticket"])
        try:
            require(all(info[k] == v for k, v in params.items()), "TARGET_CHANGED", "接板端申请不匹配")
            handle = f"{os.geteuid()}:{info['id']}"
            path = program_socket(handle)
            with self.lock:
                require(not self.closing.is_set() and len(self.sockets) < MAX_GRANTS,
                        "TOO_MANY", "程序入口已关闭或已达到上限")
                path.parent.mkdir(mode=0o700)
                server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sockets[server] = path
                try:
                    server.bind(str(path))
                    path.chmod(0o622)
                    server.listen(4)
                    server.settimeout(.5)
                    path.parent.chmod(0o711)
                    # Only the issuing broker knows the station ID in the compiler's
                    # namespace. Never ask the device (or the program) to supply it.
                    bound = dict(params, target=p["target"])

                    def verify():
                        private_state(self.state)
                        require(program_uid(bound["user"]) == uid, "UNSAFE_ACCOUNT", "程序账户已改变")
                        return send("program.check", auth)

                    def invoke(request, preview):
                        return send("program.invoke", dict(auth, request=request, preview=preview))

                    web = self.web[server] = WebGrant(dict(info, handle=handle), bound["target"], peer, verify, invoke)
                    threading.Thread(target=self.serve, daemon=True, args=(server, bound, send, auth, web)).start()
                except Exception:
                    self.cleanup(server)
                    raise
            return dict(info, handle=handle, target=p["target"])
        except Exception:
            with contextlib.suppress(Fault):
                send("program.release", auth)
            raise

    def serve(self, server, params, send, auth, web):
        # The physical workstation owns the absolute expiry (and may have
        # restored only the remainder of a term). Do not compare remote clocks.
        until = time.monotonic() + params["minutes"] * 60 if params["minutes"] else None
        check = time.monotonic() + 3
        try:
            while not self.closing.is_set() and (until is None or time.monotonic() < until):
                if time.monotonic() >= check:
                    # Reclaim idle sockets after a rejection, rebind or broken tunnel.
                    try:
                        web.refresh()
                    except Fault as exc:
                        if exc.code == "GRANT_REJECTED":
                            with self.lock:
                                if len(self.rejected) >= MAX_GRANTS:
                                    self.rejected.pop(next(iter(self.rejected)))
                                self.rejected[auth["id"]] = True
                        if exc.code in ("UNSAFE_STATE", "UNSAFE_ACCOUNT", "UNKNOWN_ACCOUNT"):
                            with contextlib.suppress(Fault):
                                send("program.release", auth)
                        break
                    check = time.monotonic() + (3 if web.projects or web.info["status"] == "pending" else 15)
                try:
                    client, _ = server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with client, contextlib.suppress(OSError):
                    client.settimeout(5)
                    if peer_uid(client) != params["uid"]:
                        client.sendall(b"0")
                        continue
                    client.sendall(b"1")
                    reply = self.reply(client, params, web)
                    if reply is None:
                        check = min(check, time.monotonic() + 3)
                        continue
                    code = reply.get("code")
                    invalid = code in ("UNSAFE_STATE", "UNSAFE_ACCOUNT", "UNKNOWN_ACCOUNT")
                    if invalid:
                        with contextlib.suppress(Fault):
                            send("program.release", auth)
                    with contextlib.suppress(OSError):
                        client.sendall(json.dumps(reply).encode() + b"\n")
                    del reply  # Do not retain frame/file bytes throughout the idle grant.
                    if invalid or code in ("GRANT_EXPIRED", "STATION_OFFLINE"):
                        break
        finally:
            with self.lock:
                self.cleanup(server)

    def reply(self, client, params, web):
        try:
            with client.makefile("rb") as stream:
                raw = stream.readline(1024**2 + 1)
            require(raw.endswith(b"\n") and len(raw) <= 1024**2, "BAD_SIZE", "程序请求不完整或过大")
            request = json.loads(raw)
            private_state(self.state)
            require(not self.closing.is_set() and program_uid(params["user"]) == params["uid"],
                    "UNSAFE_ACCOUNT", "程序账户已改变")
            if request.get("action") == "web.attach":
                web.attach(client, request)
                return None
            return invoke_program(web, request)
        except Fault as exc:
            return dict(v=1, ok=False, code=exc.code, error=str(exc), retryable=exc.retry)
        except Exception:
            # Do not disclose paths, RPC envelopes or the broker's own credentials.
            return dict(v=1, ok=False, code="BAD_REQUEST", error="程序请求失败，请检查参数和工作台状态")

    def decision(self, request_id):
        with self.lock:
            if request_id in self.rejected:
                return {"status": "rejected"}
            for web in self.web.values():
                if web.info["id"] == request_id:
                    return {"status": web.info["status"], "scope": web.info["scope"]}
        return {"status": "ended"}

    def projects(self, target, peer, check=None, recipient=None):
        with self.lock:
            routes = [g for g in self.web.values() if g.peer is peer and g.info["target"] == target]
        if check is None:
            return [g.summary() for g in routes]
        grant = next((g for g in routes if g.info["id"] == check["grant"]), None)
        require(grant, "GRANT_EXPIRED", "原授权已失效，请重新核对账户和接板电脑")
        return grant.check(check, recipient)

    def cleanup(self, server):
        web = self.web.pop(server, None)
        if web:
            web.close()
        path = self.sockets.pop(server, None)
        if path is None:
            return
        server.close()
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)
            path.parent.rmdir()

    def close(self):
        self.closing.set()
        with self.lock:
            for server in list(self.sockets):
                self.cleanup(server)


def invoke_program(web, request):
    """Both transports bind a single request to an existing grant, never ordinary RPC."""
    preview = None
    if request.get("action") == "preview.set":
        params = request.get("params")
        require(isinstance(params, dict), "BAD_INPUT", "请指定预览")
        with web.lock:
            key = params.get("project")
            if key == "" and len(web.projects) == 1:
                key = next(iter(web.projects))
            require(isinstance(key, str) and key in web.projects and web.projects[key].connected(),
                    "PROJECT_OFFLINE", "请先接入项目，多项目时使用 --project 指定编号")
            params["project"] = key
    if WEB_SESSION.fullmatch(str(request.get("session", ""))):
        if request.get("action") in ("screen.take", "deploy.list", "deploy.submit"):
            preview = web.preview_for(request)
        else:
            require(request.get("action") in ("doctor", "devices.list"), "DENIED", "网页检查只允许诊断和检测")
    result = web.invoke(request, preview)
    web.observe(request, result)
    return dict(v=1, ok=True, station=web.info["target"], board=web.info["board"],
                program_id=web.info["id"], session=request["session"], result=result)
