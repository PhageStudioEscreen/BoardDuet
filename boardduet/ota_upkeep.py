"""Space policy and explicit retirement of the last healthy upgrade's scratch data.

This file also runs over BoardDuet's fixed USB adapter on earlier compact systems.
No request contains paths, offsets, a key or a shell command.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import stat

import manifest
import preserve
import transaction as tx
import transfer
from storage import ID, TOTAL, directory, digest, encode, locked, read, require, sync

MIB = tx.MIB
PARTS = ("boot", "rootfs")
CACHE = ("verified.json", "boot.gz", "rootfs.gz", "boot.json", "rootfs.json")


def working_bytes(root):
    # Recovery copies each installed slot and all shared runtimes before
    # writing either partition. Budget logical size even for sparse files.
    extra = 0
    if root is not None:
        count = 0
        device = root.stat().st_dev
        for name in preserve.paths(root):
            stack = [root / name]
            while stack:
                node = stack.pop()
                st = node.lstat()
                count += 1
                require(count <= 8192 and st.st_uid == os.geteuid() and st.st_dev == device,
                        "BAD_PROFILE")
                if stat.S_ISDIR(st.st_mode):
                    stack.extend(node.iterdir())
                else:
                    require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, "BAD_PROFILE")
                extra += ((st.st_size + 4095) // 4096 + 1) * 4096
    return sum(tx.SIZES[k] for k in PARTS) + max(128 * MIB, extra + TOTAL + 8 * MIB)


def capacity(client, images=None, *, offline=False):
    # Online downloads replace their own cache in place. A USB import must fit
    # alongside the old cache until both incoming files have been verified.
    root = Path("/") if client.folder == tx.BASE else None
    needed = working_bytes(root) + transfer.RESERVE
    if images:
        for part in PARTS:
            n = images[part]["bytes"]
            path = client.folder / (part + ".gz")
            used = 0
            if not offline and transfer.size(path):
                used = path.lstat().st_blocks * 512
            needed += max(0, ((n + 4095) // 4096) * 4096 - used)
    available = shutil.disk_usage(client.folder).free
    return dict(free_mib=available // MIB, required_mib=(needed + MIB - 1) // MIB,
                missing_mib=(max(0, needed - available) + MIB - 1) // MIB)


def check_space(client, images=None, *, offline=False):
    require(not capacity(client, images, offline=offline)["missing_mib"], "NO_SPACE")


def decorate(client, row):
    if row.get("phase") not in ("available", "verified"):
        return row
    images = None
    if row["phase"] == "available":
        # Retain the exact per-part sizes in the private status record.
        sizes = row.get("download_bytes")
        if sizes:
            images = {k: {"bytes": sizes[k]} for k in PARTS}
        else:
            # On old firmware no per-part sizes were recorded. Do not
            # assume any file belongs to this download.
            images = {"boot": {"bytes": row["total"]}, "rootfs": {"bytes": 0}}
            return dict(row, **capacity(client, images, offline=True))
    result = dict(row, **capacity(client, images))
    if result["missing_mib"]:
        result["installable"] = False
    return result


def _inventory(path, device):
    """Bind the reviewed cleanup to these particular files, not only a version."""
    stack, stamps, allocated = [path], [], 0
    while stack:
        current = stack.pop()
        st = current.lstat()
        require(st.st_dev == device and st.st_uid == os.geteuid() and len(stamps) < 16384, "UNSAFE")
        if stat.S_ISDIR(st.st_mode):
            stack.extend(sorted(current.iterdir()))
        else:
            require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, "UNSAFE")
        stamps.append((str(current.relative_to(path)), st.st_ino, st.st_size, st.st_ctime_ns))
        allocated += st.st_blocks * 512
    return digest(encode(stamps)), allocated


@contextmanager
def reviewed(client, expected=None):
    import service
    folder = client.folder
    home = folder.parent / "backups"
    with locked(folder), tx.partition("misc") as fd, locked(home):
        job = tx.read_journal(fd)
        require(job and job["phase"] != "provisioned", "NO_PREVIOUS")
        require(job["phase"] == "healthy" and job["device"] == tx.identity()
                and job["target"] == client.current and ID.fullmatch(job["history"])
                and tx.chunk(fd, 32, tx.BCB) == bytes(32), "NOT_READY")
        with tx.partition("boot") as boot:
            seal = tx.seal(boot)
            require(all(tx.chunk(fd, 512, pos) == seal for pos in tx.SEALS), "BAD_BOOT")
        result = manifest.decode(read(folder / "result.json", 4096, private=True))
        require(result.get("status") == "healthy" and result.get("version") == client.current
                and result.get("history") == job["history"], "NOT_READY")
        require((home / "history-v1" / job["history"] / "manifest").is_file(), "BAD_BACKUP")
        history = service.Service(folder.parents[2], (tx.MEDIA / "device/cid").read_text().strip().lower())
        require(not history.pending(), "BUSY")
        record = history.store.verify(job["history"])
        require(record["protected"], "BAD_BACKUP")
        dev = directory(folder, private=True)
        require(dev == history.store.device, "UNSAFE")
        previous = folder / ("previous-" + job["history"])
        retired = folder / (".retired-" + job["history"])
        require(not (os.path.lexists(previous) and os.path.lexists(retired)), "UNSAFE")
        pending = os.path.lexists(retired)
        path = retired if pending else previous
        require(os.path.lexists(path), "NO_PREVIOUS")
        directory(path, private=True, device=dev)
        names = {p.name for p in path.iterdir()}
        allowed = {"profile", "boot.old", "rootfs.old"}
        require(names <= allowed and (pending or names == allowed), "BAD_BACKUP")
        if not pending:
            directory(path / "profile", private=True, device=dev)
            for part in PARTS:
                require(transfer.size(path / (part + ".old")) == tx.SIZES[part]
                        and manifest.HEX.fullmatch(job[part]), "BAD_BACKUP")
        tree, amount = _inventory(path, dev)
        cache = {}
        for name in CACHE:
            p = folder / name
            if os.path.lexists(p):
                transfer.size(p)
                st = p.lstat()
                require(st.st_dev == dev, "UNSAFE")
                cache[name] = [st.st_ino, st.st_size, st.st_ctime_ns]
                amount += st.st_blocks * 512
        token = history.store.token("retire-v1", [job, tree, cache, pending, record["id"]])
        require(expected is None or token == expected, "CHANGED")
        yield dict(token=token, source=job["source"], reclaim_mib=amount // MIB,
                   archivable=not pending, hashes={k: job[k] for k in PARTS}), path, retired, cache


def review(client):
    with reviewed(client) as (plan, *_):
        return plan


def release(client, token):
    require(isinstance(token, str) and manifest.HEX.fullmatch(token), "BAD_INPUT")
    with reviewed(client, token) as (_, path, retired, cache):
        # A rename commits the explicit choice. Power loss leaves a bounded,
        # identifiable directory; a fresh review can finish it, never auto-replay.
        if path != retired:
            path.rename(retired)
            sync(client.folder)
        for name in cache:
            (client.folder / name).unlink()
        client.save("idle")
        sync(client.folder)
        shutil.rmtree(retired)
        sync(client.folder)
        return dict(phase="idle", current=client.current, cleaned=True,
                    free_mib=shutil.disk_usage(client.folder).free // MIB)
