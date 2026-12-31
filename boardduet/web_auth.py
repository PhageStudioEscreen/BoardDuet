"""Owner enrollment and browser sessions for the management UI."""
import hashlib
import json
import os
import re
import secrets
import stat
import threading
import time

from boardduet.access import DAY, grant_minutes
from boardduet.core import Fault, atomic_json, require
from boardduet import github_api
from boardduet.github_login import CLIENT, DEFAULT_CLIENT_ID, DeviceFlow, Identity, valid_user

SESSION_SECONDS = 12 * 3600
DEFAULT_REMEMBER = 7 * DAY
MAX_COOKIE_SECONDS = 365 * 86400
PERMANENT = "permanent"
MAX_DEVICES = 32


def read_private(path, limit):
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        require(not path.is_symlink(), "BAD_AUTH_FILE", "认证文件不能是符号链接")
        return None
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not path.is_symlink()
                and (os.name == "nt" or (info.st_uid == os.getuid() and not info.st_mode & 0o077)),
                "BAD_AUTH_FILE", "认证文件必须为当前用户私有的普通文件")
        require(info.st_size <= limit, "BAD_AUTH_FILE", "认证文件过大")
        return f.read(limit + 1)


def read_devices(path):
    # Invalid browser state must not enable sign-in or prevent GitHub login.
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


class WebAuth:
    def __init__(self, state):
        self.account_path = state / "web-github.json"
        saved = read_private(self.account_path, 2048)
        self.account = None
        client = os.environ.get("BOARDDUET_GITHUB_CLIENT_ID", "").strip()
        if saved is not None:
            account = json.loads(saved)
            require(valid_user(account) and isinstance(account.get("client"), str)
                    and CLIENT.fullmatch(account["client"]) and isinstance(account.get("seed"), str)
                    and re.fullmatch("[0-9a-f]{64}", account["seed"]),
                    "BAD_ACCOUNT", "工作台 GitHub 账号记录无效")
            self.account = account
            client = client or account["client"]
        client = client or DEFAULT_CLIENT_ID
        require(CLIENT.fullmatch(client), "BAD_CLIENT", "GitHub Client ID 格式错误")
        self.github = DeviceFlow(client)
        self.session_lock = threading.Lock()
        self.sessions = {}
        self.public_queries = github_api.Client()
        self.query_clients = {}
        self.device_path = state / "web-devices.json"
        self.query_path = state / "web-github-queries.json"
        self.devices = read_devices(self.device_path) if self.account else {}
        self.saved_queries = {}
        try:
            stored=json.loads(read_private(self.query_path,MAX_DEVICES*17000) or b"{}")
            if isinstance(stored,dict):
                self.saved_queries={k:v for k,v in stored.items() if k in self.devices
                                    and isinstance(v,str) and len(v)<=16384}
            if self.saved_queries!=stored:
                self._write_queries()
        except (OSError,ValueError,RecursionError,Fault):
            pass
        # Retire credentials, not the workstation configuration. An existing
        # GitHub owner's device verifiers are already bound to that account.
        (state / "web-password.hash").unlink(missing_ok=True)
        if self.setup:
            self.device_path.unlink(missing_ok=True)
        legacy = state / "web-code.txt"
        if legacy.is_file() and not legacy.is_symlink() and legacy.stat().st_size == 33:
            if re.fullmatch(rb"[A-Za-z0-9_-]{32}\n", legacy.read_bytes()):
                legacy.unlink()

    @property
    def setup(self):
        return self.account is None

    def github_login(self, origin, body, lan):
        action = body.get("github")
        require(action in ("start", "poll"), "BAD_INPUT", "登录步骤无效")
        require(not lan or not self.setup, "DENIED", "请在接板电脑上绑定 GitHub 账号")
        # Network I/O must not stall mirror frames or other session checks.
        if action == "start":
            return self.github.start(origin)
        user = self.github.poll(origin, body.get("challenge"))
        if "wait" in user:
            return user
        with self.session_lock:
            # Two first-run browser tabs may complete concurrently. Only the
            # first account wins, even if the other tab started its flow first.
            if self.account:
                require(self.account["id"] == user["id"], "GITHUB_OWNER", "请使用这台工作台已绑定的 GitHub 账号。")
                if self.account["login"] != user["login"] or self.account["client"] != self.github.client:
                    updated = dict(self.account, **user, client=self.github.client)
                    atomic_json(self.account_path, updated)
                    self.account = updated
            else:
                account = dict(user, seed=secrets.token_hex(32), client=self.github.client)
                atomic_json(self.account_path, account)
                self.account = account
            session=self._issue()
            if not lan and isinstance(user,Identity):
                self.query_clients[session]=user.queries()
            return session

    def _write_queries(self):
        try:
            if self.saved_queries:
                atomic_json(self.query_path,self.saved_queries)
            else:
                self.query_path.unlink(missing_ok=True)
        except OSError:
            # The remembered login itself does not depend on query storage.
            pass

    def _prune_queries(self):
        now=time.monotonic()
        expired={key for key in self.saved_queries if not self._remembered(key)}
        for session,client in list(self.query_clients.items()):
            end,device=self.sessions.get(session,(0,None))
            if device and not client.authenticated():
                expired.add(device)
            if end<=now or (device and not self._remembered(device)) or not client.authenticated():
                self.query_clients.pop(session)
                if client not in self.query_clients.values():
                    client.invalidate()
        if expired:
            for key in expired:
                self.saved_queries.pop(key,None)
            self._write_queries()

    def expire_queries(self,closing=False):
        if not self.query_clients and not self.saved_queries:
            return
        with self.session_lock:
            self._prune_queries()
            if closing:
                for client in self.query_clients.values():
                    client.invalidate()
                self.query_clients.clear()

    def query_scope(self,session,*,revalidate=False):
        with self.session_lock:
            self._prune_queries()
            return github_api.scope(self.query_clients.get(session,self.public_queries),
                                    self.public_queries,revalidate=revalidate)

    def _issue(self, device=None):
        now = time.monotonic()
        self.sessions = {key: row for key, row in self.sessions.items() if row[0] > now}
        token = secrets.token_urlsafe(32)
        self._prune_queries()
        if device:
            client=next((c for other,c in reversed(self.query_clients.items())
                         if self.sessions[other][1]==device),None)
            if client:
                self.query_clients[token]=client
        self.sessions[token] = (now + SESSION_SECONDS, device)
        return token

    def _device_key(self, origin, selector, cookie):
        # Cookies are host-wide, not port-wide. Require a separate origin-local
        # selector as well as the HttpOnly cookie. Neither works on its own.
        if (not self.account or not isinstance(selector, str) or not re.fullmatch(r"[A-Za-z0-9_-]{24}", selector)
                or not isinstance(cookie, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", cookie)):
            return None
        return hashlib.sha256("\0".join((self.account["seed"], origin, selector, cookie)).encode()).hexdigest()

    def _save_devices(self, devices):
        atomic_json(self.device_path, devices)
        self.devices = devices
        if self.saved_queries.keys()-devices.keys():
            self.saved_queries={k:v for k,v in self.saved_queries.items() if k in devices}
            self._write_queries()

    def _binding(self,key,cookie):
        return cookie,key,self.account["id"],self.github.client,self.devices[key]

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
            client=self.query_clients.get(token)
            if client and (record:=client.seal(*self._binding(key,cookie))):
                self.saved_queries[key]=record
                self._write_queries()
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
            session=self._issue(key)
            if key in self.saved_queries and session not in self.query_clients:
                client=github_api.Client.restore(self.saved_queries[key],*self._binding(key,cookie))
                if client:
                    self.query_clients[session]=client
                else:
                    del self.saved_queries[key]
                    self._write_queries()
            return session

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
            self._prune_queries()
            return bool(revoke)
