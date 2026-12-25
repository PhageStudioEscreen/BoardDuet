"""Double-click launcher: detach the service, open the browser, and exit."""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from boardduet.core import ROOT
from rkctl import reopen


def launch():
    minimum = 10 if sys.platform == "linux" else 11
    if not (3, minimum) <= sys.version_info[:2] <= (3, 14):
        sys.exit(f"需要 Python 3.{minimum}–3.14 标准版。")
    state = Path(os.environ.get("RKCTL_HOME", Path.home() / ".rkctl")).resolve()
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if reopen(state):
        return
    try:
        import asyncssh  # noqa: F401
        import serial  # noqa: F401
        import simple_websocket  # noqa: F401
    except ImportError as exc:
        sys.exit(f"依赖未就绪：{exc}。请解压对应平台的完整分发包，或按开发手册安装依赖。")
    options = (dict(creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
               if os.name == "nt" else dict(start_new_session=True))
    log = state / "startup.log"
    with log.open("wb") as out:
        child = subprocess.Popen([sys.executable, "-X", "utf8", str(ROOT / "rkctl.py"), "serve"],
                                 stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                 cwd=ROOT, **options)
    for _ in range(100):
        if reopen(state):
            return
        if child.poll() is not None:
            break
        time.sleep(.1)
    sys.exit("启动失败，请检查 8765 端口和启动日志：" + str(log))


if __name__ == "__main__":
    try:
        launch()
    except (OSError, SystemExit) as error:
        if (sys.platform == "linux" and (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))
                and shutil.which("zenity")):
            subprocess.run(["zenity", "--error", "--no-markup", "--title=BoardDuet", "--text", str(error)])
        sys.exit(str(error))
