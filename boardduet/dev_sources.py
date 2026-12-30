"""Distribution-owned locations. Never take repository or registry URLs from the UI."""
import json
import re
from urllib.parse import urlsplit

from boardduet.core import ROOT, Fault, require

MANIFEST = ROOT/"environment/sources.json"
INVALID = "开发资源清单无效，请核对 BoardDuet 安装文件。"


def load():
    try:
        spec = json.loads(MANIFEST.read_text("utf8"))
        if isinstance(spec, dict) and spec.get("version") == 1:
            return spec
    except (OSError, ValueError):
        pass
    # A broken distribution manifest must not make existing checkouts,
    # the bundled Docker recipe or the keyboard unavailable.
    return {}


def checkout():
    spec = load()
    try:
        modules = spec["submodules"]
        require(spec["version"] == 1 and set(modules) == {"lvgl", "modules/cherryrb"}
                and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]{0,119}", spec["branch"])
                and ".." not in spec["branch"], "BAD_SOURCES", INVALID)
        for url in [spec["repository"], *modules.values()]:
            require(re.fullmatch(r"https://github\.com/[\w-]+/[\w.-]+\.git", url), "BAD_SOURCES", INVALID)
        return {k: spec[k] for k in ("repository", "branch", "submodules")}
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise Fault("BAD_SOURCES", INVALID) from exc


def image_reference(value):
    # A tag alone may be repointed. Only a pinned Linux release may replace the recipe.
    if isinstance(value, str) and re.fullmatch(
            r"[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?(?:/[a-z0-9][a-z0-9._-]*)+"
            r"(?::[\w.-]+)?@sha256:[a-f0-9]{64}", value):
        return value
    return None


def https_url(value):
    if not isinstance(value, str) or not value.isprintable():
        return False
    try:
        url = urlsplit(value)
        return (url.scheme == "https" and bool(url.hostname) and url.username is None
                and url.password is None and not url.fragment and url.port in (None, 443))
    except ValueError:
        return False


def sdk_version(spec):
    """Only expose a public release number, never a local manifest URL."""
    url = spec.get("url") if isinstance(spec, dict) else None
    if not isinstance(url, str):
        return ""
    match = re.fullmatch(r"https://github\.com/PhageStudioEscreen/sdk/releases/download/"
                         r"toolchain-v([0-9]+\.[0-9]+\.[0-9]+)/rk3506-sdk\.tar\.zst", url)
    return match[1] if match else ""
