"""One private noVNC session, scoped to the local authenticated browser."""
import asyncio
import contextlib
import json
import re
import shlex
import socket
import subprocess
import sys
import threading
import time

import asyncssh
from simple_websocket import ConnectionClosed

from boardduet.core import ROOT, Fault, require
from boardduet.direct import _pipe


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
def channel(direct):
    conn, peer = socket.socketpair()
    with conn, peer:
        if direct:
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


def serve(server, ws, start):
    require(isinstance(start, dict) and set(start) == {"code", "connection", "folder", "app"}
            and server.auth.valid(start["code"]), "UNAUTHORIZED", "请在本机登录")
    folder, app, tag = start["folder"], start["app"], start["connection"]
    require(isinstance(folder, str) and folder.startswith("/") and len(folder.encode()) <= 1024
            and not re.search(r"[\x00-\x1f]", folder) and isinstance(app, str) and re.fullmatch("[a-zA-Z0-9_]{0,64}", app)
            and isinstance(tag, str), "BAD_INPUT", "请选择可信的 EScreen 工程")
    require(tag or server.linux_server, "NO_COMPILER", "请先直连 Linux 开发电脑")
    direct = server.stations._direct(tag) if tag else None
    require(server.sim_lock.acquire(blocking=False), "SIM_BUSY", "另一窗口正在模拟")
    try:
        with channel(direct) as conn:
            # No token, hardware handle, host, port or URL reaches the simulator.
            conn.sendall(json.dumps(dict(folder=folder, app=app), ensure_ascii=False).encode()+b"\n")
            done, ready = threading.Event(), threading.Event()

            def valid():
                return ws.connected and not server.closing.is_set() and server.auth.valid(start["code"]) and (
                    not direct or direct.live())

            def output():
                try:
                    with conn.makefile("rb") as src:
                        while valid():
                            row = json.loads(src.readline(65536))
                            if not isinstance(row, dict):
                                return
                            if row.get("phase") == "ready" and app:
                                ready.set()
                            ws.send(json.dumps(row, ensure_ascii=False))
                            if ready.is_set():
                                break
                            if "phase" not in row:
                                return
                        while valid():
                            chunk = src.read1(65536)
                            if not chunk or not valid():
                                break
                            ws.send(chunk)
                except (OSError, ValueError, ConnectionClosed):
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
