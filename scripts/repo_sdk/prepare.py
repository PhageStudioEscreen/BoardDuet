#!/usr/bin/env python3
"""RK3506 SDK bootstrap. Local worktrees are created only by the vendor Repo tool."""
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET

ORG = "https://github.com/PhageStudioEscreen"
SELECTED = {"u-boot":"u-boot", "kernel-6.1":"kernel", "device/rockchip":"device-rockchip", "buildroot":"buildroot"}


def hash_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024), b""):
            h.update(chunk)
    return h.hexdigest()


def split(root):
    fixed, online = {}, {}
    if root.tag != "manifest" or len(root.findall("default")) != 1:
        raise ValueError("Invalid SDK manifest")
    default = root.find("default").get("remote")
    for p in root.findall("project"):
        path, name, rev = p.get("path"), p.get("name"), p.get("revision")
        for v in (path,name):
            if not v or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._/-]*",v) or ".." in PurePosixPath(v).parts or str(PurePosixPath(v)) != v:
                raise ValueError("Invalid SDK project path")
        if path in fixed or path in online or not re.fullmatch("[a-f0-9]{40}",rev or ""):
            raise ValueError("Invalid or duplicate project: "+path)
        remote = p.get("remote",default)
        if remote == "github" and SELECTED.get(path)==name:
            online[path] = (name,rev)
        elif remote == "rk" and path not in SELECTED:
            fixed[path] = (name,rev)
        else:
            raise ValueError("Unexpected remote: "+path)
    if set(online) != set(SELECTED) or not fixed:
        raise ValueError("Incomplete RK3506 manifest")
    return fixed,online


def published_xml(xml):
    """Publish locked commits, not branch names from the offline source."""
    fixed, _ = split(xml)
    for p in xml.findall("project"):
        if p.get("path") in fixed:
            p.attrib.pop("upstream", None)
    ET.indent(xml)
    return ET.tostring(xml, encoding="utf-8", xml_declaration=True) + b"\n"


def release_manifest(root, base, lock):
    """Only the four GitHub revisions can vary independently of a seed."""
    seed = base/"manifests/default.xml"
    if (hash_file(seed) != lock["seed_xml"]
            or git(base/"manifests.git","rev-parse","HEAD") != lock["seed_manifest"]
            or git(base/"repo/.git","rev-parse","HEAD") != lock["repo"]):
        raise ValueError("Different SDK baseline; use a fresh directory")
    reference = ET.parse(seed).getroot()
    fixed, online = split(reference)
    if len(fixed) != lock["offline"]:
        raise ValueError("Unexpected SDK projects")
    for p in list(reference.findall("project")):
        if p.get("path") in online:
            reference.remove(p)
    if ET.tostring(reference) != ET.tostring(ET.parse(base/"offline.xml").getroot()):
        raise ValueError("Offline manifest mismatch")

    full = ET.parse(root/"default.xml").getroot()
    _, wanted = split(full)
    reference = ET.parse(seed).getroot()
    for p in reference.findall("project"):
        if p.get("path") in wanted:
            p.set("revision", wanted[p.get("path")][1])
    if published_xml(reference) != published_xml(full):
        raise ValueError("default.xml does not match the offline SDK; use a matching release")
    return full, fixed, wanted


def activate_manifest(base, full):
    pointer = base/"manifest.xml"
    # Snapshot the selected release. A later git pull must not silently
    # change the manifest used by a direct repo sync -l.
    with tempfile.TemporaryDirectory(dir=base) as stage:
        xml = Path(stage)/"sdk.xml"
        xml.write_bytes(published_xml(full))
        target = base/"sdk.xml"
        if os.path.lexists(target):
            if target.is_symlink() or not target.is_file() or target.read_bytes() != xml.read_bytes():
                raise ValueError("Unexpected SDK manifest; use a fresh directory")
        else:
            os.link(xml, target)
        switch = Path(stage)/"manifest.next"
        switch.symlink_to("sdk.xml")
        switch.replace(pointer)


def project_dir(base, path, objects, rev):
    project = base/"projects"/(path+".git")
    project.mkdir(parents=True)
    for item in ("objects","hooks","info","rr-cache","svn"):
        (objects/item).mkdir(exist_ok=True)
        (project/item).symlink_to(os.path.relpath(objects/item,project))
    (project/"refs/seed").mkdir(parents=True)
    (project/"refs/seed"/rev).write_text(rev+"\n")
    (project/"shallow").write_text(rev+"\n")
    (project/"HEAD").write_text(rev+"\n")
    (project/"config").write_text("[core]\n\trepositoryformatversion = 0\n\tbare = false\n\tfilemode = true\n")


def git(directory, *args):
    return subprocess.check_output(["git", "--git-dir="+str(directory), *args], text=True).strip()


def github_project(base, path, name, rev):
    """Prefetch only a pinned GitHub project. Do not touch an existing checkout."""
    if SELECTED.get(path) != name or not re.fullmatch("[0-9a-f]{40}", rev):
        raise ValueError("Invalid online project")
    objects = base/"project-objects"/(name+".git")
    project = base/"projects"/(path+".git")
    url = ORG+"/"+name+".git"
    if not objects.exists():
        with tempfile.TemporaryDirectory(dir=base, prefix="fetch-") as tmp:
            new = Path(tmp)/"store"
            git(new, "init", "-q", "--bare", "--template=")
            git(new, "fetch", "-q", "--no-tags", "--depth=1", url, rev)
            if git(new, "rev-parse", "FETCH_HEAD") != rev:
                raise ValueError("Unexpected revision: "+path)
            git(new, "update-ref", "refs/seed/"+rev, rev)
            git(new, "fsck", "--connectivity-only", "--no-dangling", rev)
            new.rename(objects)
    if git(objects, "rev-parse", "--verify", rev+"^{commit}") != rev:
        raise ValueError("Cannot verify objects: "+path)
    if not project.exists():
        project_dir(base, path, objects, rev)
        git(project, "config", "remote.github.url", url)
        git(project, "config", "remote.github.fetch", "+refs/heads/*:refs/remotes/github/*")
        git(project, "update-ref", "refs/remotes/github/main", rev)
    if git(project, "config", "--get", "remote.github.url") != url or git(project, "rev-parse", rev+"^{commit}") != rev:
        raise ValueError("Unexpected project metadata: "+path)
    print(name, rev, flush=True)


def check_tree(root, projects, xml, complete):
    for path, (_, rev) in projects.items():
        target = root/path
        if not os.path.lexists(target):
            if complete:
                raise ValueError("Missing project: "+path)
            continue
        if target.resolve() != target or not (target/".git").is_dir():
            raise ValueError("Not a managed checkout: "+path)
        gitdir = root/".repo/projects"/(path+".git")
        if (target/".git/objects").resolve() != (gitdir/"objects").resolve():
            raise ValueError("Different checkout at "+path)
        if git(target/".git","rev-parse","HEAD") != rev:
            raise ValueError("Local HEAD differs from lock: "+path)
    for p in xml.findall("project"):
        for link in p.findall("linkfile"):
            dest = root/link.get("dest")
            src = root/p.get("path")/link.get("src")
            if not os.path.lexists(dest) and not complete:
                continue
            if not dest.is_symlink() or not src.exists() or dest.resolve()!=src.resolve():
                raise ValueError("Unexpected or missing link: "+str(dest))


def fetch_asset(root, lock, part):
    # The public release is fixed to the official origin, even when this
    # script is run from a fork or a downloaded source archive.
    url = ORG+"/sdk/releases/download/"+lock["tag"]+"/"+part["name"]
    cache = root/".downloads"
    cache.mkdir(mode=0o700, exist_ok=True)
    target = cache/part["name"]
    partial = cache/(part["name"]+".part")
    if cache.is_symlink() or any(p.is_symlink() or (p.exists() and (
            not p.is_file() or p.stat().st_nlink != 1)) for p in (target,partial)):
        raise ValueError("Unsafe download path")
    def matches(path):
        return path.exists() and path.stat().st_size == part["size"] and hash_file(path) == part["sha256"]
    if matches(target):
        return target
    if not shutil.which("curl"):
        raise ValueError("Install curl or download the Release and pass --assets DIR")
    if not partial.exists() or partial.stat().st_size < part["size"]:
        subprocess.run(["curl","-q","--fail","--location","--proto","=https","--proto-redir","=https",
                        "--retry","3","--continue-at","-","--output",str(partial),url],check=True)
    if not matches(partial):
        partial.unlink(missing_ok=True)
        raise ValueError("Downloaded SDK does not match sdk.lock.json; retry the download")
    partial.replace(target)
    return target


def extract(root, lock, assets):
    parts = []
    for part in lock["parts"]:
        name = part["name"]
        if not re.fullmatch(r"rk3506-offline-[0-9a-f]{12}\.tar\.gz(?:\.[0-9]{3})?",name):
            raise ValueError("Unexpected archive name")
        target = (assets or root)/name
        if not assets and not target.exists():
            parts.append(fetch_asset(root,lock,part))
            continue
        if target.stat().st_size != part["size"] or hash_file(target) != part["sha256"]:
            raise ValueError("Archive size or digest mismatch: "+str(target))
        parts.append(target)
    if not parts:
        raise ValueError("No SDK archive in lock")
    with tempfile.TemporaryDirectory(dir=root,prefix=".unpack-") as tmp:
        with subprocess.Popen(["tar","--no-same-owner","--no-same-permissions","-xzf","-","-C",tmp],
                              stdin=subprocess.PIPE) as tar:
            with tar.stdin:
                for part in parts:
                    with part.open("rb") as stream:
                        shutil.copyfileobj(stream,tar.stdin,1024*1024)
            if tar.wait():
                raise RuntimeError("SDK extraction failed")
        base = Path(tmp)/".repo"
        if hash_file(base/"manifests/default.xml") != lock["seed_xml"]:
            raise ValueError("Manifest mismatch")
        # The seed's local Repo metadata must not depend on another manifest server.
        git(base/"manifests.git","config","remote.origin.url",ORG+"/sdk.git")
        if os.path.lexists(root/".repo"):
            raise ValueError("SDK directory appeared during extraction")
        base.rename(root/".repo")


def bootstrap(root, lock, assets=None, offline=False, sync=False, verify=False):
    import concurrent.futures
    if lock.get("version") != 2 or not re.fullmatch("sdk-[0-9a-f]{12}",lock.get("tag", "")):
        raise ValueError("Unrecognized SDK lock")
    if not (root/"default.xml").is_file():
        raise ValueError("Missing SDK default.xml; clone the complete SDK repository")
    base = root/".repo"
    if not os.path.lexists(base):
        if verify:
            raise ValueError("No SDK here")
        if offline and assets is None:
            assets = root
        extract(root,lock,assets)
    pointer = base/"manifest.xml"
    if (base.is_symlink() or not (base/"offline.xml").is_file() or not pointer.is_symlink()
            or os.readlink(pointer) not in ("offline.xml","sdk.xml","manifests/default.xml")):
        raise ValueError("Not this bootstrap's .repo; use a fresh directory")
    full, fixed, online = release_manifest(root, base, lock)
    installed = os.readlink(pointer) != "offline.xml"
    if installed and published_xml(ET.parse(pointer).getroot()) != published_xml(full):
        raise ValueError("Active SDK differs from default.xml; use a fresh directory")
    if offline and installed and not verify:
        raise ValueError("Refusing to remove active GitHub projects")
    projects = fixed if offline or (verify and not installed) else {**fixed,**online}
    active = ET.parse(base/"offline.xml").getroot() if len(projects)==len(fixed) else full
    check_tree(root,projects,active,verify)
    if verify:
        print(f"Verified {len(projects)} project revisions and {len(active.findall('.//linkfile'))} links")
        return
    if not offline:
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            tasks = [pool.submit(github_project,base,path,*item) for path,item in online.items()]
            for task in tasks:
                task.result()
        if not installed:
            activate_manifest(base, full)
    if sync:
        interpreter = shutil.which("python2") or shutil.which("python2.7")
        if not interpreter:
            raise RuntimeError("This vendor Repo snapshot needs Python 2.7. Do not change system Python.")
        subprocess.run([interpreter,".repo/repo/repo","sync","-l"],cwd=root,check=True)
        check_tree(root,projects,active,True)
        print(f"Verified {len(projects)} projects and {len(active.findall('.//linkfile'))} links")
    else:
        print(f"Ready for local checkout ({len(projects)} projects): .repo/repo/repo sync -l")


def main():
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets",type=Path,help="Directory with local Release files")
    parser.add_argument("--offline-only",action="store_true",help="No network; only restore fixed projects")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--sync",action="store_true",help="Run vendor Repo locally after preparation")
    mode.add_argument("--verify",action="store_true",help="Check the installed projects and links, no fetch")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    lock = json.loads((root/"sdk.lock.json").read_text("utf8"))
    bootstrap(root, lock, args.assets, args.offline_only, args.sync, args.verify)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, ET.ParseError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"SDK: {exc}") from None
