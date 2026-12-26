"""Local desktop update transaction. No URLs, commands or paths come from the browser."""
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from boardduet.core import Fault, atomic_json, digest, instance_lock, require
from boardduet import updates
from boardduet.updates import VERSION, asset_names

DEB_EXE = Path("/opt/boardduet/BoardDuet")
SERVICE = "boardduet.service"
busy = threading.Lock()


def installer_name():
    if not getattr(sys, "frozen", False):
        return None
    names = asset_names(sys.platform, platform.machine())
    if not names:
        return None
    exe = Path(sys.executable).resolve()
    if sys.platform == "linux" and exe == DEB_EXE:
        return names[1] if Path("/usr/bin/pkexec").exists() else None
    if sys.platform == "darwin":
        if exe.parts[-3:] != ("Contents", "MacOS", "BoardDuet") or exe.parents[2].suffix != ".app":
            return None
        exe = exe.parents[2]
    return names[0] if os.access(exe.parent, os.W_OK) else None


def extract(package, work):
    if package.suffix == ".zip":
        subprocess.run(["/usr/bin/ditto", "-x", "-k", package, work], check=True, timeout=120)
        app = work / "BoardDuet.app"
        require(not app.is_symlink() and (app / "Contents/MacOS/BoardDuet").is_file(),
                "BAD_UPDATE", "无效的 macOS 安装包")
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True, timeout=60)
        return app
    if package.name.endswith(".tar.gz"):
        result = work / "BoardDuet"
        with tarfile.open(package, "r:gz") as tar:
            entry = tar.getmember("BoardDuet")
            require(entry.isfile() and 0 < entry.size < 512 * 1024**2, "BAD_UPDATE", "无效的 Linux 安装包")
            with tar.extractfile(entry) as src, result.open("xb") as dst:
                shutil.copyfileobj(src, dst)
        result.chmod(0o755)
        return result
    return package


def service_managed():
    if sys.platform != "linux" or not os.environ.get("INVOCATION_ID"):
        return False
    pid = subprocess.check_output(["systemctl", "--user", "show", SERVICE, "-p", "MainPID", "--value"],
                                  text=True, timeout=5).strip()
    return pid in (str(os.getpid()), str(os.getppid()))


def prepare(state, params, port, listen, bridge):
    channel = params.get("channel")
    require(channel in ("stable", "preview"), "BAD_UPDATE", "请选择发布通道")
    preview = channel == "preview"
    require(not preview or params.get("accept_preview") is True, "PREVIEW_WARNING", "预览版可能不稳定，请明确确认")
    name = installer_name()
    require(name, "MANUAL_UPDATE", "当前安装方式需手动更新")
    rows = updates.catalog()
    info, release = updates.select(rows, preview, name)
    require(info and info["newer"] and info["latest"] == params.get("version")
            and any(item["name"] == name for item in info["downloads"]),
            "STALE_UPDATE", "版本或通道已改变，请重新检查更新")
    exe = Path(sys.executable).resolve()
    target = exe.parents[2] if sys.platform == "darwin" else exe
    deb = name.endswith(".deb")
    managed = service_managed()
    # Portable replacements must be on the same volume as the installed app.
    work = Path(tempfile.mkdtemp(prefix=".boardduet-update-", dir=state if deb else target.parent))
    try:
        package = work / name
        checksum = updates.download(release, name, package)
        rollback_hash = None
        candidate = extract(package, work)
        if deb:
            previous = next((r for r in rows if r["tag_name"] == "v" + VERSION), None)
            require(previous, "MANUAL_UPDATE", "找不到当前 DEB 的回滚包，请手动升级")
            rollback_hash = updates.download(previous, name, work / "previous.deb")
            for path, version in ((package, info["latest"]), (work / "previous.deb", VERSION)):
                fields = subprocess.check_output(["/usr/bin/dpkg-deb", "-f", path, "Package", "Architecture",
                                                  "Version"], text=True, timeout=30).splitlines()
                require(set(fields) == {"Package: boardduet", "Architecture: amd64", "Version: " + version},
                        "BAD_UPDATE", "DEB 包名、架构或版本不匹配")
        args = ["serve", "--port", str(port), "--listen", listen]
        if bridge:
            args.append("--remote")
        atomic_json(work / "job.json", dict(target=str(target), exe=str(exe), version=info["latest"],
                    previous=VERSION, args=args, state=str(state), candidate=candidate.name, deb=deb,
                    managed=managed, checksum=checksum, rollback_hash=rollback_hash, package=name))
        return work
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise


def independent_env():
    return dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")


def launch_worker(work):
    job = json.loads((work / "job.json").read_text("utf-8"))
    # PyInstaller can lazily read modules from its own executable even after
    # startup. Never replace the archive underneath the running helper.
    if sys.platform == "win32":
        # The onefile stub also keeps the Windows helper locked until exit.
        runtime = Path(job["state"]) / "runtime"
        runtime.mkdir(exist_ok=True)
        exe = runtime / "BoardDuet-update.exe"
        tmp = runtime / (work.name + ".tmp")
        try:
            shutil.copyfile(sys.executable, tmp)
            os.replace(tmp, exe)
        finally:
            tmp.unlink(missing_ok=True)
    elif sys.platform == "darwin":
        helper = work / "helper.app"
        subprocess.run(["/usr/bin/ditto", job["target"], helper], check=True, timeout=90)
        exe = helper / "Contents/MacOS/BoardDuet"
    else:
        exe = work / "updater"
        shutil.copy2(sys.executable, exe)
    cmd = [str(exe), "--boardduet-update", str(work)]
    if job["managed"]:
        cmd = ["systemd-run", "--user", "--collect", "--quiet", *cmd]
    proc = subprocess.Popen(cmd, env=independent_env(), start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(300):
        if (work / "ready").exists():
            return
        if proc.poll() not in (None, 0):
            break
        time.sleep(.1)
    raise Fault("UPDATE_START", "升级助手未能启动，当前服务继续运行")


def begin(server, params, authorized):
    backend = server.backend
    require(busy.acquire(False), "UPDATE_BUSY", "另一个更新正在进行")
    work = None
    try:
        with backend.exclusive():
            require(not backend.storage.uploads, "DEVICE_BUSY", "请先完成上传")
        # Don't block hardware access during a potentially slow download.
        try:
            work = prepare(backend.state, params, server.server_port, server.server_address[0], server.bridge)
        except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError) as exc:
            raise Fault("UPDATE_PREPARE", "更新下载或解包失败，旧版仍在运行，请检查网络、权限和磁盘空间") from exc
        with backend.exclusive():
            require(authorized(), "UNAUTHORIZED", "登录已失效")
            require(not backend.storage.uploads, "DEVICE_BUSY", "请先完成上传")
            launch_worker(work)
            backend.stopping = True
            server.update_work = work
            work = None
        return {"restarting": True}
    finally:
        if work:
            shutil.rmtree(work, ignore_errors=True)
        busy.release()


def replace(src, dest):
    for attempt in range(100):
        try:
            os.replace(src, dest)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 99:
                raise
            time.sleep(.1)


def install_deb(package):
    # Authorization belongs to the desktop policy agent, never a web password form.
    subprocess.run(["/usr/bin/pkexec", "--disable-internal-agent", "/usr/bin/dpkg", "--install", package],
                   check=True)


def restart(job, expected):
    state = Path(job["state"])
    if job["managed"]:
        subprocess.run(["systemctl", "--user", "restart", SERVICE], check=True, timeout=60)
        proc = None
    else:
        proc = subprocess.Popen([job["exe"], *job["args"]], cwd=state, start_new_session=True,
                                env=dict(independent_env(), RKCTL_HOME=str(state)),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    opener = build_opener(ProxyHandler({}))
    for _ in range(300):
        if proc and proc.poll() is not None:
            break
        try:
            cfg = json.loads((state / "local.json").read_text("utf-8"))
            with opener.open(f"http://127.0.0.1:{int(cfg['port'])}/role", timeout=1) as response:
                if json.load(response)["version"] == expected:
                    return
            break
        except (ValueError, KeyError, OSError):
            time.sleep(.1)
    # Ask a listening service to stop through the normal idle gate. Never
    # terminate an instance which may already have accepted a flash job.
    if (state / "local.json").exists():
        from rkctl_remote import Client
        cfg = json.loads((state / "local.json").read_text("utf-8"))
        Client(cfg, True).call("service.stop")
    elif proc and proc.poll() is None:
        proc.terminate()
    if proc:
        proc.wait(20)
    elif job["managed"]:
        subprocess.run(["systemctl", "--user", "stop", SERVICE], check=True, timeout=60)
    raise Fault("UPDATE_HEALTH", "新版本启动检查未通过")


def apply(work, job):
    target = Path(job["target"])
    backup = work / "previous"
    candidate = work / job["candidate"]
    swapped = False
    try:
        require(digest(work / job["package"]) == job["checksum"], "BAD_UPDATE", "安装前校验失败")
        with instance_lock():
            if job["deb"]:
                install_deb(candidate)
            else:
                replace(target, backup)
                replace(candidate, target)
            swapped = True
        restart(job, job["version"])
        return "updated"
    except Exception as exc:
        # Do not modify a running instance if a concurrent manual start won
        # the lock, or if a live service refused to stop.
        with instance_lock():
            if job["deb"] and (swapped or isinstance(exc, subprocess.CalledProcessError)
                               and exc.returncode not in (126, 127)):
                require(digest(work / "previous.deb") == job["rollback_hash"], "BAD_UPDATE", "回滚包校验失败")
                install_deb(work / "previous.deb")
            elif backup.exists():
                if target.exists():
                    replace(target, work / "failed")
                replace(backup, target)
        restart(job, job["previous"])
        return "rolled_back"


def worker(work):
    work = work.resolve()
    require(work.name.startswith(".boardduet-update-") and not (work / "ready").exists(),
            "BAD_UPDATE", "无效或重复的升级任务")
    job = json.loads((work / "job.json").read_text("utf-8"))
    state = Path(job["state"])
    require(work.parent == (state if job["deb"] else Path(job["target"]).parent)
            and job["package"] in asset_names(sys.platform, platform.machine())
            and job["candidate"] in (job["package"], "BoardDuet", "BoardDuet.app"),
            "BAD_UPDATE", "升级任务与当前平台不符")
    (work / "ready").touch(exist_ok=False)
    for _ in range(600):
        if (work / "go").exists():
            try:
                with instance_lock():
                    break
            except Fault:
                pass
        time.sleep(.1)
    else:
        return 1
    try:
        status = apply(work, job)
    except Exception as exc:
        atomic_json(state / "update-result.json", {"status": "failed", "error": str(exc),
                                                    "cause": str(exc.__context__ or ""), "backup": str(work)})
        return 1
    atomic_json(state / "update-result.json", {"status": status, "version": job["version"]})
    shutil.rmtree(work, ignore_errors=True)
    return 0
