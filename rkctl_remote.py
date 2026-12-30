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
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import ssl
import sys
import time
import uuid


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


class Client:
    def __init__(self, config, local=False, board=None, session="cli"):
        self.config, self.local, self.board, self.session = config, local, board, session
        if not local and (not config.get("pin") or config.get("v") != 1):
            raise ValueError("需要 v1 配对文件和服务证书指纹")

    def call(self, action, **params):
        cfg = self.config
        params.setdefault("board", self.board)
        payload = {"v": 1, "action": action, "params": params, "session": self.session}
        timeout = max(60, params.get("timeout", 0) * 3 + 30)
        if action in ("peer.live", "peer.ping", "peer.leave"):
            timeout = 6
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
            with path.open("rb") as f:
                offset = 0
                for block in iter(lambda: f.read(512 * 1024), b""):
                    r = self.call("artifact.chunk", upload=upload, offset=offset,
                                  data=base64.b64encode(block).decode())
                    offset = r["result"]["offset"]
            return upload
        except Exception:
            try:
                self.call("artifact.abort", upload=upload)
            except (OSError, ValueError, http.client.HTTPException, ReplyError):
                pass
            raise

    def upload(self, path):
        upload = self.stage(path, sha256(Path(path)))
        return self.call("artifact.finish", upload=upload)

    def download(self, info, target):
        if target.exists():
            raise ValueError("目标文件已存在，未覆盖")
        temp = target.with_name(uuid.uuid4().hex + ".part")
        try:
            with temp.open("xb") as out:
                while out.tell() < info["size"]:
                    r = self.call("artifact.read", artifact_id=info["artifact_id"], offset=out.tell())
                    data = base64.b64decode(r["result"]["data"], validate=True)
                    if not data:
                        raise ValueError("文件传输中断")
                    out.write(data)
            if sha256(temp) != info["artifact_id"]:
                raise ValueError("文件摘要不匹配")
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
            if state not in ("running", "queued", "cancelling") and len(events["events"]) < 300:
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


def parse_args(local):
    parser = argparse.ArgumentParser(prog="rkctl" if local else "rkctl-remote",
        description="BoardDuet 设备命令" + ("；本机另有 serve / stop / pair / install-remote / revoke / tunnel" if local else " · SSH 反向转发客户端"))
    parser.add_argument("--board", default=os.environ.get("RK_BOARD"))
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
    parser.add_argument("--version", help="job verify 期望的 uname -r")
    groups = ["doctor", "devices", "serial", "adb", "flash", "job", "artifact"]
    if not local:
        groups.append("notify")
    parser.add_argument("group", choices=groups, help="notify --text 文字 [--image 图片]：仅向接板人展示提示")
    parser.add_argument("op", nargs="?", help="devices list/wait --mode rockusb | serial open/close/claim/release/send/exec/tail/expect | "
                        "adb wait/shell/push/pull/reboot/log/connect/disconnect | flash scan (local)/plan/request/withdraw/reject (local)/run | "
                        "job list/get/find/watch/verify/cancel | artifact upload")
    parser.add_argument("args", nargs="*")
    argv = sys.argv[1:]
    # argparse must never interpret device-side flags such as --version or --help.
    if "--" in argv:
        sep = argv.index("--")
        opts = parser.parse_intermixed_args(argv[:sep])
        opts.args.extend(argv[sep + 1:])
        return opts
    return parser.parse_intermixed_args(argv)


def main(local_path=None):
    opts = parse_args(bool(local_path))
    machine = opts.json or opts.jsonl
    try:
        profile = local_path or Path(os.environ.get("RKCTL_PROFILE", Path.home() / ".config/rkctl/client.json"))
        if not profile.is_file():
            raise ReplyError(dict(v=1, ok=False, code="NO_PROFILE",
                                  error="请先启动本机服务" if local_path else "请先安装配对文件或设置 RKCTL_PROFILE"))
        if os.name != "nt" and profile.stat().st_mode & 0o077:
            raise ValueError("配对文件须仅本人可读 (chmod 600)")
        c = Client(json.loads(profile.read_text("utf-8")), bool(local_path), opts.board, opts.session)
        action = opts.group + ("." + opts.op if opts.op else "")
        args = opts.args
        params = {k: v for k, v in vars(opts).items() if v is not None and k not in
                  ("group", "op", "args", "json", "jsonl", "board", "session", "image", "artifact")}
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
        if action == "job.watch":
            return c.watch(args[0], opts.after or 0, machine, opts.timeout or 3600)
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
