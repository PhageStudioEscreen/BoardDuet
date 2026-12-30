"""Bounded binary transport to the board's private exchange directory.

No host shell, PTY, text decoding of file bytes, or programmable command.
Only the fixed recipes below run on the Linux board.
"""
import base64
import binascii
import contextlib
import hashlib
import re
import subprocess
import sys
import tempfile
import threading
import time

from boardduet.core import ROOT, Fault, require

DIRECTORY = "/tmp/boardduet"
MAX_BYTES = 64 * 1024 * 1024
TIMEOUT = 45
_WINDOWS = sys.platform == "win32"


def filename(path):
    require(isinstance(path, str) and re.fullmatch(DIRECTORY + r"/[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", path),
            "BAD_PATH", f"仅允许 {DIRECTORY}/ 下的单个文件，文件名请用字母、数字、点、横线或下划线")
    return path.rsplit("/", 1)[1]


# The receiver checks the header, exact byte count, digest AND process status.
# A legacy adbd which cannot report exit status must not silently switch to a PTY.
_OPEN = """
[ ! -L "$dir" ] && cd -P "$dir" && [ "$(pwd -P)" = "$dir" ] || exit 21
set -- $(ls -ldn .)
[ "$1" = drwx------ ] && [ "$3" = "$(id -u)" ] || exit 21
"""
_PULL = """
[ -f "$file" ] && [ ! -L "$file" ] || exit 22
set -- $(ls -ldn "$file")
[ "$2" = 1 ] && [ "$3" = "$(id -u)" ] || exit 22
n=$(wc -c < "$file") || exit 22
[ "$n" -gt 0 ] && [ "$n" -le "$limit" ] || exit 23
sum=$(sha256sum < "$file") || exit 24
printf 'BD1 %s %s\\n' "$n" "${sum%% *}"
head -c "$((n+1))" < "$file"@ENCODE@
"""
_PUSH = """
[ ! -e "$file" ] && [ ! -L "$file" ] || exit 25
tmp=$(mktemp .incoming-XXXXXXXX) || exit 21
trap 'rm -f "$tmp"' EXIT
trap 'exit 26' HUP INT TERM
@RECEIVE@ > "$tmp" || exit 23
[ "$(wc -c < "$tmp")" -eq "$n" ] || exit 23
sum=$(sha256sum < "$tmp") || exit 24
[ "${sum%% *}" = "$expected" ] || exit 24
ln -T "$tmp" "$file" || exit 25
printf 'BD1 %s %s\\n' "$n" "$expected"
"""
_ERRORS = {
    21: ("BAD_DIRECTORY", "设备交换目录必须由 ADB 账户持有且权限为 700"),
    22: ("BAD_FILE", "只能取回交换目录中的普通文件，不能使用链接或目录"),
    23: ("BAD_SIZE", "文件为空、过大或未完整收到"),
    24: ("HASH_MISMATCH", "设备文件摘要校验失败"),
    25: ("DESTINATION_EXISTS", "设备端无法新建文件，未覆盖原文件"),
}
FAILURE_HINTS = {
    **dict(_ERRORS.values()),
    "TARGET_MISMATCH": "绑定的设备已离线或不再唯一，请重新检测设备",
    "ADB_UNAUTHORIZED": "请检查设备是否允许 USB 调试",
    "ADB_OFFLINE": "设备离线，请检查键盘连接和 USB HUB",
    "DEVICE_BUSY": "设备正忙，请等其他操作结束",
    "TIMEOUT": "设备响应超时",
    "IMAGE_CHANGED": "上传内容与批准的摘要不一致",
    "INCOMPLETE": "文件没有完整上传",
    "NO_SPACE": "接板电脑的暂存空间不足",
    "BAD_RECEIPT": "设备回执不完整或不支持二进制传输",
    "TOOL_UNAVAILABLE": "无法启动 ADB，请检查接板端的设备工具",
    "TOOL_FAILED": "ADB 未正常完成，请检查设备状态及文件传输支持",
}


def command(row):
    # Validate again here: no user-provided option, path component or shell
    # expression outside the strict alphabet is interpolated.
    prefix = f"umask 077; dir={DIRECTORY}; file={filename(row['path'])}; "
    limit = row["limit"]
    require(type(limit) is int and 0 < limit <= MAX_BYTES, "BAD_SIZE", "文件长度超出允许范围")
    if row["direction"] == "pull":
        encode = r" | base64 | tr -d '\r\n'" if _WINDOWS else ""
        return prefix + f"limit={limit};" + _OPEN + _PULL.replace("@ENCODE@", encode)
    require(row["direction"] == "push" and row["size"] == limit and re.fullmatch("[a-f0-9]{64}", row["sha256"]),
            "BAD_INPUT", "无效的发送参数")
    receive = 'head -c "$(((n+2)/3*4))" | base64 -d' if _WINDOWS else 'head -c "$n"'
    return (prefix + f"n={limit}; expected={row['sha256']}; "
            '[ -d "$dir" ] || mkdir -m 700 "$dir" || exit 21;' + _OPEN + _PUSH.replace("@RECEIVE@", receive))


@contextlib.contextmanager
def binary_shell(tool, target, recipe, source, cancelled, timeout):
    """Only trusted fixed recipes. Bound reads at each call site and stop on revocation."""
    args = [str(tool), "-s", target, "shell", "-T", "-e", "none", recipe]
    deadline = time.monotonic() + timeout
    with contextlib.ExitStack() as stack:
        require(not cancelled.is_set(), "INTERRUPTED", "二进制传输已取消")
        try:
            proc = stack.enter_context(subprocess.Popen(args, stdin=source, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, cwd=ROOT,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)))
        except OSError as exc:
            raise Fault("TOOL_UNAVAILABLE", "无法启动 ADB 二进制传输") from exc
        done = threading.Event()

        def interrupt():
            while not done.wait(.05):
                if cancelled.is_set() or time.monotonic() >= deadline:
                    proc.kill()
                    return

        guard = threading.Thread(target=interrupt, daemon=True)
        guard.start()
        try:
            yield proc
        finally:
            done.set()
            guard.join()
            if proc.poll() is None:
                proc.kill()
            if cancelled.is_set():
                raise Fault("INTERRUPTED", "二进制传输已取消")
            if time.monotonic() >= deadline:
                raise Fault("TIMEOUT", "设备传输超时，请查询原请求号")


@contextlib.contextmanager
def _source(path, cancelled):
    # Some Windows adb.exe builds translate LF on stdout and treat a literal
    # 0x1a as EOF on stdin. Encode bytes only; retain raw lengths and digests.
    with path.open("rb") as raw:
        if not _WINDOWS:
            yield raw
            return
        with tempfile.TemporaryFile() as stream:
            while block := raw.read(48 * 1024):
                require(not cancelled.is_set(), "INTERRUPTED", "二进制传输已取消")
                stream.write(base64.b64encode(block))
            stream.seek(0)
            yield stream


def exchange(tool, row, path, cancelled):
    """Stream one file through adb shell_v2; never pass file bytes to core.invoke."""
    push = row["direction"] == "push"
    with _source(path, cancelled) if push else contextlib.nullcontext(subprocess.DEVNULL) as source:
        with binary_shell(tool, row["target"], command(row), source, cancelled, TIMEOUT) as proc:
            header = proc.stdout.readline(100)
            match = re.fullmatch(rb"BD1 ([0-9]{1,9}) ([a-f0-9]{64})\r?\n", header)
            if match:
                size, sha = int(match[1]), match[2].decode("ascii")
                require(0 < size <= row["limit"] <= MAX_BYTES, "BAD_SIZE", "设备返回的长度超出授权")
                if push:
                    require(size == row["size"] and sha == row["sha256"] and not proc.stdout.read(1),
                            "BAD_RECEIPT", "设备写入回执不匹配")
                else:
                    h = hashlib.sha256()
                    with path.open("xb") as out:
                        while out.tell() < size:
                            count = min(48 * 1024, size-out.tell())
                            data = proc.stdout.read(4*((count+2)//3) if _WINDOWS else count)
                            if _WINDOWS:
                                try:
                                    data = base64.b64decode(data, validate=True)
                                except binascii.Error as exc:
                                    raise Fault("BAD_RECEIPT", "设备返回的传输编码不正确") from exc
                            require(len(data) == count, "BAD_SIZE", "设备返回的长度不符")
                            h.update(data)
                            out.write(data)
                        require(out.tell() == size and not proc.stdout.read(1), "BAD_SIZE", "设备返回的长度不符")
                    require(h.hexdigest() == sha, "HASH_MISMATCH", "设备文件摘要不匹配")
            elif header:
                raise Fault("BAD_RECEIPT", "ADB 二进制协议不兼容，未接收文件")
            code = proc.wait()
            if code:
                error = Fault(*_ERRORS.get(code, ("TOOL_FAILED", "ADB 文件传输失败，请核对设备状态")))
                error.exit_code = code
                raise error
            require(match, "BAD_RECEIPT", "缺少设备端的传输回执")
            return size, sha
