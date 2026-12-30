"""Shared Rockchip/fastboot conventions and process helpers."""
import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
# Distributions keep native SSH/TLS wheels separate by CPU architecture.
_native = ROOT / "native" / platform.machine().lower()
if _native.is_dir():
    sys.path.insert(0, str(_native))

# Keep the lock identity stable: two installed tools must not drive the same USB device.
INSTANCE_MUTEX = r"Global\RKBenchDeviceOwner-v1"

# Management and Agent endpoints on the USB host; the last two are on the SSH host.
WEB_PORT = 29191
AGENT_TLS_PORT = 29192
SSH_WEB_PORT = 29193
SSH_RPC_PORT = 29194


class ImageSpec(NamedTuple):
    filename: str
    args: tuple[str, ...]


# Mapping order defines the write order. The same filenames drive local and SFTP scans.
ROCKUSB_PARTS = {
    "loader": ImageSpec("MiniLoaderAll.bin", ("ul", "-noreset", "{path}")),
    "parameter": ImageSpec("parameter.txt", ("di", "-p", "{path}")),
    "uboot": ImageSpec("uboot.img", ("di", "-uboot", "{path}")),
    "trust": ImageSpec("trust.img", ("di", "-trust", "{path}")),
    "boot": ImageSpec("boot.img", ("di", "-b", "{path}")),
    "recovery": ImageSpec("recovery.img", ("di", "-r", "{path}")),
    "misc": ImageSpec("misc.img", ("di", "-m", "{path}")),
    "oem": ImageSpec("oem.img", ("di", "-oem", "{path}")),
    "userdata": ImageSpec("userdata.img", ("di", "-userdata", "{path}")),
    "rootfs": ImageSpec("rootfs.img", ("di", "-rootfs", "{path}")),
    "update": ImageSpec("update.img", ("uf", "{path}")),
    "erase": ImageSpec("MiniLoaderAll.bin", ("ef", "{path}")),
}
FASTBOOT_PARTS = ("uboot", "boot", "oem", "userdata", "rootfs")
DEFAULT_PARTITIONS = frozenset(("boot", "rootfs"))
# ESCREEN 1.91‘ eMMC, RK3506 SDK parameter-escreen-191-emmc.txt (512-byte sectors).
ESCREEN_191 = {"model": "ESCREEN 1.91‘", "soc": "RK3506", "storage": "eMMC",
               "capacities": {"uboot": 0x2000 * 512, "boot": 0x6000 * 512, "rootfs": 0x300000 * 512}}
ESCREEN_LAYOUT = ("0x00002000@0x00002000(uboot),0x00006000@0x00004000(boot),"
                  "0x00300000@0x0000a000(rootfs),-@0x0030a000(userdata:grow)")


class Fault(Exception):
    def __init__(self, code, message, retry=False):
        super().__init__(message)
        self.code, self.retry = code, retry


def require(ok, code, message):
    if not ok:
        raise Fault(code, message)


def https_context():
    """Use system trust plus bundled CA roots in the standalone desktop build."""
    import ssl
    context = ssl.create_default_context()
    if getattr(sys, "frozen", False):
        import certifi
        context.load_verify_locations(cafile=certifi.where())
    return context


def atomic_json(path, data):
    temp = path.with_name(uuid.uuid4().hex + ".tmp")
    try:
        with temp.open("x", encoding="utf-8") as out:
            os.chmod(temp, 0o600)
            json.dump(data, out, ensure_ascii=False, indent=2)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@contextlib.contextmanager
def instance_lock():
    # A named Windows object survives for exactly the lifetime of its handles.
    if os.name != "nt":
        import fcntl
        with (Path.home() / ".rkbench.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Fault("INSTANCE_BUSY", "已有工作台在运行，请先退出再启动") from exc
            yield
        return
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateMutexW(None, False, INSTANCE_MUTEX)
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    try:
        require(error != 183, "INSTANCE_BUSY", "已有工作台在运行，请先退出再启动")
        yield
    finally:
        kernel.CloseHandle(handle)


# macOS uses universal binaries. The Windows tools run on x64 via WoW64.
TOOL_DIRS = {"win32": "windows", "darwin": "macos", "linux": "linux-x86_64"}


# Only these inert attachments are offered for manual installation in the local UI.
USB_SUPPORT = {
    "win32": ("DriverAssitant_v5.13.zip", "usb_driver_r13-windows.zip"),
    "linux": ("70-boardduet.rules",),
}


def tool_paths(platform_tools="", system=sys.platform, root=ROOT, *, rockchip_tools=""):
    """Prefer explicit settings, then bundled tools, the system SDK and PATH."""
    require(system in TOOL_DIRS, "UNSUPPORTED_PLATFORM", "仅支持 Windows、macOS 和 Linux")
    windows = system == "win32"
    default_sdk = Path.home() / ("Library/Android/sdk" if system == "darwin" else "Android/Sdk")
    if windows and os.environ.get("LOCALAPPDATA"):
        default_sdk = Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk"
    sdk = Path(os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or default_sdk)
    if system == "linux":
        require(platform.machine().lower() == "x86_64", "UNSUPPORTED_ARCH", "Linux 工作台只支持 x86_64")
    result = {}
    for mode in ("adb", "fastboot", "rockusb"):
        name = ("upgrade_tool" if mode == "rockusb" else mode) + (".exe" if windows else "")
        configured = rockchip_tools if mode == "rockusb" else platform_tools
        if configured:
            result[mode] = Path(configured) / name
            continue
        dirs = [root / "tools" / TOOL_DIRS[system]]
        if mode != "rockusb":
            dirs.append(sdk / "platform-tools")
            if system == "linux":
                dirs.append(Path("/usr/lib/android-sdk/platform-tools"))
        if system == "darwin":
            dirs.extend([Path("/opt/homebrew/bin"), Path("/usr/local/bin")])
        candidates = [d / name for d in dirs]
        external = shutil.which(name)
        if external:
            candidates.append(Path(external).absolute())
        result[mode] = next((p for p in candidates if executable(p)), candidates[0])
    return result


def windows_adb_cache(source, state):
    # adb devices can leave an ADB server running. Windows locks its EXE and
    # DLLs, so it must not run out of PyInstaller's one-file extraction tree.
    files = [source / name for name in ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll")]
    hashes = [digest(path) for path in files]
    key = hashlib.sha256("".join(hashes).encode("ascii")).hexdigest()
    directory = state / "runtime" / key / "tools/windows"
    directory.mkdir(parents=True, exist_ok=True)
    for path, expected in zip(files, hashes):
        dest = directory / path.name
        if dest.is_file() and digest(dest) == expected:
            continue
        tmp = directory / (uuid.uuid4().hex + ".tmp")
        try:
            shutil.copyfile(path, tmp)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
    return directory / "adb.exe"


def executable(path):
    return path.is_file() and os.access(path, os.X_OK)


def parse_getvar(out):
    parts = {}
    for line in out.replace("(bootloader)", "").splitlines():
        m = re.match(r"partition-size:\s*([^:]+):\s*(0x[0-9a-fA-F]+|\d+)", line.strip())
        if m:
            parts[m[1].strip()] = int(m[2], 16 if m[2].startswith("0x") else 10)
    return parts


_QUANTITY = r"(?:0x[0-9a-f]+|\d+)[kmgt]?"
_PARTITION = re.compile(
    rf"(?:{_QUANTITY}|-)\s*(?:@\s*{_QUANTITY})?\s*"
    r"\(\s*([a-z0-9_][a-z0-9_.+-]*)\s*(?::[^()\r\n]*)?\)"
    r"(?:ro|lk|slc)*", re.I)
_PART_SEPARATOR = re.compile(r"\s*,\s*")


def parse_parameter(text):
    """Read the partition names, not the offsets, flags or UUID declarations."""
    text = re.sub(r"\\\r?\n", " ", text.lstrip("\ufeff"))
    text = re.sub(r"(?m)#.*$", "", text)
    match = re.search(r"(?im)^[ \t]*(?:cmdline[ \t]*:[^\r\n]*?)?"
                      r"\b(?:mtdparts|blkdevparts)\s*=\s*[\w.-]+\s*:\s*", text)
    require(match, "BAD_PARAMETER", "parameter 中未找到 CMDLINE 分区表（mtdparts / blkdevparts）")
    names = []
    pos = match.end()
    while True:
        entry = _PARTITION.match(text, pos)
        require(entry, "BAD_PARAMETER", f"parameter 第 {len(names)+1} 个分区的格式无效")
        name = entry[1]
        require(name not in names and name != "parameter", "BAD_PARAMETER", f"parameter 分区名重复：{name}")
        require(len(names) < 256, "BAD_PARAMETER", "parameter 中的分区数量过多")
        names.append(name)
        pos = entry.end()
        rest = _PART_SEPARATOR.match(text, pos)
        if not rest:
            require(pos == len(text) or text[pos].isspace() or text[pos] in "\"'",
                    "BAD_PARAMETER", "parameter 分区表包含无效的分隔符")
            return names
        pos = rest.end()


def check_escreen_layout(text):
    """Do not confuse the 229 SD card layout with the 191 eMMC one."""
    lines = [line.split("#", 1)[0] for line in text.lstrip("\ufeff").splitlines()]
    layouts = [re.sub(r"\s+", "", line).lower() for line in lines if re.search(r"(mtd|blkdev)parts\s*=", line, re.I)]
    require(layouts == ["cmdline:mtdparts=rk29xxnand:" + ESCREEN_LAYOUT],
            "WRONG_LAYOUT", f"分区表与 {ESCREEN_191['model']} eMMC 不一致，229 暂不支持")


def rock_devices(out):
    """Keep the tool's explicit mode separate from the identity used for writes."""
    count = re.search(r"connected\s*\(\s*(\d+)\s*\)", out, re.I)
    found = []
    for line in out.splitlines():
        if not re.search(r"\b(?:loader|maskrom|rockusb)\b", line, re.I):
            continue
        location = re.search(r"(?:location\s*id|location|path)\s*[:=]\s*([^\s,;]+)", line, re.I)
        serial = re.search(r"(?:serialno|serial|sn)\s*[:=]\s*([^\s,;]+)", line, re.I)
        if location or serial or re.search(r"devno\s*=", line, re.I):
            key = "/".join(x[1] for x in (location, serial) if x)
            mode = re.search(r"\bmode\s*[:=]\s*(loader|maskrom)\b", line, re.I)
            found.append(dict(id=key, state="rockusb", mode=mode[1].lower() if mode else "unknown"))
    if count and int(count[1]) != len(found):
        # Never turn a partially parsed list into a unique flash target.
        return [dict(id="", state="rockusb", mode="unknown")
                for _ in range(min(100, max(int(count[1]), len(found))))]
    return found


def rock_targets(out):
    return [row["id"] for row in rock_devices(out)]


def parse_devices(text, fastboot=False):
    rows = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[1] in (("fastboot",) if fastboot else
                                              ("device", "offline", "unauthorized", "recovery", "sideload")):
            row = {"id": fields[0], "state": fields[1]}
            if not fastboot and fields[1] == "device":
                model = next((s[6:] for s in fields[2:] if s.startswith("model:")), "")
                if model and len(model) <= 80 and model.isprintable():
                    row["model"] = model.replace("_", " ")
            rows.append(row)
    return rows


def scan(directory):
    files = {f.name.lower(): f for f in Path(directory).iterdir() if f.is_file()}
    results = {}
    for key, spec in ROCKUSB_PARTS.items():
        path = files.get(spec.filename.lower())
        if key == "parameter" and not path:
            path = files.get("parameter")
        if path:
            results[key] = path
    return results


def ordered(mode, parts):
    require(mode in ("fastboot", "rockusb"), "BAD_MODE", "请选择 fastboot 或 rockusb")
    allowed = FASTBOOT_PARTS if mode == "fastboot" else ROCKUSB_PARTS
    require(isinstance(parts, list) and parts and all(isinstance(p, str) and p in allowed for p in parts)
            and len(set(parts)) == len(parts), "BAD_PARTS", "请指定有效且不重复的分区")
    require(len(parts) == 1 or not {"update", "erase"}.intersection(parts),
            "BAD_PARTS", "整包和擦除必须各自单独执行")
    return [key for key in allowed if key in parts]


def commands(mode, tool, target, images, reboot):
    steps = []
    for part in ordered(mode, list(images)):
        path = str(images[part])
        if mode == "fastboot":
            args = ["-s", target, "flash", part, path]
        else:
            args = [arg.replace("{path}", path) for arg in ROCKUSB_PARTS[part].args]
            if sys.platform in ("darwin", "linux"):
                # Unix SDK tools document UL <Loader> [-noreset] and these aliases.
                if part == "loader":
                    args = ["ul", path, "-noreset"]
                elif part in ("uboot", "trust"):
                    args[1] = "-u" if part == "uboot" else "-t"
        steps.append((part, [str(tool), *args]))
    if reboot and not {"update", "erase"}.intersection(images):
        args = ["-s", target, "reboot"] if mode == "fastboot" else ["rd"]
        steps.append(("reboot", [str(tool), *args]))
    return steps


def digest(path):
    if not hasattr(hashlib, "file_digest"):  # Python 3.10 on Ubuntu 22.04
        from rkctl_remote import sha256
        return sha256(path)
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def decode(data, gbk=False):
    enc = "gbk" if gbk else "utf-8"
    try:
        return data.decode(enc)
    except UnicodeDecodeError:
        return data.decode("utf-8" if gbk else "gbk", "replace")


def invoke(args, timeout=15, log=None, gbk=False):
    """Never pass arguments through the host shell. Flash steps run to completion."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, cwd=ROOT, creationflags=flags) as proc:
            if log is None:
                try:
                    output = proc.communicate(timeout=timeout)[0]
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                    raise Fault("TIMEOUT", "工具运行超时；请先核对设备状态", True)
                text = decode(output, gbk)
                failed = bool(re.search(r"(?im)^\s*FAILED\b", text))
            else:
                failed, text = False, ""
                for raw in iter(lambda: proc.stdout.readline(8192), b""):
                    line = decode(raw, gbk).rstrip()
                    if line:
                        text = line
                        failed |= bool(re.search(r"\bFAILED\b", line, re.I))
                        log(line)
                proc.wait()
            if proc.returncode or (failed and (log is not None or "getvar" in args)):
                raise Fault("TOOL_FAILED", f"{Path(args[0]).name} 退出码 {proc.returncode}: {text[-1000:]}")
            return text
    except OSError as e:
        raise Fault("TOOL_UNAVAILABLE", f"{Path(args[0]).name}: {e}") from e
