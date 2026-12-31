"""Manage SDK selections independently of the desktop updater and USB application binding."""
import json
from pathlib import PurePosixPath
import secrets
import shlex
import subprocess
import sys
import threading
import time

from boardduet import dev_sources, dev_stream, editor, firmware
from boardduet.core import ROOT, Fault, require

MESSAGES = {
    "SDK_IN_USE":"该 SDK 仍有工程在使用，请先为关联工程切换工具链。",
    "SDK_PATH":"请选择开发电脑上真实存在的目录。",
    "SDK_CHANGED":"目录或已选版本发生变化，请重新检查。不会覆盖原目录。",
    "SDK_EXTERNAL":"已存在手动管理的 SDK 或同名目录。不会覆盖，请选择其他位置。",
    "SDK_TOOLS":"请补齐开发电脑的工具，核对架构和写入权限后重试。",
    "SDK_SPACE":"剩余空间不足以下载 SDK，请清理空间或更换目录。",
    "SDK_IO":"开发电脑未完成 SDK 操作。请检查磁盘空间及目录权限后重试。",
    "SDK_FETCH":"未能获取指定版本，请检查开发电脑的 GitHub 连接。可以重试。",
    "SDK_SYNC":"完整 SDK 尚未同步完成。请检查空间、网络、Python 2.7 和本地改动，再继续准备。",
    "SDK_VERIFY":"SDK 文件或工具链检查未通过，未切换当前版本。",
    "SDK_INTEGRITY":"下载内容与官方清单不符，已停止操作。",
    "BUSY":"已有 SDK 任务，请等待完成。",
}


async def ssh_call(conn, command, data, timeout, report=None):
    import asyncssh
    try:
        if report:
            return await dev_stream.remote(conn,command,data,timeout,report)
        result=await conn.run(command, input=data, timeout=timeout, stderr=asyncssh.DEVNULL)
        require(result.exit_status==0,"HOST_FAILED","远程命令失败，请重新检查开发环境。")
        return result.stdout
    except (asyncssh.Error, TimeoutError, OSError) as exc:
        raise Fault("SDK_IO", "远程任务中断。请重新连接同一账户，检查现场后再继续。") from exc


class Target:
    def __init__(self, dev, mode, tag, full):
        self.dev, self.mode, self.tag = dev, mode, tag
        self.direct, self.endpoint = dev.endpoint(mode, tag)
        self.container = None
        self.read_mount = None
        self.name = None
        if not self.direct and sys.platform=="win32":
            from boardduet import dev_volume
            self.container = dev.container()
            if full:
                require(self.container.status()["image"], "ENV_MISSING", "请先准备开发镜像。")
                self.cid, self.name = dev_volume.ensure_firmware(self.container)

    def check(self):
        direct, endpoint = self.dev.endpoint(self.mode, self.tag)
        require(self.direct is direct and self.endpoint == endpoint, "SOURCE_CHANGED", "开发电脑已变化，请重新检查。")

    def call(self, worker, request, timeout=60, report=None):
        self.check()
        source = (ROOT/"boardduet"/worker).read_text("utf8")
        cmd = ["python3", "-I", "-B", "-c", source]
        data = json.dumps(dict(request,stream=True) if report else request)
        try:
            if self.direct:
                output = self.direct.run(ssh_call, self.direct.conn, shlex.join(cmd), data, timeout, report, wait=timeout+5)
                code = 0
            elif self.container:
                if self.read_mount:
                    from boardduet.dev_container import ISOLATED
                    args = ["run","--pull=never","--rm","-i",*ISOLATED,*self.read_mount,self.container.data["image"],*cmd]
                else:
                    args = ["exec", "-i", self.cid, *cmd]
                reply = self.container.execute(args, input=data.encode(), timeout=timeout,stream=report)
                code, output = reply.returncode, reply.stdout
            else:
                reply = (dev_stream.local(cmd,data.encode(),timeout,report) if report else
                         subprocess.run(cmd, input=data.encode(), capture_output=True, timeout=timeout))
                code, output = reply.returncode, reply.stdout
            require(code==0 and len(output)<=65536, "SDK_IO", MESSAGES["SDK_IO"])
            result = json.loads(output)
            require(isinstance(result,dict), "SDK_IO", MESSAGES["SDK_IO"])
        except (ValueError, TypeError, OSError, subprocess.TimeoutExpired):
            raise Fault("SDK_IO", MESSAGES["SDK_IO"]) from None
        if "error" in result:
            from boardduet.development import ERRORS
            code = result["error"]
            raise Fault(code, MESSAGES.get(code, ERRORS.get(code, MESSAGES["SDK_IO"])))
        return result

    def sdk(self, op, payload, timeout=60, report=None):
        return self.call("sdk_host.py", dict(payload,op=op), timeout,report)

    def project(self, root, catalog, report, sources=None):
        report("project")
        directory = str(PurePosixPath(root)/"escreen")
        sources = sources or dev_sources.project(catalog)
        try:
            row = self.call("dev_host.py", dict(op="inspect", folder=directory))
        except Fault as exc:
            if exc.code not in ("NOT_PROJECT", "HOST_FAILED"):
                raise
            row = self.call("dev_host.py", dict(op="clone", folder=root, sources=sources), 630,report)
        require(row["checkout"]["root"]==directory and row["writable"], "SDK_CHANGED", MESSAGES["SDK_CHANGED"])
        report("modules")
        if not row["modules"]:
            row = self.call("dev_host.py",dict(op="modules",checkout=row["checkout"],sources=sources),1250,report)
        require(row.get("modules"), "MODULE_FAILED", "请检查子模块和开发电脑的 GitHub 连接。")
        return row["checkout"]


class Manager:
    def __init__(self, dev):
        self.dev = dev
        self.lock = threading.Lock()
        self.plans = {}

    def app_profile(self, target, profile_id):
        profile = self.dev.data.get("candidate")
        if not profile or profile["id"] != profile_id:
            _, profile = self.dev.resolve(profile_id, target.tag)
        require(all(profile.get(k)==v for k,v in target.endpoint.items()), "SOURCE_CHANGED", MESSAGES["SDK_CHANGED"])
        self.dev.inspect_project(target.direct, profile["checkout"])
        return profile

    def request(self, p):
        op = p["op"]
        dev = self.dev
        require(not dev.assets.status(), "BUSY", MESSAGES["BUSY"])
        if op == "sdkApply":
            require(set(p) <= {"op","board","token","confirm"} and p.get("confirm") is True
                    and isinstance(p.get("token"),str), "CONFIRM_REQUIRED", "请先确认 SDK 版本和位置。")
            with self.lock:
                plan = self.plans.pop(p["token"], None)
            require(plan and time.monotonic() <= plan[0], "SOURCE_CHANGED", MESSAGES["SDK_CHANGED"])
            _, target, payload, catalog = plan
            target.check()
            require(dev_sources.load(dev.asset_dir)==catalog, "SOURCE_CHANGED", "资源清单已更新，请重新检查。")
            return dev.assets.submit("full" if payload["scope"]=="full" else "nativeSdk",
                                     lambda report: self.apply(target, payload, catalog, report),
                                     context=dict(endpoint=target.endpoint, parent=payload["parent"],
                                                  profileId=payload.get("profileId")))
        require(p.get("mode") in ("local","remote") and p.get("scope") in ("app","full")
                and set(p) <= {"op","scope","mode","connection","folder","id","board","refresh","confirm"},
                "BAD_INPUT", "请重新选择开发方式。")
        mode, scope, tag = p["mode"], p["scope"], p.get("connection","")
        full = scope=="full"
        require(full or op=="sdkPlan" and (mode=="remote" or sys.platform=="linux"), "BAD_MODE", "请选择适用的开发环境。")
        if mode=="local" and sys.platform=="win32":
            require(p.get("confirm") is True, "CONFIRM_REQUIRED", "请先确认打开 Ubuntu 工作区。")
        target = Target(dev,mode,tag,full)
        saved = dev.data.get("full",{}).get(mode)
        if saved and not all(saved.get(k)==v for k,v in target.endpoint.items()):
            saved = None
        if op=="sdkOpen":
            require(saved and saved["id"]==p.get("id"),"SOURCE_CHANGED","请重新核对 SDK 和开发电脑。")
            row = target.sdk("probe",dict(scope=scope,parent=saved["parent"]))
            require(row["root"]==saved["root"] and row["current"]==saved["current"] and row["usable"],
                    "SDK_CHANGED", MESSAGES["SDK_CHANGED"])
            code = editor.discover(dev.data.get("editor",""))
            if target.container:
                require(code and editor.extension_installed(code, "remote-containers"), "EDITOR_MISSING",
                        "请先在 VS Code 安装 Dev Containers 扩展。")
            target.check()
            editor.open_project(code,dict(target.endpoint,container=target.name,checkout=dict(root=row["root"])))
            dev.save(fullMode=mode, scope="full")
            return dict(editor=True)
        if full:
            if target.container:
                from boardduet.dev_volume import FIRMWARE_ROOT
                parent = FIRMWARE_ROOT
            else:
                parent = str(firmware.directory_path(p.get("folder") or (saved or {}).get("parent",""), remote=bool(tag)))
        else:
            profile = self.app_profile(target, p.get("id"))
            parent = str(PurePosixPath(profile["checkout"]["root"]).parent)
        row = target.sdk("probe",dict(scope=scope,parent=parent))
        # Previously prepared workspaces can be opened even when GitHub is unavailable.
        current = row["current"]
        if saved and full and row["usable"] and saved["current"] == current and saved["root"]==row["root"]:
            row["profile"] = saved
        try:
            catalog, source = dev_sources.query(dev.asset_dir, refresh=p.get("refresh") is True)
            if full and source == "cache" and "full" not in catalog:
                catalog, source = dev_sources.query(dev.asset_dir, refresh=True)
        except Fault as exc:
            if row.get("profile"):
                return dict(row, source="offline", warning=str(exc))
            raise
        spec = catalog.get("full" if full else "sdk")
        if not spec and row.get("profile"):
            return dict(row, source=source, warning="未找到完整 SDK 的更新信息，可以继续使用现有工作区。")
        require(spec, "SDK_MISSING", "官方清单缺少此类型的 SDK，请重新查询。")
        version = spec["revision"][:12] if full else dev_sources.sdk_version(spec)
        latest = scope+"-"+(spec["revision"] if full else spec["sha256"])
        same = bool(current and current["key"]==latest)
        row.update(source=source, version=version, size=spec["size"], projects=spec.get("projects"), same=same)
        # A stale cache can be used for first installation, not to replace an installed SDK.
        if current and not same and source != "online":
            return row
        if row["compatible"] and row["writable"] and not row["missing"]:
            token = secrets.token_hex(16)
            payload = dict(scope=scope,parent=parent,inode=row["inode"],current=current,spec=spec)
            if not full:
                payload.update(checkout=profile["checkout"],profileId=profile["id"])
            with self.lock:
                self.plans = {token:(time.monotonic()+1800,target,payload,catalog)}
            row["token"] = token
        return row

    def apply(self, target, payload, catalog, report):
        dev = self.dev
        full = payload["scope"]=="full"
        def check_selection():
            target.check()
            require(dev_sources.load(dev.asset_dir)==catalog, "SOURCE_CHANGED", "资源清单已更新，请重新检查。")
            if not full:
                profile = self.app_profile(target, payload["profileId"])
                require(profile["checkout"] == payload["checkout"], "SOURCE_CHANGED", MESSAGES["SDK_CHANGED"])

        require(dev.build.acquire(blocking=False), "BUILD_BUSY", "请等待编译任务结束后再准备 SDK。")
        try:
            check_selection()
            report("checking")
            base = target.sdk("init",payload)["root"]
            if full:
                target.project(base,catalog,report)
            result = self.install_files(target,payload,report,check_selection)
            if full:
                saved = dict(target.endpoint, id=secrets.token_hex(16), parent=payload["parent"], **result)
                with dev.lock:
                    records = dict(dev.data.get("full",{}))
                    records[target.mode] = saved
                    dev.save(full=records, fullMode=target.mode, scope="full", onboarding="configured")
                result["profile"] = saved
            return result
        finally:
            dev.build.release()


    def install_files(self, target, payload, report, check_selection):
        full=payload["scope"]=="full"
        dev=self.dev
        report("fetchSdk")
        target.sdk("fetch",payload,1800,report if not full else None)
        if full:
            report("syncSdk")
            target.sdk("sync",payload,7350)
        report("verifySdk")
        check_selection()
        if not full:
            # A lost SSH reply must not leave the old compiler trial marked valid.
            dev.save(checked_id=None)
        result = target.sdk("activate",payload,300)
        target.check()
        return result
