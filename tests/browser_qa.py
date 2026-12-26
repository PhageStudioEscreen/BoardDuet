"""Optional Playwright smoke test. No real SSH account, serial port or board required."""
import asyncio
import os
import secrets
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright

from tests.fakes import PARAMETER, FakeTools
from tests.fixtures import SSHFixture, listener


class Browser(SSHFixture):
    async def check_setup_dialog(self, page):
        await page.wait_for_selector("#login[open] #confirmPassword")
        form = page.locator("#loginForm")
        self.assertEqual(await form.locator("input:visible").count(), 2)
        self.assertEqual(await form.locator('input[type="password"]:visible').count(), 2)
        self.assertEqual((await form.inner_text()).strip(), "确认")
        self.assertEqual(await form.locator("button:visible").count(), 1)
        self.assertTrue(await page.is_visible("#passcode:focus"))
        self.assertFalse(await page.is_visible("main"))

    async def open_workstation(self, page, service):
        password = self.cfg["password"] + "-ui"
        setup = service.auth.setup
        await page.goto(service.launch_url())
        await page.wait_for_selector("#login[open]")
        if setup:
            await self.check_setup_dialog(page)
            await page.fill("#confirmPassword", password)
        await page.fill("#passcode", password)
        await page.click("#loginForm button")
        await page.wait_for_selector("#channels .channel")

    async def test_usb_setup_hints(self):
        self.b.run = fake = FakeTools()
        fake.adb = fake.fb = fake.ld = ""
        status = self.b.status
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            for system, hint in (("darwin", "macOS 无需额外 ADB 驱动"), ("linux", "plugdev"),
                                 ("win32", "DriverInstall.exe")):
                with self.subTest(system=system), listener(self.b) as service, patch.object(
                        self.b, "status", side_effect=lambda remote: dict(status(remote), system=system)):
                    page = await browser.new_page()
                    page.set_default_timeout(8000)
                    await self.open_workstation(page, service)
                    await page.click("#detect")
                    await page.wait_for_selector("#toast:has-text('未发现 ADB')")
                    await page.click("#settings")
                    await page.wait_for_selector("#toolDetails[open] #usbSupport")
                    self.assertIn(hint, await page.inner_text("#usbSupport"))
                    await page.close()
            await browser.close()

    async def test_release_check(self):
        update = {"latest": "9.0.0", "newer": True, "downloads": [
            {"name": "BoardDuet-Windows-x86_64.exe",
             "url": "https://github.com/PhageStudioEscreen/BoardDuet/releases/download/v9.0.0/BoardDuet-Windows-x86_64.exe"}]}
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch("boardduet.server.check_update", return_value=update) as check:
                page = await browser.new_page()
                page.set_default_timeout(8000)
                await self.open_workstation(page, service)
                check.assert_not_called()
                await page.click("#settings")
                await page.click("#updates summary")
                await page.click("#checkUpdate")
                await page.wait_for_selector("#updateLinks a")
                self.assertEqual(await page.get_attribute("#updateLinks a", "href"), update["downloads"][0]["url"])
                self.assertIn("9.0.0", await page.inner_text("#newVersion"))
                await page.check("#autoUpdate")
                await page.reload()
                await page.wait_for_selector("#channels .channel")
                check.assert_called_once_with()
                await page.evaluate("localStorage.removeItem('boardduet-last-check')")
                await page.reload()
                await page.wait_for_selector("#settings.hasUpdate")
                self.assertEqual(check.call_count, 2)
            await browser.close()

    async def test_preview_requires_explicit_consent(self):
        preview = {"latest": "9.1.0", "newer": True, "downloads": [
            {"name": "test.zip", "url": "https://github.com/PhageStudioEscreen/BoardDuet/releases"}]}
        update = dict(newer=False, latest="0.9.1", downloads=[], preview=preview, installer="test.zip")
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch("boardduet.server.check_update", return_value=update), \
                    patch("boardduet.updater.begin", side_effect=ValueError("offline test")) as install:
                page = await browser.new_page()
                page.set_default_timeout(8000)
                await self.open_workstation(page, service)
                await page.click("#settings")
                await page.click("#updates summary")
                await page.click("#checkUpdate")
                await page.wait_for_selector("#previewNotice:visible")
                self.assertIn("不稳定", await page.inner_text("#previewNotice"))
                self.assertEqual(await page.input_value("#updateChannel"), "stable")
                self.assertFalse(await page.is_visible("#applyUpdate"))
                self.assertFalse(await page.is_visible("#updateLinks"))
                await page.select_option("#updateChannel", "preview")
                page.once("dialog", lambda d: d.dismiss())
                await page.click("#applyUpdate")
                install.assert_not_called()
                page.once("dialog", lambda d: d.accept())
                await page.click("#applyUpdate")
                await page.wait_for_selector("#updateStatus:has-text('offline test')")
                args = install.call_args.args[1]
                self.assertTrue(args["accept_preview"])
                self.assertEqual((args["channel"], args["version"]), ("preview", "9.1.0"))
            await browser.close()

    async def test_setup_retry_and_stale_tab(self):
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page(viewport={"width": 375, "height": 667})
                other = await browser.new_page()
                password = secrets.token_urlsafe(18)
                for tab in (page, other):
                    tab.set_default_timeout(8000)
                    await tab.goto(service.launch_url())
                    await self.check_setup_dialog(tab)
                    await tab.fill("#passcode", password)
                    await tab.fill("#confirmPassword", password)

                release = asyncio.Event()
                requests = []

                async def interrupt(route):
                    requests.append(route.request.url)
                    await release.wait()
                    await route.abort()

                await page.route("**/unlock", interrupt)
                async with page.expect_request("**/unlock"):
                    await page.click("#loginSubmit")
                self.assertTrue(await page.is_disabled("#loginSubmit"))
                self.assertFalse(await page.is_editable("#passcode"))
                await page.locator("#loginForm").evaluate("form => form.requestSubmit()")
                release.set()
                await page.wait_for_selector("#loginError")
                self.assertEqual(len(requests), 1)
                self.assertTrue(await page.is_enabled("#loginSubmit"))
                self.assertEqual(await page.input_value("#passcode"), password)
                self.assertEqual(await page.input_value("#confirmPassword"), password)
                await page.unroute("**/unlock")
                start = await page.evaluate("performance.timeOrigin")
                await page.click("#loginSubmit")
                await page.wait_for_selector("#channels .channel")
                self.assertEqual(await page.evaluate("performance.timeOrigin"), start)

                await other.click("#loginSubmit")
                await other.wait_for_selector("#loginError")
                self.assertFalse(await other.is_visible("#confirmPassword"))
                self.assertEqual(await other.input_value("#passcode"), "")
                self.assertEqual(await other.inner_text("#loginSubmit"), "登录")
                await other.fill("#passcode", password)
                await other.keyboard.press("Enter")
                await other.wait_for_selector("#channels .channel")
            await browser.close()

    @unittest.skipUnless(sys.platform == "linux", "Linux login")
    async def test_lan_setup_and_direct_login(self):
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            # The alternate loopback address exercises LAN TLS, not the developer's proxy.
            env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"), env=env)
            with listener(self.b, listen="0.0.0.0") as service:
                password = "RK 工作台 " + secrets.token_urlsafe(18)
                url = f"https://127.0.0.2:{service.server_port}/"
                page = await browser.new_page(ignore_https_errors=True)
                page.set_default_timeout(8000)
                await page.goto(url)
                await self.check_setup_dialog(page)
                await page.fill("#passcode", "short")
                await page.keyboard.press("Enter")
                self.assertTrue(await page.is_visible('#passcode:focus[aria-invalid="true"]'))
                self.assertIn("8 个字符", await page.inner_text("#loginError"))
                await page.fill("#passcode", password)
                await page.keyboard.press("Enter")
                self.assertTrue(await page.is_visible("#confirmPassword:focus"))
                self.assertFalse(await page.is_visible("#loginError"))
                await page.fill("#confirmPassword", password + "!")
                await page.click("#loginForm button")
                await page.locator("#loginError").get_by_text("不一致", exact=False).wait_for()
                self.assertTrue(service.auth.setup)
                self.assertEqual(await page.input_value("#passcode"), password)
                self.assertTrue(await page.is_visible('#confirmPassword:focus[aria-invalid="true"]'))
                await page.keyboard.insert_text(password)
                self.assertFalse(await page.is_visible("#loginError"))
                await page.keyboard.press("Enter")
                await page.wait_for_selector("#channels .channel")
                self.assertFalse(service.auth.setup)
                self.assertEqual(await page.input_value("#passcode"), "")
                self.assertEqual(await page.input_value("#confirmPassword"), "")
                await page.click("#logout")
                await page.wait_for_selector("#login[open]")
                for address in ["http://127.0.0.1", "https://127.0.0.2"]:
                    page = await browser.new_page(ignore_https_errors=True)
                    page.set_default_timeout(8000)
                    url = f"{address}:{service.server_port}/"
                    await page.goto(url)
                    await page.wait_for_selector("#login[open]")
                    self.assertEqual(await page.locator("#loginForm input:visible").count(), 1)
                    self.assertFalse(await page.is_visible("#confirmPassword"))
                    await page.fill("#passcode", "not-the-password")
                    await page.click("#loginForm button")
                    await page.locator("#loginError").get_by_text("不正确", exact=False).wait_for()
                    self.assertTrue(await page.is_visible("#passcode:focus"))
                    self.assertEqual(await page.input_value("#passcode"), "")
                    await page.fill("#passcode", password)
                    await page.keyboard.press("Enter")
                    await page.wait_for_selector("#channels .channel")
                    self.assertNotIn(password, await page.evaluate("JSON.stringify(sessionStorage)+JSON.stringify(localStorage)"))
                    self.b.journal.add("serial", "LOGGED_IN")
                    await page.get_by_text("LOGGED_IN", exact=False).first.wait_for()
                    await page.reload()
                    await page.wait_for_selector("#channels .channel")
                    await page.click("#logout")
                    await page.wait_for_selector("#login[open]")
                    await page.evaluate("""() => {
                      sessionStorage.setItem('rk-local','expired');
                      sessionStorage.setItem('rk-station','server-offline');
                    }""")
                    await page.reload()
                    await page.wait_for_selector("#login[open]")
                    self.assertIn("过期", await page.inner_text("#loginError"))
                    self.assertFalse(await page.is_visible("#unavailable"))
                    self.assertFalse(await page.is_visible("#toast"))
                    await page.fill("#passcode", password)
                    await page.keyboard.press("Enter")
                    await page.wait_for_selector("#unavailable")
                    await page.click("#backLocal")
                    await page.wait_for_selector("#channels .channel")
                    await page.close()
            await browser.close()

    async def test_default_connection_selects_server(self):
        server, client = self.start_server()
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page()
            page.set_default_timeout(10000)
            await self.open_workstation(page, client)
            await page.wait_for_selector("#station")
            await page.click("#remote")
            await page.fill("#serverHost", self.cfg["host"])
            await page.fill("#serverPort", str(self.cfg["port"]))
            self.assertFalse(await page.is_checked("#shareDevice"))
            await page.click("#joinServer")
            await page.fill("#serverPassword", self.cfg["password"])
            await page.click("#joinServer")
            await page.locator("#board").get_by_text("linux", exact=True).wait_for()
            self.assertFalse(server.stations.status()["devices"])
            await page.click("#remote")
            await page.click("#leaveServer")
            await page.locator("#board").get_by_text("escreen-191", exact=True).wait_for()
            await self.wait("idle")
            await browser.close()

    async def test_local_and_ssh_devices_in_one_tab(self):
        server, client = self.start_server()
        self.b.run = FakeTools()
        self.b.cfg.update(board="desktop", adb="ADB1", rockusb="123", fastboot="FB1")
        self.server_board.cfg["source"] = str(self.home)
        (self.home / "parameter.txt").write_text(PARAMETER)
        image = self.home / "boot.img"
        image.write_bytes(b"firmware" * 74000)
        (self.home / "rootfs.img").write_bytes(b"rootfs")
        errors = []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            desktop = await browser.new_page(viewport={"width": 1280, "height": 860})
            linux = await browser.new_page(viewport={"width": 390, "height": 844})
            for page, service in [(desktop, client), (linux, server)]:
                page.set_default_timeout(12000)
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                await self.open_workstation(page, service)
                await page.wait_for_selector("#station")
            await desktop.click("#remote")
            await desktop.fill("#serverHost", self.cfg["host"])
            await desktop.fill("#serverPort", str(self.cfg["port"]))
            await desktop.check("#shareDevice")
            await desktop.click("#joinServer")
            await desktop.fill("#serverPassword", self.cfg["password"])
            self.assertEqual(await desktop.inner_text("#serverKey"), self.cfg["fingerprint"])
            await desktop.click("#joinServer")
            await desktop.wait_for_selector("#stations", state="hidden")
            await linux.locator('#station option[value^="shared-"]').wait_for(state="attached")
            self.assertEqual(await linux.evaluate("document.body.scrollWidth"), 390)
            await linux.select_option("#station", index=1)
            await linux.locator("#board").get_by_text("desktop", exact=True).wait_for()
            await desktop.select_option("#station", index=1)
            await desktop.locator("#board").get_by_text("linux", exact=True).wait_for()
            await desktop.click("#detect")
            await desktop.click("#settings")
            self.assertFalse(await desktop.is_visible("#stop"))
            await desktop.click("#configForm button[type=submit]")
            await desktop.wait_for_selector("#setup", state="hidden")
            self.server_board.journal.add("serial", "SERVER_ONLY")
            self.b.journal.add("serial", "CLIENT_ONLY")
            await desktop.get_by_text("SERVER_ONLY", exact=False).first.wait_for()
            await linux.get_by_text("CLIENT_ONLY", exact=False).first.wait_for()
            self.assertFalse(await desktop.get_by_text("CLIENT_ONLY").count())
            await desktop.click("#adbTab")
            await desktop.click("#connect")
            await desktop.locator("#terminal").get_by_text("6.1.test", exact=False).wait_for()
            await desktop.wait_for_selector("#parts input")
            await desktop.uncheck('#parts input[value="rootfs"]')
            await desktop.click("#plan")
            await desktop.click("#run")
            await desktop.locator("#jobs").get_by_text("验证启动", exact=True).wait_for()
            self.assertEqual(len(self.server_board.run.writes), 2)
            self.assertFalse(self.b.run.writes)
            await linux.select_option("#inputMode","files")
            await linux.set_input_files("#fileRows input", image)
            await linux.click("#plan")
            await linux.click("#run")
            await linux.locator("#jobs").get_by_text("验证启动", exact=True).wait_for()
            self.assertEqual(len(self.b.run.writes), 2)
            self.ssh.conn.abort()
            await self.wait("retrying")
            await self.wait("online")
            await desktop.locator("#board").get_by_text("linux", exact=True).wait_for()
            await desktop.select_option("#station", value="")
            await desktop.locator("#board").get_by_text("desktop", exact=True).wait_for()
            await desktop.click("#remote")
            await desktop.click("#leaveServer")
            await self.wait("idle")
            await linux.wait_for_selector("#unavailable")
            await linux.click("#backLocal")
            await linux.locator("#board").get_by_text("linux", exact=True).wait_for()
            self.assertEqual(len(self.server_board.run.writes), 2)
            self.assertEqual(len(self.b.run.writes), 2)
            self.assertEqual(errors, [])
            await browser.close()

    async def test_workstation_and_remote_browser(self):
        fake = FakeTools()
        self.b.run = fake
        self.b.cfg.update(fastboot="FB1", rockusb="123", adb="ADB1", source=str(self.home))
        (self.home / "parameter.txt").write_text(PARAMETER)
        image = self.home / "boot.img"
        image.write_bytes(b"boot" * 150000)
        (self.home / "rootfs.img").write_bytes(b"rootfs")
        errors = []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                service.link = self.link
                local = await browser.new_page()
                remote = await browser.new_page(viewport={"width": 390, "height": 844})
                for page in (local, remote):
                    page.set_default_timeout(10000)
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    page.on("dialog", lambda d: d.accept())
                await self.open_workstation(local, service)
                await local.wait_for_selector("#parts input")
                self.assertFalse(await local.is_checked('#parts input[value="userdata"]'))
                await local.click("#settings")
                await local.wait_for_selector("#toolDetails summary")
                if not await local.is_visible('[name="rockchip_tools"]'):
                    await local.click("#toolDetails summary")
                if sys.platform == "linux":
                    async with local.expect_download() as download:
                        await local.click("#usbSupport button")
                    attachment = await download.value
                    self.assertEqual(attachment.suggested_filename, "70-boardduet.rules")
                    rule = Path(__file__).resolve().parents[1] / "tools/linux-x86_64/70-boardduet.rules"
                    self.assertEqual(Path(await attachment.path()).read_bytes(), rule.read_bytes())
                tool = self.home / "vendor tools" / "upgrade_tool"
                tool.parent.mkdir()
                tool.touch(mode=0o755)
                await local.fill('[name="rockchip_tools"]', str(tool.parent))
                await local.fill('[name="board"]', "qa-board")
                await local.click("#configForm button[type=submit]")
                await local.get_by_role("heading", name="qa-board").wait_for()
                self.assertEqual(self.b.tools["rockusb"], tool)
                await local.click("#remote")
                await local.click("#agent")
                await local.fill("#host", self.cfg["host"])
                await local.click("#portSettings summary")
                for field, name in [("port", "sshPort"), ("web", "webPort"), ("rpc", "rpcPort")]:
                    await local.fill("#" + name, str(self.cfg[field]))
                await local.click("#startLink")
                await local.fill("#password", self.cfg["password"])
                self.assertEqual(await local.inner_text("#fingerprint"), self.cfg["fingerprint"])
                await local.click("#startLink")
                await local.click("#showCode")
                await local.wait_for_selector("#guestCode")
                code = await local.inner_text("#guestCode")
                await remote.goto(await local.inner_text("#guestUrl"))
                await remote.fill("#passcode", code)
                await remote.click("#loginForm button")
                await remote.wait_for_selector("#fileRows input")
                self.assertFalse(await remote.is_visible("#settings"))
                self.assertEqual(await remote.evaluate("document.body.scrollWidth"), 390)
                self.assertTrue(await remote.is_disabled("#connect"))
                await local.click("#grants summary")
                await local.check("#control")
                await local.click("#grantForm .primary")
                await remote.set_input_files("#fileRows input", image)
                await remote.click("#plan")
                await remote.click("#run")
                await local.keyboard.press("Escape")
                await local.click("#jobsTab")
                await local.click("#jobs button")
                self.assertFalse(fake.writes)
                await local.click("#run")
                await local.get_by_text("验证启动", exact=True).wait_for()
                self.b.journal.add("serial", "login:")
                await local.get_by_text("验证启动", exact=True).click()
                await local.click("#verifyRun")
                await local.locator("#jobs").get_by_text("启动验证通过", exact=True).wait_for()
                self.assertEqual(len(fake.writes), 2)
                self.assertEqual(Path(fake.writes[0][-1]).read_bytes(), image.read_bytes())
                await local.fill("#findId", self.b.journal.recent()[0]["request_id"])
                await local.click("#findForm button")
                await local.get_by_text("查看任务输出").click()
                await local.locator("#jobs").get_by_text("任务结束", exact=False).wait_for()
                await local.click("#adbTab")
                await local.click("#tools")
                await local.select_option("#operation", "pull")
                await local.fill("#devicePath", "/tmp/test.bin")
                async with local.expect_download() as dl:
                    await local.click("#applyOp")
                self.assertEqual(Path(await (await dl.value).path()).read_bytes(), b"device data")
                await local.keyboard.press("Escape")
                await local.close()
                await remote.reload()
                await remote.wait_for_selector("#logout")
                await remote.locator("#serialTerminal .xterm").wait_for(state="attached")
                self.b.journal.add("serial", "HELLO_FROM_DEVICE")
                await remote.get_by_text("HELLO_FROM_DEVICE", exact=False).first.wait_for()
                self.ssh.conn.abort()
                await self.wait("retrying")
                await self.wait("online")
                self.b.journal.add("serial", "AFTER_RECONNECT")
                await remote.get_by_text("AFTER_RECONNECT", exact=False).first.wait_for()
                self.assertEqual(len(fake.writes), 2)
                local = await browser.new_page()
                local.on("dialog", lambda d: d.accept())
                local.on("pageerror", lambda exc: errors.append(str(exc)))
                await self.open_workstation(local, service)
                await local.click("#remote")
                await local.click("#agent")
                await local.click("#revoke")
                await self.wait("idle")
                self.assertFalse(self.link.paired.exists())
                await local.keyboard.press("Escape")
                await local.click("#settings")
                await local.click("#stop")
                await local.locator(".stopped").wait_for()
                self.assertTrue(self.b.stopping)
                self.assertEqual(errors, [])
            await browser.close()


if __name__ == "__main__":
    unittest.main()
