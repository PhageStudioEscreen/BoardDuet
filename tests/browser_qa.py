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
from tests.fakes import PARAMETER, FakeDeployment, FakeFiles, FakeTools, LoaderTools, fake_adb_console, fake_frame, project_fixture
from tests.fixtures import SSHFixture, enroll, github_device, legacy_password, listener


class Browser(SSHFixture):
    def fixture_releases(self,full=False):
        from tests.catalog_fixture import release_list
        self.enterContext(patch("boardduet.dev_library.Library.list",return_value=release_list(full,False)))

    async def check_setup_dialog(self, page):
        await page.wait_for_selector("#login[open],#modeEntry[open]")
        if await page.is_visible("#modeEntry"):
            await page.click("#advancedEntry")
        await page.wait_for_selector('#login[open] #loginSubmit:has-text("使用 GitHub 登录")')
        form = page.locator("#loginForm")
        self.assertFalse(await form.locator('input[type="password"], #passwordOnly').count())
        self.assertTrue(await page.is_visible("#rememberDevice"))
        self.assertFalse(await page.is_checked("#rememberDevice"))
        self.assertEqual(await form.locator("button[type=submit]:visible").count(), 1)
        self.assertTrue(await page.is_visible("#loginSubmit:focus"))
        self.assertFalse(await page.is_visible("main"))

    async def manual_setup(self, page):
        await page.click("#devAdvanced summary")
        await page.click("#devManualSetup")
        await page.click("#devPause")
        await page.wait_for_selector("body:not(.locked) #board")

    async def open_workstation(self, page, service, *, professional=False, onboarding=False):
        # Non-onboarding cases exercise a workstation whose user already
        # opted into manual setup; the first-run cases use the real dialog.
        if not onboarding:
            service.development.save(onboarding="manual")
        await page.goto(service.launch_url())
        await self.check_setup_dialog(page)
        with github_device(service):
            await page.click("#loginSubmit")
            await page.wait_for_selector("#development[open]" if onboarding else "body:not(.locked) #board")
        if professional:
            await page.click("#proTab")
            await page.wait_for_selector("#channels .channel")

    @unittest.skipUnless(sys.platform == "linux", "Linux test SSH server")
    async def test_development_password_and_verified_key(self):
        self.fixture_releases()
        self.enable_direct()
        self.b.run = FakeTools()
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch("boardduet.editor.tools",
                    return_value=dict(editor="/usr/bin/code", ssh=True, extension=True)):
                self.link = service.stations
                page = await browser.new_page()
                page.set_default_timeout(10000)
                await self.open_workstation(page, service, onboarding=True)
                await page.click("#devRemote")
                await page.click("#devNext:enabled")
                await page.wait_for_selector('#devNext:enabled:has-text("下一步")')
                self.assertFalse(await page.is_visible("#devSSH"))
                await page.click("#devNext")
                await page.fill("#devAddress", "127.0.0.1")
                await page.fill("#devUser", self.ssh.login)
                await page.click("#devSSH details:first-of-type summary")
                await page.fill("#devPort", str(self.cfg["port"]))
                for _ in range(80):
                    if service.development.data.get("progress", {}).get("port") == str(self.cfg["port"]):
                        break
                    await asyncio.sleep(.025)
                await page.reload()
                await page.wait_for_selector("#devSSH")
                self.assertEqual(await page.input_value("#devPort"), str(self.cfg["port"]))
                self.assertEqual(await page.input_value("#devUser"), self.ssh.login)
                await page.click("#devNext")
                await page.wait_for_selector('#devNext:has-text("信任并连接")')
                self.assertEqual(await page.inner_text("#devFingerprint"), self.cfg["fingerprint"])
                await page.click("#devNext")
                await page.fill("#devPassword", self.cfg["password"])
                await page.click("#devNext")
                await page.click("#devKey")
                await page.wait_for_selector('#devKeyHint:has-text("已通过独立免密连接验证")')
                self.assertEqual(await page.input_value("#devPassword"), "")
                self.assertFalse(self.b.programs.grants)
                await page.click("#devNext")
                await page.wait_for_selector("#devReleaseLocation")
                await page.click("#devReleasePick")
                await page.wait_for_selector("#folderPicker[open]")
                self.assertIn("127.0.0.1", await page.inner_text("#folderOrigin"))
                self.link.dispatch("station.disconnect", {})
                await self.wait("idle")
            await browser.close()

    async def test_local_developer_identity_backup_and_keyboard_trust(self):
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1")
        errors, exchanges = [], []
        backup = self.home/"backup.bdidentity"
        def exchange(board,name,row):
            exchanges.append(row)
            return dict(state="trusted" if "confirm" in row else "missing",
                        fingerprint=row["proof"]["fingerprint"],revision="3"*64,
                        apps=["other"],system=["setting"],granted=[],systems=[])
        async with async_playwright() as pw:
            engine = getattr(pw,os.getenv("RK_BROWSER","chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width":390,"height":760})
            page.set_default_timeout(7000)
            page.on("pageerror",lambda exc:errors.append(str(exc)))
            with patch.dict(os.environ,HOME=str(self.home)), listener(self.b) as service, \
                    patch("boardduet.signing._exchange",side_effect=exchange), \
                    patch("boardduet.developer_identity.choose_backup",return_value=backup):
                self.assertTrue(service.developer_identity.folder.is_relative_to(self.home))
                await self.open_workstation(page,service)
                await page.click("#identityOpen")
                await page.wait_for_selector('#identityOwner:has-text("TestUser")')
                self.assertFalse(exchanges)
                page.once("dialog",lambda d:d.accept())
                await page.click("#identityCreate")
                await page.wait_for_selector("#identityBackup")
                fingerprint=await page.inner_text("#identityDigest code")
                self.assertRegex(fingerprint,r"^[a-f0-9]{64}$")
                self.assertFalse(await page.is_visible("#identityDraft"))
                await page.click("#identityGenerate")
                await page.wait_for_selector("#identityDraft")
                from urllib.parse import urlsplit, parse_qs
                url=urlsplit(await page.get_attribute("#identitySubmit","href"))
                self.assertEqual((url.scheme,url.netloc,url.path),("https","github.com","/PhageStudioEscreen/escreen/issues/new"))
                application=json.loads(parse_qs(url.query)["body"][0].split("~~~json\n")[1].split("\n~~~")[0])
                self.assertEqual((application["login"],application["github_id"],application["fingerprint"]),
                                 ("TestUser","42",fingerprint))
                self.assertEqual(application["public_key"],await page.inner_text("#identityPublicKey"))
                self.assertFalse(exchanges)
                self.assertTrue(await page.locator("#identityDialog").evaluate("e=>e.scrollWidth<=e.clientWidth"))
                await page.click("#identityCheck")
                await page.wait_for_selector("#identityTrust")
                self.assertNotIn("confirm",exchanges[0])
                page.once("dialog",lambda d:d.dismiss())
                await page.click("#identityTrust")
                self.assertEqual(len(exchanges),1)
                page.once("dialog",lambda d:d.accept())
                await page.click("#identityTrust")
                await page.wait_for_selector('#identityTrustState:has-text("已信任")')
                self.assertEqual(exchanges[-1]["confirm"],dict(fingerprint=fingerprint,revision="3"*64,apps=[],system=[]))
                self.assertFalse(await page.is_visible("#identityTrust"))
                page.once("dialog",lambda d:d.accept())
                await page.click("#identityBackup")
                await page.wait_for_selector('#identityMessage:has-text("已保存")')
                self.assertTrue(backup.is_file())
                await page.click("#identityRestore")
                await page.wait_for_selector("#identityReview")
                self.assertFalse(await page.is_visible("#identityApplication"))
                self.assertFalse(await page.get_attribute("#identitySubmit","href"))
                self.assertEqual(await page.inner_text("#identityReview code"),fingerprint)
                await page.click("#identityApply")
                await page.wait_for_selector('#identityMessage:has-text("已恢复")')
                self.assertNotIn("PRIVATE KEY",await page.content())
                self.assertEqual(len(exchanges),2)
                for width in (320,390,1024,1280,1440):
                    await page.set_viewport_size({"width":width,"height":740})
                    self.assertTrue(await page.locator("#identityDialog").evaluate("e=>e.scrollWidth<=e.clientWidth"))
                    self.assertTrue(await page.evaluate("() => document.documentElement.scrollWidth<=innerWidth"))
                self.assertFalse(self.b.programs.grants or self.b.run.writes or errors,errors)
            await browser.close()

    @unittest.skipUnless(sys.platform=="linux","real local Git status")
    async def test_engineering_status_prompts_and_versions(self):
        from boardduet import dev_sources
        from tests.catalog_fixture import catalog
        from tests.test_maintenance import git, make_project, ref
        self.b.run=FakeTools()
        root=self.home/"escreen"
        head=make_project(root)
        (root/"apps/clock/clock.c").write_text("private-file-content")
        (root/"apps/clock/<private-name>.c").touch()
        calls=[]
        def upstream(url):
            calls.append(url)
            if url==dev_sources.CHANNEL:
                return json.dumps(catalog()).encode()
            return ref(head)
        async with async_playwright() as pw:
            browser=await getattr(pw,os.getenv("RK_BROWSER","chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch.object(dev_sources,"fetch",side_effect=upstream), \
                    patch("boardduet.server.check_update",return_value=dict(newer=True,latest="9.0.0",downloads=[])) as check, \
                    patch("boardduet.contribute.request") as github:
                dev=service.development
                dev.request(dict(op="select",mode="local",folder=str(root),trust=True))
                page=await browser.new_page(viewport={"width":1280,"height":760})
                page.set_default_timeout(7000)
                errors=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                await self.open_workstation(page,service)
                await page.evaluate("Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>globalThis.copied=text}})")
                for kind,action in (("commit","不要推送"),("pr","确认公开范围")):
                    await page.click('#repoShortcuts [data-repo-prompt="'+kind+'"]')
                    await page.click("#repoCopy")
                    self.assertIn(action,await page.evaluate("globalThis.copied"))
                    await page.keyboard.press("Escape")
                await page.click("#repoOpen")
                await page.wait_for_selector('#repoBadge:has-text("2 项改动")')
                await page.click("#repoFiles summary")
                self.assertIn("<private-name>.c",await page.inner_text("#repoFiles"))
                self.assertEqual(await page.locator("#repoFiles private-name").count(),0)
                self.assertNotIn("private-file-content",await page.inner_text("#repoPanel"))
                self.assertFalse(calls)
                check.assert_not_called()
                await page.click("#repoCheck:enabled")
                await page.wait_for_selector('#repoOfficial:has-text("已提交版本与官方一致")')
                await page.wait_for_selector('#repoVersions:has-text("9.0.0")')
                await page.click('#repoActions [data-repo-prompt="sync"]')
                text=await page.input_value("#repoPromptText")
                self.assertIn(head[:12],text)
                self.assertNotIn("private",text)
                self.assertNotIn(str(root),text)
                await page.keyboard.press("Escape")
                for width in (1280,390,320):
                    await page.set_viewport_size({"width":width,"height":740})
                    self.assertTrue(await page.locator("#repoPanel .body").evaluate("e=>e.scrollWidth<=e.clientWidth"),width)
                (root/"apps/clock/another.c").touch()
                await page.click("#repoRefresh")
                await page.wait_for_selector('#repoBadge:has-text("3 项改动")')
                self.assertFalse(await page.is_visible("#repoOfficial"))
                github.assert_not_called()
                self.assertEqual(len(calls),2)
                self.assertEqual(git(root,"rev-parse","HEAD"),head)
                self.assertFalse(errors,errors)
            await browser.close()

    async def test_complete_sdk_review_and_image_update_consent(self):
        self.b.run=FakeTools()
        previous=self.b.status
        async with async_playwright() as pw:
            browser=await getattr(pw,os.getenv("RK_BROWSER","chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch.object(self.b,"status",side_effect=lambda *a,**kw:
                    dict(previous(*a,**kw), system="win32")),patch("boardduet.server.check_update",
                    return_value=dict(newer=False,latest="0.9.1",downloads=[])):
                dev=service.development
                current=dict(key="full-"+"a"*40,version="a"*12)
                profile=dict(mode="local",id="firmware-project",parent="/home/builder/rk3506",root="/home/builder/rk3506/BoardDuet-RK3506",current=current)
                dev.save(scope="full",fullMode="local",full=dict(local=profile))
                original=dev.request
                writes=[]
                def serve(p):
                    if p["op"]=="repository":
                        self.assertEqual(p["id"],profile["id"])
                        if p.get("inventory"):
                            self.assertTrue(p["refresh"])
                            return dict(projects=[dict(path="buildroot",current="a"*40,pinned="a"*40,dirty=True)],
                                        target="b"*12,changes=[dict(path="buildroot",old="a"*40,new="b"*40)])
                        return dict(head="1"*40,branch="master",count=0,modules=[],files=[],sdk=current)
                    if p["op"]=="versions":
                        docker=dict(installed=True,image="1.1.0" if writes else "1.0.0")
                        if p["refresh"] and not writes:
                            docker.update(changed=True,latest="1.1.0",imagePlan="confirmed-image",withSdk=True)
                        return dict(source="online" if p["refresh"] else "cache",docker=docker,sdk=dict(version="1.2.0"),
                                    full=dict(version="b"*12,digest="b"*40))
                    if p["op"]=="imageUpdate":
                        self.assertTrue(p["confirm"])
                        writes.append(p["updateId"])
                        return dict(job=dict(id="task",phase="done",result={}))
                    return original(p)
                with patch.object(dev,"request",side_effect=serve):
                    page=await browser.new_page(viewport={"width":390,"height":720})
                    page.set_default_timeout(7000)
                    await self.open_workstation(page,service)
                    await page.click("#repoOpen")
                    await page.click("#repoCheck:enabled")
                    await page.wait_for_selector('#repoVersions:has-text("同时更新应用 SDK 至 1.2.0")')
                    await page.click("#repoSystems summary")
                    await page.wait_for_selector('#repoSystems:has-text("将变更 1 项")')
                    self.assertIn("有改动",await page.inner_text("#repoSystems"))
                    await page.click('#repoActions [data-repo-prompt="pr"]')
                    self.assertIn("只处理 escreen 子目录",await page.input_value("#repoPromptText"))
                    await page.keyboard.press("Escape")
                    self.assertFalse(await page.is_visible("#contributeOpen"))
                    await page.click('#repoVersions .resource:has-text("开发镜像") button')
                    await page.wait_for_selector('#devConfirm[open]:has-text("1.2.0")')
                    await page.click("#devConfirmCancel")
                    self.assertFalse(writes)
                    await page.click('#repoVersions .resource:has-text("开发镜像") button')
                    await page.click('#devConfirmAccept:has-text("确认更新")')
                    await page.wait_for_selector('#repoStatus:has-text("已切换开发镜像")')
                    self.assertEqual(writes,["confirmed-image"])
                    self.assertTrue(await page.locator("#repoPanel .body").evaluate("e=>e.scrollWidth<=e.clientWidth"))
            await browser.close()

    async def test_visible_contribution_onboarding_and_consent(self):
        self.b.run = FakeTools()
        root = self.home/"project"
        (root/"tools").mkdir(parents=True)
        (root/"tools/escreen").touch()
        (root/"apps/demo").mkdir(parents=True)
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                dev = service.development
                dev.request(dict(op="select", mode="local", folder=str(root), trust=True))
                calls = []
                def github(p):
                    calls.append(p["action"])
                    return dict(stage="fork",login="fixture",fork="fixture/escreen",upstream="PhageStudioEscreen/escreen",base="master")
                with patch("boardduet.contribute.request",side_effect=github):
                    page = await browser.new_page(viewport={"width":390,"height":780})
                    page.set_default_timeout(8000)
                    await self.open_workstation(page,service)
                    await page.wait_for_selector('#appNodes [data-id="demo"]',state="attached")
                    await page.wait_for_selector("#repoOpen:visible")
                    self.assertFalse(calls)
                    await page.click("#repoOpen")
                    await page.click("#contributeOpen")
                    await page.wait_for_selector('#contributionNext:has-text("创建 Fork")')
                    self.assertEqual(await page.locator("#contributionSteps span").count(),6)
                    self.assertIn("fixture/escreen",await page.inner_text("#contributionHint"))
                    page.once("dialog", lambda dialog: dialog.dismiss())
                    await page.click("#contributionNext")
                    self.assertEqual(calls,["status"])
                    await page.keyboard.press("Escape")
                    self.assertFalse(await page.is_visible("#contribute"))
                status = self.b.status
                with patch.object(self.b,"status",side_effect=lambda *a,**kw:dict(status(*a,**kw),system="win32")), \
                        patch("boardduet.contribute.request",side_effect=[dict(stage="git"),dict(stage="install")]), \
                        patch("boardduet.dev_tools.install",return_value=dict(version="test")) as install:
                    await page.wait_for_function('() => state.system==="win32"')
                    await page.click("#repoOpen")
                    await page.click("#contributeOpen")
                    await page.wait_for_selector('#contributionHeading:text-is("安装 Git")')
                    page.once("dialog",lambda dialog:dialog.dismiss())
                    await page.click("#contributionNext")
                    await page.wait_for_selector('#contributionHint:has-text("已取消安装")')
                    install.assert_not_called()
                    page.once("dialog",lambda dialog:dialog.accept())
                    await page.click("#contributionNext")
                    await page.wait_for_selector('#contributionHeading:text-is("安装 GitHub CLI")')
                    install.assert_called_once_with("git",True)
            await browser.close()

    async def test_development_editor_return_and_windows_preflight(self):
        from tests.catalog_fixture import release_list
        self.b.run = FakeTools()
        status = self.b.status
        hardware = dict(cpu="AMD64", vendor="Intel", build=26300, ram=32*1024**3, free=88*1024**3,
                        capability=True, firmware=False, whp=1, vmp=1, home="C:/Users/test")
        tools = dict(editor="", containers=False, assets=dict(image=False,imageSource="missing",sdk=False,size=4096,offline=True),
                     docker=dict(desktop=False, engine="missing", home=hardware["home"]))
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch.object(self.b, "status", side_effect=lambda *a, **kw:
                    dict(status(*a, **kw), system="win32")):
                original = service.development.request
                calls = []
                def host(params):
                    calls.append(params["op"])
                    if params["op"] == "environment":
                        return hardware
                    if params["op"] == "tools":
                        return tools
                    if params["op"] == "releaseList":
                        return release_list()
                    if params["op"] == "editorNetwork":
                        return "ok"
                    if params["op"] == "startDocker":
                        return {}
                    return original(params)
                with patch.object(service.development, "request", side_effect=host):
                    page = await browser.new_page(viewport={"width": 390, "height": 700})
                    page.set_default_timeout(8000)
                    await self.open_workstation(page, service, onboarding=True)
                    await page.click("#devLocal")
                    await page.click("#devNext:enabled")
                    await page.wait_for_selector('#devNext:enabled:has-text("下一步")')
                    self.assertIn("监控程序正在运行", await page.inner_text("#devHostList"))
                    self.assertNotIn("tools", calls)
                    self.assertEqual(await page.inner_text('#devSteps [aria-current="step"]'), "检查虚拟化")
                    self.assertEqual(await page.locator('#devHostList [data-check=pass]').count(), 7)
                    await page.click("#devNext")
                    await page.wait_for_selector('#devToolList:has-text("下载 Docker Desktop")')
                    self.assertEqual(await page.locator('#devToolList [data-check=fail]').count(), 3)
                    self.assertIn("Dev Containers",await page.inner_text("#devToolList"))
                    self.assertNotIn("Git", await page.inner_text("#devToolList"))
                    self.assertNotIn("installTool",calls)
                    self.assertTrue(await page.is_disabled("#devNext"))
                    self.assertNotIn("SSH", await page.inner_text("#devToolList"))
                    self.assertTrue(await page.locator("#development .body").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                    await page.evaluate("window.open=(url)=>{window.download=url}")
                    await page.click('#devToolList button:has-text("下载 VS Code")')
                    self.assertEqual(await page.evaluate("window.download"),"https://code.visualstudio.com/download")
                    tools["editor"] = "C:/Code.exe"
                    tools["containers"] = True
                    await page.evaluate("window.dispatchEvent(new Event('focus'))")
                    await page.wait_for_selector('#devToolList [data-check=pass]:has-text("VS Code")')
                    await page.reload()
                    await page.wait_for_selector('#devToolList:has-text("下载 Docker Desktop")')
                    self.assertEqual(calls.count("environment"), 1)
                    tools["docker"].update(desktop=True, running=False, engine="offline", canStart=True)
                    await page.click("#devOther")
                    await page.click('#devToolList button:has-text("启动 ›")')
                    await page.wait_for_selector('#devHint:has-text("等待 Docker")')
                    self.assertEqual(calls.count("startDocker"), 1)
                    tools["docker"].update(running=True, engine="ok", version="test",storage=dict(backend="docker-vmm",drive="C:",free=40000000000))
                    await page.click("#devOther")
                    await page.wait_for_selector("#devNext:enabled")
                    self.assertEqual(await page.inner_text('#devSteps [aria-current="step"]'), "准备开发环境")
                    await page.click("#devNext")
                    await page.wait_for_selector('#devAssetList:has-text("EScreen 工程")')
                    self.assertFalse(await page.is_visible("#devDetails"))
                    self.assertFalse(await page.is_visible("#devStorage"))
                    self.assertFalse(await page.is_visible("#devFirmwareOpen"))
                    self.assertFalse(await page.is_visible("#devOverview"))
                    self.assertTrue(await page.is_enabled("#devNext"))
                    self.assertFalse(await page.is_visible("#devOther"))
                    self.assertNotIn("选择已有工程",await page.inner_text("#development"))
                    self.assertEqual(await page.locator("#devExisting,#devCreate,#devVolume").count(),0)
                    self.assertNotIn("volumes",calls)
                    self.assertIn("最新发布",await page.inner_text('#devAssetList .versionCard[data-picked=true]'))
                    await page.click("#devNext:enabled")
                    await page.click("#devBack")
                    await page.wait_for_selector("#devHeading:has-text('EScreen')")
                    self.assertFalse(await page.is_visible("#devOther"))
                    self.assertTrue(await page.is_enabled("#devNext"))
                    self.assertNotIn("releaseApply",calls)
            await browser.close()

    async def release_interaction(self,case):
        from tests.catalog_fixture import release_list
        self.b.run=FakeTools()
        status=self.b.status
        full=case=="full"
        options=release_list(full)
        if case=="recommend":
            # Different version numbers, a previous selection and a newer
            # SDK which isn't paired with the latest project.
            newest,older=options["pairs"]
            options["selected"]={k:older[k] for k in options["kinds"]}
            options["items"]["project"].reverse()
            newest["sdk"],older["sdk"]=older["sdk"],newest["sdk"]
            options["pairs"].append(dict(newest,sdk=older["sdk"],image=older["image"]))
            options["items"]["sdk"][1]["date"]="2026-12-23T02:10:36Z"
        calls=[]
        profile=dict(id="selected",mode="local",root="/home/builder/rk3506/EScreen/BoardDuet-RK3506",
                     current=dict(version="5"*12),checkout=dict(root="/work/escreen"),parent="/home/builder/rk3506")
        async with async_playwright() as pw:
            browser=await getattr(pw,os.getenv("RK_BROWSER","chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch.object(self.b,"status",side_effect=lambda *a,**kw:dict(status(*a,**kw),system="win32")):
                dev=service.development
                original=dev.request
                failures=[case=="offline"]
                job=None
                network_restored=False
                def host(p):
                    nonlocal job
                    op=p["op"]
                    calls.append(op)
                    if op=="environment":
                        return dict(cpu="AMD64",vendor="Intel",build=26300,ram=32*1024**3,free=88*1024**3,
                                    capability=True,firmware=False,whp=1,vmp=1,home="C:/Users/test")
                    if op=="tools":
                        return dict(editor="Code.exe",containers=True,assets={},docker=dict(desktop=True,running=True,
                            engine="ok",version="test",storage=dict(drive="D:",free=40000000000,backend="docker-vmm")))
                    if op=="releaseList":
                        if failures and failures.pop():
                            raise Fault("SOURCES_NETWORK","无法联网查询")
                        return options
                    if op=="releaseRemove":
                        self.assertTrue(p["confirm"])
                        self.assertEqual(p["kind"],"project")
                        options["items"]["project"][1]["installed"]=False
                        return dict(job=dict(phase="done",asset=op,result=dict(kept=True)))
                    if op=="releaseApply":
                        self.assertTrue(p["confirm"])
                        self.assertEqual(p["stamp"],"fixture")
                        self.assertEqual(list(p["picks"]),options["kinds"])
                        self.assertEqual(p["acceptWarning"],case=="mixed")
                        self.assertEqual(p["mirrors"]["image"],"ghcr.io/example/ubuntu")
                        profile["releases"]=p["picks"]
                        job=dict(phase="pull",asset=op,id="test",downloaded=4*1048576,total=16*1048576,
                                 speed=2*1048576,remaining=6,context=dict(scope=p["scope"],endpoint=dict(mode="local"),
                                     components=["image","project","sdk"] if full else ["image","sdk","project"]))
                        return dict(job=job)
                    if op=="status":return dict(original(p),sdkTask=job)
                    if op=="assetNetwork":
                        self.assertIn(case,("stalled","gitFailure"))
                        self.assertEqual(p["id"],"test")
                        return dict(host=dict(status="ok",ms=203),
                                    environment=dict(status="ok",ms=261) if network_restored else dict(status="timeout"))
                    if op=="assetProgress":
                        if case in ("stalled","gitFailure"):
                            job=dict(job,phase="gitReceive",completed=["image","sdk"],source="lvgl",gitStarted=True,
                                     downloaded=9892,total=98913,received=8*1048576,idleSeconds=14,speed=None,remaining=None)
                            if case=="gitFailure" or calls.count("assetNetwork") and calls.count(op)>3:
                                job.update(phase="failed",code="REPO_TIMEOUT",error="从 GitHub 下载工程超时。")
                            return job
                        if case=="transfers":
                            if job["phase"]=="pull":
                                job=dict(job,phase="download",completed=["image"],speed=1048576,remaining=12)
                                return job
                            if job["phase"]=="download":
                                job=dict(job,phase="gitReceive",completed=["image","sdk"],source="lvgl",
                                         downloaded=70,total=100,speed=10,byteRate=3*1048576,remaining=3)
                                return job
                            if job["phase"]=="gitReceive":
                                job=dict(job,phase="gitCheckout",source="escreen",downloaded=20,total=100,
                                         speed=20,byteRate=None,remaining=4)
                                return job
                        if case=="failure":
                            job=None
                            return dict(phase="failed",code="IMAGE_ACCESS",error="镜像拉取失败")
                        if full:dev.save(full=dict(local=profile),fullMode="local",scope="full",onboarding="configured")
                        job=None
                        return dict(phase="done",result=dict(profile=profile,compatible=case!="mixed"))
                    if op=="sdkOpen":
                        self.assertTrue(p["confirm"])
                        self.assertEqual(p["id"],profile["id"])
                        return dict(editor=True)
                    return original(p)
                with patch.object(dev,"request",side_effect=host):
                    page=await browser.new_page(viewport={"width":390,"height":760})
                    page.set_default_timeout(8000)
                    errors=[]
                    page.on("pageerror",lambda e:errors.append(str(e)))
                    await self.open_workstation(page,service,onboarding=True)
                    self.assertTrue(await page.is_checked("#devAppsOnly"))
                    self.assertTrue(await page.is_disabled("#devNext"))
                    self.assertEqual(await page.locator("#devAdvanced button").count(),1)
                    self.assertEqual(await page.locator("#devFirmwareOpen").count(),0)
                    if full:
                        await page.click("#devToolUpdates")
                        await page.wait_for_selector("#devUpdateDialog #checkUpdate")
                        await page.click("#devUpdateDialog [data-close]")
                        await page.click("#devFull")
                        self.assertFalse(await page.is_checked("#devAppsOnly"))
                    await page.click("#devLocal")
                    self.assertTrue(await page.is_visible("#devModes"))
                    self.assertNotIn("environment",calls)
                    for _ in range(3):
                        await page.click("#devNext:enabled")
                    if case=="offline":
                        await page.wait_for_selector('#devError:has-text("无法联网查询")')
                        await page.click('#devNext:has-text("重新查询")')
                        await page.wait_for_selector(".versionCard")
                        self.assertEqual(calls.count("releaseList"),2)
                        self.assertNotIn("releaseApply",calls)
                        await browser.close()
                        return
                    if case=="remove":
                        options["items"]["project"][1]["installed"]=True
                        await page.click('#devAssetList button:text-is("重新查询")')
                        await page.click(".removeRelease")
                        await page.wait_for_selector('#devConfirm[open]:has-text("保留源码")')
                        await page.click("#devConfirm .icon")
                        self.assertNotIn("releaseRemove",calls)
                        await page.click(".removeRelease")
                        await page.click('#devConfirmAccept:has-text("确认卸载")')
                        await page.wait_for_selector(".removeRelease",state="detached")
                        self.assertEqual(calls.count("releaseRemove"),1)
                        await browser.close()
                        return
                    if case=="recommend":
                        picked='#devAssetList > .versionCard[data-picked=true]'
                        await page.wait_for_selector(picked)
                        self.assertIn("EScreen 工程 0.9.2",await page.inner_text(picked))
                        await page.click("#devNext:enabled")
                        self.assertIn("应用 SDK 0.9.1",await page.inner_text(picked))
                        self.assertIn("推荐",await page.inner_text(picked))
                        await page.click("#devNext:enabled")
                        self.assertIn("开发镜像 0.9.2",await page.inner_text(picked))
                        await page.click("#devBack")
                        await page.click(".releaseHistory summary")
                        await page.click(".releaseHistory .versionSelect")
                        await page.click("#devNext:enabled")
                        self.assertIn("开发镜像 0.9.1",await page.inner_text(picked))
                        self.assertIn("推荐",await page.inner_text(picked))
                        await page.reload()
                        await page.wait_for_selector(picked)
                        self.assertIn("开发镜像 0.9.1",await page.inner_text(picked))
                        await page.click("#devBack")
                        self.assertIn("应用 SDK 0.9.2",await page.inner_text(picked))
                        await page.click("#devBack")
                        await page.click(".releaseHistory summary")
                        await page.click(".releaseHistory .versionSelect")
                        await page.click("#devNext:enabled")
                        self.assertIn("应用 SDK 0.9.2",await page.inner_text(picked))
                        self.assertIn("推荐",await page.inner_text(picked))
                        await page.click("#devNext:enabled")
                        self.assertIn("开发镜像 0.9.1",await page.inner_text(picked))
                        self.assertNotIn("releaseApply",calls)
                        self.assertFalse(errors,errors)
                        await browser.close()
                        return
                    for kind in options["kinds"]:
                        await page.wait_for_selector(".versionCard .versionSelect")
                        self.assertIn("发布时间",await page.inner_text("#devAssetList"))
                        if kind!="project":self.assertIn("兼容",await page.inner_text("#devAssetList"))
                        if kind=="image":
                            self.assertIn("D:",await page.inner_text("#devDisk"))
                            await page.click("#devDiskHelp")
                            self.assertIn("VM resources",await page.inner_text("#devHelp"))
                            await page.click(".releaseMirror summary")
                            await page.fill(".releaseMirror input","ghcr.io/example/ubuntu")
                        picked='#devAssetList > .versionCard[data-picked=true]'
                        if case=="mixed":
                            if kind=="project":
                                await page.click(".releaseHistory summary")
                                await page.click(".releaseHistory .versionSelect")
                            elif kind=="sdk":
                                self.assertIn("0.9.1",await page.inner_text(picked))
                                self.assertIn("推荐",await page.inner_text(picked))
                                await page.click('#devAssetList > .versionCard[data-picked=false] .versionSelect')
                            else:
                                self.assertEqual(await page.locator(picked).count(),0)
                                self.assertTrue(await page.is_disabled("#devNext"))
                                self.assertIn("请手动选择",await page.inner_text("#devAssetList"))
                                await page.click("#devAssetList > .versionCard .versionSelect")
                        else:
                            self.assertIn("0.9.2",await page.inner_text(picked))
                            self.assertIn("最新发布" if kind=="project" else "推荐",await page.inner_text(picked))
                        self.assertTrue(await page.locator("#development .body").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                        await page.click("#devNext:enabled")
                    self.assertNotIn("releaseApply",calls)
                    if case=="mixed":
                        self.assertIn("没有官方兼容记录",await page.inner_text("#devHint"))
                    selected=await page.inner_text(".releaseSummary")
                    await page.click('#devNext:has-text("安装所选版本")')
                    await page.wait_for_selector("#devConfirm[open]")
                    self.assertIn("原工程",await page.inner_text("#devConfirmMessage"))
                    self.assertEqual(await page.locator("#devConfirmItems dd").count(),3)
                    self.assertIn("完整 SDK" if full else "应用 SDK",await page.inner_text("#devConfirmItems"))
                    self.assertEqual(await page.is_visible("#devConfirmWarning"),case=="mixed")
                    self.assertTrue(await page.locator("#devConfirm").evaluate("d=>d.scrollWidth<=d.clientWidth"))
                    if case=="mixed":
                        await page.keyboard.press("Escape")
                    else:
                        await page.click("#devConfirmCancel")
                    await page.wait_for_selector("#devConfirm",state="hidden")
                    self.assertEqual(await page.inner_text(".releaseSummary"),selected)
                    self.assertNotIn("releaseApply",calls)
                    await page.click("#devNext")
                    await page.click('#devConfirmAccept:has-text("确认安装")')
                    await page.wait_for_selector('#devStatus:has-text("2.0 MiB/s")')
                    self.assertIn("预计剩余 6 秒",await page.inner_text("#devStatus"))
                    self.assertIn("25%",await page.inner_text("#devStatus"))
                    self.assertEqual(await page.locator("#devStatus progress").count(),3)
                    if case=="transfers":
                        for text,speed,remaining in [("下载应用 SDK","1.0 MiB/s",12),("下载 LVGL","3.0 MiB/s",3),
                                                     ("写入文件","20 个文件/s",4)]:
                            meter=page.locator('#devStatus [data-state="active"]')
                            await page.wait_for_selector(f'#devStatus [data-state="active"]:has-text("{text}")')
                            self.assertIn(speed,await meter.inner_text())
                            self.assertIn(f"预计剩余 {remaining} 秒",await meter.inner_text())
                            self.assertEqual(await meter.locator("progress[value]").count(),1)
                            self.assertTrue(await page.locator("#development .body").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                    if case in ("stalled","gitFailure"):
                        if case=="stalled":
                            await page.wait_for_selector('#devStatus:has-text("14 秒没有新进度")')
                            self.assertIn("已接收 8.0 MiB",await page.inner_text("#devStatus"))
                        await page.wait_for_selector('#devGitResults [data-speed=error]:has-text("连接超时")')
                        await page.wait_for_selector('#devError:has-text("GitHub 下载工程超时")')
                        self.assertIn("开发容器",await page.inner_text("#devGitResults"))
                        self.assertIn("Docker Desktop",await page.inner_text("#devGitResults"))
                        self.assertIn("203 ms",await page.inner_text("#devGitResults"))
                        self.assertNotIn("预计剩余",await page.inner_text("#devStatus"))
                        network_restored=True
                        await page.click("#devGitRetry:enabled")
                        await page.wait_for_selector('#devGitResults [data-speed=good]:has-text("261 ms")')
                        self.assertNotIn("连接超时",await page.inner_text("#devGitResults"))
                        self.assertTrue(await page.locator("#development .body").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                        await page.click('#devNext:has-text("重新检查")')
                        await page.wait_for_selector("#devGitNetwork",state="hidden")
                    elif case=="failure":
                        await page.wait_for_selector('#devError:has-text("镜像拉取失败")')
                        self.assertFalse(await page.is_visible("#devBuildInstead"))
                        self.assertNotIn("prepareAsset",calls)
                    else:
                        if case=="resume":
                            await page.reload()
                        await page.wait_for_selector('#devHint:has-text("已安装并核验")')
                        if full:
                            await page.click("#devNext")
                            await page.wait_for_selector("#devFullReady")
                            await page.click('#devNext:has-text("打开 VS Code")')
                            await page.wait_for_selector("body:not(.locked) #board")
                            self.assertEqual(calls.count("sdkOpen"),1)
                        self.assertNotIn("firmwareWorkspace",calls)
                    self.assertEqual(calls.count("releaseApply"),1)
                    self.assertFalse(errors,errors)
            await browser.close()

    async def test_catalog_lookup_retries_and_never_installs_from_a_probe(self):
        await self.release_interaction("offline")

    async def test_release_activity_per_component(self):
        await self.release_interaction("transfers")

    async def test_stalled_git_probes_host_and_container_without_replay(self):
        await self.release_interaction("stalled")

    async def test_git_failure_checks_even_before_first_progress_poll(self):
        await self.release_interaction("gitFailure")

    async def test_pinned_image_onboarding_and_resume(self):
        await self.release_interaction("resume")

    async def test_missing_distribution_does_not_fake_success_or_autofallback(self):
        await self.release_interaction("failure")

    async def test_latest_project_and_matched_dependencies(self):
        await self.release_interaction("recommend")

    async def test_history_and_compatibility_warning(self):
        await self.release_interaction("mixed")

    async def test_release_uninstall_explicit_consent(self):
        await self.release_interaction("remove")

    async def test_full_sdk_and_independent_tool_updates(self):
        await self.release_interaction("full")

    async def test_virtualization_help_and_resume(self):
        self.b.run = FakeTools()
        status = self.b.status
        hardware = dict(cpu="AMD64", vendor="AMD", build=26300, ram=8*1024**3, free=88*1024**3,
                        capability=False, firmware=False, whp=2, vmp=2, home="C:/Users/test")
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch.object(self.b, "status", side_effect=lambda *a, **kw:
                    dict(status(*a, **kw), system="win32")):
                original = service.development.request
                settings = []
                def host(params):
                    if params["op"] == "environment":
                        return hardware
                    if params["op"] == "windowsSettings":
                        settings.append(params["section"])
                        return {}
                    return original(params)
                with patch.object(service.development, "request", side_effect=host):
                    page = await browser.new_page()
                    page.set_default_timeout(8000)
                    await self.open_workstation(page, service, onboarding=True)
                    await page.click("#devLocal")
                    await page.click("#devNext:enabled")
                    await page.click('#devHostList [data-check=fail]:has-text("硬件虚拟化")')
                    text = await page.inner_text("#devHelp")
                    self.assertLess(text.index("SVM Mode"), text.index("Intel VT-x"))
                    self.assertIn("Enabled", text)
                    self.assertTrue(await page.is_disabled("#devNext"))
                    self.assertFalse(settings)
                    await page.click("#devHelp button")
                    await page.click('#devHostList button:has-text("虚拟机平台")')
                    await page.click("#devHelp button")
                    await page.wait_for_selector("#devOther:enabled")
                    self.assertEqual(settings, ["recovery","features"])
                    hardware.update(firmware=True, whp=1, vmp=1, vendor="Intel")
                    await page.reload()
                    await page.wait_for_selector('#devNext:enabled:has-text("下一步")')
                    await page.click('#devHostList [data-check=pass]:has-text("硬件虚拟化")')
                    text = await page.inner_text("#devHelp")
                    self.assertLess(text.index("Intel VT-x"),text.index("SVM Mode"))
                    self.assertEqual(await page.inner_text('#devSteps [aria-current="step"]'), "检查虚拟化")
            await browser.close()

    @unittest.skipUnless(sys.platform=="linux","Linux full SDK directory picker")
    async def test_full_sdk_native_folder_and_resume(self):
        self.fixture_releases(True)
        from boardduet import dev_host, dev_sources
        from tests.catalog_fixture import catalog
        from tests.test_managed_sdk import release
        self.b.run=FakeTools()
        destination = self.home/"My SDK"
        destination.mkdir()
        environment=dict(dev_host.environment(), home=str(self.home), fullMissing=["python2"])
        channel=json.dumps(dict(catalog(),full=release())).encode()
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch("boardduet.editor.discover",return_value=Path("/usr/bin/code")), \
                    patch.object(dev_host,"environment",return_value=environment), patch.object(dev_sources,"fetch",return_value=channel):
                page = await browser.new_page(viewport={"width":390,"height":720})
                page.set_default_timeout(8000)
                await self.open_workstation(page, service, onboarding=True)
                await page.click("#devFull")
                self.assertTrue(await page.locator("#development .body").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                await page.click("#devLocal")
                await page.click("#devNext:enabled")
                await page.click("#devNext:enabled")
                await page.click('#devHostList [data-check=fail]:has-text("Python 2.7")')
                self.assertTrue(await page.is_disabled("#devNext"))
                environment["fullMissing"]=[]
                await page.click("#devOther")
                await page.click("#devNext:enabled")
                await page.wait_for_selector("#devReleaseLocation")
                await page.click("#devReleasePick")
                await page.click('#folderList button:has-text("My SDK")')
                await page.wait_for_selector('#folderTrail [aria-current]:has-text("My SDK")')
                await page.click("#chooseFolder")
                await page.wait_for_function('() => $("devReleaseFolder").value.endsWith("My SDK")')
                await page.reload()
                await page.wait_for_function('() => $("devReleaseFolder").value.endsWith("My SDK")')
                self.assertEqual(await page.input_value("#devReleaseFolder"),str(destination))
                self.assertFalse(any(destination.iterdir()))
                self.assertFalse(service.development.assets.status())
            await browser.close()

    async def test_development_windows_first_launch_pause_and_switch(self):
        self.b.run = FakeTools()
        doctor = self.b.status
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch.object(self.b, "status", side_effect=lambda *a, **kw:
                    dict(doctor(*a, **kw), system="win32")), patch("boardduet.editor.discover", return_value=None):
                page = await browser.new_page(viewport={"width": 390, "height": 800})
                page.set_default_timeout(6000)
                await self.open_workstation(page, service, onboarding=True)
                await page.wait_for_selector("#devModes")
                self.assertEqual(await page.locator("#devSteps li").count(), 5)
                self.assertTrue(await page.locator("#development").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                await page.click("#devRemote")
                await page.click("#devNext:enabled")
                await page.wait_for_selector('#devToolList:has-text("下载 VS Code")')
                self.assertTrue(await page.is_disabled("#devNext"))
                self.assertFalse(await page.is_visible("main"))
                self.assertFalse(await page.locator("#devClose").count())
                self.assertEqual(await page.locator("#development").evaluate(
                    "node=>getComputedStyle(node,'::backdrop').backgroundColor"), "rgb(241, 246, 245)")
                await page.keyboard.press("Escape")
                await page.mouse.click(2, 2)
                self.assertTrue(await page.is_visible("#development"))
                await page.reload()
                await page.wait_for_selector('#devToolList:has-text("下载 VS Code")')
                self.assertFalse(await page.is_visible("main"))
                await page.click("#devAdvanced summary")
                await page.click("#devManualSetup")
                await page.keyboard.press("Escape")
                self.assertTrue(await page.is_visible("#development"))
                self.assertNotIn("onboarding", service.development.data)
                await page.click("#devManualSetup")
                await page.click("#devPause")
                await page.wait_for_selector('#devSettings:has-text("继续设置")')
                await page.reload()
                await page.wait_for_selector('#devSettings:has-text("继续设置")')
                self.assertFalse(await page.is_visible("#development"))
                self.assertEqual(service.development.data["onboarding"], "manual")
                self.assertNotIn("active", service.development.data)
                await page.click("#devSettings")
                await page.click("#devSwitch")
                await page.click("#devRemote")
                await page.click("#devNext:enabled")
                await page.wait_for_selector('#devToolList:has-text("Remote - SSH")')
                self.assertFalse(await page.is_visible("#devSSH"))
                await page.click("#devBack")
                await page.keyboard.press("Escape")
                self.assertTrue(await page.is_visible("#devModes"))
                await self.manual_setup(page)
                self.assertTrue(await page.is_visible("#deviceHome"))
            await browser.close()

    @unittest.skipUnless(os.getenv("ESCREEN_TEST_CLI"), "EScreen checkout")
    async def test_development_linux_without_device(self):
        self.fixture_releases()
        root = Path(os.environ["ESCREEN_TEST_CLI"]).resolve(strict=True).parents[1]
        self.b.run = FakeTools()
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch("boardduet.editor.launch") as launch, \
                    patch("boardduet.editor.discover", return_value=Path("/usr/bin/code")):
                # Stand in for the downloaded checkout, exercising the real inspect/doctor/activate flow.
                dev=service.development
                dispatch=dev.request
                def install(p):
                    if p["op"]!="releaseApply":
                        return dispatch(p)
                    self.assertTrue(p["confirm"])
                    self.assertEqual(set(p["picks"]),{"project","sdk"})
                    selected=dispatch(dict(op="select",mode="local",folder=str(root),stage=True,trust=True))
                    return dict(job=dict(phase="done",asset="releaseApply",result=dict(profile=selected["profile"],compatible=True)))
                self.enterContext(patch.object(dev,"request",side_effect=install))
                page = await browser.new_page(viewport={"width": 1280, "height": 800})
                page.set_default_timeout(8500)
                await self.open_workstation(page, service, onboarding=True)
                await page.click("#devLocal")
                await page.click("#devNext:enabled")
                await page.wait_for_selector('#devToolList [data-check=pass]:has-text("VS Code")')
                await page.click("#devNext")
                await page.wait_for_selector('#devHostList [data-check=pass]:has-text("Python")')
                await page.click("#devNext")
                await page.wait_for_selector("#devReleaseLocation")
                self.assertFalse(await page.is_visible("#devOther"))
                for _ in range(2):
                    self.assertIn("最新发布",await page.inner_text('#devAssetList .versionCard[data-picked=true]'))
                    await page.click("#devNext:enabled")
                await page.click('#devNext:has-text("安装所选版本")')
                await page.click('#devNext:has-text("下一步")')
                await page.wait_for_selector('#devNext:has-text("验证模拟与打包")')
                self.assertNotIn("先编辑工程", await page.inner_text("#development"))
                await page.reload()
                await page.wait_for_selector('#devNext:has-text("验证模拟与打包")')
                self.assertFalse(await page.is_visible("main"))
                if not os.getenv("BOARDDUET_TRIAL_QA"):
                    await self.manual_setup(page)
                    await page.wait_for_selector('#appNodes [data-id="template"]')
                    await browser.close()
                    return
                with patch.dict(os.environ, HOME=str(self.home)):
                    await page.click("#devNext")
                    await page.wait_for_selector('#devNext:enabled:has-text("下一步"), #devError:visible', timeout=650000)
                    self.assertIn("首帧", await page.inner_text("#devFacts"))
                    self.assertEqual(await page.inner_text('#devSteps [aria-current="step"]'), "准备工程")
                    await page.click("#devNext")
                    self.assertIn("模板已编译并签名", await page.inner_text("#devFacts"))
                await page.wait_for_selector('#devNext:has-text("打开 VS Code")')
                self.assertFalse(self.b.programs.grants)
                await page.click("#devNext")
                await page.wait_for_selector('#devNext:has-text("选择应用")')
                self.assertEqual(launch.call_args.args[0][-1], root.as_uri())
                self.assertEqual(service.development.data["onboarding"], "configured")
                await page.click("#devOther")
                await page.click('#appNodes [data-id="template"]')
                self.assertTrue(await page.is_enabled("#treeEdit"))
                self.assertTrue(await page.is_enabled("#treePackage"))
                self.assertFalse(await page.is_visible("#treeBuild"))
                await page.click("#treeEdit")
                await page.wait_for_selector("#appInfoDialog[open]")
                await page.click("#appInfoCancel")
                await page.reload()
                await page.wait_for_selector('#appNodes [data-id="template"]')
                self.assertFalse(await page.is_visible("#development"))
            await browser.close()

    async def test_network_hint_does_not_gate_login(self):
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page()
                page.set_default_timeout(8000)
                async def color(selector):
                    value, dot, size = await page.locator(selector).evaluate("""node=>{
                        const marker=getComputedStyle(node,"::before");
                        return [getComputedStyle(node).color,marker.backgroundColor,marker.width];
                    }""")
                    self.assertEqual((dot, size), (value, "8px"))
                    return value

                with patch.object(service.network_latency, "check", side_effect=[
                        dict(github=dict(status="ok", ms=249, first_ms=812), docker=dict(status="ok", ms=250)),
                        dict(github=dict(status="ok", ms=399), docker=dict(status="ok", ms=400)),
                        dict(github=dict(status="dns"), docker=dict(status="timeout"))]):
                    await page.goto(service.launch_url())
                    await self.check_setup_dialog(page)
                    await page.wait_for_selector('#githubLatency[data-speed=fast]:has-text("249 ms")')
                    self.assertEqual(await page.inner_text("#dockerLatency"), "250 ms")
                    self.assertEqual(await page.get_attribute("#dockerLatency", "data-speed"), "good")
                    self.assertEqual(await color("#githubLatency"), "rgb(8, 126, 113)")
                    self.assertEqual(await color("#dockerLatency"), "rgb(21, 101, 192)")
                    self.assertEqual(await page.locator("#githubHelp details").count(), 0)
                    self.assertNotIn("812 ms", await page.inner_text("#githubHelp"))
                    await page.click("#networkRetry")
                    await page.wait_for_selector('#dockerLatency[data-speed=slow]:has-text("400 ms")')
                    self.assertEqual(await page.get_attribute("#githubLatency", "data-speed"), "good")
                    self.assertEqual(await color("#githubLatency"), "rgb(21, 101, 192)")
                    self.assertEqual(await color("#dockerLatency"), "rgb(173, 86, 0)")
                    self.assertFalse(await page.is_visible("#networkAdvice"))
                    self.assertEqual(await page.get_attribute("#githubHelp a", "href"), "https://github.com/signup")
                    await page.click("#networkRetry")
                    await page.wait_for_selector('#networkHint:has-text("DNS")')
                    self.assertEqual(await page.inner_text("#dockerLatency"), "连接超时")
                    self.assertEqual(await page.get_attribute("#dockerLatency", "data-speed"), "error")
                    self.assertEqual(await color("#dockerLatency"), "rgb(180, 54, 39)")
                    self.assertNotIn("ms", await page.inner_text("#networkHint"))
                    with github_device(service):
                        await page.click("#loginSubmit")
                        await page.wait_for_selector("#devModes")
            await browser.close()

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
                await page.wait_for_selector("#grantDecision[open]")
                self.assertIn("test-compiler", await page.inner_text("#grantAccount"))
                await page.click("#grantLater")
                await page.click("#programAlert")
                rows = page.locator("#programRows")
                await rows.get_by_text("查看授权申请").click()
                self.assertIn("uname -r", await rows.inner_text())
                self.assertIn("test-compiler", await rows.inner_text())
                self.assertNotIn(issued["ticket"], await page.content())
                self.assertTrue(await rows.evaluate("el => el.scrollWidth <= el.clientWidth"))
                await page.click("#grantAllow")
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
                    await page.click("#grantDeny")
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
                    patch("boardduet.deployment.exchange", side_effect=device) as exchange, \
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
                await page.wait_for_selector('#grantAllow:has-text("允许完全接管")')
                self.assertIn("永久", await rows.inner_text())
                self.assertNotIn("1970", await rows.inner_text())
                await page.click("#grantAsk")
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
                await page.wait_for_selector("#deployList:enabled")
                self.assertFalse(await page.locator("#screenPanel,#screenAccess").count())
                self.assertEqual(await page.inner_text("#deploySubmit"), "预检并立即执行")
                reader.assert_not_called()
                await page.click("#deployList")
                await page.select_option("#deployPick", device.pick)
                await page.click("#deploySubmit")
                await page.wait_for_selector('#deployReceipt:has-text("1.1.0")')
                self.assertEqual(len(device.applied), 1)
                self.assertFalse(await page.is_visible("#programAlert"))
                await page.wait_for_selector('#deployReceipt:has-text("已核对安装版本")')
                # A later release for a development app is a backup, not a launchable update.
                release = device(None, "ADB1", dict(action="plan", pick=device.pick))
                release.update(current="2.0.0-dev", backup_only=True, backup_current="1.0.0",
                               risks=["unofficial", "replace_release"])
                active = dict(pick="launch:clock", app="clock", name="时钟", version="2.0.0-dev", source="lab",
                              original=dict(version="1.0.0",source="lab"), restore="restore:clock")
                calls = []
                def backup(tool, target, params):
                    calls.append(params["action"])
                    if params["action"] == "list":
                        return dict(items=[active, device(tool,target,params)["items"][0]], skipped=0)
                    if params["action"] == "plan":
                        return release
                    self.assertEqual(params["accept"], release["risks"])
                    return dict(token=release["token"],version=release["version"],verified="backed_up")
                exchange.side_effect = backup
                await page.click("#deployList")
                await page.select_option("#deployPick", device.pick)
                self.assertIn("更新正式版备份", await page.inner_text("#deployPick option:checked"))
                await page.click("#deploySubmit")
                await page.wait_for_selector('#deployReceipt:has-text("已更新正式版备份，未切换应用")')
                self.assertIn("v1.0.0 → v1.1.0", await page.inner_text("#deployReceipt"))
                self.assertIn("继续使用 v2.0.0-dev", await page.inner_text("#deployReceipt"))
                self.assertNotIn("已核对安装版本", await page.inner_text("#deployReceipt"))
                self.assertIn("已备份，未切换", await page.text_content("#appReceipts"))
                self.assertEqual(calls, ["list", "plan", "apply"])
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
                await page.click("#grantAllow")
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
                await page.select_option("#simApp", "pomodoro")
                await page.click('#appNodes [data-id="pomodoro"]')
                self.assertEqual(await page.inner_text("#treeVersion"),
                                 "v"+json.loads((root/"apps/pomodoro/base/info.json").read_text())["version"])
                self.assertTrue(await page.is_disabled("#treeDevice"))
                await page.evaluate("""() => {
                    window.audibleBlocks=0;
                    const start=AudioBufferSourceNode.prototype.start;
                    AudioBufferSourceNode.prototype.start=function(...args){
                        if(this.buffer?.getChannelData(0).some(v=>Math.abs(v)>.005))window.audibleBlocks++;
                        return start.apply(this,args);
                    };
                }""")
                await page.click("#treeSim")
                await page.wait_for_selector("#simSave:visible", timeout=620000)
                self.assertTrue(await page.is_checked("#sourceSim"))
                self.assertIn("番茄钟",await page.inner_text("#simName"))
                canvas = page.locator("#simCanvas canvas")
                # The first frame may be the launch logo. Go to Pomodoro's
                # settings, wrap up to the bell row, then audition it.
                await page.wait_for_timeout(3200)
                self.assertEqual(await canvas.evaluate("c=>[c.width,c.height]"), [536,240])
                before = await canvas.evaluate("c=>c.toDataURL()")
                for code in (65362, 65362, 65363):
                    await page.click(f'#simKeys [data-key="{code}"]')
                    await page.wait_for_timeout(350)
                self.assertNotEqual(before, await canvas.evaluate("c=>c.toDataURL()"))
                if await page.evaluate("document.querySelector('#simState').textContent.includes('点击画面')"):
                    await page.wait_for_function("() => window.audibleBlocks>0")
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
                self.assertTrue(await page.is_checked("#sourceLive"))
            await browser.close()

    @unittest.skipUnless(sys.platform=="linux" and os.getenv("ESCREEN_TEST_CLI"), "Linux SSH simulator fixture")
    async def test_copilot_direct_project_preview_and_return(self):
        from rkctl_remote import ProgramClient, program_socket
        self.enable_direct()
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1", rockusb="123")
        root = Path(os.environ["ESCREEN_TEST_CLI"]).resolve(strict=True).parents[1]
        errors = []

        @contextlib.contextmanager
        def mirror(tool, target):
            def sample(command):
                time.sleep(.04)
                return (960, 19, b"\xff"*(960*536)) if command is None else (960, 51, b"")
            yield sample

        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width":1280, "height":840})
            page.set_default_timeout(12000)
            page.on("pageerror", lambda e: errors.append(str(e)))
            with listener(self.b) as service, patch("boardduet.deployment.exchange", side_effect=FakeDeployment()):
                service.linux_server = False
                service.mirror_source = mirror
                self.link = service.stations
                await self.open_workstation(page, service)
                self.link.dispatch("station.connect", dict(self.cfg, direct=True))
                await self.wait("online")
                link = self.link.status()["program_link"]
                row = await asyncio.to_thread(self.link.request_connected, dict(
                    board=self.b.cfg["board"], connection=link["connection"], user=link["user"], scope="full", minutes=1440))
                await page.click("#grantAllow")
                await page.wait_for_selector("#grantDecision", state="hidden")
                project = await asyncio.to_thread(self.link.compiler, "pgs.attach", dict(
                    board=row["board"], compiler="connected", connection=link["connection"], grant=row["id"],
                    target=row["target"], folder=str(root)), False)
                await page.reload()
                await page.wait_for_selector("#mirror.receiving")
                await page.wait_for_function("() => compilerPanel.setup?.().view?.runner?.id === '"+project["project"]+"'")
                await page.check("#sourceSim")
                await page.wait_for_selector("#simStart:enabled, #simState.error")
                self.assertTrue(await page.is_enabled("#simStart"), (await page.inner_text("#simState"), errors, self.ops))
                self.assertFalse(await page.is_visible("#simHost") or await page.is_visible("#simFolder"))
                self.assertIn("番茄钟", await page.inner_text("#simApp"))
                self.assertNotIn("pomodoro", await page.inner_text("#simApp"))
                await page.check("#sourceLive")
                await page.wait_for_selector("#mirror.receiving")
                await page.click('#appNodes [data-id="pomodoro"]')
                self.assertEqual(await page.locator('#appNodes [aria-selected="true"]').count(),1)
                await page.click("#treeContinue")
                await page.fill("#requestText", "番茄钟试听")
                text = await page.input_value("#handoffText")
                for value in ("PROJECT=current", "preview simulator pomodoro", "preview ready", "GOAL.md", "TODO.md",
                              "DONE.md", "apps/pomodoro/docs/", "apps/icon.png", "96×96", "RGBA",
                              "apps/pomodoro/base/icon.png", "build pomodoro", "launch:pomodoro", "switch_app", "开发优先"):
                    self.assertEqual(text.count(value), 1, value)
                self.assertTrue(text.startswith("【需求】请继续修改：番茄钟试听"))
                self.assertEqual(text.count("$HOME/.cache/boardduet/"), 1)
                self.assertNotIn("烧录任务", text)
                self.assertNotIn("高风险操作先确认", text)
                self.assertFalse(await page.locator("#workspacePath,#appIdInput").count())
                await page.evaluate("""() => Object.defineProperty(navigator,'clipboard',
                    {value:{writeText:async value=>{globalThis.savedText=value;}}})""")
                await page.click("#copyHandoff")
                await page.wait_for_selector("#copyHandoff.copied")
                self.assertEqual(await page.evaluate("globalThis.savedText"), text)
                await page.evaluate("() => {navigator.clipboard.writeText=async()=>{throw new Error('blocked')};}")
                await page.click("#copyHandoff")
                await page.wait_for_selector("#copyStatus.error")
                self.assertFalse(await page.is_visible("#copyHandoff.copied"))
                self.assertTrue(await page.is_visible("#handoffText"))
                await page.keyboard.press("Escape")
                entry = program_socket(row["handle"]).parent/"run.py"

                async def preview(*args):
                    child = await asyncio.create_subprocess_exec(sys.executable,"-I","-B",str(entry),"hardware",
                        "preview",*args,"--project",project["project"],"--json", cwd=root, stdout=-1, stderr=-1)
                    stdout, stderr = await asyncio.wait_for(child.communicate(), 8)
                    self.assertEqual(child.returncode, 0, (stdout,stderr))
                    return json.loads(stdout)["result"]
                await page.evaluate("""() => {
                    window.pcmReceived=0;
                    const play=previewAudio.pcm;
                    previewAudio.pcm=s=>{window.pcmReceived+=atob(s).length;play(s);};
                }""")
                result = await preview("simulator","pomodoro")
                await page.wait_for_selector("#sourceSim:checked")
                await page.wait_for_selector("#simSave:visible, #simState.error", timeout=620000)
                self.assertTrue(await page.is_visible("#simSave"), await page.inner_text("#simState"))
                self.assertEqual(result["state"], "queued")
                self.assertFalse(await page.is_visible("#mirror"))
                await page.click("#treeContinue")
                self.assertIn("番茄钟", await page.inner_text("#pickApp"))
                self.assertEqual(await page.input_value("#requestText"), "")
                await page.click("#pickApp")
                await page.click('#appPicker [data-id="setting"]')
                await page.fill("#requestText", "设置页大号字")
                self.assertIn("apps/setting/docs/", await page.input_value("#handoffText"))
                await page.keyboard.press("Escape")
                await page.click("#discardConfirm")
                await page.click('#appNodes [data-id="pomodoro"]')
                self.assertTrue(await page.is_visible("#simSave"))
                if not await page.is_visible("#simState.error"):
                    await page.wait_for_timeout(3200)
                    for code in (65362,65362,65363):
                        await page.click(f'#simKeys [data-key="{code}"]')
                        await page.wait_for_timeout(350)
                    await page.wait_for_function("() => window.pcmReceived>8000")
                await preview("live")
                await page.wait_for_selector("#mirror.receiving")
                self.assertFalse(await page.is_visible("#simPanel"))
                await page.check("#sourceSim")
                await page.wait_for_selector("#simStart:enabled")
                self.assertEqual(await page.input_value("#simApp"), "pomodoro")
                device = FakeDeployment()
                client = ProgramClient(row["handle"], row["board"], "pgs")
                with patch("boardduet.deployment.exchange", side_effect=device):
                    await asyncio.to_thread(client.call, "deploy.submit", pick=device.pick, request_id="b"*32)
                    await page.wait_for_selector("#mirror.receiving")
                    self.assertTrue(await page.is_checked("#sourceLive"))
                    self.assertEqual(len(device.applied), 1)
                with patch("boardduet.simulator.screen_chime"):
                    await preview("ready")
                    await page.wait_for_selector('#previewFeedback:has-text("邀请你检查")')
                self.assertFalse(self.b.run.writes or errors, errors)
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
                await page.evaluate("poll()")
                self.assertTrue(await page.is_visible("#online.on"))
                self.assertTrue(await detached.is_visible("#mirrorFrame"))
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
                await page.wait_for_selector('#journey button:nth-child(2)[aria-current="step"]')
                self.assertNotIn("下载设备", await page.inner_text("#stepTitle"))
                for hidden in ("#channels", "#timeline", "#firmwareSide", "#adbTab"):
                    self.assertFalse(await page.is_visible(hidden))
                await page.click('[data-goal="authorization"]')
                await page.wait_for_selector('#pgsDialog[open] #toast:has-text("没有可用的授权入口")')
                self.assertFalse(await page.is_visible("#handoffDialog"))
                self.assertFalse(self.b.programs.summary())
                await page.keyboard.press("Escape")
                for goal in ("develop", "revise", "failure"):
                    await page.click(f'[data-goal="{goal}"]')
                    self.assertEqual(await page.input_value("#handoffGoal"), goal)
                    prompt = await page.input_value("#handoffText")
                    self.assertNotIn("ADB1", prompt)
                    self.assertNotIn("deploy", prompt)
                    if goal == "develop":
                        self.assertIn("不安装", prompt)
                        self.assertNotIn("烧录", prompt)
                    await page.keyboard.press("Escape")
                self.assertTrue(await page.is_disabled("#journey button:nth-child(4)"))
                await page.click("#tutorial")
                await page.click("#guideLearn")
                await page.click("#guideTry")
                self.assertIn("已安装", await page.inner_text("#guideList"))
                await page.keyboard.press("Escape")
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
                self.assertIn("devices.list", actions)
                self.assertFalse(set(actions) & {"adb.console.open", "serial.open", "flash.scan",
                                                 "firmware.scan", "station.connect", "link.pair", "config.set"})
                await page.click("#journey button:first-child")
                self.assertTrue(self.b.devices.get("adb"))
                await page.click("#loaderLater")
                await page.wait_for_selector('#journey button:nth-child(2)[aria-current="step"]')
                await page.click("#guideClose")
                await page.click("#guideExitConfirm")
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
                await page.click("#discardConfirm")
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
                await page.click("#guideNext")
                await page.click("#loaderLater")
                self.assertIn("连接编译机", await page.inner_text("#guideHeading"))
                self.assertIsNone(self.b.console)
                await page.keyboard.press("Escape")
                await page.click("#guideExitConfirm")
                await page.click("#tutorial")
                await page.click("#guideLearn")
                self.assertIn("VS Code 内置 Copilot", await page.inner_text("#guideList"))
                await page.click("#guideNext")
                await page.click("#useExample")
                self.assertIn("专注时钟", await page.input_value("#handoffText"))
                await page.fill("#requestText", "调成 40 分钟并显示秒数")
                self.assertIn("40 分钟", await page.input_value("#handoffText"))
                self.assertNotIn("25 分钟", await page.input_value("#handoffText"))
                await page.keyboard.press("Escape")
                await page.click("#discardConfirm")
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
                await page.wait_for_selector("#loaderDialog[open]")
                self.assertEqual(self.b.cfg["adb"], "ADB1")
                await page.click("#loaderLater")
                await page.click("#guideClose")
                await page.wait_for_selector('#guideExitStep:has-text("第 2 步")')
                self.assertIn("无法通过 Rockusb", await page.inner_text("#guideMissing"))
                await page.click("#guideExit [data-close]")
                self.assertTrue(await page.is_visible("#serverHost"))
                await page.keyboard.press("Escape")
                await page.click("#guideExitConfirm")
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
                await page.click("#discardConfirm")
                await page.select_option("#handoffGoal", "revise")
                self.assertNotIn("手动修改的内容", await page.input_value("#handoffText"))
                self.assertFalse(fake.writes)
            await browser.close()

    @unittest.skipUnless(sys.platform=="linux" and os.getenv("ESCREEN_TEST_HISTORY"), "device integration")
    async def test_device_backup_history(self):
        from tests.test_backups import device_fixture
        import subprocess
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1")
        tool, config = device_fixture(self.home)
        self.b.tools["adb"] = tool
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                page = await browser.new_page()
                page.set_default_timeout(8000)
                await self.open_workstation(page, service, professional=True)
                await page.click("#backupFlash")
                dialog = page.locator("#backupCenter")
                def button(name):
                    return dialog.get_by_role("button", name=name, exact=True)
                await button("设置").click()
                await dialog.get_by_text("启用自动备份").click()
                await dialog.locator('input[type="number"]').fill("5")
                await button("保存计划").click()
                await dialog.locator("strong").filter(has_text="保留 5 份").wait_for()
                await button("立即备份").click()
                await dialog.get_by_label("备份名称").fill("测试前")
                await button("确认备份").click()
                await button("查看").click()
                await button("始终保留").click()
                await dialog.get_by_text("测试前 · 已锁定").wait_for()
                config.write_bytes(b'{"schema_version":1,"revision":3}')
                await button("查看").click()
                await button("恢复此项").click()
                self.assertTrue(await button("安排恢复").is_disabled())
                await dialog.get_by_text("我同意下次开机恢复这一项").click()
                await button("安排恢复").click()
                await button("取消恢复").wait_for()
                self.assertEqual(json.loads(config.read_bytes())["revision"],3)
                subprocess.run([tool,"boot"],check=True)
                await button("刷新").click()
                await dialog.get_by_text("恢复前的配置",exact=True).wait_for()
                self.assertEqual(json.loads(config.read_bytes())["revision"],1)
                await page.set_viewport_size({"width":390,"height":720})
                self.assertTrue(await dialog.evaluate("el=>el.scrollWidth<=el.clientWidth"))
                await page.keyboard.press("Escape")
                await page.click("#settings")
                await page.click("#backupSettings")
                await dialog.get_by_text("测试前 · 已锁定").wait_for()
            await browser.close()

    async def test_local_firmware_settings_receipts(self):
        self.b.run = fake = FakeTools()
        self.b.cfg.update(adb="ADB1", rockusb="123", source=str(self.home))
        (self.home / "parameter.txt").write_text(PARAMETER)
        (self.home / "boot.img").write_bytes(b"boot")
        (self.home / "rootfs.img").write_bytes(b"rootfs")
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch("boardduet.firmware_settings.exchange",
                    side_effect=["a"*64, "RESTORED"]) as exchange:
                page = await browser.new_page()
                page.set_default_timeout(9000)
                await self.open_workstation(page, service, professional=True)
                await page.click("#upgradeSettings summary")
                await page.check("#upgradeAck")
                await page.select_option("#upgradeKind", "sources")
                self.assertFalse(await page.is_checked("#upgradeAck"))
                self.assertTrue(await page.is_disabled("#upgradeApply"))
                await page.check("#upgradeAck")
                await page.click("#upgradeApply")
                await page.wait_for_selector('#upgradeResult:has-text("已核对机内备份")')
                self.assertEqual(exchange.call_args.args[-2:], ("sources", ""))
                await page.reload()
                await page.click("#upgradeSettings summary")
                await page.select_option("#upgradeOp", "restore")
                await page.select_option("#upgradeKind", "sources")
                self.assertIn("授权范围", await page.inner_text("#upgradeNotice"))
                await page.check("#upgradeAck")
                await page.click("#upgradeApply")
                await page.wait_for_selector('#upgradeResult:has-text("已恢复并核对")')
                self.assertEqual(exchange.call_args.args[-2:], ("sources", "a"*64))
                await page.select_option("#inputMode", "folder")
                await page.click("#plan")
                await page.wait_for_selector('#preview[open] #summary:has-text("后装应用")')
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
                await page.click("#guideNext")
                await page.wait_for_selector("#guideBinding")
                self.assertEqual(await page.input_value('#guideTarget'), "ADB1")
                await page.keyboard.press("Escape")
                await page.wait_for_selector('#guideExitStep:has-text("第 1 步")')
                await page.click("#guideExitConfirm")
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
                self.assertTrue(await page.is_hidden("#rememberTerm"))
                await page.check("#rememberDevice")
                self.assertTrue(await page.is_visible("#rememberTerm"))
                self.assertEqual(await page.locator("#rememberMinutes option").evaluate_all("rows=>rows.map(o=>o.value)"),
                                 ["1440", "10080", "43200", "525600", "0"])
                await page.select_option("#rememberMinutes", "0")
                with github_device(service):
                    await page.click("#loginSubmit")
                    await self.manual_setup(page)
                saved = await page.context.storage_state()
                self.assertNotIn("TEST-CODE", json.dumps(saved))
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
                await isolated.wait_for_selector("#modeEntry[open]")
                await page.click("#logout")
                await page.wait_for_selector("#modeEntry[open]")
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
                for tab in (page, other):
                    tab.set_default_timeout(8000)
                    await tab.goto(service.launch_url())
                    await self.check_setup_dialog(tab)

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
                await page.locator("#loginForm").evaluate("form => form.requestSubmit()")
                release.set()
                await page.wait_for_selector("#githubRetry")
                self.assertEqual(len(requests), 1)
                self.assertTrue(service.auth.setup)
                await page.unroute("**/unlock")
                start = await page.evaluate("performance.timeOrigin")
                with github_device(service):
                    await page.click("#githubRetry")
                    await self.manual_setup(page)
                self.assertEqual(await page.evaluate("performance.timeOrigin"), start)
                with github_device(service, uid=99):
                    await other.click("#loginSubmit")
                    await other.wait_for_selector('#githubStatus:has-text("已绑定")')
                    self.assertFalse(await other.is_visible("main"))
                await other.keyboard.press("Escape")
                await other.wait_for_selector("#loginSubmit:enabled")
                with github_device(service):
                    await other.click("#loginSubmit")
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
                page = await browser.new_page(ignore_https_errors=True)
                page.set_default_timeout(8000)
                await page.goto(f"https://127.0.0.2:{service.server_port}/")
                await page.wait_for_selector('#loginHint:has-text("接板电脑")')
                self.assertFalse(await page.is_visible("#passcode"))
                self.assertFalse(await page.is_visible("#rememberDevice"))
                self.assertTrue(service.auth.setup)
                await page.close()
            with listener(self.b, listen="0.0.0.0") as service:
                enroll(service)
                for address in ["http://127.0.0.1", "https://127.0.0.2"]:
                    page = await browser.new_page(ignore_https_errors=True)
                    page.set_default_timeout(8000)
                    url = f"{address}:{service.server_port}/"
                    await page.goto(url)
                    await self.check_setup_dialog(page)
                    with github_device(service, uid=99):
                        await page.click("#loginSubmit")
                        await page.wait_for_selector('#githubStatus:has-text("已绑定")')
                        self.assertFalse(await page.is_visible("main"))
                    await page.keyboard.press("Escape")
                    with github_device(service):
                        await page.click("#loginSubmit:enabled")
                        if address.startswith("http:"):
                            await self.manual_setup(page)
                        await page.wait_for_selector("body:not(.locked) #board")
                    self.assertFalse(await page.context.cookies())
                    await page.click("#proTab")
                    await page.click("#serialTab")
                    self.b.journal.add("serial", "LOGGED_IN")
                    await page.get_by_text("LOGGED_IN", exact=False).first.wait_for()
                    await page.reload()
                    await page.wait_for_selector("body:not(.locked) #board")
                    await page.click("#logout")
                    await self.check_setup_dialog(page)
                    await page.evaluate("""() => {
                      sessionStorage.setItem('rk-local','expired');
                      sessionStorage.setItem('rk-station','server-offline');
                    }""")
                    await page.reload()
                    await page.wait_for_selector("#login[open]")
                    self.assertIn("过期", await page.inner_text("#loginError"))
                    self.assertFalse(await page.is_visible("#unavailable"))
                    self.assertFalse(await page.is_visible("#toast"))
                    await page.check("#rememberDevice")
                    with github_device(service):
                        await page.click("#loginSubmit")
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
        from tests.test_station_cli import cli
        agent = self.link
        server, desktop = self.start_server()
        desktop.link = agent
        enroll(server)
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
                await page.click("#grantAllow")
                await rows.get_by_text("等待程序验证", exact=False).wait_for()
                await page.evaluate("""() => Object.defineProperty(navigator, 'clipboard',
                    {value: {writeText: async value => {globalThis.copied = value;}}})""")
                await rows.get_by_text("复制接入说明", exact=True).click()
                handoff = await page.evaluate("globalThis.copied")
                self.assertIn("--program "+grant["handle"], handoff)
                self.assertIn("tools/escreen device status --station="+grant["target"], handoff)
                self.assertIn("web serve --program "+grant["handle"], handoff)
                self.assertEqual(handoff.count("web serve"), 1)
                self.assertNotIn("TODO.md", handoff)
                self.assertNotIn("deploy", handoff)
                self.assertTrue(grant["target"].startswith("program-"))
                self.assertEqual(handoff.count("--session=pgs"), 2)
                self.assertNotIn(desktop.secret, handoff)
                self.assertNotIn(self.b.programs.grants[grant["id"]]["ticket"], handoff)
                await page.evaluate("() => {navigator.clipboard.writeText = async () => {throw new Error('denied');};}")
                await rows.get_by_text("复制接入说明", exact=True).click()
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
                self.assertFalse(await rows.get_by_text("复制接入说明", exact=True).count())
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
                await usb.click("#grantLater")
                grant, = self.b.programs.summary()
                await usb.click("#programDialog [data-close]")
                await usb.click("#pgsOpen")
                await usb.wait_for_selector('#pgsSummary:has-text("等待接板人批准")')
                await usb.click("#pgsAuthorize")
                await usb.locator("#programRows").get_by_text("查看授权申请").click()
                await usb.click("#grantAllow")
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
                await usb.keyboard.press("Escape")
                await usb.click('[data-goal="authorization"]')
                await usb.wait_for_selector("#handoffText:focus")
                entry = await usb.input_value("#handoffText")
                self.assertIn(grant["handle"], entry)
                self.assertIn("--station="+grant["target"], entry)
                self.assertNotIn(self.b.programs.grants[grant["id"]]["ticket"],entry)
                await usb.keyboard.press("Escape")
                await usb.click("#pgsOpen")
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
                await usb.wait_for_selector('#pgsDevice:has-text("ADB 在线")')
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

    @unittest.skipUnless(sys.platform=="linux","Linux checkout")
    async def test_github_first_login_automatically_authorizes_versions(self):
        from boardduet.web_auth import WebAuth
        from tests.test_github_queries import feeds,limit_error,reply,SECRET,OWNER
        self.b.run=FakeTools()
        requests=[]
        def fetch(req,**kw):
            requests.append(req.full_url)
            self.assertEqual(req.get_header("Authorization"),"Bearer "+SECRET)
            return reply(feeds()[req.full_url.split("/")[5]])
        replies=[dict(device_code="private", user_code="DEMO-CODE", interval=1, expires_in=900),
                 dict(access_token=SECRET), OWNER]
        async with async_playwright() as pw:
            browser=await getattr(pw,os.getenv("RK_BROWSER","chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch("boardduet.github_login.github",side_effect=replies) as login, \
                    patch("boardduet.github_api.build_opener") as opener:
                opener.return_value.open.side_effect=fetch
                dev=service.development
                dev.save(progress=dict(step=4,mode="local",part="project",picks={},scope="app",parent=str(self.home),resume=True))
                page=await browser.new_page(viewport={"width":390,"height":760})
                page.set_default_timeout(7500)
                errors=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                await page.goto(service.launch_url())
                await self.check_setup_dialog(page)
                await page.check("#rememberDevice")
                await page.click("#loginSubmit")
                await page.wait_for_selector('#githubCode:has-text("DEMO-CODE")')
                await page.wait_for_selector("#devAssetList > .versionCard")
                self.assertEqual(len(requests),3)
                self.assertEqual(login.call_count,3)
                self.assertNotIn("使用 GitHub 账号查询",await page.inner_text("#development"))
                for _ in range(2):
                    self.assertIn("最新发布",await page.inner_text('#devAssetList .versionCard[data-picked=true]'))
                    await page.click("#devNext:enabled")
                await page.wait_for_selector('#devHint:has-text("所选版本符合官方兼容清单")')
                picks=dev.data["progress"]["picks"]
                self.assertEqual(set(picks),{"project","sdk"})
                # Restart the auth service. No new device-code exchange or manual linking.
                service.auth.expire_queries(closing=True)
                service.auth=WebAuth(self.b.state)
                await page.reload()
                await page.wait_for_selector('#devHeading:has-text("检查版本兼容性")')
                self.assertEqual(len(requests),3)
                await page.click("#devOther:enabled")
                await page.wait_for_function("() => !$('devNext').disabled && $('devHint').textContent.includes('符合官方')")
                self.assertEqual(len(requests),6)
                self.assertEqual(login.call_count,3)
                self.assertFalse(await page.is_visible("#githubFlow"))
                self.assertNotIn(SECRET,await page.evaluate("JSON.stringify([localStorage,sessionStorage,state])"))
                self.assertEqual(dev.data["progress"]["picks"],picks)
                self.assertIsNone(dev.assets.status())
                self.assertFalse(errors,errors)
            await browser.close()

    @unittest.skipUnless(sys.platform=="linux","Linux checkout")
    async def test_github_limit_keeps_cached_version_choices(self):
        from boardduet import dev_releases
        from tests.test_github_queries import feeds,limit_error
        self.b.run=FakeTools()
        async with async_playwright() as pw:
            browser=await getattr(pw,os.getenv("RK_BROWSER","chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service,patch("boardduet.github_api.build_opener") as opener:
                opener.return_value.open.side_effect=limit_error()
                dev=service.development
                with patch.object(dev_releases,"github",side_effect=lambda k:feeds()[k]):
                    rows,_=dev_releases.discover(dev.asset_dir)
                pins=dev_releases.coordinates(rows[0])
                picks={k:pins[k] for k in ("project","sdk")}
                dev.save(progress=dict(step=4,mode="local",part="compatibility",picks=picks,
                                       scope="app",parent=str(self.home),resume=True))
                page=await browser.new_page(viewport={"width":390,"height":760})
                page.set_default_timeout(6500)
                await self.open_workstation(page,service,onboarding=True)
                await page.wait_for_selector("#devOther:enabled")
                opener.return_value.open.assert_not_called()
                for _ in range(2):
                    await page.click("#devOther")
                    await page.wait_for_selector('#devHint:has-text("匿名查询已限流")')
                    self.assertNotIn("未能联网",await page.inner_text("#devHint"))
                    self.assertIn("兼容清单",await page.inner_text("#devHint"))
                    self.assertTrue(await page.is_enabled("#devNext"))
                self.assertEqual(opener.return_value.open.call_count,1)
                self.assertEqual(dev.data["progress"]["picks"],picks)
                self.assertIsNone(dev.assets.status())
            await browser.close()

    async def test_github_device_login_and_app_author(self):
        self.b.run = FakeTools()
        replies = [dict(device_code="private", user_code="DEMO-CODE", interval=1, expires_in=900),
                   dict(access_token="private-token"), dict(id=15, login="StudioUser")]
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page()
            page.set_default_timeout(6500)
            with patch("boardduet.github_login.github", side_effect=replies), listener(self.b) as service:
                await page.goto(service.launch_url())
                await self.check_setup_dialog(page)
                self.assertFalse(await page.locator('#login input[type=password]:visible').count())
                await page.check("#rememberDevice")
                await page.click("#loginSubmit")
                await page.wait_for_selector('#githubCode:has-text("DEMO-CODE")')
                await self.manual_setup(page)
                await page.reload()
                await page.wait_for_selector("body:not(.locked) #board")
                await page.click('[data-goal="develop"]')
                await page.fill("#requestText", "记录每日喝水量")
                text = await page.input_value("#handoffText")
                self.assertIn("author 设为 StudioUser", text)
                self.assertNotIn("private-token", text)
                self.assertFalse(await page.evaluate("JSON.stringify(state).includes('private-token')"))
            await browser.close()

    async def test_existing_password_workstation_goes_straight_to_github(self):
        self.b.run = FakeTools()
        legacy_password(self.b.state, secrets.token_urlsafe(20))
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width": 320, "height": 568})
            page.set_default_timeout(8000)
            with listener(self.b) as service:
                await page.add_init_script("""() => {
                    localStorage.setItem("boardduet-device", "previous-browser");
                    sessionStorage.setItem("rk-local", "previous-session");
                }""")
                await page.goto(service.launch_url())
                await self.check_setup_dialog(page)
                self.assertFalse(await page.evaluate("sessionStorage.getItem('rk-local')||localStorage.getItem('boardduet-device')"))
                self.assertFalse((self.b.state/"web-password.hash").exists())
                with patch.object(service.auth.github, "start", return_value=dict(challenge="test", user_code="TEST-CODE", wait=60)):
                    await page.click("#loginSubmit")
                    await page.wait_for_selector("#githubAuthorize")
                    self.assertEqual(await page.get_attribute("#githubAuthorize", "href"), "https://github.com/login/device")
                    await page.evaluate("""() => {
                        document.querySelector("#githubAuthorize").addEventListener("click",e=>e.preventDefault());
                        Object.defineProperty(navigator, "clipboard", {value:{writeText:async value=>{window.copied=value;}}});
                    }""")
                    await page.click("#githubAuthorize")
                    await page.wait_for_selector('#githubStatus:has-text("已复制")')
                    self.assertEqual(await page.evaluate("window.copied"), "TEST-CODE")
                    await page.keyboard.press("Escape")
                    await page.wait_for_selector("#githubFlow", state="hidden")
                self.assertTrue(service.auth.setup)
                self.assertFalse(await page.is_visible("main"))
                with github_device(service):
                    await page.click("#loginSubmit:enabled")
                    await self.manual_setup(page)
                await page.click("#settings")
                await page.wait_for_selector('#ownerName:has-text("@TestUser")')
                self.assertFalse(await page.locator("#bindGithub").count())
                await page.keyboard.press("Escape")
                await page.click("#logout")
                await self.check_setup_dialog(page)
            await browser.close()

    @unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0, "Linux SSH fixture")
    async def test_tree_launch_installed_only(self):
        await self.check_tree_launch("full")

    @unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0, "Linux SSH fixture")
    async def test_tree_launch_respects_approval(self):
        await self.check_tree_launch("ask")

    @unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0, "Linux SSH fixture")
    async def test_tree_read_only_never_requests_deployment(self):
        await self.check_tree_launch("read")

    async def check_tree_launch(self,scope):
        self.enable_direct()
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1", rockusb="123")
        project_fixture(self.home, sdk="SDK_MISSING")
        for app, title in (("clock","时钟"),("draft","新应用"),("menu","桌面")):
            base = self.home/"apps"/app/"base"
            base.mkdir(parents=True)
            (base/"info.json").write_text(json.dumps(dict(id=app, name={"zh-cn":title}, author="Studio", version="2.0.0")))
        calls, errors = [], []
        def device(tool, target, params):
            self.assertEqual(target, "ADB1")
            calls.append(params)
            row = dict(pick="launch:clock", app="clock", name="时钟", source="official", version="1.1.0")
            if params["action"]=="list":
                return dict(items=[dict(row,pick="install:"+"c"*64,version="2.0.0"),
                                   dict(row,pick="rollback:clock",version="0.9.0"), row],skipped=0)
            self.assertEqual(params["pick"], "launch:clock")
            if params["action"]=="plan":
                return dict(row, current="1.1.0", token="d"*64, sha256="a"*64, publisher="", core="test",
                            risks=["switch_app"], install_runtime=False, required=0)
            self.assertEqual(params["action"], "apply")
            self.assertEqual(params["accept"], ["switch_app"])
            return dict(token=params["token"],version=row["version"],verified="running")

        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER","chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width":1280,"height":720})
            page.set_default_timeout(11000)
            page.on("pageerror",lambda error: errors.append(str(error)))
            with listener(self.b) as service, patch("boardduet.deployment.exchange", side_effect=device):
                service.linux_server = False
                self.link = service.stations
                await self.open_workstation(page,service)
                self.link.dispatch("station.connect",dict(self.cfg,direct=True))
                await self.wait("online")
                link = self.link.status()["program_link"]
                row = await asyncio.to_thread(self.link.request_connected,dict(
                    board=self.b.cfg["board"],connection=link["connection"],user=link["user"],scope=scope,minutes=1440))
                await page.click("#grantAllow")
                await page.wait_for_selector("#grantDecision",state="hidden")
                await asyncio.to_thread(self.link.compiler,"pgs.attach",dict(board=row["board"],compiler="connected",
                    connection=link["connection"],grant=row["id"],target=row["target"],folder=str(self.home)),False)
                await page.reload()
                await page.wait_for_selector('#appNodes [data-id="clock"]')
                self.assertFalse(calls)
                await page.click('#appNodes [data-id="clock"]')
                self.assertEqual(await page.inner_text("#treeVersion"),"v2.0.0")
                self.assertEqual(await page.inner_text("#treeAuthor"),"Studio")
                if scope=="read":
                    self.assertTrue(await page.is_disabled("#treeDevice"))
                    self.assertIn("权限",await page.inner_text("#treeFeedback"))
                    self.assertFalse(calls or errors)
                    await browser.close()
                    return
                await page.wait_for_selector("#treeDevice:enabled")
                self.assertEqual(await page.inner_text("#treeInstalled"),"v1.1.0")
                self.assertIn("版本不同",await page.inner_text("#treeFeedback"))
                await page.click('#appNodes [data-id="menu"]')
                self.assertTrue(await page.is_disabled("#treeDevice"))
                await page.click('#appNodes [data-id="draft"]')
                self.assertEqual(await page.inner_text("#treeInstalled"),"未安装")
                self.assertTrue(await page.is_disabled("#treeDevice"))
                self.assertTrue(await page.is_disabled("#treeSim"))
                await page.click('#appNodes [data-id="clock"]')
                self.assertEqual(calls,[dict(action="list")])
                await page.evaluate("""()=>{
                    Object.defineProperty(screenMirror,'foreground',{value:{id:"clock",version:"1.1.0"},configurable:true});
                    appWorkspace.updateDetails();
                }""")
                self.assertTrue(await page.is_disabled("#treeDevice"))
                self.assertIn("已在实机运行",await page.inner_text("#treeDevice"))
                await page.evaluate("""()=>{
                    Object.defineProperty(screenMirror,'foreground',{value:{id:"other",name:"番茄钟",version:"0.1.0"}});
                    appWorkspace.updateDetails();
                }""")
                self.assertTrue(await page.is_enabled("#treeDevice"))
                self.assertIn("自动退出「番茄钟」",await page.inner_text("#treeFeedback"))
                await page.evaluate("()=>{$('treeDevice').click();$('treeDevice').click()}")
                if scope=="ask":
                    approve = page.locator("#programRows .deployCard").get_by_text("确认启动",exact=True)
                    await approve.wait_for()
                    self.assertEqual([r["action"] for r in calls],["list","plan"])
                    self.assertTrue(await approve.is_disabled())
                    await page.get_by_label("允许退出当前应用",exact=False).check()
                    await approve.click()
                    await page.click("#programDialog [data-close]")
                await page.evaluate("()=>{delete screenMirror.foreground;appWorkspace.updateDetails()}")
                await page.wait_for_selector('#treeFeedback:has-text("已在实机启动")')
                self.assertEqual([r["action"] for r in calls],["list","plan","apply"])
                self.assertFalse(errors or self.b.run.writes, errors)
            await browser.close()

    @unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0, "Linux SSH fixture")
    async def test_workspace_edit_build_and_uninstall(self):
        await self.check_workspace_actions("full")

    @unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0, "Linux SSH fixture")
    async def test_workspace_approval_and_mobile_editor(self):
        await self.check_workspace_actions("ask")

    async def check_workspace_actions(self,scope):
        self.enable_direct()
        self.b.run, self.b.file_runner = FakeTools(), FakeFiles()
        self.b.cfg.update(adb="ADB1", rockusb="123")
        project_fixture(self.home, signing=True)
        for app in ("clock", "other", "menu"):
            folder = self.home/"apps"/app/"base"
            folder.mkdir(parents=True)
            (folder/"info.json").write_text(json.dumps(dict(id=app, version="1.0.0", author="Studio",
                name={"zh-cn":"时钟","en":"Clock"},description={"zh-cn":"时间","en":"Time"})))
        manifest = self.home/"apps/clock/base/info.json"
        installed, applied, approvals, errors = ["1.0.0"], [], [], []

        def signing(board, web, parent, route, confirm):
            board.programs.approval(route["grant"], parent, signer="a"*64)
            if confirm:
                approvals.append(confirm)
            return dict(state="trusted", fingerprint="a"*64, previous="a"*64, revision="b"*64, changed=False,
                        apps=[], system=[] if approvals else ["clock"], systems=["clock"] if approvals else [],
                        granted=["clock"] if approvals else [])

        def device(tool, target, request):
            row = dict(app="clock", name="时钟", source="builtin")
            original = dict(version="1.0.0", source="builtin")
            if request["action"]=="list":
                items = [dict(row,pick="launch:clock",version=installed[0],uninstall="uninstall:clock",system=True)] if installed else []
                if items and installed[0].endswith("-dev"):
                    items[0].pop("uninstall")
                    items[0]["original"]=original
                items.append(dict(row,pick="rollback:other",app="other",version="1.0.0"))
                return dict(items=items,skipped=1,installed_complete=True)
            remove = request["pick"]=="uninstall:clock"
            restore = request["pick"]=="restore:clock"
            dev = json.loads(manifest.read_bytes())["version"].removesuffix("-dev")+"-dev"
            release = installed[0] if remove else "1.0.0" if restore else dev
            if request["action"]=="plan":
                if restore:
                    return dict(row, current=installed[0], version=release, pick=request["pick"], token="e"*64, risks=[])
                return dict(row, current=installed[0] if installed else "", token="d"*64,
                            original=original,
                            sha256="e"*64 if remove else digest(manifest), publisher="" if remove else "a"*64,
                            core="test", risks=["remove_system"] if remove else ["unofficial"],
                            install_runtime=False, required=0, pick=request["pick"], version=release)
            applied.append(request.copy())
            installed[:]=[] if remove else [release]
            return dict(token=request["token"],version=release,verified="removed" if remove else "restored" if restore else "installed")

        with patch("boardduet.signing.enrollment", side_effect=signing), patch("boardduet.deployment.exchange", side_effect=device):
            async with async_playwright() as pw:
                engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
                browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
                page = await browser.new_page(viewport={"width":1280,"height":720})
                page.set_default_timeout(14000)
                page.on("pageerror",lambda exc:errors.append(str(exc)))
                with listener(self.b) as service:
                    service.linux_server = False
                    self.link = service.stations
                    await self.open_workstation(page,service)
                    self.link.dispatch("station.connect",dict(self.cfg,direct=True))
                    await self.wait("online")
                    link = self.link.status()["program_link"]
                    row = await asyncio.to_thread(self.link.request_connected,dict(
                        board=self.b.cfg["board"],connection=link["connection"],user=link["user"],scope=scope,minutes=0))
                    await page.click("#grantAllow")
                    await page.wait_for_selector("#grantDecision",state="hidden")
                    await asyncio.to_thread(self.link.compiler,"pgs.attach",dict(board=row["board"],compiler="connected",
                        connection=link["connection"],grant=row["id"],target=row["target"],folder=str(self.home)),False)
                    await page.reload()
                    await page.click('#appNodes [data-id="other"]')
                    await page.wait_for_selector('#treeInstalled:has-text("未安装")')
                    self.assertFalse(await page.is_visible("#treeUninstall"))
                    await page.click('#appNodes [data-id="menu"]')
                    self.assertFalse(await page.is_visible("#treeBuild") or await page.is_visible("#treeUninstall"))
                    await page.click('#appNodes [data-id="clock"]')
                    await page.wait_for_selector("#treeUninstall:visible")
                    await page.click("#deviceSource")
                    self.assertTrue(await page.is_visible("#deviceApps"))
                    self.assertFalse(await page.is_visible("#treeDetails"))
                    await page.click("#projectSource")
                    self.assertTrue(await page.is_visible("#treeDetails"))
                    self.assertEqual(await page.locator("#appNodes [aria-selected=true]").get_attribute("data-id"), "clock")
                    self.assertTrue(await page.locator("#treeDetails").evaluate("e=>e.scrollWidth<=e.clientWidth"))
                    if scope=="ask":
                        await page.set_viewport_size({"width":390,"height":710})
                        await page.click("#workspaceSwitch")
                    await page.click("#treeEdit")
                    await page.fill("#appInfoVersion","1.2")
                    self.assertTrue(await page.locator("#appInfoDialog").evaluate("e=>e.scrollWidth<=e.clientWidth"))
                    await page.click("#appInfoSave")
                    await page.wait_for_selector('#appInfoError:has-text("三段")')
                    await page.fill("#appInfoVersion","1.0.0")
                    await page.fill('#appInfoForm [name="author"]',"Lin")
                    manifest.write_text(manifest.read_text()+"\n")
                    await page.click("#appInfoSave")
                    await page.click("#appInfoReload:visible")
                    await page.wait_for_selector("#appInfoReload",state="hidden")
                    self.assertEqual(await page.input_value('#appInfoForm [name="author"]'),"Studio")
                    await page.fill('#appInfoForm [name="author"]',"Lin")
                    await page.fill('#appInfoForm [name="name_zh"]',"我的时钟")
                    await page.click("#appInfoSave")
                    await page.wait_for_selector('#treeAuthor:has-text("Lin")')
                    if scope=="ask":
                        await page.keyboard.press("Escape")
                        await page.set_viewport_size({"width":1280,"height":720})
                    self.assertEqual(json.loads(manifest.read_bytes())["name"]["zh-cn"],"我的时钟")
                    self.assertFalse(applied or approvals)
                    await page.click("#treeBuild")
                    await page.click('#appActionConfirm:has-text("允许并编译安装")')
                    if scope=="ask":
                        await page.click('#programRows button:has-text("允许新建一次")')
                        await page.wait_for_selector('#programRows .deployCard.pending')
                        self.assertFalse(applied)
                        await page.check('#programRows .deployCard [value=unofficial]')
                        await page.click('#programRows .deployCard button:has-text("确认安装")')
                        await page.keyboard.press("Escape")
                    await page.wait_for_selector('#treeInstalled:has-text("1.0.0-dev")')
                    self.assertEqual(json.loads(manifest.read_bytes())["version"], "1.0.0")
                    self.assertEqual(await page.inner_text("#treeOriginal"), "v1.0.0")
                    self.assertFalse(await page.is_visible("#treeUninstall"))
                    self.assertEqual(approvals[0]["system"],["clock"])
                    self.assertEqual(len(applied),1)
                    self.assertTrue(applied[0]["consume"])
                    if scope=="full":
                        for expected in (2,3):
                            await page.click("#treeEdit")
                            await page.fill("#appInfoVersion","1.0.1-dev")
                            await page.fill('#appInfoForm [name="description_zh"]',"开发迭代 "+str(expected))
                            await page.click("#appInfoSave")
                            await page.wait_for_selector('#treeVersion:has-text("1.0.1-dev")')
                            await page.click("#treeBuild:enabled")
                            await page.wait_for_selector('#treeInstalled:has-text("1.0.1-dev")')
                            for _ in range(80):
                                if len(applied)==expected:
                                    break
                                await page.wait_for_timeout(100)
                            self.assertEqual(len(applied),expected)
                            self.assertFalse(await page.is_visible("#appInfoDialog"))
                        self.assertEqual(len(approvals),1)
                    installs=len(applied)
                    await page.click("#treeRestore:enabled")
                    await page.wait_for_selector("#deviceRemoveConfirm:enabled")
                    self.assertIn("→ v1.0.0",await page.inner_text("#deviceRemoveApp"))
                    await page.keyboard.press("Escape")
                    self.assertEqual(len(applied),installs)
                    await page.click("#treeRestore:enabled")
                    await page.click('#deviceRemoveConfirm:has-text("确认恢复")')
                    await page.wait_for_selector("#treeUninstall:visible")
                    self.assertEqual(await page.inner_text("#treeInstalled"),"v1.0.0")
                    self.assertFalse(await page.is_visible("#treeRestore"))
                    self.assertEqual(applied[-1]["pick"],"restore:clock")
                    self.assertEqual(len(applied),installs+1)
                    installs=len(applied)
                    await page.click("#treeUninstall")
                    await page.click("#appActionDialog [data-close]")
                    self.assertEqual(len(applied),installs)
                    await page.click("#treeUninstall")
                    await page.click('#appActionConfirm:has-text("确认卸载")')
                    if scope=="ask":
                        await page.wait_for_selector("#programRows .deployCard.pending")
                        self.assertEqual(len(applied),installs)
                        await page.check('#programRows .deployCard [value=remove_system]')
                        await page.click('#programRows .deployCard button:has-text("确认卸载")')
                        await page.keyboard.press("Escape")
                    await page.wait_for_selector('#treeInstalled:has-text("未安装")')
                    self.assertFalse(await page.is_visible("#treeUninstall"))
                    self.assertEqual(applied[-1]["pick"],"uninstall:clock")
                    self.assertEqual(len(applied),installs+1)
                    self.assertEqual(json.loads(manifest.read_bytes())["version"],"1.0.1-dev" if scope=="full" else "1.0.0")
                    self.assertFalse(errors,errors)
                await browser.close()

    @unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0, "Linux SSH fixture")
    async def test_project_device_comparison_uses_id_and_stays_read_only(self):
        self.enable_direct()
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1", rockusb="123")
        project_fixture(self.home)
        for app,title in (("clock","工程时钟"),("only_project","独立应用")):
            base = self.home/"apps"/app/"base"
            base.mkdir(parents=True)
            (base/"info.json").write_text(json.dumps(dict(id=app, version="1.2.3-dev", author="Lin",
                name={"zh-cn":title,"en":"Clock Dev"}, description={"zh-cn":"显示时间","en":"Time"},
                dependencies={"pgs_core":{"version":"0.1.1-dev"}}, private="SECRET")))
        items = [dict(app="clock",name="实机时钟",name_en="Clock",version="1.2.3",source="builtin",
                      author="Alice",core="0.1.1",description="设备时间",description_en="Time"),
                 dict(app="only_device",name="独立应用",version="1.0.0",source="official")]
        actions, errors = [], []
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER","chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service:
                service.linux_server = False
                service.device_apps.inventory = lambda _: dict(items=items,skipped=0,legacy=False)
                self.link = service.stations
                page = await browser.new_page(viewport={"width":1280,"height":760})
                page.on("pageerror",lambda exc:errors.append(str(exc)))
                page.on("request",lambda r: actions.append(r.post_data_json["action"])
                        if r.url.endswith("/v1") and r.method=="POST" else None)
                page.set_default_timeout(10000)
                await self.open_workstation(page,service)
                self.link.dispatch("station.connect",dict(self.cfg,direct=True))
                await self.wait("online")
                link = self.link.status()["program_link"]
                row = await asyncio.to_thread(self.link.request_connected,dict(board=self.b.cfg["board"],
                    connection=link["connection"],user=link["user"],scope="read",minutes=0))
                await page.click("#grantAllow")
                await page.wait_for_selector("#grantDecision",state="hidden")
                await asyncio.to_thread(self.link.compiler,"pgs.attach",dict(board=row["board"],compiler="connected",
                    connection=link["connection"],grant=row["id"],target=row["target"],folder=str(self.home)),False)
                await page.reload()
                await page.click('#appNodes [data-id="clock"]')
                await page.wait_for_selector('#treeInstalled:has-text("1.2.3")')
                self.assertTrue(await page.is_disabled("#treeDevice"))
                await page.click("#treeCompare")
                await page.wait_for_selector("#compareTable:visible")
                result = await page.inner_text("#compareTable")
                for field in ("工程时钟","实机时钟","Lin","Alice","1.2.3-dev","0.1.1-dev","开发版","设备时间"):
                    self.assertIn(field,result)
                self.assertNotIn("SECRET",result)
                self.assertTrue(await page.locator("#compareRows tr.different").count()>=4)
                await page.click("#compareJump")
                await page.wait_for_selector('#deviceAppList details[open][data-app="clock"]')
                await page.click('#deviceAppList [data-app="only_device"] summary')
                await page.click('#deviceAppList [data-app="only_device"] .compareApp')
                await page.wait_for_selector('#compareNote:has-text("当前工程中没有")')
                self.assertFalse(await page.is_visible("#compareJump"))
                await page.keyboard.press("Escape")
                await page.click('#deviceAppList [data-app="clock"] summary')
                await page.click('#deviceAppList [data-app="clock"] .compareApp')
                await page.click("#compareJump:visible")
                await page.wait_for_selector('#appNodes [data-id="clock"][aria-expanded="true"]')
                await page.set_viewport_size({"width":390,"height":710})
                await page.click("#workspaceSwitch")
                await page.click('#appNodes [data-id="only_project"]')
                await page.click("#treeCompare")
                await page.wait_for_selector('#compareNote:has-text("尚未安装")')
                self.assertTrue(await page.locator("#appCompare").evaluate("e=>e.scrollWidth<=e.clientWidth"))
                await page.keyboard.press("Escape")
                self.assertFalse({"ui.app.save","ui.app.build","pgs.deploy","ui.device.review","ui.device.uninstall"}.intersection(actions))
                self.assertFalse(errors or self.b.run.writes,errors)
            await browser.close()

    async def test_official_backup_requires_confirmation(self):
        from boardduet.device_apps import DeviceApps
        self.b.run=FakeTools()
        self.b.cfg.update(adb="ADB1",rockusb="123")
        item=dict(app="clock",name="时钟",version="1.2.0",sha256="c"*64,size=1000000,
                  current="2.0.0-dev",backup_only=True,backup_current="1.0.0",update=True,older=False)
        calls,errors=[],[]
        def exchange(tool,target,cmd):
            action=cmd["action"]
            calls.append(action)
            if action=="inventory":
                return dict(items=[],skipped=0)
            if action=="official-list":
                if calls.count(action)==1:
                    raise Fault("NO_CATALOG","no catalog")
                return dict(items=[item],publisher="b"*64)
            self.assertEqual(cmd["pick"],"install:"+item["sha256"])
            if action=="official-prepare":
                return dict(item,pick=cmd["pick"],source="official",publisher="b"*64,token="d"*64,
                            risks=["replace_release"],install_runtime=False)
            self.assertEqual(action,"official-apply")
            self.assertEqual(cmd["accept"],["replace_release"])
            return dict(version=item["version"],token=cmd["token"],verified="backed_up")
        async with async_playwright() as pw:
            browser=await getattr(pw,os.getenv("RK_BROWSER","chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch("boardduet.deployment.exchange",side_effect=exchange):
                service.linux_server=False
                service.device_apps=DeviceApps(self.b)
                page=await browser.new_page(viewport={"width":390,"height":720})
                page.set_default_timeout(8500)
                page.on("pageerror",lambda exc:errors.append(str(exc)))
                await self.open_workstation(page,service)
                await page.click("#workspaceSwitch")
                await page.click("#officialOpen")
                await page.wait_for_selector('#officialStatus:has-text("清单暂不可用")')
                await page.click("#officialGo")
                await page.click("#officialSignature summary")
                await page.wait_for_selector('#officialSignature code:visible')
                self.assertTrue(await page.locator("#officialDialog").evaluate("e=>e.scrollWidth<=e.clientWidth"))
                await page.click(".officialEntry button")
                await page.wait_for_selector('#officialItems:has-text("不切换应用")')
                await page.click("#officialCancel")
                self.assertNotIn("official-apply",calls)
                await page.click("#officialOpen")
                await page.click(".officialEntry button")
                await page.click('#officialGo:has-text("确认更新正式版备份")')
                await page.wait_for_selector('#officialStatus:has-text("正式版备份已更新")')
                self.assertEqual(calls.count("official-apply"),1)
                self.assertFalse(errors or self.b.programs.grants,errors)
            await browser.close()

    async def test_restore_original_offline_from_installed_apps(self):
        from boardduet.device_apps import DeviceApps
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1",rockusb="123")
        original = dict(version="0.8.4",source="official")
        installed = dict(app="clock",name="时钟",version="1.0.1-dev",source="dev-"+"a"*24,
                         pick="launch:clock",original=original,restore="restore:clock")
        calls,errors = [],[]

        def device(tool,target,command):
            calls.append(command["action"])
            if command["action"]=="inventory":
                return dict(items=[installed.copy()], skipped=0)
            self.assertEqual(command["pick"], "restore:clock")
            if command["action"]=="plan":
                return dict(original,app="clock",name="原来的时钟",current=installed["version"],
                            pick=command["pick"],risks=["downgrade","exit_app"],token="e"*64)
            self.assertEqual(command["accept"],["downgrade","exit_app"])
            installed.pop("original")
            installed.pop("restore")
            installed.update(original,uninstall="uninstall:clock",system=True)
            return dict(token=command["token"],verified="restored",version=original["version"])

        async with async_playwright() as pw:
            browser = await getattr(pw,os.getenv("RK_BROWSER","chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch("boardduet.deployment.exchange",side_effect=device):
                service.linux_server = False
                service.device_apps = DeviceApps(self.b)
                page=await browser.new_page(viewport={"width":390,"height":720})
                page.on("pageerror",lambda exc:errors.append(str(exc)))
                page.set_default_timeout(9500)
                await self.open_workstation(page,service)
                await page.click("#workspaceSwitch")
                await page.click("#deviceAppList summary")
                self.assertIn("0.8.4",await page.inner_text("#deviceAppList .backup"))
                self.assertFalse(await page.is_visible("#deviceAppList .remove"))
                await page.click("#deviceAppList .restore")
                await page.wait_for_selector("#deviceRemoveConfirm:enabled")
                self.assertIn("v1.0.1-dev → v0.8.4",await page.inner_text("#deviceRemoveApp"))
                self.assertIn("无需下载",await page.inner_text("#deviceRemoveImpact"))
                self.assertIn("官方源",await page.inner_text("#deviceRemoveImpact"))
                self.assertNotIn("apply",calls)
                await page.click("#deviceRemoveConfirm")
                await page.wait_for_selector("#deviceAppList .remove")
                self.assertFalse(await page.is_visible("#deviceAppList .restore"))
                self.assertIn("v0.8.4",await page.inner_text("#deviceAppList summary"))
                self.assertEqual(calls.count("apply"),1)
                self.assertFalse(self.b.programs.grants or service.stations.direct or errors,errors)
            await browser.close()

    async def test_device_apps_without_compiler(self):
        from boardduet.device_apps import DeviceApps
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1", rockusb="123")
        calls, errors, actions = [], [], []
        installed = [dict(app="clock", name="时钟", name_en="Clock", author="Lin", version="1.1.0",
                          source="builtin", description="查看当地时间。", pick="launch:clock",
                          uninstall="uninstall:clock", system=True),
                     dict(app="timer", name="番茄钟", author="Studio", version="1.0.1",
                          source="dev-012345678901234567890123", pick="launch:timer")]

        def exchange(tool, target, command):
            calls.append(command["action"])
            self.assertEqual(target,"ADB1")
            if command["action"] == "inventory":
                return dict(items=installed.copy(), skipped=0)
            self.assertEqual(command["pick"],"uninstall:clock")
            if command["action"] == "plan":
                return dict(installed[0], pick=command["pick"], token="b"*64, risks=["remove_system","exit_app"])
            self.assertEqual(command["accept"],["remove_system","exit_app"])
            installed.pop(0)
            return dict(token=command["token"],version="1.1.0",verified="removed")

        async with async_playwright() as pw:
            browser = await getattr(pw,os.getenv("RK_BROWSER","chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            with listener(self.b) as service, patch("boardduet.deployment.exchange",side_effect=exchange):
                service.linux_server = False
                service.device_apps = DeviceApps(self.b)
                page = await browser.new_page(viewport={"width":1280,"height":720})
                page.set_default_timeout(8500)
                page.on("pageerror",lambda exc: errors.append(str(exc)))
                page.on("request",lambda r: actions.append(r.post_data_json["action"])
                        if r.url.endswith("/v1") and r.method=="POST" else None)
                await self.open_workstation(page,service)
                await page.wait_for_selector('#deviceCount:has-text("2")')
                self.assertFalse(await page.is_visible("#appTree") or await page.is_visible("#treeNew"))
                self.assertFalse(await page.is_visible("#treeContinue") or await page.is_visible("#treeBuild"))
                await page.click('#deviceAppList [data-app="clock"] summary')
                for text in ("时钟","Clock","Lin","查看当地时间","系统内置","1.1.0"):
                    self.assertIn(text,await page.inner_text("#deviceAppList details[open]"))
                self.assertTrue(await page.evaluate("() => document.documentElement.scrollHeight<=innerHeight"))
                await page.click('#deviceAppList button.remove')
                await page.wait_for_selector("#deviceRemoveConfirm:enabled")
                self.assertIn("退出",await page.inner_text("#deviceRemoveImpact"))
                await page.keyboard.press("Escape")
                self.assertNotIn("apply",calls)
                await page.click('#deviceAppList button.remove')
                await page.wait_for_selector("#deviceRemoveConfirm:enabled")
                await page.evaluate("""() => {
                    window.savedInventory=devices;
                    devices={adb:[]};
                    appWorkspace.sync();
                }""")
                self.assertFalse(await page.is_visible("#deviceRemoveDialog"))
                self.assertFalse(await page.locator("#deviceAppList details").count())
                self.assertNotIn("apply",calls)
                await page.evaluate("() => {devices=window.savedInventory;appWorkspace.sync();}")
                await page.wait_for_selector('#deviceCount:has-text("2")')
                await page.set_viewport_size({"width":390,"height":760})
                await page.click("#workspaceSwitch")
                await page.click('#deviceAppList [data-app="timer"] summary')
                self.assertFalse(await page.is_visible("#deviceAppList details[open] button.remove"))
                self.assertTrue(await page.locator("#appPicker").evaluate("e=>e.scrollWidth<=e.clientWidth"))
                await page.click('#deviceAppList [data-app="clock"] summary')
                await page.click('#deviceAppList button.remove')
                await page.click("#deviceRemoveConfirm:enabled")
                await page.wait_for_selector('#deviceCount:has-text("1")')
                self.assertEqual(calls.count("apply"),1)
                self.assertFalse(await page.locator('#deviceAppList [data-app="clock"]').count())
                self.assertFalse(self.b.programs.grants or service.stations.direct)
                self.assertFalse(any(a.startswith(("program.", "pgs.", "ui.app.")) or a=="ui.apps" for a in actions),actions)
                self.assertFalse(errors,errors)
            await browser.close()

    async def test_single_app_tree_and_bounded_home(self):
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1", rockusb="123")
        for i in range(110):
            self.b.notices.publish("copilot", dict(text=f"开发进度 {i}"))
            self.b.journal.save_operation(dict(job_id=str(i), request_id="req"+str(i),
                board=self.b.cfg["board"], target="ADB1", kind="deployment", state="succeeded", started=i,
                plan=dict(app="demo", version=str(i), pick="install")))
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width":2560,"height":1440})
            page.set_default_timeout(7000)
            with listener(self.b) as service:
                await self.open_workstation(page,service)
                await page.evaluate("""() => {
                    const demo={key:"test",manual:{apps:{clock:"时钟",game:"方块游戏"},reserved:[]}};
                    window.simulator.workspaceRoute=()=>demo;appWorkspace.sync();
                }""")
                await page.click("#treeRootRow")
                self.assertFalse(await page.is_visible("#appNodes"))
                await page.focus("#treeRoot")
                await page.keyboard.press("ArrowRight")
                await page.keyboard.press("Enter")
                self.assertTrue(await page.is_enabled("#treeContinue"))
                self.assertTrue(await page.is_visible("#treeDetails"))
                await page.keyboard.press("ArrowLeft")
                self.assertFalse(await page.is_visible("#treeDetails"))
                await page.keyboard.press("ArrowRight")
                self.assertTrue(await page.is_visible("#treeDetails"))
                await page.click('#appNodes [data-id="game"]')
                self.assertEqual(await page.locator('#appNodes [aria-expanded="true"]').count(),1)
                self.assertEqual(await page.locator('#appNodes [aria-selected="true"]').all_inner_texts(), ["方块游戏"])
                self.assertNotIn("clock", await page.inner_text("#appRail"))
                await page.wait_for_selector("#agentFeed .notice")
                self.assertEqual(await page.locator("#agentFeed .notice").count(),100)
                await page.click("#appHistory summary")
                self.assertEqual(await page.locator("#appReceipts p").count(),100)
                for w,h in [(2560,1440),(1920,1080),(1280,720),(1024,768)]:
                    await page.set_viewport_size({"width":w,"height":h})
                    self.assertTrue(await page.evaluate("""() => {
                        const root=document.documentElement;
                        return root.scrollHeight<=innerHeight && root.scrollWidth<=innerWidth &&
                            ["#agentFeed","#overview .panel:first-child"].every(selector=>{
                              const box=document.querySelector(selector);
                              return box.scrollHeight>box.clientHeight;
                            });
                    }"""), (w,h))
                await page.click("#workspaceSwitch")
                await page.click('#appPicker [data-id="clock"]')
                self.assertTrue(await page.is_visible("#appPicker #treeSim"))
                await page.click("#treeContinue")
                await page.fill("#requestText","时间数字加粗")
                self.assertIn("apps/clock/docs/",await page.input_value("#handoffText"))
                prompt=await page.input_value("#handoffText")
                for text in ("apps/clock/base/info.json","0.1.1-dev","PGS_CORE_VERSION","dependencies.pgs_core.version","只读查看"):
                    self.assertIn(text,prompt)
                self.assertNotIn("apps/game/",await page.input_value("#handoffText"))
                await page.keyboard.press("Escape")
                await page.click("#discardConfirm")
                await page.set_viewport_size({"width":1280,"height":720})
                await page.click("#treeNew")
                self.assertEqual(await page.input_value("#handoffGoal"),"develop")
                self.assertNotIn("apps/clock/",await page.input_value("#handoffText"))
            await browser.close()

    async def test_new_app_has_no_draft_and_close_is_confirmed(self):
        self.b.run = FakeTools()
        async with async_playwright() as pw:
            browser = await getattr(pw,os.getenv("RK_BROWSER","chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page()
            page.set_default_timeout(6500)
            with listener(self.b) as service:
                await self.open_workstation(page, service)
                await page.click('[data-goal="develop"]')
                await page.fill("#requestText","根据天气提醒我带伞")
                text = await page.input_value("#handoffText")
                self.assertIn("中英文",text)
                self.assertIn("APP_ID",text)
                self.assertIn("apps/APP_ID/base/info.json",text)
                self.assertIn("0.1.1-dev",text)
                self.assertNotIn("my_app",text)
                self.assertTrue(await page.is_enabled("#copyHandoff"))
                self.assertFalse(await page.locator("#appIdInput,#workspacePath,#manualId").count())
                await page.click("#handoffDialog [data-leave]")
                await page.click("#discardRequest [data-close]")
                self.assertEqual(await page.input_value("#requestText"),"根据天气提醒我带伞")
                await page.keyboard.press("Escape")
                await page.click("#discardConfirm")
                await page.click('[data-goal="develop"]')
                self.assertEqual(await page.input_value("#requestText"),"")
                self.assertFalse(await page.is_visible("#workspaceSwitch"))
                await page.click("#useExample")
                await page.evaluate("""() => Object.defineProperty(navigator,'clipboard',
                    {value:{writeText:async value=>{globalThis.savedText=value;}}})""")
                await page.click("#copyHandoff")
                await page.wait_for_selector("#copyHandoff.copied")
                await page.keyboard.press("Escape")
                self.assertFalse(await page.is_visible("#discardRequest"))
                self.assertFalse(await page.is_visible("#handoffDialog"))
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
                await usb.click("#grantAllow")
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
    @unittest.skipIf(sys.platform == "win32", "isolate the desktop instance lock with a temporary HOME")
    async def test_clear_configuration_and_reenroll(self):
        from boardduet.server import RESET_FILES
        from tests.test_workstation import request
        root = self.home/"reset-service"
        root.mkdir()
        (root/"board.json").write_text(json.dumps(dict(board="temp-keyboard", source=str(self.home))))
        (root/"firmware.img").write_bytes(b"preserve")
        # The reset must exercise a real process restart, without contacting GitHub.
        offline = """
from unittest.mock import patch
from boardduet.github_login import DeviceFlow
import rkctl
with patch.object(DeviceFlow, 'start', return_value=dict(challenge='test', user_code='TEST-CODE', wait=0)), \\
     patch.object(DeviceFlow, 'poll', return_value=dict(id=42, login='TestUser')):
    rkctl.main()
"""
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-c", offline, "serve", "--port", "0",
            cwd=Path(__file__).resolve().parents[1],
            env=dict(os.environ, HOME=str(self.home), RKCTL_HOME=str(root)), stdout=-1, stderr=-1)

        async def stop():
            if proc.returncode is None:
                proc.terminate()
            await asyncio.wait_for(proc.communicate(), 6)
        self.addAsyncCleanup(stop)
        await asyncio.wait_for(proc.stdout.readline(), 8)
        local = json.loads((root/"local.json").read_text())
        port = local["port"]
        errors = []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width": 390, "height": 720})
            page.set_default_timeout(13000)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            await page.goto(f"http://127.0.0.1:{port}/")
            await self.check_setup_dialog(page)
            await page.check("#rememberDevice")
            await page.click("#loginSubmit")
            await self.manual_setup(page)
            await page.wait_for_selector("body:not(.locked) #settings")
            token = await page.evaluate("sessionStorage.getItem('rk-local')")
            await page.evaluate("""() => {
                localStorage.setItem('other-app', 'keep');
                localStorage.setItem('boardduet-preview-quality', '95');
                localStorage.setItem('boardduet-view', 'pro');
            }""")
            await page.click("#settings")
            await page.click("#resetConfig")
            await page.click("#resetNext")
            await page.wait_for_selector("#resetFinal")
            await page.click("#resetCancel")
            self.assertEqual(json.loads((root/"board.json").read_text())["board"], "temp-keyboard")
            self.assertTrue((root/"web-devices.json").exists())
            for name in RESET_FILES:
                if not (root/name).exists():
                    (root/name).write_text("disposable fixture")
            await page.click("#resetConfig")
            self.assertFalse(await page.is_visible("#resetFinal"))
            await page.click("#resetNext")
            await page.click("#resetFinal")
            await self.check_setup_dialog(page)
            self.assertFalse([name for name in RESET_FILES if (root/name).exists()])
            self.assertNotEqual(json.loads((root/"local.json").read_text())["token"], local["token"])
            self.assertFalse(request(port, "doctor", token)["ok"])
            self.assertEqual((root/"firmware.img").read_bytes(), b"preserve")
            self.assertTrue((root/"jobs.sqlite").exists())
            self.assertEqual(await page.evaluate("Object.keys(localStorage)"), ["other-app"])
            self.assertFalse(errors)
            await browser.close()

    async def test_loader_failure_retry_and_background_recovery(self):
        self.b.run = tools = LoaderTools()
        self.b.cfg.update(adb="ADB1")
        tools.loader = tools.device.replace("Loader", "Maskrom")
        errors = []
        async with async_playwright() as pw:
            browser = await getattr(pw, os.getenv("RK_BROWSER", "chromium")).launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width": 320, "height": 568})
            page.set_default_timeout(11000)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            with listener(self.b) as service:
                await self.open_workstation(page, service)
                await page.click("#journey button:first-child")
                await page.wait_for_selector("#loaderDialog[open]")
                self.assertTrue(await page.locator("#loaderDialog").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                await page.click("#loaderConfirm")
                await page.wait_for_selector('#loaderHeading:has-text("下载设备未绑定")')
                self.assertIn("未发送复位", await page.inner_text("#loaderMessage"))
                self.assertFalse(self.b.cfg["rockusb"])
                self.assertEqual(tools.operations, ["reboot loader"])
                await page.click("#loaderConfirm")
                await page.click("#guideClose")
                await page.click("#guideExitConfirm")
                tools.adb, tools.ld, tools.loader = tools.restored, tools.empty, tools.device
                await page.click("#settings")
                await page.click("#rescan")
                await page.click("#setupBindLoader:enabled")
                await page.click("#loaderConfirm")
                await page.wait_for_selector('#loaderLater:has-text("后台继续")')
                await page.reload()
                await page.wait_for_selector('#stepAction:has-text("连接编译机")')
                self.assertEqual(await page.evaluate("cfg.rockusb"), "123")
                self.assertEqual(self.b.cfg["rockusb"], "123")
                self.assertEqual(self.b.devices["identity"]["adb"], "ADB1")
                self.assertEqual(tools.operations, ["reboot loader", "reboot loader", "rd"])
                await page.click("#settings")
                self.assertEqual(await page.input_value('#configForm [name="rockusb"]'), "123")
                self.assertFalse(await page.is_visible("#setupBindLoader"))
                self.assertFalse(errors or tools.writes, errors)
            await browser.close()

    async def test_guided_keyboard_to_checked_project(self):
        self.enable_direct()
        self.enterContext(patch("boardduet.deployment.exchange", side_effect=FakeDeployment()))
        self.b.run = LoaderTools()
        self.b.cfg.update(adb="")
        project_fixture(self.home, signing=True)
        approvals = []

        def signing(board, web, parent, route, confirm):
            if confirm is not None:
                approvals.append(confirm)
            return dict(state="trusted" if approvals else "missing", fingerprint="a"*64, previous="",
                        revision="b"*64, apps=[] if approvals else ["pomodoro"], system=["setting"],
                        granted=["pomodoro"] if approvals else [], systems=[], changed=False)

        self.enterContext(patch("boardduet.signing.enrollment", side_effect=signing))
        (self.home/"apps").mkdir(exist_ok=True)
        errors, actions = [], []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width": 390, "height": 700})
            page.set_default_timeout(10500)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("request", lambda r: actions.append(r.post_data_json["action"])
                    if r.url.endswith("/v1") and r.method == "POST" else None)

            async def advance(step, label):
                if step:
                    await page.locator('#guideSteps [aria-current="step"]').filter(has_text=step).wait_for()
                else:
                    self.assertEqual(await page.locator("#guideSteps .done").count(), 4)
                button = page.locator("#guide .primary:visible")
                await button.filter(has_text=label).wait_for()
                self.assertEqual(await button.count(), 1)
                self.assertTrue(await button.evaluate("el=>el.getBoundingClientRect().bottom<=innerHeight"))
                self.assertTrue(await page.locator("#guide .body").evaluate("el=>el.scrollWidth<=el.clientWidth"))
                await button.click()

            with listener(self.b) as service:
                self.link = service.stations
                service.linux_server = False
                await self.open_workstation(page, service)
                await page.locator("#stepAction").filter(has_text="开始连接").click()
                await advance("连接键盘", "检测设备")
                await advance("连接键盘", "确认绑定并继续")
                await page.wait_for_selector("#loaderDialog[open]")
                self.assertIn("高级调试", await page.inner_text("#guideCheck"))
                self.assertEqual(self.b.run.operations, [])
                await page.click("#loaderConfirm")
                await page.wait_for_selector('#loaderHeading:has-text("下载设备已绑定")')
                self.assertEqual(self.b.run.operations, ["reboot loader", "rd"])
                self.assertEqual(self.b.cfg["rockusb"], "123")
                await page.click("#loaderConfirm")
                await page.fill("#serverHost", self.cfg["host"])
                await page.fill("#serverPort", str(self.cfg["port"]))
                await advance("连接编译机", "检查服务器")
                await page.wait_for_selector("#serverTrust")
                self.assertNotIn("station.connect", actions)
                await page.fill("#serverPassword", "discard-on-change")
                await page.fill("#serverPort", "")
                self.assertFalse(await page.is_visible("#serverTrust"))
                self.assertEqual(await page.input_value("#serverPassword"), "")
                await page.fill("#serverPort", str(self.cfg["port"]))
                await advance("连接编译机", "检查服务器")
                await page.fill("#serverPassword", self.cfg["password"])
                await advance("连接编译机", "信任并连接")
                await page.wait_for_selector("#flowScope")
                self.assertEqual(await page.input_value("#flowScope"), "full")
                self.assertTrue(await page.is_checked('#flowTerm input[value="0"]'))
                self.assertEqual(await page.locator("#flowTerm input").count(), 5)
                await page.select_option("#flowScope", "ask")
                await page.check('#flowTerm input[value="10080"]')
                await advance("设备授权", "发送授权申请")
                await page.wait_for_selector('#grantDuration:visible:has-text("一周")')
                self.assertNotIn("program.approve", actions)
                await page.keyboard.press("Escape")
                await page.wait_for_selector("#grantDecision", state="hidden")
                await page.keyboard.press("Escape")
                await page.wait_for_selector('#guideExitStep:has-text("第 3 步")')
                self.assertNotIn("无法通过 Rockusb", await page.inner_text("#guideMissing"))
                await page.click("#guideExitConfirm")
                await page.locator("#stepAction").filter(has_text="设备授权").click()
                await advance("设备授权", "查看授权申请")
                await page.click("#grantAllow")
                await page.wait_for_selector("#flowPick")
                await page.click("#guideClose")
                await page.wait_for_selector('#guideExitStep:has-text("第 4 步")')
                self.assertNotIn("未完成设备授权", await page.inner_text("#guideMissing"))
                await page.click("#guideExit [data-close]")
                await advance("选择项目", "选择项目文件夹")
                await page.wait_for_selector('#folderInfo:has-text("apps 和 tools")')
                await page.click("#chooseFolder:enabled")
                self.assertEqual(await page.input_value("#flowFolder"), "/")
                self.assertNotIn("pgs.attach", actions)
                # SFTP sees a chroot in this fixture; use its shell path for attachment.
                await page.click("#flowManual summary")
                await page.fill("#flowFolder", str(self.home/"apps"))
                await advance("选择项目", "信任并检查项目")
                await page.wait_for_selector('#guideError:has-text("tools/escreen")')
                self.assertNotIn("pgs.check", actions)
                await page.fill("#flowFolder", str(self.home))
                self.assertFalse(await page.is_visible("#guideError"))
                await advance("选择项目", "信任并检查项目")
                await page.wait_for_selector('#guideHeading:has-text("确认开发签名")')
                self.assertFalse(approvals)
                self.assertEqual(await page.inner_text("#flowSigning code"), "a"*64)
                self.assertFalse(await page.is_checked('#flowSigning input[value="setting"]'))
                await page.check('#flowSigning input[value="pomodoro"]')
                await advance("选择项目", "信任开发签名")
                await page.wait_for_selector('#guideHeading:has-text("连接完成")')
                self.assertEqual(approvals, [dict(fingerprint="a"*64, previous="", revision="b"*64,
                                                  apps=["pomodoro"], system=[])])
                self.assertEqual(await page.locator("#journey .done").count(), 4)
                await advance("", "继续开发")
                await page.wait_for_selector("#handoffDialog[open]")
                await page.select_option("#handoffGoal","develop")
                await page.fill("#appNameInput", "晨间提醒")
                await page.fill("#requestText", "每天早上 8 点提醒喝水")
                await page.wait_for_selector("#copyHandoff:enabled")
                text = await page.input_value("#handoffText")
                self.assertIn("晨间提醒",text)
                self.assertIn("run.py device status",text)
                self.assertIn("每次询问",text)
                self.assertNotIn("本次已完全授权",text)
                self.assertIn("apps/APP_ID/docs/",text)
                self.assertIn("apps/template",text)
                self.assertFalse((self.home/"apps/my_app").exists())
                await page.keyboard.press("Escape")
                await page.click("#discardConfirm")
                await page.evaluate("""() => Object.defineProperty(navigator, 'clipboard',
                    {value: {writeText: async value => {globalThis.copied = value;}}})""")
                await page.click('[data-goal="authorization"]')
                await page.wait_for_selector('#toast:has-text("已复制授权入口")')
                self.assertFalse(await page.is_visible("#handoffDialog"))
                entry = await page.evaluate("globalThis.copied")
                for item in ("每次询问", "BD_DIR=", "run.py hardware doctor", "run.py device status", "PROJECT=current"):
                    self.assertIn(item,entry)
                for item in (service.secret, self.cfg["password"], "晨间提醒", "GOAL.md", "deploy", "build APP"):
                    self.assertNotIn(item,entry)
                await page.evaluate("() => {navigator.clipboard.writeText=async()=>{throw Error('blocked')};}")
                await page.click('[data-goal="authorization"]')
                await page.wait_for_selector("#handoffText:focus")
                self.assertEqual(await page.input_value("#handoffText"), entry)
                self.assertTrue(await page.locator("#handoffText").evaluate(
                    "e=>e.readOnly && !e.selectionStart && e.selectionEnd===e.value.length"))
                await page.select_option("#handoffGoal","develop")
                self.assertFalse(await page.locator("#handoffText").evaluate("e=>e.readOnly"))
                await page.keyboard.press("Escape")
                (self.home/"apps/water_timer").mkdir()
                await page.click("#workspaceSwitch")
                await page.click("#workspaceRefresh:enabled")
                await page.click('#appPicker [data-id="water_timer"]')
                self.assertTrue(await page.is_disabled("#treeSim"))
                await page.click("#treeContinue")
                await page.fill("#requestText","新的想法")
                self.assertIn("apps/water_timer/docs/",await page.input_value("#handoffText"))
                self.assertEqual(actions.count("pgs.attach"), 2)
                for action in ("devices.bind_adb", "station.connect", "program.request_connected",
                               "program.approve", "pgs.check"):
                    self.assertEqual(actions.count(action), 1, action)
                # Reconnect: fresh worker and device check, no new approval or folder selection.
                await page.keyboard.press("Escape")
                await page.click("#discardConfirm")
                await page.click("#remote")
                await page.click("#leaveServer")
                await self.wait("idle")
                await page.fill("#serverPassword", self.cfg["password"])
                await page.click("#joinServer")
                await page.wait_for_selector('#guide[open] #guideHeading:has-text("连接完成")')
                self.assertEqual(await page.locator("#journey .done").count(), 4)
                self.assertEqual(actions.count("pgs.check"), 2)
                self.assertFalse(await page.is_visible("#flowPick"))
                self.assertEqual(len(approvals), 1)
                self.assertEqual(actions.count("program.approve"), 1)
                self.assertEqual(actions.count("pgs.attach"), 2)
                await page.click("#guideNext")
                await page.wait_for_selector("#handoffDialog[open]")
                await page.keyboard.press("Escape")
                await page.click("#identityOpen")
                await page.wait_for_selector("#identityRemoteDigest")
                self.assertIn("a"*64,await page.inner_text("#identityRemoteDigest"))
                self.assertFalse(await page.is_visible("#identityLocal"))
                await page.click("#identityCompiler")
                await page.wait_for_selector('#pgsSigning button:has-text("关联 GitHub")')
                page.once("dialog",lambda dialog:dialog.accept())
                await page.click('#pgsSigning button:has-text("关联 GitHub")')
                await page.wait_for_selector('#pgsSigning:has-text("已关联 @TestUser")')
                self.assertEqual(len(approvals),1)
                self.assertFalse(self.b.run.writes or errors, errors)
            await browser.close()

    @unittest.skipUnless(sys.platform == "linux", "Linux program broker")
    async def test_guided_local_approval_and_missing_sdk(self):
        from boardduet.core import atomic_json
        self.b.cfg.update(adb="ADB1", rockusb="123")
        self.b.run = FakeTools()
        project_fixture(self.home, sdk="SDK_MISSING")
        errors = []
        async with async_playwright() as pw:
            engine = getattr(pw, os.getenv("RK_BROWSER", "chromium"))
            browser = await engine.launch(executable_path=os.getenv("RK_BROWSER_PATH"))
            page = await browser.new_page(viewport={"width": 320, "height": 568})
            page.set_default_timeout(10000)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            with listener(self.b) as service, patch("boardduet.program_bridge.program_uid", return_value=20001), \
                    patch("boardduet.program_bridge.peer_uid", return_value=20001):
                atomic_json(self.b.state/"local.json", dict(port=service.server_port, token=service.secret))
                await self.open_workstation(page, service)
                await page.locator("#stepAction").filter(has_text="连接编译机").click()
                await page.click("#flowLocal")
                await page.fill("#flowUser", "builder")
                await page.click("#guideNext")
                await page.wait_for_selector('#grantDuration:visible:has-text("永久")')
                self.assertEqual(self.b.programs.summary()[0]["status"], "pending")
                self.assertIn("完全接管", await page.inner_text("#grantAllow"))
                await page.click("#grantDeny")
                await page.wait_for_selector('#flowReply:has-text("已拒绝")')
                await page.wait_for_selector("#flowScope")
                self.assertFalse(self.b.programs.summary())
                await page.select_option("#flowScope", "ask")
                await page.click("#guideNext")
                await page.click("#grantAllow")
                await page.evaluate("""() => Object.defineProperty(navigator, 'clipboard',
                    {value: {writeText: async value => {globalThis.copied = value;}}})""")
                await page.locator("#guideNext").filter(has_text="复制接入说明").click()
                await page.wait_for_function("!!globalThis.copied")
                grant, = self.b.programs.summary()
                self.assertIn(grant["handle"], await page.evaluate("globalThis.copied"))
                self.assertEqual(grant["scope"], "ask")
                await self.start_project(self.home, grant)
                await page.locator("#guideNext").filter(has_text="检查并继续").click()
                await page.wait_for_selector('#flowResult:has-text("未找到 SDK")')
                self.assertNotIn("连接完成", await page.inner_text("#guideHeading"))
                self.assertEqual(await page.locator("#journey .done").count(), 3)
                await page.click("#guideNext")
                await page.wait_for_selector("#pgsDialog[open]")
                await page.locator("#pgsCopy").filter(has_text="复制检查说明").click()
                await page.wait_for_function("() => globalThis.copied.includes('核对当前 EScreen 连接')")
                checked = await page.evaluate("globalThis.copied")
                for forbidden in ("web serve", "GOAL.md", "deploy", "preview ready"):
                    self.assertNotIn(forbidden, checked)
                await page.keyboard.press("Escape")
                await page.click('[data-goal="authorization"]')
                await page.wait_for_function("() => globalThis.copied.includes('BoardDuet 授权入口')")
                entry = await page.evaluate("globalThis.copied")
                self.assertIn(grant["handle"],entry)
                self.assertIn("rkctl-remote",entry)
                self.assertNotIn("web serve",entry)
                await page.click('[data-goal="failure"]')
                await page.select_option("#handoffGoal","authorization")
                self.assertEqual(await page.input_value("#handoffText"),entry)
                await page.evaluate("""() => {
                    const grant=state.programs[0];
                    grant.expires=1;
                    diagnostics.refreshAuthorization();
                }""")
                self.assertTrue(await page.is_disabled("#copyHandoff"))
                self.assertEqual(await page.input_value("#handoffText"),"")
                await page.keyboard.press("Escape")
                await page.click("#remote")
                await page.wait_for_selector("#stations #stationForm #serverHost")
                self.assertFalse(self.b.run.writes or errors, errors)
            await browser.close()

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
                await self.open_workstation(page, service, professional=True)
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
                await page.click("#grantAllow")
                await rows.get_by_text("接入已有工程", exact=True).click()
                await page.wait_for_selector("#directProject")
                await page.evaluate("""() => Object.defineProperty(navigator, 'clipboard',
                    {value: {writeText: async value => {globalThis.copied = value;}}})""")
                await page.click("#pgsCopy")
                copied = await page.evaluate("globalThis.copied")
                self.assertIn("run.py device status", copied)
                self.assertNotIn(service.secret, copied)
                self.assertNotIn("web serve", copied)
                self.assertNotIn("build APP", copied)
                self.assertNotIn("deploy", copied)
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
                self.assertEqual(await page.locator("#screenPanel, #screenAccess").count(),0)
                await page.reload()
                await page.evaluate("""() => Object.defineProperty(navigator, 'clipboard',
                    {value: {writeText: async value => {globalThis.copied = value;}}})""")
                await page.click("#remote")
                await page.click("#pgsStation")
                await page.wait_for_selector('#pgsDevice:has-text("ADB 在线")')
                await page.evaluate("() => {compilerPanel.setup().last.time-=31000;compilerPanel.render()}")
                self.assertIn("ADB 在线",await page.inner_text("#pgsDevice"))
                await page.evaluate("""() => {
                    const previous=devices;
                    devices={adb:[]};compilerPanel.render();
                    if(compilerPanel.setup().verified||$("pgsDevice").textContent!=="离线")throw Error("stale USB state");
                    devices=previous;compilerPanel.render();
                }""")
                await page.wait_for_selector('#pgsDevice:has-text("ADB 在线")')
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
                await rows.get_by_text("复制检查说明", exact=True).click()
                new_entry = await page.evaluate("globalThis.copied")
                self.assertIn("run.py device status", new_entry)
                self.assertNotEqual(copied, new_entry)
                await rows.get_by_text("撤销授权", exact=True).click()
                await rows.get_by_text("暂无程序申请", exact=False).wait_for()
                self.assertFalse(self.b.programs.offline() or errors, errors)
                # The same read-only channel lists the project apps on each page load.
                self.assertEqual([op for op in self.ops if op != "simulate"], ["direct", "direct"])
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
            await page.wait_for_selector("#guideUsage")
            self.assertFalse(await page.is_visible("#loaderDialog"))
            await page.click("#guideClose")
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
                await remote.click("#loginSubmit")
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
