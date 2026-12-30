"""Owner UI and real project listing; release actions are a capture-only fixture."""
import os
from pathlib import Path
from unittest.mock import patch
from playwright.async_api import async_playwright
from tests import browser_qa
from tests.fixtures import SSHFixture, listener
from tests.fakes import FakeTools


class PublishUI(SSHFixture):
    check_setup_dialog = browser_qa.Browser.check_setup_dialog
    open_workstation = browser_qa.Browser.open_workstation

    async def test_prepare_review_and_cancel(self):
        root = Path(os.environ["ESCREEN_TEST_CLI"]).resolve(strict=True).parents[1]
        self.b.run = FakeTools()
        calls, errors = [], []
        def release(p,login,session):
            calls.append(p["op"])
            self.assertTrue(p["confirm"])
            repo="TestUser/escreen-pomodoro"
            if p["op"]=="publish":
                self.assertEqual(p["ticket"], "f"*32)
                return dict(repo=repo,tag="v0.1.4")
            self.assertEqual(p["app"],"pomodoro")
            return dict(online=p["online"],repo=repo,tag="v0.1.4",ticket="f"*32,create=True,
                        folder="/example/export",fingerprint="a"*64,files={"index.json":"c"*64})
        async with async_playwright() as pw:
            browser=await getattr(pw,os.getenv("RK_BROWSER","chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch.object(service.publisher,"request",side_effect=release):
                service.development.request(dict(op="select",mode="local",folder=str(root),trust=True))
                page=await browser.new_page(viewport={"width":1330,"height":780})
                page.on("pageerror",lambda exc:errors.append(str(exc)))
                page.set_default_timeout(8500)
                await self.open_workstation(page,service)
                await page.click('#appNodes [data-id="pomodoro"]')
                await page.click("#treePublish")
                await page.click('#publishNext:has-text("准备发布")')
                await page.wait_for_selector('#publishNext:has-text("确认公开发布")')
                self.assertEqual(calls,["prepare"])
                self.assertIn("TestUser/escreen-pomodoro",await page.inner_text("#publishFacts"))
                await page.click("#publishClose")
                self.assertNotIn("publish",calls)
                await page.click("#treePublish")
                await page.check('#publishChoices input[value="offline"]')
                await page.click('#publishNext:has-text("导出安装包")')
                await page.wait_for_selector('#publishMessage:has-text("已导出")')
                await page.click("#publishClose")
                await page.click("#treePublish")
                await page.click('#publishNext:has-text("准备发布")')
                await page.click('#publishNext:has-text("确认公开发布")')
                await page.wait_for_selector('#publishMessage:has-text("已发布")')
                self.assertEqual(calls.count("publish"),1)
                await page.set_viewport_size({"width":390,"height":720})
                await page.click("#publishMore summary")
                self.assertTrue(await page.locator("#publishDialog").evaluate("e=>e.scrollWidth<=e.clientWidth"))
                await page.click("#publishClose")
                self.assertFalse(errors,errors)
            await browser.close()
