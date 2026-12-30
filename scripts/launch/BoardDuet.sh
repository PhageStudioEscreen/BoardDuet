#!/bin/sh
cd "$(dirname "$0")" || exit 1
# In source this lives under scripts/launch; ZIP and DEB keep it at the app root.
if [ ! -f boardduet/__main__.py ]; then
    cd ../.. || exit 1
fi
case "$(uname -s)" in
    Darwin) export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH" ;;
    Linux)
        if [ "$(uname -m)" != x86_64 ]; then
            echo "BoardDuet Linux 工作台只支持 x86_64。" >&2
            exit 1
        fi
        export PATH="$PATH:$HOME/.local/bin" ;;
    *) echo "BoardDuet: this launcher supports macOS and Linux." >&2; exit 1 ;;
esac
for py in .venv/bin/python3 python3 python3.12 python3.13 python3.14 python3.11 python3.10; do
    if "$py" -c 'import sys,sysconfig; sys.exit(not (sys.implementation.name == "cpython" and
        (3, 10 if sys.platform == "linux" else 11) <= sys.version_info[:2] <= (3, 14)
        and not sysconfig.get_config_var("Py_GIL_DISABLED")))' 2>/dev/null; then
        exec "$py" -X utf8 -m boardduet
    fi
done
if [ "$(uname -s)" = Darwin ]; then
    echo "BoardDuet 需要 Python 3.11–3.14，请从 python.org 安装标准版后重新打开。" >&2
    open "https://www.python.org/downloads/macos/"
else
    message="BoardDuet 需要 CPython 3.10–3.14 标准版。"
    echo "$message" >&2
    if command -v zenity >/dev/null && [ -n "$DISPLAY$WAYLAND_DISPLAY" ]; then
        zenity --error --text="$message"
    fi
fi
exit 1
