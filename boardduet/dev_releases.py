"""Public GitHub developer releases. Client choices never supply URLs to a shell."""
from datetime import datetime
import json
import re
import threading
import time

from boardduet import dev_sources as sources, github_api
from boardduet.core import Fault, atomic_json, require

API = "https://api.github.com/repos/PhageStudioEscreen/"
LOCK = threading.Lock()
VERSION = sources.VERSION
MARKER = "<!-- boardduet-development-v1\n"
KINDS = ("project", "sdk", "full", "image")
INVALID = "开发版本清单不完整或校验失败，请重新查询。"


def github(repo):
    # Only the local owner request can use the in-memory GitHub query client.
    rows = []
    for page in range(1, 11):
        batch = json.loads(sources.fetch(API+repo+"/releases?per_page=50&page="+str(page),limit=4*1024*1024))
        require(isinstance(batch,list),"BAD_SOURCES",INVALID)
        rows.extend(r for r in batch if isinstance(r,dict) and not r.get("draft") and r.get("published_at"))
        if len(batch)<50:
            break
    return rows


def published(row):
    date = row["published_at"]
    require(isinstance(date,str) and datetime.fromisoformat(date.replace("Z","+00:00")).tzinfo,
            "BAD_SOURCES", INVALID)
    return date


def parse(row):
    tag = row["tag_name"]
    match = re.fullmatch("development-v("+VERSION+")",tag)
    require(match,"BAD_SOURCES",INVALID)
    body = row.get("body") or ""
    require(body.count(MARKER)==1 and "\n-->" in body,"BAD_SOURCES",INVALID)
    data = json.loads(body.split(MARKER)[1].split("\n-->",1)[0], object_pairs_hook=sources.unique)
    catalog = sources.validate(data["catalog"])
    require("full" in catalog and re.fullmatch("[a-f0-9]{40}",data["project"]) and
            re.fullmatch(VERSION,data["version"]) and re.fullmatch(VERSION,data["fullVersion"]),
            "BAD_SOURCES",INVALID)
    layers=data.get("layers",{})
    require(isinstance(layers,dict) and len(layers)<=128 and all(
        re.fullmatch("[0-9a-f]{12}",k) and type(n) is int and 0<n<128*1024**3 for k,n in layers.items()),
        "BAD_SOURCES",INVALID)
    return dict(catalog=catalog,layers=layers,project=data["project"],version=data["version"],
                fullVersion=data["fullVersion"],date=published(row))


def channel(rows):
    result = []
    for row in rows:
        if not str(row.get("tag_name","")).startswith("development-v"):
            continue
        try:
            result.append(parse(row))
        except (KeyError,ValueError,TypeError,AttributeError,Fault):
            continue
    require(result,"BAD_SOURCES",INVALID)
    return sorted(result,key=lambda r:r["date"],reverse=True)


def coordinates(row):
    c = row["catalog"]
    return dict(project=row["project"],sdk=c["sdk"]["sha256"],full=c["full"]["revision"],
                image=c["image"].split("@sha256:")[1])


def options(rows):
    items={k:{} for k in KINDS}
    pairs=[]
    for row in rows:
        c=row["catalog"]
        ids=coordinates(row)
        versions=dict(project=row["version"],sdk=sources.sdk_version(c["sdk"]),
                      full=row["fullVersion"],image=c["image"].split("@")[0].split(":")[-1])
        pairs.append(ids)
        for kind,key in ids.items():
            items[kind].setdefault(key,dict(id=key,version=versions[kind],date=row.get(kind+"Date",row["date"])))
    return dict(items={k:list(v.values()) for k,v in items.items()},pairs=pairs)


def load(folder):
    path=folder/"releases.json"
    try:
        if path.is_symlink() or path.stat().st_size>4*1024*1024:
            return []
        data=json.loads(path.read_bytes())
        rows=data["rows"]
        if data["checksum"]!=sources.identity(rows) or not rows:
            return []
        for row in rows:
            sources.validate(row["catalog"])
            if not (re.fullmatch("[a-f0-9]{40}",row["project"]) and re.fullmatch(VERSION,row["version"])
                    and re.fullmatch(VERSION,row["fullVersion"])):
                return []
        options(rows)
        return rows
    except (ValueError,KeyError,TypeError,Fault,OSError,RecursionError):
        return []


def discover(folder, refresh=False):
    with LOCK:
        cached=load(folder)
        if cached and not refresh:
            return cached, "cache"
        if cached and refresh=="auto":
            try:
                if 0<=time.time()-(folder/"releases.json").stat().st_mtime<300:
                    return cached,"cache"
            except OSError:
                pass
        try:
            sdk=github("sdk")
            rows=channel(sdk)
            docker=github("docker")
            escreen=github("escreen")
            # Only display actual publication times and versions tied to a published digest.
            for row in rows:
                c=row["catalog"]
                release=next((r for r in sdk if r.get("tag_name")=="toolchain-v"+sources.sdk_version(c["sdk"])
                              and any(a.get("digest")=="sha256:"+c["sdk"]["sha256"] and a.get("size")==c["sdk"]["size"]
                                      and a.get("browser_download_url")==c["sdk"]["url"] for a in r["assets"])),None)
                image=next((r for r in docker if c["image"] in (r.get("body") or "") and
                            "v"+c["image"].split("@")[0].split(":")[-1]==r["tag_name"]),None)
                if not release or not image:
                    continue
                row["sdkDate"]=published(release)
                row["imageDate"]=published(image)
                project=next((r for r in escreen if r["tag_name"]=="v"+row["version"]
                              and r.get("target_commitish")==row["project"]),None)
                if project:
                    row["projectDate"]=published(project)
            rows=[r for r in rows if r.get("imageDate")]
            require(rows,"SOURCES_MISSING","未找到完整的 GitHub 发布组合，请稍后重新查询。")
            folder.mkdir(parents=True, exist_ok=True,mode=0o700)
            atomic_json(folder/"releases.json",dict(rows=rows,checksum=sources.identity(rows)))
            latest=rows[0]["catalog"]
            atomic_json(folder/"catalog.json",dict(catalog=latest,checksum=sources.identity(latest)))
            return rows,"online"
        except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError,Fault) as exc:
            github_api.note(exc)
            if cached:
                return cached,"offline"
            if isinstance(exc,Fault):
                raise
            raise Fault("BAD_SOURCES",INVALID) from None


def mirror(value, kind):
    if value=="":
        return ""
    match = isinstance(value,str) and re.fullmatch(
        r"(?:(?:https://github\.com/|ghcr\.io/))?([a-zA-Z0-9][a-zA-Z0-9-]{0,38})/([a-zA-Z0-9][a-zA-Z0-9._-]{0,99})/?",value.strip())
    require(match and ".." not in value and (kind=="image" or "ghcr.io/" not in value),"BAD_SOURCE",
            "请输入公开的 GitHub 仓库地址，例如 https://github.com/组织/仓库，不要包含账号密码、参数或分支。")
    repo="/".join(match.groups()).removesuffix(".git")
    return "ghcr.io/"+repo.lower() if kind=="image" else "https://github.com/"+repo


def choose(rows, picks, kinds, mirrors):
    require(isinstance(picks,dict) and set(picks)==set(kinds) and isinstance(mirrors,dict) and
            not set(mirrors)-set(kinds),"BAD_INPUT","请依次选择各项版本。")
    chosen={}
    for kind in kinds:
        found=next((row for row in rows if coordinates(row)[kind]==picks[kind]),None)
        require(found,"SOURCE_CHANGED","版本信息已变化，请重新选择。")
        chosen[kind]=found
    c=dict(chosen["project"]["catalog"])
    for kind,source in chosen.items():
        if kind in ("sdk","full"):
            c[kind]=source["catalog"][kind]
        if kind=="image":
            for k in ("image","firmware","dockerfile"):
                c[k]=source["catalog"][k]
    mirrors={kind:mirror(value,kind) for kind,value in mirrors.items() if value!=""}
    return sources.validate(c),mirrors


def compatible(rows, picks):
    return any(all(coordinates(row)[kind]==key for kind,key in picks.items()) for row in rows)
