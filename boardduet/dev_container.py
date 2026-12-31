"""Windows-local Docker tasks: fixed recipe, verified SDK and no device mounts."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile
import threading

from boardduet import dev_sources, windows_host
from boardduet.core import ROOT, Fault, atomic_json, require
from boardduet.dev_download import digest, obtain, valid_spec

TARGET = "arm-buildroot-linux-gnueabihf"
SDK_CHECK = """
set -eu
cd /work/sdk/buildroot/output/rk3506
test "$(host/bin/arm-buildroot-linux-gnueabihf-gcc -dumpmachine)" = arm-buildroot-linux-gnueabihf
test "$(host/bin/arm-buildroot-linux-gnueabihf-gcc -print-sysroot)" -ef staging
test -d staging/usr/include && test -d staging/usr/lib
host/bin/cmake --version >/dev/null
"""
SANDBOX = ["--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only",
           "--tmpfs", "/tmp:exec,mode=1777"]
ISOLATED = ["--network=none", *SANDBOX]
LOCK = threading.Lock()


def checked_sdk(folder, catalog=None):
    try:
        data = json.loads((folder/"rk3506-sdk.json").read_text("utf8"))
        return data if valid_spec(data) else None
    except FileNotFoundError:
        data = (dev_sources.load(folder) if catalog is None else catalog).get("sdk")
        return data if valid_spec(data) else None
    except (OSError, ValueError, TypeError):
        return None


def installed_assets(record):
    """Keep working assets across catalog updates and upgrades from a bundled recipe."""
    if not isinstance(record, dict) or not isinstance(record.get("image"), str):
        return {}
    if not re.fullmatch("sha256:[a-f0-9]{64}", record["image"]):
        return {}
    if record.get("source") == "pull":
        if not dev_sources.image_reference(record.get("reference")):
            return {}
    elif record.get("source") != "build" or not re.fullmatch(
            "boardduet/escreen-ubuntu:jammy-[a-f0-9]{16}", str(record.get("tag"))):
        return {}
    return record


class Container:
    def __init__(self, state):
        self.folder = state/"dev-assets"
        self.store = self.folder/"installed.json"
        path = windows_host.desktop()
        exe = path.parent/"resources/bin/docker.exe" if path else None
        self.exe = str(exe) if exe and exe.is_file() else shutil.which("docker.exe")
        require(self.exe, "DOCKER_MISSING", "请先安装 Docker Desktop。")
        ctx = windows_host.capture([self.exe, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"])
        endpoint = os.getenv("DOCKER_HOST") or ctx.stdout.decode().strip()
        require(endpoint in ("npipe:////./pipe/dockerDesktopLinuxEngine", "npipe:////./pipe/docker_engine"),
                "DOCKER_CONTEXT", "请在 Docker Desktop 选择本机 Linux 引擎，不能将工程发送到其他主机。")
        self.cmd = [self.exe, "--host", endpoint]
        try:
            data = json.loads(self.store.read_text("utf8"))
            self.data = installed_assets(data)
        except (OSError, ValueError, RecursionError):
            self.data = {}
        self.pinned = None
        if "catalog" in self.data:
            try:
                self.pinned = dev_sources.validate(self.data["catalog"])
            except Fault:
                pass
        self.select_catalog(self.pinned or dev_sources.load(self.folder))

    def select_catalog(self, catalog):
        self.catalog = catalog
        self.reference = catalog.get("image")
        self.spec = catalog.get("sdk") if self.data.get("releaseManaged") else checked_sdk(self.folder, catalog)
        # Bind consent to the selected channel and any local override without
        # exposing a private manifest URL to the browser.
        self.selection = dev_sources.identity([catalog, self.spec]) if catalog or self.spec else ""
        self.tag = ("boardduet/escreen-ubuntu:jammy-"+catalog["dockerfile"]["sha256"][:16]
                    if catalog else None)

    def query_catalog(self, refresh=False):
        try:
            catalog, source = dev_sources.query(self.folder, refresh=refresh)
        except Fault:
            if not self.pinned:
                raise
            catalog, source = self.pinned, "offline"
        self.select_catalog(self.pinned or catalog)
        result = dict(self.status(), catalogSource=source, updateAvailable=self.catalog != catalog)
        if result["sdk"] and source=="online":
            result.update(self.sdk_update(catalog))
        return result

    def image_matches(self, catalog):
        if self.data.get("source")=="pull":
            return self.data["reference"].split("@")[-1] == catalog["image"].split("@")[-1]
        return self.data.get("tag")=="boardduet/escreen-ubuntu:jammy-"+catalog["dockerfile"]["sha256"][:16]

    def sdk_update(self, catalog):
        # Neither a private manifest nor a different Docker image is replaced
        # silently by an SDK-only update.
        if (self.folder/"rk3506-sdk.json").exists():
            return dict(updateNote="正在使用本机专用 SDK，不自动替换。")
        if self.data.get("sdk")==catalog["sdk"]["sha256"]:
            return dict(updateNote="已安装此版本的应用 SDK。")
        if not self.image_matches(catalog):
            return dict(updateNote="新工具链需要不同的开发镜像，保留当前环境。")
        return dict(updateId=dev_sources.identity([self.data,catalog]), newVersion=dev_sources.sdk_version(catalog["sdk"]),
                    newSize=catalog["sdk"]["size"])

    def update_sdk(self, expected, report):
        catalog = dev_sources.load(self.folder)
        require(catalog and expected and self.status()["sdk"] and self.sdk_update(catalog).get("updateId")==expected,
                "SOURCE_CHANGED","开发资源或已安装版本已变化，请重新检查更新。")
        self.select_catalog(catalog)
        require(self.spec == catalog["sdk"], "SOURCE_CHANGED", "检测到本机专用 SDK，请重新检查。")
        return self.prepare("sdk", report=report, update=True)

    def resource(self, key):
        if not self.catalog:
            self.select_catalog(dev_sources.query(self.folder)[0])
        return dev_sources.resource(self.folder, self.catalog, key)

    def execute(self, args, *, timeout=30, check=True, stdout=subprocess.PIPE, stream=None, **options):
        try:
            if stream:
                from boardduet import dev_stream
                return dev_stream.local(self.cmd+args,options["input"],timeout,stream)
            progress=options.pop("archive_progress",None)
            if progress:
                from boardduet import dev_stream
                result=dev_stream.import_archive(self.cmd+args,options["stdin"],timeout,progress)
            else:
                result = subprocess.run(self.cmd+args, stdout=stdout, stderr=subprocess.PIPE, timeout=timeout,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **options)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Fault("DOCKER_TIMEOUT", "Docker 任务超时或引擎断开。请复检后再操作。") from exc
        require(not check or not result.returncode, "DOCKER_FAILED", "Docker 未完成任务，请核对引擎、网络和可用空间。")
        return result

    def status(self):
        image, volume = self.data.get("image",""), self.data.get("volume","")
        installed = bool(re.fullmatch("sha256:[a-f0-9]{64}", image) and not self.execute(
            ["image", "inspect", "--format", "{{.Id}}", image], check=False).returncode)
        # A previously verified volume remains usable even if the remote catalog
        # is unavailable. An explicit local override still requires its own digest.
        saved = self.data.get("sdk")
        custom = not self.data.get("releaseManaged") and (self.folder/"rk3506-sdk.json").exists()
        matches = bool(self.spec and saved == self.spec["sha256"])
        sdk = bool(installed and isinstance(saved, str) and re.fullmatch("[0-9a-f]{64}", saved)
                   and (matches or not custom and not self.data.get("catalog"))
                   and isinstance(volume, str) and re.fullmatch("bd-rk3506-[a-f0-9]{24}", volume)
                   and not self.execute(["volume", "inspect", volume], check=False).returncode)
        size = self.spec["size"] if self.spec and (not sdk or matches) else 0
        online = bool(self.spec and dev_sources.https_url(self.spec.get("url")))
        offline = wrong_size = False
        partial = 0
        if self.spec:
            sha = self.spec["sha256"]
            for archive in (self.folder/(sha+".tar.zst"), self.folder/"rk3506-sdk.tar.zst"):
                if archive.is_file() and not archive.is_symlink():
                    if archive.stat().st_size == size:
                        offline = True
                        break
                    wrong_size = True
            if online and not offline and not sdk:
                # Downloads may finish between the status request and stat().
                part = self.folder/(sha+".part")
                try:
                    if not part.is_symlink() and part.is_file():
                        length = part.stat().st_size
                        if 0 < length < size:
                            partial = length
                except OSError:
                    pass
        return dict(image=installed, sdk=sdk, size=size, offline=offline, sdkPartial=partial,
                    sdkVersion=dev_sources.sdk_version(self.spec) if size else "",
                    catalogId=self.selection,
                    imageSource=self.data.get("source") if installed else ("pull" if self.reference else "missing"),
                    imageId=image if installed else "",
                    imageRef=(self.data.get("reference") if installed else self.reference) or "",
                    sdkSource="cache" if sdk else "manifest" if not size else "offline" if offline
                    else "download" if online else "size" if wrong_size else "missing")

    def _release_image(self, report):
        # A verified local digest works offline even after reinstalling BoardDuet.
        # Never reuse a floating tag or the most recent unrelated image.
        ref = self.reference
        cached = self.execute(["image", "inspect", "--format", "{{.Id}}", ref], check=False)
        if not cached.returncode:
            return cached
        report("pull")
        from boardduet.dev_pull import pull
        result = pull(self,ref,report)
        if not result.returncode:
            return
        message = result.stderr.lower()
        if any(marker in message for marker in (b"unauthorized", b"denied", b"401 ", b"403 ", b"forbidden")):
            raise Fault("IMAGE_ACCESS", "镜像仓库拒绝了下载请求。请检查网络或更换已核对的 GitHub 镜像源。")
        if b"manifest unknown" in message or (b"manifest" in message and b"not found" in message):
            raise Fault("IMAGE_MISSING", "未找到此版本的开发镜像。请检查镜像源或重新查询已发布版本。")
        if b"no space left" in message or b"not enough space" in message:
            raise Fault("IMAGE_SPACE", "Docker 数据盘空间不足。请腾出空间后重试。")
        raise Fault("IMAGE_PULL", "下载开发镜像失败，请检查 Docker 的网络或代理设置后重试。")

    def _image(self, local, report):
        cached = None
        if not local:
            require(self.reference, "BAD_SOURCES", dev_sources.INVALID)
            cached = self._release_image(report)
            ref, source = self.reference, "pull"
        else:
            report("recipe")
            recipe = self.resource("dockerfile")
            report("build")
            ref, source = self.tag, "build"
            result = self.execute(["build", "--platform=linux/amd64", "-t", ref, "-"],
                                  input=recipe, timeout=2400, check=False)
            require(not result.returncode, "IMAGE_BUILD", "镜像制作失败。请检查 Docker Desktop 能否访问 Docker Hub 和 Ubuntu 软件源，再重试。")
        report("testImage")
        inspected = cached or self.execute(["image", "inspect", "--format", "{{.Id}}", ref])
        image = inspected.stdout.decode().strip()
        require(re.fullmatch("sha256:[a-f0-9]{64}", image), "IMAGE_ID", "未能核对镜像标识。")
        self.execute(["run","--rm","--pull=never",*ISOLATED,image,"sh","-ec",
                      '. /etc/os-release; test "$VERSION_ID" = 22.04; test "$(uname -m)" = x86_64; '
                      'test "$(id -u)" = 10001; test "$PWD" = /work/escreen; test -d "$HOME/rk3506"; '
                      'for d in /work/escreen /work/sdk "$HOME/rk3506"; do test -d "$d" && test -z "$(ls -A "$d")" || exit 1; done; '
                      'for x in python2 python3 git make gcc cmake Xvfb x11vnc zstd unbuffer dtc; do command -v "$x"; done'])
        return dict(self.data, tag=self.tag, image=image, source=source,
                    reference=self.reference if source=="pull" else None)

    def maintenance(self, catalog):
        status = self.status()
        current = self.data.get("reference") or ""
        def version(ref):
            return ref.split("@")[0].rsplit(":",1)[-1]
        result = dict(installed=status["image"], image=version(current) if current else "本机制作",
                      sdk=status["sdkVersion"] if status["sdk"] else "", digest=self.data.get("sdk",""),
                      custom=not self.data.get("releaseManaged") and (self.folder/"rk3506-sdk.json").exists())
        if not catalog or not status["image"]:
            return result
        changed = not self.image_matches(catalog)
        result.update(changed=changed, latest=version(catalog["image"]))
        if changed:
            if result["custom"] or (result["digest"] and not status["sdk"]):
                result["note"] = "请先核对专用工具链或缺失的 SDK 卷，不自动替换。"
            else:
                result.update(imagePlan=dev_sources.identity(["image",self.data,catalog]),
                              withSdk=bool(status["sdk"] and result["digest"]!=catalog["sdk"]["sha256"]))
        return result

    def update_image(self, expected, report):
        from boardduet import dev_volume
        catalog = dev_sources.load(self.folder)
        plan = self.maintenance(catalog)
        require(expected and plan.get("imagePlan")==expected, "SOURCE_CHANGED", "开发环境已变化，请重新检查版本。")
        require(dev_volume.FIRMWARE_LOCK.acquire(blocking=False), "BUSY", "正在打开固件工作区，请稍后再试。")
        try:
            self.select_catalog(catalog)
            require(self.spec==catalog["sdk"], "SOURCE_CHANGED","发现专用 SDK，未切换开发环境。")
            return self.prepare("image",update=True,report=report)
        finally:
            dev_volume.FIRMWARE_LOCK.release()

    def _stage_image(self, report):
        from boardduet import dev_volume
        # Keep a stopped firmware container intact; the next launch will use
        # a separate Compose project attached to the same verified home.
        home = dev_volume.idle_home(self)
        if home:
            dev_volume.firmware_config(self)
        updated = self._image(False,report)
        if self.data.get("sdk"):
            if self.data["sdk"] != self.spec["sha256"]:
                updated.update(volume=self._import_sdk(updated["image"],report),sdk=self.spec["sha256"])
            else:
                self.execute(["run","--pull=never","--rm",*ISOLATED,"--mount",
                              "type=volume,src="+self.data["volume"]+",dst=/work/sdk,readonly,volume-nocopy",
                              updated["image"],"sh","-ec",SDK_CHECK],timeout=60)
        require(dev_volume.idle_home(self)==home,"SOURCE_CHANGED","固件工作区已变化，请重新检查。")
        updated["previousEnvironment"] = {k:v for k,v in self.data.items() if not k.startswith("previous")}
        updated["editorSuffix"] = secrets.token_hex(6)
        if home:
            updated["firmwareSuffix"] = updated["editorSuffix"]
        return updated

    def _import_sdk(self, image, report):
        archive = obtain(self.folder, self.spec, report)
        report("import")
        volume = "bd-rk3506-"+secrets.token_hex(12)
        self.execute(["volume","create","--label","io.boardduet.sdk="+volume,volume])
        try:
            with archive.open("rb") as src:
                self.execute(["run","--rm","-i",*ISOLATED,"--user=0","--mount",
                              f"type=volume,src={volume},dst=/work/sdk",image,
                              "sh","-ec","cd /work/sdk; tar --zstd --no-same-owner -xf -;"+SDK_CHECK],
                             stdin=src,archive_progress=report,timeout=600)
        except Exception:
            self.execute(["volume","rm",volume],check=False)
            raise
        return volume

    def prepare(self, action, *, local=False, report=lambda *args: None, update=False):
        require(LOCK.acquire(blocking=False), "BUSY", "已有环境准备任务正在运行，请稍后重新检测。")
        try:
            self.folder.mkdir(mode=0o700, exist_ok=True)
            status = self.status()
            if status[action] and not update:
                return status
            if not self.catalog and (action == "image" or not self.spec):
                report("catalog")
                self.select_catalog(dev_sources.query(self.folder)[0])
            if action == "image":
                updated = self._stage_image(report) if update else self._image(local, report)
            else:
                require(status["image"] and self.spec, "SDK_MISSING", "需要已验证的开发镜像和 RK3506 SDK 清单。")
                volume = self._import_sdk(self.data["image"],report)
                updated = dict(self.data, sdk=self.spec["sha256"], volume=volume)
                if update:
                    updated["previousSdk"] = {k:self.data[k] for k in ("volume","sdk","catalog") if k in self.data}
                    updated["editorSuffix"] = volume[-12:]
            if self.catalog:
                updated["catalog"] = self.catalog
                self.pinned = self.catalog
            if update:
                require(json.loads(self.store.read_text("utf8"))==self.data
                        and dev_sources.load(self.folder)==self.catalog
                        and not (self.folder/"rk3506-sdk.json").exists(), "SOURCE_CHANGED",
                        "安装记录或清单已变化，新 SDK 已保留但未启用。请重新核对。")
            atomic_json(self.store, updated)
            self.data = updated
            return self.status()
        finally:
            LOCK.release()

    def args(self, checkout, *, sdk=False, writable=False):
        from boardduet import dev_volume
        status = self.status()
        require(status["image"] and (not sdk or status["sdk"]), "ENV_MISSING", "请回到开发环境准备镜像和 SDK。")
        args = ["run","--rm","-i",*ISOLATED,*dev_volume.mount(self,checkout.get("volume"),writable)]
        if sdk:
            args.extend(["--mount",f"type=volume,src={self.data['volume']},dst=/work/sdk,readonly"])
        return args

    def doctor(self, checkout):
        result = self.execute([*self.args(checkout,sdk=True), self.data["image"],
                               "python3","-I","-B","tools/escreen","doctor","--device","--json"],check=False)
        try:
            reply = json.loads(result.stdout)
            ok = (result.returncode == 0 and reply["status"] == "ok" and reply["cli"] == "escreen"
                  and reply["result"]["compiler"] == TARGET and reply["result"]["sysroot"] is True)
        except (ValueError, KeyError, TypeError):
            ok = False
        require(ok, "SDK_CHECK", "工程检查失败，请核对工程卷、子模块和应用 SDK。")
        return dict(sdk=True,sim_missing=[],reason="")

    def info(self, checkout, app, changes):
        args = self.args(checkout, writable=bool(changes))
        args.extend([self.data["image"],"python3","-I","-B","tools/escreen","app-info",app])
        if changes:
            args.append("--update")
        reply = self.execute(args+["--json"],input=json.dumps(changes).encode() if changes else b"",check=False)
        try:
            row = json.loads(reply.stdout)
            if row["status"] == "ok" and not reply.returncode:
                return row["result"]
            if row["errors"][0]["code"] == "MANIFEST_CHANGED":
                raise Fault("MANIFEST_CHANGED", "应用信息已变化，请重新读取。")
        except (KeyError, IndexError, ValueError, TypeError):
            pass
        raise Fault("BAD_MANIFEST", "请检查应用清单和所选目录的读写权限。")

    def package(self, checkout, app, identity, *, publication=None):
        from boardduet import identity_files
        from boardduet.developer_identity import fingerprint
        # One short-lived container per package. Anonymous output is removed
        # with the task; a bounded lifetime also covers a lost desktop client.
        args = self.args(checkout, sdk=True)
        started = self.execute([*args,"--detach","--mount","type=volume,dst=/output",
                                "--tmpfs","/sign:rw,nosuid,nodev,noexec,mode=0700,uid=10002,gid=10002",
                                self.data["image"],"sleep","2160"])
        task = started.stdout.decode("ascii").strip()
        require(re.fullmatch("[a-f0-9]{64}",task),"DOCKER_FAILED","无法确认编译任务容器。")
        try:
            if publication is None:
                files = identity_files.verified_tools(self,task)
            else:
                files = identity_files.verified_tools(self,task,publish=True)
                if publication["previous"]:
                    files["previous.json"] = publication["previous"]
            cmd = ('test "$(id -u)" = 10001 && test ! -r /sign && '
                   'source ./env.sh >/dev/null && pgs install/strip DESTDIR=/output/root')
            flags = ["-e","CFLAGS=-ffile-prefix-map=/work/escreen=."] if publication is not None else []
            built = self.execute(["exec",*flags,"-e","BUILD_DIR=/output/build","-e","PGS_BUILD_SETTINGSD=OFF",
                                  "-e","PGS_JOBS=2","-e","PGS_APPS="+app,task,"bash","-ec",cmd],
                                 timeout=1800,check=False)
            require(not built.returncode, "BUILD_FAILED", "ARM 编译失败，请检查工程、SDK 和 Docker 可用内存。")
            # The builder gets no stdin, key, or write access to the signing
            # directory. Only the separate signing process runs as UID 10002.
            signer = ["exec","--user=10002:10002","--workdir=/sign",
                      "-e","HOME=/sign","-e","TMPDIR=/sign"]
            ready = self.execute([*signer,task,"python3","-I","-B","-c",CHECK_STAGE,app],check=False)
            require(not ready.returncode,"BUILD_FAILED","编译进程尚未结束或产物不完整，未交付签名密钥。")
            packages = self.folder.parent/"packages"
            packages.mkdir(mode=0o700,exist_ok=True)
            with tempfile.TemporaryFile(dir=packages) as stream:
                key = identity.signing_key()
                command = [SIGN, "sign", app] if publication is None else [
                    PUBLISH, "publish", app, publication["version"], publication["repo"] or ""]
                reply = self.execute([*signer,"-i",task,"sh","-ec",*command],
                                     input=identity_files.payload(files,key),stdout=stream,timeout=180,check=False)
                require(not reply.returncode,"PACKAGE_FAILED","签名打包失败，请核对应用和开发签名。")
                stream.seek(0)
                if publication is not None:
                    from boardduet.publisher import export_release
                    return export_release(stream,packages,app,fingerprint(key),publication)
                return export_package(stream,packages,app,fingerprint(key))
        finally:
            self.execute(["rm","--force","--volumes",task],check=False)

    @contextlib.contextmanager
    def simulation(self, checkout):
        import socket
        source = (ROOT/"boardduet/sim_session.py").read_text("utf8")
        name = "bd-sim-"+secrets.token_hex(12)
        key = hashlib.sha256(json.dumps(checkout,sort_keys=True).encode()).hexdigest()[:20]
        args = [*self.cmd,*self.args(checkout),"--name",name,"--mount",
                f"type=volume,src=bd-sim-cache-{key},dst=/home/builder",self.data["image"],
                "python3","-I","-B","-u","-c",source]
        conn, peer = socket.socketpair()
        with conn, peer, subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0,
                                          stderr=subprocess.DEVNULL,
                                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as proc:
            def incoming():
                try:
                    while data := peer.recv(65536):
                        view = memoryview(data)
                        while view:
                            written = proc.stdin.write(view)
                            if not written:
                                return
                            view = view[written:]
                except OSError:
                    pass
                finally:
                    with contextlib.suppress(OSError):
                        proc.stdin.close()

            def outgoing():
                try:
                    while data := proc.stdout.read(65536):
                        peer.sendall(data)
                except OSError:
                    pass
                finally:
                    with contextlib.suppress(OSError):
                        peer.shutdown(socket.SHUT_WR)

            workers = [threading.Thread(target=fn,daemon=True) for fn in (incoming,outgoing)]
            for thread in workers:
                thread.start()
            try:
                yield conn
            finally:
                with contextlib.suppress(OSError):
                    conn.shutdown(socket.SHUT_RDWR)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.execute(["rm","-f",name],check=False)
                    if proc.poll() is None:
                        proc.terminate()
                for thread in workers:
                    thread.join(timeout=1)


def export_package(stream, packages, app, expected):
    with tempfile.TemporaryDirectory(dir=packages) as tmp:
        folder = Path(tmp)/"release"
        folder.mkdir()
        result = {}
        try:
            with tarfile.open(fileobj=stream,mode="r|") as archive:
                for item in archive:
                    if not item.isfile() or not re.fullmatch(r"[a-zA-Z0-9_.-]+",item.name):
                        raise ValueError("Invalid output")
                    src = archive.extractfile(item)
                    if item.name == "receipt.json":
                        result = json.load(src)["result"]
                    else:
                        with (folder/item.name).open("xb") as target:
                            shutil.copyfileobj(src,target)
            if (result["app"] == app and result["fingerprint"] == expected and result["installed"] is False and result["trust_changed"] is False
                    and result["version"].endswith("-dev") and (folder/"index.json").is_file()
                    and any(folder.glob("*.pgsapp"))):
                dest = packages/(app+"-"+secrets.token_hex(8))
                folder.rename(dest)
                return dict(folder=str(dest), version=result["version"])
        except (ValueError,TypeError,KeyError,OSError,tarfile.TarError):
            pass
        raise Fault("PACKAGE_FAILED","签名包导出失败，请核对本机产物目录和可用空间。")


# This process runs after the build exec exits. Do not release a key while
# project processes remain alive or a staging path can point outside the tree.
CHECK_STAGE = """
import os, sys
from pathlib import Path
if any(p.isdecimal() and int(p) not in (1,os.getpid()) for p in os.listdir("/proc")):
    sys.exit(1)
root=Path("/output/root/usr/lib/pgs")
if root.resolve()!=root or not (root/"apps"/sys.argv[1]/"info.json").is_file():
    sys.exit(1)
if any(p.is_symlink() or not (p.is_dir() or p.is_file()) for p in root.rglob("*")):
    sys.exit(1)
"""

SIGN = """umask 077
mkdir -p "$HOME/.config/escreen/development"
trap 'rm -f "$HOME/.config/escreen/development/developer-v1.key"' EXIT
tar -xf -
test -s .config/escreen/development/developer-v1.key
mkdir -p "pgs/apps/$1/base"
cp "/output/root/usr/lib/pgs/apps/$1/info.json" "pgs/apps/$1/base/info.json"
python3 -I -B pgs/tools/escreen dev-package "$1" --root /output/root --dev-version --out /sign/release --json >/sign/receipt.json
cd /sign/release
tar -cf - -C /sign receipt.json -C /sign/release -- *
"""

# Same isolated signer as dev-package, but never transforms a -dev manifest.
PUBLISH = """umask 077
mkdir -p "$HOME/.config/escreen/development"
trap 'rm -f "$HOME/.config/escreen/development/developer-v1.key"' EXIT
tar -xf -
set -- --app "$1" --expect-version "$2" --repo "$3"
if [ -z "$6" ]; then set -- "$1" "$2" "$3" "$4"; fi
if [ -f pgs/previous.json ]; then set -- "$@" --previous pgs/previous.json; fi
python3 -I -B pgs/tools/pgs_publish.py --root /output/root --out /sign/release "$@" >/sign/receipt.json
cd /sign/release
tar -cf - -C /sign receipt.json -C /sign/release -- *
"""
