"""Approved account policies, not live grants. Only the USB host writes this file."""
import hashlib
import json
import math
import os
from pathlib import PurePosixPath
import re
import secrets
import time

from boardduet import access
from boardduet.core import Fault, atomic_json, require
from boardduet.web_auth import read_private

MAX_SAVED = 64
FIELDS = ("board", "user", "uid", "scope", "minutes", "source", "expires")


def identity(*parts):
    """Identifiers are computed locally from verified transport data, never a request."""
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def local_issuer(host):
    return identity("local", host, os.geteuid() if hasattr(os, "geteuid") else None)


def valid_account(user, uid):
    return (isinstance(user, str) and re.fullmatch(r"[\w.-]{1,64}", user)
            and type(uid) is int and 0 < uid < 2**32-1 and uid != 65534)


def valid_checkout(folder):
    if not isinstance(folder, dict) or set(folder) != {"root", "device", "inode"}:
        return False
    root = folder["root"]
    return (isinstance(root, str) and root.startswith("/") and not root.startswith("//")
            and len(root) <= 1024 and str(PurePosixPath(root)) == root and ".." not in PurePosixPath(root).parts
            and root.isprintable() and all(type(folder[k]) is int and 0 <= folder[k] < 2**64
                                           for k in ("device", "inode")))


def _valid(row):
    minutes, expires = row["minutes"], row["expires"]
    return (set(row) - {"checkout", "signer"} == {*FIELDS, "id", "issuer"}
            and ("checkout" not in row or valid_checkout(row["checkout"]))
            and ("signer" not in row or re.fullmatch("[a-f0-9]{64}", row["signer"]))
            and re.fullmatch("[a-f0-9]{32}", row["id"])
            and re.fullmatch("[a-f0-9]{64}", row["issuer"])
            and valid_account(row["user"], row["uid"]) and row["scope"] in access.SCOPES
            and isinstance(row["source"], str) and isinstance(row["board"], str)
            and type(minutes) is int and minutes in access.GRANT_TERMS
            and (expires is None if minutes == 0 else type(expires) in (float, int) and math.isfinite(expires)))


class ApprovalStore:
    """Mutations under Backend.gate. Publish a new snapshot only after atomic save."""
    def __init__(self, board, binding):
        self.path = board.state / "program-approvals.json"
        self.rows = {}
        try:
            raw = read_private(self.path, 2 * 1024 * 1024)
            if raw is None:
                return
            doc = json.loads(raw)
            rows = doc["approvals"]
            if (doc["version"] != 1 or not isinstance(rows, list) or len(rows) > MAX_SAVED
                    or not all(_valid(r) for r in rows) or len({r["id"] for r in rows}) != len(rows)):
                raise ValueError
            if doc["binding"] != identity(*binding):
                self.clear()
                return
            # Keep the v1 approval rows readable by an older desktop. A missing
            # or invalid checkout is not evidence that the user revoked access.
            contexts = doc.get("development", {})
            for row in rows:
                context = contexts.get(row["id"]) if isinstance(contexts, dict) else None
                if isinstance(context, dict):
                    if valid_checkout(context.get("checkout")):
                        row["checkout"] = context["checkout"]
                    pin = context.get("signer")
                    if isinstance(pin, str) and re.fullmatch("[a-f0-9]{64}", pin):
                        row["signer"] = pin
                self.rows[row["id"]] = row
        except (OSError, Fault, KeyError, TypeError, ValueError, OverflowError):
            board.journal.add("error", "无法核对已保存的程序授权，本次不恢复。")

    def clear(self):
        self.path.unlink(missing_ok=True)
        self.rows = {}

    def _write(self, binding, rows):
        if not rows:
            self.clear()
            return
        require(len(rows) <= MAX_SAVED, "TOO_MANY", "请先撤销不再使用的已记住授权")
        approvals, contexts = [], {}
        for key, row in rows.items():
            public = row.copy()
            context = {k: public.pop(k) for k in ("checkout", "signer") if k in public}
            if context:
                contexts[key] = context
            approvals.append(public)
        doc = dict(version=1, binding=identity(*binding), approvals=approvals)
        if contexts:
            doc["development"] = contexts
        atomic_json(self.path, doc)
        self.rows = rows

    def save(self, binding, issuer, info, key=None):
        key = key or secrets.token_hex(16)
        # Two tabs must not create competing policies: changing full to ask
        # must not leave a second, unattended full grant for this account.
        for other in self.rows.values():
            if (other["id"] != key and other["issuer"] == issuer and other["uid"] == info["uid"]
                    and other["user"] == info["user"] and (other["scope"] == info["scope"]
                        or other["scope"] in access.PROFILES and info["scope"] in access.PROFILES)):
                raise Fault("ALREADY_GRANTED", "这个账户已有同类授权。请在原授权上切换模式，或撤销后重新申请。")
        row = dict(self.rows.get(key, {}), id=key, issuer=issuer, **{k: info[k] for k in FIELDS})
        self._write(binding, {**self.rows, key: row})
        return key

    def update(self, binding, key, **changes):
        require(key in self.rows and set(changes) <= {"checkout", "signer"},
                "GRANT_EXPIRED", "当前账户授权已失效")
        row = dict(self.rows[key], **changes)
        if row.get("checkout") is None:
            row.pop("checkout", None)
        require(_valid(row), "BAD_INPUT", "无法核对项目或签名")
        if row != self.rows[key]:
            self._write(binding, {**self.rows, key: row})

    def remove(self, binding, keys):
        if keys:
            self._write(binding, {k: row for k, row in self.rows.items() if k not in keys})

    def expired(self):
        now = time.time()
        return {key for key, row in self.rows.items() if row["expires"] is not None and row["expires"] <= now}

    def match(self, issuer, params):
        return next((r for r in self.rows.values() if r["issuer"] == issuer
                     and all(r[k] == params[k] for k in ("board", "user", "uid", "scope", "minutes"))), None)
