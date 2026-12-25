"""First-run enrollment and password authentication for the management UI."""
import hmac
import os
import re
import secrets
import stat
import tempfile
import threading
import time

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from boardduet.core import Fault, require

# Accept exactly the PHC profile written below. A corrupt record is never
# interpreted as "not registered" or allowed to set arbitrary resource limits.
PHC = re.compile(r"\$argon2id\$v=19\$m=65536,t=3,p=2\$[A-Za-z0-9+/]{22}\$[A-Za-z0-9+/]{43}")


def read_hash(path):
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        require(not path.is_symlink(), "BAD_PASSWORD_FILE", "密码文件不能是符号链接")
        return None
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not path.is_symlink()
                and (os.name == "nt" or (info.st_uid == os.getuid() and not info.st_mode & 0o077)),
                "BAD_PASSWORD_FILE", "密码文件必须为当前用户私有的普通文件")
        encoded = f.read(256).decode("ascii").removesuffix("\n")
        require(info.st_size < 256 and PHC.fullmatch(encoded), "BAD_PASSWORD_FILE", "密码哈希文件无效")
        return encoded


def create_hash(path, password):
    encoded = Argon2id(salt=secrets.token_bytes(16), length=32, iterations=3, lanes=2,
                       memory_cost=65536).derive_phc_encoded(password)
    # Publish only a fully flushed hash, and never overwrite an existing password.
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(encoded.encode("ascii") + b"\n")
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, path)
    finally:
        os.unlink(tmp)
    return encoded


class WebAuth:
    def __init__(self, state):
        self.path = state / "web-password.hash"
        self.encoded = read_hash(self.path)
        self.lock = threading.Lock()
        self.sessions = {}
        self.attempts = {}
        # Old random login codes cannot be used as passwords or sessions.
        legacy = state / "web-code.txt"
        if legacy.is_file() and not legacy.is_symlink() and legacy.stat().st_size == 33:
            if re.fullmatch(rb"[A-Za-z0-9_-]{32}\n", legacy.read_bytes()):
                legacy.unlink()

    @property
    def setup(self):
        return self.encoded is None

    def unlock(self, address, body):
        value = body.get("password")
        require(isinstance(value, str) and value.strip() and len(value) <= 1024,
                "BAD_PASSWORD", "请输入非空密码，最多 1024 个字符")
        password = value.encode("utf-8")
        # Bound memory usage and serialize competing first-run submissions.
        with self.lock:
            now = time.monotonic()
            since, count = self.attempts.get(address, (now, 0))
            if now - since >= 60:
                since, count = now, 0
            require(count < 10, "LOGIN_LIMIT", "尝试次数过多，请稍后再试")
            if body.get("setup") is True:
                require(self.setup, "ALREADY_SET", "密码已经设置，请直接登录")
                require(len(value) >= 8, "BAD_PASSWORD", "密码至少需要 8 个字符")
                confirm = body.get("confirm")
                require(isinstance(confirm, str) and hmac.compare_digest(password, confirm.encode("utf-8")),
                        "MISMATCH", "两次输入的密码不一致")
                self.encoded = create_hash(self.path, password)
            else:
                require(not self.setup, "SETUP_REQUIRED", "请先设置工作台密码")
                try:
                    Argon2id.verify_phc_encoded(password, self.encoded)
                except InvalidKey as exc:
                    if len(self.attempts) >= 1024:
                        self.attempts.pop(next(iter(self.attempts)))
                    self.attempts[address] = (since, count + 1)
                    raise Fault("BAD_PASSWORD", "密码不正确，请重新输入") from exc
            self.attempts.pop(address, None)
            token = secrets.token_urlsafe(32)
            self.sessions = {key: end for key, end in self.sessions.items() if end > now}
            self.sessions[token] = now + 12 * 3600
            return token

    def valid(self, token):
        return isinstance(token, str) and self.sessions.get(token, 0) > time.monotonic()

    def logout(self, token):
        with self.lock:
            self.sessions.pop(token, None)
