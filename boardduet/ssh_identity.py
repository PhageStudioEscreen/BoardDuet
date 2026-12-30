"""Optional passwordless enrollment over the already pinned direct transport."""
import asyncio
import json
import os
import shlex

import asyncssh

from boardduet.agent_link import endpoint
from boardduet.core import Fault, require
from boardduet.program_memory import identity
from boardduet.web_auth import read_private

# The public key is data, never interpolated shell text. Ignore links and refuse
# shared or foreign files rather than repairing permissions without consent.
APPEND = r"""
import fcntl, json, os, stat, sys
from pathlib import Path
os.umask(0o077)
folder = Path.home()/".ssh"
folder.mkdir(mode=0o700, exist_ok=True)
info = folder.lstat()
assert stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o022
fd = os.open(folder/"authorized_keys", os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
with os.fdopen(fd, "a+b") as f:
    info = os.fstat(fd)
    assert stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
    assert info.st_size < 4194304 and not info.st_mode & 0o022
    fcntl.flock(fd, fcntl.LOCK_EX)
    key = sys.stdin.buffer.readline(8192).strip()
    assert key.startswith(b"ssh-ed25519 ") and len(key.split()) == 2
    f.seek(0)
    data = f.read()
    added = not any(key.split()[1] in line.split() for line in data.splitlines())
    if added:
        f.write((b"\n" if data and not data.endswith(b"\n") else b"") + key + b" BoardDuet\n")
        f.flush()
        os.fsync(fd)
    print(json.dumps(added))
"""


def key_path(state, cfg):
    return state/("direct-"+identity(cfg["host"], cfg["port"], cfg["fingerprint"])[:32]+".key")


def private_key(state, cfg):
    path = key_path(state, cfg)
    if not path.exists():
        key = asyncssh.generate_private_key("ssh-ed25519")
        with os.fdopen(os.open(path, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600), "wb") as f:
            f.write(key.export_private_key())
    return asyncssh.import_private_key(read_private(path, 8192))


async def enroll(direct, cfg, state):
    try:
        key = private_key(state, cfg)
        pub = key.export_public_key().decode("ascii").strip()
        reply = await direct.conn.run("python3 -I -B -c "+shlex.quote(APPEND), input=pub+"\n", timeout=8)
        require(reply.exit_status == 0 and reply.stdout.strip() in ("true", "false"),
                "KEY_APPEND", "无法追加公钥。请让管理员检查远端账户的 .ssh 目录和权限。")
        host, port, _ = endpoint(cfg)
        async with asyncssh.connect(host, port, username=direct.user, client_keys=[key],
                known_hosts=([direct.conn.get_server_host_key()], [], []), agent_path=None,
                agent_forwarding=False, preferred_auth="publickey", password_auth=False,
                kbdint_auth=False, connect_timeout=10) as conn:
            check = await conn.run("id -u", timeout=5)
            require(check.exit_status == 0 and check.stdout.strip() == str(direct.uid),
                    "WRONG_ACCOUNT", "新连接的账户不匹配，仍保留原连接。")
        return dict(added=json.loads(reply.stdout), fingerprint=key.get_fingerprint())
    except (asyncssh.Error, OSError, ValueError, asyncio.TimeoutError) as exc:
        raise Fault("KEY_CHECK", "免密登录验证未通过，原连接仍可使用。请检查公钥登录权限后重试。") from exc


def setup(stations, tag):
    direct = stations._direct(tag)
    cfg = stations.saved.copy()
    result = direct.run(enroll, direct, cfg, stations.backend.state)
    with stations.lock:
        require(stations._direct(tag) is direct and stations.saved == cfg, "SOURCE_CHANGED", "连接已改变")
        stations._save(dict(cfg, dedicated=True))
    return result
