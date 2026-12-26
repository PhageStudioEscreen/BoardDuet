"""Exercise a real packaged helper against disposable installations (no GitHub or board)."""
import json
import os
import platform
import shutil
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from boardduet import updater
from boardduet.core import atomic_json, digest
from boardduet.updates import VERSION, asset_names
from rkctl_remote import Client
from scripts.build_native import OUT


def exercise(version, rollback):
    name = asset_names(sys.platform, platform.machine())[0]
    package = OUT / name
    checksum = digest(package)
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp).resolve()
        state = home / "state"
        state.mkdir()
        atomic_json(state / "board.json", {"board": "preserve-test"})
        source = home / name
        shutil.copyfile(package, source)
        target = updater.extract(source, home)
        exe = target / "Contents/MacOS/BoardDuet" if sys.platform == "darwin" else target
        work = Path(tempfile.mkdtemp(prefix=".boardduet-update-", dir=home))
        shutil.copyfile(package, work / name)
        candidate = updater.extract(work / name, work)
        atomic_json(work / "job.json", dict(target=str(target), exe=str(exe), state=str(state),
                    candidate=candidate.name, args=["serve", "--port", "0"], deb=False, managed=False,
                    package=name, checksum=checksum, previous=version, version="99.99.99" if rollback else version))
        with patch.object(sys, "executable", str(exe)), patch.dict(os.environ, HOME=str(home),
                USERPROFILE=str(home), RKCTL_HOME=str(state)):
            updater.launch_worker(work)
            (work / "go").touch()
        try:
            for _ in range(900):
                if (state / "update-result.json").exists():
                    break
                time.sleep(.1)
            result = json.loads((state / "update-result.json").read_text("utf-8"))
            assert result["status"] == ("rolled_back" if rollback else "updated"), result
            cfg = json.loads((state / "local.json").read_text("utf-8"))
            assert Client(cfg, True).call("doctor")["board"] == "preserve-test"
            print("Native update transaction:", result)
        finally:
            if (state / "local.json").exists():
                Client(json.loads((state / "local.json").read_text("utf-8")), True).call("service.stop")
                for _ in range(200):
                    if not (state / "local.json").exists():
                        break
                    time.sleep(.1)
            # Windows onefile stubs release their image lock after the service exits.
            time.sleep(1)


if __name__ == "__main__":
    for failure in (False, True):
        exercise((sys.argv[1] if len(sys.argv) > 1 else "") or VERSION, failure)
