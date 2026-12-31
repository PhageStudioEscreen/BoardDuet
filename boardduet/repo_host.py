"""Read-only checkout inventory. Sent verbatim to the selected Linux account."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

OID = re.compile("[a-f0-9]{40}")
MODULES = {"lvgl": "LVGL", "modules/cherryrb": "CherryRB"}


def git(folder, *args):
    # No index refresh, remote helpers, lazy fetch, user-selected Git directories or prompts.
    env = dict(PATH=os.defpath, HOME=str(Path.home()), LC_ALL="C.UTF-8", GIT_TERMINAL_PROMPT="0",
               GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_NO_REPLACE_OBJECTS="1")
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", *args],
        cwd=folder, env=env, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=20)


def revision(path):
    if not (path/".git").exists() or path.is_symlink():
        return ""
    value = git(path, "rev-parse", "--verify", "HEAD").decode().strip()
    return value if OID.fullmatch(value) else ""


def label(raw, limit=180):
    return "".join(c if c.isprintable() else "�" for c in raw.decode("utf8", "replace"))[:limit]


def changes(root, official):
    if not (root/".git").exists():
        return dict(problem="NOT_GIT")
    fields = {}
    items = []
    total = staged = conflicts = untracked = 0
    modules = {}
    raw = git(root, "status", "--porcelain=v2", "--branch", "-z", "--no-renames",
              "--untracked-files=all", "--ignore-submodules=none")
    for row in raw.split(b"\0"):
        if not row:
            continue
        if row.startswith(b"# "):
            _, key, value = row.split(b" ", 2)
            fields[key] = value
            continue
        total += 1
        if row.startswith(b"? "):
            status, path = "??", row[2:]
            untracked += 1
        else:
            conflict = row.startswith(b"u ")
            record = row.split(b" ", 10 if conflict else 8)
            status, path = record[1].decode("ascii"), record[-1]
            conflicts += int(conflict)
            staged += int(not conflict and status[0] != ".")
            if record[2].startswith(b"S"):
                modules[path] = record[2][2:] != b".."
        if len(items) < 60:
            items.append(dict(path=label(path), code=status))
    head = fields.get(b"branch.oid", b"").decode()
    branch = fields.get(b"branch.head", b"")
    data = dict(head=head if OID.fullmatch(head) else "", branch=label(branch) if branch!=b"(detached)" else "",
                count=total, staged=staged, untracked=untracked, conflicts=conflicts, files=items, modules=[])
    # Local tracking information can be stale. Never call it the latest official version.
    ab = fields.get(b"branch.ab", b"").split()
    if len(ab)==2:
        data.update(ahead=int(ab[0]), behind=abs(int(ab[1])))
    if data["head"] and official and OID.fullmatch(official):
        data["official"] = official
        if head == official:
            data.update(localOnly=0, officialOnly=0)
        else:
            try:
                git(root, "merge-base", head, official)
                counts = git(root, "rev-list", "--left-right", "--count", head+"..."+official)
                left, right = map(int, counts.split())
                diff = git(root, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "--no-renames",
                           "--ignore-submodules=none", "-z", head, official, "--").split(b"\0")
                paths = [path for path in diff if path]
                data.update(localOnly=left, officialOnly=right, differing=len(paths),
                            comparison=[label(path,120) for path in paths[:20]])
            except subprocess.CalledProcessError:
                pass  # New upstream objects may not exist locally. Do not fetch them.
    if data["head"]:
        for line in git(root, "ls-tree", "-z", "HEAD", "--", *MODULES).split(b"\0"):
            if not line.startswith(b"160000 commit "):
                continue
            pin, path = line.split(b"\t", 1)
            name = path.decode()
            try:
                folder = root/name
                actual = revision(folder) if folder.resolve() == folder else ""
            except (OSError, subprocess.CalledProcessError):
                actual = ""
            data["modules"].append(dict(name=MODULES[name], current=actual, pinned=pin.split()[-1].decode(),
                                        dirty=modules.get(path,False)))
    if data["head"] and revision(root) != data["head"]:
        return dict(problem="REPO_CHANGED")
    return data


def projects(base, current):
    sdk = base/".boardduet-sdk"/current["key"]/"sdk"
    if (base/"sdk").resolve(strict=True) != sdk or sdk.stat().st_ino != current["inode"]:
        return dict(error="SDK_CHANGED")
    manifest = sdk/".repo/sdk.xml"
    if manifest.resolve() != manifest or manifest.stat().st_size > 1024*1024:
        return dict(error="SDK_VERIFY")
    entries = ET.fromstring(manifest.read_bytes()).findall("project")
    if not 0 < len(entries) <= 256:
        return dict(error="SDK_VERIFY")
    # Repo creates nested checkouts and linkfiles inside some parent
    # projects. Ignore only the exact, intact generated untracked paths.
    generated = set()
    for entry in entries:
        directory = sdk/(entry.get("path") or entry.get("name",""))
        if sdk not in directory.parents or ".." in directory.parts:
            return dict(error="SDK_VERIFY")
        if (directory/".git").exists() and directory.resolve()==directory:
            generated.add(directory)
        for link in entry.findall("linkfile"):
            dest, src = sdk/link.get("dest",""), directory/link.get("src","")
            if (sdk in dest.parents and sdk in src.parents and ".." not in dest.parts
                    and ".." not in src.parts and dest.is_symlink() and src.exists() and dest.resolve()==src.resolve()):
                generated.add(dest)
    rows = []
    for entry in entries:
        name = entry.get("path") or entry.get("name")
        pin = entry.get("revision", "")
        if not name or not re.fullmatch(r"[A-Za-z0-9./_+-]{1,160}", name) or not OID.fullmatch(pin):
            return dict(error="SDK_VERIFY")
        path = sdk/name
        if path == sdk or sdk not in path.parents or ".." in path.parts or path.resolve() != path:
            return dict(error="SDK_VERIFY")
        row = dict(path=name, pinned=pin)
        try:
            actual = revision(path)
            if actual:
                status = git(path,"status","--porcelain","--no-renames","-z","--untracked-files=normal",
                             "--ignore-submodules=none")
                dirty = any(not line.startswith(b"?? ") or path/os.fsdecode(line[3:]) not in generated
                            for line in status.split(b"\0") if line)
                row.update(current=actual, dirty=dirty)
        except (OSError, subprocess.SubprocessError):
            pass  # One inaccessible project must not make other projects look clean.
        rows.append(row)
    return dict(projects=rows)


def run(p):
    if not shutil.which("git", path=os.defpath):
        return dict(problem="GIT_MISSING")
    checkout = p["checkout"]
    root = Path(checkout["root"])
    try:
        st = root.stat()
        if (root.resolve() != root or st.st_ino != checkout.get("inode",st.st_ino)
                or st.st_dev != checkout.get("device",st.st_dev) or not (root/"tools/escreen").is_file()):
            return dict(error="PROJECT_CHANGED")
        if p.get("inventory"):
            return projects(root.parent,p["inventory"])
        return changes(root,p.get("official"))
    except (OSError, ValueError, subprocess.SubprocessError, ET.ParseError):
        return dict(problem="REPO_READ")


if __name__ == "__main__":
    print(json.dumps(run(json.load(sys.stdin)),ensure_ascii=False))
