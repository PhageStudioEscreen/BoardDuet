"""Linux side of a direct SSH session. Standard library only, no service or saved credentials.

Read one local-control request at a time on the original SSH channel. The SSH
server owns the forwarded socket. Only this session's temporary files are removed.
"""
import base64
import contextlib
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import select
import signal
import stat
import subprocess
import sys
import tempfile


# A short-lived entry point for Copilot. It binds the target without sourcing
# shell profiles or exporting credentials. Run it from the existing checkout.
LAUNCH = """
import os, sys
from pathlib import Path
root = Path(__file__).parent
client = str(root/'rkctl-remote.py')
os.environ['PGS_RKCTL_REMOTE'] = client
args = sys.argv[1:]
flags = ['--program='+handle, '--board='+board, '--session=pgs']
if args[:1] == ['build']:
    import re, runpy, secrets, subprocess
    if len(args) != 4 or not re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]{0,99}", args[1]) or args[2] != '--out':
        sys.exit('Use: build APP --out NEW_DIRECTORY')
    tool = Path.cwd()/'tools/escreen'
    if not tool.is_file() or tool.is_symlink():
        sys.exit('Run in a trusted EScreen checkout')
    client_type = runpy.run_path(client)['ProgramClient']
    broker = client_type(handle, board, 'pgs')
    job = secrets.token_hex(16)
    def report(state):
        broker.call('build.progress', app=args[1], job=job, state=state)
    try:
        report('running')
    except Exception:
        sys.exit('Cannot start build: verify BoardDuet session and permissions')
    rc = 1
    try:
        rc = subprocess.call([sys.executable, '-I', '-B', str(tool), 'dev-package', *args[1:], '--json'])
    finally:
        try:
            report('failed' if rc else 'packaged')
        except Exception:
            print('Build status not delivered. Check the original output; do not retry automatically.', file=sys.stderr)
    sys.exit(rc)
if args[:1] == ['device']:
    tool = Path.cwd()/'tools/escreen'
    if not tool.is_file() or tool.is_symlink():
        sys.exit('Run in a trusted EScreen checkout')
    cmd = [str(tool), *args, '--station='+target, *flags]
elif args[:1] == ['hardware']:
    cmd = [client, *flags, *args[1:]]
else:
    sys.exit('Use: device status --json | hardware doctor --json | build APP --out NEW_DIRECTORY')
os.execv(sys.executable, [sys.executable, '-I', '-B', *cmd])
"""


# This short-lived pointer contains no ticket. Only an active, verified
# checkout gets one. Never follow an arbitrary replacement in shared /tmp.
POINTER = """
import os, runpy, stat, sys
from pathlib import Path
try:
    directory = Path(folder)
    actual = directory.lstat()
    current = Path.cwd().stat()
    sock = (directory/'rpc').lstat()
    if not (stat.S_ISDIR(actual.st_mode) and not actual.st_mode & 0o077 and
            stat.S_ISSOCK(sock.st_mode) and actual.st_uid == sock.st_uid == os.geteuid() and
            (actual.st_dev, actual.st_ino) == temporary and
            (current.st_dev, current.st_ino) == checkout):
        raise ValueError
except (OSError, ValueError):
    sys.exit("BoardDuet: check the project directory and SSH connection")
if sys.argv[1:3] == ["hardware", "preview"]:
    for i in range(3, len(sys.argv)-1):
        if sys.argv[i:i+2] == ["--project", "current"]:
            sys.argv[i+1] = project
runpy.run_path(str(directory/'run.py'), run_name='__main__')
"""


class Folder:
    def __init__(self, handle, board, target, client):
        self.handle, self.board = handle, board
        self.root = Path("/tmp") / ("boardduet-" + handle.replace(":", "-"))
        self.children = []
        self.pointer = None
        self.root.mkdir(mode=0o700)
        self.identity = self.root.lstat()
        try:
            with (self.root/"rkctl-remote.py").open("xb") as f:
                f.write(client)
            with (self.root/"run.py").open("x", encoding="utf-8") as f:
                f.write(f"handle={handle!r}\nboard={board!r}\ntarget={target!r}\n" + LAUNCH)
        except BaseException:
            self.close()
            raise

    def secure(self):
        info = self.root.lstat()
        sock = (self.root/"rpc").lstat()
        return (os.path.samestat(info, self.identity) and stat.S_ISDIR(info.st_mode)
                and info.st_uid == sock.st_uid == os.geteuid() and not info.st_mode & 0o077
                and stat.S_ISSOCK(sock.st_mode))

    @staticmethod
    @contextlib.contextmanager
    def locked(folder):
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def unpublish(self):
        if self.pointer:
            path, identity = self.pointer
            self.pointer = None
            with contextlib.suppress(OSError), self.locked(path.parent):
                if os.path.samestat(path.lstat(), identity):
                    path.unlink()

    def publish(self, alias, project, checkout):
        self.unpublish()
        if not re.fullmatch("[0-9a-f]{32}", alias) or not re.fullmatch("[0-9a-f]{24}", project):
            return {}
        parent = Path.home()
        for part in (".cache", "boardduet", alias):
            parent /= part
            parent.mkdir(mode=0o700, exist_ok=True)
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                return {}
        if info.st_mode & 0o077:
            return {}
        path = parent/"run.py"
        root = (self.identity.st_dev, self.identity.st_ino)
        source = (f"folder={str(self.root)!r}\ntemporary={root!r}\nproject={project!r}\n"
                  f"checkout={(checkout['device'], checkout['inode'])!r}\n" + POINTER)
        with tempfile.TemporaryDirectory(dir=parent) as tmp:
            new = Path(tmp)/"run.py"
            new.write_text(source, encoding="utf-8")
            with self.locked(parent):
                new.replace(path)
                self.pointer = path, path.lstat()
        return dict(entry=alias)

    def attach(self, folder, expected):
        path = Path(folder).resolve(strict=True)
        info = path.stat()
        checkout = dict(root=str(path), device=info.st_dev, inode=info.st_ino)
        if expected is not None and checkout != expected:
            return {"code": "PROJECT_CHANGED"}
        cli = path/"tools/escreen"
        if not cli.is_file() or cli.is_symlink() or not cli.resolve().is_relative_to(path):
            return {"code": "CLI_MISSING"}
        self.children = [p for p in self.children if p.poll() is None]
        if len(self.children) >= 4:
            return {"code": "PROJECT_LIMIT"}
        name = re.sub(r"[^\w.-]", "_", path.name)[:48] or "EScreen"
        # The user selected a trusted checkout. The client waits for an
        # explicit web action before running any project code.
        proc = subprocess.Popen([sys.executable, "-I", "-B", "-u", str(self.root/"rkctl-remote.py"),
                                 "web", "serve", "--project="+name, "--program="+self.handle,
                                 "--board="+self.board, "--json"], cwd=path, env={"PATH": os.defpath, "HOME": str(Path.home())},
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            if not select.select([proc.stdout], [], [], 6)[0]:
                return {"code": "TIMEOUT"}
            ready = json.loads(proc.stdout.readline(4096))
            if not ready.get("ok"):
                return {"code": ready.get("code", "PROJECT_OFFLINE")}
            if not os.path.samestat(info, Path(f"/proc/{proc.pid}/cwd").stat()):
                return {"code": "PROJECT_CHANGED"}
            self.children.append(proc)
            return {"project": ready["result"]["id"], "checkout": checkout}
        finally:
            proc.stdout.close()
            if proc not in self.children:
                proc.terminate()
                proc.wait(timeout=2)

    def close(self):
        self.unpublish()
        for proc in self.children:
            if proc.poll() is None:
                proc.terminate()
        for proc in self.children:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=1)
        with contextlib.suppress(OSError):
            if os.path.samestat(self.identity, self.root.lstat()):
                for filename in ("rpc", "rkctl-remote.py", "run.py"):
                    (self.root/filename).unlink(missing_ok=True)
                self.root.rmdir()


def main():
    uid = os.geteuid()
    if sys.platform != "linux" or sys.version_info < (3, 10) or uid in (0, 65534):
        print(json.dumps({"code": "UNSAFE_ACCOUNT"}), flush=True)
        return
    os.umask(0o077)
    user = pwd.getpwuid(uid).pw_name
    print(json.dumps({"user": user, "uid": uid}), flush=True)
    folders = {}
    client = None
    try:
        while select.select([sys.stdin], [], [], 45)[0]:
            line = sys.stdin.readline(256*1024)
            if not line:
                break
            data = json.loads(line)
            op, key = data["op"], data.get("id")
            result = {}
            if op == "init":
                client = base64.b64decode(data["client"], validate=True)
            elif op == "ping":
                if (pwd.getpwnam(user).pw_uid != uid
                        or any(not folders[k].secure() for k in data["active"])):
                    break
                result["uid"] = os.geteuid()
            elif op == "create":
                if not client or not re.fullmatch("[0-9a-f]{32}", key) or key in folders:
                    break
                folders[key] = Folder(f"{uid}:{key}", data["board"], data["target"], client)
            elif op == "drop":
                folder = folders.pop(key, None)
                if folder:
                    folder.close()
            elif op in ("verify", "attach", "publish", "unpublish"):
                if not folders[key].secure():
                    break
                if op == "attach":
                    try:
                        result = folders[key].attach(data["folder"], data.get("expected"))
                    except (OSError, ValueError, subprocess.TimeoutExpired):
                        result = {"code": "CLI_MISSING"}
                elif op == "publish":
                    with contextlib.suppress(OSError):
                        result = folders[key].publish(data["entry"], data["project"], data["checkout"])
                elif op == "unpublish":
                    folders[key].unpublish()
            else:
                break
            print(json.dumps(result), flush=True)
    finally:
        for folder in folders.values():
            folder.close()


if __name__ == "__main__":
    signal.signal(signal.SIGHUP, lambda *_: sys.exit(0))
    main()
