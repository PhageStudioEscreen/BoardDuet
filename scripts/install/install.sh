#!/usr/bin/env bash
# BoardDuet desktop installer. Use --server for an Ubuntu user service.
set -euo pipefail
repo=PhageStudioEscreen/BoardDuet
fail() { printf 'BoardDuet: %s\n' "$*" >&2; exit 1; }
fetch() {
    curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 --connect-timeout 20 "$1" -o "$2"
}

# The GitHub /latest endpoint excludes previews. Only use a published vX.Y.Z
# whose installer and final SHA256SUMS marker have both finished uploading.
candidates() {
    if [[ $os == Darwin ]]; then
        /usr/bin/osascript -l JavaScript - "$tmp/releases.json" "$file" "$preview" <<'JS'
function run(args) {
    ObjC.import('Foundation');
    var text = $.NSString.stringWithContentsOfFileEncodingError(args[0], $.NSUTF8StringEncoding, null);
    return JSON.parse(ObjC.unwrap(text)).filter(function(r) {
        var names = r.assets.filter(function(a) {return a.state === 'uploaded'}).map(function(a) {return a.name});
        return r.prerelease === (args[2] === "1") && !r.draft && r.published_at && names.indexOf(args[1]) >= 0 && names.indexOf('SHA256SUMS') >= 0;
    }).map(function(r) {return r.tag_name}).join('\n');
}
JS
    else
        /usr/bin/python3 -I - "$tmp/releases.json" "$file" "$preview" <<'PY'
import json, sys
for release in json.load(open(sys.argv[1], encoding="utf-8")):
    names = {a["name"] for a in release["assets"] if a["state"] == "uploaded"}
    if release.get("prerelease") is not (sys.argv[3] == "1"):
        continue
    if not release["draft"] and release["published_at"] and {sys.argv[2], "SHA256SUMS"} <= names:
        print(release["tag_name"])
PY
    fi
}

install_mac() {
    local dest="$HOME/Applications/BoardDuet.app"
    mkdir -p "$HOME/Applications"
    if pgrep -x BoardDuet >/dev/null; then fail "Quit BoardDuet from Device Settings before upgrading."; fi
    # Stage next to the destination so the final rename stays on one volume.
    stage=$(mktemp -d "$HOME/Applications/.boardduet.XXXXXXXX")
    ditto -x -k "$tmp/$file" "$stage"
    [[ -x "$stage/BoardDuet.app/Contents/MacOS/BoardDuet" ]] || fail "Invalid app bundle"
    codesign --verify --deep --strict "$stage/BoardDuet.app"
    if [[ -e "$dest" ]]; then
        [[ ! -L "$dest" && -x "$dest/Contents/MacOS/BoardDuet" ]] || fail "Unexpected destination: $dest"
        mv "$dest" "$stage/previous.app"
    fi
    mv "$stage/BoardDuet.app" "$dest"
    echo "Installed: $dest"
    if [[ $mode != --no-start ]]; then open "$dest"; fi
}

install_linux() {
    [[ $(dpkg-deb -f "$tmp/$file" Package) == boardduet &&
       $(dpkg-deb -f "$tmp/$file" Architecture) == amd64 &&
       $(dpkg-deb -f "$tmp/$file" Version) == "${tag#v}" ]] || fail "Unexpected DEB metadata"
    local unit="$HOME/.config/systemd/user/boardduet.service"
    if [[ $mode == --server ]]; then
        systemctl --user show-environment >/dev/null || fail "Run in a normal systemd user session."
        cat > "$tmp/unit" <<'UNIT'
[Unit]
Description=BoardDuet workstation (localhost)
After=network.target

[Service]
ExecStart=/usr/bin/boardduet serve
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
UNIT
        if [[ -e "$unit" ]] && ! cmp -s "$tmp/unit" "$unit"; then
            fail "Existing custom service left unchanged: $unit"
        fi
    fi
    if pgrep -u "$(id -u)" -x BoardDuet >/dev/null || systemctl --user is-active --quiet boardduet.service 2>/dev/null; then
        fail "Quit BoardDuet from Device Settings before upgrading."
    fi
    chmod 711 "$tmp"
    chmod 644 "$tmp/$file"
    sudo apt-get install -y "$tmp/$file" </dev/null
    local group
    for group in dialout plugdev; do
        if getent group "$group" >/dev/null && [[ " $(id -nG) " != *" $group "* ]]; then
            sudo usermod -aG "$group" "$(id -un)"
            echo "Added $group. Sign out and back in to refresh USB/serial permissions."
        fi
    done
    if [[ -d /run/udev ]]; then sudo udevadm control --reload-rules; fi
    if [[ $mode == --server ]]; then
        mkdir -p "$(dirname "$unit")"
        install -m 644 "$tmp/unit" "$unit"
        systemctl --user daemon-reload
        systemctl --user enable --now boardduet.service
        sudo loginctl enable-linger "$(id -un)"
        echo "User service enabled on localhost only. Check the actual address with: journalctl --user -u boardduet -n 10"
    elif [[ $mode == --no-start ]]; then
        return
    elif [[ -n ${DISPLAY:-}${WAYLAND_DISPLAY:-} ]]; then
        nohup /usr/bin/boardduet </dev/null >/dev/null 2>&1 &
    else
        echo "No desktop detected. Start with: boardduet serve"
        return
    fi
    echo "BoardDuet default: http://127.0.0.1:29191/ (a free port is selected if busy)."
}

cleanup() {
    rm -rf "$tmp"
    if [[ -n ${stage:-} ]]; then
        if [[ -d "$stage/previous.app" && ! -e "$HOME/Applications/BoardDuet.app" ]]; then
            mv "$stage/previous.app" "$HOME/Applications/BoardDuet.app" || return
        fi
        rm -rf "$stage"
    fi
}

main() {
    mode=
    preview=0
    for option in "$@"; do
        case "$option" in
            --preview) preview=1 ;;
            --server|--no-start)
                [[ -z "$mode" ]] || fail "Choose only one of --server and --no-start."
                mode=$option ;;
            *) fail "Usage: bash install.sh [--preview] [--server|--no-start]" ;;
        esac
    done
    [[ $EUID != 0 ]] || fail "Run as your normal user, not root."
    os=$(uname -s)
    case "$os:$(uname -m)" in
        Darwin:arm64|Darwin:x86_64)
            [[ $mode != --server ]] || fail "--server is for Ubuntu."
            arch=$(uname -m)
            if [[ $(sysctl -n hw.optional.arm64 2>/dev/null || true) == 1 ]]; then arch=arm64; fi
            file="BoardDuet-macOS-$arch.zip"
            ;;
        Linux:x86_64)
            if [[ ! -x /usr/bin/python3 ]] || ! command -v apt-get >/dev/null; then
                fail "Ubuntu/Debian with system python3 required."
            fi
            file=BoardDuet-Linux-x86_64.deb
            ;;
        *) fail "Supported: macOS arm64/x86_64 and Ubuntu/Debian x86_64." ;;
    esac
    stage=
    tmp=$(mktemp -d)
    trap cleanup EXIT
    local api="https://api.github.com/repos/$repo/releases?per_page=100"
    if [[ -n ${BOARDDUET_API_TOKEN:-} ]]; then
        # Shared CI runners may exhaust the anonymous API quota. Never send a
        # credential to asset downloads, redirects or the installed program.
        printf 'Authorization: Bearer %s\n' "$BOARDDUET_API_TOKEN" |
            curl -q --proto '=https' -fsS --retry 3 --connect-timeout 20 -H @- "$api" -o "$tmp/releases.json"
        unset BOARDDUET_API_TOKEN
    else
        fetch "$api" "$tmp/releases.json"
    fi
    tag=$(candidates | awk '/^v[0-9]+\.[0-9]+\.[0-9]+$/{print substr($0,2)}' |
        LC_ALL=C sort -t. -k1,1n -k2,2n -k3,3n | tail -1)
    if [[ $preview == 1 ]]; then
        [[ -n "$tag" ]] || fail "No complete preview for $file"
        echo "WARNING: preview builds may be unstable." >&2
    else
        [[ -n "$tag" ]] || fail "No stable release for $file. To explicitly install a potentially unstable preview, add --preview."
    fi
    tag=v$tag
    base="https://github.com/$repo/releases/download/$tag"
    echo "Downloading BoardDuet $tag: $file"
    fetch "$base/SHA256SUMS" "$tmp/SHA256SUMS"
    expected=$(awk -v file="$file" '$2==file {print $1}' "$tmp/SHA256SUMS")
    [[ $expected =~ ^[0-9a-f]{64}$ ]] || fail "Missing or ambiguous checksum"
    fetch "$base/$file" "$tmp/$file"
    if [[ $os == Darwin ]]; then
        actual=$(shasum -a 256 < "$tmp/$file")
    else
        actual=$(sha256sum < "$tmp/$file")
    fi
    [[ ${actual%% *} == "$expected" ]] || fail "SHA-256 mismatch; not installed"
    echo "SHA-256 OK"
    if [[ $os == Darwin ]]; then install_mac; else install_linux; fi
}

main "$@"
