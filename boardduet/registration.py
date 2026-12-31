"""Fixed, public developer application. Also runs as an isolated worker on an SSH compiler."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

FORMAT = "escreen.developer-application.v1"
PREFIX = bytes.fromhex("302a300506032b6570032100")


def encoded(value):
    return base64.b64encode(value).decode("ascii")


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")


def claim(user, der):
    if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}", user["login"])
            or type(user["id"]) is not int or user["id"] <= 0
            or not der.startswith(PREFIX) or len(der) != len(PREFIX)+32):
        raise ValueError("Invalid GitHub profile or developer key")
    return dict(format=FORMAT, github_id=str(user["id"]), login=user["login"],
                public_key=encoded(der), fingerprint=hashlib.sha256(der).hexdigest())


def local(user, key):
    from cryptography.hazmat.primitives import serialization
    der = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    data = claim(user, der)
    return dict(data, signature=encoded(key.sign(canonical(data))))


def compiler(user, expected, official):
    # Linux only. No project code, shell, arbitrary paths or arbitrary signing requests.
    folder = Path.home()/".config/escreen/development"
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("Unsafe directory")
    fd = os.open(folder/"developer-v1.key", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or info.st_mode & 0o077 or info.st_size > 4096):
            raise ValueError("Unsafe key")
        def run(*args):
            return subprocess.check_output(["openssl", *args, "-passin", "pass:"], env={"PATH":os.defpath},
                                           pass_fds=(fd,), stdin=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, timeout=5)
        path = "/proc/self/fd/"+str(fd)
        data = claim(user, run("pkey", "-in", path, "-pubout", "-outform", "DER"))
        if data["fingerprint"] == official:
            raise ValueError("Reserved key")
        if not expected:
            return data
        if expected != data["fingerprint"]:
            return dict(error="KEY_CHANGED")
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp)/"claim"
            body.write_bytes(canonical(data))
            signature = run("pkeyutl", "-sign", "-rawin", "-inkey", path, "-in", str(body))
        return dict(data, signature=encoded(signature))
    finally:
        os.close(fd)


def remote(dev, p, user, official):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from boardduet.core import Fault, require
    from boardduet.dev_sdk import Target
    tag, profile = p.get("connection"), p.get("id")
    require(isinstance(tag,str) and tag and isinstance(profile,str), "BAD_INPUT", "请先连接 Linux 开发机。")
    direct, _ = dev.resolve(profile, tag)
    target = Target(dev, "remote", tag, False)
    require(direct and target.direct is direct, "PROJECT_CHANGED", "请核对当前开发机。")
    signing = p["op"]=="compilerApply"
    expected = p.get("fingerprint") if signing else ""
    require(not signing or isinstance(expected,str) and re.fullmatch("[0-9a-f]{64}",expected)
            and p.get("confirm") is True, "CONFIRM_REQUIRED", "请先核对编译账户的公钥。")
    result = target.call("registration.py",dict(user=dict(id=user["id"],login=user["login"]),
                                               expected=expected,official=official),15)
    target.check()
    require(dev.resolve(profile,tag)[0] is direct,"PROJECT_CHANGED","请重新连接原开发机。")
    try:
        der = base64.b64decode(result["public_key"],validate=True)
        data = claim(user,der)
        require(data["fingerprint"]!=official,"OFFICIAL_KEY","不能使用官方发布密钥。")
        if signing:
            require(data["fingerprint"]==expected,"KEY_CHANGED","编译账户的签名已变化。")
            signature = base64.b64decode(result["signature"],validate=True)
            Ed25519PublicKey.from_public_bytes(der[len(PREFIX):]).verify(signature,canonical(data))
            data["signature"] = encoded(signature)
        return data
    except (InvalidSignature, TypeError, ValueError, KeyError) as exc:
        raise Fault("BAD_PROOF","编译账户的公钥或签名无法核验。") from exc


if __name__ == "__main__":
    try:
        print(json.dumps(compiler(**json.load(sys.stdin))))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print(json.dumps(dict(error="COMPILER_KEY")))
