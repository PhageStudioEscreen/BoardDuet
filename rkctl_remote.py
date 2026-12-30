#!/usr/bin/env python3
"""Self-contained Python 3.9+ client. Copy this file alone to the build host."""
# MIT License
#
# Copyright (c) 2026 egahp
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
import argparse
import base64
import contextlib
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import selectors
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import uuid

# Explicit targets are intentionally a subset of the existing CLI.
STATION_READS = ("doctor", "devices.list")
WEB_SUPPORTED = sys.platform == "linux" and sys.version_info >= (3, 10)
SIM_SOURCE = None  # populated for the standalone distribution
CHUNK = 512 * 1024
FILE_ACTIVE = ("pending", "approved", "uploading", "reading", "writing", "downloading")


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def print_result(response, machine=True):
    result = response.get("result", response)
    if machine:
        print(json.dumps(response, ensure_ascii=False), flush=True)
    elif isinstance(result, dict) and "text" in result:
        print(result["text"], flush=True)
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


class ReplyError(Exception):
    def __init__(self, response):
        self.response = response
        super().__init__(response["error"])


def send_blocks(path, write):
    with path.open("rb") as f:
        offset = 0
        for block in iter(lambda: f.read(CHUNK), b""):
            ack = write(offset, base64.b64encode(block).decode("ascii"))
            offset += len(block)
            if ack.get("offset") != offset:
                raise ValueError("上传分块回执不匹配")


class Client:
    def __init__(self, config, local=False, board=None, session="cli"):
        self.config, self.local, self.board, self.session = config, local, board, session
        if not local and (not config.get("pin") or config.get("v") != 1):
            raise ValueError("需要 v1 配对文件和服务证书指纹")

    def call(self, action, *, station=None, **params):
        cfg = self.config
        params.setdefault("board", self.board)
        payload = {"v": 1, "action": action, "params": params, "session": self.session}
        if station is not None:
            if not self.local or action not in STATION_READS:
                raise ValueError("仅可信本机客户端可按站点查询诊断或设备列表")
            if not station or not params["board"]:
                raise ValueError("请指定 --station 和 --board")
            payload["station"] = "" if station == "local" else station
            params["verify_board"] = True
        timeout = max(60, params.get("timeout", 0) * 3 + 30)
        if action in ("peer.live", "peer.ping", "peer.leave", "program.probe"):
            timeout = 6
        if action == "peer.program_offer":
            timeout = 10
        address = ("127.0.0.1", int(cfg["port"]))
        if self.local:
            conn = http.client.HTTPConnection(*address, timeout=timeout)
        else:
            # A private, pinned certificate. Compare before sending ANY request bytes.
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            conn = http.client.HTTPSConnection(*address, context=ctx, timeout=timeout)
        try:
            conn.connect()
            if not self.local:
                pin = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
                if not hmac.compare_digest(pin, cfg["pin"]):
                    raise ReplyError({"v": 1, "ok": False, "code": "WRONG_INSTANCE", "error": "实例指纹不匹配"})
            conn.request("POST", "/v1", json.dumps(payload, ensure_ascii=False).encode(),
                         {"Authorization": "Bearer " + cfg["token"], "Content-Type": "application/json"})
            response = json.loads(conn.getresponse().read())
        finally:
            conn.close()
        if not response.get("ok"):
            raise ReplyError(response)
        return response

    def stage(self, path, expected):
        path = Path(path)
        start = self.call("artifact.begin", size=path.stat().st_size, sha256=expected)
        upload = start["result"]["upload"]
        try:
            send_blocks(path, lambda offset, data: self.call("artifact.chunk", upload=upload,
                                                            offset=offset, data=data)["result"])
            return upload
        except (Exception, KeyboardInterrupt):
            self.abort_upload(upload)
            raise

    def abort_upload(self, upload):
        with contextlib.suppress(ReplyError, OSError, ValueError, http.client.HTTPException):
            self.call("artifact.abort", upload=upload)

    def upload(self, path):
        upload = self.stage(path, sha256(Path(path)))
        try:
            return self.call("artifact.finish", upload=upload)
        except (Exception, KeyboardInterrupt):
            self.abort_upload(upload)
            raise

    def download(self, info, target, *, read=None, confirm=None):
        if os.path.lexists(target):
            raise ValueError("目标文件已存在，未覆盖")
        if type(info["size"]) is not int or info["size"] < 0:
            raise ValueError("文件长度无效")
        temp = target.with_name(uuid.uuid4().hex + ".part")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        try:
            with os.fdopen(fd, "wb") as out:
                while out.tell() < info["size"]:
                    block = (read(out.tell()) if read else self.call("artifact.read",
                             artifact_id=info["artifact_id"], offset=out.tell())["result"])
                    data = base64.b64decode(block["data"], validate=True)
                    if (not data or len(data) > min(CHUNK, info["size"]-out.tell())
                            or (read and block.get("offset") != out.tell()+len(data))):
                        raise ValueError("文件分块长度或位置不符")
                    out.write(data)
            if sha256(temp) != info["artifact_id"]:
                raise ValueError("文件摘要不匹配")
            if confirm:
                confirm()
            os.link(temp, target)
        finally:
            temp.unlink(missing_ok=True)

    def watch(self, job, after, machine, timeout):
        deadline = time.monotonic() + timeout
        while True:
            result = self.call("job.get", job=job)
            events = self.call("events", job=job, after=after)["result"]
            if events["gap"]:
                print_result({"type": "gap", "cursor": after}, machine)
            for event in events["events"]:
                print_result(event, machine)
            after = events["cursor"]
            state = result["result"]["state"]
            if state not in ("running", "queued", "cancelling", *FILE_ACTIVE) and len(events["events"]) < 300:
                print_result(result, machine)
                return 0 if state == "succeeded" else 3
            if time.monotonic() > deadline:
                raise ReplyError(dict(v=1, ok=False, code="TIMEOUT", error="停止等待，任务未取消"))
            if not events["events"]:
                time.sleep(0.4)

    def follow(self, after, lines, machine, timeout, raw):
        deadline = time.monotonic() + timeout if timeout else None
        while not deadline or time.monotonic() < deadline:
            args = {"lines": lines, "raw": raw}
            if after is not None:
                args["after"] = after
            result = self.call("serial.tail", **args)
            batch = result["result"]
            after = batch["cursor"]
            if batch["gap"] or batch["text"] or batch.get("events"):
                if machine or raw:
                    print_result(result)
                else:
                    if batch["gap"]:
                        print("[历史已轮转]", file=sys.stderr)
                    print(batch["text"], end="", flush=True)
            else:
                time.sleep(0.25)
        return 0


def program_socket(handle):
    if sys.platform != "linux" or not hasattr(socket, "SO_PEERCRED"):
        raise ValueError("受限程序入口需要 Linux 编译端")
    if not re.fullmatch(r"[0-9]{1,10}:[0-9a-f]{32}", handle):
        raise ValueError("请使用编译端返回的完整 --program 标识")
    return Path("/tmp") / ("boardduet-" + handle.replace(":", "-")) / "rpc"


def peer_uid(sock):
    return struct.unpack("iII", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]


class ProgramClient(Client):
    """One fixed Linux broker; never load the workstation or legacy pairing profile."""
    def __init__(self, handle, board, session="cli"):
        self.handle = handle
        self.path = program_socket(handle)
        self.manager = int(handle.split(":")[0])
        self.grant = handle.split(":")[1]
        self.station = None
        self.board, self.session, self.local = board, session, False

    @contextlib.contextmanager
    def connect(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(65)
            try:
                sock.connect(str(self.path))
            except (FileNotFoundError, ConnectionRefusedError) as exc:
                raise ReplyError(dict(v=1, ok=False, code="GRANT_EXPIRED",
                                      error="程序入口未运行或已失效，请重新申请")) from exc
            if peer_uid(sock) != self.manager or sock.recv(1) != b"1":
                raise ReplyError(dict(v=1, ok=False, code="WRONG_ACCOUNT", error="程序或工作台的系统账户不匹配"))
            yield sock

    def call(self, action, *, station=None, **params):
        if station is not None or not self.board:
            raise ValueError("程序授权已固定站点，请明确指定 --board")
        params.setdefault("board", self.board)
        request = dict(v=1, action=action, session=self.session, params=params)
        with self.connect() as sock:
            sock.sendall(json.dumps(request, ensure_ascii=False).encode() + b"\n")
            with sock.makefile("rb") as stream:
                response = json.loads(stream.readline())
        if not isinstance(response, dict) or response.get("v") != 1:
            raise ValueError("程序回执格式错误")
        if response.get("ok") is not True:
            raise ReplyError(response)
        self.verify_route(response)
        if action == "doctor" and response["result"]["program"]["id"] != self.grant:
            raise ReplyError(dict(v=1, ok=False, code="WRONG_INSTANCE", error="回执与程序授权不匹配"))
        return response

    def verify_route(self, response, *, attaching=False):
        # Check every chunk and acknowledgement, not just the final CLI response.
        station = response.get("station")
        if not isinstance(station, str) or not re.fullmatch(r"local|(?:program|shared|server)-[0-9a-f]{64}", station):
            raise ReplyError(dict(v=1, ok=False, code="WORKSTATION_INCOMPATIBLE", error="工作台未返回有效站点，请更新工作台"))
        if self.station is not None and self.station != station:
            raise ReplyError(dict(v=1, ok=False, code="WRONG_STATION", error="程序回执的站点已改变"))
        if response.get("board") != self.board:
            raise ReplyError(dict(v=1, ok=False, code="WRONG_BOARD", error="程序回执与目标设备不符"))
        if response.get("program_id") != self.grant or (not attaching and response.get("session") != self.session):
            raise ReplyError(dict(v=1, ok=False, code="WRONG_GRANT", error="程序回执与授权或会话不匹配"))
        self.station = station

    def web_serve(self, project, machine):
        """Opt-in, foreground, single-grant worker. No listener or stored credential."""
        if not WEB_SUPPORTED:
            raise ValueError("请在 Linux 编译端使用 Python 3.10 或更高版本接入 EScreen 项目")
        root = Path.cwd().resolve()
        helper = SIM_SOURCE
        if helper is None and Path(__file__).name == "rkctl_remote.py":
            path = Path(__file__).resolve().parent/"boardduet/sim_session.py"
            if path.is_file():
                helper = path.read_text("utf-8")
        request = dict(v=1, action="web.attach", session=self.session, params=dict(board=self.board, project=project))
        if helper and hasattr(socket, "recv_fds"):
            request["params"]["sim"] = True
        with self.connect() as sock, sock.makefile("rb") as stream:
            sock.sendall(json.dumps(request).encode() + b"\n")
            ready = json.loads(stream.readline(4096))
            if not ready.get("ok"):
                raise ReplyError(ready)
            if ready.get("v") != 1 or ready["ok"] is not True:
                raise ValueError("编译端未确认原授权和站点，请核对工作台版本")
            self.verify_route(ready, attaching=True)
            station = self.station
            print_result(ready, machine)
            sock.settimeout(None)
            while raw := stream.readline(16385):
                cmd = json.loads(raw)
                if helper and station == "local" and cmd == {"v": 1, "action": "simulate"}:
                    # The manager passes a connected socket, not code, a
                    # command, a path or a network endpoint.
                    import threading
                    sock.sendall(b"S")
                    _, fds, _, _ = socket.recv_fds(sock, 1, 1)
                    if len(fds) != 1:
                        raise ValueError("模拟通道已断开")
                    with socket.socket(fileno=fds[0]) as channel:
                        proc = subprocess.Popen([sys.executable, "-I", "-B", "-u", "-c",
                            "__name__='bd_preview'\n"+helper+"\nsupervise(attached=True)"],
                            stdin=channel, stdout=channel, stderr=subprocess.DEVNULL, cwd=root)
                    threading.Thread(target=proc.wait, daemon=True).start()
                    continue
                deploy = isinstance(cmd, dict) and cmd.get("action") in ("deploy-list", "deploy")
                workspace = isinstance(cmd, dict) and cmd.get("action") in ("app-info", "app-save", "build-stage")
                fields = {"v", "action", "session"}
                if workspace:
                    fields.add("workspace")
                    data = cmd.get("workspace")
                    extra = {"app-info": set(), "app-save": {"changes"}, "build-stage": {"manifest", "fingerprint"}}
                    if (not isinstance(data, dict) or set(data) != {"app"} | extra[cmd["action"]]
                            or not isinstance(data["app"], str) or not re.fullmatch("[A-Za-z_][A-Za-z_0-9]{0,99}", data["app"])
                            or cmd["action"] == "build-stage" and not all(isinstance(data[k], str)
                                and re.fullmatch("[a-f0-9]{64}", data[k]) for k in ("manifest", "fingerprint"))):
                        raise ValueError("无效的工作区操作")
                if deploy and cmd["action"] == "deploy":
                    fields.add("pick")
                    if not isinstance(cmd.get("pick"), str) or not re.fullmatch(
                            r"install:[0-9a-f]{64}|(?:launch|rollback|uninstall|restore):[A-Za-z_][A-Za-z0-9_]{0,99}", cmd["pick"]):
                        raise ValueError("无效的单应用选项")
                if (len(raw) > (16384 if workspace else 1024) or not raw.endswith(b"\n") or not isinstance(cmd, dict)
                        or set(cmd) != fields or cmd["v"] != 1 or not workspace and cmd["action"] not in (
                            "status", "screenshot", "deploy-list", "deploy", "developer-key", "prepare-key")
                        or not isinstance(cmd["session"], str) or not re.fullmatch(r"pgsweb-[0-9a-f]{32}", cmd["session"])):
                    raise ValueError("拒绝未定义的网页操作")
                result = self.project_status(root, station, cmd["session"], cmd["action"], cmd.get("pick"), cmd.get("workspace"))
                sock.sendall(json.dumps(dict(result, v=1, session=cmd["session"])).encode() + b"\n")
                del result
        return 0

    def project_status(self, root, station, session, operation="status", pick=None, workspace=None):
        """Only fixed PGS operations as the approved UID. Never accept paths or argv."""
        cli = root / "tools/escreen"
        report = dict(version="", sdk="NOT_CHECKED", code="CLI_MISSING")
        if not cli.is_file() or cli.is_symlink() or not root.samefile("."):
            return report

        def run(seconds, *argv, stdin=subprocess.DEVNULL):
            # A noisy or hung project must not exhaust the account's memory or
            # leave a child waiting indefinitely on a device RPC.
            with subprocess.Popen([sys.executable, "-I", "-B", str(cli), *argv, "--json"], cwd=root,
                                  env=dict(PATH=os.defpath, HOME=str(Path.home()), LC_ALL="C.UTF-8",
                                           PGS_RKCTL_REMOTE=str(Path(__file__).resolve())),
                                  stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  start_new_session=True) as child:
                try:
                    data = bytearray()
                    deadline = time.monotonic() + seconds
                    with selectors.DefaultSelector() as selector:
                        selector.register(child.stdout, selectors.EVENT_READ)
                        while True:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0 or not selector.select(remaining):
                                raise subprocess.TimeoutExpired(child.args, seconds)
                            block = os.read(child.stdout.fileno(), 8192)
                            if not block:
                                break
                            data.extend(block)
                            if len(data) > (600000 if argv[:2] == ("device", "screenshot") else 65536):
                                raise ValueError("CLI 响应过长")
                    child.wait(timeout=max(0, deadline - time.monotonic()))
                except (subprocess.TimeoutExpired, KeyboardInterrupt, ValueError, OSError):
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(child.pid, 9)
                    raise
            reply = json.loads(data)
            if (reply["v"] != 1 or reply["cli"] != "escreen" or reply["status"] not in ("ok", "error")
                    or not isinstance(reply["result"], dict)
                    or not re.fullmatch(r"[0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8}", reply["version"])
                    or (report["version"] and reply["version"] != report["version"])
                    or (child.returncode == 0) != (reply["status"] == "ok")):
                raise ValueError("不兼容的 CLI")
            code = "OK" if not child.returncode else reply["errors"][0]["code"]
            if not re.fullmatch("[A-Z][A-Z0-9_]{0,63}", code) or (child.returncode and code == "OK"):
                raise ValueError("错误码无效")
            return reply["version"], code, reply["result"]

        report["code"] = "CLI_INCOMPATIBLE"
        try:
            version, code, caps = run(5, "capabilities")
            if (code != "OK" or caps.get("transport") != "boardduet.program.v1" or not isinstance(caps.get("commands"), list)
                    or not {"doctor --device", "device status"}.issubset(caps["commands"])):
                return report
            report.update(version=version, code="BAD_REPLY")
            if operation in ("app-info", "app-save"):
                if "app-info" not in caps["commands"]:
                    return dict(code="CLI_INCOMPATIBLE")
                if operation == "app-save":
                    with tempfile.TemporaryFile() as changes:
                        changes.write(json.dumps(workspace["changes"], ensure_ascii=False).encode())
                        changes.seek(0)
                        _, code, data = run(10, "app-info", workspace["app"], "--update", stdin=changes)
                else:
                    _, code, data = run(10, "app-info", workspace["app"])
                return dict(code=code, info=data if code == "OK" else {})
            if operation == "build-stage":
                if "device build-stage" not in caps["commands"]:
                    return dict(code="CLI_INCOMPATIBLE")
                key = session.removeprefix("pgsweb-")
                _, code, data = run(2170, "device", "build-stage", workspace["app"],
                                    "--manifest="+workspace["manifest"], "--fingerprint="+workspace["fingerprint"],
                                    "--station="+station, "--board="+self.board, "--program="+self.handle,
                                    "--session=workspace-"+key, "--request-id=stage-"+key)
                if code != "OK":
                    return dict(code=code)
                if (data.get("station") != station or data.get("board") != self.board
                        or data.get("program_id") != self.grant or data.get("session") != "workspace-"+key):
                    return dict(code="BAD_REPLY")
                return dict(code=code, sha256=data["transfer"]["sha256"])
            extra = []
            if operation in ("developer-key", "prepare-key"):
                if "developer-key" not in caps["commands"]:
                    return dict(report, code="CLI_INCOMPATIBLE")
                if operation == "prepare-key":
                    extra.append("--prepare")
                _, code, key = run(12, "developer-key", "--challenge="+session.removeprefix("pgsweb-"), *extra)
                if code == "OK":
                    return dict(code=code, public_key=key["public_key"], proof=key["proof"])
                return dict(code=code)
            if operation in ("deploy-list", "deploy"):
                if "device "+operation not in caps["commands"]:
                    return dict(report, code="CLI_INCOMPATIBLE")
                if operation == "deploy":
                    extra = ["--pick="+pick, "--request-id="+session.removeprefix("pgsweb-")]
            elif operation == "screenshot":
                if "device screenshot" not in caps["commands"]:
                    return dict(report, code="CLI_INCOMPATIBLE")
                extra = ["--inline", "--request-id="+session.removeprefix("pgsweb-")]
            else:
                try:
                    _, sdk, _ = run(18, "doctor", "--device")
                    report["sdk"] = sdk
                except subprocess.TimeoutExpired:
                    report["sdk"] = "TIMEOUT"
            _, code, device = run(35 if operation != "status" else 24, "device", operation, "--station="+station, "--program="+self.handle,
                                  "--board="+self.board, "--session="+session, *extra)
            if code == "OK":
                expected = dict(station=station, board=self.board, program_id=self.grant, session=session, adb="online")
                if not all(device.get(k) == v for k, v in expected.items()):
                    return report
                report["system"] = device["system"]
                if operation == "screenshot":
                    report["screenshot"] = device["screenshot"]
                elif operation == "status":
                    report["signing"] = "developer-key" in caps["commands"]
                    report["screen"] = "device screenshot" in caps["commands"] and device.get("can_request_screen") is True
                    report["deploy"] = {"device deploy", "device deploy-list"} <= set(caps["commands"]) and device.get("can_deploy") is True
            report["code"] = code
        except subprocess.TimeoutExpired:
            report["code"] = "TIMEOUT"
        except (OSError, ValueError, TypeError, IndexError, KeyError, AttributeError, RecursionError):
            pass
        return report

    def frame(self, opts):
        """PGS receives one raw frame, never a path, arbitrary command or reusable read."""
        key = dict(request_id=opts.request_id)
        if re.fullmatch("pgsweb-[0-9a-f]{32}", self.session):
            # The broker has already collected a decision for this exact project.
            return self.call("screen.take", **key)
        deadline = time.monotonic() + (opts.timeout or 120)
        row = self.call("screen.request", **key)["result"]
        try:
            while row["state"] == "pending":
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ReplyError(dict(v=1, ok=False, code="TIMEOUT", error="等待接板人确认截图超时"))
                time.sleep(min(.5, remaining))
                row = self.call("screen.status", **key)["result"]
            if row["state"] != "approved":
                code = "SCREEN_REJECTED" if row["state"] == "rejected" else "SCREEN_EXPIRED"
                raise ReplyError(dict(v=1, ok=False, code=code, error="接板人未允许本次截图"))
            if time.monotonic() >= deadline:
                raise ReplyError(dict(v=1, ok=False, code="TIMEOUT", error="等待接板人确认截图超时"))
            return self.call("screen.take", **key)
        except (Exception, KeyboardInterrupt):
            with contextlib.suppress(Exception):
                self.call("screen.cancel", **key)
            raise

    def transfer(self, opts):
        status = self.call("doctor")["result"]
        if "transfer.request" not in status.get("capabilities", []):
            raise ReplyError(dict(v=1, ok=False, code="DENIED", error="请先申请逐次确认的文件传输权限"))
        if len(opts.args) != 2 or not opts.request_id:
            raise ValueError("请指定源文件、目标文件和唯一的 --request-id")
        timeout = 120 if opts.timeout is None else opts.timeout
        if not 0 < timeout <= 300:
            raise ValueError("传输等待时间须大于 0 且不超过 300 秒")
        maximum = status["program"]["max_bytes"]
        push = opts.action == "adb.push"
        local = Path(opts.args[0 if push else 1])
        spec = dict(request_id=opts.request_id, direction=opts.op, path=opts.args[1 if push else 0],
                    purpose=opts.purpose or "")
        if push:
            if not local.is_file() or not 0 < local.stat().st_size <= maximum:
                raise ValueError("请选择不超过限制的非空普通文件")
            spec.update(size=local.stat().st_size, sha256=sha256(local))
        else:
            if os.path.lexists(local) or not local.parent.is_dir():
                raise ValueError("请指定已有目录下的新文件，不覆盖已有内容")
            spec["limit"] = min(maximum, 16*1024**2) if opts.max_bytes is None else opts.max_bytes
        response = self.call("transfer.request", **spec)
        receipt = response["result"]
        if (receipt["target"] != status["workspace"]["adb"] or receipt["board"] != self.board
                or any(receipt.get(k) != v for k, v in spec.items())):
            raise ValueError("设备或文件申请回执不匹配")
        if opts.submit_only or (push and receipt["state"] == "succeeded"):
            return response
        key = dict(request_id=opts.request_id, job=receipt["job_id"])
        deadline = time.monotonic() + timeout
        writing = started = False

        def check_time():
            if time.monotonic() >= deadline:
                raise ReplyError(dict(v=1, ok=False, code="TIMEOUT", request_id=opts.request_id,
                                      error="文件传输等待超时，请用原请求号查询状态"))

        def lookup():
            reply = self.call("job.find", request_id=opts.request_id)
            if reply["result"]["job_id"] != key["job"]:
                raise ValueError("请求号对应的任务已改变")
            return reply

        def wait_for(reply, state):
            while reply["result"]["state"] == state:
                check_time()
                time.sleep(min(.4, max(0, deadline-time.monotonic())))
                reply = lookup()
            return reply

        def expect(reply, state):
            row = reply["result"]
            if row["state"] != state or row["job_id"] != key["job"]:
                raise ReplyError(dict(v=1, ok=False, code=row.get("code", "TRANSFER_STATE"),
                                      request_id=opts.request_id, state=row["state"],
                                      error=row.get("error") or "文件请求状态为 "+row["state"]+"，请查询原请求号，不要重复操作"))
            return row

        def block(action, offset, **params):
            check_time()
            return self.call(action, **key, offset=offset, **params)["result"]

        try:
            response = wait_for(response, "pending")
            expect(response, "approved")
            check_time()
            response = self.call(opts.action, **key)
            started = True
            if push:
                expect(response, "uploading")
                send_blocks(local, lambda offset, data: block("transfer.chunk", offset, data=data))
                check_time()
                # A lost commit reply may mean the board has already written
                # the file. Only query the original request; never replay it.
                writing = True
                try:
                    response = self.call("transfer.commit", **key)
                except (OSError, ValueError, ReplyError):
                    response = lookup()
                response = wait_for(response, "writing")
                expect(response, "succeeded")
            else:
                response = wait_for(response, "reading")
                row = expect(response, "downloading")
                if not 0 < row["size"] <= spec["limit"]:
                    raise ValueError("文件超出批准的长度限制")
                def confirm():
                    nonlocal response
                    check_time()
                    response = self.call("transfer.finish", **key, size=row["size"], sha256=row["sha256"])
                    expect(response, "succeeded")
                self.download(dict(size=row["size"], artifact_id=row["sha256"]), local,
                              read=lambda offset: block("transfer.read", offset), confirm=confirm)
            return response
        except (Exception, KeyboardInterrupt) as exc:
            # A lost begin reply may already have allocated a snapshot. A known
            # competing start, however, must not abort the successful reader.
            competing = isinstance(exc, ReplyError) and exc.response.get("code") == "NOT_APPROVED"
            if not writing and (started or (response["result"]["state"] in ("pending", "approved") and not competing)):
                with contextlib.suppress(OSError, ValueError, ReplyError):
                    self.call("transfer.abort", **key)
            if writing and not isinstance(exc, KeyboardInterrupt):
                if isinstance(exc, ReplyError) and exc.response.get("state") in ("failed", "unknown"):
                    raise
                raise ReplyError(dict(v=1, ok=False, code="RESULT_UNKNOWN", request_id=opts.request_id,
                                      error="写入结果尚未确认，只用 job find --request-id 查询原请求，不要重写")) from exc
            raise


class CommandParser(argparse.ArgumentParser):
    def error(self, message):
        # A device command after -- may have its own --json option.
        argv = sys.argv[1:]
        flags = argv[:argv.index("--")] if "--" in argv else argv
        if "--json" in flags or "--jsonl" in flags:
            print_result(dict(v=1, ok=False, code="BAD_INPUT", error=message))
            self.exit(2)
        super().error(message)


def parse_args(local):
    parser = CommandParser(prog="rkctl" if local else "rkctl-remote",
        description="BoardDuet 设备命令" + ("；本机另有 serve / stop / pair / install-remote / revoke / tunnel" if local else " · SSH 反向转发客户端"))
    parser.add_argument("--board", action="append")
    parser.add_argument("--session", default=os.environ.get("RK_SESSION", "cli"))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--jsonl", action="store_true")
    parser.add_argument("--timeout", type=lambda s: float(s.rstrip("s")))
    parser.add_argument("--after", type=int)
    parser.add_argument("--lines", type=int)
    parser.add_argument("--text")
    parser.add_argument("--hex")
    parser.add_argument("--no-eol", action="store_true")
    parser.add_argument("--raw", action="store_true")
    parser.add_argument("--follow", action="store_true", help="跟随串口输出，Ctrl+C 只停止订阅")
    parser.add_argument("--mode", choices=["fastboot", "rockusb"])
    parser.add_argument("--source")
    parser.add_argument("--build")
    parser.add_argument("--parts", type=lambda s: s.split(","))
    parser.add_argument("--image", action="append", metavar="PART=FILE|FILE",
                        help="flash plan: PART=FILE；notify: 单张 PNG/JPEG 文件")
    parser.add_argument("--title", help="notify 提示标题（可选）")
    parser.add_argument("--purpose", help="flash plan: 给接板人看的更新用途，单行，最多 160 字")
    parser.add_argument("--artifact", action="append", metavar="PART=SHA256")
    parser.add_argument("--plan")
    parser.add_argument("--reboot", action="store_true")
    parser.add_argument("--confirm")
    parser.add_argument("--request-id")
    parser.add_argument("--max-bytes", type=int, help="受限 adb pull 的取回上限（字节）")
    parser.add_argument("--submit-only", action="store_true", help="只提交文件申请，不等待或传输")
    parser.add_argument("--version", help="job verify 期望的 uname -r")
    groups = ["doctor", "devices", "serial", "adb", "flash", "job", "artifact"]
    if local:
        groups.extend(("station", "program"))
        parser.add_argument("--user", help="受限程序使用的独立 Linux 账户")
        parser.add_argument("--scope", choices=["full", "ask", "read", "propose", "version", "files", "screen", "deploy"],
                            help="full 完全接管（默认），ask 每次询问，read 只读，或单项权限")
        parser.add_argument("--minutes", type=int, choices=(1440, 10080, 43200, 525600, 0),
                            help="程序授权：1440 一天，10080 一周，43200 一个月，525600 一年，0 永久（默认）")
        parser.add_argument("--id", help="接板端的程序申请编号")
        parser.add_argument("--job-id", help="接板端文件申请的任务号")
        parser.add_argument("--station", metavar="ID", action="append",
                            help="完整 ID 或 local；支持 doctor / devices list / program request，需指定 --board")
    else:
        groups.append("notify")
        groups.append("preview")
        groups.append("capabilities")
        groups.append("web")
        groups.append("deploy")
        parser.add_argument("--pick", help="部署选项标识，仅用于 deploy plan/submit")
        parser.add_argument("--project", help="web serve：项目显示名称；preview：已接入的项目编号")
        parser.add_argument("--program", action="append", metavar="UID:ID", help="使用独立的 Linux 程序授权，不读取配对文件")
    parser.add_argument("group", choices=groups, help="station list：列出站点；program targets/request/list/approve/revoke/approve-file/reject-file：程序授权" if local else
                        "capabilities：核对客户端；web serve：接入 EScreen 项目；deploy list/plan/submit/receipt：单应用方案；notify：发送图文")
    parser.add_argument("op", nargs="?", help="devices list/wait --mode rockusb | serial open/close/claim/release/send/exec/tail/expect | "
                        "adb wait/shell/push/pull/reboot/log/connect/disconnect/version (program) | flash scan (local)/plan/request/withdraw/reject (local)/run | "
                        "job list/get/find/logs/watch/verify/cancel | artifact upload")
    parser.add_argument("args", nargs="*")
    argv = sys.argv[1:]
    # argparse must never interpret device-side flags such as --version or --help.
    sep = argv.index("--") if "--" in argv else len(argv)
    if not local and any(arg == "--station" or arg.startswith("--station=") for arg in argv[:sep]):
        parser.error("rkctl-remote 只访问已配对或已授权的设备，不支持 --station")
    opts = parser.parse_intermixed_args(argv[:sep])
    opts.args.extend(argv[sep + 1:])
    opts.action = opts.group + ("." + opts.op if opts.op else "")
    opts.station = getattr(opts, "station", None)
    if opts.station:
        if len(opts.station) != 1 or not opts.station[0].strip() or len(opts.board or []) > 1:
            parser.error("请指定一个完整的 --station ID 和一个 --board 板卡别名")
        opts.station = opts.station[0]
        if opts.args or opts.action not in (*STATION_READS, "program.request"):
            parser.error("--station 只支持 doctor、devices list 和 program request")
    opts.program = getattr(opts, "program", None)
    if opts.group == "deploy":
        allowed = {"group", "op", "args", "action", "board", "session", "program", "pick", "request_id", "json"}
        if (not opts.program or opts.args or opts.op not in ("list", "plan", "submit", "receipt")
                or (opts.pick is not None) != (opts.op in ("plan", "submit"))
                or (opts.request_id is not None) != (opts.op in ("submit", "receipt"))
                or any(k not in allowed and v is not None and v is not False for k, v in vars(opts).items())):
            parser.error("deploy 仅支持受限授权下的 list、plan、submit、receipt")
    elif getattr(opts, "pick", None) is not None:
        parser.error("--pick 仅用于 deploy")
    if opts.group == "preview":
        allowed = {"group", "op", "args", "action", "board", "session", "program", "project", "json"}
        if (not opts.program or opts.op not in ("simulator", "live", "ready")
                or len(opts.args) != (1 if opts.op == "simulator" else 0)
                or opts.args and not re.fullmatch("[A-Za-z0-9_]{1,64}", opts.args[0])
                or opts.project is not None and not re.fullmatch("[a-f0-9]{24}", opts.project)
                or any(k not in allowed and v is not None and v is not False for k, v in vars(opts).items())):
            parser.error("preview simulator APP | preview live | preview ready（需要程序授权，可用 --project 指定项目编号）")
    elif opts.group == "web":
        allowed = {"group", "op", "args", "action", "board", "session", "program", "project", "json", "jsonl"}
        if (opts.op != "serve" or opts.args or not opts.program
                or any(k not in allowed and v is not None and v is not False for k, v in vars(opts).items())):
            parser.error("请从 EScreen 工程目录使用 web serve --program 标识 --board 别名")
    elif getattr(opts, "project", None) is not None:
        parser.error("--project 仅用于 web serve 或 preview")
    if opts.group == "capabilities" and (opts.op or opts.args or opts.program):
        parser.error("capabilities 仅用于离线检查客户端，不接受程序标识或子命令")
    if opts.program:
        if len(opts.program) != 1 or len(opts.board or []) != 1 or not opts.board[0]:
            parser.error("请指定一个 --program 和一个 --board")
        opts.program = opts.program[0]
        if not opts.program:
            parser.error("请提供完整的 --program 标识")
    if opts.action == "adb.version" and (not opts.program or opts.args):
        parser.error("adb version 只接受支持查版本的程序授权，不接受设备命令")
    if opts.action == "adb.frame":
        allowed = {"group", "op", "args", "action", "board", "session", "program", "request_id", "timeout", "json"}
        if (not opts.program or not opts.json or opts.args or not opts.request_id
                or opts.timeout is not None and not 0 < opts.timeout <= 120
                or any(k not in allowed and v is not None and v is not False for k, v in vars(opts).items())):
            parser.error("adb frame 只接受 --program、--board、--request-id、--json、会话及最长 120 秒等待")
    if opts.max_bytes is not None and (not opts.program or opts.action != "adb.pull"):
        parser.error("--max-bytes 仅用于受限 adb pull")
    if opts.submit_only and (not opts.program or opts.action not in ("adb.push", "adb.pull")):
        parser.error("--submit-only 仅用于受限文件申请")
    if opts.action in ("adb.push", "adb.pull") and not opts.program and (opts.request_id or opts.purpose):
        parser.error("逐次文件审批必须使用 --program，不会改用原配对传输")
    if opts.group == "program":
        if opts.args or opts.op not in ("targets", "request", "list", "approve", "revoke", "approve-file", "reject-file"):
            parser.error("请指定正确的程序授权操作")
        if opts.op in ("approve-file", "reject-file"):
            if not opts.id or not opts.job_id or not opts.request_id:
                parser.error("文件审批需指定 --id、--job-id 和 --request-id")
            opts.action = opts.action.replace("-", "_")
        elif opts.job_id or opts.request_id:
            parser.error("请用 program approve-file 或 reject-file 核对文件申请")
        if opts.op == "request" and (not opts.station or not opts.user or opts.id):
            parser.error("申请需要 --station、--board 和 --user")
        if opts.op != "request" and any(v is not None for v in (opts.user, opts.scope, opts.minutes)):
            parser.error("仅申请时可填写账户、范围和有效期")
        if opts.op not in ("list", "targets") and (len(opts.board or []) != 1 or not opts.board[0]):
            parser.error("请明确指定一个 --board")
        if opts.op in ("approve", "revoke") and not opts.id:
            parser.error("请指定接板端的 --id")
    if opts.group == "station" and (opts.op != "list" or opts.args):
        parser.error("仅支持 station list")
    opts.board = opts.board[-1] if opts.board else os.environ.get("RK_BOARD")
    if opts.station and not opts.board:
        parser.error("请选择 --board 板卡别名或设置 RK_BOARD")
    return opts


def main(local_path=None, *, station_reader=None):
    opts = parse_args(bool(local_path))
    machine = opts.json or opts.jsonl
    try:
        action = opts.action
        if action == "capabilities":
            print_result(dict(v=1, ok=True, result=dict(program=1, notify=True, files=1, web=int(WEB_SUPPORTED), screen=1, deploy=1, profiles=1)), machine)
            return 0
        if opts.program:
            c = ProgramClient(opts.program, opts.board, opts.session)
            if action == "web.serve":
                return c.web_serve(opts.project or "EScreen", machine)
            if action == "adb.frame":
                print_result(c.frame(opts))
                return 0
            if action in ("adb.push", "adb.pull"):
                print_result(c.transfer(opts), machine)
                return 0
        else:
            profile = local_path or Path(os.environ.get("RKCTL_PROFILE", Path.home() / ".config/rkctl/client.json"))
            if not profile.is_file():
                raise ReplyError(dict(v=1, ok=False, code="NO_PROFILE",
                                      error="请先启动本机服务" if local_path else "请先安装配对文件或设置 RKCTL_PROFILE"))
            if os.name != "nt" and profile.stat().st_mode & 0o077:
                raise ValueError("配对文件须仅本人可读 (chmod 600)")
            c = Client(json.loads(profile.read_text("utf-8")), bool(local_path), opts.board, opts.session)
        if opts.group == "program":
            params = {}
            if opts.op == "request":
                params = dict(target=opts.station, user=opts.user, scope=opts.scope or "full",
                              minutes=0 if opts.minutes is None else opts.minutes)
            elif opts.id:
                params["id"] = opts.id
                if opts.job_id:
                    params.update(job=opts.job_id, request_id=opts.request_id)
            try:
                result = c.call(action, **params)
            except ReplyError as exc:
                # Legacy dispatchers check for a board before rejecting unknown
                # actions. Directory requests never require a board on this API.
                if opts.op in ("targets", "list") and exc.response.get("code") in ("WRONG_BOARD", "DENIED", "BAD_ACTION"):
                    raise ReplyError(dict(v=1, ok=False, code="UPGRADE_REQUIRED",
                                          error="本机服务尚不支持此程序命令，请在空闲时更新并重启工作台")) from exc
                raise
            print_result(result, machine)
            return 0
        # Finish a scoped read before any implicit upload or other command processing.
        if opts.group == "station" or opts.station:
            if not local_path or not station_reader:
                raise ValueError("请使用接入本机服务的 rkctl 入口")
            print_result(station_reader(c, action, opts.station), machine)
            return 0
        args = opts.args
        params = {k: v for k, v in vars(opts).items() if v is not None and k not in
                  ("group", "op", "action", "station", "program", "args", "json", "jsonl", "board", "session", "image", "artifact",
                   "submit_only", "max_bytes", "job_id")
                  and v is not False}
        if action == "notify":
            params = {"title": opts.title or "", "text": opts.text or ""}
            if opts.image:
                if len(opts.image) != 1 or not Path(opts.image[0]).is_file():
                    raise ValueError("请指定一个本地 PNG 或 JPEG 文件")
                with Path(opts.image[0]).open("rb") as f:
                    image = f.read(720 * 1024 + 1)
                if len(image) > 720 * 1024:
                    raise ValueError("图片超过 720 KiB，请先缩小或压缩")
                params["image"] = base64.b64encode(image).decode("ascii")
        if opts.group == "preview":
            action = "preview.set"
            params = dict(mode=opts.op, app=args[0] if args else "", project=opts.project or "")
        if action == "job.watch":
            return c.watch(args[0], opts.after or 0, machine, opts.timeout or 3600)
        if action == "job.logs":
            action = "events"
            params["job"] = args[0]
            params.setdefault("after", 0)
        if action == "serial.tail" and opts.follow:
            return c.follow(opts.after, opts.lines or 100, machine, opts.timeout, opts.raw)
        if action in ("job.get", "job.cancel", "job.verify"):
            params["job"] = args[0]
        if action in ("serial.exec", "adb.shell"):
            params["args"] = args
        if action == "adb.reboot":
            params["target"] = args[0] if args else ""
        if action == "serial.send" and args:
            params["text"] = " ".join(args)
        if action == "flash.plan":
            params["images"] = dict(s.split("=", 1) for s in (opts.artifact or []))
            for value in opts.image or []:
                key, file = value.split("=", 1)
                params["images"][key] = c.upload(file)["result"]["artifact_id"]
                params.setdefault("names", {})[key] = Path(file).name
        if action == "adb.push":
            params.update(path=args[1], artifact_id=c.upload(args[0])["result"]["artifact_id"])
        if action == "adb.pull":
            params["path"] = args[0]
            target = Path(args[1])
        result = c.upload(args[0]) if action == "artifact.upload" else c.call(action, **params)
        if action == "adb.pull":
            c.download(result["result"], target)
        print_result(result, machine)
        if action == "serial.exec" and result["result"]["exit_code"]:
            return 3
        return 0
    except KeyboardInterrupt:
        return 130
    except ReplyError as exc:
        print_result(exc.response, machine)
        return 2
    except (KeyError, IndexError, OSError, ValueError, http.client.HTTPException) as exc:
        code = "CONNECTION_ERROR" if isinstance(exc, (ConnectionError, TimeoutError, http.client.HTTPException)) else "CLIENT_ERROR"
        print_result({"v": 1, "ok": False, "code": code, "error": str(exc) or "参数缺失"}, machine)
        return 2


if __name__ == "__main__":
    sys.exit(main())
