"""Version selections belong to the actual build account. Only activate validated assets."""
import json
from pathlib import PurePosixPath
import re
import secrets
import threading

from boardduet import connectivity, dev_container, dev_releases as releases, dev_sources, dev_volume, firmware
from boardduet.core import ROOT, Fault, atomic_json, require
from boardduet.dev_sdk import Target

LOCK=threading.Lock()
STALE="工程、版本或开发电脑已变化，请重新查询。"
COMMON={"op","board","scope","mode","connection"}


def read(path):
    if not path.exists():
        return {}
    try:
        require(not path.is_symlink() and path.stat().st_size<=4*1024**2,"BAD_LIBRARY",STALE)
        data=json.loads(path.read_bytes())
        require(isinstance(data,dict),"BAD_LIBRARY",STALE)
        return data
    except (ValueError,OSError):
        raise Fault("BAD_LIBRARY","无法读取安装记录，请检查工作台数据目录。") from None


def path_check(path):
    require(not re.search(r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]",path),
            "BAD_PATH","开发目录的完整路径不能包含中文，请选择英文目录。")


def sdk_spec(catalog,kind,mirror):
    spec=dict(catalog[kind])
    if mirror:
        if kind=="sdk":
            spec["url"]=mirror+"/releases/download/"+spec["url"].split("/releases/download/")[1]
        else:
            spec["repository"]=mirror+".git"
    return spec


class Library:
    def __init__(self,dev,p):
        self.dev=dev
        self.scope=p.get("scope")
        require(self.scope in ("full","app") and p.get("mode") in ("remote","local")
                and isinstance(p.get("connection",""),str),"BAD_INPUT",STALE)
        self.target=Target(dev,p["mode"],p.get("connection",""),False)
        self.container=self.target.container
        self.full=self.scope=="full"
        self.kind="full" if self.full else "sdk"
        self.kinds=["project",self.kind]+(["image"] if self.container else [])
        self.path=dev.asset_dir/("library-"+dev_sources.identity(self.target.endpoint)[:32]+".json")
        self.data=read(self.path)
        self.rows=releases.load(dev.asset_dir)
        for kind in self.kinds:
            self.records(kind)

    def records(self,kind):
        name=kind+"-"+self.scope if kind=="project" else kind
        return self.data.setdefault("packages",{}).setdefault(name,{})

    def stamp(self):
        original=self.container.data if self.container else None
        return dev_sources.identity([self.rows,self.data,original,self.scope,self.target.endpoint,self.target.tag])

    def save(self):
        self.path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        atomic_json(self.path,self.data)

    def active(self,kind,key):
        c=self.container
        if kind=="image":
            return bool(c and c.data.get("image")==self.records(kind)[key].get("image"))
        if kind=="sdk" and c:
            return c.data.get("volume")==self.records(kind)[key].get("volume")
        mode=self.target.mode
        profiles=[self.dev.data.get("full",{}).get(mode)] if self.full else [
            self.dev.data.get(mode),self.dev.data.get("candidate")]
        for profile in profiles:
            if not profile or not all(profile.get(k)==v for k,v in self.target.endpoint.items()):
                continue
            if profile.get("releases",{}).get(kind)==key:
                return True
            if kind=="project" and profile.get("checkout") and profile["checkout"]==self.records(kind)[key].get("checkout"):
                return True
        return False

    def inventory(self):
        # A settings file or a cached tarball is not an installed Docker object.
        # An engine error must not be interpreted as an empty data disk.
        if not self.container:
            return set(),set()
        def ids(args):
            return set(self.container.execute(args).stdout.decode("utf8").splitlines())
        return ids(["image","ls","--all","--quiet","--no-trunc"]),ids(["volume","ls","--quiet"])

    def list(self,refresh):
        self.rows,source=releases.discover(self.dev.asset_dir,refresh)
        self.target.check()
        result=releases.options(self.rows)
        images,volumes=self.inventory()
        for kind in self.kinds:
            choices=result["items"][kind]
            for key,record in self.records(kind).items():
                item=next((r for r in choices if r["id"]==key),None)
                if not item:
                    item=dict(record["item"],withdrawn=True)
                    choices.append(item)
                volume=record.get("volume") or record.get("checkout",{}).get("volume")
                missing=bool(self.container and ((kind=="image" and record["image"] not in images)
                             or (volume and volume not in volumes)))
                item.update(installed=not missing and not record.get("partial"),active=not missing and self.active(kind,key),
                            missing=missing,
                            keepFiles=kind in ("project","full") or (kind=="image" and not record.get("owned")))
                if record.get("partial"):
                    item["partial"]=True
        external=[]
        if self.container:
            original=self.container.data
            if original.get("image") in images and not any(
                    r.get("image")==original["image"] for r in self.records("image").values()):
                ref=original.get("reference") or ""
                version=ref.split("@")[0].rsplit(":",1)[-1]
                external.append("开发镜像 "+version if version else "本机开发镜像")
            if not self.full and original.get("volume") in volumes and not any(
                    r.get("volume")==original["volume"] for r in self.records("sdk").values()):
                external.append("原有应用 SDK 卷")
        return dict(result,stamp=self.stamp(),source=source,kinds=self.kinds,external=external,
                    selected=self.data.get("selected",{}).get(self.scope,{}))

    def request(self,p):
        op=p["op"]
        if op=="releaseList":
            require(set(p)<=COMMON|{"refresh"},"BAD_INPUT",STALE)
            require(LOCK.acquire(blocking=False),"BUSY","已有版本任务，请稍后重新查询。")
            try:
                return self.list("auto" if p.get("refresh")=="auto" else p.get("refresh") is True)
            finally:
                LOCK.release()
        require(p.get("confirm") is True,"CONFIRM_REQUIRED","请先确认要操作的版本。")
        require(p.get("stamp")==self.stamp(),"SOURCE_CHANGED",STALE)
        allowed=COMMON|{"stamp","confirm"}
        if op=="releaseRemove":
            kind,key=p.get("kind"),p.get("key")
            require(set(p)<=allowed|{"kind","key"} and kind in self.kinds and isinstance(key,str)
                    and key in self.records(kind),"BAD_INPUT",STALE)
            operation=lambda report:self.remove(kind,key)
        else:
            require(op=="releaseApply" and set(p)<=allowed|{"picks","mirrors","parent","acceptWarning"},"BAD_INPUT",STALE)
            picks=p.get("picks")
            catalog,mirrors=releases.choose(self.rows,picks,self.kinds,p.get("mirrors",{}))
            require(releases.compatible(self.rows,picks) or p.get("acceptWarning") is True,
                    "COMPATIBILITY","该组合没有匹配的兼容记录，请核对提示后确认。")
            parent=""
            if not self.container:
                previous=self.records("project").get(picks["project"])
                parent=previous.get("parent") if previous else None
                parent=parent or str(firmware.directory_path(p.get("parent",""),remote=bool(self.target.direct)))
                path_check(parent)
            operation=lambda report:self.install(picks,catalog,mirrors,parent,report)

        def perform(report):
            require(self.dev.build.acquire(blocking=False),"BUILD_BUSY","请等编译任务完成。")
            try:
                with LOCK:
                    self.target.check()
                    require(Library(self.dev,p).stamp()==p["stamp"],"SOURCE_CHANGED",STALE)
                    return operation(report)
            finally:
                self.dev.build.release()
        sequence=(["image"] if self.container else [])+(
            ["sdk","project"] if self.container and not self.full else ["project","sdk"])
        network = None
        if op == "releaseApply":
            probes = {"host": connectivity.github_latency}
            if self.container or self.target.direct:
                probes["environment"] = self.environment_latency
            network = connectivity.NetworkLatency(probes, timeout=8)
        return self.dev.assets.submit(op,perform,network=network,context=dict(scope=self.scope,endpoint=self.target.endpoint,
                                                            components=sequence if op=="releaseApply" else []))

    def environment_latency(self):
        """Probe from the approved download environment, not the previously active SDK."""
        try:
            self.target.check()
            if self.container and not self.full:
                # Same image and networking as the Git worker, no project or SDK mounts.
                image = self.container.data["image"]
                if not re.fullmatch(r"sha256:[0-9a-f]{64}",image):
                    return dict(status="unavailable")
                source = (ROOT/"boardduet/connectivity.py").read_text("utf8")
                result = self.container.execute(["run","--rm","--pull=never",*dev_container.SANDBOX,
                    image,"python3","-I","-B","-c",source], timeout=7)
                sample = json.loads(result.stdout)
            else:
                sample = self.target.call("connectivity.py",{},7)
            self.target.check()
            if isinstance(sample,dict):
                status, ms = sample.get("status"), sample.get("ms")
                if status=="ok" and type(ms) is int and 0<ms<=connectivity.TIMEOUT*1000:
                    return dict(status="ok",ms=ms)
                if status in ("timeout","dns","certificate","tls","closed","offline","limit","denied","http"):
                    return dict(status=status)
        except (Fault, ValueError, OSError, KeyError, TypeError):
            pass
        return dict(status="unavailable")

    def remember(self,kind,key,**fields):
        item=next(row for row in releases.options(self.rows)["items"][kind] if row["id"]==key)
        self.records(kind)[key]=dict(item=item,**fields)
        self.save()

    def remove(self,kind,key):
        require(not self.active(kind,key),"IN_USE","当前版本正在使用，请先切换到其他版本。")
        record=self.records(kind)[key]
        c=self.container
        kept=True
        if kind=="sdk" and not c and record.get("locations"):
            targets=[]
            for location in record["locations"]:
                args=dict(scope="app",parent=location["parent"],spec=dict(sha256=key),
                          installedInode=location["installedInode"])
                probe=self.target.sdk("probe",args)
                require(probe["inode"]==location["inode"],"SDK_CHANGED",STALE)
                args.update(inode=probe["inode"],current=probe["current"])
                self.target.sdk("checkRemoval",args)
                targets.append(args)
            for args in targets:
                self.target.sdk("remove",args,120)
                record["locations"]=[r for r in record["locations"] if r["parent"]!=args["parent"]]
                self.save()
            kept=False
        elif c and kind=="sdk":
            volume=record["volume"]
            self.check_volume(volume)
            require(not c.execute(["ps","-aq","--filter","volume="+volume]).stdout.strip(),
                    "IN_USE","仍有容器使用此 SDK。请在 Docker Desktop 核对，不会移除容器。")
            c.execute(["volume","rm",volume])
            kept=False
        elif c and kind=="image" and record.get("owned"):
            ref=record["reference"]
            require(ref.endswith("@sha256:"+key) and re.fullmatch(r"ghcr\.io/[a-z0-9._/-]+:[0-9.]+@sha256:[a-f0-9]{64}",ref),
                    "BAD_LIBRARY",STALE)
            require(not c.execute(["ps","-aq","--filter","ancestor="+record["image"]]).stdout.strip(),
                    "IN_USE","仍有容器引用此镜像，请先核对。工作台不会强行删除。")
            c.execute(["image","rm","--no-prune",ref.split(":")[0]+"@sha256:"+key])
            kept=False
        # Project and firmware trees are editable user data, not disposable packages.
        if kept:
            self.data.setdefault("retained",{})[self.scope+":"+kind+":"+key]=record
        del self.records(kind)[key]
        self.save()
        return dict(kept=kept)

    def check_volume(self,volume):
        require(re.fullmatch("bd-rk3506-[a-f0-9]{24}",volume),"BAD_LIBRARY",STALE)
        v=json.loads(self.container.execute(["volume","inspect",volume,"--format","{{json .}}"]).stdout)
        require(v.get("Name")==volume and v.get("Driver")=="local" and not v.get("Options")
                and (v.get("Labels") or {}).get("io.boardduet.sdk")==volume,"BAD_LIBRARY","SDK 卷来源不符，请检查数据盘。")

    def windows(self,picks,catalog,mirrors,report):
        c=self.container
        original=c.data
        _,volumes=self.inventory()
        key=picks["image"]
        row=next(r for r in self.rows if releases.coordinates(r)["image"]==key)
        c.select_catalog(catalog)
        c.layer_sizes=row.get("layers",{})
        report("checkImage")
        previous=self.records("image").get(key,{})
        if mirrors.get("image"):
            c.reference=mirrors["image"]+":"+catalog["image"].split("@")[0].rsplit(":",1)[1]+"@sha256:"+key
        elif previous:
            c.reference=previous["reference"]
        cached=not c.execute(["image","inspect","--format","{{.Id}}",c.reference],check=False).returncode
        updated=c._image(False,report)
        self.remember("image",key,reference=c.reference,image=updated["image"],
                      owned=not cached or previous.get("owned",False) and c.reference==previous["reference"])
        report("imageReady")
        updated.update(reference=catalog["image"],catalog=catalog)
        if original.get("image")!=updated["image"]:
            if dev_volume.idle_home(c):
                dev_volume.firmware_config(c)
                updated["firmwareSuffix"]=secrets.token_hex(6)
        if not self.full:
            report("checkSdk")
            spec=sdk_spec(catalog,"sdk",mirrors.get("sdk"))
            c.spec=spec
            slot=self.records("sdk").get(picks["sdk"])
            if slot and slot["volume"] in volumes:
                report("testSdk")
                volume=slot["volume"]
                self.check_volume(volume)
                c.execute(["run","--rm","--pull=never",*dev_container.ISOLATED,"--mount",
                           "type=volume,src="+volume+",dst=/work/sdk,readonly,volume-nocopy",
                           updated["image"],"sh","-ec",dev_container.SDK_CHECK],timeout=60)
            else:
                volume=c._import_sdk(updated["image"],report)
                self.remember("sdk",picks["sdk"],volume=volume)
            updated.update(releaseManaged=True,volume=volume,sdk=spec["sha256"])
            report("sdkReady")
        elif original.get("sdk") and original.get("volume") in volumes:
            # Switching firmware environments must not silently upgrade the application compiler.
            if original.get("catalog"):
                updated["catalog"]=dict(catalog,sdk=original["catalog"]["sdk"])
            if c.status()["sdk"] or original.get("volume"):
                volume=original["volume"]
                require(re.fullmatch("bd-rk3506-[a-f0-9]{24}",volume),"BAD_LIBRARY",STALE)
                c.execute(["volume","inspect",volume])
                c.execute(["run","--rm","--pull=never",*dev_container.ISOLATED,"--mount",
                           "type=volume,src="+volume+",dst=/work/sdk,readonly,volume-nocopy",
                           updated["image"],"sh","-ec",dev_container.SDK_CHECK],timeout=60)
        if (original.get("image"),original.get("volume"))!=(updated["image"],updated.get("volume")):
            updated["editorSuffix"]=secrets.token_hex(6)
            updated["previousEnvironment"]={k:v for k,v in original.items() if not k.startswith("previous")}
        c.data=updated
        c.select_catalog(updated["catalog"])
        return original

    def project_volume(self,picks,sources,prior,report):
        c=self.container
        report("project")
        if prior:
            checkout=prior["checkout"]
            row=dev_volume.run(c,dict(op="inspect",folder=checkout["volume"]))
            require(row.get("checkout")==checkout,"PROJECT_CHANGED",STALE)
        else:
            row=dev_volume.run(c,dict(op="clone",sources=sources,report=report))
            self.host_result(row)
            checkout=row["checkout"]
            self.remember("project",picks["project"],checkout=checkout,partial=not row["modules"])
        if not row["modules"]:
            report("modules")
            row=dev_volume.run(c,dict(op="modules",checkout=checkout,sources=sources,report=report))
            self.host_result(row)
            require(row.get("modules"),"MODULE_FAILED","子模块不完整，未切换工程。")
        return checkout

    @staticmethod
    def host_result(row):
        if row.get("error"):
            from boardduet.development import ERRORS
            code=row["error"]
            raise Fault(code,ERRORS.get(code,"工程未能准备完成，请检查网络与目录。"))

    def install(self,picks,catalog,mirrors,parent,report):
        c=self.container
        if c:
            require(dev_volume.FIRMWARE_LOCK.acquire(blocking=False),"BUSY","正在打开固件工作区。")
            try:
                with dev_container.LOCK:
                    original=self.windows(picks,catalog,mirrors,report)
            finally:
                dev_volume.FIRMWARE_LOCK.release()
        target=self.target
        key=picks["project"]
        sources=dict(dev_sources.project(catalog),revision=key)
        if mirrors.get("project"):
            sources["repository"]=mirrors["project"]+".git"
        retained=self.data.setdefault("retained",{})
        prior=self.records("project").get(key) or retained.get(self.scope+":project:"+key)
        if c and not self.full:
            checkout=self.project_volume(picks,sources,prior,report)
            self.remember("project",key,checkout=checkout)
            report("projectReady")
        else:
            if c:
                target.cid,target.name=dev_volume.ensure_firmware(c)
                parent=dev_volume.FIRMWARE_ROOT
            if prior:
                parent=prior["parent"]
            root=target.call("dev_host.py",dict(op="releaseRoot",key=self.scope+"-"+key,parent=parent))
            require(not prior or root["inode"]==prior["inode"],"PROJECT_CHANGED",STALE)
            payload=dict(scope=self.scope,parent=root["root"])
            probe=target.sdk("probe",payload)
            spec=sdk_spec(catalog,self.kind,mirrors.get(self.kind))
            payload.update(current=probe["current"],inode=probe["inode"],spec=spec)
            base=target.sdk("init",payload)["root"]
            if prior:
                inspected=target.call("dev_host.py",dict(op="inspect",folder=prior["checkout"]["root"]))
                require(inspected.get("checkout")==prior["checkout"],"PROJECT_CHANGED",STALE)
            checkout=target.project(base,catalog,report,sources)
            require(not prior or checkout==prior["checkout"],"PROJECT_CHANGED",STALE)
            self.remember("project",key,checkout=checkout,parent=parent,inode=root["inode"])
            report("projectReady")
            result=self.dev.sdk.install_files(target,payload,report,target.check)
            report("sdkReady")
            if self.full:
                self.remember(self.kind,picks[self.kind],parent=root["root"])
            else:
                locations=self.records("sdk").get(picks["sdk"],{}).get("locations",[])
                locations=[r for r in locations if r["parent"]!=root["root"]]
                locations.append(dict(parent=root["root"],inode=root["inode"],installedInode=result["current"]["inode"]))
                self.remember("sdk",picks["sdk"],locations=locations)
        target.check()
        if c:
            with dev_container.LOCK:
                require(dev_container.installed_assets(read(c.store))==original,"SOURCE_CHANGED",STALE)
                atomic_json(c.store,c.data)
        profile=dict(target.endpoint,id=secrets.token_hex(16),releases=picks,checkout=checkout,
                     releaseVersions={k:self.records(k)[v]["item"]["version"] for k,v in picks.items()})
        if self.full:
            profile.update(result,parent=root["root"])
            records=dict(self.dev.data.get("full",{}))
            records[target.mode]=profile
            self.dev.save(full=records,fullMode=target.mode,scope="full",onboarding="configured")
        else:
            self.dev.save(candidate=profile,checked_id=None)
        self.data.setdefault("selected",{})[self.scope]=picks
        for kind,value in picks.items():
            retained.pop(self.scope+":"+kind+":"+value,None)
        self.save()
        return dict(profile=profile,compatible=releases.compatible(self.rows,picks))
