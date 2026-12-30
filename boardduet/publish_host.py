"""Standalone release transport on the development computer. No credential transport."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

BASE = Path.home()/".local/share/boardduet/releases"
MARKER = "EScreen application releases for "
MAX_INDEX = 2 << 20


class Stop(Exception):
    pass


def check(value, code="PUBLISH_FAILED"):
    if not value:
        raise Stop(code)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def gh(*args, body=None, missing=False, cwd=None):
    binary = shutil.which("gh", path=str(Path.home()/".local/bin")+os.pathsep+os.defpath)
    check(binary, "GH_MISSING")
    env = dict(HOME=str(Path.home()), PATH=os.defpath, GH_HOST="github.com",
               GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", LC_ALL="C.UTF-8")
    for name in ("http_proxy","https_proxy","no_proxy","HTTP_PROXY","HTTPS_PROXY","NO_PROXY"):
        if name in os.environ:
            env[name] = os.environ[name]
    result = subprocess.run([binary,*args], cwd=cwd or Path.home(), env=env, timeout=240,
                            input=json.dumps(body).encode() if body is not None else b"", capture_output=True)
    if result.returncode:
        if missing and b"HTTP 404" in result.stderr:
            return None
        if b"HTTP 401" in result.stderr or b"gh auth login" in result.stderr:
            raise Stop("GH_LOGIN")
        raise Stop("PUBLISH_FAILED")
    return result.stdout


def api(path, *, method="GET", body=None, missing=False):
    args = ["api", "--hostname", "github.com", path, "--method", method]
    if body is not None:
        args.extend(["--input", "-"])
    response = gh(*args, body=body, missing=missing)
    return None if response is None else json.loads(response)


def inspect(p):
    user = api("user")
    login = user["login"]
    check(str(user["id"]) == str(p["account"]) and re.fullmatch("[A-Za-z0-9-]{1,39}", login), "WRONG_ACCOUNT")
    app = p["app"]
    check(len(app) <= 92, "REPO_NAME")
    repo = login+"/escreen-"+app
    path = "repos/"+repo
    info = api(path, missing=True)
    previous = latest = None
    if info is not None:
        check(info["full_name"] == repo and info["owner"]["id"] == user["id"]
              and not info["private"] and not info["fork"] and info["permissions"]["push"]
              and not info["archived"], "REPO_CONFLICT")
        latest = api(path+"/releases/latest", missing=True)
        if latest is None:
            check(info.get("description") == MARKER+app and not api(path+"/releases?per_page=1"), "REPO_CONFLICT")
        else:
            tag = latest["tag_name"]
            check(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag), "REPO_CONFLICT")
            indexes = [a for a in latest["assets"] if a["name"] == "index.json"]
            check(len(indexes) == 1 and 0 < indexes[0]["size"] <= MAX_INDEX, "REPO_CONFLICT")
            previous = gh("api", "--hostname", "github.com", "-H", "Accept: application/octet-stream",
                          path+"/releases/assets/"+str(int(indexes[0]["id"])))
            check(0 < len(previous) <= MAX_INDEX, "REPO_CONFLICT")
            check(json.loads(previous)["apps"][0]["manifest"]["version"] == tag[1:], "REPO_CONFLICT")
        check(api(path+"/git/ref/tags/v"+p["version"], missing=True) is None, "VERSION_EXISTS")
    return dict(repo=repo, repository_id=info["id"] if info else None, latest_id=latest["id"] if latest else None,
                previous=sha(previous) if previous else ""), previous


def build(p, root, previous, folder):
    """Only the reviewed tools are copied into the separate signing process."""
    with tempfile.TemporaryDirectory(prefix="bd-release-") as tmp:
        work = Path(tmp)
        tools = work/"pgs"
        digest = hashlib.sha256()
        for name in p["tools"]:
            path = root/name
            check(path.resolve() == path and path.is_file() and path.stat().st_size <= 256*1024, "SIGNER_CHANGED")
            data = path.read_bytes()
            if name == "tools/pgs_publish.py":
                check(sha(data) == p["helper"], "SIGNER_CHANGED")
            else:
                digest.update(name.encode()+b"\0"+hashlib.sha256(data).digest())
            (tools/name).parent.mkdir(exist_ok=True, parents=True)
            (tools/name).write_bytes(data)
        check(digest.hexdigest() in p["pins"], "SIGNER_CHANGED")
        stage = work/"stage"
        env = dict(PATH=os.defpath, HOME=tmp, TMPDIR=tmp, LC_ALL="C.UTF-8", PGS_APPS=p["app"],
                   BUILD_DIR=tmp+"/build", PGS_BUILD_SETTINGSD="OFF", PGS_PREINSTALL="OFF",
                   CFLAGS="-ffile-prefix-map="+str(root)+"=.")
        run = subprocess.run(["bash","-ec",'source ./env.sh >/dev/null; pgs install/strip DESTDIR="$1"',
                              "build",str(stage)],cwd=root,env=env,timeout=1800,
                             stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        check(not run.returncode,"BUILD_FAILED")
        # A frozen BoardDuet executable is not a Python interpreter.
        args = ["/usr/bin/python3","-I","-B",str(tools/"tools/pgs_publish.py"),"--root",str(stage),
                "--app",p["app"],"--expect-version",p["version"],"--out",str(folder)]
        if p["online"]:
            args.extend(["--repo",p["base"]["repo"]])
        if previous:
            (work/"previous.json").write_bytes(previous)
            args.extend(["--previous",str(work/"previous.json")])
        env["HOME"] = str(Path.home())
        run = subprocess.run(args,cwd=work,env=env,timeout=180,stdin=subprocess.DEVNULL,capture_output=True)
        if run.returncode:
            for code in ("VERSION_EXISTS","KEY_MISSING","DEV_VERSION","VERSION_CHANGED","WRONG_FEED"):
                if run.stderr.strip().endswith(code.encode()):
                    raise Stop(code)
            raise Stop("PACKAGE_FAILED")
        receipt = json.loads(run.stdout)
        check(not p.get("expected") or receipt["fingerprint"] == p["expected"], "KEY_CHANGED")
        return receipt


def submit(p, folder, stream=None):
    """Make an exact private copy before any remote mutation. Never retry a write."""
    receipt = p["receipt"]
    with tempfile.TemporaryDirectory(prefix="bd-upload-") as tmp:
        stage = Path(tmp)
        for name, expected in sorted(receipt["files"].items()):
            check(re.fullmatch(r"[A-Za-z0-9_][\w.-]{0,245}", name), "ARTIFACT_CHANGED")
            path = folder/name
            if stream is None:
                check(path.resolve() == path and path.is_file() and path.stat().st_size <= 128*1024**2,
                      "ARTIFACT_CHANGED")
                data = path.read_bytes()
            else:
                size = int.from_bytes(stream.read(8),"big")
                check(0 < size <= 128*1024**2, "ARTIFACT_CHANGED")
                data = stream.read(size)
            check(sha(data) == expected, "ARTIFACT_CHANGED")
            (stage/name).write_bytes(data)
        current, _ = inspect(p)
        check(current == p["base"], "PUBLISH_STALE")
        repo, tag = current["repo"], receipt["tag"]
        check(repo == receipt["repo"] and tag == "v"+p["version"], "PUBLISH_STALE")
        path = "repos/"+repo
        try:
            if current["repository_id"] is None:
                created = api("user/repos",method="POST",body=dict(name=repo.split("/")[1],private=False,
                              description=MARKER+p["app"],auto_init=True))
                check(created["full_name"] == repo and not created["private"] and
                      str(created["owner"]["id"]) == str(p["account"]), "PUBLISH_UNKNOWN")
            names = sorted(receipt["files"])
            gh("release","create",tag,"--repo","github.com/"+repo,"--draft","--title",p["app"]+" "+tag,
               "--notes","EScreen · "+p["app"]+" · "+tag+"\n\nSHA-256: "+receipt["fingerprint"],
               *names,cwd=stage)
            drafts = [r for r in api(path+"/releases?per_page=100") if r["tag_name"] == tag and r["draft"]]
            check(len(drafts)==1,"PUBLISH_UNKNOWN")
            draft = drafts[0]
            check(sorted(a["name"] for a in draft["assets"]) == names, "PUBLISH_UNKNOWN")
            for asset in draft["assets"]:
                name = asset["name"]
                check(asset["size"] == (stage/name).stat().st_size,"PUBLISH_UNKNOWN")
                raw = gh("api","--hostname","github.com","-H","Accept: application/octet-stream",
                         path+"/releases/assets/"+str(int(asset["id"])))
                check(sha(raw) == receipt["files"][name], "PUBLISH_UNKNOWN")
            # A concurrent publisher may have advanced Latest during the upload.
            latest = api(path+"/releases/latest", missing=True)
            check((latest["id"] if latest else None) == current["latest_id"], "PUBLISH_UNKNOWN")
            result = api(path+"/releases/"+str(int(draft["id"])),method="PATCH",
                         body=dict(draft=False,make_latest="true"))
            check(not result["draft"] and api(path+"/releases/latest")["id"] == draft["id"],"PUBLISH_UNKNOWN")
        except (Stop, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
            raise Stop("PUBLISH_UNKNOWN") from exc
        return dict(repo=repo,tag=tag)


def run(p, stream=None):
    root = Path(p["checkout"]["root"]).resolve(strict=True)
    st = root.stat()
    check(p["checkout"] == dict(root=str(root), inode=st.st_ino, device=st.st_dev) or
          p.get("container") and root == Path("/work/escreen") and st.st_ino == p["checkout"]["inode"],
          "PROJECT_CHANGED")
    check(re.fullmatch("[a-f0-9]{32}",p["ticket"]) and re.fullmatch("[A-Za-z_][A-Za-z_0-9]{0,99}", p["app"])
          and p["app"] != "menu", "BAD_APP")
    folder = BASE/p["ticket"]
    if p["operation"] == "publish":
        return submit(p,folder,stream)
    base, previous = inspect(p) if p["online"] else (None,None)
    if p.get("container"):
        return dict(base=base, previous=base64.b64encode(previous or b"").decode())
    receipt = build(dict(p,base=base),root,previous,folder)
    return dict(receipt=receipt,base=base,folder=str(folder))


def request(p, stream=None):
    try:
        return run(p,stream)
    except Stop as exc:
        return dict(error=str(exc))
    except (OSError, KeyError, IndexError, ValueError, TypeError, subprocess.SubprocessError):
        return dict(error="PUBLISH_FAILED")


if __name__ == "__main__":
    data = json.loads(sys.stdin.buffer.readline())
    print(json.dumps(request(data,sys.stdin.buffer if data.get("container") else None)))
