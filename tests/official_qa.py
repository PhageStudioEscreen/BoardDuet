"""Opt-in: HTTPS + real pgs-pkg + BoardDuet, using only private test roots and temporary keys."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

from boardduet.backend import Backend
from boardduet.device_apps import DeviceApps
from tests.fakes import FakeTools
from tests.fixtures import listener, enroll
from tests.test_workstation import request


@unittest.skipUnless(sys.platform == "linux" and os.getenv("ESCREEN_TEST_CLI") and os.getenv("ESCREEN_TEST_ARM_STAGE"),
                     "set ESCREEN_TEST_CLI and ESCREEN_TEST_ARM_STAGE for an isolated ARM stage")
class OfficialApps(unittest.TestCase):
    def test_https_download_then_offline_confirmation(self):
        tools = Path(os.environ["ESCREEN_TEST_CLI"]).resolve(strict=True).parent
        stage = Path(os.environ["ESCREEN_TEST_ARM_STAGE"]).resolve(strict=True)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        device, feed = root/"screen", root/"feed"
        feed.mkdir()
        apps = device/"usr/lib/pgs/apps"
        apps.mkdir(parents=True)
        # No production signing or trust material. Only the two test subprocesses
        # use this ephemeral publisher in place of the fixed official identifier.
        key = root/"temporary.key"
        subprocess.run(["openssl","genpkey","-algorithm","Ed25519","-out",key], check=True)
        build = root/"build/usr/lib/pgs/apps/setting"
        shutil.copytree(stage/"usr/lib/pgs/apps/setting", build)
        info = json.loads((build/"info.json").read_bytes())
        info["version"] = "1.2.3"
        (build/"info.json").write_text(json.dumps(info))
        subprocess.run([sys.executable, "-I", "-B", "-c", f"""
import sys
sys.path.insert(0, {str(tools)!r})
from pathlib import Path
from types import SimpleNamespace
import pgs_pack
key=Path({str(key)!r})
pub=pgs_pack.openssl("pkey","-in",key,"-pubout").decode()
pgs_pack.official=lambda: dict(public_key=pub)
pgs_pack.build(SimpleNamespace(root=Path({str(root/'build')!r}), runtime_root=Path({str(stage)!r}),
    app=['setting'],source='official',key=key,previous=None,repo=None,tag=None,full=False,revision=1),
    Path({str(feed)!r}))
"""], check=True)
        cert, server_key = root/"server.crt",root/"server.key"
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                        "-subj","/CN=localhost","-addext","subjectAltName=DNS:localhost",
                        "-keyout",server_key,"-out",cert],check=True,stderr=subprocess.PIPE)
        class Feed(SimpleHTTPRequestHandler):
            def log_message(self,*args):
                pass
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, server_key)
        web = self.enterContext(ThreadingHTTPServer(("127.0.0.1",0),partial(Feed,directory=str(feed))))
        web.socket = ctx.wrap_socket(web.socket,server_side=True)
        threading.Thread(target=web.serve_forever,daemon=True).start()
        self.addCleanup(web.shutdown)
        url = f"https://localhost:{web.server_port}/index.json"
        adb = root/"adb"
        adb.write_text(f"""#!/usr/bin/python3 -I
import sys,os,runpy
assert sys.argv[1:]==['-s','ADB1','shell','-T','-e','none','exec /usr/bin/pgs-pkg deploy']
sys.dont_write_bytecode=True
sys.path.insert(0,{str(tools)!r})
os.environ.update(SSL_CERT_FILE={str(cert)!r},NO_PROXY='localhost',no_proxy='localhost')
import pgs_pkg.client as client
client.official=lambda: dict(id='official',url={url!r},enabled=True,priority=200,apps=[],
                             public_key={(feed/'official.pub').read_text()!r})
sys.argv=['pgs-pkg','--root',{str(device)!r},'deploy']
runpy.run_path({str(tools/'pgs-pkg')!r},run_name='__main__')
""")
        adb.chmod(0o700)
        board = Backend(root/"user", FakeTools())
        self.addCleanup(board.journal.db.close)
        self.addCleanup(board.programs.clear)
        target = dict(board="desk",adb="ADB1")
        board.cfg.update(target)
        board.tools["adb"] = adb
        service = self.enterContext(listener(board))
        service.device_apps = DeviceApps(board)
        token = enroll(service)
        def call(op, **args):
            reply = request(service.server_port, "ui.device."+op, token, params=dict(target,**args))
            self.assertTrue(reply["ok"],reply.get("code"))
            return reply["result"]
        catalog = call("official")
        item, = catalog["items"]
        review = call("official.review",publisher=catalog["publisher"],
                      **{k:item[k] for k in ("app","version","sha256")})
        self.assertEqual(review["version"],"1.2.3")
        self.assertTrue(review["install_runtime"])
        self.assertFalse((apps/"setting").exists())
        web.shutdown()
        web.server_close()
        params = dict(request_id=review["request_id"],accept=review["risks"])
        call("official.install",**params)
        worker = board.programs.worker
        if worker:
            worker.join(5)
        self.assertEqual(call("official.install",**params)["verified"],"installed")
        self.assertEqual(call("apps")["items"][0]["version"],"1.2.3")
        self.assertFalse(board.programs.grants)
