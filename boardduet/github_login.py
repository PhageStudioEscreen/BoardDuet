"""GitHub OAuth device flow for the workstation owner. No repository scopes."""
import json
import math
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
from http.client import HTTPException

from boardduet.core import Fault, https_context, require

# Public OAuth application identifier, shared by all BoardDuet installations.
# Device Flow does not require a client secret.
DEFAULT_CLIENT_ID = "Ov23liwFQztEvrirlFSi"
CLIENT = re.compile(r"[A-Za-z0-9._-]{6,128}")
LOGIN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}")
EXPIRED = "本次登录已失效，请重新发起 GitHub 登录。"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def github(path, params=None, token=None):
    """Only contact fixed GitHub endpoints; never propagate response bodies into errors."""
    url = ("https://api.github.com" if token else "https://github.com/login/") + path
    body = urllib.parse.urlencode(params).encode("ascii") if params else None
    headers = {"Accept": "application/json", "User-Agent": "BoardDuet"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        request = urllib.request.Request(url, body, headers)
        opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=https_context()))
        with opener.open(request, timeout=12) as reply:
            value = json.loads(reply.read(65536))
        if isinstance(value, dict):
            return value
    except (OSError, HTTPException, ValueError, RecursionError):
        pass
    raise Fault("GITHUB_UNAVAILABLE", "无法连接 GitHub，请检查网络后重试。")


def valid_user(user):
    return (isinstance(user, dict) and type(user.get("id")) is int and user["id"] > 0
            and isinstance(user.get("login"), str) and LOGIN.fullmatch(user["login"]))


class Identity(dict):
    """Only the public profile participates in JSON, repr or account persistence."""
    __slots__=("_access","_ttl")

    def __init__(self, user, access, ttl):
        super().__init__(id=user["id"],login=user["login"])
        self._access=access
        self._ttl=ttl

    def queries(self):
        from boardduet.github_api import Client
        expiry=time.time()+self._ttl if type(self._ttl) is int else None
        return Client(self._access,expiry)


class DeviceFlow:
    def __init__(self, client):
        self.client = client
        self.lock = threading.Lock()
        self.pending = {}
        self.next_start = 0

    def start(self, origin):
        now = time.monotonic()
        with self.lock:
            self.pending = {k: v for k, v in self.pending.items() if v["end"] > now}
            require(now >= self.next_start and len(self.pending) < 8,
                    "LOGIN_LIMIT", "登录请求过多，请稍后重试。")
            self.next_start = now + 3
        # No redirect URL from the response is sent to the browser.
        data = github("device/code", {"client_id": self.client})
        code, user = data.get("device_code"), data.get("user_code")
        delay, ttl = data.get("interval", 5), data.get("expires_in")
        require(isinstance(code, str) and 0 < len(code) <= 4096 and isinstance(user, str)
                and re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}", user)
                and type(ttl) is int and ttl > 0 and type(delay) is int and 0 < delay <= 60,
                "GITHUB_CONFIG", "无法获取登录码，请检查 BoardDuet 的 GitHub 应用是否已启用设备登录。")
        key = secrets.token_urlsafe(32)
        with self.lock:
            self.pending[key] = dict(origin=origin, code=code, interval=delay,
                                     after=time.monotonic()+delay, end=now+min(900, ttl))
        return dict(challenge=key, user_code=user, wait=delay)

    def poll(self, origin, key):
        now = time.monotonic()
        with self.lock:
            row = self.pending.get(key) if isinstance(key, str) else None
            require(row and now < row["end"] and row["origin"] == origin,
                    "GITHUB_EXPIRED", EXPIRED)
            if now < row["after"]:
                return {"wait": math.ceil(row["after"]-now)}
            # A challenge is single-use even when two tabs submit simultaneously.
            del self.pending[key]
        retry = False
        try:
            reply = github("oauth/access_token", dict(client_id=self.client, device_code=row["code"],
                           grant_type="urn:ietf:params:oauth:grant-type:device_code"))
        except Fault as exc:
            if exc.code != "GITHUB_UNAVAILABLE":
                raise
            # A brief network interruption shouldn't force another device code.
            retry = True
            reply = {}
        error = reply.get("error")
        if retry or error in ("authorization_pending", "slow_down"):
            if error == "slow_down":
                row["interval"] += 5
            row["after"] = time.monotonic()+row["interval"]
            require(row["after"] < row["end"], "GITHUB_EXPIRED", EXPIRED)
            with self.lock:
                self.pending[key] = row
            return dict(wait=row["interval"], retry=True) if retry else {"wait": row["interval"]}
        if error == "access_denied":
            raise Fault("GITHUB_DENIED", "已取消 GitHub 授权。")
        token = reply.get("access_token")
        require(not error and isinstance(token,str) and token and token.isascii() and token.isprintable()
                and len(token)<=4096, "GITHUB_EXPIRED", EXPIRED)
        user = github("/user", token=token)
        require(valid_user(user), "GITHUB_USER", "无法确认 GitHub 账号，请重试。")
        require(time.monotonic() < row["end"], "GITHUB_EXPIRED", EXPIRED)
        return Identity(user,token,reply.get("expires_in"))
