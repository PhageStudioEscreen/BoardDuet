"""Notices use the paired TLS capability, independently of board write access."""
import asyncio
import base64
import json
import struct
import unittest

from boardduet.core import ROOT, Fault
from boardduet.notices import MAX_IMAGE, MAX_NOTICES, Notices
from rkctl_remote import Client, ReplyError
from tests.fixtures import SSHFixture, listener
from tests.test_workstation import request


class NoticeContent(unittest.TestCase):
    def test_limits_and_raster_only(self):
        inbox = Notices()
        image = (ROOT / "docs/images/agent-notices.png").read_bytes()
        oversized = image[:16] + struct.pack(">II", 32768, 32768) + image[24:]
        for bad in [b"", b"<svg></svg>", b"file:///tmp/screenshot", image[:40], oversized, b"x"*(MAX_IMAGE+1)]:
            with self.assertRaises(Fault):
                inbox.publish("a", dict(image=base64.b64encode(bad).decode()))
        for params in [dict(text=""), dict(text="x"*2001), dict(title="x"*81, text="hi"),
                       dict(text="hello", command="reboot"), dict(image="!!"), dict(text="\u202eabc")]:
            with self.assertRaises(Fault):
                inbox.publish("a", params)
        self.assertFalse(inbox.head())
        receipt = inbox.publish("a", dict(image=base64.b64encode(image).decode()))
        self.assertEqual(inbox.image(receipt["id"]), (image, "image/png"))
        self.assertNotIn("image", inbox.messages()[0])
        for i in range(MAX_NOTICES):
            inbox.publish("b", dict(text=str(i)))
        self.assertEqual(len(inbox.messages()), MAX_NOTICES)
        with self.assertRaises(Fault):
            inbox.image(receipt["id"])
        with self.assertRaises(Fault):
            inbox.clear(receipt["id"])
        inbox.clear(inbox.head())
        self.assertFalse(inbox.messages())


class PairedNotices(SSHFixture):
    async def test_only_paired_cli_sends_only_manager_reads(self):
        self.link.dispatch("link.pair", self.cfg)
        await self.wait("online")
        profile = json.loads((self.home / ".config/rkctl/client.json").read_text())
        board = self.b.cfg["board"]
        agent = Client(profile, board=board, session="build-test")
        self.assertTrue((await asyncio.to_thread(agent.call, "doctor"))["result"]["can_notify"])
        with self.assertRaises(ReplyError):
            await asyncio.to_thread(agent.call, "notify", board="other", text="wrong")
        with self.assertRaises(ReplyError):
            await asyncio.to_thread(Client(dict(profile, token="bad")).call, "notify", board=board, text="wrong")
        msg = "已构建。请核对界面。"
        result = await asyncio.to_thread(agent.call, "notify", text=msg)
        for action in ("notices.list", "notices.clear", "notices.image", "adb.reboot", "program.list",
                       "program.request", "program.open", "program.invoke", "program.approve", "program.revoke"):
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(agent.call, action)
        self.assertNotIn(msg, str((await asyncio.to_thread(agent.call, "events"))["result"]))
        self.assertNotIn("notice_head", (await asyncio.to_thread(agent.call, "doctor"))["result"])
        self.assertFalse(self.b.cfg["agent_control"])
        self.assertFalse(self.b.pending)
        self.assertFalse(list(self.b.storage.root.iterdir()))
        guest = self.link.dispatch("link.code", {})["code"]
        for action in ("notify", "notices.list", "notices.image", "notices.clear"):
            r = await asyncio.to_thread(request, self.cfg["web"], action, guest, params=dict(board=board, text="hi"))
            self.assertEqual(r["code"], "DENIED")
        with listener(self.b) as srv:
            pw = self.ssh.password
            token = await asyncio.to_thread(srv.auth.unlock, "127.0.0.1", dict(password=pw, confirm=pw, setup=True))
            def call(action, **params):
                return request(srv.server_port, action, token, params=dict(board=board, **params))
            self.assertEqual(call("notify", text="from web")["code"], "DENIED")
            self.assertFalse(request(srv.server_port, "notices.list", params=dict(board=board))["ok"])
            self.assertEqual(call("doctor")["result"]["notice_head"], result["result"]["id"])
            self.assertEqual(call("notices.list")["result"][0]["text"], msg)
            self.b.configure({"adb": "new-board"})
            self.assertEqual(call("notices.list")["result"], [])
            await asyncio.to_thread(agent.call, "notify", text="after binding")
            self.link.dispatch("link.revoke", {})
            self.assertEqual(call("notices.list")["result"], [])
