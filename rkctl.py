"""Desktop command entry point; only serve imports the device/backend code."""
import argparse
import contextlib
import http.client
import json
import os
import subprocess
import sys
import webbrowser
from pathlib import Path

import rkctl_remote
from boardduet.core import AGENT_TLS_PORT, SSH_RPC_PORT, WEB_PORT, Fault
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


def reopen(state, port=None):
    try:
        info = json.loads((state / "local.json").read_text("utf-8"))
        if not isinstance(info, dict) or (port is not None and port != info.get("port")):
            return False
        # A previous crash can leave local.json pointing at an unrelated listener.
        # Verify the running instance before sending the local management token.
        with contextlib.closing(http.client.HTTPConnection("127.0.0.1", int(info["port"]), timeout=2)) as conn:
            conn.request("GET", "/role")
            response = conn.getresponse()
            if response.status != 200:
                return False
            role = json.loads(response.read(4096))
            if not isinstance(role, dict) or not role.get("private") or (
                    "instance" in info and role.get("instance") != info["instance"]):
                return False
        rkctl_remote.Client(info, True).call("doctor")
        url = f"http://127.0.0.1:{int(info['port'])}/"
    except (OSError, ValueError, KeyError, http.client.HTTPException, rkctl_remote.ReplyError):
        return False
    if sys.platform == "linux" and not any(os.getenv(k) for k in ("DISPLAY", "WAYLAND_DISPLAY", "BROWSER")):
        print(f"BoardDuet · {url}")
    elif not webbrowser.open(url):
        print(f"请在浏览器中打开 {url}")
    return True


def station_directory(client):
    """Only expose routes; never export the workstation's SSH profile."""
    directory = client.call("station.list")["result"]
    rows = [dict(id="local", kind="local", name=directory["host"], board=directory["local"])]
    for row in directory["devices"]:
        # Forward routes may use "account@host" as their display label.
        rows.append(dict(id=row["id"], kind=row["id"].partition("-")[0],
                         name=row["name"].rpartition("@")[2], board=row["board"]))
    return rows


def station_error(code, message):
    raise rkctl_remote.ReplyError(dict(v=1, ok=False, code=code, error=message))


def station_status(client, station):
    # The outer response.board on older relays is just the caller's input.
    status = client.call("doctor", station=station)["result"]
    routed = bool(status.get("operator"))
    if routed != (station != "local") or not status.get("workspace"):
        station_error("UNVERIFIED_STATION", "无法核对目标站点，请检查工作台版本")
    if status.get("board") != client.board or status["workspace"].get("board") != client.board:
        station_error("WRONG_BOARD", "接板端的实际板卡别名与 --board 不符，请核对目标")
    return status


def station_scan(client, station, status):
    scan = client.call("devices.list", station=station)["result"]
    if "workspace" in scan:
        after = scan
    else:
        # Older peers return just the lists. Require their cached scan to
        # match in a second diagnostic on the very same session.
        after = station_status(client, station)
        if after.get("devices") != scan:
            station_error("TARGET_CHANGED", "检测记录已变化，请重新核对站点")
    if (after.get("board") != status["board"] or after.get("operator") != status.get("operator")
            or after["workspace"] != status["workspace"]):
        station_error("TARGET_CHANGED", "检测期间连接、绑定或检测记录已变化，请重新核对站点")
    result = {}
    for channel in ("adb", "serial", "fastboot", "rockusb"):
        fields = ("port", "label") if channel == "serial" else ("id", "state", "mode")
        result[channel] = [{k: row[k] for k in fields if k in row} for row in scan[channel]]
        if channel + "_error" in scan:
            result[channel + "_code"] = scan.get(channel + "_code", "DETECTION_FAILED")
    if "scanned_at" in scan:
        result["scanned_at"] = scan["scanned_at"]
    return result


def station_command(client, action, station):
    """The directory advertises routes; only the selected host can verify its binding."""
    if not client.local or action not in ("station.list", *rkctl_remote.STATION_READS):
        raise ValueError("只支持本机工作台的站点查询")
    rows = station_directory(client)
    if action == "station.list":
        return dict(v=1, ok=True, result={"stations": rows})

    matches = [r for r in rows if r["id"] == station]
    if not matches:
        station_error("STATION_OFFLINE", "站点不存在或已离线，请用 station list 核对完整 ID")
    if len(matches) != 1:
        station_error("TARGET_AMBIGUOUS", "站点 ID 不唯一，请检查工作台连接")
    status = station_status(client, station)

    # Project public device fields only, never job data, server paths or pairing details.
    target = matches[0]
    target["board"] = status["board"]
    result = dict(station=target, system=status["system"],
                  tools={k: status["tools"][k] for k in ("adb", "fastboot", "rockusb")},
                  workspace={key: status["workspace"][key] for key in
                             ("board", "adb", "port", "baud", "fastboot", "rockusb")})
    if action == "doctor":
        result.update(board=status["board"], capabilities=list(rkctl_remote.STATION_READS),
                      profile={k: status["profile"][k] for k in ("model", "soc", "storage")},
                      serial={"open": status["serial"]["open"]}, active=status["active"])
    else:
        result.update(station_scan(client, station, status))
    return dict(v=1, ok=True, board=status["board"], result=result)


def main():
    state = Path(os.environ.get("RKCTL_HOME", Path.home() / ".rkctl")).resolve()
    if len(sys.argv) > 1 and sys.argv[1] in ("serve", "pair", "revoke", "tunnel", "stop", "install-remote"):
        from boardduet.server import serve
        parser = argparse.ArgumentParser(prog="rkctl " + sys.argv[1])
        action = sys.argv[1]
        if action == "serve":
            parser.add_argument("--port", type=int, help=f"指定工作台端口；本机默认 {WEB_PORT}，占用时自动换端口")
            parser.add_argument("--listen", choices=["127.0.0.1", "0.0.0.0"], default="127.0.0.1",
                                help="Linux 服务监听地址；全接口模式在非回环地址使用 HTTPS")
            parser.add_argument("--remote", action="store_true", help=f"启用回环 TLS 命令端口 {AGENT_TLS_PORT}")
            parser.add_argument("--open", action="store_true", help="打开 Web 操作台")
        elif action == "pair":
            parser.add_argument("--out", type=Path, required=True)
            parser.add_argument("--port", type=int, default=SSH_RPC_PORT, help=f"编译服务器回环端口（默认 {SSH_RPC_PORT}）")
        elif action in ("tunnel", "install-remote"):
            parser.add_argument("host", help="SSH 别名或 user@host")
            parser.add_argument("--port", type=int, default=SSH_RPC_PORT, help=f"编译服务器回环端口（默认 {SSH_RPC_PORT}）")
            if action == "install-remote":
                parser.add_argument("--replace", action="store_true", help="替换远程客户端和现有配对")
        args = parser.parse_args(sys.argv[2:])
        if action == "serve":
            if args.port is not None and not 0 <= args.port <= 65535:
                parser.error("工作台端口须在 0–65535 范围内，0 表示由系统分配")
            if not (args.open and not args.remote and reopen(state, args.port)):
                serve(state, args.port, AGENT_TLS_PORT if args.remote else None, args.open, args.listen)
        elif action == "pair":
            pair(state, args.out, args.port)
        elif action == "install-remote":
            install_remote(state, args)
        elif action == "tunnel":
            if args.host.startswith("-") or not 1 <= args.port <= 65535:
                parser.error("请核对 SSH 别名和反向转发端口")
            return subprocess.call(["ssh", "-NT", "-o", "ExitOnForwardFailure=yes",
                                    "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3",
                                    "-R", f"127.0.0.1:{args.port}:127.0.0.1:{AGENT_TLS_PORT}", args.host])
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
    return rkctl_remote.main(state / "local.json", station_reader=station_command)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Fault, OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
