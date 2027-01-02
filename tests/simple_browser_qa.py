"""Playwright regression with a disposable maintenance-only listener and no USB."""

from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from playwright.async_api import async_playwright
from boardduet.backend import Backend
from boardduet.core import Fault
from tests.test_simple import USB, fixture
from tests.fixtures import listener


class SimpleBrowser(unittest.IsolatedAsyncioTestCase):
    async def test_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = Backend(Path(tmp), USB())
            self.addCleanup(b.journal.db.close)
            if os.getenv("ESCREEN_TEST_HISTORY"):
                from tests.test_backups import device_fixture

                b.tools["adb"], _ = device_fixture(Path(tmp))
            board = fixture()
            calls = []

            def invoke(tool, serial, op, device="", params=None):
                calls.append(op)
                if op == "info":
                    return board
                if op == "network":
                    return dict(
                        route=False, epoch=1800000000 if "syncClock" in calls else 500, hub_unstable=True
                    )
                if op == "syncClock":
                    return dict(verified="clock")
                if op == "ota":
                    if params["op"] == "storage":
                        return dict(token="d" * 64, source="0.9.2", archivable=True, reclaim_mib=1593)
                    if params["op"] == "release":
                        self.assertEqual(params["token"], "d" * 64)
                        calls.append("released")
                        return dict(phase="idle", current="0.9.3", free_mib=2013, cleaned=True)
                    if "low_space" in calls:
                        return dict(phase="verified", version="0.9.4", total=123456, installable=False,
                                    free_mib=420, required_mib=1664, missing_mib=1244, token="c" * 64)
                    if params["op"] == "status" and "bad_media" in calls:
                        return dict(phase="verified", installable=True, version="0.9.5",
                                    token="8d5244070d91b7830c362c04510e32198f77cfb96c7eeab23a71df69912d4ce9")
                    if params["op"]=="status" and "syncClock" in calls:
                        raise Fault("UPDATE_FAILED","上次未校时")
                    return (
                        dict(
                            phase="available",
                            total=123456,
                            version="0.9.4",
                            notes="测试目录",
                            token="c" * 64,
                        )
                        if params["op"] == "check"
                        else dict(phase="idle")
                    )
                if op == "catalog":
                    if not params["source"]:
                        return [
                            dict(id="official", name="官方", enabled=True),
                            dict(id="lab", name="测试源", enabled=True),
                        ]
                    return dict(
                        items=[
                            dict(
                                app="clock",
                                name="时钟",
                                version="0.1.2",
                                current="0.1.1",
                                same=False,
                                sha256="b" * 64,
                                source=params["source"],
                            )
                        ],
                        publisher="a" * 64,
                    )
                if op == "offer":
                    return dict(
                        id="clock", installed="0.1.1", state_token="f" * 64, risks=["unofficial"], **params
                    )
                if op == "apply":
                    return dict(verified="installed", sha256="b" * 64)
                raise AssertionError(op)

            with listener(b) as s, patch("boardduet.simple_transport.exchange", invoke):
                s.device_apps.inventory = lambda target: dict(
                    items=[
                        dict(
                            app="clock",
                            name="时钟",
                            version="0.1.1",
                            source="lab",
                            uninstall="uninstall:clock",
                        )
                    ],
                    skipped=0,
                )
                async with async_playwright() as pw:
                    browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(
                        executable_path=os.getenv("RK_BROWSER_PATH")
                    )
                    page = await browser.new_page(viewport={"width": 1152, "height": 768})
                    page.set_default_timeout(5100)
                    errors = []
                    urls = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.on("request", lambda r: urls.append(r.url))

                    async def shot(name):
                        if os.getenv("BD_SIMPLE_SHOTS"):
                            await page.screenshot(
                                path=str(Path(os.environ["BD_SIMPLE_SHOTS"]) / (name + ".png"))
                            )

                    await page.goto(s.launch_url())
                    await page.wait_for_selector("#modeEntry[open]")
                    await shot("entry")
                    await page.click("#simpleEntry")
                    await page.wait_for_selector("#connected.up")
                    await page.wait_for_selector("#syncClock:visible")
                    await shot("system")
                    await page.click("#syncClock")
                    await page.wait_for_selector("#review[open]")
                    await page.keyboard.press("Escape")
                    self.assertNotIn("syncClock", calls)
                    await page.click("#syncClock")
                    await page.click("#approve")
                    await page.wait_for_selector("#feedback:has-text('已核对键盘时间')")
                    self.assertFalse(await page.is_visible("#syncClock"))
                    self.assertIn("上次更新检查未完成",await page.inner_text("#releaseTitle"))
                    self.assertFalse(any(v.endswith(("/unlock", "/v1")) for v in urls), urls)
                    self.assertTrue(s.auth.setup)
                    calls.append("bad_media")
                    await page.click("#refresh")
                    await page.wait_for_selector('#releaseTitle:has-text("已知问题")')
                    self.assertIn("缺少驱动", await page.inner_text("#releaseText"))
                    self.assertEqual(await page.inner_text("#check"), "重新检查")
                    self.assertTrue(await page.is_visible("#connected.up"))
                    calls.remove("bad_media")
                    calls.append("low_space")
                    await page.click("#refresh")
                    await page.wait_for_selector('#releaseText:has-text("1244 MiB")')
                    self.assertEqual(await page.inner_text("#check"), "重新检查")
                    await page.click("#archivePrevious")
                    await page.wait_for_selector('#review[open] #reviewBody:has-text("0.9.2")')
                    await page.keyboard.press("Escape")
                    await page.click("#releaseSpace")
                    await page.wait_for_selector('#review[open] #reviewBody:has-text("1593 MiB")')
                    self.assertTrue(await page.is_disabled("#approve"))
                    await page.keyboard.press("Escape")
                    self.assertNotIn("released", calls)
                    await page.click("#releaseSpace")
                    await page.check("#review[open] #reviewBody input[type=checkbox]")
                    await page.click("#approve")
                    await page.wait_for_selector('#feedback:has-text("2013 MiB")')
                    self.assertEqual(calls.count("released"), 1)
                    calls.remove("low_space")
                    await page.click("#check")
                    await page.wait_for_selector("#check:has-text('下载更新')")
                    await page.click('[data-pane="apps"]')
                    await page.wait_for_selector('#appRows button:has-text("卸载")')
                    await page.select_option("#source", "lab")
                    await page.wait_for_selector('#appRows button:has-text("更新")')
                    await shot("apps")
                    await page.click('#appRows button:has-text("更新")')
                    await page.wait_for_selector("#review[open]")
                    self.assertTrue(await page.is_disabled("#approve"))
                    await page.keyboard.press("Escape")
                    await page.wait_for_selector("#review:not([open])", state="attached")
                    self.assertNotIn("apply", calls)
                    await page.click('#appRows button:has-text("更新")')
                    await page.check("#review input")
                    await page.click("#approve")
                    await page.wait_for_selector('#feedback:has-text("安装完成")')
                    self.assertEqual(calls.count("apply"), 1)
                    await page.click('[data-pane="backup"]')
                    await shot("backup")
                    if os.getenv("ESCREEN_TEST_HISTORY"):
                        await page.click("#backupSettings")
                        await page.click('#backupButtons button:has-text("立即备份")')
                        await page.fill('input[aria-label="备份名称"]', "简易模式备份")
                        await page.click('#backupButtons button:has-text("确认备份")')
                        await page.wait_for_selector('#backupContent:has-text("简易模式备份")')
                        await page.click('#backupContent button:has-text("查看")')
                        await page.wait_for_selector('#backupContent:has-text("已通过校验")')
                        await page.keyboard.press("Escape")
                        await page.click("#export")
                        await page.wait_for_selector('#records:has-text("简易模式备份")')
                    await page.set_viewport_size({"width": 355, "height": 680})
                    await shot("mobile")
                    self.assertTrue(await page.evaluate("document.documentElement.scrollWidth<=innerWidth"))
                    board.update(fixture(True))
                    await page.click("#refresh")
                    await page.wait_for_selector('#deviceDesc:has-text("旧版系统")')
                    self.assertTrue(await page.is_disabled("#backupSettings"))
                    await page.click('[data-pane="system"]')
                    self.assertIn("首次升级", await page.inner_text("#route"))
                    self.assertIn("清空", await page.inner_text("#route"))
                    with (
                        patch("boardduet.simple_system.fetch"),
                        patch(
                            "boardduet.simple_system.verify_manifest",
                            return_value={"version": "0.9.5", "wipe_userdata": True},
                        ),
                        patch("boardduet.simple_system.upgrade") as apply,
                    ):
                        await page.click("#check")
                        await page.wait_for_selector("#review[open]")
                        self.assertIn("机内备份", await page.inner_text("#reviewBody"))
                        self.assertTrue(await page.is_disabled("#approve"))
                        await shot("usb-reset")
                        await page.check("#reviewBody input[type=checkbox]")
                        self.assertTrue(await page.is_enabled("#approve"))
                        self.assertIn("清空", await page.inner_text("#approve"))
                        await page.keyboard.press("Escape")
                        await page.wait_for_selector("#review:not([open])", state="attached")
                        apply.assert_not_called()
                        apply.side_effect = Fault("RESULT_UNKNOWN", "timeout")
                        await page.click("#check")
                        await page.check("#review[open] #reviewBody input[type=checkbox]")
                        await page.click("#approve")
                        await page.wait_for_selector('#feedback.bad:has-text("请勿重复刷写")')
                        self.assertIn("重新检测", await page.inner_text("#connected"))
                        self.assertNotIn("旧版系统", await page.inner_text("#deviceDesc"))
                        self.assertTrue(await page.is_disabled("#localFirmware"))
                        board.update(fixture())
                        await page.click("#refresh")
                        await page.wait_for_selector('#deviceDesc:has-text("0.9.3")')
                        apply.assert_called_once()
                    b.run.adb = "List of devices attached\n"
                    await page.click("#refresh")
                    await page.wait_for_selector("#feedback.bad")
                    self.assertTrue(await page.is_disabled("#check"))
                    await page.click('a[href="/#advanced"]')
                    await page.wait_for_selector("#login[open]")
                    await page.click("#backToModes")
                    await page.wait_for_selector("#modeEntry[open]")
                    await shot("mobile-entry")
                    self.assertFalse(errors, errors)
                    await browser.close()
