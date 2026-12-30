"""Owner-only personal publication: prepare locally, review, then publish once."""
import asyncio
import base64
import hashlib
import json
from pathlib import Path
import re
import secrets
import shlex
import shutil
import tarfile
import tempfile
import time

import asyncssh

from boardduet import identity_files, publish_host
from boardduet.core import ROOT, Fault, require
from boardduet.deployment import VERSION, HEX
from boardduet.program_memory import identity

ERRORS = {
    "GH_MISSING":"请在开发电脑或 VS Code 开发容器中安装 GitHub CLI。离线导出不需要它。",
    "GH_LOGIN":"请先在开发环境中登录 GitHub CLI，再重新准备。",
    "WRONG_ACCOUNT":"GitHub CLI 与工作台登录的账号不同，请核对账号。",
    "REPO_CONFLICT":"同名仓库不是可核对的个人应用源，未修改仓库。",
    "REPO_NAME":"当前应用 ID 太长，无法作为 GitHub 发布仓库名称。",
    "PUBLISH_STALE":"工程、账号或上次发布已变化，请重新准备。",
    "ARTIFACT_CHANGED":"发布文件已变化，请重新准备。",
    "SIGNER_CHANGED":"签名工具与已核验版本不同，请先更新 EScreen 工程。",
    "DEV_VERSION":"应用与运行库都需要正式版本号。请完成测试后修改版本，再准备发布。",
    "KEY_MISSING":"请先在开发环境中准备个人开发者身份。",
    "KEY_CHANGED":"发布身份已变化，请核对原签名。",
    "VERSION_EXISTS":"该版本已经发布，请先提高版本号。",
    "VERSION_CHANGED":"编译期间版本已变化，请重新准备。",
    "BUILD_FAILED":"ARM 编译失败，请核对工程和开发环境。",
    "PACKAGE_FAILED":"签名或旧清单校验失败，请检查版本、签名和运行库。",
    "WRONG_FEED":"此前发布的应用或来源不匹配，未上传。",
    "PROJECT_CHANGED":"工程已切换，请重新选择应用。",
    "PUBLISH_FAILED":"无法核对发布条件，请检查开发环境、网络和 GitHub CLI。",
    "PUBLISH_UNKNOWN":"无法确认发布结果，请到 GitHub 查看仓库、标签及草稿，不要重复提交。",
}


def check_receipt(row, app, version, repo, expected=None):
    def valid(ok):
        require(ok, "BAD_REPLY", "发布文件与待核对的应用不符。")
    try:
        valid(row["app"] == app and row["version"] == version and row["repo"] == repo)
        valid(row["tag"] == ("v"+version if repo else None))
        valid(HEX.fullmatch(row["fingerprint"]) and (not expected or row["fingerprint"] == expected))
        valid(re.fullmatch("app-[a-f0-9]{24}",row["source"]))
        files = row["files"]
        required = {"index.json","SHA256SUMS",row["source"]+".pub",f"{app}-{version}-rk3506-linux-armhf.pgsapp"}
        valid(len(files)==5 and required < files.keys() and all(HEX.fullmatch(v) for v in files.values()))
        lib, = files.keys()-required
        valid(re.fullmatch(r"libpgs_core_[a-f0-9]{16}\.so\.[0-9.]+-rk3506-linux-armhf\.pgslib",lib))
        return {k:row[k] for k in ("app","version","repo","tag","source","fingerprint","files")}
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Fault("BAD_REPLY","发布回执不完整。") from exc


def export_release(stream, packages, app, fingerprint, publication):
    with tempfile.TemporaryDirectory(dir=packages) as tmp:
        folder = Path(tmp)/"release"
        folder.mkdir()
        actual = {}
        receipt = None
        with tarfile.open(fileobj=stream,mode="r|") as archive:
            for entry in archive:
                require(entry.isfile() and re.fullmatch(r"[a-zA-Z0-9_][\w.-]{0,245}",entry.name)
                        and 0 < entry.size <= 128*1024**2 and len(actual) <= 5, "BAD_REPLY","无效的发布文件。")
                src = archive.extractfile(entry)
                if entry.name == "receipt.json":
                    require(entry.size <= 8192 and receipt is None,"BAD_REPLY","发布回执异常。")
                    receipt = json.load(src)
                else:
                    path = folder/entry.name
                    with path.open("xb") as out:
                        shutil.copyfileobj(src,out)
                    actual[entry.name] = publish_host.sha(path.read_bytes())
        row = check_receipt(receipt,app,publication["version"],publication["repo"],fingerprint)
        require(actual == row["files"],"BAD_REPLY","导出文件与回执不一致。")
        dest = packages/("release-"+secrets.token_hex(16))
        folder.rename(dest)
        return dict(folder=str(dest),receipt=row)


async def remote(direct, data, timeout):
    cmd = "python3 -I -B -c "+shlex.quote((ROOT/"boardduet/publish_host.py").read_text("utf8"))
    reply = await direct.conn.run(cmd,input=json.dumps(data)+"\n",timeout=timeout,stderr=asyncssh.DEVNULL)
    code = "PUBLISH_UNKNOWN" if data["operation"]=="publish" else "PUBLISH_FAILED"
    require(reply.returncode==0 and len(reply.stdout)<=16384,code,ERRORS[code])
    return json.loads(reply.stdout)


def execute(direct, container, data, folder=None):
    publishing = data["operation"]=="publish"
    timeout = 1000 if publishing else 2200
    try:
        if direct:
            result = direct.run(remote,direct,data,timeout,wait=timeout+5)
        elif container:
            from boardduet.dev_volume import editor_container
            name = editor_container(container,data["checkout"])
            script = (ROOT/"boardduet/publish_host.py").read_text("utf8")
            with tempfile.TemporaryFile() as stream:
                stream.write(json.dumps(dict(data,container=True)).encode()+b"\n")
                if publishing:
                    for filename, digest in sorted(data["receipt"]["files"].items()):
                        path = Path(folder)/filename
                        require(path.is_file() and not path.is_symlink() and path.stat().st_size<=128*1024**2,
                                "ARTIFACT_CHANGED",ERRORS["ARTIFACT_CHANGED"])
                        content = path.read_bytes()
                        require(hashlib.sha256(content).hexdigest()==digest,"ARTIFACT_CHANGED",ERRORS["ARTIFACT_CHANGED"])
                        stream.write(len(content).to_bytes(8,"big"))
                        stream.write(content)
                stream.seek(0)
                proc = container.execute(["exec","-i",name,"python3","-I","-B","-c",script],
                                         stdin=stream,timeout=timeout)
            result = json.loads(proc.stdout)
        else:
            result = publish_host.request(data)
        if "error" in result:
            code = result["error"]
            raise Fault(code,ERRORS.get(code,ERRORS["PUBLISH_FAILED"]))
        return result
    except Fault as exc:
        if publishing and exc.code in ("DOCKER_TIMEOUT","DOCKER_FAILED","HOST_FAILED"):
            raise Fault("PUBLISH_UNKNOWN",ERRORS["PUBLISH_UNKNOWN"]) from exc
        raise
    except (OSError, ValueError, KeyError, TypeError, asyncio.TimeoutError, asyncssh.Error) as exc:
        code = "PUBLISH_UNKNOWN" if publishing else "PUBLISH_FAILED"
        raise Fault(code,ERRORS[code]) from exc


class Publisher:
    def __init__(self,server):
        self.server = server
        self.pending = {}

    def request(self,p,login,session):
        op = p.get("op")
        require(op in ("prepare","publish") and p.get("confirm") is True and isinstance(session,str)
                and re.fullmatch(r"[\w-]{1,64}",session),"CONFIRM_REQUIRED","请核对当前发布操作。")
        extra = {"app","version","online"} if op=="prepare" else {"ticket"}
        require(set(p) == {"board","id","connection","op","confirm"} | extra and
                all(isinstance(p[k],str) for k in ("board","id","connection")),"BAD_INPUT","发布参数无效。")
        dev = self.server.development
        require(dev.build.acquire(blocking=False),"BUILD_BUSY","已有任务正在执行。")
        try:
            direct, profile = dev.resolve(p["id"],p["connection"])
            container = dev.container() if profile["checkout"].get("volume") else None
            account = self.server.auth.account
            require(account and account.get("id"),"DENIED","请重新登录工作台。")
            owner = identity(login,session,p["id"],p["connection"],account["id"])
            self.pending = {k:v for k,v in self.pending.items() if v["until"] > time.monotonic()}
            if op == "publish":
                job = self.pending.get(owner)
                require(job and job["ticket"]==p["ticket"] and job["checkout"]==profile["checkout"],
                        "PUBLISH_STALE",ERRORS["PUBLISH_STALE"])
                self.pending.pop(owner)
                data = {k:job[k] for k in ("checkout","ticket","app","version","account","base","receipt")}
                result = execute(direct,container,dict(data,operation="publish"),job["folder"])
                require(result==dict(repo=job["receipt"]["repo"],tag=job["receipt"]["tag"]),
                        "PUBLISH_UNKNOWN",ERRORS["PUBLISH_UNKNOWN"])
                return result
            app,version,online = p["app"],p["version"],p["online"]
            require(isinstance(app,str) and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,99}",app) and app!="menu"
                    and type(online) is bool and isinstance(version,str) and VERSION.fullmatch(version),
                    "BAD_INPUT","请选择应用和有效版本。")
            require(not version.endswith("-dev"),"DEV_VERSION",ERRORS["DEV_VERSION"])
            self.pending.pop(owner,None)
            data = dict(operation="prepare",app=app,version=version,online=online,account=account["id"],
                        ticket=secrets.token_hex(16),checkout=profile["checkout"],
                        tools=[*identity_files.FILES,identity_files.PUBLISH_TOOL],
                        pins=list(identity_files.TOOLSETS.values()),helper=identity_files.PUBLISH_SHA)
            if not direct and not container:
                from boardduet.developer_identity import fingerprint
                data["expected"] = fingerprint(self.server.developer_identity.signing_key())
            result = execute(direct,container,data) if not container or online else {"base":None,"previous":""}
            base = result["base"]
            repo = base["repo"] if online else None
            if online:
                require(repo == account["login"]+"/escreen-"+app, "WRONG_ACCOUNT",ERRORS["WRONG_ACCOUNT"])
            if container:
                prior = base64.b64decode(result["previous"],validate=True)
                require(len(prior)<=2<<20 and (publish_host.sha(prior) if prior else "")==
                        (base["previous"] if base else ""),"PUBLISH_STALE",ERRORS["PUBLISH_STALE"])
                result = container.package(profile["checkout"],app,self.server.developer_identity,
                                           publication=dict(version=version,repo=repo,previous=prior))
            receipt = check_receipt(result["receipt"],app,version,repo,data.get("expected"))
            answer = dict(receipt,folder=result["folder"])
            if online:
                self.pending[owner] = dict(data,base=base,receipt=receipt,folder=result["folder"],until=time.monotonic()+900)
                answer.update(ticket=data["ticket"],create=base["repository_id"] is None)
            return answer
        finally:
            dev.build.release()
