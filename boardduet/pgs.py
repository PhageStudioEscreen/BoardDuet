"""Web handoff to an already authorized, independently running project.

The manager never launches project code. A worker holds one authenticated Unix
connection open for requests; its CLI uses separate ordinary program calls.
"""
import base64
import contextlib
import hashlib
import json
import re
import secrets
import select
import socket
import struct
import threading
import time

from boardduet.core import Fault, require
from boardduet import access, deployment
from boardduet.notices import image_type

PROTOCOL = 1
SESSION_PREFIX = "pgsweb-"
WEB_SESSION = re.compile(SESSION_PREFIX + "[a-f0-9]{32}")
SDK_CODES = {"OK", "SDK_MISSING", "TOOLCHAIN_MISSING", "WRONG_ARCH", "SYSROOT_MISMATCH",
             "CMAKE_INCOMPATIBLE", "SUBMODULE_MISSING", "HOST_TOOL_MISSING",
             "PROJECT_INCOMPLETE", "SDK_PROBE_FAILED", "NOT_CHECKED", "TIMEOUT"}
DEVICE_CODES = {"OK", "CLI_MISSING", "CLI_INCOMPATIBLE", "CLIENT_MISSING", "CLIENT_INCOMPATIBLE",
                "WORKSTATION_INCOMPATIBLE", "DENIED", "WRONG_GRANT", "WRONG_ACCOUNT", "WRONG_BOARD",
                "WRONG_STATION", "STATION_OFFLINE", "GRANT_EXPIRED", "PENDING_APPROVAL", "NOT_BOUND",
                "ADB_OFFLINE", "ADB_UNAUTHORIZED", "ADB_DETECTION_FAILED", "TARGET_MISMATCH",
                "UNSUPPORTED_PROFILE", "DEVICE_BUSY", "BAD_REPLY", "TIMEOUT", "CLI_FAILED",
                "FRAME_PERMISSION", "FRAME_UNAVAILABLE", "FRAME_MODE", "FRAME_LAYERS", "FRAME_BUSY",
                "FRAME_HASH", "FRAME_STRIDE", "FRAME_SIZE", "SCREEN_EXPIRED", "NOT_APPROVED",
                "PKG_UNAVAILABLE", "DEPLOY_BUSY", "REQUEST_CONFLICT", "UPGRADE_REQUIRED"} | deployment.ERRORS


def project_result(data, capture=False):
    """Forward only the agreed fields. Never render CLI output, local paths or logs."""
    require(isinstance(data, dict) and isinstance(data.get("code"), str) and isinstance(data.get("sdk"), str)
            and isinstance(data.get("version"), str) and re.fullmatch(r"(?:[0-9]{1,8}\.){2}[0-9]{1,8}|", data["version"]),
            "BAD_REPLY", "编译端返回的检查结果不兼容")
    result = dict(version=data["version"], code=data["code"] if data["code"] in DEVICE_CODES else "CLI_FAILED",
                  sdk=data["sdk"] if data["sdk"] in SDK_CODES else "SDK_PROBE_FAILED")
    if data["code"] == "OK":
        require(data["version"] and (capture or data["sdk"] != "NOT_CHECKED")
                and data.get("system") in ("win32", "linux", "darwin"), "BAD_REPLY", "未核对接板平台")
        result["system"] = data["system"]
        result["screen"] = data.get("screen") is True
        result["deploy"] = data.get("deploy") is True
        if data.get("signing") is True:
            result["signing"] = True
    return result


def verified_image(image, key, recipient, frame_sha):
    require(isinstance(image, dict) and image.get("request_id") == key and image.get("recipient") == recipient
            and frame_sha and image.get("frame_sha256") == frame_sha
            and isinstance(image.get("png"), str) and 0 < len(image["png"]) <= 560000,
            "BAD_REPLY", "未收到本次截图的设备回执")
    try:
        png = base64.b64decode(image["png"], validate=True)
    except ValueError as exc:
        raise Fault("BAD_IMAGE", "无法读取返回的图片") from exc
    require(image_type(png) == "image/png" and png[16:24] == struct.pack(">II", 536, 240)
            and image.get("bytes") == len(png) and hashlib.sha256(png).hexdigest() == image.get("sha256"),
            "BAD_IMAGE", "返回的 PNG 尺寸或校验结果不一致")
    return {k: image[k] for k in ("request_id", "recipient", "png", "bytes", "sha256", "frame_sha256")}


class Project:
    def __init__(self, name, client):
        self.name = name
        self.id = secrets.token_hex(12)
        self.sock = client.dup()
        self.sock.settimeout(50)
        self.busy = threading.Lock()
        self.session = None
        self.device = None
        self.platform = None
        self.online = False
        self.can_capture = False
        self.can_deploy = False
        self.can_sign = False
        self.deploy_request = self.deploy_result = None
        self.preview = self.frame_sha = None
        self.pending_screen = None
        self.local_sim = False
        self.sim_folder = None
        self.checkout = None
        self.remembered = False
        self.entry = ""

    def start_local_sim(self, peer):
        require(self.local_sim and hasattr(socket, "send_fds"), "SIM_CLIENT", "请更新项目账户的单文件客户端")
        require(self.busy.acquire(False), "CHECK_BUSY", "项目正在检查，请稍候")
        try:
            self.sock.settimeout(5)
            self.sock.sendall(b'{"v":1,"action":"simulate"}\n')
            require(self.sock.recv(1) == b"S", "PROJECT_OFFLINE", "模拟通道未建立")
            socket.send_fds(self.sock, [b"S"], [peer.fileno()])
        except (OSError, Fault) as exc:
            self.close()
            raise Fault("PROJECT_OFFLINE", "项目连接已断开") from exc
        finally:
            self.busy.release()

    def close(self):
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()

    def connected(self):
        # Only a response to an outstanding challenge may be readable.
        try:
            return self.sock.fileno() >= 0 and (self.busy.locked() or not select.select([self.sock], [], [], 0)[0])
        except (ValueError, OSError):
            return False

    def observe(self, request, result):
        if not self.session or request["session"] != self.session:
            return
        if request["action"] == "doctor":
            self.device = result["workspace"]["adb"]
            self.platform = result["system"]
            self.online = False
        elif request["action"] == "devices.list" and self.device:
            rows = result["adb"]
            self.online = (not result.get("adb_code") and len(rows) == 1 and rows[0].get("id") == self.device
                           and rows[0].get("state") == "device")

        elif request["action"] == "screen.take" and self.preview and self.online:
            self.frame_sha = result["sha256"]
        elif self.deploy_request and request["action"] == self.deploy_request["action"] and self.online:
            self.deploy_result = result

    def exchange(self, challenge, capture=False, *, timeout=50, limit=4096):
        self.sock.sendall(json.dumps(challenge, ensure_ascii=False).encode() + b"\n")
        # Bound the entire response, not just the time between bytes.
        deadline = time.monotonic() + timeout
        raw = bytearray()
        if capture:
            limit = 600000
        while len(raw) <= limit:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise socket.timeout()
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(min(65536, limit + 1 - len(raw)))
            require(chunk, "PROJECT_OFFLINE", "项目已断开，请重新接入")
            raw.extend(chunk)
            if b"\n" in chunk:
                break
        require(raw.endswith(b"\n") and len(raw) <= limit, "BAD_REPLY", "项目响应过长或不完整")
        reply = json.loads(raw)
        require(isinstance(reply, dict) and reply.get("v") == PROTOCOL and reply.get("session") == challenge["session"],
                "BAD_REPLY", "项目回执与本次检查不匹配")
        return reply

    def workspace(self, operation, data, key=None):
        require(self.busy.acquire(False), "CHECK_BUSY", "项目正在执行其他操作，请稍候")
        try:
            challenge = dict(v=PROTOCOL, action=operation, session=SESSION_PREFIX+(key or secrets.token_hex(16)),
                             workspace=data)
            return self.exchange(challenge, timeout=2200 if operation == "build-stage" else 20, limit=24576)
        except (OSError, ValueError, RecursionError, Fault) as exc:
            self.close()
            raise Fault("PROJECT_OFFLINE", "应用操作中断，请刷新核对结果") from exc
        finally:
            self.busy.release()

    def developer(self, prepare):
        require(self.can_sign, "CLI_INCOMPATIBLE", "请更新编译机上的 EScreen 开发工具并重新检查项目")
        require(self.busy.acquire(False), "CHECK_BUSY", "项目正在检查，请稍候")
        try:
            nonce = secrets.token_hex(16)
            reply = self.exchange(dict(v=PROTOCOL, action="prepare-key" if prepare else "developer-key",
                                       session=SESSION_PREFIX + nonce))
            return nonce, reply
        except (OSError, ValueError, RecursionError, Fault) as exc:
            self.close()
            raise Fault("PROJECT_OFFLINE", "签名核对中断，请等待项目重新接入") from exc
        finally:
            self.busy.release()

    def check(self, preview=None, key=None, deploy=None):
        require(self.busy.acquire(False), "CHECK_BUSY", "项目正在检查，请稍候")
        try:
            self.online = False
            self.device = self.platform = None
            self.preview = preview
            self.session = SESSION_PREFIX + (key if preview else secrets.token_hex(16))
            challenge = dict(v=PROTOCOL, action="screenshot" if preview else "status", session=self.session)
            if deploy:
                submit = deploy["step"] == "submit"
                challenge["action"] = "deploy" if submit else "deploy-list"
                params = dict(board=deploy["board"])
                if submit:
                    challenge["pick"] = deploy["pick"]
                    params.update(pick=deploy["pick"], request_id=key)
                self.deploy_request = dict(v=1, action="deploy."+deploy["step"], session=self.session, params=params)
            reply = self.exchange(challenge, bool(preview))
            result = project_result(reply, bool(preview))
            if not preview:
                self.can_capture = result.get("screen", False)
                self.can_deploy = result.get("deploy", False)
                self.can_sign = result.get("signing", False) and self.can_deploy
            # A worker's assertion alone cannot turn an offline board green.
            if result["code"] == "OK":
                require(self.online and result["system"] == self.platform, "UNVERIFIED_DEVICE",
                        "未收到本次授权的设备检测回执")
                if deploy:
                    # Display the physical workstation's receipt, never a project-supplied plan.
                    require(self.deploy_result is not None, "BAD_REPLY", "没有收到接板端的部署回执")
                    result["deployment"] = self.deploy_result
                elif preview:
                    result["screenshot"] = verified_image(reply.get("screenshot"), key, preview["recipient"], self.frame_sha)
            return result
        except socket.timeout as exc:
            self.close()
            raise Fault("TIMEOUT", "项目检查超时，已记住的直连项目将自动恢复") from exc
        except (OSError, ValueError, RecursionError) as exc:
            self.close()
            raise Fault("PROJECT_OFFLINE", "项目已断开或响应无效，请重新接入") from exc
        except Fault:
            self.close()
            raise
        finally:
            self.session = self.device = self.platform = None
            self.preview = self.frame_sha = None
            self.deploy_request = self.deploy_result = None
            self.busy.release()


class WebGrant:
    """One broker-issued grant. The peer object, not its name, fixes the route."""
    def __init__(self, info, target, peer, verify, invoke):
        self.info = {k: info[k] for k in ("id", "handle", "user", "scope", "expires", "board", "status")}
        self.info["target"] = target
        self.peer = peer
        self.verify = verify
        self.invoke = invoke
        self.lock = threading.Lock()
        self.projects = {}
        self.closed = False

    def close(self):
        with self.lock:
            self.closed = True
            for project in self.projects.values():
                project.close()
            self.projects.clear()

    def refresh(self):
        reply = self.verify()
        state = reply.get("status")
        if self.info["scope"] in access.PROFILES and reply.get("scope") in access.PROFILES:
            self.info["scope"] = reply["scope"]
        if access.supports(self.info["scope"], "deploy"):
            self.info["deployment"] = reply.get("deployment")
        self.info["status"] = state if state in ("pending", "active") else "unsupported"
        self.prune()
        return state

    def prune(self):
        abandoned = []
        with self.lock:
            for key, project in list(self.projects.items()):
                if not project.connected():
                    self.projects.pop(key).close()
                    if project.pending_screen:
                        abandoned.append(project.pending_screen)
        # The board may be on the other end of SSH. Never hold the project
        # lock for this call, nor cancel another project's or Agent's request.
        for request, preview in abandoned:
            with contextlib.suppress(Fault):
                self.invoke(dict(request, action="screen.cancel"), preview)

    def approved(self):
        status = self.refresh()
        require(status, "UPGRADE_REQUIRED", "请更新并重启接板端工作台")
        require(status == "active" and not self.closed, "PENDING_APPROVAL", "请先在接板端批准程序")

    def summary(self):
        self.prune()
        with self.lock:
            return dict(self.info, projects=[dict(id=p.id, name=p.name, **(dict(remembered=True, entry=p.entry) if p.remembered else {}))
                                             for p in self.projects.values()])

    def attach(self, client, request):
        p = request.get("params")
        require(set(request) == {"v", "action", "params", "session"} and request["v"] == PROTOCOL
                and isinstance(request["session"], str) and re.fullmatch(r"[\w-]{1,64}", request["session"])
                and isinstance(p, dict) and set(p) in ({"board", "project"}, {"board", "project", "sim"})
                and p["board"] == self.info["board"]
                and isinstance(p["project"], str) and re.fullmatch(r"[\w.-]{1,48}", p["project"]),
                "BAD_INPUT", "请核对板卡和项目名，项目名只使用文字、数字、点、横线或下划线")
        self.approved()
        with self.lock:
            require(not self.closed and len(self.projects) < 4, "PROJECT_LIMIT", "入口已关闭或已接入四个项目")
            require(all(pr.name != p["project"] for pr in self.projects.values()),
                    "PROJECT_EXISTS", "该授权已有同名项目，请先结束原进程或另取项目名")
            project = Project(p["project"], client)
            project.local_sim = p.get("sim") is True and self.info["target"] == "local"
            try:
                ready = dict(v=PROTOCOL, ok=True, station=self.info["target"], board=self.info["board"],
                             program_id=self.info["id"], result=dict(id=project.id, project=project.name))
                client.sendall(json.dumps(ready).encode() + b"\n")
                self.projects[project.id] = project
            except Exception:
                project.close()
                raise

    def observe(self, request, result):
        with self.lock:
            for project in self.projects.values():
                project.observe(request, result)

    def preview_for(self, request):
        # Never let a program label its own request as a browser preview.
        with self.lock:
            for pr in self.projects.values():
                if pr.online and pr.preview and request == pr.deploy_request:
                    return pr.preview
                if (pr.preview and not pr.deploy_request and pr.online and request["session"] == pr.session
                        and pr.session == SESSION_PREFIX + request["params"]["request_id"]):
                    return pr.preview
        raise Fault("DENIED", "此网页会话未获准读取画面")

    def screen(self, project, p, recipient):
        require(access.supports(self.info["scope"], "screen"), "DENIED", "当前模式不允许截图")
        key = p["request_id"]
        preview = dict(project=project.id, name=project.name, recipient=recipient)
        if "policy" in p:
            preview["policy"] = p["policy"]
        step = p["step"]
        if step == "request":
            require(project.can_capture, "CLI_INCOMPATIBLE", "请先检查设备并确认项目支持截图")
        action = "screen.status" if step == "capture" else "screen." + step
        request = dict(v=1, action=action, session=SESSION_PREFIX + key, params=dict(board=p["board"], request_id=key))
        status = self.invoke(request, preview)
        if step == "request":
            with self.lock:
                attached = self.projects.get(project.id) is project
                if attached:
                    project.pending_screen = (request, preview)
            if not attached:
                with contextlib.suppress(Fault):
                    self.invoke(dict(request, action="screen.cancel"), preview)
                raise Fault("PROJECT_OFFLINE", "项目已断开，请重新接入")
        elif status["state"] not in ("pending", "approved", "reading"):
            self.forget_screen(project, key)
        if step != "capture" or status["state"] == "pending":
            return status
        require(status["state"] != "rejected", "SCREEN_REJECTED", "接板人已拒绝截图")
        require(status["state"] != "reading", "CHECK_BUSY", "本次截图正在读取")
        require(status["state"] == "approved", "SCREEN_EXPIRED", "截图申请已失效或已使用")
        try:
            result = project.check(preview, key)
            require(result["code"] == "OK", result["code"], "无法取得本次截图")
        except Fault as exc:
            if exc.code == "CHECK_BUSY":
                raise
            # Failure before the physical read must not leave a reusable approval.
            with contextlib.suppress(Fault):
                self.invoke(dict(request, action="screen.cancel"), preview)
            self.forget_screen(project, key)
            raise
        self.forget_screen(project, key)
        return dict(id=status["id"], state="delivered", screenshot=result["screenshot"])

    def forget_screen(self, project, key):
        with self.lock:
            if project.pending_screen and project.pending_screen[0]["params"]["request_id"] == key:
                project.pending_screen = None

    def check(self, p, recipient=None):
        require(p["target"] == self.info["target"] and p["board"] == self.info["board"],
                "TARGET_CHANGED", "目标与授权不符，未切换设备")
        self.approved()
        if recipient and self.info["scope"] in access.PROFILES:
            require(p.get("policy") == self.info["scope"], "STALE_REQUEST", "授权模式已更改，请重新检查项目")
        with self.lock:
            project = self.projects.get(p["project"])
        require(project, "PROJECT_OFFLINE", "项目已退出或已重新接入，请重新选择")
        # Do not hold any broker/station lock while the worker calls back.
        if recipient and p["step"] in ("list", "submit"):
            require(access.supports(self.info["scope"], "deploy"), "DENIED", "当前模式不允许部署")
            require(project.can_deploy, "CLI_INCOMPATIBLE", "请先检查项目和客户端部署能力")
            context = dict(recipient=recipient, project=project.id, name=project.name)
            if "expect" in p:
                context["expect"] = p["expect"]
            elif "installed" in p:
                context["expect"] = dict(current=p["installed"])
            if "policy" in p:
                context["policy"] = p["policy"]
            reply = project.check(context, p["request_id"], p)
            require(reply["code"] == "OK", reply["code"], "设备未确认应用方案")
            result = dict(deployment=reply["deployment"])
        else:
            result = self.screen(project, p, recipient) if recipient else project.check()
        self.approved()
        with self.lock:
            require(self.projects.get(project.id) is project, "PROJECT_OFFLINE", "检查期间项目连接已改变")
        return dict(result, checked_at=time.time(), **p)
