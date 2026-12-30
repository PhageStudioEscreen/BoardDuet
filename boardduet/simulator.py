"""One private noVNC session, scoped to the local authenticated browser."""
import asyncio
import base64
import contextlib
import json
import math
import re
import shlex
import socket
import struct
import subprocess
import sys
import threading
import time

import asyncssh
from simple_websocket import ConnectionClosed

from boardduet.core import ROOT, Fault, require
from boardduet.direct import _pipe
from boardduet.adb_files import binary_shell


def screen_chime(board):
    """One short fixed alert; never change the selected card, mixer or volume."""
    target = board.target("adb")
    frames = 10560
    tone = bytearray()
    for i in range(frames):
        gain = min(1, i/400, (frames-i)/2000)
        sample = int(6500 * gain * math.sin(2*math.pi*880*i/48000))
        tone.extend(struct.pack("<hh", sample, sample))
    with binary_shell(board.tools["adb"], target, "exec aplay -q -t raw -f S16_LE -r 48000 -c 2 -s 10560",
                      subprocess.PIPE, threading.Event(), 4) as proc:
        proc.communicate(bytes(tone))
        require(proc.returncode == 0, "AUDIO_FAILED", "屏幕未能播放提示音")


def feedback(board, params):
    """Browser acknowledgements are display state only, never deployment receipts."""
    with board.exclusive(params["board"], allow_lease=True):
        board.programs.prune()
        grant = board.programs.grants.get(params.get("grant"))
        info = grant and grant["info"]
        event = info and info.get("preview")
        require(event and event["id"] == params.get("id") and info["status"] == "active"
                and info["board"] == params["board"] and info["scope"] in ("full", "ask"),
                "STALE_REQUEST", "预览请求已变化")
        state = params.get("state")
        require(state in ("starting", "running", "failed", "stopped", "live", "notified", "muted", "chime"),
                "BAD_INPUT", "无效的预览状态")
        if state == "chime":
            require(event["mode"] == "ready" and event["state"] == "queued" and grant.get("played") != event["id"]
                    and time.time()-event["ts"] < 60, "STALE_REQUEST", "提示已过期或已处理")
            require(info["scope"] == "full" or params.get("confirm") is True, "DENIED", "请确认本次屏幕提示音")
            grant["played"] = event["id"]
            event["state"] = "failed"
            screen_chime(board)
            state = "notified"
        info["preview"] = dict(event, state=state)
        return dict(state=state)


def command():
    # The command is fixed. Only the session's stdin carries the selected project.
    return "python3 -I -B -u -c " + shlex.quote((ROOT/"boardduet/sim_session.py").read_text("utf-8"))


async def _forward(direct, peer):
    with peer:
        reader, writer = await asyncio.open_connection(sock=peer)
        try:
            direct.check()
            async with direct.conn.create_process(command(), encoding=None, stderr=asyncssh.DEVNULL) as proc:
                tasks = [asyncio.create_task(_pipe(reader, proc.stdin)), asyncio.create_task(_pipe(proc.stdout, writer))]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    with contextlib.suppress(OSError, asyncssh.Error):
                        proc.stdin.write_eof()
        finally:
            writer.close()


@contextlib.contextmanager
def channel(direct, local_project=None):
    conn, peer = socket.socketpair()
    with conn, peer:
        if local_project:
            local_project.start_local_sim(peer)
            peer.close()
            yield conn
        elif direct:
            future = asyncio.run_coroutine_threadsafe(_forward(direct, peer), direct.loop)
            try:
                yield conn
            finally:
                with contextlib.suppress(OSError):
                    conn.shutdown(socket.SHUT_RDWR)
                try:
                    future.result(timeout=4)
                except Exception:
                    future.cancel()
        else:
            with subprocess.Popen(["python3", "-I", "-B", "-u", str(ROOT/"boardduet/sim_session.py")],
                                  stdin=peer, stdout=peer, stderr=subprocess.DEVNULL) as proc:
                peer.close()
                try:
                    yield conn
                finally:
                    with contextlib.suppress(OSError):
                        conn.shutdown(socket.SHUT_RDWR)
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.terminate()


def attached(server, direct, key, project_id):
    """Resolve only an existing project on the selected connection and grant."""
    require(isinstance(key, str) and re.fullmatch("[a-f0-9]{32}", key) and isinstance(project_id, str)
            and re.fullmatch("[a-f0-9]{24}", project_id), "BAD_INPUT", "请选择已接入的项目")
    if direct:
        with direct.lock:
            route = direct.routes.get(key)
            web = route[0] if route else None
    else:
        bridge = server.stations.program_bridge
        with bridge.lock:
            web = next((g for g in bridge.web.values() if g.peer is None and g.info["id"] == key
                        and g.info["target"] == "local"), None)
    require(web, "GRANT_EXPIRED", "原授权已结束")
    web.approved()
    with web.lock:
        project = web.projects.get(project_id)
        require(project and project.connected() and (not direct or project.sim_folder),
                "PROJECT_OFFLINE", "请在当前连接中接入可信项目")
        return web, project


# Up to 512 entries, with escaped Unicode titles and authors.
CATALOG_LIMIT = 2 * 1024 * 1024


def catalog_fields(result, detail=None):
    """Allow only display fields and existing IDs from the compiler."""
    apps, reserved = result.get("apps"), result.get("reserved", [])
    require(isinstance(apps, dict) and isinstance(reserved, list) and len(apps)+len(reserved)<=512
            and all(isinstance(k, str) and re.fullmatch("[A-Za-z_][A-Za-z0-9_]{0,99}", k) for k in [*apps, *reserved])
            and all(isinstance(v, str) and 0<len(v)<=60 and v.isprintable() for v in apps.values()),
            "NOT_PROJECT", "未读到有效的 apps 目录，请检查工程后刷新。")
    runnable = result.get("runnable", list(apps))
    meta = result.get("metadata", {})
    require(isinstance(runnable, list) and len(runnable) <= len(apps)
            and all(isinstance(k, str) and k in apps for k in runnable)
            and isinstance(meta, dict) and all(k in apps and isinstance(v, dict) for k, v in meta.items()),
            "NOT_PROJECT", "应用清单无效，请检查工程后刷新。")
    sizes = {"version": 32, "author": 60}
    if detail:
        sizes.update(author=128, name=128, name_en=128, description=512, description_en=512, core=32)
    fields = {k: {key: value for key, limit in sizes.items()
                  if isinstance(value := item.get(key), str) and len(value) <= limit and value.isprintable()}
              for k, item in meta.items() if not detail or k == detail}
    if detail:
        return dict(present=detail in apps, info=fields.get(detail), reserved=detail in reserved)
    return dict(apps=apps, reserved=reserved, runnable=runnable, metadata=fields)


def list_apps(server, params):
    """Read only the attached checkout. Listing must not evict a live preview."""
    require(isinstance(params, dict) and set(params)-{"detail"} in ({"board", "connection", "grant", "project"},
            {"board", "connection", "development"})
            and params["board"] == server.backend.cfg["board"] and isinstance(params["connection"], str),
            "BAD_INPUT", "请核对当前工程和设备")
    detail = params.get("detail")
    require("detail" not in params or isinstance(detail, str) and re.fullmatch("[A-Za-z_][A-Za-z0-9_]{0,99}", detail),
            "BAD_INPUT", "请选择有效的应用")
    tag = params["connection"]
    docker = sys.platform == "win32" and not tag and "development" in params
    require(tag or server.linux_server or docker, "NO_COMPILER", "请先连接编译机")
    checkout = None
    if "development" in params:
        direct, profile = server.development.resolve(params["development"], tag)
        checkout = profile["checkout"]
        folder, web, project = checkout["root"], None, None
    else:
        direct = server.stations._direct(tag) if tag else None
        web, project = attached(server, direct, params["grant"], params["project"])
        folder = project.sim_folder if direct else "."
    try:
        transport = server.development.container().simulation(checkout) if docker else channel(direct, None if direct else project)
        if docker:
            folder, checkout = "/work/escreen", None
        with transport as conn:
            conn.settimeout(12)
            conn.sendall(json.dumps(dict(catalog=True, folder=folder, app="", detail=detail, **({"checkout": checkout} if checkout else {}))).encode()+b"\n")
            with conn.makefile("rb") as stream:
                result = json.loads(stream.readline(CATALOG_LIMIT))
    except (ValueError, OSError, RecursionError) as exc:
        raise Fault("CATALOG_FAILED", "读取应用目录失败，请检查编译机连接后刷新。") from exc
    if web:
        web.approved()
    else:
        server.development.resolve(params["development"], tag)
    require((not project or project.connected()) and isinstance(result, dict), "PROJECT_OFFLINE", "项目已断开")
    if result.get("code") == "APP_LIMIT":
        raise Fault("APP_LIMIT", "应用目录超过 512 项，请整理后再试。")
    return catalog_fields(result, detail)


def relay_frames(src, ws, valid):
    while valid():
        header = src.read(5)
        if not header:
            return
        if len(header) != 5:
            raise ValueError("truncated preview")
        kind, size = struct.unpack(">cI", header)
        if not (kind == b"V" and 0 < size <= 65536 or kind == b"A" and 0 < size <= 8192 and not size % 2):
            raise ValueError("bad preview frame")
        data = src.read(size)
        if len(data) != size or not valid():
            return
        # noVNC owns binary WebSocket messages. Audio is a separate text
        # event on the same local authenticated connection, not a second port.
        ws.send(data if kind == b"V" else json.dumps({"pcm": base64.b64encode(data).decode("ascii")}))


def serve(server, ws, start):
    require(isinstance(start, dict) and set(start) in ({"code", "connection", "folder", "app"},
            {"code", "connection", "development", "app"}, {"code", "connection", "grant", "project", "app"})
            and server.auth.valid(start["code"]), "UNAUTHORIZED", "请在本机登录")
    folder, app, tag = start.get("folder"), start["app"], start["connection"]
    require(isinstance(app, str) and re.fullmatch("[a-zA-Z0-9_]{0,64}", app)
            and isinstance(tag, str), "BAD_INPUT", "请选择可信的 EScreen 工程")
    docker = sys.platform == "win32" and not tag and "development" in start
    require(tag or server.linux_server or docker, "NO_COMPILER", "请先直连 Linux 开发电脑")
    direct = server.stations._direct(tag) if tag else None
    web = project = None
    checkout = None
    if "development" in start:
        direct, profile = server.development.resolve(start["development"], tag)
        checkout = profile["checkout"]
        folder = checkout["root"]
    elif "project" in start:
        web, project = attached(server, direct, start["grant"], start["project"])
        folder = project.sim_folder if direct else "."
    else:
        require(isinstance(folder, str) and folder.startswith("/") and len(folder.encode()) <= 1024
                and not re.search(r"[\x00-\x1f]", folder), "BAD_INPUT", "请选择可信的 EScreen 工程")
    require(server.sim_lock.acquire(blocking=False), "SIM_BUSY", "另一窗口正在模拟")
    try:
        transport = server.development.container().simulation(checkout) if docker else channel(direct, project if not direct else None)
        if docker:
            folder = "/work/escreen"
        with transport as conn:
            # No token, hardware handle, host, port or URL reaches the simulator.
            conn.sendall(json.dumps(dict(folder=folder, app=app, **({"checkout": checkout} if checkout and not docker else {})), ensure_ascii=False).encode()+b"\n")
            done, ready = threading.Event(), threading.Event()

            def valid():
                if checkout and server.development.data.get(server.development.data.get("active")) != profile:
                    return False
                if web and (web.closed or project.sock.fileno() < 0 or start["grant"] not in server.backend.programs.grants):
                    return False
                return ws.connected and not server.closing.is_set() and server.auth.valid(start["code"]) and (
                    not direct or direct.live())

            def output():
                try:
                    with conn.makefile("rb") as src:
                        while valid():
                            row = json.loads(src.readline(65536 if app else CATALOG_LIMIT))
                            if not isinstance(row, dict):
                                return
                            if not app and "apps" in row:
                                row = catalog_fields(row)
                            if row.get("phase") == "ready" and app:
                                ready.set()
                            ws.send(json.dumps(row, ensure_ascii=False))
                            if ready.is_set():
                                break
                            if "phase" not in row:
                                return
                        if not ready.is_set():
                            return
                        if row.get("framed") is True:
                            return relay_frames(src, ws, valid)
                        while valid():
                            chunk = src.read1(65536)
                            if not chunk or not valid():
                                break
                            ws.send(chunk)
                except (OSError, ValueError, ConnectionClosed, Fault):
                    pass
                finally:
                    done.set()

            thread = threading.Thread(target=output, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + (660 if app else 15)
                while not done.is_set() and valid():
                    if not ready.is_set() and time.monotonic() >= deadline:
                        raise Fault("SIM_TIMEOUT", "模拟器启动超时")
                    chunk = ws.receive(timeout=.25)
                    if chunk is None:
                        continue
                    if not ready.is_set() or not isinstance(chunk, bytes) or not valid():
                        return
                    conn.sendall(chunk)
            finally:
                with contextlib.suppress(OSError):
                    conn.shutdown(socket.SHUT_RDWR)
                thread.join(timeout=1)
    finally:
        server.sim_lock.release()
