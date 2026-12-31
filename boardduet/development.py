"""Owner-only project selections. A checkout is not a device grant."""
import json
import re
import secrets
import shlex
import subprocess
import sys
import threading
import time

import asyncssh

from boardduet import connectivity, contribute, dev_host, dev_sources, dev_tools, editor, firmware, ssh_identity, workspace
from boardduet.core import ROOT, Fault, atomic_json, require
from boardduet.dev_tasks import AssetTask
from boardduet.program_memory import identity, valid_checkout
from boardduet.web_auth import read_private

ERRORS = {
    "COMPILER_KEY": "未能核对 Linux 开发签名，请确认已创建签名、密钥仅本人可读且已安装 OpenSSL。",
    "NOT_PROJECT": "这里不是 EScreen 工程。请选择包含 apps 和 tools/escreen 的目录。",
    "PROJECT_CHANGED": "原工程目录已替换，请重新选择并确认。",
    "EXISTS": "目标 escreen 目录已存在。请选择已有工程或更换父目录，不会覆盖文件。",
    "GIT_MISSING": "获取工程或缺失的子模块需要 Git。请在 Linux 开发机安装 Git，或选择已包含全部子模块的工程。",
    "IMAGE_GIT": "开发镜像缺少 Git，请重新准备开发镜像。无需安装 Windows Git。",
    "CLONE_FAILED": "未能从 GitHub 获取工程。请检查开发环境的网络、代理和目录权限。",
    "REPO_PARTIAL": "仓库当前版本缺少开发文件或子模块记录。已停止创建，待仓库补齐后可在原位置重试。",
    "REPO_ACCESS": "开发环境无法读取 GitHub 仓库。请核对仓库地址和访问权限。",
    "REPO_BRANCH": "未找到配置的 EScreen 分支，请核对仓库推送状态后重试。",
    "REPO_NETWORK": "从 GitHub 下载工程时连接中断。请检查开发环境的网络或代理，恢复后重试。",
    "REPO_TIMEOUT": "从 GitHub 下载工程超时。请检查网络或更换可用的代理节点，然后重试。",
    "REPO_CERT": "无法验证 GitHub 的安全证书。请检查开发环境的时间、证书和代理设置。",
    "REPO_SPACE": "工程盘空间不足，请更换位置或释放空间后重试。",
    "MODULE_SOURCE": "子模块地址与官方工程不一致，未下载。请核对工程来源和 .gitmodules。",
    "MODULE_DIRTY": "子模块目录已有文件但内容不完整，未覆盖。请核对现有文件或更换工程。",
    "LVGL_FAILED": "无法获取工程指定的 LVGL 版本。请检查网络和子模块提交是否已推送，再重试此项。",
    "CHERRY_FAILED": "无法获取工程指定的 CherryRB 版本。请检查网络和子模块提交是否已推送，再重试此项。",
    "MODULE_FAILED": "子模块获取失败，请检查开发电脑的 GitHub 连接后重试。",
    "HOST_FAILED": "开发电脑未完成操作，请检查目录、工具和账户权限。",
    "NOT_GIT": "请先选择用 Git 克隆的 EScreen 工程。",
    "NOT_UPSTREAM": "无法确认工程来自官方仓库或当前账号的 Fork，未上传。",
    "GH_FAILED": "GitHub 操作未能确认，请先刷新状态、检查网络和账号权限，不要重复提交。",
    "GH_LOGIN": "请在开发电脑上登录 GitHub CLI。",
    "GH_BUSY": "请等待当前 GitHub 任务结束。",
    "STALE_CONTRIBUTION": "当前账号或代码已变化，请刷新后重新核对。",
    "GH_BRANCH": "请在 VS Code 中切换到有名称的开发分支。",
    "GH_URL": "Git 的推送目标被改写，请检查 Git 配置。",
    "GH_CONTENT": "请填写标题和改动说明。",
    "FORK_CONFLICT": "账号下已有同名仓库，但它不是官方工程的 Fork，不会覆盖。",
    **workspace.ERRORS,
}


def command(contribution=False):
    path = "contribute.py" if contribution else "dev_host.py"
    return "python3 -I -B -c " + shlex.quote((ROOT/"boardduet"/path).read_text("utf8"))


async def remote(direct, data, timeout):
    try:
        result = await direct.conn.run(command(data["op"] == "contribution"), input=json.dumps(data), timeout=timeout, stderr=asyncssh.DEVNULL)
    except (asyncssh.Error, OSError, TimeoutError) as exc:
        raise Fault("HOST_FAILED", "远程任务中断或超时。请先核对开发机上的结果，不要重复提交。") from exc
    require(result.exit_status == 0 and len(result.stdout) <= 65536, "HOST_FAILED", ERRORS["HOST_FAILED"])
    return json.loads(result.stdout)


def execute(direct, op, *, container=None, assets=None, **params):
    data = dict(op=op, **params)
    if op in ("clone", "modules"):
        if container is not None and container.catalog:
            data["sources"] = dev_sources.project(container.catalog)
        else:
            data["sources"] = dev_sources.checkout(assets, refresh=op == "clone")
    try:
        if direct:
            timeout = {"contribution": 360, "package": 1920, "clone": 620, "modules": 1220, "doctor": 45}.get(op, 30)
            result = direct.run(remote, direct, data, timeout, wait=timeout+3)
        elif container is not None:
            from boardduet import dev_volume
            result = dev_volume.run(container, data)
        else:
            result = contribute.request(data) if op == "contribution" else dev_host.run(data)
        require(isinstance(result, dict), "HOST_FAILED", ERRORS["HOST_FAILED"])
        if "error" in result:
            code = result["error"] if result["error"] in ERRORS else "HOST_FAILED"
            raise Fault(code, ERRORS[code])
        return result
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired) as exc:
        raise Fault("HOST_FAILED", ERRORS["HOST_FAILED"]) from exc


class Development:
    def __init__(self, server):
        self.server = server
        self.stations = server.stations
        self.path = server.backend.state/"development.json"
        self.lock = threading.RLock()
        self.build = threading.Lock()
        self.assets = AssetTask()
        from boardduet.dev_sdk import Manager
        self.sdk = Manager(self)
        self.asset_dir = self.path.parent/"dev-assets"
        try:
            self.data = json.loads(read_private(self.path, 65536) or b"{}")
            if not isinstance(self.data, dict):
                self.data = {}
        except (OSError, ValueError, Fault):
            self.data = {}

    def save(self, **changes):
        with self.lock:
            data = dict(self.data, **changes)
            atomic_json(self.path, data)
            self.data = data

    def endpoint(self, mode, tag):
        if mode == "local":
            require(not tag and sys.platform in ("linux", "win32"), "BAD_MODE", "请选择连接 Linux 开发机")
            return None, dict(mode="local")
        require(mode == "remote" and tag, "BAD_MODE", "请先连接 Linux 开发机")
        with self.stations.lock:
            direct = self.stations._direct(tag)
            saved = self.stations.saved
            return direct, dict(mode="remote", host=saved["host"], port=saved["port"] or 22,
                                fingerprint=saved["fingerprint"], user=direct.user, uid=direct.uid)

    def resolve(self, token, tag):
        data = self.data
        profile = data.get(data.get("active", ""))
        require(profile and profile["id"] == token, "PROJECT_CHANGED", ERRORS["PROJECT_CHANGED"])
        direct, endpoint = self.endpoint(profile["mode"], tag)
        require(all(profile.get(k) == v for k, v in endpoint.items()), "SOURCE_CHANGED", "开发电脑或账户已变化，请重新核对。")
        return direct, profile

    def match(self, result, tag):
        data = self.data
        if data.get("active") != "remote":
            return
        try:
            direct, profile = self.resolve(data["remote"]["id"], tag)
        except Fault:
            return
        for target in result["targets"]:
            for grant in target["grants"]:
                with direct.lock:
                    route = direct.routes.get(grant["id"])
                if not route:
                    continue
                web = route[0]
                with web.lock:
                    for item in grant["projects"]:
                        project = web.projects.get(item["id"])
                        if project and project.checkout == profile["checkout"]:
                            item["development"] = profile["id"]

    def previous(self):
        # An SSH bookmark alone is not a trusted project.
        cfg = self.stations.saved
        if not cfg.get("direct"):
            return None
        candidates = []
        for row in list(self.server.backend.programs.saved.rows.values()):
            if not row.get("checkout") or row["expires"] is not None and row["expires"] <= time.time():
                continue
            issuer = identity("direct", identity(cfg["host"], cfg["port"] or 22, row["user"], cfg["fingerprint"]))
            if row["issuer"] == issuer:
                checkout = row["checkout"]
                entry = identity("entry", row["id"], checkout["root"], checkout["device"], checkout["inode"])[:32]
                candidates.append(dict(mode="remote", entry=entry, id=secrets.token_hex(16), host=cfg["host"], port=cfg["port"] or 22,
                                       fingerprint=cfg["fingerprint"], user=row["user"], uid=row["uid"], checkout=row["checkout"]))
        return candidates[0] if len(candidates) == 1 else None

    def status(self):
        with self.lock:
            if not self.data.get("active") and (profile := self.previous()):
                self.save(active="remote", remote=profile, onboarding="configured")
            # Preserve existing settled profiles on upgrade, but not a checkout
            # selected in step 4 that still has a trial pending.
            active = self.data.get(self.data.get("active", ""))
            if active and not self.data.get("onboarding") and (
                    active.get("entry") or self.data.get("progress", {}).get("step") == 5):
                self.save(onboarding="configured")
            return {k: v for k, v in self.data.items()
                    if k in ("active", "local", "remote", "progress", "candidate", "onboarding", "checked_id", "full", "fullMode", "scope")}

    def select(self, p):
        mode, tag = p["mode"], p.get("connection", "")
        direct, endpoint = self.endpoint(mode, tag)
        expected = self.data.get(mode)
        container = self.container() if not direct and sys.platform == "win32" else None
        folder = p.get("folder","") if container else str(firmware.directory_path(p["folder"], remote=bool(direct)))
        create = p.get("create") is True
        restoring = p.get("restore") is True
        if not restoring and not container:
            from boardduet.dev_library import path_check
            path_check(folder)
        if restoring:
            require(not create and expected and expected["id"] == p.get("id") and
                    all(expected.get(k) == v for k, v in endpoint.items()) and expected["checkout"].get("volume" if container else "root") == folder,
                    "SOURCE_CHANGED", "当前电脑、账户或工程与上次不同，请重新选择。")
        else:
            require(p.get("trust") is True, "TRUST_REQUIRED", "请确认工程来源可信。")
        facts = execute(direct, "clone" if create else "inspect", container=container, assets=self.asset_dir, folder=folder)
        checkout = facts["checkout"]
        if direct:
            require(valid_checkout(checkout), "NOT_PROJECT", ERRORS["NOT_PROJECT"])
        if restoring:
            require(expected["checkout"] == checkout, "PROJECT_CHANGED", ERRORS["PROJECT_CHANGED"])
        require(facts["writable"], "READ_ONLY", "应用目录不可写，请核对开发账户的目录权限。")
        profile = expected if restoring else dict(endpoint, checkout=checkout, id=secrets.token_hex(16))
        if direct:
            self.stations._direct(tag)
        with self.lock:
            require(self.data.get(mode) == expected, "PROJECT_CHANGED", ERRORS["PROJECT_CHANGED"])
            if p.get("resume") is True:
                require(restoring and self.data.get("active") == mode, "PROJECT_CHANGED", ERRORS["PROJECT_CHANGED"])
            if profile != expected or self.data.get("active") != mode:
                if p.get("stage") is True:
                    self.save(candidate=profile)
                else:
                    self.commit(profile)
        return dict(profile=profile, modules=facts["modules"], free=facts["free"],
                    revision=facts.get("revision", ""), missing=facts.get("missing", []))

    def commit(self, profile):
        board = self.server.backend
        with board.exclusive(allow_lease=True):
            require(not self.build.locked() and not any(
                g["info"].get("workspace_task", {}).get("state") in ("building", "submitting") or
                g.get("deployment") and g["deployment"].row.get("state") == "writing"
                for g in board.programs.grants.values()), "DEVICE_BUSY", "请等待当前任务完成再切换工程。")
            self.save(active=profile["mode"], candidate=None, **{profile["mode"]: profile})

    def container(self):
        from boardduet.dev_container import Container
        require(sys.platform == "win32", "BAD_MODE", "仅 Windows 本机可调用此环境。")
        return Container(self.server.backend.state)

    def inspect_project(self, direct, checkout):
        container = self.container() if not direct and sys.platform == "win32" else None
        folder = checkout.get("volume") if container else checkout["root"]
        facts = execute(direct,"inspect",container=container,folder=folder)
        require(facts["checkout"] == checkout, "PROJECT_CHANGED", ERRORS["PROJECT_CHANGED"])
        return facts

    def prepare(self, p):
        tag = p.get("connection", "")
        data = self.data
        profile = data.get("candidate")
        if not profile or profile["id"] != p["id"]:
            direct, profile = self.resolve(p["id"], tag)
        else:
            direct, endpoint = self.endpoint(profile["mode"], tag)
            require(all(profile.get(k) == v for k, v in endpoint.items()), "SOURCE_CHANGED", "开发电脑或账户已变化。")
        checkout = profile["checkout"]
        if p["op"] == "inspect":
            return self.inspect_project(direct,checkout)
        if p["op"] == "activate":
            facts = self.inspect_project(direct,checkout)
            require(facts["writable"], "PROJECT_CHANGED", ERRORS["PROJECT_CHANGED"])
            with self.lock:
                if self.data.get("candidate") == profile:
                    self.commit(profile)
                else:
                    self.resolve(p["id"], tag)
            return {}
        if not direct and sys.platform == "win32":
            if p["op"] == "doctor":
                return self.container().doctor(checkout)
            if p["op"] == "modules":
                return execute(None, "modules", container=self.container(), assets=self.asset_dir, checkout=checkout)
        require(p["op"] != "doctor" or direct or self.server.linux_server, "NO_COMPILER", "请准备 Linux 环境。")
        return execute(direct, p["op"], assets=self.asset_dir, checkout=checkout)

    def request(self, p):
        op = p["op"]
        if op == "status":
            try:
                sources = dev_sources.checkout(self.asset_dir, online=False)
            except Fault:
                sources = None
            return dict(self.status(), sources=sources, sdkTask=self.assets.status())
        if op in ("releaseList","releaseApply","releaseRemove"):
            from boardduet.dev_library import Library
            return Library(self,p).request(p)
        if op in ("repository", "versions"):
            from boardduet import maintenance
            return maintenance.repository(self,p) if op=="repository" else maintenance.versions(self,p)
        if op in ("sdkPlan", "sdkApply", "sdkOpen"):
            return self.sdk.request(p)
        if op == "onboarding":
            # This is a workstation preference, not evidence of hardware access,
            # editor authentication or live build capabilities.
            with self.lock:
                if p.get("manual") is True:
                    self.save(onboarding="manual")
                else:
                    _, profile = self.resolve(p.get("id"), p.get("connection", ""))
                    self.save(onboarding="configured", scope="app", checked_id=profile["id"])
            return {}
        if op == "progress":
            step, mode = p["step"], p["mode"]
            require(step in (1, 2, 3, 4, 5) and mode in ("", "remote", "local"),
                    "BAD_INPUT", "请重新选择开发方式")
            progress = dict(step=step, mode=mode, paused=p.get("paused") is True)
            if p.get("scope") in ("app","full"):
                progress["scope"] = p["scope"]
            if p.get("resume") is True and not progress["paused"] and step < 5:
                progress["resume"] = True
            if p.get("part") in ("tools","image","sdk","source","verify","full","project","compatibility"):
                progress["part"] = p["part"]
            if p.get("part") in ("project","sdk","full","image","compatibility"):
                picks=p.get("picks",{})
                if isinstance(picks,dict):
                    progress["picks"]={k:v for k,v in picks.items() if k in ("project","sdk","full","image")
                                       and isinstance(v,str) and re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}",v)}
                if isinstance(p.get("parent"),str) and p["parent"].isprintable() and len(p["parent"])<=2048:
                    progress["parent"]=p["parent"]
                if mode=="remote" and p.get("connection"):
                    _, progress["endpoint"] = self.endpoint(mode,p["connection"])
                if isinstance(p.get("mirrors"),dict):
                    from boardduet.dev_releases import KINDS,mirror
                    mirrors={}
                    for kind,value in p["mirrors"].items():
                        if kind in KINDS:
                            try:
                                mirrors[kind]=mirror(value,kind)
                            except Fault:
                                pass
                    if mirrors:
                        progress["mirrors"]=mirrors
            if step == 3 and mode == "remote":
                # Host input is a hint, never a trusted identity or a password.
                for key, limit in (("address", 253), ("user", 64), ("port", 5)):
                    text = p.get(key)
                    if isinstance(text, str) and text.isprintable() and len(text) <= limit:
                        progress[key] = text
            if (step == 4 or step == 3 and mode == "local") and isinstance(p.get("folder"), str):
                folder = p["folder"]
                if folder.isprintable() and len(folder) <= 2048:
                    progress.update(folder=folder, create=p.get("create") is True)
                    if mode == "remote":
                        _, endpoint = self.endpoint(mode, p.get("connection"))
                        progress["endpoint"] = endpoint
            selection = {}
            if step == 5:
                selection["scope"] = progress.get("scope", "app")
                if selection["scope"] == "full" and mode in self.data.get("full", {}):
                    selection["fullMode"] = mode
            self.save(progress=progress, **selection)
            return {}
        if op == "editorNetwork":
            if p.get("extension") is True:
                return connectivity.probe("marketplace.visualstudio.com", "/items?itemName=ms-vscode-remote.remote-ssh")
            return connectivity.probe("code.visualstudio.com", "/download")
        if op == "tools":
            manual = p.get("editor")
            if manual:
                from boardduet.dev_library import path_check
                require(isinstance(manual,str),"BAD_PATH","请选择 VS Code 安装位置。")
                path_check(manual)
            path = editor.discover(manual or self.data.get("editor", ""), bool(manual))
            if manual:
                self.save(editor=str(path))
            result = editor.tools(path, p.get("mode") == "remote")
            if p.get("mode") == "local" and sys.platform == "win32":
                from boardduet import windows_host
                result["containers"] = bool(path and editor.extension_installed(path,"remote-containers"))
                result["docker"] = windows_host.docker()
                if result["docker"]["engine"] == "ok":
                    job = self.assets.status()
                    result["assets"] = self.container().status()
                    if job:
                        result["assets"]["job"] = job
            return result
        if op == "catalog":
            require(set(p) <= {"op","board","refresh"}, "BAD_INPUT", "请重新查询官方开发资源。")
            require(not self.assets.status(), "BUSY", "准备任务进行中，请稍后查询。")
            container = self.container()
            assets = container.query_catalog(p.get("refresh") is True)
            return dict(assets=assets, sources=dev_sources.project(container.catalog))
        if op in ("sdkUpdate","imageUpdate"):
            require(set(p) <= {"op","board","confirm","updateId"} and p.get("confirm") is True
                    and isinstance(p.get("updateId"),str) and p["updateId"],
                    "CONFIRM_REQUIRED","请先核对开发环境版本。")
            container = self.container()
            def update(report):
                require(self.build.acquire(blocking=False), "BUILD_BUSY", "请等编译任务完成后再更新。")
                try:
                    method = container.update_image if op=="imageUpdate" else container.update_sdk
                    result = method(p["updateId"], report)
                    self.save(checked_id=None)
                    return result
                finally:
                    self.build.release()
            return self.assets.submit("imageUpdate" if op=="imageUpdate" else "sdk", update)
        if op == "firmwareWorkspace":
            from boardduet import dev_volume
            require(p.get("confirm") is True and set(p) <= {"op","board","confirm"},
                    "CONFIRM_REQUIRED", "请在本机打开固件工作区。")
            return dev_volume.open_firmware(self.container(), editor.discover(self.data.get("editor","")))
        if op == "volumes":
            from boardduet import dev_volume
            return dict(volumes=dev_volume.volumes(self.container()))
        if op == "installTool":
            return dev_tools.install(p.get("tool"), p.get("confirm"))
        if op == "prepareAsset":
            require(p.get("asset") in ("image", "sdk") and p.get("confirm") is True,
                    "CONFIRM_REQUIRED", "请先确认准备内容。")
            container = self.container()
            require(set(p) <= {"op","board","confirm","asset","local","catalogId"}, "BAD_INPUT", "不接受自定义资源地址。")
            require(container.selection and p.get("catalogId") == container.selection,
                    "SOURCE_CHANGED", "开发资源版本已变化，请重新检测后确认。")
            return self.assets.start(container, p["asset"], p.get("local") is True)
        if op == "assetProgress":
            return self.assets.status(p["id"])
        if op == "assetNetwork":
            require(set(p)<= {"op","board","id"} and isinstance(p.get("id"),str),"BAD_INPUT","请核对当前下载任务。")
            return self.assets.check_network(p["id"])
        if op == "windowsSettings":
            from boardduet import windows_host
            return windows_host.open_settings(p.get("section"))
        if op == "key":
            return ssh_identity.setup(self.stations, p["connection"])
        if op == "startDocker":
            from boardduet import windows_host
            return windows_host.start()
        if op == "environment":
            direct, _ = self.endpoint(p["mode"], p.get("connection", ""))
            if not direct and sys.platform == "win32":
                from boardduet import windows_host
                return windows_host.inspect()
            return execute(direct, op)
        if op == "select":
            return self.select(p)
        if op in ("activate", "modules", "doctor", "inspect"):
            return self.prepare(p)
        direct, profile = self.resolve(p["id"], p.get("connection", ""))
        checkout = profile["checkout"]
        if op == "ghLogin":
            require(not direct and p.get("confirm") is True, "DENIED", "请在开发电脑登录 GitHub CLI。")
            return dev_tools.login()
        if op == "contribution":
            action = p.get("action", "status")
            require(action in ("status", "fork", "push", "pr"), "BAD_INPUT", "请选择贡献步骤。")
            container = self.container() if not direct and sys.platform=="win32" else None
            return execute(direct, op, container=container, checkout=checkout, action=action, confirm=p.get("confirm") is True,
                           expected=p.get("expected"), title=p.get("title",""), body=p.get("body",""))
        if op == "open":
            self.inspect_project(direct,checkout)
            path = editor.discover(self.data.get("editor",""))
            if not direct and sys.platform=="win32":
                from boardduet import dev_volume
                require(path and editor.extension_installed(path,"remote-containers"),"EDITOR_MISSING",
                        "请先在 VS Code 安装 Dev Containers 扩展。")
                name = dev_volume.editor_container(self.container(), checkout)
                editor.open_project(path, dict(profile, container=name))
            else:
                editor.open_project(path, profile)
            return {}
        container = self.container() if not direct and sys.platform == "win32" else None
        require(container or direct or self.server.linux_server, "NO_COMPILER", "本机需要先准备 Linux 开发环境。")
        app = p.get("app")
        require(isinstance(app, str) and workspace.APP.fullmatch(app), "BAD_INPUT", "请选择有效应用")
        if op == "info":
            changes = workspace.fields(p["changes"]) if "changes" in p else None
            result = (container.info(checkout,app,changes) if container else
                      execute(direct, op, checkout=checkout, app=app, changes=changes))
            require(result.get("app") == app, "BAD_REPLY", "应用不匹配")
            return workspace.fields({k: result.get(k) for k in workspace.FIELDS})
        require(op == "package" and app != "menu", "BAD_INPUT", "请选择要编译的应用")
        require(self.build.acquire(blocking=False), "BUILD_BUSY", "已有编译任务，请等待完成。")
        try:
            if container:
                return container.package(checkout,app,self.server.developer_identity)
            if not direct:
                from boardduet.developer_identity import fingerprint
                key = self.server.developer_identity.signing_key()
                return execute(None, op, checkout=checkout, app=app, expected_signer=fingerprint(key))
            return execute(direct, op, checkout=checkout, app=app)
        finally:
            self.build.release()
