"""Windows local development: one persistent Linux volume per trusted checkout."""
import json
import os
import re
import secrets
import threading

from boardduet.core import ROOT, require
from boardduet.dev_container import ISOLATED, SANDBOX

ROOT_DIR = "/work/escreen"
LABEL = "io.boardduet.escreen"
VOLUME = re.compile(r"bd-escreen-[0-9a-f]{24}")
EDITOR_LOCK = threading.Lock()


def volumes(container):
    result = container.execute(["volume","ls","--filter","label="+LABEL,"--format","{{.Name}}"])
    return sorted(name for name in result.stdout.decode().splitlines() if VOLUME.fullmatch(name))


def mount(container, name, writable=False):
    require(isinstance(name, str) and VOLUME.fullmatch(name), "BAD_PATH", "请选择开发环境中的工程。")
    # A missing volume must never silently turn into a new empty project.
    info = container.execute(["volume","inspect",name,"--format","{{json .}}"],check=False)
    row = json.loads(info.stdout) if not info.returncode else {}
    require(row.get("Driver")=="local" and not row.get("Options") and row.get("Name")==name
            and (row.get("Labels") or {}).get(LABEL)==name, "PROJECT_CHANGED",
            "未找到原工程卷。请核对 Docker 数据盘和已选环境，不会重新创建。")
    return ["--mount",f"type=volume,src={name},dst={ROOT_DIR},volume-nocopy"+("" if writable else ",readonly")]


def _run(container, name, task, report=None):
    download = task["op"] in ("volume-clone","volume-modules")
    flags = SANDBOX if download else ISOLATED
    args = ["run","--rm","-i",*flags,*mount(container,name,True),
            "-e","GIT_TERMINAL_PROMPT=0","-e","GIT_ALLOW_PROTOCOL=https",
            "-e","GIT_CONFIG_COUNT=1","-e","GIT_CONFIG_KEY_0=core.hooksPath",
            "-e","GIT_CONFIG_VALUE_0=/dev/null",container.data["image"],
            "python3","-I","-B","-c",(ROOT/"boardduet/dev_host.py").read_text("utf8")]
    if report:
        task=dict(task,stream=True)
    proc = container.execute(args,input=json.dumps(task).encode(),timeout=1250 if download else 40,stream=report)
    result = json.loads(proc.stdout)
    if "checkout" in result:
        result["checkout"]["volume"] = name
        # The Linux device number may change when the VM restarts.
        result["checkout"].pop("device")
    return result


def run(container, data):
    require(container.status()["image"], "ENV_MISSING", "请先准备开发镜像。")
    op = data["op"]
    if op == "clone":
        name = "bd-escreen-"+secrets.token_hex(12)
        container.execute(["volume","create","--label",LABEL+"="+name,name])
        try:
            # Only fix ownership on the newly created empty volume.
            container.execute(["run","--rm",*ISOLATED,*mount(container,name,True),
                               "--user=0","--cap-add=CHOWN",container.data["image"],
                               "chown","10001:10001",ROOT_DIR])
            result = _run(container,name,dict(op="volume-clone",sources=data["sources"]),data.get("report"))
            if "error" not in result:
                return result
        except Exception:
            container.execute(["volume","rm",name],check=False)
            raise
        container.execute(["volume","rm",name],check=False)
        return result
    if op == "inspect":
        return _run(container,data["folder"],dict(op="inspect",folder=ROOT_DIR))
    if op == "modules":
        checkout = data["checkout"]
        return _run(container,checkout["volume"],dict(op="volume-modules",sources=data["sources"],
                                                      inode=checkout["inode"]),data.get("report"))
    if op == "contribution":
        checkout = data["checkout"]
        name = editor_container(container, checkout)
        task = dict(data, container=True, checkout=dict(root=ROOT_DIR,inode=checkout["inode"]))
        proc = container.execute(["exec","-i",name,"python3","-I","-B","-c",
                                  (ROOT/"boardduet/contribute.py").read_text("utf8")],
                                 input=json.dumps(task).encode(), timeout=360)
        return json.loads(proc.stdout)
    raise ValueError("Unsupported Docker project operation")


def editor_container(container, checkout):
    """Start an editor only on explicit request. No host mounts, keys, USB or Docker socket."""
    volume = checkout["volume"]
    token = volume.removeprefix("bd-escreen-")
    suffix = container.data.get("editorSuffix", "")
    require(not suffix or re.fullmatch("[0-9a-f]{12}",suffix), "PROJECT_CHANGED", "请核对编辑器环境。")
    name = "bd-editor-"+token+("-"+suffix if suffix else "")
    image = container.data["image"]
    home = "bd-editor-home-"+token
    with EDITOR_LOCK:
        source = mount(container,volume,True)
        expected = {ROOT_DIR:(volume,True),"/home/builder":(home,True)}
        if container.status()["sdk"]:
            sdk = container.data["volume"]
            source.extend(["--mount",f"type=volume,src={sdk},dst=/work/sdk,readonly"])
            expected["/work/sdk"] = (sdk,False)
        prior = container.execute(["container","inspect",name,"--format","{{json .}}"],check=False)
        if not prior.returncode:
            row = json.loads(prior.stdout)
            mounts = {m["Destination"]:(m.get("Name"),m["RW"]) for m in row["Mounts"]}
            require((row["Config"].get("Labels") or {}).get(LABEL)==volume and row["Image"]==image
                    and mounts==expected and not row["HostConfig"]["Privileged"]
                    and all(m["Type"]=="volume" for m in row["Mounts"]),
                    "PROJECT_CHANGED","编辑容器与当前环境不一致，请保存工作后在 Docker Desktop 中核对。")
            if not row["State"]["Running"]:
                container.execute(["start",name])
        else:
            container.execute(["run","-d","--name",name,"--label",LABEL+"="+volume,
                               "--cap-drop=ALL","--security-opt=no-new-privileges",*source,
                               "--mount",f"type=volume,src={home},dst=/home/builder",
                               image,"sleep","infinity"])
    return name


# The full SDK is a normal Linux home, not an application checkout. Compose
# owns its single persistent volume; opening it never runs a source update.
FIRMWARE_PROJECT = "boardduet-firmware"
FIRMWARE_ROOT = "/home/builder/rk3506"
FIRMWARE_LOCK = threading.Lock()


def firmware_mount(container):
    """Inspect an existing named home without creating a workspace or mounting Windows files."""
    name = FIRMWARE_PROJECT+"_home"
    reply = container.execute(["volume","inspect",name,"--format","{{json .}}"],check=False)
    row = {} if reply.returncode else json.loads(reply.stdout)
    labels = row.get("Labels") or {}
    require(row.get("Name")==name and row.get("Driver")=="local" and not row.get("Options")
            and labels.get("com.docker.compose.project")==FIRMWARE_PROJECT
            and labels.get("com.docker.compose.volume")=="home",
            "PROJECT_CHANGED","未找到原来的完整 SDK 数据卷，请核对 Docker 数据盘。")
    return ["--mount",f"type=volume,src={name},dst=/home/builder,readonly,volume-nocopy"]


def idle_home(container):
    name = FIRMWARE_PROJECT+"_home"
    names = container.execute(["volume","ls","--quiet","--filter","name=^"+name+"$"]).stdout.decode().splitlines()
    if name not in names:
        require(not container.data.get("firmwareSuffix"),"PROJECT_CHANGED","未找到固件工作区，未切换镜像。")
        return False
    firmware_mount(container)
    require(not container.execute(["ps","--quiet","--filter","volume="+name]).stdout.strip(),
            "BUSY","请保存工作，在 Docker Desktop 停止占用固件家目录的容器后再更新，不要删除数据卷。")
    return True


def firmware_config(container):
    # Parse the pinned upstream Compose file as JSON, not an arbitrary YAML
    # document. Reject hooks, includes, host binds and privilege changes before up.
    from boardduet.dev_sources import unique
    try:
        config = json.loads(container.resource("firmware"), object_pairs_hook=unique)
        service = config["services"]["ubuntu"]
        valid = (set(config) == {"name", "services", "volumes"} and config["name"] == FIRMWARE_PROJECT
                 and set(config["services"]) == {"ubuntu"} and config["volumes"] == {"home": {}}
                 and set(service) == {"platform", "image", "pull_policy", "working_dir", "init", "command",
                                      "cap_drop", "security_opt", "volumes"}
                 and service["platform"] == "linux/amd64" and service["init"] is True
                 and re.fullmatch(r"\$\{BOARDDUET_IMAGE:\?[A-Za-z0-9 ._-]+\}", service["image"])
                 and service["pull_policy"] == "never" and service["working_dir"] == FIRMWARE_ROOT
                 and service["command"] == ["sleep", "infinity"] and service["cap_drop"] == ["ALL"]
                 and service["security_opt"] == ["no-new-privileges:true"]
                 and service["volumes"] == ["home:/home/builder"])
    except (ValueError, KeyError, TypeError, RecursionError):
        valid = False
    require(valid, "BAD_FIRMWARE_CONFIG", "固件工作区配置与安全要求不符，未启动容器。请重新查询资源。")
    return json.dumps(config).encode()


def ensure_firmware(container):
    require(FIRMWARE_LOCK.acquire(blocking=False),"BUSY","正在准备固件工作区，请等待当前任务完成。")
    try:
        # An existing installation must be reopenable without a catalog, network
        # or an installed Compose plug-in. Never recreate it on a lookup error.
        suffix = container.data.get("firmwareSuffix") if isinstance(container.data,dict) else None
        require(not suffix or re.fullmatch("[0-9a-f]{12}",suffix),"PROJECT_CHANGED","请核对固件工作区标识。")
        project = FIRMWARE_PROJECT+("-"+suffix if suffix else "")
        cid = container.execute(["ps", "--all", "--no-trunc", "--quiet",
                                 "--filter", "label=com.docker.compose.project="+project,
                                 "--filter", "label=com.docker.compose.service=ubuntu"]).stdout.decode().strip()
        config = None if cid else firmware_config(container)
        image = container.prepare("image")["imageId"]
        if not cid:
            if suffix:
                require(idle_home(container),"PROJECT_CHANGED","原固件工作区不可用。")
                config = json.loads(config)
                config["name"] = project
                config["volumes"]["home"] = dict(external=True,name=FIRMWARE_PROJECT+"_home")
                config = json.dumps(config).encode()
            compose = ["compose", "--project-name", project, "--file", "-"]
            env = dict(os.environ, BOARDDUET_IMAGE=image, COMPOSE_DISABLE_ENV_FILE="1")
            reply = container.execute([*compose,"up","--detach","--no-recreate","--no-build","--pull","never","ubuntu"],
                                      input=config, env=env, check=False, timeout=2400)
            require(not reply.returncode,"FIRMWARE_WORKSPACE",
                    "无法启动 Ubuntu 工作区。请检查 Docker Desktop、Linux 引擎、网络和数据盘空间，再重试。")
            cid = container.execute([*compose,"ps","--quiet","ubuntu"],input=config,env=env).stdout.decode().strip()
        require(re.fullmatch("[a-f0-9]{64}",cid),"DOCKER_FAILED","未找到唯一的固件工作区。")
        row = json.loads(container.execute(["container","inspect","--format","{{json .}}",cid]).stdout)
        require(row.get("Image")==image, "IMAGE_CHANGED",
                "固件工作区仍在使用其他镜像。请保存工作并停止编译，仅移除原固件容器后重新打开。请保留家目录卷。")
        labels = row["Config"].get("Labels") or {}
        mounts = row["Mounts"]
        require(labels.get("com.docker.compose.project")==project and
                labels.get("com.docker.compose.service")=="ubuntu" and
                row["Config"]["User"]=="builder" and not row["HostConfig"]["Privileged"] and
                len(mounts)==1 and mounts[0]["Type"]=="volume" and mounts[0].get("RW") and
                mounts[0]["Destination"]=="/home/builder" and mounts[0]["Name"]==FIRMWARE_PROJECT+"_home",
                "PROJECT_CHANGED","固件工作区与预期不符，请在 Docker Desktop 中核对，不要删除原数据卷。")
        if not row["State"]["Running"]:
            if suffix:
                require(idle_home(container),"PROJECT_CHANGED","原固件工作区不可用。")
            container.execute(["start", cid])
        container.execute(["exec",cid,"sh","-ec",'test "$PWD" = "$HOME/rk3506" && test -w .'])
        return cid, row.get("Name", cid).lstrip("/")
    finally:
        FIRMWARE_LOCK.release()


def open_firmware(container, code):
    from boardduet import editor
    cid, name = ensure_firmware(container)
    if code and editor.extension_installed(code,"remote-containers"):
        editor.open_project(code,dict(container=name,checkout=dict(root=FIRMWARE_ROOT)))
        return dict(editor=True)
    editor.launch([*container.cmd,"exec","-it",cid,"bash","-i"],terminal=True)
    return dict(editor=False)
