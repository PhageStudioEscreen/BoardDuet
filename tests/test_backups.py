"""Loopback UI only. Optional integration with the actual SDK service in a disposable root."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from boardduet import backups
from boardduet.backend import Backend
from boardduet.core import Fault
from tests.fakes import FakeTools
from tests.fixtures import enroll, listener
from tests.test_workstation import request
from rkctl_remote import Client, ReplyError


def device_fixture(home):
    # The child reads only these synthetic files. Exercise the actual ADB pipe framing.
    root = home / "device"
    for folder in ("system", "apps", "cache", "backups"):
        (root / "userdata/pgs" / folder).mkdir(parents=True)
    for p in [root, *root.rglob("*")]:
        p.chmod(0o700)
    config = root / "userdata/pgs/system/settings.json"
    config.write_bytes(b'{"schema_version":1,"revision":1}')
    config.chmod(0o600)
    history = str(Path(os.environ["ESCREEN_TEST_HISTORY"]).resolve())
    script = home / "adb"
    script.write_text(f"""#!{sys.executable} -IB
import sys,json,os
from pathlib import Path
os.umask(0o077)
sys.path.insert(0,{history!r})
from service import run, result_error
root=Path({str(root)!r})
if sys.argv[1:]==["boot"]:
    run(root,"1"*32,boot=True)
else:
    assert sys.argv[1:]==["-s","ADB1","shell","-T","-e","none",{backups.COMMAND!r}]
    body=sys.stdin.buffer.readline(4097)
    assert body.endswith(b"\\n") and len(body)<=4096
    try:
        print(json.dumps(dict(ok=True,result=run(root,"1"*32,json.loads(body)))))
    except Exception as exc:
        print(json.dumps(dict(ok=False,error=result_error(exc))))
        sys.exit(1)
""")
    script.chmod(0o700)
    return script, config


class Backups(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.board = Backend(self.home, FakeTools())
        self.addCleanup(self.board.journal.db.close)
        self.board.cfg.update(adb="ADB1")
        self.params = dict(board=self.board.cfg["board"], adb="ADB1", op="list", before="")

    def test_owner_and_device_only(self):
        with listener(self.board) as server, patch.object(backups, "exchange") as exchange:
            port = server.server_port
            token = enroll(server)
            name = "ui.backups"
            self.assertFalse(request(port, name, params=self.params)["ok"])
            with self.assertRaises(ReplyError) as exc:
                Client(dict(port=port, token=server.secret), True).call(name, **self.params)
            self.assertEqual(exc.exception.response["code"], "DENIED")
            for bad, code in (
                ({"op": "boot"}, "BAD_INPUT"),
                ({"adb": "other"}, "TARGET_CHANGED"),
                ({"cmd": "touch unsafe"}, "BAD_INPUT"),
                ({"before": "../"}, "BAD_INPUT"),
            ):
                self.assertEqual(request(port, name, token, params=dict(self.params, **bad))["code"], code)
            self.board.active = "flash"
            self.assertEqual(request(port, name, token, params=self.params)["code"], "DEVICE_BUSY")
            exchange.assert_not_called()

    def test_bad_protocol_and_strict_fields(self):
        for changes in (
            dict(op="delete", id="1", confirm="1"),
            dict(op="create", name="n", groups=["/etc"]),
            dict(op="configure", token="a" * 64, days=[1], minute=True, keep=3, enabled=True),
        ):
            with self.assertRaises(Fault):
                backups.validate(dict(board="test", adb="ADB1", **changes))
        with (
            patch.object(backups, "exchange", return_value={"raw": "secret"}),
            self.assertRaises(Fault) as exc,
        ):
            backups.request(self.board, self.params)
        self.assertNotIn("secret", str(exc.exception))
        self.assertEqual(
            backups.public({"op": "queue"}, {"status": "queued", "raw": "secret"}), {"status": "queued"}
        )

    @unittest.skipUnless(
        sys.platform == "linux" and os.getenv("ESCREEN_TEST_HISTORY"), "optional device integration"
    )
    def test_adb_roundtrip(self):
        tool, conf = device_fixture(self.home)
        self.board.tools["adb"] = tool

        def call(op, **args):
            return backups.request(self.board, dict(board=self.board.cfg["board"], adb="ADB1", op=op, **args))

        cfg = call("list", before="")["schedule"]
        call("configure", enabled=True, minute=450, days=[2, 6], keep=5, token=cfg["token"])
        self.assertEqual(call("list", before="")["schedule"]["days"], [2, 6])
        entry = call("create", name="快照", groups=["system"])
        ident = entry["id"]
        self.assertEqual(call("verify", id=ident)["items"][0]["key"], "system")
        call("protect", id=ident, value=True)
        with self.assertRaises(Fault) as exc:
            call("delete", id=ident, confirm=ident)
        self.assertEqual(exc.exception.code, "PROTECTED")
        conf.write_bytes(b'{"schema_version":1,"revision":5}')
        view = call("preview", id=ident, index=0)
        call("queue", id=ident, index=0, confirm="system", token=view["token"])
        self.assertEqual(json.loads(conf.read_bytes())["revision"], 5)
        subprocess.run([tool, "boot"], check=True)
        self.assertEqual(json.loads(conf.read_bytes())["revision"], 1)
        state = call("list", before="")
        self.assertEqual(state["restore"]["status"], "restored")
        self.assertEqual([r["kind"] for r in state["rows"]], ["undo", "manual"])
