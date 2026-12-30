"""First-run enrollment and password authentication for the management UI."""
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import tempfile
import threading
import time

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from boardduet.access import DAY, grant_minutes
from boardduet.core import Fault, atomic_json, require

SESSION_SECONDS = 12 * 3600
DEFAULT_REMEMBER = 7 * DAY
MAX_COOKIE_SECONDS = 365 * 86400
PERMANENT = "permanent"
MAX_DEVICES = 32

# Accept exactly the PHC profile written below. A corrupt record is never
# interpreted as "not registered" or allowed to set arbitrary resource limits.
PHC = re.compile(r"\$argon2id\$v=19\$m=65536,t=3,p=2\$[A-Za-z0-9+/]{22}\$[A-Za-z0-9+/]{43}")


def read_private(path, limit):
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        require(not path.is_symlink(), "BAD_PASSWORD_FILE", "认证文件不能是符号链接")
        return None
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not path.is_symlink()
                and (os.name == "nt" or (info.st_uid == os.getuid() and not info.st_mode & 0o077)),
                "BAD_PASSWORD_FILE", "认证文件必须为当前用户私有的普通文件")
        require(info.st_size <= limit, "BAD_PASSWORD_FILE", "认证文件过大")
        return f.read(limit + 1)


def read_hash(path):
    data = read_private(path, 256)
    if data is None:
        return None
    encoded = data.decode("ascii").removesuffix("\n")
    require(PHC.fullmatch(encoded), "BAD_PASSWORD_FILE", "密码哈希文件无效")
    return encoded


def read_devices(path):
    # Bad optional state must never enable sign-in or disable password login.
    try:
        data = json.loads(read_private(path, 8192) or b"{}")
        now = time.time()
        if isinstance(data, dict) and len(data) <= MAX_DEVICES:
            return {key: end for key, end in data.items()
                    if re.fullmatch("[a-f0-9]{64}", key) and (end == PERMANENT or
                        type(end) in (float, int) and now < end <= now + MAX_COOKIE_SECONDS)}
    except (OSError, ValueError, RecursionError, Fault):
        pass
    return {}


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
        self.password_lock = threading.Lock()
        self.session_lock = threading.Lock()
        self.sessions = {}
        self.device_path = state / "web-devices.json"
        self.devices = read_devices(self.device_path) if self.encoded else {}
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
        with self.password_lock:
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
        with self.session_lock:
            return self._issue()

    def _issue(self, device=None):
        now = time.monotonic()
        self.sessions = {key: row for key, row in self.sessions.items() if row[0] > now}
        token = secrets.token_urlsafe(32)
        self.sessions[token] = (now + SESSION_SECONDS, device)
        return token

    def _device_key(self, origin, selector, cookie):
        # Cookies are host-wide, not port-wide. Require a separate origin-local
        # selector as well as the HttpOnly cookie. Neither works on its own.
        if (not self.encoded or not isinstance(selector, str) or not re.fullmatch(r"[A-Za-z0-9_-]{24}", selector)
                or not isinstance(cookie, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", cookie)):
            return None
        return hashlib.sha256("\0".join((self.encoded, origin, selector, cookie)).encode()).hexdigest()

    def _save_devices(self, devices):
        atomic_json(self.device_path, devices)
        self.devices = devices

    def remember(self, token, origin, minutes=DEFAULT_REMEMBER):
        grant_minutes(minutes)
        selector, cookie = secrets.token_urlsafe(18), secrets.token_urlsafe(32)
        key = self._device_key(origin, selector, cookie)
        with self.session_lock:
            require(key and token in self.sessions, "UNAUTHORIZED", "请重新登录")
            now = time.time()
            devices = {k: end for k, end in self.devices.items() if end == PERMANENT or end > now}
            if len(devices) >= MAX_DEVICES:
                del devices[min(devices, key=lambda k: float("inf") if devices[k] == PERMANENT else devices[k])]
            devices[key] = now + minutes * 60 if minutes else PERMANENT
            self._save_devices(devices)
            self.sessions[token] = (self.sessions[token][0], key)
        return selector, cookie

    def _remembered(self, key):
        end = self.devices.get(key, 0)
        return end == PERMANENT or end > time.time()

    def permanent(self, token):
        with self.session_lock:
            return self.devices.get(self.sessions.get(token, (0, None))[1]) == PERMANENT

    def resume(self, origin, selector, cookie, current=""):
        key = self._device_key(origin, selector, cookie)
        with self.session_lock:
            require(key and self._remembered(key), "UNAUTHORIZED", "免登录已失效，请重新登录")
            end, device = self.sessions.get(current, (0, None))
            if device == key and end > time.monotonic():
                return current
            return self._issue(key)

    def valid(self, token):
        if not isinstance(token, str):
            return False
        with self.session_lock:
            end, device = self.sessions.get(token, (0, None))
            return end > time.monotonic() and (device is None or self._remembered(device))

    def logout(self, token, origin="", selector=None, cookie=None):
        # A different tab may have opted in after this tab signed in normally.
        presented = self._device_key(origin, selector, cookie)
        with self.session_lock:
            _, device = self.sessions.get(token, (0, None))
            revoke = {key for key in (device, presented) if key in self.devices}
            if revoke:
                self._save_devices({k: end for k, end in self.devices.items() if k not in revoke})
                self.sessions = {k: row for k, row in self.sessions.items() if row[1] not in revoke}
            self.sessions.pop(token, None)
            return bool(revoke)
