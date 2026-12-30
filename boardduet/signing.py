"""Local owner's account enrollment. No keys from a browser, package or Agent."""
import base64
import hashlib
import json
import re
import secrets

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from boardduet import access
from boardduet.core import Fault, require

DIGEST = re.compile("[0-9a-f]{64}")
APP = re.compile("[A-Za-z_][A-Za-z0-9_]{0,99}")


def _proof(nonce, reply):
    if reply.get("code") == "KEY_MISSING":
        raise Fault("KEY_MISSING", "原开发签名文件缺失，请先在编译账户中恢复原密钥。不会自动换用新密钥。")
    require(reply.get("code") == "OK", "DEV_SIGNING_FAILED", "请核对编译账户的签名文件权限、开发工具和 OpenSSL")
    try:
        key = serialization.load_pem_public_key(reply["public_key"].encode("ascii"))
        require(isinstance(key, Ed25519PublicKey), "BAD_PROOF", "开发签名类型不符")
        public = key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        digest = hashlib.sha256(der).hexdigest()
        proof = dict(format="escreen.developer.v1", challenge=nonce, fingerprint=digest)
        signature = reply["proof"]["signature"]
        body = json.dumps(proof, sort_keys=True, separators=(",", ":")).encode()
        key.verify(base64.b64decode(signature, validate=True), body)
        return dict(public_key=public.decode("ascii"), proof=dict(proof, signature=signature))
    except (KeyError, TypeError, AttributeError, InvalidSignature, UnsupportedAlgorithm, ValueError) as exc:
        raise Fault("BAD_PROOF", "开发账户未通过签名核对，未更改设备信任") from exc


def local_proof(key):
    """Same enrollment protocol as PGS developer-key, without a project worker."""
    from boardduet.developer_identity import fingerprint
    nonce = secrets.token_hex(16)
    proof = dict(format="escreen.developer.v1",challenge=nonce,fingerprint=fingerprint(key))
    body = json.dumps(proof,sort_keys=True,separators=(",",":")).encode()
    public = key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo)
    return _proof(nonce,dict(code="OK",public_key=public.decode("ascii"),
                             proof=dict(signature=base64.b64encode(key.sign(body)).decode("ascii"))))


def _ids(values):
    return (isinstance(values, list) and len(values) <= 512
            and all(isinstance(v, str) and APP.fullmatch(v) and v != "menu" for v in values)
            and len(set(values)) == len(values))


def _exchange(board, name, request):
    data = base64.b64encode(json.dumps(request, separators=(",", ":")).encode()).decode()
    require(len(data) <= 16384, "BAD_INPUT", "请减少一次选择的应用数量")
    try:
        reply = board.adb("shell", dict(board=name, timeout=15,
                          args=["/usr/bin/pgs-pkg", "source", "developer", data]))["text"]
    except Fault as exc:
        if exc.code not in ("TOOL_FAILED", "COMMAND_FAILED"):
            raise
        raise Fault("SIGNING_UNAVAILABLE", "请检查屏幕端软件包工具版本和设备状态，再重新核对签名") from exc
    try:
        state = json.loads(reply)
        require(isinstance(state, dict) and state.get("v") == 1
                and state.get("fingerprint") == request["proof"]["fingerprint"]
                and state.get("state") in ("missing", "limited", "legacy", "trusted", "disabled")
                and isinstance(state.get("revision"), str) and DIGEST.fullmatch(state["revision"])
                and all(_ids(state.get(k)) for k in ("apps", "system", "granted", "systems")),
                "BAD_REPLY", "无法核对屏幕返回的签名信息")
    except (TypeError, ValueError, RecursionError) as exc:
        raise Fault("SIGNING_UNAVAILABLE", "请更新键盘屏幕上的软件包工具后重新核对") from exc
    return {k: state[k] for k in ("state", "fingerprint", "revision", "apps", "system", "granted", "systems")}


def enrollment(board, web, parent, p, confirm):
    key = p["grant"]
    web.approved()
    require(web.info["target"] == p["target"] and web.info["board"] == p["board"]
            and web.info["id"] == key, "TARGET_CHANGED", "目标已改变")
    with web.lock:
        project = web.projects.get(p["project"])
    require(project and (parent is None or project.checkout), "PROJECT_OFFLINE", "请先选择可信项目")
    row = board.programs.approval(key, parent)
    require(access.supports(row["scope"], "deploy"), "DENIED", "只读授权不需要设置开发签名")
    previous = row.get("signer", "")
    if confirm is not None:
        require(isinstance(confirm, dict) and set(confirm) == {"fingerprint", "revision", "apps", "system", "previous"}
                and confirm["previous"] == previous and all(isinstance(confirm[k], str) and DIGEST.fullmatch(confirm[k])
                for k in ("fingerprint", "revision")) and _ids(confirm["apps"]) and _ids(confirm["system"]),
                "BAD_INPUT", "请重新核对签名和授权范围")
    request = _proof(*project.developer(prepare=not previous and confirm is None))
    digest = request["proof"]["fingerprint"]
    if confirm is not None:
        require(digest == confirm["fingerprint"], "KEY_CHANGED", "开发签名已变化，未添加信任，请重新核对")
        request["confirm"] = {k: v for k, v in confirm.items() if k != "previous"}
    # Never hold the device gate during a round trip to the project worker.
    web.approved()
    with board.exclusive(p["board"]):
        require(board.programs.approval(key, parent) == row and project.connected(),
                "STALE_REQUEST", "项目或账户已变化，请重新核对")
        result = _exchange(board, p["board"], request)
        if confirm is not None:
            require(result["state"] == "trusted" and set(confirm["apps"]) <= set(result["granted"])
                    and set(confirm["system"]) <= set(result["systems"]), "BAD_REPLY", "未能确认设备信任，请重新核对")
            board.journal.add("system", "开发账户签名已确认 · " + digest[:12])
        if result["state"] == "trusted" and (not previous or confirm is not None):
            board.programs.approval(key, parent, signer=digest)
            previous = digest
    return dict(result, previous=previous, changed=bool(previous and previous != digest))
