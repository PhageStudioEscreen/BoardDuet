"""GitHub contribution actions, run on the checkout host. No tokens in the protocol."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading

UPSTREAM = "PhageStudioEscreen/escreen"
BASE = "master"
LOCK = threading.Lock()


class Failed(Exception):
    pass


def invoke(argv, cwd, body=None, missing=False):
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GIT_TERMINAL_PROMPT="0")
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_REPO", "GH_HOST", "GIT_DIR", "GIT_WORK_TREE"):
        env.pop(key, None)
    if "push" in argv and (gh := program("gh")):
        env["PATH"] = str(Path(gh).parent)+os.pathsep+env.get("PATH","")
    result = subprocess.run(argv, cwd=cwd, env=env, input=body or b"", capture_output=True, timeout=100,
                            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    if result.returncode:
        if missing and b"HTTP 404" in result.stderr:
            return None
        if b"gh auth login" in result.stderr or b"HTTP 401" in result.stderr:
            raise Failed("GH_LOGIN")
        raise Failed("GH_FAILED")
    return result.stdout.decode("utf8", "replace").strip()


def github(gh, endpoint, payload=None, missing=False):
    args = [gh, "api", "--hostname", "github.com", endpoint]
    if payload is not None:
        args.extend(["--method", "POST", "--input", "-"])
    text = invoke(args, Path.home(), json.dumps(payload).encode() if payload is not None else None, missing)
    return None if text is None else json.loads(text)


def program(name):
    if sys.platform == "win32":
        sub = "GitHub CLI/gh.exe" if name == "gh" else "Git/cmd/git.exe"
        for base in (Path(os.environ["ProgramFiles"]), Path(os.environ["LOCALAPPDATA"])/"Programs"):
            if (base/sub).is_file():
                return str(base/sub)
    return shutil.which(name)


def run(p):
    checkout = p["checkout"]
    root = Path(checkout["root"]).resolve(strict=True)
    stat = root.stat()
    if p.get("container") and root == Path("/work/escreen"):
        checkout = dict(checkout,device=stat.st_dev)
        os.environ["PATH"] = str(Path.home()/".local/bin")+os.pathsep+os.defpath
    if checkout != dict(root=str(root), device=stat.st_dev, inode=stat.st_ino):
        raise Failed("PROJECT_CHANGED")
    if not (root/".git").exists():
        raise Failed("NOT_GIT")
    git = program("git")
    if not git:
        return dict(stage="git")
    gh = program("gh")
    if not gh:
        return dict(stage="install")

    def local(*args):
        return invoke([git, *args], root)

    try:
        login = github(gh, "user")["login"]
    except Failed as exc:
        if str(exc) == "GH_LOGIN":
            return dict(stage="login")
        raise
    if not re.fullmatch("[a-zA-Z0-9-]{1,39}", login):
        raise Failed("GH_LOGIN")
    fork = login+"/escreen"
    origin = local("remote","get-url","origin").removesuffix(".git")
    if not any(origin.lower() == prefix+repo.lower() for repo in (UPSTREAM, fork)
               for prefix in ("https://github.com/", "git@github.com:", "ssh://git@github.com/")):
        raise Failed("NOT_UPSTREAM")
    result = dict(login=login, fork=fork, upstream=UPSTREAM, base=BASE)

    def approved(action):
        if p.get("action") != action:
            return False
        if p.get("confirm") is not True or p.get("expected") != result:
            raise Failed("STALE_CONTRIBUTION")
        return True

    repo = github(gh, "repos/"+fork, missing=True)
    if repo is None:
        if approved("fork"):
            created = github(gh, "repos/"+UPSTREAM+"/forks", {})
            if created.get("full_name","").lower() != fork.lower():
                raise Failed("GH_FAILED")
            return dict(result, stage="creating")
        return dict(result, stage="fork")
    if repo.get("parent",{}).get("full_name","").lower() != UPSTREAM.lower():
        raise Failed("FORK_CONFLICT")
    if local("status","--porcelain"):
        return dict(result, stage="commit")
    head = local("rev-parse","HEAD")
    if not re.fullmatch("[0-9a-f]{40}", head):
        raise Failed("NOT_GIT")
    branch = local("branch","--show-current")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./-]{0,120}",branch):
        raise Failed("GH_BRANCH")
    base = local("merge-base",head,"refs/remotes/origin/"+BASE)
    if base == head:
        return dict(result, stage="edit")
    files = local("diff","--name-only",base,head).splitlines()
    commits = int(local("rev-list","--count",base+".."+head))
    if not files:
        return dict(result,stage="edit")
    ref = "boardduet/"+branch
    result.update(head=head, branch=ref, files=files[:40], count=len(files), commits=commits)
    remote = github(gh,"repos/"+fork+"/git/ref/heads/"+ref, missing=True)
    if not remote or remote["object"]["sha"] != head:
        if approved("push"):
            # Do not rewrite origin, force-push, auto-commit or store credentials.
            url = "https://github.com/"+fork+".git"
            if local("-c","remote.bd-review.url="+url,"remote","get-url","--push","bd-review") != url:
                raise Failed("GH_URL")
            local("-c","credential.helper=","-c","credential.helper=!gh auth git-credential",
                  "push","--no-follow-tags",url,head+":refs/heads/"+ref)
            return dict(result,stage="pushed")
        return dict(result, stage="push")
    endpoint = "repos/"+UPSTREAM+"/pulls"
    prs = github(gh,endpoint+"?state=open&base="+BASE+"&head="+login+":"+ref)
    if prs:
        return dict(result,stage="done",number=int(prs[0]["number"]))
    if approved("pr"):
        title = p.get("title","").strip()
        body = p.get("body","").strip()
        if not title or not title.isprintable() or len(title)>160 or not body or len(body)>5000:
            raise Failed("GH_CONTENT")
        reply = github(gh,endpoint,dict(title=title,body=body,head=login+":"+ref,base=BASE))
        return dict(result,stage="done",number=int(reply["number"]))
    return dict(result, stage="pr")


def request(p):
    if not LOCK.acquire(blocking=False):
        return dict(error="GH_BUSY")
    try:
        return run(p)
    except Failed as exc:
        return dict(error=str(exc))
    except (OSError, KeyError, ValueError, TypeError, subprocess.TimeoutExpired):
        return dict(error="GH_FAILED")
    finally:
        LOCK.release()


if __name__ == "__main__":
    print(json.dumps(request(json.load(sys.stdin))))
