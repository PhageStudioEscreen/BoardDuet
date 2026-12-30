"""A local signed-in user can manage the bound screen without SSH or a grant."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from boardduet import deployment
from boardduet.backend import Backend
from boardduet.core import Fault
from boardduet.device_apps import DeviceApps
from rkctl_remote import Client, ReplyError
from tests.fakes import FakeTools
from tests.fixtures import enroll, listener
from tests.test_workstation import request


class Installed(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.board = Backend(Path(folder), FakeTools())
        self.addCleanup(self.board.journal.db.close)
        self.addCleanup(self.board.programs.clear)
        self.base = dict(board="desk", adb="ADB1")
        self.board.cfg.update(self.base)
        self.server = self.enterContext(listener(self.board))
        self.server.device_apps = DeviceApps(self.board)
        self.token = enroll(self.server)
        self.item = dict(app="clock", name="时钟", version="1.0.1", source="lab", system=False)
        self.review = dict(self.base, app="clock", version="1.0.1", source="lab", system=False)
        self.commands = []
        self.enterContext(patch("boardduet.deployment.exchange", side_effect=self.exchange))

    def exchange(self, tool, target, command):
        self.assertEqual(target, "ADB1")
        self.commands.append(command)
        if command["action"] == "inventory":
            return dict(items=[dict(self.item, pick="launch:clock", uninstall="uninstall:clock",
                                   author="Lin", description="查看时间")], skipped=0)
        self.assertEqual(command["pick"], "uninstall:clock")
        if command["action"] == "plan":
            return dict(self.item, current="1.0.1", token="a"*64, pick=command["pick"], risks=["remove_app"])
        self.assertEqual(command, dict(action="apply", token="a"*64, accept=["remove_app"], pick="uninstall:clock"))
        return dict(token=command["token"], version="1.0.1", verified="removed")

    def api(self, action, params, token=None):
        return request(self.server.server_port, "ui.device."+action, token or self.token, params=params)

    def test_local_owner_no_compiler_or_program(self):
        self.assertFalse(self.board.programs.grants or self.server.stations.direct)
        rows = self.api("apps", self.base)["result"]["items"]
        self.assertEqual(rows[0]["author"], "Lin")
        review = self.api("review", self.review)["result"]
        self.assertNotIn("token", review)
        selected = dict(self.base, request_id=review["request_id"], accept=review["risks"])
        self.assertEqual(self.api("uninstall", dict(selected, accept=[]))["code"], "CONFIRM_REQUIRED")
        self.assertEqual(self.api("uninstall", selected, enroll(self.server))["code"], "STALE_REQUEST")
        self.assertEqual([r["action"] for r in self.commands], ["inventory", "plan"])
        self.assertTrue(self.api("uninstall", selected)["ok"])
        worker = self.board.programs.worker
        if worker:
            worker.join(2)
        with self.board.gate:
            self.assertIsNone(self.board.programs.worker)
        self.assertEqual(self.api("uninstall", selected)["result"]["verified"], "removed")
        self.assertEqual([r["action"] for r in self.commands], ["inventory", "plan", "apply"])
        history = self.board.journal.app_receipts("desk", "ADB1")
        self.assertEqual([(row["action"], row["verified"]) for row in history], [("uninstall", "removed")])
        self.assertFalse(self.board.programs.grants)

    def test_manager_only_binding_and_stale_reviews(self):
        local = Client(dict(port=self.server.server_port, token=self.server.secret), True, "desk")
        for action in ("apps", "review", "uninstall", "restore.review", "restore", "official", "official.review", "official.install"):
            with self.assertRaises(ReplyError) as denied:
                local.call("ui.device."+action, adb="ADB1")
            self.assertEqual(denied.exception.response["code"], "DENIED")
        for bad in (dict(app="../other"),dict(app="menu"),dict(pick="install:other"),dict(adb="ADB2")):
            self.assertFalse(self.api("review",dict(self.review,**bad))["ok"])
        self.assertFalse(self.commands)
        for bad in (dict(version="1.0.0"),dict(source="other"),dict(system=True)):
            self.assertEqual(self.api("review",dict(self.review,**bad))["code"],"PLAN_CHANGED")
        info = self.api("review",self.review)["result"]
        args = dict(self.base, request_id=info["request_id"], accept=info["risks"])
        self.board.cfg["adb"]="ADB2"
        self.assertEqual(self.api("uninstall",args)["code"],"TARGET_CHANGED")
        self.board.cfg["adb"]="ADB1"
        with patch("boardduet.device_apps.time.monotonic", return_value=time.monotonic()+301):
            self.assertEqual(self.api("uninstall",args)["code"],"STALE_REQUEST")
        self.assertNotIn("apply",[r["action"] for r in self.commands])

    def test_restore_is_bound_to_both_versions_and_cannot_confirm_uninstall(self):
        original = dict(version="0.9.9", source="builtin")
        row = dict(app="clock",version="1.0.1-dev",source="lab",name="时钟",pick="launch:clock",
                   original=original, restore="restore:clock")
        self.assertEqual(deployment.validate(dict(items=[row], skipped=0))["items"][0]["original"], original)
        for bad in (dict(uninstall="uninstall:clock"),dict(version="1.0.0"),dict(original=dict(original,version="1.0.0-dev"))):
            with self.assertRaises(Fault):
                deployment.validate(dict(items=[dict(row,**bad)], skipped=0))
        params = dict(self.base, app="clock", version="1.0.1-dev", original=original)
        plan = dict(original, app="clock", current="1.0.1-dev", pick="restore:clock", name="时钟",
                    token="a"*64, risks=["downgrade"])
        def exchange(tool, target, req):
            self.assertEqual(req["pick"], "restore:clock")
            if req["action"]=="plan":
                return plan
            self.assertEqual(req["accept"], ["downgrade"])
            return dict(version="0.9.9",token=plan["token"],verified="restored")
        with patch("boardduet.deployment.exchange",side_effect=exchange):
            for change in (dict(version="other"),dict(original=dict(original,source="different"))):
                self.assertEqual(self.api("restore.review",dict(params,**change))["code"],"PLAN_CHANGED")
            review = self.api("restore.review",params)["result"]
            commit = dict(self.base,request_id=review["request_id"],accept=review["risks"])
            self.assertEqual(self.api("uninstall",commit)["code"],"STALE_REQUEST")
            self.assertEqual(self.api("restore",dict(commit,accept=[]))["code"],"CONFIRM_REQUIRED")
            self.assertTrue(self.api("restore",commit)["ok"])
            worker = self.board.programs.worker
            if worker:
                worker.join(2)
            with self.board.gate:
                self.assertIsNone(self.board.programs.worker)
            self.assertEqual(self.api("restore",commit)["result"]["verified"], "restored")
            self.assertFalse(self.board.programs.grants)

    def test_inventory_fields_and_legacy_fallback(self):
        row = dict(self.item, pick="launch:clock", uninstall="uninstall:clock", author="Lin", other="SECRET")
        data = dict(items=[row], skipped=0)
        result = deployment.validate(data, inventory=True)["items"][0]
        self.assertNotIn("other", result)
        for items in ([row,row], [dict(row,pick="rollback:clock")], [dict(row,author="bad\ntext")],
                      [dict(row,app="menu",pick="launch:menu")], [dict(row,uninstall="uninstall:other")]):
            with self.assertRaises(Fault):
                deployment.validate(dict(items=items, skipped=0), inventory=True)
        old = dict(items=[result,dict(result,pick="rollback:clock"),dict(result,pick="install:"+"c"*64)], skipped=1)
        with patch("boardduet.deployment.exchange",side_effect=[Fault("BAD_SELECTION","legacy"),old]):
            reply = self.api("apps",self.base)["result"]
            self.assertTrue(reply["legacy"])
            self.assertEqual(reply["items"],[result])

    def test_official_listing_confirmation_and_receipt_are_local_only(self):
        from boardduet import official_apps
        item = dict(app="clock", name="时钟", version="1.2.0", current="2.0.0-dev",
                    backup_current="1.0.0", backup_only=True, size=100, sha256="a"*64, update=True, older=False)
        signed = dict(items=[item], publisher="b"*64)
        plan = dict(item, pick="install:"+item["sha256"], token="f"*64, publisher=signed["publisher"],
                    risks=["replace_release"], source="official", install_runtime=False, required=2048,
                    core="libpgs_core_0123456789abcdef.so.0.1.1")
        def official(tool, target, req):
            self.commands.append(req["action"])
            if req["action"] == "official-list":
                return official_apps.catalog(signed, deployment.VERSION, deployment.HEX)
            self.assertEqual(req["pick"], plan["pick"])
            if req["action"] == "official-prepare":
                return deployment.validate(plan, req["pick"])
            self.assertEqual(req, dict(action="official-apply", accept=plan["risks"],
                                       pick=plan["pick"], token=plan["token"]))
            return dict(token=plan["token"], version=plan["version"], verified="backed_up")
        with patch("boardduet.deployment.exchange", side_effect=official):
            self.assertFalse(self.api("official", dict(self.base,url="https://other.invalid"))["ok"])
            self.assertEqual(self.api("official", self.base)["result"], signed)
            params = dict(self.base, app="clock", version=item["version"], sha256=item["sha256"], publisher="b"*64)
            for diff in (dict(publisher="c"*64), dict(app="other"),dict(version="7.0.1")):
                self.assertEqual(self.api("official.review",dict(params,**diff))["code"],"PLAN_CHANGED")
            review = self.api("official.review",params)["result"]
            self.assertNotIn("token",review)
            self.assertTrue(review["backup_only"])
            commit = dict(self.base, request_id=review["request_id"], accept=review["risks"])
            self.assertEqual(self.api("uninstall",commit)["code"],"STALE_REQUEST")
            self.assertEqual(self.api("official.install",commit,enroll(self.server))["code"],"STALE_REQUEST")
            self.assertEqual(self.api("official.install",dict(commit,accept=[]))["code"],"CONFIRM_REQUIRED")
            self.assertNotIn("official-apply",self.commands)
            self.assertTrue(self.api("official.install",commit)["ok"])
            worker = self.board.programs.worker
            if worker:
                worker.join(2)
            self.assertEqual(self.api("official.install",commit)["result"]["verified"],"backed_up")
            self.assertEqual(self.commands.count("official-apply"),1)
            self.assertEqual(self.board.journal.app_receipts("desk","ADB1")[0]["action"],"backup")
            self.assertFalse(self.board.programs.grants or self.server.stations.direct)
        for update in (dict(app="menu"),dict(version="1.2.0-dev"),dict(backup_only=False),dict(size=-1)):
            with self.assertRaises(Fault):
                official_apps.catalog(dict(signed,items=[dict(item,**update)]),deployment.VERSION,deployment.HEX)

    def test_official_binding_change_during_download_discards_review(self):
        def replace(tool,target,command):
            self.board.cfg["adb"]="ADB2"
            return dict()
        with patch("boardduet.deployment.exchange",side_effect=replace):
            args=dict(self.base,app="clock",version="1.0.0",sha256="1"*64,publisher="2"*64)
            self.assertEqual(self.api("official.review",args)["code"],"TARGET_CHANGED")
            self.assertFalse(self.server.device_apps.reviews)
