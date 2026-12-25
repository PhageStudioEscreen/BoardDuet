"""Desktop command entry point; only serve imports the device/backend code."""
import argparse
import http.client
import json
import os
import subprocess
import sys
import webbrowser
from pathlib import Path

import rkctl_remote
from boardduet.core import Fault
from boardduet.pairing import COMMAND, activate, pair, payload, profile


def install_remote(state, args):
    if args.host.startswith("-") or not 1 <= args.port <= 65535:
        raise ValueError("SSH 别名或端口无效")
    ssh = ["ssh", "-T", args.host]
    if not args.replace:
        subprocess.run([*ssh, COMMAND + "check"], check=True)
    client = profile(state, args.port)
    subprocess.run([*ssh, COMMAND + ("install" if args.replace else "create")],
                   input=payload(client).encode(), check=True)
    activate(state, client)


def reopen(state):
    try:
        info = json.loads((state / "local.json").read_text("utf-8"))
        rkctl_remote.Client(info, True).call("doctor")
        url = f"http://127.0.0.1:{int(info['port'])}/"
    except (OSError, ValueError, KeyError, http.client.HTTPException, rkctl_remote.ReplyError):
        return False
    if sys.platform == "linux" and not any(os.getenv(k) for k in ("DISPLAY", "WAYLAND_DISPLAY", "BROWSER")):
        print(f"BoardDuet · {url}")
    elif not webbrowser.open(url):
        print(f"请在浏览器中打开 {url}")
    return True


def main():
    state = Path(os.environ.get("RKCTL_HOME", Path.home() / ".rkctl")).resolve()
    if len(sys.argv) > 1 and sys.argv[1] in ("serve", "pair", "revoke", "tunnel", "stop", "install-remote"):
        from boardduet.server import serve
        parser = argparse.ArgumentParser(prog="rkctl " + sys.argv[1])
        action = sys.argv[1]
        if action == "serve":
            parser.add_argument("--port", type=int, default=8765)
            parser.add_argument("--listen", choices=["127.0.0.1", "0.0.0.0"], default="127.0.0.1",
                                help="Linux 服务监听地址；全接口模式在非回环地址使用 HTTPS")
            parser.add_argument("--remote", action="store_true", help="启用回环 TLS 命令端口 8766")
            parser.add_argument("--open", action="store_true", help="打开 Web 操作台")
        elif action == "pair":
            parser.add_argument("--out", type=Path, required=True)
            parser.add_argument("--port", type=int, default=18766, help="编译服务器回环端口")
        elif action in ("tunnel", "install-remote"):
            parser.add_argument("host", help="SSH 别名或 user@host")
            parser.add_argument("--port", type=int, default=18766, help="编译服务器回环端口")
            if action == "install-remote":
                parser.add_argument("--replace", action="store_true", help="替换远程客户端和现有配对")
        args = parser.parse_args(sys.argv[2:])
        if action == "serve":
            if not (args.open and not args.remote and reopen(state)):
                serve(state, args.port, 8766 if args.remote else None, args.open, args.listen)
        elif action == "pair":
            pair(state, args.out, args.port)
        elif action == "install-remote":
            install_remote(state, args)
        elif action == "tunnel":
            if args.host.startswith("-") or not 1 <= args.port <= 65535:
                parser.error("请核对 SSH 别名和反向转发端口")
            return subprocess.call(["ssh", "-NT", "-o", "ExitOnForwardFailure=yes",
                                    "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3",
                                    "-R", f"127.0.0.1:{args.port}:127.0.0.1:8766", args.host])
        elif action == "stop":
            client = rkctl_remote.Client(json.loads((state / "local.json").read_text("utf-8")), True)
            try:
                client.call("service.stop")
            except rkctl_remote.ReplyError as e:
                sys.exit(str(e))
            print("已通知本机服务退出")
        else:
            if (state / "local.json").exists():
                info = json.loads((state / "local.json").read_text("utf-8"))
                try:
                    rkctl_remote.Client(info, True).call("link.revoke")
                except (OSError, rkctl_remote.ReplyError):
                    pass
            (state / "paired.json").unlink(missing_ok=True)
            (state / "connection.json").unlink(missing_ok=True)
            print("已撤销远程凭据")
        return 0
    return rkctl_remote.main(state / "local.json")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Fault, OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
