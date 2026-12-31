"""Local workstation UI plus optional, separately authenticated RPC listener."""
import contextlib
import errno
import hashlib
import hmac
import json
import secrets
import socket
import ssl
import sys
import tempfile
import threading
import time
import webbrowser
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from boardduet import backups, firmware_settings, mirror, simulator, updater
from boardduet.agent_link import FirmwareSSH, Link
from boardduet.backend import Backend
from boardduet import official_apps
from boardduet.device_apps import DeviceApps
from boardduet.simple import Simple
from boardduet.core import ROOT, SSH_RPC_PORT, TOOL_DIRS, USB_SUPPORT, WEB_PORT, Fault, atomic_json, instance_lock, require
from boardduet.pairing import client_program, profile
from boardduet.stations import Stations
from boardduet.updates import VERSION, check_update
from boardduet.development import Development
from boardduet.publisher import Publisher
from boardduet.connectivity import NetworkLatency
from boardduet.web_assets import WEB_FILES
from boardduet.access import grant_minutes
from boardduet.developer_identity import DeveloperIdentity
from boardduet.web_auth import DEFAULT_REMEMBER, MAX_COOKIE_SECONDS, WebAuth


def web_ports(state):
    """Reuse the browser origin across restarts; skip the three Agent/SSH ports."""
    try:
        saved = json.loads((state / "web-port.json").read_text("utf-8"))
    except (OSError, ValueError, RecursionError):
        saved = None
    if type(saved) is int and SSH_RPC_PORT < saved <= 65535:
        yield saved
    yield WEB_PORT
    for port in range(SSH_RPC_PORT + 1, SSH_RPC_PORT + 6):
        if port != saved:
            yield port
    yield 0  # Let the OS allocate a free port if all the preferred ones are busy.


class Listener(ThreadingHTTPServer):
    daemon_threads = True
    # POSIX permits rebinding after TIME_WAIT, not a second live listener.
    # Windows SO_REUSEADDR permits conflicting binds, so leave it disabled there.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, backend, port, remote=False, guest=None, listen="127.0.0.1"):
        require(listen == "127.0.0.1" or (listen == "0.0.0.0" and sys.platform == "linux" and not remote),
                "BAD_BIND", "仅 Linux 管理服务支持全接口监听")
        require(not guest or remote, "BAD_ROLE", "远端网页必须使用远程权限")
        self.auto_port = port is None and not remote and listen == "127.0.0.1"
        if port is None:
            port = WEB_PORT
        self.guest = guest
        self.link = None
        self.restore_pending = False
        self.bridge = remote
        self.update_work = None
        self.reset_enabled = self.reset_requested = False
        self.reset_challenge = None
        self.instance = secrets.token_hex(12)
        self.closing = threading.Event()
        self.station_rpc = None
        self.sftp = None if remote else FirmwareSSH(backend)
        self.backend, self.remote = backend, remote
        self.secret = "" if guest else secrets.token_urlsafe(32)
        self.private_ui = not remote
        self.device_apps = DeviceApps(backend) if self.private_ui else None
        self.simple = Simple(self) if self.private_ui else None
        self.sim_lock = threading.Lock()
        self.mirror_source = mirror.adb_stream if self.private_ui else None
        self.linux_server = self.private_ui and sys.platform == "linux"
        self.network_latency = NetworkLatency()
        self.auth = WebAuth(backend.state) if self.private_ui else None
        self.stations = None if remote else Stations(backend, self.auth)
        self.developer_identity = DeveloperIdentity(self) if self.private_ui else None
        self.development = Development(self) if self.private_ui else None
        self.publisher = Publisher(self) if self.private_ui else None
        self.tls = None
        self.lan_tls = None
        if listen == "0.0.0.0":
            # Keep the SSH bootstrap and CLI on their existing loopback HTTP path.
            # Non-loopback requests require HTTPS and a management session.
            profile(backend.state, port or 1)
            self.lan_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.lan_tls.load_cert_chain(backend.state / "server.pem", backend.state / "key.pem")
        if remote and not guest:
            self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.tls.load_cert_chain(backend.state / "server.pem", backend.state / "key.pem")
        super().__init__((listen, port), Handler)

    def server_bind(self):
        if not self.auto_port:
            return super().server_bind()
        # Bind directly, without a separate availability probe: another process
        # could claim the port between a probe and the real bind.
        for port in web_ports(self.backend.state):
            self.server_address = ("127.0.0.1", port)
            try:
                return super().server_bind()
            except OSError as error:
                # Windows may report WSAEACCES for an exclusive/reserved port.
                if not port or (error.errno != errno.EADDRINUSE and getattr(error, "winerror", None) not in (10013, 10048)):
                    raise
                self.socket.close()
                self.socket = socket.socket(self.address_family, self.socket_type)

    def service_actions(self):
        if self.private_ui:
            self.backend.prune_console()
            self.backend.prune_plans()
            self.auth.expire_queries()
        if self.station_rpc:
            self.station_rpc.prune()

    def server_close(self):
        if self.auth:
            self.auth.expire_queries(closing=True)
        if self.guest:
            self.backend.close_console("Agent/")
        # Wake log readers before the owner disposes the SQLite connection.
        with self.backend.journal.changed:
            self.closing.set()
            self.secret = ""
            self.backend.journal.changed.notify_all()
        if self.stations:
            self.stations.close()
        if self.sftp:
            self.sftp.close()
        super().server_close()

    def launch_url(self):
        return f"http://127.0.0.1:{self.server_port}/"

    def restore_connections(self):
        # An upgrade to GitHub-only login must neither discard approved SSH
        # policies nor activate them before the first owner has signed in.
        with self.auth.session_lock:
            if not self.restore_pending or self.auth.setup:
                return
            self.restore_pending = False
        # A failed automatic SSH connection must not invalidate a successful
        # GitHub login. The owner can fix the connection from the workbench.
        services = (self.stations,) if self.bridge else (self.stations, self.link)
        for service in services:
            try:
                service.restore()
            except (Fault, OSError) as exc:
                self.backend.journal.add("error", f"自动连接未恢复 · {getattr(exc, 'code', 'IO_ERROR')}")

    def reset(self, action, params, token):
        b = self.backend
        with b.exclusive(allow_lease=True):
            require(self.reset_enabled and self.auth.valid(token) and not self.auth.setup,
                    "DENIED", "请在接板电脑登录后操作")
            require(params.get("board") == b.cfg["board"], "WRONG_BOARD", "设备已变化，请重新确认")
            require(not b.storage.uploads and not b.downloading.locked() and not updater.busy.locked(),
                    "DEVICE_BUSY", "请先等待文件传输或软件更新结束")
            if action == "ui.reset.prepare":
                nonce = secrets.token_urlsafe(24)
                self.reset_challenge = (token, b.cfg, nonce)
                return {"challenge": nonce}
            challenge, self.reset_challenge = self.reset_challenge, None
            require(challenge and challenge[0] == token and challenge[1] is b.cfg
                    and params.get("challenge") == challenge[2] and params.get("confirm") is True,
                    "CONFIRM_REQUIRED", "请重新确认清除全部配置")
            self.reset_requested = b.stopping = True
            return {"restarting": True}

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(20)
        if self.tls:
            sock = self.tls.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
        return sock, addr

    def external(self, sock, addr):
        return self.lan_tls is not None and (sock.getsockname()[0] != "127.0.0.1" or addr[0] != "127.0.0.1")

    def finish_request(self, request, client_address):
        # Negotiate HTTPS in the worker thread. Wrapping detaches the original
        # socket, so the worker must also shut down and close the TLS socket.
        if self.external(request, client_address) and request.recv(1, socket.MSG_PEEK) == b"\x16":
            try:
                with self.lan_tls.wrap_socket(request, server_side=True) as secure:
                    try:
                        super().finish_request(secure, client_address)
                    finally:
                        with contextlib.suppress(OSError):
                            secure.shutdown(socket.SHUT_WR)
            except (ssl.SSLError, ConnectionError, TimeoutError):
                pass
        else:
            super().finish_request(request, client_address)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        self.lan = self.server.external(self.request, self.client_address)
        super().setup()

    def log_message(self, *args):
        pass  # Requests and credentials do not belong in the audit stream.

    def send_content(self, data, mime="application/json", code=200, attachment=None, headers=None):
        self.send_response(code)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
        self.send_header("Content-Type", mime if attachment or mime.startswith("image/") else mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        # xterm's DOM renderer creates style elements for cell geometry and colors.
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob: data:; style-src-elem 'self' 'unsafe-inline'; "
                         "frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def web_host(self):
        host = self.headers.get("Host", "")
        port = self.server.guest or self.server.server_port
        if self.lan:
            return host == f"{self.connection.getsockname()[0]}:{port}"
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def local_origin(self):
        host = self.headers.get("Host", "")
        scheme = "https://" if self.lan else "http://"
        return self.web_host() and self.headers.get("Origin") == scheme + host

    def management_ui(self):
        return bool(self.server.auth and self.local_origin() and self.headers.get("X-RK-UI") == "1")

    def web_token(self):
        header = self.headers.get("Authorization", "")
        return header[7:] if header.startswith("Bearer ") else ""

    def authorized(self):
        if self.server.station_rpc:
            header = self.headers.get("Authorization", "")
            return header.startswith("Bearer ") and self.server.station_rpc.authorize(header[7:])
        if self.server.guest:
            secret = self.server.secret
            return (self.local_origin() and bool(secret) and
                    hmac.compare_digest(self.headers.get("Authorization", "").encode(), ("Bearer " + secret).encode()))
        if not self.server.remote:
            if self.management_ui():
                return self.server.auth.valid(self.web_token())
            return (not self.lan and not self.headers.get("Origin") and not self.headers.get("X-RK-UI")
                    and hmac.compare_digest(self.headers.get("Authorization", "").encode(),
                                            ("Bearer " + self.server.secret).encode()))
        try:
            record = json.loads((self.server.backend.state / "paired.json").read_text("utf-8"))
            header = self.headers.get("Authorization", "")
            return (header.startswith("Bearer ") and
                    hmac.compare_digest(record["hash"], hashlib.sha256(header[7:].encode()).hexdigest()))
        except (OSError, KeyError, ValueError):
            return False

    def do_GET(self):
        if (self.server.remote and not self.server.guest) or not self.web_host():
            return self.send_error(403)
        if self.lan and not isinstance(self.connection, ssl.SSLSocket):
            self.send_response(302)
            self.send_header("Location", "https://" + self.headers["Host"] + "/")
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return
        if self.path == "/role":
            return self.send_content(json.dumps({"remote": self.server.remote, "private": self.server.private_ui,
                                                 "version": VERSION, "instance": self.server.instance,
                                                 "github": self.server.private_ui,
                                                 "local": self.server.private_ui and not self.lan,
                                                 "setup": bool(self.server.auth and self.server.auth.setup)}).encode())
        if self.path in ("/mirror", "/sim") and (self.lan or not self.server.private_ui or not self.server.auth):
            return self.send_error(403)
        if self.path in ("/stream", "/mirror", "/sim") and self.local_origin() and self.headers.get("Upgrade", "").lower() == "websocket":
            from simple_websocket import ConnectionClosed, Server
            env = {"HTTP_" + k.upper().replace("-", "_"): v for k, v in self.headers.items()}
            if self.path == "/mirror":
                # Loopback only. Recompressing JPEG delays the frame ACK.
                env.pop("HTTP_SEC_WEBSOCKET_EXTENSIONS", None)
            env["werkzeug.socket"] = self.connection
            self.close_connection = True
            try:
                ws = Server.accept(env, max_message_size=65536 if self.path == "/sim" else 512, ping_interval=15)
                start = json.loads(ws.receive(timeout=5))
                if self.path in ("/mirror", "/sim"):
                    try:
                        if self.path == "/sim":
                            simulator.serve(self.server, ws, start)
                        elif self.server.mirror_source:
                            mirror.serve(self.server, ws, start)
                    except Fault as exc:
                        ws.send(json.dumps({"code": exc.code}))
                    finally:
                        if ws.connected:
                            ws.close()
                    return
                token = start.get("code", "")
                def valid():
                    if self.server.auth:
                        return self.server.auth.valid(token)
                    return bool(self.server.secret) and hmac.compare_digest(token, self.server.secret)

                if not valid():
                    ws.close()
                    return
                station = start.get("station", "")
                if station and not self.server.stations:
                    ws.close()
                    return
                cursor = start.get("after")
                journal = self.server.backend.journal
                with journal.lock:
                    if self.server.closing.is_set():
                        ws.close()
                        return
                    if not station and cursor is not None and cursor > journal.cursor():
                        cursor = None
                while ws.connected and self.server.secret and valid():
                    if station:
                        data = self.server.stations.route(station, "peer.live", {"after": cursor}, "stream")
                    else:
                        data = journal.live(cursor, closing=self.server.closing)
                    cursor = data["cursor"]
                    if not self.server.secret or not valid():
                        ws.close()
                        break
                    if data["events"] or data["gap"]:
                        ws.send(json.dumps(data, ensure_ascii=False))
                        # At most one batch in flight. A frozen tab skips to the
                        # current tail on resume rather than buffering indefinitely.
                        if start.get("ack") and ws.receive(timeout=30) != str(cursor):
                            ws.close()
                            break
            except (ConnectionClosed, OSError, ValueError, TypeError, AttributeError, Fault):
                pass
            return
        if self.path == "/simple.html" and (self.lan or not self.server.private_ui):
            return self.send_error(403)
        if self.path not in WEB_FILES:
            return self.send_error(404)
        path = ROOT / "web" / (self.path[1:] or "index.html")
        self.send_content(path.read_bytes(), WEB_FILES[self.path])

    def device_cookie(self, value="", minutes=0):
        # Browser cookies are shared across ports. Scope the verifier to the
        # login endpoint; a second, origin-scoped selector is also required.
        age = (minutes * 60 or MAX_COOKIE_SECONDS) if value else 0
        secure = "; Secure" if self.lan else ""
        return (f"bd_device_{self.server.server_port}={value}; Path=/unlock; Max-Age={age}; "
                f"HttpOnly; SameSite=Strict{secure}")

    def web_session(self, body, headers):
        auth = self.server.auth
        origin = self.headers["Origin"]
        require(not {"password", "setup", "confirm", "passcode"}.intersection(body),
                "GITHUB_REQUIRED", "请使用 GitHub 登录")
        require(self.management_ui(), "DENIED", "请从管理网页登录")
        if body.get("github") == "network":
            require(set(body) == {"v", "github"}, "BAD_INPUT", "仅支持检测指定服务的延迟")
            return self.server.network_latency.check()
        if body.get("resume") is True or body.get("logout") is True:
            cookies = SimpleCookie()
            try:
                cookies.load(self.headers.get("Cookie", ""))
            except CookieError:
                raise Fault("UNAUTHORIZED", "请重新登录") from None
            cookie = cookies.get(f"bd_device_{self.server.server_port}")
            verifier = cookie.value if cookie else ""
            if body.get("logout") is True:
                auth.logout(self.web_token(), origin, body.get("device"), verifier)
                headers["Set-Cookie"] = self.device_cookie()
                return {}
            token = auth.resume(origin, body.get("device"), verifier, self.web_token())
            if auth.permanent(token):
                headers["Set-Cookie"] = self.device_cookie(verifier)
            return token
        remember = body.get("remember") is True
        if remember:
            minutes = grant_minutes(body.get("rememberMinutes", DEFAULT_REMEMBER))
        token = auth.github_login(origin, body, self.lan)
        if isinstance(token, dict):
            return token
        self.server.restore_connections()
        if remember:
            try:
                selector, cookie = auth.remember(token, origin, minutes)
            except OSError:
                # Enrollment or login already succeeded. Keep the ordinary
                # short session rather than asking the user to enroll again.
                return token
            headers["Set-Cookie"] = self.device_cookie(cookie, minutes)
            headers["X-RK-Device"] = selector
        return token

    def firmware_request(self, action, p, station, session):
        source = {"agent": self.server.link, "station": self.server.stations,
                  "ssh": self.server.sftp}.get(p.get("provider", "agent"))
        require(source, "NO_SOURCE", "请选择有效的固件连接")
        if station:
            self.server.stations.peer(station)
        if action != "firmware.plan":
            return source.firmware(p, browse=action == "firmware.browse")
        if station:
            return self.server.stations.relay_plan(station, source, p, session)
        return self.server.backend.firmware_plan(source, p, session)

    def describe_workstation(self, result, station, manager, paired_cli):
        if manager:
            auth = self.server.auth
            result["github_login"] = auth.account["login"] if auth.account else ""
            result["simulator"] = bool(not station and not self.lan and self.server.private_ui)
            result["firmware_settings"] = bool(not station and not self.lan and self.server.private_ui)
            result["device_apps"] = bool(not station and not self.lan and self.server.device_apps)
            result["identity"] = bool(not station and not self.lan and self.server.developer_identity)
            result["mirror"] = bool(not station and not self.lan and self.server.mirror_source)
            result["notice_head"] = self.server.backend.notices.head()
            result["home_board"] = self.server.backend.cfg["board"]
            result["compiler"] = {"local": self.server.linux_server, "screen": True, "deploy": True, "profiles": True}
            programs = self.server.backend.programs.summary()
            commands = self.server.backend.programs.command_summary()
            cfg = self.server.backend.cfg
            result["app_receipts"] = [] if station else self.server.backend.journal.app_receipts(cfg["board"], cfg["adb"])
            result["command_reviews"] = [] if station else commands
            result["programs"] = [] if station else programs
            result["saved_programs"] = [] if station else self.server.backend.programs.offline()
            result["home_programs"] = len(commands) + sum(
                (row["status"] == "pending") + sum(row.get(k, {}).get("state") == "pending"
                                                  for k in ("file", "screen", "deployment"))
                for row in programs)
            result["file_transfers"] = not station
            result["firmware_sources"] = [s.source_status() for s in
                                          (self.server.stations, self.server.link, self.server.sftp) if s]
            if station:
                # The user's inbox and SSH credentials stay on the managing computer.
                result["link"] = self.server.link.status() if self.server.link else None
                # Local requests are never actionable against the selected remote board.
                result["home_pending"] = len(self.server.backend.pending_reviews())
        if paired_cli:
            result["can_notify"] = True
        if self.server.auth and not station:
            result["usb_support"] = USB_SUPPORT.get(sys.platform, ())
            if manager and not self.lan:
                result["loader"] = self.server.backend.loader.status
                result["can_reset"] = self.server.reset_enabled
        result["remote_enabled"] = bool(getattr(self.server, "bridge", self.server.remote))
        if self.server.link and not station:
            result["link"] = self.server.link.status()
            result["remote_enabled"] |= result["link"]["phase"] == "online"

    def simple_request(self):
        # A separate entry point, never a special case in authorized() or Backend.dispatch().
        if (not self.server.simple or self.lan or self.client_address[0] != "127.0.0.1" or not self.management_ui() or
                self.headers.get_content_type() != "application/json" or
                self.headers.get("X-BoardDuet-Instance") != self.server.instance or
                self.headers.get("Authorization") or self.headers.get("Transfer-Encoding")):
            return self.send_content(b'{"ok":false,"code":"DENIED"}', code=403)
        try:
            n = int(self.headers.get("Content-Length", 0))
            require(0 < n <= 16384, "BAD_SIZE", "请求过大。")
            result = self.server.simple.dispatch(json.loads(self.rfile.read(n)))
            reply = dict(ok=True, result=result)
        except Fault as exc:
            from boardduet.simple_transport import ERRORS
            message = ERRORS.get(exc.code, str(exc))
            if exc.code in ("TOOL_FAILED", "BAD_REPLY", "TOOL_UNAVAILABLE"):
                message = "无法确认设备响应，请检查连接并重新读取状态。"
            reply = dict(ok=False, code=exc.code, error=message)
        except (ValueError, KeyError, TypeError):
            reply = dict(ok=False, code="BAD_INPUT", error="文件格式或选项不正确，请重新选择。")
        except Exception:
            # Tool output, local filenames, archives and tracebacks are not browser data.
            reply = dict(ok=False, code="UNKNOWN", error="未能确认结果。请检查文件、连接和键盘状态，不要重复提交。")
        self.send_content(json.dumps(reply, allow_nan=False).encode())

    def do_POST(self):
        if self.lan and not isinstance(self.connection, ssl.SSLSocket):
            self.close_connection = True
            return self.send_error(403, "HTTPS required")
        if self.server.guest and not self.server.secret:
            # An SSH reconnect may already accept TCP while the RPC probe is in flight.
            # Don't invalidate the browser session until credentials are actually checked.
            return self.send_content(b'{"v":1,"ok":false,"code":"CONNECTING","error":"Reconnecting"}', code=503)
        if self.path == "/simple":
            return self.simple_request()
        unlock = self.server.private_ui and self.path == "/unlock" and self.local_origin()
        if not unlock and (self.path != "/v1" or not self.authorized()):
            return self.send_content(b'{"v":1,"ok":false,"code":"UNAUTHORIZED","error":"Access denied"}', code=403)
        response = {"v": 1}
        headers = {}
        stop_after_reply = False
        try:
            n = int(self.headers.get("Content-Length", 0))
            require(0 < n <= (32768 if unlock else 1024**2), "BAD_SIZE", "请求超出范围")
            body = json.loads(self.rfile.read(n))
            require(isinstance(body, dict) and body.get("v") == 1, "BAD_VERSION", "需要协议 v1")
            p = body.get("params", {})
            backend = self.server.backend
            require(not self.server.reset_requested, "STOPPING", "正在清除配置，请等待工作台重新启动")
            if self.server.guest and not self.authorized():
                raise Fault("UNAUTHORIZED", "连接已失效")
            station = body.get("station", "")
            action = body.get("action", "")
            session = body.get("session", "cli")
            manager = self.management_ui()
            paired_cli = self.server.tls and not self.server.station_rpc and not station
            if unlock:
                result = self.web_session(body, headers)
            elif action in ("ui.firmware.settings", "ui.backups"):
                require(manager and not station and not self.lan and self.server.private_ui and not self.server.auth.setup,
                        "DENIED", "只能在接板电脑的本机管理页面操作升级配置")
                result = (backups if action == "ui.backups" else firmware_settings).request(backend, p)
            elif action == "ui.identity":
                require(manager and not station and not self.lan and not self.server.auth.setup
                        and self.server.developer_identity and isinstance(p,dict),
                        "DENIED", "只能在接板电脑的本机管理页面操作开发者身份")
                result = self.server.developer_identity.request(p,self.web_token(),session)
            elif action == "ui.publish":
                require(manager and not station and not self.lan and not self.server.auth.setup
                        and self.server.publisher and isinstance(p,dict),
                        "DENIED", "只能在接板电脑的本机管理页面发布应用")
                result = self.server.publisher.request(p,self.web_token(),session)
            elif action == "ui.development":
                require(manager and not station and not self.lan and not self.server.auth.setup,
                        "DENIED", "只能在本机登录后设置开发环境")
                if p.get("op") in ("releaseList","versions","repository","sdkPlan","catalog"):
                    with self.server.auth.query_scope(self.web_token()) as query:
                        result = self.server.development.request(p)
                        result = dict(result,github=query.info())
                else:
                    result = self.server.development.request(p)
            elif action in official_apps.ACTIONS or action in ("ui.device.apps", "ui.device.review", "ui.device.uninstall",
                            "ui.device.restore.review", "ui.device.restore"):
                require(manager and not station and not self.lan and self.server.device_apps and not self.server.auth.setup,
                        "DENIED", "只能在接板机上登录后管理实机应用")
                result = self.server.device_apps.request(action, p, self.web_token(), session)
            elif action in ("ui.app.info", "ui.app.save", "ui.app.build"):
                require(manager and not station and not self.lan and not self.server.auth.setup,
                        "DENIED", "仅接板机本机管理网页可操作应用工作区")
                from boardduet import workspace
                result = workspace.request(self.server, action, p)
            elif action == "ui.apps":
                require(manager and not station and not self.lan and not self.server.auth.setup,
                        "DENIED", "仅接板电脑的本机管理网页可读取应用列表")
                result = simulator.list_apps(self.server, p)
            elif action == "ui.preview":
                require(manager and not station and not self.lan and not self.server.auth.setup,
                        "DENIED", "仅本机管理网页可确认预览状态")
                result = simulator.feedback(backend, p)
            elif action in ("ui.reset.prepare", "ui.reset", "ui.bind_loader"):
                require(manager and not station and not self.lan and not self.server.auth.setup,
                        "DENIED", "只能在接板电脑的本机管理页面确认")
                if action == "ui.bind_loader":
                    result = backend.loader.start(p)
                else:
                    result = self.server.reset(action, p, self.web_token())
                    if action == "ui.reset":
                        headers["Set-Cookie"] = self.device_cookie()
                        stop_after_reply = True
            elif action == "notify":
                require(paired_cli, "DENIED", "仅已配对的 Agent 客户端可发送提示")
                with backend.gate:
                    require(self.authorized(), "UNAUTHORIZED", "配对已失效")
                    require(p.get("board") == backend.cfg["board"], "WRONG_BOARD", "请核对 --board 板卡别名")
                    result = backend.notices.publish(session, p)
            elif action in ("notices.list", "notices.image", "notices.clear"):
                require(manager and not station, "DENIED", "仅本机管理页面可查看或清空提示")
                require(p.get("board") == backend.cfg["board"], "WRONG_BOARD", "板卡已变更，请刷新")
                if action == "notices.image":
                    return self.send_content(*backend.notices.image(p["id"]))
                if action == "notices.clear":
                    require(isinstance(p.get("through"), str), "BAD_INPUT", "请指定最新提示")
                    backend.notices.clear(p["through"])
                result = backend.notices.messages()
            elif manager and action == "ui.logout":
                if self.server.auth.logout(self.web_token()):
                    headers["Set-Cookie"] = self.device_cookie()
                result = {}
            elif manager and action == "ui.update" and not station:
                with self.server.auth.query_scope(self.web_token() if not self.lan else None):
                    result = check_update()
                if self.lan:
                    result["installer"] = None
            elif action == "ui.upgrade":
                require(manager and not self.lan and not station, "DENIED", "只能在本机管理网页升级")
                require(not self.server.development or not self.server.development.assets.status(),
                        "BUSY", "请等待开发环境任务完成，再更新 BoardDuet。")
                with self.server.auth.query_scope(self.web_token(),revalidate=True):
                    result = updater.begin(self.server, p, self.authorized)
                stop_after_reply = True
            elif manager and action == "ui.usb" and not station:
                name = p.get("name")
                require(name in USB_SUPPORT.get(sys.platform, ()), "BAD_TOOL", "未知的 USB 支持文件")
                path = ROOT / "tools" / TOOL_DIRS[sys.platform] / name
                return self.send_content(path.read_bytes(), "application/octet-stream", attachment=name)
            elif action in ("link.client_check", "link.client_update"):
                require(manager and not station and self.server.link, "DENIED", "只能由管理网页维护本机配对的 Agent")
                result = self.server.link.manage_client(action == "link.client_update", p)
            elif action.startswith("sftp."):
                require(manager and not station, "DENIED", "仅管理页面可管理固件连接")
                if action == "sftp.connect" and p.get("reuse"):
                    known = {"station": self.server.stations, "agent": self.server.link}.get(p["reuse"])
                    require(known, "CHECK_HOST", "请核对服务器指纹")
                    with known.lock:
                        saved = known.saved
                        require(saved and saved["host"] == p["host"] and saved["port"] == int(p["port"] or 0)
                                and saved["fingerprint"] == p.get("fingerprint"), "CHECK_HOST", "服务器身份已改变")
                        p = dict(p, key=saved["key"])
                result = self.server.sftp.dispatch(action, p)
            elif action in ("firmware.browse", "firmware.scan", "firmware.plan"):
                require(manager, "DENIED", "仅管理工作台可读取编译服务器")
                result = self.firmware_request(action, p, station, session)
            elif action.startswith("pgs."):
                require(manager and not station, "DENIED", "只有本机管理网页可操作编译端项目")
                if action in ("pgs.attach", "pgs.forget", "pgs.signing"):
                    require(not self.lan and not self.server.auth.setup, "DENIED", "请在接板机本机登录后选择可信工程")
                if action == "pgs.signing":
                    associate = p.pop("associate",None)
                    require(associate is None or "confirm" not in p, "BAD_INPUT", "请分别确认键盘信任和身份关联")
                result = self.server.stations.compiler(action, p, self.server.linux_server)
                if action == "pgs.signing":
                    result["associated"] = self.server.developer_identity.compiler_link(result,associate)
                if action == "pgs.list" and not self.lan and p.get("compiler") == "connected":
                    self.server.development.match(result, p["connection"])
            elif action.startswith("program.") and not self.server.station_rpc:
                require(self.server.private_ui and not station, "DENIED", "请在对应的管理工作台操作程序授权")
                if action == "program.client":
                    require(manager, "DENIED", "只能在管理网页下载单文件客户端")
                    return self.send_content(client_program(), "application/octet-stream", attachment="rkctl-remote.py")
                if action in ("program.approve_screen", "program.reject_screen", "program.approve_deploy", "program.reject_deploy",
                              "program.mode", "program.approve_ask", "program.approve_command", "program.reject_command"):
                    require(manager and not self.server.auth.setup, "DENIED", "请在接板端管理网页确认本次操作")
                if action in ("program.request", "program.request_connected", "program.approve", "program.approve_file"):
                    require(not self.server.auth.setup, "SETUP_REQUIRED", "请先在管理工作台完成首次登录")
                if action == "program.request":
                    result = self.server.stations.request_program(p)
                elif action == "program.decision":
                    require(manager and isinstance(p.get("id"), str), "DENIED", "仅管理网页可核对授权结果")
                    result = self.server.stations.program_bridge.decision(p["id"])
                elif action == "program.request_connected":
                    result = self.server.stations.request_connected(p)
                elif action == "program.targets":
                    result = self.server.stations.program_targets()
                else:
                    result = backend.programs.manage(action, p)
            elif self.server.station_rpc:
                require(not station, "DENIED", "站点连接不能再次转发")
                result = self.server.station_rpc.rpc(self.headers["Authorization"][7:], action, p, session,
                                                     self.server.closing)
            elif station:
                require(self.server.stations, "DENIED", "远程入口不能转发至其他工作台")
                result = self.server.stations.route(station, action, p, session)
            elif self.server.stations and action == "station.attach":
                require(self.server.linux_server and not self.headers.get("Origin")
                        and not self.headers.get("X-RK-UI"), "DENIED", "仅限 Linux 接板账户")
                result = self.server.stations.attach(p)
            elif self.server.stations and action.startswith("station."):
                result = self.server.stations.dispatch(action, p)
            elif not self.server.remote and action.startswith("link.") and self.server.link:
                result = self.server.link.dispatch(action, p)
            elif action == "service.stop" and not self.server.remote:
                with backend.exclusive():
                    backend.stopping = True
                    stop_after_reply = True
                result = {"stopping": True}
            else:
                result = backend.dispatch(action, p, self.server.remote, session)
            board = p.get("board") if station else backend.cfg["board"]
            if not unlock and action == "program.request":
                board = result["board"]
            elif not unlock and action == "doctor":
                # A routed diagnostic must report the peer's actual alias, not
                # the requester's copy (which may be stale after rebinding).
                board = result["board"]
                self.describe_workstation(result, station, manager, paired_cli)
            elif not unlock and action == "devices.list" and p.get("verify_board"):
                # Legacy peers return only the device lists, not a verified alias.
                board = result.get("board")
            response.update(ok=True, board=board, result=result)
        except Exception as e:
            response.update(ok=False, code=getattr(e, "code", "BAD_REQUEST"), error=str(e),
                            retryable=getattr(e, "retry", False))
        try:
            self.send_content(json.dumps(response, ensure_ascii=False).encode(), headers=headers)
        except OSError:
            pass
        finally:
            # Request handlers run on daemon threads: finish the HTTP reply
            # before the main serve_forever loop is allowed to exit.
            if stop_after_reply:
                self.server.shutdown()


# Configuration only. Never recurse through RKCTL_HOME, user-selected paths,
# the artifact cache, or the job history used to reconcile previous writes.
RESET_FILES = (firmware_settings.RECEIPTS, "development.json", "station.json", "connection.json", "sftp.json", "paired.json", "program-approvals.json",
               "board.json", "web-devices.json", "key.pem", "server.pem", "web-password.hash", "web-github.json", "web-github-queries.json",
               "web-port.json")


def clear_configuration(state):
    with tempfile.TemporaryDirectory(dir=state) as tmp:
        moved = []
        try:
            for name in RESET_FILES:
                path = state / name
                if path.is_symlink() or path.is_file():
                    moved.append((path, path.rename(Path(tmp) / name)))
                elif path.exists():
                    raise OSError("配置路径不是文件：" + name)
        except OSError:
            for path, saved in reversed(moved):
                saved.rename(path)
            raise


def serve(state, port, bridge, browser, listen="127.0.0.1"):
    with instance_lock():
        while True:
            local = _serve_once(state, port, bridge, browser, listen)
            if not local.reset_requested:
                return
            # All old listeners, tunnels and grants have been closed. Keep
            # the same port but never expose fresh enrollment on the LAN.
            port, bridge, browser, listen = local.server_port, None, False, "127.0.0.1"
            try:
                clear_configuration(state)
            except OSError as exc:
                print("清除配置失败，请检查配置目录权限：", exc, flush=True)


def _serve_once(state, port, bridge, browser, listen):
    with contextlib.ExitStack() as stack:
        backend = Backend(state)
        local = stack.enter_context(Listener(backend, port, listen=listen))
        local.reset_enabled = True
        local.bridge = bridge
        local.link = Link(backend)
        stack.callback(local.link.close)
        if bridge:
            require((state / "paired.json").exists(), "NOT_PAIRED", "请先运行 rkctl pair")
            remote = stack.enter_context(Listener(backend, bridge, True))
            threading.Thread(target=remote.serve_forever, daemon=True).start()
            stack.callback(remote.shutdown)
        url = local.launch_url()
        if local.auto_port:
            atomic_json(state / "web-port.json", local.server_port)
        atomic_json(state / "local.json", {"port": local.server_port, "token": local.secret,
                                            "instance": local.instance, "private_ui": local.private_ui, "listen": listen})
        label = f"HTTPS {listen}:{local.server_port}" if local.lan_tls else "仅本机"
        print(f"BoardDuet · {url} · {label}" + (f" · 远程 TLS {bridge}" if bridge else ""), flush=True)
        local.restore_pending = True
        local.restore_connections()
        if browser:
            webbrowser.open(url)
        try:
            local.serve_forever()
        except KeyboardInterrupt:
            print("正在退出；烧录任务将执行到结束。")
        finally:
            backend.stopping = True
            if bridge:
                remote.shutdown()
            while backend.active or backend.loader.worker:
                time.sleep(0.2)
            backend.prune_plans(clear=True)
            backend.close_console()
            backend.term.close()
            (state / "local.json").unlink(missing_ok=True)
            if local.update_work:
                (local.update_work / "go").touch()
        return local
