"""PyInstaller entry point. The desktop process itself owns the service."""
import ctypes
import multiprocessing
import os
import subprocess
import sys
from pathlib import Path

from boardduet.core import Fault
from rkctl import main


def launch():
    # Windowed builds may have no console, or inherit a non-UTF-8 pipe.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    # Do not pass PyInstaller's private library search path to ADB or the browser.
    if getattr(sys, "frozen", False):
        if sys.platform == "win32":
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        elif sys.platform == "linux":
            if "LD_LIBRARY_PATH_ORIG" in os.environ:
                os.environ["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH_ORIG"]
            else:
                os.environ.pop("LD_LIBRARY_PATH", None)
    if len(sys.argv) == 3 and sys.argv[1] == "--boardduet-update":
        from boardduet.updater import worker
        return worker(Path(sys.argv[2]))
    desktop = len(sys.argv) == 1
    if desktop:
        sys.argv.extend(["serve", "--open"])
    try:
        return main()
    except (Fault, OSError, ValueError, subprocess.CalledProcessError) as exc:
        if desktop and sys.platform == "win32":
            ctypes.windll.user32.MessageBoxW(None, str(exc), "BoardDuet", 0x10)
        elif desktop and sys.platform == "darwin":
            subprocess.run(["/usr/bin/osascript", "-e", "on run argv", "-e",
                            'display alert "BoardDuet" message (item 1 of argv) as critical',
                            "-e", "end run", "--", str(exc)], check=False)
        else:
            print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(launch())
