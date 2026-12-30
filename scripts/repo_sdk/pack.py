#!/usr/bin/env python3
"""Create a clean, relocatable Repo seed from pinned objects, never from working files."""
import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import shutil
import subprocess
import xml.etree.ElementTree as ET

if __package__:
    from . import prepare
else:
    import prepare


def git(directory, *args, stdin=None):
    return subprocess.run(["git", "--no-replace-objects", "--git-dir="+str(directory), *args],
                          input=stdin, stdout=subprocess.PIPE, check=True).stdout


def snapshot(src, dst, revisions):
    """Keep exactly the commit and recursive tree closure for each pinned revision."""
    ids = set(revisions)
    for rev in revisions:
        ids.add(git(src, "rev-parse", rev+"^{tree}").strip().decode())
        for entry in git(src, "ls-tree", "-rtz", rev).split(b"\0"):
            if entry:
                _, kind, oid = entry.partition(b"\t")[0].split()
                if kind != b"commit":  # a gitlink is not a local object
                    ids.add(oid.decode())
    dst.mkdir(parents=True)
    git(dst, "init", "-q", "--bare", "--template=")
    git(src, "pack-objects", "--threads=2", "--quiet", str(dst/"objects/pack/pack"),
        stdin="".join(oid+"\n" for oid in sorted(ids)).encode())
    (dst/"shallow").write_text("".join(oid+"\n" for oid in sorted(revisions)))
    for rev in revisions:
        git(dst, "update-ref", "refs/seed/"+rev, rev)
    git(dst, "fsck", "--connectivity-only", "--no-dangling", *revisions)


def meta(src, target, gitdir, remote, branch):
    rev = git(src, "rev-parse", "HEAD").decode().strip()
    snapshot(src, gitdir, [rev])
    return checkout_meta(target, gitdir, remote, branch, rev)


def checkout_meta(target, gitdir, remote, branch, rev):
    git(gitdir, "config", "core.bare", "false")
    git(gitdir, "config", "remote.origin.url", prepare.ORG+"/"+remote+".git")
    git(gitdir, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    git(gitdir, "config", "branch."+branch+".remote", "origin")
    git(gitdir, "config", "branch."+branch+".merge", "refs/heads/"+branch)
    git(gitdir, "update-ref", "refs/heads/"+branch, rev)
    git(gitdir, "update-ref", "refs/remotes/origin/"+branch, rev)
    git(gitdir, "symbolic-ref", "HEAD", "refs/heads/"+branch)
    target.mkdir(exist_ok=True)
    git(gitdir, "--work-tree="+str(target), "read-tree", "--reset", "-u", rev)
    # No reflogs, user identity or local paths from the build machine.
    shutil.rmtree(gitdir/"logs", ignore_errors=True)
    git(gitdir, "--work-tree="+str(target), "read-tree", "--reset", rev)
    return rev


def manifest_snapshot(base, content):
    """Repo expects a local manifest Git project even for sync -l.

    Store only the reviewed XML, not a checkout's unrelated files or Git identity.
    """
    gitdir = base/"manifests.git"
    git(gitdir, "init", "-q", "--bare", "--template=")
    blob = git(gitdir, "hash-object", "-w", "--stdin", stdin=content).strip()
    tree = git(gitdir, "mktree", stdin=b"100644 blob "+blob+b"\tdefault.xml\n").strip()
    identity = b"SDK Seed <seed@example.invalid> 0 +0000\n"
    commit = (b"tree "+tree+b"\nauthor "+identity+b"committer "+identity+
              b"\nLocal Repo manifest snapshot\n")
    rev = git(gitdir, "hash-object", "-w", "-t", "commit", "--stdin", stdin=commit).decode().strip()
    return checkout_meta(base/"manifests", gitdir, "sdk", "main", rev)


def seed(root, work, dist):
    source = root/".repo"
    base = work/".repo"
    repo = meta(source/"repo/.git", base/"repo", base/"repo/.git", "repo", "master")
    xml = source/"manifest.xml"
    if not xml.resolve().is_relative_to(source):
        raise ValueError("Active manifest is outside .repo")
    tree = ET.parse(xml)
    content = prepare.published_xml(tree.getroot())
    if (root/"default.xml").exists():
        if (root/"default.xml").read_bytes() != content or git(root/".git","show","HEAD:default.xml") != content:
            raise ValueError("Active manifest does not match the committed SDK default.xml")
    else:
        # Initial import from a standalone Repo working tree. Only accept a
        # committed manifest, never unpublished edits from the build machine.
        path = xml.resolve().relative_to(source/"manifests")
        if git(source/"manifests.git","show","HEAD:"+str(path)) != xml.read_bytes():
            raise ValueError("Active manifest differs from its committed file")
    (dist/"default.xml").write_bytes(content)
    manifest = manifest_snapshot(base, content)
    fixed, online = prepare.split(tree.getroot())
    for project in list(tree.getroot().findall("project")):
        if project.get("path") in online:
            tree.getroot().remove(project)
    tree.write(base/"offline.xml", encoding="utf-8", xml_declaration=True)
    (base/"manifest.xml").symlink_to("offline.xml")
    groups = defaultdict(list)
    for path, (name, rev) in fixed.items():
        groups[name].append((path, rev))
    for number, (name, entries) in enumerate(sorted(groups.items()), 1):
        print(f"[{number}/{len(groups)}] {name}", flush=True)
        source_objects = source/"projects"/(entries[0][0]+".git")
        objects = base/"project-objects"/(name+".git")
        snapshot(source_objects, objects, {rev for _, rev in entries})
        for path, rev in entries:
            prepare.project_dir(base, path, objects, rev)
    return dict(version=2, repo=repo, seed_manifest=manifest,
                seed_xml=prepare.hash_file(dist/"default.xml"), offline=len(fixed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--keep-seed", action="store_true")
    args = parser.parse_args()
    root, output = args.sdk.resolve(strict=True), args.output.resolve()
    if output.is_relative_to(root):
        parser.error("Output must be outside the source SDK")
    output.mkdir(parents=True, exist_ok=False)
    work = output/"seed"
    dist = output/"repository"
    dist.mkdir()
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    lock = seed(root, work, dist)
    archive = output/"assets"
    archive.mkdir()
    prefix = "rk3506-offline-"+lock["seed_manifest"][:12]+".tar.gz."
    # Prefer one Release asset. Split only if we approach GitHub's 2 GiB limit.
    with subprocess.Popen(["tar","--sort=name","--mtime=@0","--owner=0","--group=0","--numeric-owner",
                           "-C",work,"-cf","-",".repo"], stdout=subprocess.PIPE) as tar, \
            subprocess.Popen(["gzip","-n","-1"],stdin=tar.stdout,stdout=subprocess.PIPE) as gz:
        tar.stdout.close()
        subprocess.run(["split","-b","2047M","-d","-a","3","-",archive/prefix],stdin=gz.stdout,check=True)
        gz.stdout.close()
        if gz.wait() or tar.wait():
            raise RuntimeError("archive pipeline failed")
    if not (archive/(prefix+"001")).exists():
        (archive/(prefix+"000")).rename(archive/prefix.rstrip("."))
    lock["parts"] = [dict(name=p.name, size=p.stat().st_size, sha256=prepare.hash_file(p))
                     for p in sorted(archive.iterdir())]
    lock["tag"] = "sdk-"+lock["seed_manifest"][:12]
    (dist/"sdk.lock.json").write_text(json.dumps(lock,indent=2,sort_keys=True)+"\n")
    (archive/"SHA256SUMS").write_text("".join(row["sha256"]+"  "+row["name"]+"\n" for row in lock["parts"]))
    for name in ("prepare.py","README.md","gitignore.in"):
        shutil.copyfile(Path(__file__).with_name(name),dist/(".gitignore" if name == "gitignore.in" else name))
    if not args.keep_seed:
        shutil.rmtree(work)
    print(json.dumps(lock,indent=2))


if __name__ == "__main__":
    main()
