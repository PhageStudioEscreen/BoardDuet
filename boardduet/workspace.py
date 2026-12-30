"""App-scoped operations on an already attached, approved Linux checkout."""
import re
import threading
import time

from boardduet import access, adb_files, deployment, simulator, transfers
from boardduet.core import Fault, require
from boardduet.signing import APP, DIGEST

BASE = {"board", "connection", "grant", "project", "app", "policy"}
FIELDS = {"version": 32, "author": 128, "name_zh": 128, "name_en": 128,
          "description_zh": 512, "description_en": 512, "revision": 64}
ERRORS = {
    "BAD_MANIFEST": "应用信息格式不正确，请核对名称、作者、简介和三段版本号。",
    "MANIFEST_CHANGED": "应用信息已被修改。请重新读取，避免覆盖其他人的修改。",
    "CLI_INCOMPATIBLE": "请更新编译机上的 EScreen 工具，再重新接入项目。",
    "KEY_MISSING": "找不到原开发密钥，请在开发设置中核对签名。",
    "KEY_CHANGED": "开发密钥已变化，请在开发设置中核对签名。",
    "PACKAGE_FAILED": "编译或打包失败，请检查应用代码和构建环境。",
    "BUILD_TIMEOUT": "编译超时，未安装。",
    "DEV_SIGNING_FAILED": "签名失败，请核对开发账户的密钥。",
}


def can_install(version, installed):
    """A development iteration is not a release bump or a downgrade."""
    if not installed:
        return True
    current = tuple(map(int, installed.removesuffix("-dev").split(".")))
    candidate = tuple(map(int, version.removesuffix("-dev").split(".")))
    return candidate > current or candidate == current and (version.endswith("-dev") or installed.endswith("-dev"))


def fields(data):
    require(isinstance(data, dict) and set(data) == set(FIELDS)
            and all(isinstance(data[k], str) and data[k].strip() and data[k].isprintable()
                    and len(data[k]) <= length for k, length in FIELDS.items())
            and DIGEST.fullmatch(data["revision"]) and deployment.VERSION.fullmatch(data["version"]),
            "BAD_MANIFEST", ERRORS["BAD_MANIFEST"])
    return data


def checked(reply):
    code = reply.get("code")
    if code != "OK":
        if not isinstance(code, str) or code not in ERRORS and code not in deployment.ERRORS and code not in (
                "REJECTED", "TIMEOUT", "GRANT_EXPIRED", "TRANSFER_BUSY", "ADB_OFFLINE", "DESTINATION_EXISTS"):
            code = "CLI_FAILED"
        raise Fault(code, ERRORS.get(code, "未完成应用操作，请检查项目和设备"))
    return reply


def request(server, action, params):
    extra = {"ui.app.info": set(), "ui.app.save": {"changes"},
             "ui.app.build": {"request_id", "manifest", "version", "installed"}}[action]
    board = server.backend
    require(isinstance(params, dict) and set(params) == BASE | extra
            and all(isinstance(v, str) for k, v in params.items() if k != "changes")
            and APP.fullmatch(params["app"]) and params["board"] == board.cfg["board"],
            "BAD_INPUT", "请选择当前项目中的应用")
    tag, key, app = params["connection"], params["grant"], params["app"]
    require(tag or server.linux_server, "NO_COMPILER", "请先连接编译机")
    direct = server.stations._direct(tag) if tag else None
    web, project = simulator.attached(server, direct, key, params["project"])
    parent = direct.parent if direct else None
    policy = params["policy"]
    require(policy in access.PROFILES and web.info["scope"] == policy,
            "DENIED", "请核对设备授权，仅完全接管和每次询问可修改应用")
    if action != "ui.app.build":
        data = dict(app=app)
        if action == "ui.app.save":
            data["changes"] = fields(params["changes"])
        response = checked(project.workspace("app-save" if "changes" in data else "app-info", data))
        web.approved()
        info = response.get("info")
        require(isinstance(info, dict) and info.get("app") == app and project.connected(),
                "BAD_REPLY", "未核对本次应用信息")
        return fields({k: v for k, v in info.items() if k in FIELDS})

    job = params["request_id"]
    require(app != "menu" and re.fullmatch("[a-f0-9]{32}", job) and DIGEST.fullmatch(params["manifest"])
            and deployment.VERSION.fullmatch(params["version"])
            and (not params["installed"] or deployment.VERSION.fullmatch(params["installed"])),
            "BAD_INPUT", "请选择可安装的应用和版本")
    # The source manifest may still carry the release number. The compiler
    # adds the label in its temporary package, never in the user's checkout.
    release = params["version"].removesuffix("-dev")+"-dev"
    require(deployment.VERSION.fullmatch(release), "BAD_MANIFEST", "开发版本号不能超过 32 个字符")
    params = dict(params, version=release)
    require(can_install(release, params["installed"]),
            "VERSION_CONFLICT", "请先将工程版本提高到实机版本以上")
    with board.exclusive(params["board"], allow_lease=True):
        approval = board.programs.approval(key, parent)
        require(approval["scope"] == policy and project.can_deploy and project.can_sign,
                "STALE_REQUEST", "请先检查设备、开发签名与授权")
        require(approval.get("signer"), "KEY_MISSING", "请在开发设置中确认开发签名")
        grant = board.programs.grants[key]
        info = grant["info"]
        previous = info.get("workspace_task", {})
        other = info.get("build", {})
        require(previous.get("state") not in ("building", "submitting")
                and not (other.get("state") == "running" and other["started"] >= time.time()-1800)
                and not (grant.get("file") and grant["file"].row["state"] in transfers.PENDING)
                and not (grant.get("deployment") and grant["deployment"].row["state"] in deployment.ACTIVE),
                "DEPLOY_BUSY", "请等待上一个任务完成")
        require(previous.get("request_id") != job and not board.journal.operation(job, True)
                and not board.journal.operation("stage-"+job, True), "REQUEST_CONFLICT", "该任务已提交")
        task = dict(state="building", app=app, version=params["version"], project=project.id,
                    request_id=job, started=time.time())
        info["workspace_task"] = task
        worker = threading.Thread(target=_build, args=(board, web, project, parent, approval, params, info),
                                  name="workspace-build", daemon=True)
        try:
            worker.start()
        except RuntimeError:
            info.pop("workspace_task", None)
            raise Fault("START_FAILED", "无法启动编译任务") from None
        return task.copy()


def _build(board, web, project, parent, approval, p, info):
    """The compiler never supplies a deploy command or an installation receipt."""
    job, app, key = p["request_id"], p["app"], p["grant"]

    def update(state, code=""):
        with board.gate:
            if info.get("workspace_task", {}).get("request_id") == job:
                info["workspace_task"] = dict(info["workspace_task"], state=state, code=code)

    try:
        web.approved()
        params = dict(app=app, manifest=p["manifest"], fingerprint=approval["signer"])
        reply = project.workspace("build-stage", params, job)
        web.approved()
        with board.gate:
            require(board.programs.approval(key, parent) == approval and project.connected(),
                    "STALE_REQUEST", "编译期间授权或项目已改变")
            transfer = board.journal.operation("stage-"+job, True)
            # Only an existing file at this exact digest may be reused. The
            # device will still verify the bytes, publisher, app and version.
            reuse = (transfer and transfer.get("code") == reply.get("code") == "DESTINATION_EXISTS"
                     and transfer["state"] == "failed")
            if not reuse:
                checked(reply)
            sha = transfer and transfer.get("sha256")
            require(transfer and transfer.get("kind") == "transfer" and transfer["direction"] == "push"
                    and (reuse or transfer["state"] == "succeeded" and reply.get("sha256") == sha)
                    and transfer["owner"] == f"程序/{key}/workspace-{job}"
                    and transfer["board"] == p["board"] and transfer["target"] == board.cfg["adb"]
                    and isinstance(sha, str) and DIGEST.fullmatch(sha)
                    and transfer["path"] == f"{adb_files.DIRECTORY}/{sha}.pgsapp",
                    "BAD_REPLY", "未收到本次应用的传输回执")
            update("submitting")
        expected = dict(app=app, current=p["installed"], version=p["version"], publisher=approval["signer"])
        web.check(dict(board=p["board"], target=web.info["target"], grant=key, project=project.id,
                       step="submit", request_id=job, policy=p["policy"], pick="install:"+sha, expect=expected),
                  "keyboard" if parent else "compiler")
        update("submitted")
    except Fault as exc:
        update("failed", exc.code)
    except Exception as exc:
        board.journal.add("error", "工作区任务异常 · "+type(exc).__name__)
        update("failed", "RESULT_UNKNOWN")
