"""Optional Playwright smoke test. No real SSH account, serial port or board required."""
import asyncio
import base64
import contextlib
import json
import os
import secrets
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright

from boardduet.core import Fault, digest
from tests.fakes import PARAMETER, FakeDeployment, FakeFiles, FakeTools, fake_adb_console, fake_frame, project_fixture
from tests.fixtures import SSHFixture, listener


class Browser(SSHFixture):
    async def check_setup_dialog(self, page):
        await page.wait_for_selector("#login[open] #confirmPassword")
        form = page.locator("#loginForm")
        self.assertEqual(await form.locator('input[type="password"]:visible').count(), 2)
        self.assertTrue(await page.is_visible("#rememberDevice"))
        self.assertFalse(await page.is_checked("#rememberDevice"))
        self.assertEqual(await page.inner_text("#loginSubmit"), "确认")
        self.assertEqual(await form.locator("button:visible").count(), 1)
        self.assertTrue(await page.is_visible("#passcode:focus"))
        self.assertFalse(await page.is_visible("main"))

    async def open_workstation(self, page, service, *, professional=False):
        password = self.cfg["password"] + "-ui"
        setup = service.auth.setup
        await page.goto(service.launch_url())
        await page.wait_for_selector("#login[open]")
        if setup:
            await self.check_setup_dialog(page)
            await page.fill("#confirmPassword", password)
        await page.fill("#passcode", password)
        await page.click("#loginForm button")
        await page.wait_for_selector("body:not(.locked) #board")

        if professional:
            await page.click("#proTab")
            await page.wait_for_selector("#channels .channel")

    async def test_local_program_review_and_revocation(self):
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1")
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page(viewport={"width": 390, "height": 800})
                page.set_default_timeout(8500)
                await self.open_workstation(page, service)
                self.assertFalse(await page.is_visible("#programAlert"))
                issued = self.b.programs.open(dict(board=self.b.cfg["board"], user="builder", uid=20001,
                                                   scope="version", minutes=1440), "test-compiler")
                await page.click("#programAlert")
                rows = page.locator("#programRows")
                self.assertIn("uname -r", await rows.inner_text())
                self.assertIn("test-compiler", await rows.inner_text())
                self.assertNotIn(issued["ticket"], await page.content())
                self.assertTrue(await rows.evaluate("el => el.scrollWidth <= el.clientWidth"))
                await rows.get_by_text("批准申请", exact=True).click()
                await rows.get_by_text("撤销授权", exact=True).wait_for()
                self.assertEqual(self.b.programs.manage("program.list", {})[0]["status"], "active")
                await page.click("#programDialog [data-close]")
                await page.click("#proTab")
                await page.click("#remote")
                await page.click("#programAccess")
                await rows.get_by_text("撤销授权", exact=True).click()
                await rows.get_by_text("暂无程序申请", exact=False).wait_for()
                self.assertFalse(self.b.programs.grants)
                if sys.platform == "linux":
                    from boardduet.core import atomic_json
                    atomic_json(self.b.state / "local.json", dict(port=service.server_port, token=service.secret))
                    await page.click("#programApply summary")
                    self.assertEqual(await page.input_value("#programScope"), "full")
                    terms = page.locator('#programTerm input[type="radio"]')
                    self.assertEqual(await terms.evaluate_all("items=>items.map(el=>el.value)"),
                                     ["1440", "10080", "43200", "525600", "0"])
                    self.assertTrue(await terms.last.is_checked())
                    for index, days in enumerate((1, 7, 30, 365)):
                        await terms.nth(index).check()
                        self.assertEqual(await page.locator("#programTerm input:checked").count(), 1)
                        self.assertIn(f"{days} 天", await page.inner_text("#programTermHint"))
                    self.assertTrue(await page.locator("#programTerm").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                    self.assertEqual(await page.input_value("#programTarget"), "")
                    await page.select_option("#programTarget", "local")
                    await page.fill("#programUser", "builder")
                    with patch("boardduet.program_bridge.program_uid", return_value=20001):
                        await page.click("#programSubmit")
                        await page.wait_for_selector("#programResult")
                    info = self.b.programs.summary()[0]
                    self.assertEqual(info["status"], "pending")
                    self.assertEqual(info["minutes"], 525600)
                    self.assertIn("一年", await rows.inner_text())
                    self.assertIn(info["id"], await page.inner_text("#programArgs"))
                    self.assertNotIn(service.secret, await page.content())
                    self.assertTrue(await page.locator("#programDialog").evaluate("el => el.scrollWidth <= el.clientWidth"))
                    await rows.get_by_text("拒绝", exact=True).click()
                    await rows.get_by_text("暂无程序申请", exact=False).wait_for()
                    self.assertFalse(self.b.programs.grants)
            await browser.close()

    @unittest.skipUnless(sys.platform == "linux", "Linux program broker")
    async def test_access_modes_and_combined_project(self):
        from boardduet.core import atomic_json
        from rkctl_remote import ProgramClient, ReplyError
        self.b.cfg.update(adb="ADB1")
        self.b.run = FakeTools()
        project_fixture(self.home)
        device = FakeDeployment()
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            page.set_default_timeout(10000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            with listener(self.b) as service, patch("boardduet.program_bridge.program_uid", return_value=20001), \
                    patch("boardduet.program_bridge.peer_uid", return_value=20001), \
                    patch("boardduet.deployment.exchange", side_effect=device), \
                    patch("boardduet.screen.read_frame", side_effect=fake_frame) as reader:
                atomic_json(self.b.state/"local.json", dict(port=service.server_port, token=service.secret))
                await self.open_workstation(page, service)
                await page.click("#remote")
                await page.click("#programAccess")
                await page.click("#programApply summary")
                self.assertEqual(await page.input_value("#programScope"), "full")
                self.assertIn("自动烧录", await page.inner_text("#programPolicy"))
                await page.select_option("#programScope", "ask")
                self.assertIn("逐次确认", await page.inner_text("#programPolicy"))
                await page.select_option("#programScope", "full")
                await page.select_option("#programTarget", "local")
                await page.fill("#programUser", "builder")
                await page.click("#programSubmit")
                rows = page.locator("#programRows")
                await rows.get_by_text("允许完全接管", exact=True).wait_for()
                self.assertIn("永久", await rows.inner_text())
                self.assertNotIn("1970", await rows.inner_text())
                await rows.get_by_text("改为每次询问并批准", exact=True).click()
                await rows.get_by_text("切换为完全接管", exact=True).wait_for()
                grant, = self.b.programs.summary()
                self.assertEqual(grant["scope"], "ask")
                client = ProgramClient(grant["handle"], grant["board"])
                for yes in (False, True):
                    await page.click("#programDialog [data-close]")
                    task = asyncio.create_task(asyncio.to_thread(client.call, "adb.shell", args=["uname", "-r"]))
                    await page.click("#programAlert")
                    review = page.locator("#commandReviews")
                    await review.wait_for()
                    self.assertIn("uname", await review.inner_text())
                    self.assertTrue(await page.locator("#programDialog").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                    await review.get_by_text("允许这一次" if yes else "拒绝操作", exact=True).click()
                    if yes:
                        self.assertEqual((await task)["result"]["text"], "6.1.test\n")
                    else:
                        with self.assertRaises(ReplyError) as exc:
                            await task
                        self.assertEqual(exc.exception.response["code"], "REJECTED")
                    await review.wait_for(state="hidden")
                page.once("dialog", lambda d: d.accept())
                await rows.get_by_text("切换为完全接管", exact=True).click()
                await rows.get_by_text("改为每次询问", exact=True).wait_for()
                await self.start_project(self.home, grant)
                await page.click("#programDialog [data-close]")
                await page.click("#pgsOpen")
                await page.click("#pgsRefresh")
                await page.click("#pgsCheck")
                await page.wait_for_selector("#screenStart:enabled")
                self.assertEqual(await page.inner_text("#screenStart"), "立即截图")
                self.assertEqual(await page.inner_text("#deploySubmit"), "预检并立即执行")
                await page.click("#screenStart")
                await page.wait_for_selector("#screenImage")
                self.assertEqual(reader.call_count, 1)
                await page.click("#deployList")
                await page.select_option("#deployPick", device.pick)
                await page.click("#deploySubmit")
                await page.wait_for_selector('#deployReceipt:has-text("1.1.0")')
                self.assertEqual(len(device.applied), 1)
                self.assertFalse(await page.is_visible("#programAlert"))
                self.assertTrue(await page.locator("#pgsDialog").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                self.assertFalse(errors)
            await browser.close()

    @unittest.skipUnless(sys.platform == "linux", "Linux program broker")
    async def test_each_file_requires_separate_local_approval(self):
        from boardduet.core import atomic_json
        from tests.test_station_cli import cli
        self.b.cfg.update(adb="ADB1")
        self.b.run = FakeTools()
        self.b.file_runner = files = FakeFiles()
        errors = []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            page.set_default_timeout(10000)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            with listener(self.b) as service, patch("boardduet.program_bridge.program_uid", return_value=20001), \
                    patch("boardduet.program_bridge.peer_uid", return_value=20001):
                atomic_json(self.b.state/"local.json", dict(port=service.server_port, token=service.secret))
                await self.open_workstation(page, service)
                await page.click("#remote")
                await page.click("#programAccess")
                await page.click("#programApply summary")
                await page.select_option("#programTarget", "local")
                await page.fill("#programUser", "builder")
                await page.select_option("#programScope", "files")
                await page.click("#programSubmit")
                rows = page.locator("#programRows")
                await rows.get_by_text("批准申请", exact=True).click()
                await rows.get_by_text("撤销授权", exact=True).wait_for()
                await page.click("#programDialog [data-close]")
                info, = self.b.programs.summary()
                args = ("--program", info["handle"], "--board", info["board"])
                dest = self.home/"file.bin"
                remote = "/tmp/boardduet/frame.bin"
                approved = asyncio.create_task(asyncio.to_thread(cli, self.home, *args, "adb", "pull", remote,
                        str(dest), "--request-id", "test-file-1", "--purpose", "核对示例", remote=True))
                await page.click("#programAlert")
                review = rows.locator(".programFile")
                self.assertIn("核对示例", await review.inner_text())
                self.assertIn("接收方：builder", await review.inner_text())
                self.assertFalse(files.calls or dest.exists())
                await review.get_by_text("允许取回一次", exact=True).click()
                self.assertEqual((await approved)["result"]["state"], "succeeded")
                self.assertEqual(dest.read_bytes(), files.data)
                await review.get_by_text("传输已校验", exact=True).wait_for()
                row = (await asyncio.to_thread(cli, self.home, *args, "adb", "push", str(dest), remote+".new",
                       "--request-id", "test-file-2", "--submit-only", remote=True))["result"]
                await review.get_by_text("允许新建一次", exact=True).wait_for()
                self.assertIn(row["sha256"], await review.inner_text())
                self.assertIn("发送方：builder", await review.inner_text())
                self.assertTrue(await page.locator("#programDialog").evaluate("el => el.scrollWidth <= el.clientWidth"))
                await review.get_by_text("拒绝文件请求", exact=True).click()
                await review.get_by_text("已拒绝", exact=True).wait_for()
                self.assertEqual(files.calls, ["pull"])
                await rows.get_by_text("撤销授权", exact=True).click()
                await rows.get_by_text("暂无程序申请", exact=False).wait_for()
                await page.click("#programDialog [data-close]")
                await page.click("#allTasks")
                await page.fill("#findId", "test-file-1")
                await page.click("#findForm button")
                await page.wait_for_selector('#records .receipt:has-text("传输已校验")')
                self.assertIn(row["sha256"], await page.inner_text("#records .receipt"))
                self.assertFalse(await page.locator("#records .receipt button").count())
                self.assertFalse(errors)
            await browser.close()

    async def test_live_handover_keeps_canvas_and_replaces_only_with_fresh_pixels(self):
        from boardduet.mirror import IDLE, WAITING
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1")
        opened, actions, errors = [], [], []
        first = (960, 3, b"\0\0\xff\0"*(240*536))
        second = (480, 5, b"\xe0\x07"*(240*536))
        current = first

        @contextlib.contextmanager
        def mirror(tool, target):
            opened.append(target)
            def read(action):
                if action not in (None, IDLE):
                    actions.append(action)
                time.sleep(.04)
                return current
            yield read

        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                service.mirror_source = mirror
                page = await browser.new_page(viewport={"width": 1200, "height": 800})
                page.set_default_timeout(8000)
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                await self.open_workstation(page, service)
                await page.wait_for_selector("#mirror.receiving")
                await page.click("#mirrorExpand")
                await page.click("#mirrorFrame")
                await page.wait_for_selector("#mirror.controlling")
                canvas = page.locator("#mirrorFrame")
                async def pixel():
                    return await canvas.evaluate("c=>Array.from(c.getContext('2d').getImageData(0,0,1,1).data)")
                self.assertEqual(await pixel(), [255,0,0,255])
                current = (0, WAITING, b"")
                await page.wait_for_selector("#mirrorDialog[open] #mirror.waiting")
                self.assertEqual(await pixel(), [255,0,0,255])
                self.assertTrue(await page.is_disabled("#mirrorSave"))
                self.assertFalse(await page.is_visible("#mirror.controlling"))
                await page.keyboard.press("Enter")
                await page.wait_for_timeout(2100)
                # WebKit reports transparent black for a cleared canvas.
                self.assertEqual((await pixel())[:3], [0,0,0])
                current = second
                await page.wait_for_selector("#mirrorDialog[open] #mirror.receiving")
                self.assertEqual(await pixel(), [0,255,0,255])
                self.assertTrue(await page.is_enabled("#mirrorSave"))
                self.assertFalse(await page.is_visible("#mirror.controlling"))
                self.assertEqual(opened, ["ADB1"])
                await page.evaluate("""() => {
                    Object.defineProperty(document, 'hidden', {configurable:true, value:true});
                    document.dispatchEvent(new Event('visibilitychange'));
                }""")
                await page.wait_for_timeout(250)
                self.assertFalse(self.b.mirror_lock.locked())
                self.assertTrue(await page.is_visible("#mirrorDialog[open]"))
                await page.evaluate("""() => {
                    delete document.hidden;
                    document.dispatchEvent(new Event('visibilitychange'));
                }""")
                await page.wait_for_selector("#mirrorDialog[open] #mirror.receiving")
                self.assertEqual(opened, ["ADB1", "ADB1"])
                self.assertFalse(actions or errors, (actions, errors))
            await browser.close()

    async def test_model_tracks_only_the_connected_board(self):
        self.b.run = fake = FakeTools()
        self.b.cfg.update(adb="ADB1")
        fake.model = "PhageStudio EScreen 1.91\0"
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page()
                page.set_default_timeout(8000)
                await self.open_workstation(page, service, professional=True)
                await page.wait_for_selector('#board:has-text("ESCREEN")')
                self.assertEqual(await page.inner_text("#board"), "ESCREEN 1.91‘")
                self.assertEqual(await page.text_content("#modelName"), "PhageStudio EScreen 1.91")
                for state, expected in (("offline", "未连接设备"), ("unauthorized", "未连接设备"),
                                        ("device", "Test Panel 2.1")):
                    fake.adb = "ADB1 " + state
                    fake.model = "Test Panel 2.1"
                    await page.evaluate("detect(true)")
                    self.assertEqual(await page.inner_text("#board"), expected)
                    self.assertEqual(await page.title(), "BoardDuet · " + expected)
                self.assertEqual(self.b.cfg["board"], "escreen-191")
            await browser.close()

    async def test_live_jpeg_presets_without_reconnecting(self):
        from boardduet.mirror import JPEG, UNCHANGED, IDLE
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1")
        opened, changes, errors = [], [], []

        @contextlib.contextmanager
        def source(tool, target):
            opened.append(target)
            quality = 65

            def read(action):
                nonlocal quality
                time.sleep(.04)
                if action == IDLE:
                    return quality, JPEG | UNCHANGED | 1, b""
                if action is not None:
                    self.assertTrue(action.startswith(b"- 0 0 "))
                    quality = int(action.split()[3])
                    changes.append((quality, int(action.split()[4])))
                    return quality, JPEG | 1, frames[quality]
                return quality, JPEG | 1, frames[quality], {"name":"测试应用", "version":"0.7.0", "author":"Alice"}
            yield read

        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                service.mirror_source = source
                page = await browser.new_page(viewport={"width": 1280, "height": 800})
                page.set_default_timeout(8000)
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                # A distinct color tag per preset proves that the new image was
                # decoded rather than merely changing the button's appearance.
                frames = {}
                for q, color in ((85, "red"), (95, "lime"), (65, "blue")):
                    data = await page.evaluate("""([q, color]) => {
                        const c = document.createElement('canvas');
                        c.width=536; c.height=240;
                        const ctx=c.getContext('2d');
                        ctx.fillStyle=color; ctx.fillRect(0,0,100,40);
                        return c.toDataURL('image/jpeg', q/100).split(',')[1];
                    }""", [q, color])
                    frames[q] = base64.b64decode(data)
                await self.open_workstation(page, service)
                await page.wait_for_selector("#mirror.receiving")
                check = """channel => document.querySelector('#mirrorFrame').getContext('2d')
                             .getImageData(10,10,1,1).data[channel]>240"""
                await page.wait_for_function(check, arg=2)
                self.assertEqual(await page.inner_text("#mirrorApp"), "测试应用")
                self.assertIn("0.7.0", await page.inner_text("#mirrorVersion"))
                self.assertIn("Alice", await page.inner_text("#mirrorAuthor"))
                self.assertTrue(await page.is_hidden("#mirrorQuality"))
                await page.click("#mirrorSettings")
                self.assertTrue(await page.get_by_role("radio", name="流畅").is_checked())
                self.assertTrue(await page.get_by_role("radio", name="30", exact=True).is_checked())
                await page.get_by_role("radio", name="原画").check()
                await page.wait_for_function(check, arg=1)
                for label, fps in (("自动", 0), ("45", 45), ("60", 60)):
                    await page.get_by_role("radio", name=label, exact=True).check()
                    for _ in range(20):
                        if changes and changes[-1] == (95, fps):
                            break
                        await page.wait_for_timeout(40)
                    self.assertEqual(changes[-1], (95, fps))
                await page.click("#mirrorDefaults")
                await page.wait_for_function(check, arg=2)
                self.assertEqual(changes[-1], (65, 30))
                await page.keyboard.press("Escape")
                await page.click("#mirrorExpand")
                await page.click("#mirrorSettings")
                await page.get_by_role("radio", name="高清").check()
                await page.wait_for_function(check, arg=0)
                await page.get_by_role("radio", name="45", exact=True).check()
                await page.get_by_role("button", name="完成", exact=True).click()
                await page.click("#mirrorExpand")
                await page.wait_for_selector("#deviceHome #mirrorSettings")
                layout = """el => {
                    const {top,left}=el.getBoundingClientRect();
                    return [...el.children].map(item=>{
                        const r=item.getBoundingClientRect();
                        return [r.x-left,r.y-top,r.width,r.height];
                    });
                }"""
                footer = page.locator(".mirrorFoot")
                for width in (1440, 1024, 800, 390, 320):
                    await page.set_viewport_size({"width":width, "height":900})
                    self.assertEqual(await page.evaluate("document.body.scrollWidth"), width)
                    self.assertTrue(await page.is_visible("#mirrorSettings"))
                    before = await footer.evaluate(layout)
                    await page.click("#mirrorFrame")
                    await page.wait_for_selector("#mirror.controlling")
                    self.assertEqual(before, await footer.evaluate(layout))
                    self.assertTrue(await footer.evaluate(
                        "el=>el.scrollWidth<=el.clientWidth && el.scrollHeight<=el.clientHeight"))
                    await page.locator("#mirrorFrame").blur()
                self.assertEqual(opened, ["ADB1"])
                await page.click("#mirrorPause")
                await page.wait_for_timeout(200)
                await page.click("#mirrorPause")
                await page.wait_for_function(check, arg=0)
                self.assertEqual(changes[-1], (85, 45))
                self.assertFalse(errors, errors)
            await browser.close()

    async def test_live_home_local_frames_inputs_and_pause(self):
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1")
        actions, errors = [], []
        payload = bytearray(1024*536)
        for x,y,color in ((0,0,b"\0\0\xff\0"), (535,0,b"\0\xff\0\0"),
                          (535,239,b"\xff\0\0\0"), (0,239,b"\xff\xff\xff\0")):
            pos = x*1024+(239-y)*4
            payload[pos:pos+4] = color
        @contextlib.contextmanager
        def mirror(tool,target):
            def read(command):
                if command and command!=b"- 0 0\n":
                    actions.append(command)
                time.sleep(.04)
                return 1024, 3, payload
            yield read

        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER","chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                service.mirror_source = mirror
                page = await browser.new_page(viewport={"width":1280,"height":860})
                page.on("pageerror",lambda e: errors.append(str(e)))
                page.set_default_timeout(8000)
                await self.open_workstation(page,service)
                await page.wait_for_selector("#mirror.receiving")
                self.assertFalse(await page.is_visible("#keyboardArt"))
                pixels = await page.locator("#mirrorFrame").evaluate("""c=>[[0,0],[535,0],[535,239],[0,239]]
                    .map(([x,y])=>Array.from(c.getContext('2d').getImageData(x,y,1,1).data))""")
                self.assertEqual(pixels,[[255,0,0,255],[0,255,0,255],[0,0,255,255],[255,255,255,255]])
                async with page.expect_download() as download:
                    await page.click("#mirrorSave")
                saved = (await (await download.value).path()).read_bytes()
                self.assertEqual(saved[16:24],b"\x00\x00\x02\x18\x00\x00\x00\xf0")
                self.assertEqual(await page.locator("#mirrorRate, #mirrorProfile").count(), 0)
                for width in (1440,1024,800,768,390,320):
                    await page.set_viewport_size({"width":width,"height":900})
                    self.assertEqual(await page.evaluate("document.body.scrollWidth"),width)
                    box = await page.locator("#mirrorFrame").bounding_box()
                    self.assertAlmostEqual(box["width"]/box["height"],536/240,delta=.02)
                await page.set_viewport_size({"width":1280,"height":860})
                await page.keyboard.press("Enter")
                await page.wait_for_timeout(100)
                self.assertFalse(actions)
                await page.click("#mirrorExpand")
                await page.wait_for_selector("#mirrorDialog[open] #mirrorFrame")
                await page.click("#mirrorFrame")
                await page.keyboard.press("ArrowRight")
                await page.keyboard.press("a")
                await page.keyboard.press("Control+c")
                await page.wait_for_timeout(200)
                self.assertEqual(actions,[b"ArrowRight 0 0\n"])
                box = await page.locator("#mirrorFrame").bounding_box()
                await page.mouse.move(box["x"]+50,box["y"]+50)
                await page.mouse.move(box["x"]+100,box["y"]+80)
                await page.mouse.click(box["x"]+100,box["y"]+80)
                await page.wait_for_timeout(200)
                self.assertEqual(actions, [b"ArrowRight 0 0\n"])
                await page.click("#mirrorExpand")
                await page.wait_for_selector("#deviceHome #mirrorFrame")
                frame = page.locator("#mirrorFrame")
                before = await frame.evaluate("c=>c.toDataURL()")
                await page.click("#mirrorPause")
                await page.wait_for_timeout(250)
                self.assertFalse(self.b.mirror_lock.locked())
                self.assertEqual(before, await frame.evaluate("c=>c.toDataURL()"))
                self.assertTrue(await page.is_hidden("#mirrorMessage"))
                self.assertTrue(await page.is_enabled("#mirrorSave"))
                await page.click("#mirrorFrame")
                await page.keyboard.press("Enter")
                async with page.expect_download() as paused:
                    await page.click("#mirrorSave")
                self.assertEqual(saved, (await (await paused.value).path()).read_bytes())
                await page.click("#mirrorPause")
                await page.wait_for_selector("#mirror.receiving")
                self.assertEqual(actions, [b"ArrowRight 0 0\n"])
                await page.click("#proTab")
                await page.wait_for_timeout(250)
                self.assertFalse(self.b.mirror_lock.locked())
                self.assertFalse(errors)
            await browser.close()

    @unittest.skipUnless(sys.platform == "linux" and os.getenv("ESCREEN_TEST_CLI"), "set ESCREEN_TEST_CLI for the PC simulator")
    async def test_novnc_real_simulator_without_hardware_or_grant(self):
        root = Path(os.environ["ESCREEN_TEST_CLI"]).resolve(strict=True).parents[1]
        self.b.run = FakeTools()
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page(viewport={"width": 1280, "height": 800})
                page.set_default_timeout(12000)
                await self.open_workstation(page, service)
                await page.click("#tutorial")
                await page.click("#guideSim")
                await page.locator("#simFolder").evaluate(
                    "(el,path)=>{el.value=path;el.dispatchEvent(new Event('input'))}", str(root))
                await page.wait_for_selector("#simStart:enabled")
                await page.select_option("#simApp", "focus")
                await page.click("#simStart")
                await page.wait_for_selector("#simSave:visible", timeout=620000)
                canvas = page.locator("#simCanvas canvas")
                # A connected VNC canvas may still be animating the app logo.
                # Wait for Focus's mint start button, then check only the clock.
                await page.wait_for_function("""() => {
                    const c = document.querySelector('#simCanvas canvas');
                    if (!c || c.width !== 536) return false;
                    const [, green, blue] = c.getContext('2d').getImageData(342, 134, 1, 1).data;
                    return green > 215 && blue > 170;
                }""")
                clock = """c => Array.from(c.getContext('2d').getImageData(50, 86, 68, 48).data)
                    .filter((_, i) => i % 4 === 0).map(r => r > 160 ? 1 : 0).join('')"""
                before = await canvas.evaluate(clock)
                await page.click('#simKeys [data-key="65363"]')
                await page.wait_for_function(
                    f"""before => {{
                        const now = ({clock})(document.querySelector('#simCanvas canvas'));
                        return [...now].filter((v, i) => v !== before[i]).length > 100;
                    }}""", arg=before)
                async with page.expect_download() as download:
                    await page.click("#simSave")
                saved = (await (await download.value).path()).read_bytes()
                self.assertEqual(saved[16:24], b"\x00\x00\x02\x18\x00\x00\x00\xf0")
                await page.click("#simStop")
                for _ in range(60):
                    if not service.sim_lock.locked():
                        break
                    await page.wait_for_timeout(100)
                self.assertFalse(service.sim_lock.locked())
                self.assertFalse(self.b.programs.summary() or self.b.run.writes)
                await page.click("#simDialog [data-close]")
            await browser.close()

    async def test_precise_control_unchanged_frame_and_popup(self):
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1")
        actions, errors = [], []
        @contextlib.contextmanager
        def mirror(tool, target):
            def read(command):
                if command and command != b"- 0 0\n":
                    actions.append(command.split())
                time.sleep(.045)
                return (960, 19, b"\xff"*(960*536)) if command is None else (960, 51, b"")
            yield read
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                service.mirror_source = mirror
                page = await browser.new_page(viewport={"width": 1350, "height": 850})
                page.set_default_timeout(9000)
                page.on("pageerror", lambda error: errors.append(str(error)))
                await self.open_workstation(page, service)
                await page.wait_for_selector("#mirror.receiving.precise")
                self.assertEqual(await page.locator("#mirrorFull,#mirrorControl").count(), 0)
                box = await page.locator("#mirrorFrame").bounding_box()
                await page.mouse.click(box["x"]+5, box["y"]+6, button="right")
                await page.mouse.move(box["x"]+30, box["y"]+20)
                await page.wait_for_timeout(130)
                self.assertFalse(actions)
                self.assertFalse(await page.is_visible("#mirror.controlling"))
                def positions():
                    return page.evaluate("""() => {
                        const base=document.querySelector('#mirror').getBoundingClientRect();
                        return ['.mirrorGlass','#mirrorFrame','#mirrorApp','#mirrorHelp'].map(selector=>{
                            const r=document.querySelector(selector).getBoundingClientRect();
                            return [r.x-base.x,r.y-base.y,r.width,r.height];
                        });
                    }""")
                before = await positions()
                await page.mouse.move(box["x"]+2, box["y"]+2)
                await page.mouse.down()
                await page.wait_for_selector("#mirror.controlling")
                self.assertEqual(await positions(), before)
                self.assertIn("linear-gradient", await page.locator(".mirrorGlass").evaluate(
                    "e=>getComputedStyle(e).backgroundImage"))
                await page.wait_for_timeout(300)
                await page.mouse.move(box["x"]+box["width"]+15, box["y"]+box["height"]+20)
                await page.wait_for_timeout(130)
                await page.mouse.up()
                await page.wait_for_timeout(160)
                self.assertEqual(actions[0][0], b"Down")
                self.assertTrue(any(a[0] == b"Hold" for a in actions))
                self.assertIn([b"Move", b"535", b"239"], actions)
                self.assertEqual(actions[-1], [b"Up", b"535", b"239"])
                count = len(actions)
                await page.mouse.move(box["x"]+20, box["y"]+10)
                await page.mouse.wheel(0, 30)
                await page.wait_for_timeout(120)
                self.assertEqual(len(actions), count)
                await page.keyboard.press("ArrowRight")
                await page.wait_for_timeout(120)
                self.assertEqual(actions[-1], [b"ArrowRight", b"0", b"0"])
                await page.mouse.move(box["x"]+10, box["y"]+15)
                await page.mouse.down()
                await page.wait_for_timeout(120)
                await page.evaluate("document.activeElement.blur()")
                await page.mouse.up()
                await page.wait_for_timeout(210)
                self.assertEqual(actions[-1][0], b"Cancel")
                self.assertEqual(await page.locator("#mirrorRate, #mirrorProfile").count(), 0)
                async with page.expect_popup() as popup:
                    await page.click("#mirrorPop")
                detached = await popup.value
                await detached.wait_for_selector("#mirrorFrame")
                self.assertNotIn("?", detached.url)
                await detached.click("#mirrorPop")
                await page.wait_for_selector("#deviceHome #mirrorFrame")
                self.assertFalse(await page.is_visible("#mirror.controlling"))
                self.assertFalse(errors)
            await browser.close()

    async def test_home_goals_shortcuts_and_view_preference(self):
        self.b.run = fake = FakeTools()
        self.b.cfg.update(adb="ADB1", source=str(self.home))
        actions, errors = [], []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page(viewport={"width": 1280, "height": 720})
                page.set_default_timeout(8500)
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.on("request", lambda r: actions.append(r.post_data_json["action"])
                        if r.url.endswith("/v1") and r.method == "POST" else None)
                await self.open_workstation(page, service)
                await page.locator("#keyboardArt").evaluate("img => img.decode()")
                self.assertTrue(await page.is_visible("#deviceHome"))
                self.assertIn("本机直连", await page.inner_text("#siteLabel"))
                self.assertIn("已绑定", await page.inner_text("#stepTitle"))
                for hidden in ("#channels", "#timeline", "#firmwareSide", "#adbTab"):
                    self.assertFalse(await page.is_visible(hidden))
                for goal in ("develop", "revise", "failure"):
                    await page.click(f'[data-goal="{goal}"]')
                    self.assertEqual(await page.input_value("#handoffGoal"), goal)
                    self.assertNotIn("ADB1", await page.input_value("#handoffText"))
                    await page.keyboard.press("Escape")
                await page.click("#journey button:nth-child(4)")
                self.assertIn("已安装", await page.inner_text("#guideList"))
                await page.click("#guideNext")
                await page.click("#simOpen")
                self.assertIn("在开发电脑上预览应用", await page.inner_text("#simSetup"))
                await page.click("#simPick")
                await page.wait_for_selector("#chooseFolder:enabled")
                await page.keyboard.press("Escape")
                await page.keyboard.press("Escape")
                for width in (1440, 1280, 1024, 900, 768, 701, 620, 390, 320):
                    await page.set_viewport_size({"width": width, "height": 780})
                    self.assertEqual(await page.evaluate("document.body.scrollWidth"), width)
                    art = await page.locator("#keyboardArt").bounding_box()
                    hero = await page.locator("#deviceHome").bounding_box()
                    buttons = await page.locator("#homeStep .stepButtons").bounding_box()
                    self.assertIsNotNone(art)
                    self.assertLessEqual(art["x"] + art["width"], hero["x"] + hero["width"] + 1)
                    self.assertLessEqual(art["y"] + art["height"], hero["y"] + hero["height"] + 1)
                    self.assertTrue(art["x"] >= buttons["x"] + buttons["width"] or
                                    art["y"] >= buttons["y"] + buttons["height"], width)
                self.assertFalse(set(actions) & {"devices.list", "adb.console.open", "serial.open", "flash.scan",
                                                 "firmware.scan", "station.connect", "link.pair", "config.set"})
                await page.click("#stepAction")
                await page.wait_for_selector('#journey button:nth-child(2)[aria-current="step"]')
                self.assertIn("上次检测", await page.inner_text("#scanStamp"))
                await page.click("#shortcutsHeading")
                await page.click("#quickLogs")
                await page.wait_for_selector("#query:focus")
                await page.click("#toggleLogs")
                await page.click("#homeTab")
                await page.click("#quickLogs")
                self.assertTrue(await page.is_visible("#logs"))
                await page.click("#homeTab")
                await page.click("#quickFirmware")
                await page.wait_for_selector("#inputMode:focus")
                self.assertEqual(await page.input_value("#inputMode"), "sftp")
                await page.fill("#remoteFolder", "/keep-this-choice")
                await page.click("#homeTab")
                await page.click("#proTab")
                self.assertEqual(await page.input_value("#remoteFolder"), "/keep-this-choice")
                await page.reload()
                await page.wait_for_selector("#channels .channel")
                self.assertTrue(await page.is_visible("#firmwareSide"))
                await page.click("#serialTab")
                await page.click("#homeTab")
                self.b.journal.add("serial", "CAPTURED_AT_HOME")
                await page.click("#shortcutsHeading")
                await page.click("#quickTerminal")
                await page.locator("#serialTerminal").get_by_text("CAPTURED_AT_HOME", exact=False).first.wait_for()
                await page.click("#homeTab")
                await page.reload()
                await page.wait_for_selector("#deviceHome")
                self.assertFalse(self.b.console or fake.writes or errors)
            await browser.close()

    def submit_proposal(self, request):
        self.b.cfg["rockusb"] = "123"
        self.b.configure(dict(agent_propose=True, minutes=1440))
        path = self.b.storage.temp()
        path.write_bytes(b"kernel")
        sha = self.b.storage.commit(path)["artifact_id"]
        board = self.b.cfg["board"]
        plan = self.b.dispatch("flash.plan", dict(board=board, mode="rockusb", parts=["boot"],
                               images={"boot": sha}, purpose="测试屏幕更新"), remote=True)
        self.b.dispatch("flash.request", dict(board=board, plan=plan["plan_id"], request_id=request), remote=True)

    async def test_home_separates_messages_and_system_review(self):
        self.b.run = fake = FakeTools()
        self.b.notices.publish("qa", dict(text="请求写入 · 请点击确认"))
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page(viewport={"width": 390, "height": 760})
                page.set_default_timeout(9500)
                await self.open_workstation(page, service)
                await page.wait_for_selector(".notice")
                self.assertTrue(await page.is_visible("#deviceHome #assistStart"))
                self.assertFalse(await page.is_visible("#taskAction"))
                self.assertFalse(await page.is_visible("#homeGoals"))
                await page.click("#inboxMode")
                await page.click('[data-goal="develop"]')
                await page.click("#handoffDetails summary")
                await page.fill("#handoffText", "保留中的需求")
                self.b.notices.publish("qa", dict(text="第二条提示"))
                await page.wait_for_selector("#inboxMode.unread", state="attached")
                self.assertEqual(await page.input_value("#handoffText"), "保留中的需求")
                await page.keyboard.press("Escape")
                self.assertTrue(await page.is_visible("#homeGoals"))
                await page.click("#inboxMode")
                await page.locator(".notice").filter(has_text="第二条提示").wait_for()
                self.assertEqual(await page.locator(".notice").count(), 2)
                await page.click("#allTasks")
                await page.wait_for_selector("#records[open]")
                self.assertFalse(await page.locator("#records .reviewPlan").count())
                await page.keyboard.press("Escape")
                self.submit_proposal("first")
                await page.wait_for_selector("#taskAction")
                await page.click("#allTasks")
                await page.click("#records .reviewPlan")
                await page.click("#reject")
                await page.locator("#records .receipt").filter(has_text="已拒绝").wait_for()
                await page.keyboard.press("Escape")
                self.assertFalse(fake.writes)
                self.submit_proposal("second")
                await page.locator("#taskTitle").filter(has_text="等你确认").wait_for()
                await page.click("#taskAction")
                await page.wait_for_selector("#preview[open]")
                self.assertFalse(await page.is_visible("#records"))
                self.assertIn("测试屏幕更新", await page.inner_text("#preview"))
                await page.click("#run")
                await page.locator("#records .job").filter(has_text="写入完成").wait_for()
                await page.click("#records [data-close]")
                self.assertTrue(await page.is_visible("#deviceHome"))
                await page.click("#proTab")
                await page.click("#jobsTab")
                self.assertEqual(await page.locator("#firmwareSide #jobPanel").count(), 1)
                self.assertIn("second", await page.inner_text("#jobs"))
                self.assertEqual(len(fake.writes), 1)
            await browser.close()

    async def test_direct_adb_and_first_run_guide(self):
        self.b.run = FakeTools()
        self.b.cfg["adb"] = "ADB1"
        self.b.tools["adb"] = fake_adb_console(self.home)
        self.addCleanup(self.b.close_console)
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                page.set_default_timeout(8000)
                await self.open_workstation(page, service, professional=True)
                await page.wait_for_selector("#adbTerminal .xterm")
                self.assertEqual(await page.get_attribute("#adbTab", "aria-pressed"), "true")
                self.assertEqual(await page.locator("#sendForm").count(), 0)
                self.assertTrue(await page.is_visible("header #board"))
                await page.click("#tutorial")
                for _ in range(2):
                    await page.click("#guideNext")
                self.assertIn("开发电脑", await page.inner_text("#guideHeading"))
                self.assertIsNone(self.b.console)
                await page.click("#guideTry")
                self.assertIn("VS Code 内置 Copilot", await page.inner_text("#guideList"))
                await page.click("#guideNext")
                await page.click("#useExample")
                self.assertIn("专注时钟", await page.input_value("#handoffText"))
                await page.fill("#requestText", "调成 40 分钟并显示秒数")
                self.assertIn("40 分钟", await page.input_value("#handoffText"))
                self.assertNotIn("25 分钟", await page.input_value("#handoffText"))
                await page.keyboard.press("Escape")
                await page.click("#adbTab")
                await page.keyboard.type("cd /demo")
                await page.keyboard.press("Enter")
                await page.locator("#adbTerminal").get_by_text("cd /demo", exact=False).first.wait_for()
                shell = self.b.console
                await page.click("#homeTab")
                self.assertFalse(await page.is_visible("#adbTerminal"))
                await page.click("#shortcutsHeading")
                await page.click("#quickTerminal")
                self.assertIs(self.b.console, shell)
                await page.keyboard.type("pwd")
                await page.keyboard.press("Enter")
                await page.locator("#adbTerminal").get_by_text("/demo", exact=True).first.wait_for()
                await page.keyboard.press("Control+c")
                await page.locator("#adbTerminal").get_by_text("^C", exact=False).first.wait_for()
                old = await page.locator("#terminalPanel").bounding_box()
                await page.click("#toggleLogs")
                self.assertGreater((await page.locator("#terminalPanel").bounding_box())["height"], old["height"])
                for width in (1280, 900, 768, 390, 320):
                    await page.set_viewport_size({"width": width, "height": 800})
                    self.assertEqual(await page.evaluate("document.body.scrollWidth"), width)
                await page.click("#connect")
                await page.wait_for_selector("#connect:has-text('连接 Shell')")
                self.assertIsNone(self.b.console)
            await browser.close()

    async def test_keyboard_hub_and_confirmation(self):
        self.b.run = fake = FakeTools()
        fake.adb = fake.fb = fake.ld = ""
        errors, outbound = [], []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page()
                page.set_default_timeout(8500)
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.on("request", lambda r: outbound.append(r.url) if "via.phagestudio.cn" in r.url else None)
                await self.open_workstation(page, service)
                self.assertEqual(await page.title(), "BoardDuet · 未连接设备")
                self.assertIn("连接键盘", await page.inner_text("#stepHint"))
                await page.click("#helpVia")
                self.assertEqual(await page.get_attribute("#viaDriver", "href"), "https://via.phagestudio.cn/")
                self.assertEqual(await page.get_attribute("#viaDriver", "target"), "_blank")
                await page.locator("#viaShot img").evaluate("img => img.decode()")
                self.assertEqual(await page.locator("#viaShot img").evaluate("img => img.naturalWidth"), 1638)
                for width in (1280, 390, 320):
                    await page.set_viewport_size({"width": width, "height": 760})
                    self.assertTrue(await page.locator("#guide").evaluate("el => el.scrollWidth <= el.clientWidth"))
                await page.click("#viaShot")
                await page.wait_for_selector("#viaPreview[open]")
                await page.locator("#viaScroll img").evaluate("img => img.decode()")
                self.assertTrue(await page.locator("#viaScroll").evaluate(
                    "el=>Math.abs(el.scrollWidth*.76-el.scrollLeft-el.clientWidth/2)<30"))
                await page.click("#viaPreview [data-close]")
                await page.click("#guideNext")
                await page.wait_for_selector('#guideHeading:has-text("还没有检测")')
                self.assertIn("USB HUB", await page.inner_text("#guideText"))
                for adb, flash, expect in (
                    ("ADB1 unauthorized", "", "尚未允许"),
                    ("ADB1 offline", "", "还没准备好"),
                    ("", "DevNo=1 LocationID=7 Mode=Loader", "Loader"),
                    ("", "DevNo=1 LocationID=7 Mode=Maskrom", "Maskrom"),
                    ("", "List of rockusb connected(1)", "模式未知"),
                ):
                    fake.adb, fake.ld = adb, flash
                    await page.click("#guideTry")
                    await page.locator("#guideHeading").filter(has_text=expect).wait_for()
                    self.assertFalse(await page.is_visible("#guideBinding"))
                    self.assertFalse(self.b.cfg["adb"])
                fake.ld = ""
                fake.adb = "ADB1 device\nADB2 device"
                await page.click("#guideTry")
                await page.wait_for_selector("#guideBinding")
                self.assertEqual(await page.input_value("#guideTarget"), "")
                self.assertTrue(await page.is_disabled("#guideBind"))
                await page.select_option("#guideTarget", "ADB2")
                fake.adb = "ADB1 device"
                await page.click("#guideBind")
                await page.wait_for_selector('#guideError:has-text("发生变化")')
                self.assertFalse(self.b.cfg["adb"])
                self.assertEqual(await page.input_value("#guideTarget"), "ADB1")
                await page.click("#guideBind")
                await page.wait_for_selector("#guideSkip")
                self.assertEqual(self.b.cfg["adb"], "ADB1")
                await page.click("#guideSkip")
                self.assertFalse(await page.is_visible("#guide"))
                self.assertFalse(self.b.console or fake.writes or outbound or self.ops or errors)
            await browser.close()

    async def test_detection_diagnostics_are_private(self):
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page()
                page.set_default_timeout(7500)
                await self.open_workstation(page, service)
                await page.click("#tutorial")
                for code, label in [("USB_PERMISSION", "无 USB 权限"), ("TOOL_UNAVAILABLE", "工具不可用"),
                                    ("TIMEOUT", "检测超时")]:
                    def unavailable(*args, **kwargs):
                        raise Fault(code, "PRIVATE_ERROR /private/log /dev/security")

                    self.b.run = unavailable
                    await page.click("#guideNext" if code == "USB_PERMISSION" else "#guideTry")
                    await page.locator("#guideFacts").filter(has_text=label).wait_for()
                    await page.click("#guideDiagnose")
                    text = await page.input_value("#handoffText")
                    self.assertIn(label, text)
                    self.assertIn("USB HUB", text)
                    self.assertNotIn("PRIVATE_ERROR", text)
                    self.assertNotIn("/private/", text)
                    await page.keyboard.press("Escape")
            await browser.close()

    async def test_failure_impact_and_handoff_goals(self):
        self.b.run = fake = FakeTools()
        self.b.cfg.update(source=str(self.home))
        (self.home / "parameter.txt").write_text(PARAMETER)
        (self.home / "boot.img").write_bytes(b"boot")
        (self.home / "rootfs.img").write_bytes(b"rootfs")
        for i, fields in enumerate([
            dict(state="failed", attempted=[], code="TARGET_MISMATCH"),
            dict(state="failed", attempted=["boot"], code="TOOL_FAILED"),
            dict(state="succeeded", done=["boot", "reboot"],
                 verification=dict(ok=False, code="VERSION_MISMATCH", error="PRIVATE_VERSION")),
            dict(state="unknown"),
        ]):
            record = dict(job_id="PRIVATE_JOB_"+str(i), request_id="PRIVATE_REQUEST_"+str(i), owner="PRIVATE_OWNER",
                          board="escreen-191", parts=["boot"], started=i+1, done=[], error="PRIVATE_LOG")
            self.b.journal.save(dict(record, **fields))
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page(viewport={"width": 390, "height": 820})
                page.set_default_timeout(8000)
                await self.open_workstation(page, service, professional=True)
                await page.select_option("#inputMode", "folder")
                await page.click("#plan")
                await page.wait_for_selector("#planProblem .problemCard")
                self.assertIn("本次预览没有写入", await page.inner_text("#planProblem"))
                await page.click("#planProblem button")
                self.assertIn("还没有绑定", await page.input_value("#handoffText"))
                await page.keyboard.press("Escape")
                await page.click("#jobsTab")
                cards = page.locator("#jobs .problemCard")
                for i, impact in enumerate(["结果未知", "运行版本与预期不符", "无法排除部分写入", "未开始写入"]):
                    self.assertIn(impact, await cards.nth(i).inner_text())
                await cards.first.locator("button").click()
                self.assertEqual(await page.input_value("#handoffGoal"), "failure")
                texts = set()
                for goal in ("connect", "develop", "failure", "boot", "revise"):
                    await page.select_option("#handoffGoal", goal)
                    text = await page.input_value("#handoffText")
                    self.assertIn("不要重启或重复烧录", text)
                    self.assertNotIn("PRIVATE_", text)
                    self.assertNotIn(str(self.home), text)
                    texts.add(text)
                self.assertEqual(len(texts), 5)
                await page.click("#handoffDetails summary")
                await page.fill("#handoffText", "手动修改的内容")
                await page.select_option("#handoffGoal", "connect")
                await page.select_option("#handoffGoal", "revise")
                self.assertEqual(await page.input_value("#handoffText"), "手动修改的内容")
                self.assertFalse(fake.writes)
            await browser.close()

    async def test_missing_flash_reply_only_queries_original_request(self):
        self.b.run = fake = FakeTools()
        self.b.cfg.update(rockusb="123", source=str(self.home), reset=False)
        (self.home / "parameter.txt").write_text(PARAMETER)
        (self.home / "boot.img").write_bytes(b"boot")
        (self.home / "rootfs.img").write_bytes(b"rootfs")
        requests = []

        async def lose_reply(route):
            body = route.request.post_data_json
            if body["action"] != "flash.run":
                return await route.continue_()
            requests.append(body["params"]["request_id"])
            await route.fetch()
            await route.abort()

        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page()
                page.set_default_timeout(9000)
                await self.open_workstation(page, service, professional=True)
                await page.route("**/v1", lose_reply)
                await page.select_option("#inputMode", "folder")
                await page.uncheck('#parts input[value="rootfs"]')
                await page.click("#plan")
                await page.click("#run")
                await page.wait_for_selector("#submitIssue")
                self.assertIn(requests[0], await page.inner_text("#submitIssue"))
                await page.click("#homeTab")
                await page.reload()
                await page.wait_for_selector('#taskTitle:has-text("待核实")')
                self.assertIn("先核实", await page.inner_text("#stepTitle"))
                await page.click("#taskAction")
                await page.click("#checkSubmission")
                await page.wait_for_selector("#submitIssue", state="hidden")
                self.assertEqual(await page.input_value("#findId"), requests[0])
                self.assertEqual(len(requests), 1)
                self.assertEqual(len(fake.writes), 1)
                self.assertIn("写入完成", await page.inner_text("#jobs"))
            await browser.close()

    async def test_paired_cli_messages_and_private_handoff(self):
        self.b.run = FakeTools()
        self.b.cfg.update(source=str(self.home), port="PRIVATE_PORT")
        errors = []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                service.link = self.link
                page = await browser.new_page(viewport={"width": 1280, "height": 720})
                page.set_default_timeout(9000)
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.on("dialog", lambda d: d.accept())
                await self.open_workstation(page, service)
                await page.wait_for_selector("#assistStart")
                await page.click("#stepAction")
                await page.wait_for_selector('#stepAction:has-text("核对设备")')
                await page.click("#stepAction")
                self.assertEqual(await page.input_value('#guideTarget'), "ADB1")
                await page.keyboard.press("Escape")
                self.assertFalse(self.b.cfg["adb"])
                await page.click("#assistConnect")
                await page.wait_for_selector("#connection[open]")
                await page.keyboard.press("Escape")
                self.link.dispatch("link.pair", self.cfg)
                await self.wait("online")
                await page.click("#proTab")
                await page.wait_for_selector('#agentStatus:has-text("已连接")')
                await page.click("#adbTab")
                await page.focus("#query")
                text = '<img src="https://invalid.example/test"> 请检查 USB 连接。'
                path = self.home / "step.jpg"
                await page.locator("#channels").screenshot(type="jpeg", path=path)
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, str(self.home / ".local/bin/rkctl-remote"), "--board", "escreen-191",
                    "--session", "demo", "notify", "--text", text, "--image", str(path), "--json",
                    stdout=asyncio.subprocess.PIPE, env=dict(os.environ, RKCTL_PROFILE=str(self.home / ".config/rkctl/client.json")))
                output, _ = await proc.communicate()
                self.assertEqual(proc.returncode, 0, output)
                self.assertTrue(json.loads(output)["result"]["id"])
                await page.wait_for_selector("#assistTab.unread")
                self.assertTrue(await page.is_visible("#query:focus"))
                self.assertFalse(await page.is_visible("#assist"))
                await page.click("#assistTab")
                await page.locator(".noticeImage img[src]").evaluate("img => img.decode()")
                self.assertEqual(await page.inner_text(".notice p"), text)
                self.assertEqual(await page.locator(".notice p img").count(), 0)
                self.assertFalse(await page.is_visible("#approvalHint"))
                await page.click(".noticeImage")
                await page.locator("#largeNotice img[src]").evaluate("img => img.decode()")
                await page.keyboard.press("Escape")
                await page.click("#handoff")
                summary = await page.input_value("#handoffText")
                for value in (self.cfg["host"], self.cfg["password"], "ADB1", "PRIVATE_PORT", str(self.home), text):
                    self.assertNotIn(value, summary)
                await page.keyboard.press("Escape")
                await page.reload()
                await page.wait_for_selector(".notice")
                for width in (900, 390, 320):
                    await page.set_viewport_size({"width":width, "height":720})
                    self.assertEqual(await page.evaluate("document.body.scrollWidth"), width)
                await page.click("#clearNotices")
                await page.wait_for_selector("#assistStart")
                self.assertFalse(self.b.notices.head())
                self.assertFalse(self.b.run.writes)
                self.assertEqual(errors, [])
            await browser.close()

    async def test_client_update_consent_and_health(self):
        self.b.run = FakeTools()
        program = await self.connect_legacy_client()
        original = program.read_bytes()
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                service.link = self.link
                page = await browser.new_page(viewport={"width": 390, "height": 844})
                page.set_default_timeout(10000)
                await self.open_workstation(page, service)
                await page.click("#health")
                await page.wait_for_selector('#healthFacts:has-text("不支持发送图文")')
                self.assertIn("待读取", await page.inner_text("#healthFacts"))
                await page.click("#healthAgent")
                await page.wait_for_selector("#updateClient")
                page.once("dialog", lambda dialog: dialog.dismiss())
                await page.click("#updateClient")
                self.assertEqual(program.read_bytes(), original)
                self.assertNotIn("update-client", self.ops)
                await page.click("#checkClient")
                page.once("dialog", lambda dialog: dialog.accept())
                await page.click("#updateClient")
                await page.wait_for_selector('#clientState:has-text("支持图文")')
                self.assertFalse(await page.is_visible("#updateClient"))
                self.assertEqual(self.ops.count("update-client"), 1)
                self.assertEqual(self.ops.count("install"), 0)
                await page.keyboard.press("Escape")
                await page.click("#shortcutsHeading")
                await page.click("#quickFirmware")
                await page.click("#changeSource")
                await page.wait_for_selector("#chooseFolder:enabled")
                await page.keyboard.press("Escape")
                await page.click("#health")
                await page.wait_for_selector('#healthFacts:has-text("SFTP 已读取")')
                self.assertIn("已验证", await page.inner_text("#healthFacts"))
                self.assertEqual(await page.evaluate("document.body.scrollWidth"), 390)
                self.assertFalse(self.b.run.writes)
            await browser.close()

    async def test_compiler_directory_snapshot(self):
        self.b.run = FakeTools()
        self.b.cfg.update(rockusb="123", source=str(self.home))
        (self.home / "parameter.txt").write_text(PARAMETER)
        directory = self.home / "rockdev"
        directory.mkdir()
        (directory / "parameter").write_text(PARAMETER)
        (directory / "boot.img").write_bytes(b"kernel")
        (directory / "rootfs.img").write_bytes(b"rootfs")
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                service.link = self.link
                page = await browser.new_page(viewport={"width": 1280, "height": 720})
                page.set_default_timeout(8000)
                await self.open_workstation(page, service, professional=True)
                self.assertEqual(await page.locator("#inputMode option").all_text_contents(),
                                 ["本机目录", "编译服务器目录 · SFTP"])
                self.assertEqual(await page.input_value("#inputMode"), "sftp")
                self.assertTrue(await page.is_visible("#remoteFolder"))
                self.assertFalse(await page.is_visible("#localFolder"))
                self.assertEqual(await page.locator("#parts input").count(), 0)
                self.assertTrue(await page.is_disabled("#scan"))
                self.assertTrue(await page.is_disabled("#changeSource"))
                await page.click("#firmwareConnect")
                await page.wait_for_selector("#sftpDialog[open]")
                await page.keyboard.press("Escape")
                self.link.dispatch("link.pair", self.cfg)
                await self.wait("online")
                await page.wait_for_selector('#firmwareHost:has-text("已连接")')
                await page.click("#changeSource")
                await page.click('#folderList button:has-text("rockdev")')
                await page.wait_for_selector('#folderInfo:has-text("发现分区表")')
                self.assertFalse(await page.locator("#folderList button").count())
                self.assertNotIn("firmware_dir", self.link.saved)
                await page.click("#chooseFolder")
                self.assertEqual(await page.input_value("#remoteFolder"), "/rockdev")
                await page.uncheck('#parts input[value="rootfs"]')
                self.assertTrue(await page.is_disabled('#parts input[value="userdata"]'))
                self.assertFalse(await page.is_visible("#overrides"))
                await page.click("#plan")
                await page.wait_for_selector("#preview[open]")
                self.assertIn("一次性快照", await page.inner_text("#summary"))
                self.assertNotIn("rootfs.img", await page.inner_text("#summary"))
                self.assertFalse(self.b.run.writes)
                async with page.expect_response(lambda r: r.request.method == "POST" and
                                                r.request.post_data_json["action"] == "flash.discard"):
                    await page.keyboard.press("Escape")
                self.assertFalse(list(self.b.snapshots.iterdir()))
                await page.select_option("#inputMode", "folder")
                await page.wait_for_selector("#parts input")
                await page.reload()
                await page.wait_for_selector("body:not(.locked) #board")
                self.assertEqual(await page.input_value("#inputMode"), "sftp")
                await page.wait_for_selector("#parts input")
                self.assertEqual(await page.input_value("#remoteFolder"), "/rockdev")
                await page.set_viewport_size({"width": 320, "height": 720})
                self.assertEqual(await page.evaluate("document.body.scrollWidth"), 320)
                await page.fill("#remoteFolder", "/changed")
                self.assertEqual(await page.locator("#parts input").count(), 0)
                self.assertTrue(await page.is_disabled("#plan"))
                await page.select_option("#inputMode", "folder")
                await page.wait_for_selector("#parts input")
                self.assertEqual(await page.inner_text("#source"), str(self.home))
            await browser.close()

    async def test_local_folder_picker(self):
        self.b.run = FakeTools()
        self.b.cfg.update(source=str(self.home))
        parent = self.home / "SDK 目录"
        folder = parent / "rockdev"
        folder.mkdir(parents=True)
        (parent / ".hidden").mkdir()
        (parent / "not-a-directory").write_text("sample")
        (folder / "parameter.txt").write_text(PARAMETER)
        (folder / "boot.img").write_bytes(b"kernel")
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page(viewport={"width": 320, "height": 720})
                page.set_default_timeout(8000)
                await self.open_workstation(page, service, professional=True)
                await page.select_option("#inputMode", "folder")
                await page.click("#changeSource")
                await page.click('#folderList button:has-text("SDK 目录")')
                await page.wait_for_selector('#folderList button:has-text("rockdev")')
                self.assertEqual(await page.locator("#folderList button").count(), 1)
                await page.check("#folderHidden")
                self.assertEqual(await page.locator("#folderList button").count(), 2)
                await page.fill("#folderFilter", "rock")
                await page.click("#folderList button")
                await page.wait_for_selector('#folderInfo:has-text("parameter.txt")')
                self.assertTrue(await page.eval_on_selector("#folderPicker", "d=>d.scrollWidth<=d.clientWidth"))
                await page.click("#folderUp")
                await page.click('#folderList button:has-text("rockdev")')
                await page.wait_for_selector('#folderInfo:has-text("parameter.txt")')
                await page.click('#folderTrail button:has-text("SDK 目录")')
                await page.wait_for_selector('#folderList button:has-text("rockdev")')
                await page.keyboard.press("Escape")
                self.assertEqual(self.b.cfg["source"], str(self.home))
                await page.click("#changeSource")
                await page.click('#folderList button:has-text("SDK 目录")')
                await page.click('#folderList button:has-text("rockdev")')
                await page.click("#chooseFolder")
                await page.wait_for_selector('#parts input[value="boot"]')
                self.assertEqual(self.b.cfg["source"], str(folder))
                await page.click("#settings")
                await page.click('[data-folder="source"]')
                await page.click("#folderUp")
                await page.click("#chooseFolder")
                self.assertEqual(await page.input_value("#sourcePath"), str(parent))
                await page.keyboard.press("Escape")
                self.assertEqual(self.b.cfg["source"], str(folder))
                self.assertFalse(self.b.run.writes)
            await browser.close()

    async def test_usb_setup_hints(self):
        self.b.run = fake = FakeTools()
        fake.adb = fake.fb = fake.ld = ""
        status = self.b.status
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            for system, hint in (("darwin", "解锁 Mac"), ("linux", "plugdev"),
                                 ("win32", "DriverInstall.exe")):
                with self.subTest(system=system), listener(self.b) as service, patch.object(
                        self.b, "status", side_effect=lambda remote: dict(status(remote), system=system)):
                    page = await browser.new_page()
                    page.set_default_timeout(8000)
                    await self.open_workstation(page, service, professional=True)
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
                await page.wait_for_selector("body:not(.locked) #board")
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

    async def test_remembered_browser_restart_and_logout(self):
        password = secrets.token_urlsafe(20)
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                port = service.server_port
                url = service.launch_url()
                page = await browser.new_page(viewport={"width":320,"height":600})
                page.set_default_timeout(8000)
                await page.goto(url)
                await self.check_setup_dialog(page)
                await page.fill("#passcode", password)
                await page.fill("#confirmPassword", password)
                self.assertTrue(await page.is_hidden("#rememberTerm"))
                await page.check("#rememberDevice")
                self.assertTrue(await page.is_visible("#rememberTerm"))
                self.assertEqual(await page.locator("#rememberMinutes option").evaluate_all("rows=>rows.map(o=>o.value)"),
                                 ["1440", "10080", "43200", "525600", "0"])
                await page.select_option("#rememberMinutes", "0")
                await page.click("#loginSubmit")
                await page.wait_for_selector("body:not(.locked) #board")
                saved = await page.context.storage_state()
                self.assertNotIn(password, json.dumps(saved))
                self.assertEqual(len(saved["cookies"]), 1)
                cookie = saved["cookies"][0]
                self.assertEqual(cookie["path"], "/unlock")
                self.assertTrue(cookie["httpOnly"])
                self.assertEqual(cookie["sameSite"], "Strict")
                self.assertNotIn(cookie["value"], await page.evaluate("JSON.stringify(localStorage)+document.cookie"))
                old = await page.evaluate("sessionStorage.getItem('rk-local')")
                self.assertNotIn(old, json.dumps(saved))
                self.assertTrue(service.auth.valid(old))
                await page.context.close()
            with listener(self.b, port=port) as service:
                self.assertFalse(service.auth.valid(old))
                context = await browser.new_context(storage_state=saved)
                context.set_default_timeout(8000)
                page = await context.new_page()
                await page.goto(url)
                await page.wait_for_selector("body:not(.locked) #board")
                self.assertFalse(await page.is_visible("#login"))
                # The next background poll finds an expired 12-hour tab session.
                with service.auth.session_lock:
                    service.auth.sessions.clear()
                async with page.expect_event("load"):
                    await page.evaluate("poll()")
                await page.wait_for_selector("body:not(.locked) #board")
                self.assertFalse(await page.is_visible("#login"))
                other = await context.new_page()
                await other.goto(url)
                await other.wait_for_selector("body:not(.locked) #board")
                second = await other.evaluate("sessionStorage.getItem('rk-local')")
                self.assertTrue(service.auth.valid(second))
                isolated = await browser.new_page()
                await isolated.goto(url)
                await isolated.wait_for_selector("#login[open]")
                await page.click("#logout")
                await page.wait_for_selector("#login[open]")
                await other.wait_for_selector("#login[open]")
                self.assertFalse(service.auth.valid(second))
                self.assertFalse(await context.cookies())
                self.assertFalse(await page.evaluate("localStorage.getItem('boardduet-device')"))
                replay = await browser.new_context(storage_state=saved)
                tab = await replay.new_page()
                await tab.goto(url)
                await tab.wait_for_selector("#login[open]")
                self.assertFalse(await tab.is_checked("#rememberDevice"))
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
                await page.wait_for_selector("body:not(.locked) #board")
                self.assertEqual(await page.evaluate("performance.timeOrigin"), start)

                await other.click("#loginSubmit")
                await other.wait_for_selector("#loginError")
                self.assertFalse(await other.is_visible("#confirmPassword"))
                self.assertEqual(await other.input_value("#passcode"), "")
                self.assertEqual(await other.inner_text("#loginSubmit"), "登录")
                await other.fill("#passcode", password)
                await other.keyboard.press("Enter")
                await other.wait_for_selector("body:not(.locked) #board")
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
                await page.wait_for_selector("body:not(.locked) #board")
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
                    self.assertEqual(await page.locator('#loginForm input[type="password"]:visible').count(), 1)
                    self.assertFalse(await page.is_checked("#rememberDevice"))
                    self.assertFalse(await page.is_visible("#confirmPassword"))
                    await page.fill("#passcode", "not-the-password")
                    await page.click("#loginForm button")
                    await page.locator("#loginError").get_by_text("不正确", exact=False).wait_for()
                    self.assertTrue(await page.is_visible("#passcode:focus"))
                    self.assertEqual(await page.input_value("#passcode"), "")
                    await page.fill("#passcode", password)
                    await page.keyboard.press("Enter")
                    await page.wait_for_selector("body:not(.locked) #board")
                    self.assertNotIn(password, await page.evaluate("JSON.stringify(sessionStorage)+JSON.stringify(localStorage)"))
                    self.assertFalse(await page.context.cookies())
                    await page.click("#proTab")
                    await page.click("#serialTab")
                    self.b.journal.add("serial", "LOGGED_IN")
                    await page.get_by_text("LOGGED_IN", exact=False).first.wait_for()
                    await page.reload()
                    await page.wait_for_selector("body:not(.locked) #board")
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
                    await page.check("#rememberDevice")
                    await page.keyboard.press("Enter")
                    await page.wait_for_selector("#unavailable")
                    cookie, = await page.context.cookies()
                    self.assertEqual(cookie["secure"], address.startswith("https:"))
                    await page.click("#backLocal")
                    await page.wait_for_selector("body:not(.locked) #board")
                    await page.close()
            await browser.close()

    async def test_old_running_service_keeps_ordinary_workstation_usable(self):
        from boardduet.server import Handler
        from boardduet.web_assets import WEB_FILES
        self.b.run = FakeTools()
        errors, urls = [], []
        original = Handler.describe_workstation
        def legacy(handler, result, *args):
            original(handler, result, *args)
            result.pop("programs", None)
            result.pop("home_programs", None)
            result.pop("compiler", None)
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page()
            page.set_default_timeout(8000)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("request", lambda r: urls.append(r.url))
            with listener(self.b) as service, patch.object(Handler, "describe_workstation", legacy), \
                    patch.dict(WEB_FILES):
                WEB_FILES.pop("/programs.js")
                WEB_FILES.pop("/pgs.js")
                old = service.stations.status()
                old.pop("program_link")
                old.pop("program_targets")
                with patch.object(service.stations, "status", return_value=old):
                    await self.open_workstation(page, service)
                    await page.click("#remote")
                    await page.wait_for_selector("#legacyPrograms")
                    self.assertFalse(await page.is_visible("#programAccess"))
                    self.assertFalse(await page.is_visible("#pgsStation"))
                    await page.keyboard.press("Escape")
                    await page.click("#proTab")
                    await page.wait_for_selector("#channels .channel")
                    self.assertFalse(any(url.endswith(("/programs.js", "/pgs.js")) for url in urls))
                    self.assertFalse(errors)
            await browser.close()

    @unittest.skipUnless(sys.platform == "linux", "Linux program broker")
    async def test_program_channel_from_connected_station(self):
        from boardduet.pairing import client_program
        from tests.test_programs import enroll
        from tests.test_station_cli import cli
        agent = self.link
        server, desktop = self.start_server()
        desktop.link = agent
        await asyncio.to_thread(enroll, server)
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1")
        self.link.dispatch("station.connect", self.cfg)
        await self.wait("online")
        errors = []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            page.set_default_timeout(10000)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            await self.open_workstation(page, desktop)
            await page.select_option("#station", index=1)
            await page.wait_for_selector('#board:has-text("linux")')
            await page.click("#assistConnect")
            await page.click("#reuseProgram")
            await page.wait_for_selector("#programDialog[open] #toggleProgramChannel")
            self.assertEqual(await page.input_value("#station"), "")
            await page.click("#toggleProgramChannel")
            await page.wait_for_selector("#programUser")
            self.assertEqual(await page.input_value("#programCompiler"), "connected")
            self.assertTrue(await page.is_disabled("#programTarget"))
            self.assertEqual(await page.input_value("#programTarget"), "local")
            self.assertEqual(await page.input_value("#programScope"), "full")
            await page.select_option("#programScope", "read")
            await page.fill("#programUser", "builder")
            with patch("boardduet.program_bridge.program_uid", return_value=20001), \
                    patch("boardduet.program_bridge.peer_uid", return_value=20001):
                await page.click("#programSubmit")
                await page.wait_for_selector("#programResult")
                grant, = self.b.programs.summary()
                self.assertEqual(grant["status"], "pending")
                self.assertTrue(await page.locator("#programDialog").evaluate("el => el.scrollWidth <= el.clientWidth"))
                self.assertIn(grant["handle"], await page.inner_text("#programArgs"))
                rows = page.locator("#programRows")
                await rows.get_by_text("批准申请", exact=True).click()
                await rows.get_by_text("等待程序验证", exact=False).wait_for()
                await page.evaluate("""() => Object.defineProperty(navigator, 'clipboard',
                    {value: {writeText: async value => {globalThis.copied = value;}}})""")
                await rows.get_by_text("复制给 AI", exact=True).click()
                handoff = await page.evaluate("globalThis.copied")
                self.assertIn("--program "+grant["handle"], handoff)
                self.assertIn("tools/escreen device status --station="+grant["target"], handoff)
                self.assertIn("web serve --program "+grant["handle"], handoff)
                self.assertTrue(grant["target"].startswith("program-"))
                self.assertEqual(handoff.count("--session=pgs"), 2)
                self.assertNotIn(desktop.secret, handoff)
                self.assertNotIn(self.b.programs.grants[grant["id"]]["ticket"], handoff)
                await page.evaluate("() => {navigator.clipboard.writeText = async () => {throw new Error('denied');};}")
                await rows.get_by_text("复制给 AI", exact=True).click()
                await page.wait_for_selector("#programText")
                self.assertEqual(await page.input_value("#programText"), handoff)
                args = ("--program", grant["handle"], "--board", grant["board"])
                await asyncio.to_thread(cli, self.home, *args, "doctor", remote=True)
                await rows.get_by_text("回连已验证", exact=False).wait_for()
                await page.click("#programDialog [data-close]")
                await asyncio.to_thread(cli, self.home, *args, "notify", "--text", "来自受限程序",
                                        "--image", str(Path(__file__).parents[1]/"docs/images/agent-notices.png"), remote=True)
                await page.wait_for_selector('#noticeList:has-text("来自受限程序")')
                await page.locator("#noticeList img").evaluate("img => img.decode()")
                self.assertIn("受限程序", await page.inner_text("#noticeList"))
                self.assertFalse(self.b.pending or self.server_board.notices.messages())
                await page.click("#assistConnect")
                await rows.get_by_text("已收到程序图文", exact=False).wait_for()
                await page.click("#programDialog details:last-of-type summary")
                async with page.expect_download() as download:
                    await page.click("#downloadProgram")
                self.assertEqual((await (await download.value).path()).read_bytes(), client_program())
                page.once("dialog", lambda d: asyncio.create_task(d.accept()))
                await page.click("#toggleProgramChannel")
                await rows.get_by_text("已记住 · 当前未接入", exact=True).wait_for()
                self.assertFalse(await rows.get_by_text("复制给 AI", exact=True).count())
                await rows.get_by_text("撤销授权", exact=True).click()
                await rows.get_by_text("暂无程序申请", exact=False).wait_for()
            self.assertEqual(self.link.phase, "online")
            self.assertFalse(self.link.saved["share"] or agent.paired.exists() or self.b.programs.grants)
            self.assertEqual(self.ops, ["join", "ports"])
            self.assertFalse(errors, errors)
            await browser.close()

    @unittest.skipUnless(sys.platform == "linux", "Linux program broker")
    async def test_compiler_choices_and_read_only_web_check(self):
        agent = self.link
        server, desktop = self.start_server()
        desktop.link = agent
        desktop.linux_server = False  # The USB desktop cannot compile locally.
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1")
        self.server_board.cfg.update(board=self.b.cfg["board"], adb="")
        self.server_board.run.adb = ""
        project_fixture(self.home, sdk="SDK_MISSING")
        errors = []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            usb = await browser.new_page(viewport={"width":1280,"height":800})
            linux = await browser.new_page(viewport={"width":390,"height":844})
            for page, service in ((usb, desktop), (linux, server)):
                page.set_default_timeout(10000)
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                await self.open_workstation(page, service)
            await usb.click("#pgsOpen")
            self.assertIn("未连接编译端", await usb.inner_text("#pgsSummary"))
            self.assertTrue(await usb.is_disabled("#pgsCheck"))
            with patch.object(desktop.sftp, "source_status", return_value=dict(desktop.sftp.source_status(), phase="online")):
                await usb.wait_for_selector('#pgsSummary:has-text("只有文件连接")')
                self.assertIn("SFTP", await usb.inner_text("#pgsHint"))
            self.link.dispatch("station.connect", self.cfg)
            await self.wait("online")
            await usb.click("#pgsRefresh")
            await usb.wait_for_selector('#pgsSummary:has-text("未开启受限通道")')
            connection = self.link.status()["program_link"]["connection"]
            await asyncio.to_thread(self.link.set_program_channel, dict(enabled=True,connection=connection))
            await usb.click("#pgsRefresh")
            await usb.wait_for_selector('#pgsSummary:has-text("尚未授权")')
            with patch("boardduet.program_bridge.program_uid", return_value=20001), \
                    patch("boardduet.program_bridge.peer_uid", return_value=20001):
                await usb.click("#pgsAuthorize")
                await usb.wait_for_selector("#programApply[open]")
                self.assertEqual(await usb.input_value("#programCompiler"), "connected")
                self.assertEqual(await usb.input_value("#programTarget"), "local")
                self.assertEqual(await usb.input_value("#programScope"), "full")
                await usb.fill("#programUser", "builder")
                await usb.select_option("#programScope", "version")
                await usb.click("#programSubmit")
                await usb.wait_for_selector("#programResult")
                grant, = self.b.programs.summary()
                await usb.click("#programDialog [data-close]")
                await usb.click("#pgsOpen")
                await usb.wait_for_selector('#pgsSummary:has-text("等待接板人批准")')
                await usb.click("#pgsAuthorize")
                await usb.locator("#programRows").get_by_text("批准申请", exact=True).click()
                await usb.wait_for_selector('#programRows:has-text("已批准")')
                await usb.click("#programDialog [data-close]")
                await usb.click("#pgsOpen")
                await usb.wait_for_selector('#pgsSummary:has-text("项目尚未接入")')
                await usb.evaluate("""() => Object.defineProperty(navigator, 'clipboard',
                    {value: {writeText: async () => {throw new Error('denied');}}})""")
                await usb.click("#pgsCopy")
                await usb.wait_for_selector("#pgsText")
                handoff = await usb.input_value("#pgsText")
                self.assertIn("web serve --program "+grant["handle"], handoff)
                self.assertNotIn(self.b.programs.grants[grant["id"]]["ticket"], handoff)
                worker, _ = await self.start_project(self.home, grant)
                await usb.click("#pgsRefresh")
                await usb.wait_for_selector("#pgsCheck:enabled")
                await linux.click("#pgsOpen")
                await linux.click("#pgsRefresh")
                await linux.wait_for_function("() => document.querySelector('#pgsTarget').options.length >= 2")
                await linux.select_option("#pgsTarget", grant["target"])
                for page in (usb, linux):
                    await page.click("#pgsCheck")
                    await page.wait_for_selector('#pgsDevice:has-text("ADB 在线")')
                    self.assertIn("未找到 SDK", await page.inner_text("#pgsSdk"))
                    self.assertIn("0.1.0", await page.inner_text("#pgsCli"))
                    self.assertEqual(await page.text_content("#pgsOpenLabel"), "缺少 SDK")
                    self.assertNotIn(grant["id"][-8:], await page.text_content("#pgsHomeGrant"))
                    self.assertFalse(await page.is_visible("#pgsManual"))
                    self.assertEqual(await page.input_value("#pgsTarget"), grant["target"])
                    self.assertEqual(await page.input_value("#station"), "")
                    self.assertNotIn("PRIVATE", await page.inner_text("#pgsDialog"))
                    self.assertTrue(await page.locator("#pgsDialog").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                self.assertFalse(self.b.programs.summary()[0].get("used"))
                self.assertFalse(self.link.saved["share"])
                self.assertFalse(server.stations.status()["devices"])
                await linux.select_option("#pgsTarget", "local")
                self.assertTrue(await linux.is_disabled("#pgsCheck"))
                self.assertNotIn("在线", await linux.inner_text("#pgsDevice"))
                await linux.click("#pgsAuthorize")
                await linux.wait_for_selector("#programApply[open]")
                self.assertEqual(await linux.input_value("#programCompiler"), "local")
                self.assertEqual(await linux.input_value("#programTarget"), "local")
                self.assertFalse(await linux.input_value("#programUser"))
                await linux.click("#programDialog [data-close]")
                async def interrupt_status(route):
                    if route.request.post_data_json["action"] == "doctor":
                        await route.abort()
                    else:
                        await route.continue_()
                await usb.route("**/v1", interrupt_status)
                await usb.wait_for_selector('#pgsSummary:has-text("工作台已断开")')
                self.assertTrue(await usb.is_disabled("#pgsCheck"))
                self.assertNotIn("在线", await usb.inner_text("#pgsDevice"))
                await usb.unroute("**/v1")
                await usb.wait_for_selector("#pgsCheck:enabled")
                self.assertNotIn("在线", await usb.inner_text("#pgsDevice"))
                self.b.run.adb = ""
                await usb.click("#pgsCheck")
                await usb.wait_for_selector('#pgsDevice:has-text("离线")')
                worker.terminate()
                await worker.wait()
                await usb.click("#pgsRefresh")
                await usb.wait_for_selector('#pgsSummary:has-text("原项目已退出")')
                self.assertTrue(await usb.is_disabled("#pgsCheck"))
                await usb.click("#pgsDialog [data-close]")
                await usb.click("#health")
                self.assertIn("编译与设备", await usb.inner_text("#healthFacts"))
                await usb.click("#pgsHealth")
                await usb.wait_for_selector("#pgsDialog[open]")
                self.assertFalse(errors, errors)
            await browser.close()

    @unittest.skipUnless(sys.platform == "linux", "Linux program broker")
    async def test_each_screenshot_needs_physical_consent_and_never_reuses_pixels(self):
        server, desktop = self.start_server()
        desktop.linux_server = False
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1")
        self.server_board.cfg.update(board=self.b.cfg["board"], adb="")
        project_fixture(self.home)
        errors = []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            usb = await browser.new_page(viewport={"width":1280,"height":800})
            linux = await browser.new_page(viewport={"width":390,"height":844})
            for page, service in ((usb, desktop), (linux, server)):
                page.set_default_timeout(11000)
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                await self.open_workstation(page, service)
            self.link.dispatch("station.connect", self.cfg)
            await self.wait("online")
            cid = self.link.status()["program_link"]["connection"]
            await asyncio.to_thread(self.link.set_program_channel, dict(enabled=True, connection=cid))
            with patch("boardduet.program_bridge.program_uid", return_value=20001), \
                    patch("boardduet.program_bridge.peer_uid", return_value=20001), \
                    patch("boardduet.screen.read_frame", side_effect=fake_frame) as reader:
                await usb.click("#pgsOpen")
                await usb.click("#pgsRefresh")
                await usb.click("#screenAccess")
                self.assertEqual(await usb.input_value("#programScope"), "screen")
                await usb.fill("#programUser", "builder")
                await usb.click("#programSubmit")
                await usb.locator("#programRows").get_by_text("批准申请", exact=True).click()
                await usb.wait_for_selector('#programRows:has-text("已批准")')
                grant, = self.b.programs.summary()
                await self.start_project(self.home, grant, "EScreen")
                await usb.click("#programDialog [data-close]")
                for page in (usb, linux):
                    await page.click("#pgsOpen")
                    await page.click("#pgsRefresh")
                    if page is linux:
                        await page.select_option("#pgsTarget", grant["target"])
                    await page.wait_for_selector("#pgsCheck:enabled")
                    self.assertTrue(await page.is_disabled("#screenStart"))
                    await page.click("#pgsCheck")
                    await page.wait_for_selector("#screenStart:enabled")
                await usb.click("#screenStart")
                await usb.wait_for_selector('#screenReview:has-text("接板电脑上的申请网页")')
                self.assertTrue(await usb.locator("#screenReview .primary").evaluate(
                    "button=>button.getBoundingClientRect().bottom<=document.querySelector('#pgsDialog .actions').getBoundingClientRect().top"))
                reader.assert_not_called()
                await usb.locator("#screenReview").get_by_text("允许本次截图").click()
                await usb.wait_for_selector("#screenImage")
                self.assertEqual(reader.call_count, 1)
                self.assertEqual(await usb.locator("#screenImage").evaluate("img=>[img.naturalWidth,img.naturalHeight]"), [536,240])
                async with usb.expect_download() as download:
                    await usb.click("#screenSave")
                self.assertTrue((await download.value).suggested_filename.endswith(".png"))
                await usb.click("#screenStart")
                self.assertIsNone(await usb.get_attribute("#screenImage", "src"))
                await usb.locator("#screenReview").get_by_text("拒绝截图").click()
                await usb.wait_for_selector('#screenStatus:has-text("已拒绝")')
                self.assertTrue(await usb.is_hidden("#screenSave"))
                self.assertEqual(reader.call_count, 1)
                await usb.click("#pgsDialog [data-close]")
                await linux.click("#screenStart")
                await usb.wait_for_selector('#programAlert:has-text("核对截图申请")')
                self.assertTrue(await linux.is_hidden("#screenReview"))
                await usb.click("#programAlert")
                await usb.wait_for_selector('#programRows:has-text("编译端的申请网页")')
                await usb.locator("#programRows").get_by_text("允许本次截图").click()
                await linux.wait_for_selector("#screenImage")
                self.assertTrue(await linux.locator("#pgsDialog").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                await linux.select_option("#pgsTarget","local")
                self.assertIsNone(await linux.get_attribute("#screenImage","src"))
                self.assertEqual(reader.call_count, 2)
                extra = await asyncio.to_thread(self.link.request_connected, dict(
                    connection=self.link.status()["program_link"]["connection"], board=self.b.cfg["board"],
                    user="builder", minutes=1440, scope="read"))
                self.b.programs.manage("program.approve", dict(id=extra["id"], board=self.b.cfg["board"]))
                await usb.click("#programDialog [data-close]")
                await usb.click("#pgsOpen")
                await usb.click("#pgsRefresh")
                await usb.select_option("#pgsGrant", extra["id"])
                await usb.click("#screenAccess")
                self.assertEqual(await usb.input_value("#pgsGrant"), grant["id"])
                self.assertEqual(len(self.b.programs.summary()), 2)
                self.assertFalse(errors or self.b.notices.messages() or self.b.run.writes, errors)
            await browser.close()

    @unittest.skipUnless(sys.platform == "linux", "Linux broker and web project")
    async def test_deploy_from_both_ends_only_usb_can_approve(self):
        server, desktop = self.start_server()
        desktop.linux_server = False
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1")
        self.server_board.cfg.update(board=self.b.cfg["board"], adb="")
        project_fixture(self.home)
        device, errors = FakeDeployment(), []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            usb = await browser.new_page(viewport={"width":1280,"height":800})
            linux = await browser.new_page(viewport={"width":390,"height":844})
            for page, service in ((usb, desktop), (linux, server)):
                page.set_default_timeout(12000)
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                await self.open_workstation(page, service)
            self.link.dispatch("station.connect", self.cfg)
            await self.wait("online")
            cid = self.link.status()["program_link"]["connection"]
            await asyncio.to_thread(self.link.set_program_channel, dict(enabled=True, connection=cid))
            with patch("boardduet.program_bridge.program_uid", return_value=20001), \
                    patch("boardduet.program_bridge.peer_uid", return_value=20001), \
                    patch("boardduet.deployment.exchange", side_effect=device):
                await usb.click("#pgsOpen")
                await usb.click("#pgsRefresh")
                await usb.click("#deployAccess")
                self.assertEqual(await usb.input_value("#programScope"), "deploy")
                await usb.fill("#programUser", "builder")
                await usb.click("#programSubmit")
                await usb.locator("#programRows").get_by_text("批准申请", exact=True).click()
                await usb.wait_for_selector('#programRows:has-text("已批准")')
                grant, = self.b.programs.summary()
                first, ready = await self.start_project(self.home, grant, "EScreen")
                await usb.click("#programDialog [data-close]")
                for page in (usb, linux):
                    await page.click("#pgsOpen")
                    await page.click("#pgsRefresh")
                    if page is linux:
                        await page.select_option("#pgsTarget", grant["target"])
                    await page.click("#pgsCheck")
                    await page.click("#deployList")
                    await page.select_option("#deployPick", device.pick)
                    await page.click("#deploySubmit")
                    await page.wait_for_selector('#deployReceipt:has-text("1.1.0")')
                    self.assertFalse(device.applied)
                    self.assertTrue(await page.locator("#pgsDialog").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                    if page is usb:
                        await usb.locator("#deployReceipt").get_by_text("拒绝方案").click()
                        await usb.wait_for_selector('#deployReceipt:has-text("未执行")')
                        await usb.click("#pgsDialog [data-close]")
                await linux.wait_for_selector('#deployReceipt:has-text("等待接板人确认")')
                self.assertFalse(await linux.locator("#deployReceipt button").count())
                await usb.click("#programAlert")
                card = usb.locator("#programRows .deployCard")
                await card.get_by_text("确认安装").wait_for()
                self.assertTrue(await card.get_by_text("确认安装").is_disabled())
                await card.locator("input").check()
                await card.get_by_text("确认安装").click()
                await linux.wait_for_selector('#deployReceipt:has-text("已核对安装版本")')
                _, other = await self.start_project(self.home, grant, "Other")
                await linux.click("#pgsRefresh")
                await linux.select_option("#pgsProject", other["result"]["id"])
                self.assertTrue(await linux.is_hidden("#deployReceipt"))
                await linux.select_option("#pgsProject", ready["result"]["id"])
                await linux.wait_for_selector('#deployReceipt:has-text("已核对安装版本")')
                first.terminate()
                await first.wait()
                _, replacement = await self.start_project(self.home, grant, "EScreen")
                await linux.click("#pgsRefresh")
                await linux.select_option("#pgsProject", replacement["result"]["id"])
                self.assertTrue(await linux.is_hidden("#deployReceipt"))
                self.assertEqual(len(device.applied), 1)
                self.assertFalse(self.b.run.writes or errors, errors)
            await browser.close()

    @unittest.skipUnless(sys.platform == "linux" and os.geteuid() != 0, "Linux SSH fixture")
    async def test_direct_compiler_without_second_workstation(self):
        self.enable_direct()
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1")
        project_fixture(self.home)
        errors = []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            page.set_default_timeout(10500)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            with listener(self.b) as service, patch("boardduet.screen.read_frame", side_effect=fake_frame):
                self.link = service.stations
                await self.open_workstation(page, service)
                await page.click("#remote")
                self.assertEqual(await page.input_value("#serverMode"), "direct")
                self.assertFalse(await page.is_visible("#shareDevice"))
                await page.fill("#serverHost", self.cfg["host"])
                await page.fill("#serverPort", str(self.cfg["port"]))
                await page.click("#joinServer")
                await page.fill("#serverPassword", self.cfg["password"])
                await page.click("#joinServer")
                await page.wait_for_selector("#programDialog[open] #programUser")
                self.assertTrue(await page.locator("#programUser").evaluate("el=>el.readOnly"))
                self.assertTrue(await page.is_checked('#programTerm input[value="0"]'))
                self.assertFalse(await page.is_visible("#toggleProgramChannel"))
                self.assertEqual(await page.input_value("#station"), "")
                await page.select_option("#programScope", "ask")
                await page.click("#programSubmit")
                rows = page.locator("#programRows")
                await rows.get_by_text("批准申请", exact=True).click()
                await rows.get_by_text("接入已有工程", exact=True).click()
                await page.wait_for_selector("#directProject")
                await page.evaluate("""() => Object.defineProperty(navigator, 'clipboard',
                    {value: {writeText: async value => {globalThis.copied = value;}}})""")
                await page.click("#pgsCopy")
                copied = await page.evaluate("globalThis.copied")
                self.assertIn("run.py device status", copied)
                self.assertNotIn(service.secret, copied)
                self.assertNotIn("web serve", copied)
                await page.click("#pickProject")
                await page.wait_for_selector("#chooseFolder:enabled")
                await page.click("#chooseFolder")
                self.assertEqual(await page.input_value("#projectFolder"), "/")
                # The fixture's SFTP view is chrooted, unlike its login shell.
                await page.fill("#projectFolder", str(self.home))
                page.once("dialog", lambda dialog: dialog.accept())
                await page.click("#attachProject")
                await page.wait_for_selector('#pgsDevice:has-text("ADB 在线")')
                self.assertTrue(await page.locator("#pgsDialog").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                await page.click("#screenStart")
                await page.locator("#screenReview").get_by_text("允许本次截图").click()
                await page.wait_for_selector("#screenImage")
                await page.click("#pgsDialog [data-close]")
                await page.click("#remote")
                await page.click("#leaveServer")
                await self.wait("idle")
                self.assertFalse(self.b.programs.grants or self.b.run.writes or errors, errors)
                self.assertEqual(len(self.b.programs.offline()), 1)
                await page.wait_for_selector("#serverHost:visible")
                await page.fill("#serverPassword", self.cfg["password"])
                await page.click("#joinServer")
                await rows.get_by_text("已恢复授权", exact=False).wait_for()
                self.assertFalse(await rows.get_by_text("批准申请", exact=True).count())
                await rows.get_by_text("复制给 Copilot", exact=True).click()
                new_entry = await page.evaluate("globalThis.copied")
                self.assertIn("run.py device status", new_entry)
                self.assertNotEqual(copied, new_entry)
                await rows.get_by_text("撤销授权", exact=True).click()
                await rows.get_by_text("暂无程序申请", exact=False).wait_for()
                self.assertFalse(self.b.programs.offline() or errors, errors)
                self.assertEqual(self.ops, ["direct", "direct"])
            await browser.close()

    async def test_default_connection_selects_server(self):
        server, client = self.start_server()
        self.server_board.cfg["adb"] = ""
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page()
            page.set_default_timeout(10000)
            await self.open_workstation(page, client)
            await page.wait_for_selector("#station")
            await page.click("#remote")
            await page.select_option("#serverMode", "station")
            await page.check("#shareDevice")
            await page.fill("#serverHost", "another-host")
            self.assertFalse(await page.is_checked("#shareDevice"))
            self.assertFalse(await page.is_visible("#shareHint"))
            await page.fill("#serverHost", self.cfg["host"])
            await page.fill("#serverPort", str(self.cfg["port"]))
            self.assertFalse(await page.is_checked("#shareDevice"))
            await page.click("#joinServer")
            await page.fill("#serverPassword", self.cfg["password"])
            await page.click("#joinServer")
            await page.locator("#board").get_by_text("linux", exact=True).wait_for()
            self.assertFalse(server.stations.status()["devices"])
            await page.click("#tutorial")
            self.assertTrue(await page.is_visible("#guideSwitch"))
            await page.click("#guideNext")
            await page.click("#guideBind")
            await page.wait_for_selector("#guideSkip")
            await page.click("#guideSkip")
            self.assertEqual(self.server_board.cfg["adb"], "ADB1")
            self.assertFalse(self.b.cfg["adb"] or self.server_board.run.writes)
            self.b.run = FakeTools()
            self.submit_proposal("LOCAL_PRIVATE_REQUEST")
            await page.wait_for_selector("#localReviews")
            self.assertIn("服务器设备", await page.inner_text("#siteLabel"))
            await page.click("#allTasks")
            self.assertNotIn("LOCAL_PRIVATE_REQUEST", await page.inner_text("#records"))
            self.assertFalse(await page.locator("#records .reviewPlan").count())
            await page.keyboard.press("Escape")
            await page.click("#remote")
            await page.click("#leaveServer")
            await page.locator("#board").get_by_text("未连接设备", exact=True).wait_for()
            self.assertEqual(self.b.cfg["board"], "escreen-191")
            await self.wait("idle")
            await browser.close()

    async def test_station_collaboration_and_sftp_selection(self):
        agent = self.link
        server, client = self.start_server()
        client.link = agent
        self.b.run = FakeTools()
        self.b.cfg.update(board="desktop", rockusb="123")
        (self.home / "parameter.txt").write_text(PARAMETER)
        (self.home / "boot.img").write_bytes(b"workstation")
        other = self.home / "extra"
        other.mkdir()
        (other / "parameter.txt").write_text(PARAMETER)
        (other / "boot.img").write_bytes(b"other compiler")
        extra = await self.sftp_only_server(other)
        self.addAsyncCleanup(asyncio.to_thread, client.sftp.close)
        self.link.dispatch("station.connect", self.cfg)
        await self.wait("online")
        self.b.notices.publish("my-agent", dict(text="LOCAL_INBOX"))
        self.server_board.notices.publish("other-agent", dict(text="PRIVATE_SERVER_INBOX"))
        errors = []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width": 1280, "height": 720})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.set_default_timeout(10000)
            await self.open_workstation(page, client, professional=True)
            await page.wait_for_selector('#firmwareHost:has-text("已连接")')
            self.assertEqual(await page.input_value("#firmwareServer"), "station")
            await page.click("#changeSource")
            await page.click("#chooseFolder")
            await page.wait_for_selector('#parts input[value="boot"]')
            self.assertFalse(agent.paired.exists())
            await page.select_option("#station", index=1)
            await page.wait_for_selector('#board:has-text("linux")')
            await page.click("#assistTab")
            await page.wait_for_selector('#noticeList:has-text("LOCAL_INBOX")')
            self.assertNotIn("PRIVATE_SERVER_INBOX", await page.inner_text("#noticeList"))
            await page.click("#assistConnect")
            await page.wait_for_selector("#localAgentHint")
            self.assertFalse(await page.is_visible("#grants"))
            await page.keyboard.press("Escape")
            await page.select_option("#inputMode", "sftp")
            await page.wait_for_selector('#parts input[value="boot"]')
            self.assertEqual(await page.input_value("#remoteFolder"), "/")
            await page.select_option("#firmwareServer", "new")
            await page.fill("#sftpHost", extra["host"])
            await page.fill("#sftpPort", str(extra["port"]))
            await page.click("#startSftp")
            await page.wait_for_selector("#sftpLogin")
            self.assertEqual(await page.inner_text("#sftpKey"), extra["fingerprint"])
            await page.fill("#sftpPassword", extra["password"])
            await page.click("#startSftp")
            await page.wait_for_selector("#sftpDialog", state="hidden")
            self.assertEqual(await page.input_value("#firmwareServer"), "ssh")
            self.assertEqual(await page.input_value("#remoteFolder"), "")
            self.assertTrue(await page.is_disabled("#plan"))
            await page.click("#changeSource")
            await page.click("#chooseFolder")
            await page.click("#plan")
            await page.wait_for_selector("#preview[open]")
            self.assertIn("14 B", await page.inner_text("#summary"))
            self.assertFalse(self.b.pending)
            self.assertTrue(self.server_board.pending)
            async with page.expect_response(lambda r: r.request.method == "POST" and
                                            r.request.post_data_json["action"] == "flash.discard"):
                await page.keyboard.press("Escape")
            self.assertFalse(self.server_board.pending)
            await page.select_option("#firmwareServer", "station")
            await page.wait_for_selector('#parts input[value="boot"]')
            await page.set_viewport_size({"width":320,"height":700})
            self.assertEqual(await page.evaluate("document.body.scrollWidth"), 320)
            self.assertEqual(self.link.phase, "online")
            self.assertEqual(self.ops, ["join"])
            self.assertFalse(self.b.run.writes or self.server_board.run.writes)
            self.assertFalse(agent.paired.exists())
            self.assertEqual(errors, [])
            await browser.close()

    async def test_local_and_ssh_devices_in_one_tab(self):
        server, client = self.start_server()
        self.b.run = FakeTools()
        self.b.cfg.update(board="desktop", adb="ADB1", rockusb="123", fastboot="FB1")
        self.server_board.cfg["source"] = str(self.home)
        self.server_board.tools["adb"] = fake_adb_console(self.home)
        self.addCleanup(self.server_board.close_console)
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
                await self.open_workstation(page, service, professional=True)
                await page.wait_for_selector("#station")
            await desktop.click("#remote")
            await desktop.select_option("#serverMode", "station")
            await desktop.fill("#serverHost", self.cfg["host"])
            await desktop.fill("#serverPort", str(self.cfg["port"]))
            await desktop.check("#shareDevice")
            self.assertTrue(await desktop.is_visible("#shareHint"))
            await desktop.click("#joinServer")
            await desktop.fill("#serverPassword", self.cfg["password"])
            self.assertEqual(await desktop.inner_text("#serverKey"), self.cfg["fingerprint"])
            await desktop.click("#joinServer")
            await desktop.wait_for_selector("#stations", state="hidden")
            await desktop.click("#homeTab")
            await desktop.wait_for_selector("#shareNotice")
            self.assertIn("不受 Agent 权限限制", await desktop.inner_text("#shareScope"))
            await desktop.click("#proTab")
            await linux.locator('#station option[value^="shared-"]').wait_for(state="attached")
            self.assertEqual(await linux.evaluate("document.body.scrollWidth"), 390)
            await linux.select_option("#station", index=1)
            await linux.locator("#board").get_by_text("desktop", exact=True).wait_for()
            await linux.click("#assistTab")
            self.assertTrue(await linux.is_visible("#assist"))
            await linux.select_option("#inputMode", "sftp")
            self.assertTrue(await linux.is_checked("#abort"))
            self.assertTrue(await linux.is_disabled("#abort"))
            await desktop.select_option("#station", index=1)
            await desktop.locator("#board").get_by_text("linux", exact=True).wait_for()
            await desktop.click("#detect")
            await desktop.click("#settings")
            self.assertFalse(await desktop.is_visible("#stop"))
            await desktop.click("#configForm button[type=submit]")
            await desktop.wait_for_selector("#setup", state="hidden")
            await desktop.click("#serialTab")
            await linux.click("#serialTab")
            self.server_board.journal.add("serial", "SERVER_ONLY")
            self.b.journal.add("serial", "CLIENT_ONLY")
            await desktop.get_by_text("SERVER_ONLY", exact=False).first.wait_for()
            await linux.get_by_text("CLIENT_ONLY", exact=False).first.wait_for()
            self.assertFalse(await desktop.get_by_text("CLIENT_ONLY").count())
            await desktop.click("#adbTab")
            await desktop.click("#connect")
            await desktop.locator("#adbTerminal").get_by_text("device-ready", exact=False).wait_for()
            await desktop.keyboard.type("uname -r")
            await desktop.keyboard.press("Enter")
            await desktop.locator("#adbTerminal").get_by_text("6.1.test", exact=False).wait_for()
            await desktop.click("#connect")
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
                await self.open_workstation(local, service, professional=True)
                await local.select_option("#inputMode", "folder")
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
                self.assertFalse(await remote.is_visible("#rememberDevice"))
                await remote.click("#loginForm button")
                await remote.wait_for_selector("#fileRows input")
                self.assertFalse(await remote.is_visible("#views"))
                self.assertFalse(await remote.is_visible("#deviceHome"))
                self.assertFalse(await remote.is_visible("#settings"))
                await remote.click("#tutorial")
                await remote.click("#guideNext")
                await remote.wait_for_selector("#guideFacts")
                self.assertFalse(await remote.is_visible("#guideBinding"))
                self.assertFalse(await remote.is_visible("#guideSettings"))
                await remote.keyboard.press("Escape")
                self.assertEqual(await remote.evaluate("document.body.scrollWidth"), 390)
                self.assertTrue(await remote.is_disabled("#connect"))
                await local.click("#grants summary")
                self.assertEqual(await local.input_value("#agentMode"), "full")
                self.assertEqual(await local.locator("#minutes option").evaluate_all("rows=>rows.map(o=>o.value)"),
                                 ["1440", "10080", "43200", "525600", "0"])
                await local.select_option("#minutes", "0")
                await local.select_option("#agentMode", "ask")
                await local.click("#grantForm .primary")
                await local.wait_for_selector('#grantTitle:has-text("每次询问")')
                await local.wait_for_selector('#expires:has-text("永久")')
                await remote.wait_for_selector('#emptyText:has-text("单次操作")')
                await remote.click("#tools")
                await remote.select_option("#operation", "kernel")
                await remote.click("#applyOp")
                await local.wait_for_selector("#pairedReviews")
                self.assertFalse(await remote.is_visible("#pairedReviews"))
                await local.locator("#pairedReviews").get_by_text("允许这一次", exact=True).click()
                await remote.wait_for_selector('#utilityOutput:has-text("6.1.test")')
                await remote.keyboard.press("Escape")
                await local.select_option("#agentMode", "full")
                await local.click("#grantForm .primary")
                await local.wait_for_selector('#grantTitle:has-text("完全接管")')
                await remote.wait_for_selector("#connect:enabled")
                await local.select_option("#agentMode", "custom")
                await local.check("#control")
                await local.check('#allowed input[value="boot"]')
                await local.check("#propose")
                self.assertFalse(await local.is_checked("#control"))
                self.assertTrue(await local.is_disabled("#control"))
                self.assertFalse(await local.is_checked('#allowed input[value="boot"]'))
                await local.click("#grantForm .primary")
                await remote.locator("#fileHint").filter(has_text="仅提交方案").wait_for()
                self.assertTrue(await remote.is_disabled("#connect"))
                await remote.set_input_files("#fileRows input", image)
                await remote.click("#plan")
                await remote.click("#run")
                await remote.get_by_text("撤回方案", exact=True).wait_for()
                await remote.reload()
                await remote.click("#jobsTab")
                await local.keyboard.press("Escape")
                await local.click("#assistTab")
                await local.click("#reviewRequests")
                await local.click("#jobs .reviewPlan")
                await local.wait_for_selector("#preview[open]")
                await remote.get_by_text("撤回方案", exact=True).click()
                await remote.locator("#jobs").get_by_text("已撤回", exact=False).wait_for()
                await local.wait_for_selector("#preview", state="hidden")
                self.assertFalse(fake.writes or self.b.pending)
                await remote.click("#flashTab")
                await remote.set_input_files("#fileRows input", image)
                await remote.fill("#purpose", "<b>试用新内核</b>")
                await remote.click("#plan")
                await remote.click("#run")
                await remote.get_by_text("撤回方案", exact=True).wait_for()
                request = self.b.journal.approvals()[0]["request_id"]
                await local.locator("#jobs .reviewPlan").filter(has_text=request).click()
                await local.wait_for_selector("#preview[open]")
                self.assertEqual(await local.inner_text(".proposalNote p"), "<b>试用新内核</b>")
                self.assertIn("完成后重启", await local.inner_text(".planFacts"))
                self.assertIn("回滚", await local.inner_text(".planFacts"))
                self.assertFalse(await local.is_visible("#summary code"))
                await local.set_viewport_size({"width": 320, "height": 695})
                self.assertTrue(await local.locator("#preview").evaluate("el => el.scrollWidth <= el.clientWidth"))
                await local.set_viewport_size({"width": 1280, "height": 720})
                await local.click("#summary summary")
                self.assertEqual(await local.inner_text("#summary code"), digest(image))
                await local.click("#reject")
                await remote.locator("#jobs").get_by_text("已拒绝", exact=False).wait_for()
                rejected = self.b.journal.approvals()[0]
                await remote.fill("#findId", rejected["request_id"])
                await remote.click("#findForm button")
                await remote.wait_for_selector("#jobs .receipt:only-child")
                self.assertIn("已拒绝", await remote.inner_text("#jobs"))
                self.assertFalse(fake.writes or self.b.pending or self.b.journal.recent())
                await remote.click("#flashTab")
                await remote.click("#plan")
                await remote.click("#run")
                await local.click("#jobs .reviewPlan")
                await local.wait_for_selector("#preview[open]")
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
                await remote.click("#serialTab")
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
