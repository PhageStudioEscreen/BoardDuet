"""Local management only. Official trust, downloads and installation belong to pgs-pkg."""
import re

from boardduet.core import require

ACTIONS = {
    "ui.device.official": set(),
    "ui.device.official.review": {"app", "version", "sha256", "publisher"},
    "ui.device.official.install": {"request_id", "accept"},
}
ERRORS = {"SOURCE_DISABLED", "NO_CATALOG", "CATALOG_NETWORK", "BAD_CATALOG", "DOWNLOAD_FAILED"}


def catalog(data, version, digest):
    """Expose only bounded, device-verified display fields, never an asset URL."""
    def check(condition):
        require(condition, "BAD_REPLY", "实机返回的官方应用目录无效")

    rows = data["items"]
    check(isinstance(rows, list) and len(rows) <= 96 and digest.fullmatch(data["publisher"]))
    items, seen = [], set()
    for row in rows:
        app = row["app"]
        check(re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,99}", app) and app != "menu" and app not in seen
              and isinstance(row["name"], str) and row["name"].isprintable() and 0 < len(row["name"]) <= 128
              and version.fullmatch(row["version"]) and not row["version"].endswith("-dev")
              and digest.fullmatch(row["sha256"]) and (row["current"] == "" or version.fullmatch(row["current"]))
              and type(row["update"]) is bool and type(row["older"]) is bool
              and not (row["update"] and row["older"])
              and type(row["size"]) is int and 0 < row["size"] <= 256*1024**2)
        seen.add(app)
        item = {key: row[key] for key in ("app", "name", "version", "sha256", "current", "size", "update", "older")}
        if row["current"].endswith("-dev"):
            saved = row["backup_current"]
            check(row.get("backup_only") is True and
                  (saved == "" or version.fullmatch(saved) and not saved.endswith("-dev")))
            item.update(backup_only=True, backup_current=saved)
        else:
            check("backup_only" not in row and "backup_current" not in row)
        items.append(item)
    return dict(items=items, publisher=data["publisher"])
