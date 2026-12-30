"""Fixed development-host operations. Also sent verbatim to Python over SSH."""
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

MODULES = {"lvgl": "lvgl.h", "modules/cherryrb": "chry_ringbuffer.h"}
REQUIRED = ("tools/escreen", "tools/escreen_cli/cli.py", "tools/escreen_cli/development.py",
            "tools/pgs_pack.py", "env.sh", "Makefile", "CMakeLists.txt", "apps/template/base/info.json",
            "apps/template/CMakeLists.txt", "sim/tools/xfocus.c")


def executable(name):
    if sys.platform == "win32":
        relative = {"git": "Git/cmd/git.exe", "gh": "GitHub CLI/gh.exe"}[name]
        for base in (Path(os.environ["ProgramFiles"]), Path(os.environ["LOCALAPPDATA"])/"Programs"):
            if (base/relative).is_file():
                return str(base/relative)
        return shutil.which(name+".exe")
    return shutil.which(name)


def environment():
    home = Path.home()
    return dict(system=sys.platform, cpu=platform.machine(), free=shutil.disk_usage(home).free,
                home=str(home), writable=os.access(home, os.W_OK), python=list(sys.version_info[:3]),
                missing=[tool for tool in ("openssl", "make") if not shutil.which(tool)],
                fullMissing=[tool for tool in ("git", "curl", "tar", "gzip", "python2")
                             if not shutil.which(tool) and not (tool=="python2" and shutil.which("python2.7"))])


def docker_engine():
    exe = shutil.which("docker")
    if not exe:
        return "missing"
    try:
        cmd = [exe, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"]
        target = os.getenv("DOCKER_HOST") or subprocess.check_output(
            cmd, stderr=subprocess.DEVNULL, timeout=5).decode().strip()
        if not target.startswith("unix://"):
            return "context"
        result = subprocess.run([exe, "info", "--format", "{{.OSType}}/{{.Architecture}}"],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=6)
        if result.returncode:
            return "denied" if b"permission denied" in result.stderr.lower() else "offline"
        return "ok" if result.stdout.strip() in (b"linux/x86_64", b"linux/amd64") else "wrong"
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unknown"


def inspect(root):
    root = Path(root).resolve(strict=True)
    stat = root.stat()
    if not (root/"apps").is_dir() or not (root/"tools/escreen").is_file():
        return dict(error="NOT_PROJECT")
    missing = [name for name, header in MODULES.items() if not (root/name/header).is_file()]
    return dict(checkout=dict(root=str(root), device=stat.st_dev, inode=stat.st_ino),
                modules=not missing, missing=missing, writable=os.access(root/"apps", os.W_OK), free=shutil.disk_usage(root).free)


def git(path, *args):
    """Keep Git's own authentication. Never forward stderr/remote URLs to the UI."""
    exe = executable("git")
    if not exe:
        raise FileNotFoundError("Git")
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(name, None)
    if sys.platform != "win32" and not os.environ.get("DISPLAY"):
        env["GCM_INTERACTIVE"] = "never"
    return subprocess.run([exe, "-c", "core.autocrlf=false", *args], cwd=path, stdin=subprocess.DEVNULL,
                          capture_output=True, env=env, timeout=600)


def git_error(result, fallback):
    text = result.stderr.lower()
    for code, phrases in (
        ("REPO_SPACE", (b"no space left", b"not enough space")),
        ("REPO_BRANCH", (b"remote branch", b"couldn't find remote ref")),
        ("REPO_ACCESS", (b"authentication failed", b"could not read username", b"repository not found",
                         b"returned error: 403")),
        ("REPO_NETWORK", (b"could not resolve", b"failed to connect", b"timed out", b"ssl certificate")),
    ):
        if any(phrase in text for phrase in phrases):
            return code
    return fallback


def module_source(root, name, expected):
    config = root/".gitmodules"
    if not config.is_file() or config.is_symlink():
        return False
    def field(key):
        result = git(root, "config", "--file", ".gitmodules", "--get-all", "submodule."+name+"."+key)
        return result.returncode == 0 and result.stdout.decode("utf8", "replace").splitlines()
    return field("path") == [name] and field("url") == [expected]


def clone_into(tree, sources):
    result = git(tree.parent, "clone", "--no-recurse-submodules", "--config", "core.autocrlf=false",
                 "--branch", sources["branch"], "--", sources["repository"], str(tree))
    if result.returncode:
        return dict(error=git_error(result, "CLONE_FAILED"))
    if not all((tree/path).is_file() and not (tree/path).is_symlink() for path in REQUIRED):
        return dict(error="REPO_PARTIAL")
    for name, url in sources["submodules"].items():
        if not module_source(tree, name, url):
            return dict(error="MODULE_SOURCE")
        if not git(tree, "ls-tree", "HEAD", "--", name).stdout.startswith(b"160000 commit "):
            return dict(error="REPO_PARTIAL")
    revision = git(tree, "rev-parse", "HEAD").stdout.decode("ascii").strip()
    if not re.fullmatch("[0-9a-f]{40}", revision):
        return dict(error="REPO_PARTIAL")
    return dict(revision=revision)


def clone(parent, sources):
    if not executable("git"):
        return dict(error="GIT_MISSING")
    root = parent/"escreen"
    if os.path.lexists(root):
        return dict(error="EXISTS")
    # Stage on the destination filesystem. An interrupted, empty or incomplete
    # upstream must not occupy the requested directory on the next attempt.
    with tempfile.TemporaryDirectory(prefix=".boardduet-clone-", dir=parent) as work:
        tree = Path(work)/"escreen"
        result = clone_into(tree, sources)
        if "error" in result:
            return result
        if os.path.lexists(root):
            return dict(error="EXISTS")
        try:
            tree.rename(root)
        except OSError:
            if os.path.lexists(root):
                return dict(error="EXISTS")
            raise
    return dict(inspect(root), **result)


def modules(root, sources):
    missing = inspect(root)["missing"]
    if missing and not executable("git"):
        return dict(error="GIT_MISSING")
    for name in missing:
        path = root/name
        if path.is_symlink() or path.parent.is_symlink() or path.exists() and not path.is_dir():
            return dict(error="MODULE_DIRTY")
        if path.exists() and any(path.iterdir()):
            # Only resume Git's own unfinished, empty checkout. An existing
            # checkout with a missing header may contain deliberate edits.
            marker = path/".git"
            if (not marker.is_file() or marker.is_symlink() or any(item != marker for item in path.iterdir())
                    or not git(path, "rev-parse", "--verify", "HEAD").returncode):
                return dict(error="MODULE_DIRTY")
        url = sources["submodules"][name]
        if not module_source(root, name, url):
            return dict(error="MODULE_SOURCE")
        failure = "LVGL_FAILED" if name == "lvgl" else "CHERRY_FAILED"
        # Register in .git/config before a command-scoped URL override. With
        # only -c, Git considers the module initialized for that process alone.
        if git(root, "submodule", "init", "--", name).returncode:
            return dict(error=failure)
        result = git(root, "-c", "submodule."+name+".url="+url, "submodule",
                     "update", "--checkout", "--", name)
        if result.returncode or not (path/MODULES[name]).is_file():
            return dict(error=failure)
        expected = git(root, "rev-parse", ":"+name).stdout.strip()
        actual = git(path, "rev-parse", "HEAD").stdout.strip()
        if not expected or actual != expected:
            return dict(error=failure)
    return inspect(root)


def cli(root, *args, changes=None, timeout=25):
    env = dict(PATH=os.defpath, HOME=str(Path.home()), LC_ALL="C.UTF-8", PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run([str(root/"tools/escreen"), *args, "--json"], cwd=root,
                          input=json.dumps(changes).encode() if changes else b"", stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=timeout, env=env)
    row = json.loads(proc.stdout)
    if row["v"] != 1 or row["cli"] != "escreen":
        return dict(error="CLI_INCOMPATIBLE")
    if proc.returncode or row["status"] != "ok":
        return dict(error=row["errors"][0]["code"])
    return row["result"]


def run(p):
    op = p["op"]
    if op == "environment":
        return environment()
    if op == "clone":
        return clone(Path(p["folder"]).resolve(strict=True), p["sources"])
    if op == "inspect":
        return inspect(p["folder"])
    if op == "volume-modules":
        root = Path.cwd()
        if root.stat().st_ino != p["inode"]:
            return dict(error="PROJECT_CHANGED")
        return modules(root,p["sources"])
    if op == "volume-clone":
        root = Path.cwd()
        if any(root.iterdir()):
            return dict(error="EXISTS")
        if not executable("git"):
            return dict(error="IMAGE_GIT")
        result = clone_into(root, p["sources"])
        return result if "error" in result else dict(inspect(root), **result)
    root = Path(p["checkout"]["root"])
    if inspect(root).get("checkout") != p["checkout"]:
        return dict(error="PROJECT_CHANGED")
    if op == "modules":
        return modules(root, p["sources"])
    if op == "doctor":
        result = cli(root, "doctor", "--device")
        sdk = result.get("compiler") == "arm-buildroot-linux-gnueabihf" and result.get("sysroot") is True
        missing = [name for name in ("gcc", "cmake", "Xvfb", "x11vnc", "make") if not shutil.which(name)]
        return dict(sdk=sdk, docker=None if sdk else docker_engine(), reason=result.get("error", ""), sim_missing=missing)
    if op == "info":
        return cli(root, "app-info", p["app"], *(["--update"] if p.get("changes") else []), changes=p.get("changes"))
    if op == "package":
        base = Path.home()/".local/share/boardduet/packages"
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        dest = tempfile.mkdtemp(prefix=p["app"]+"-", dir=base)
        result = cli(root, "dev-package", p["app"], "--out", dest, timeout=1900)
        if result.get("app") != p["app"] or result.get("built") is not True or result.get("installed") is not False:
            return dict(error=result.get("error", "PACKAGE_FAILED"))
        if p.get("expected_signer") and result.get("fingerprint") != p["expected_signer"]:
            return dict(error="KEY_CHANGED")
        return dict(folder=dest, version=result["version"])
    return dict(error="BAD_ACTION")


if __name__ == "__main__":
    try:
        print(json.dumps(run(json.load(sys.stdin))))
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        print(json.dumps(dict(error="HOST_FAILED")))
