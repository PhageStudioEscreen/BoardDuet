"""Owner-only project inspection. Never accept Git commands, remote URLs or paths from the page."""
import hashlib
import json
from pathlib import PurePosixPath
import re
import sys
from urllib.parse import quote
import xml.etree.ElementTree as ET

from boardduet import contribute, dev_releases, dev_sources, dev_volume
from boardduet.core import Fault, require
from boardduet.dev_sdk import Target


def official_head(branch):
    # Query the public ref from the workstation. The local branch, commit, files
    # and GitHub authentication are never sent to the upstream service.
    url = "https://api.github.com/repos/"+contribute.UPSTREAM+"/git/ref/heads/"+quote(branch,safe="/")
    try:
        row = json.loads(dev_sources.fetch(url),object_pairs_hook=dev_sources.unique)
        obj = row["object"]
        if row["ref"]=="refs/heads/"+branch and obj["type"]=="commit" and re.fullmatch("[0-9a-f]{40}",obj["sha"]):
            return obj["sha"]
    except (ValueError, KeyError, TypeError, Fault, RecursionError):
        pass
    return None


def release_pins(spec):
    """Read the approved SDK snapshot, not the individual repositories' moving branches."""
    url = "https://raw.githubusercontent.com/PhageStudioEscreen/sdk/"+spec["revision"]+"/"
    files = [dev_sources.fetch(url+name) for name in ("prepare.py","default.xml","sdk.lock.json")]
    digest = hashlib.sha256(b"".join(hashlib.sha256(data).digest() for data in files)).hexdigest()
    require(digest==spec["sha256"],"SDK_INTEGRITY","无法核对新 SDK 的清单。")
    projects = ET.fromstring(files[1]).findall("project")
    pins = {item.attrib["path"]:item.attrib["revision"] for item in projects}
    require(len(projects)==len(pins)==spec["projects"] and
            all(re.fullmatch("[a-f0-9]{40}",rev) for rev in pins.values()),
            "SDK_VERIFY","无法核对新 SDK 的工程版本。")
    return pins


def compare_release(dev, current, row):
    spec = dev_sources.load(dev.asset_dir).get("full")
    if not spec or "projects" not in row or current["key"]=="full-"+spec["revision"]:
        return
    try:
        pins = release_pins(spec)
    except (Fault, KeyError, ValueError, ET.ParseError):
        row["comparisonUnavailable"] = True
        return
    installed = {item["path"]:item["pinned"] for item in row["projects"]}
    row["target"] = spec["revision"][:12]
    row["changes"] = [dict(path=path, old=installed.get(path), new=pins.get(path))
                      for path in sorted(installed.keys() | pins.keys()) if installed.get(path)!=pins.get(path)]


def versions(dev, p):
    require(set(p) <= {"board","op","refresh","mode"} and p.get("mode") in ("local","remote"),
            "BAD_INPUT","请重新选择开发电脑。")
    refresh = p.get("refresh") is True
    catalog, source = dev_sources.load(dev.asset_dir), "cache"
    if refresh:
        try:
            catalog, source = dev_sources.query(dev.asset_dir,refresh=True)
        except Fault:
            source = "offline"
    result = dict(source=source,branch=catalog.get("branch",contribute.BASE))
    if catalog:
        result["sdk"] = dict(version=dev_sources.sdk_version(catalog["sdk"]),digest=catalog["sdk"]["sha256"])
        if "full" in catalog:
            spec = catalog["full"]
            published=next((r for r in dev_releases.load(dev.asset_dir)
                            if r["catalog"]["full"]["revision"]==spec["revision"]),None)
            result["full"] = dict(version=published["fullVersion"] if published else spec["revision"][:12],
                                  digest=spec["revision"],projects=spec["projects"])
    if p["mode"]=="local" and sys.platform=="win32":
        try:
            result["docker"] = dev.container().maintenance(catalog if source=="online" else None)
        except Fault as exc:
            result["dockerError"] = str(exc)
    return result


def repository(dev, p):
    require(set(p) <= {"board","op","id","mode","scope","connection","refresh","inventory"}
            and p.get("scope") in ("app","full") and p.get("mode") in ("local","remote")
            and isinstance(p.get("id"),str) and isinstance(p.get("connection",""),str),
            "BAD_INPUT","请选择已配置的工程。")
    mode, tag = p["mode"], p.get("connection","")
    full, inventory = p["scope"]=="full", p.get("inventory") is True
    require(full or not inventory,"BAD_INPUT","只有完整 SDK 包含系统仓库。")
    profile = (dev.data.get("full",{}).get(mode) if full else
               dev.data.get(mode) if dev.data.get("active")==mode else None)
    require(profile and profile["id"]==p["id"],"PROJECT_CHANGED","工程已切换，请重新打开工程与更新。")
    # Do not start the editor or firmware workspace merely to read a status.
    target = Target(dev,mode,tag,False)
    require(all(profile.get(k)==v for k,v in target.endpoint.items()),
            "SOURCE_CHANGED","开发电脑或账户已变化，请先恢复原连接。")
    if target.container:
        require(target.container.status()["image"],"ENV_MISSING","请先准备开发镜像。")
        target.read_mount = (dev_volume.firmware_mount(target.container) if full else
                             dev_volume.mount(target.container,profile["checkout"]["volume"]))
    sdk = None
    if full:
        facts = target.sdk("probe",dict(scope="full",parent=profile["parent"]))
        require(facts["current"]==profile["current"] and facts["root"]==profile["root"],
                "SDK_CHANGED","完整 SDK 已变化，请先重新核对工作区。")
        sdk = facts["current"]
        checkout = dict(root=str(PurePosixPath(profile["root"])/"escreen"))
    else:
        checkout = profile["checkout"]
        if not target.container:
            parent = str(PurePosixPath(checkout["root"]).parent)
            try:
                sdk = target.sdk("probe",dict(scope="app",parent=parent))["current"]
            except Fault as exc:
                if exc.code not in ("SDK_EXTERNAL","SDK_CHANGED","SDK_IO"):
                    raise
                sdk = dict(external=True) if exc.code=="SDK_EXTERNAL" else dict(unknown=True)
    branch = dev_sources.load(dev.asset_dir).get("branch",contribute.BASE)
    official = official_head(branch) if p.get("refresh") is True and not inventory else None
    row = target.call("repo_host.py",dict(checkout=checkout,official=official,
                                          inventory=sdk if inventory else None),120 if inventory else 45)
    target.check()
    require(profile == (dev.data.get("full",{}).get(mode) if full else dev.data.get(dev.data.get("active"))),
            "PROJECT_CHANGED","工程已切换，请重新检查。")
    if inventory and p.get("refresh") is True:
        compare_release(dev,sdk,row)
    return dict(row,sdk=sdk,base=branch)
