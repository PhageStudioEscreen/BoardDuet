"""Isolated app publishing: no GitHub network, production identities or hardware."""
import io
import json
from pathlib import Path
import tarfile
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from boardduet import identity_files, publisher, publish_host
from boardduet.core import Fault
from boardduet.developer_identity import fingerprint

REPO="TestUser/escreen-clock"
BASE=dict(repo=REPO,repository_id=None,latest_id=None,previous="")


def receipt(key):
    names=["index.json","SHA256SUMS","app-"+"c"*24+".pub","clock-1.2.3-rk3506-linux-armhf.pgsapp",
           "libpgs_core_"+"d"*16+".so.0.1.1-rk3506-linux-armhf.pgslib"]
    return dict(repo=REPO,tag="v1.2.3",app="clock",version="1.2.3",fingerprint=fingerprint(key),
                source="app-"+"c"*24,files={n:publish_host.sha(n.encode()) for n in names})


class Publication(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.key = Ed25519PrivateKey.generate()
        self.row = receipt(self.key)
        for name in self.row["files"]:
            (self.root/name).write_bytes(name.encode())
        profile = dict(checkout=dict(root=str(self.root),device=self.root.stat().st_dev,inode=self.root.stat().st_ino))
        self.service = SimpleNamespace(developer_identity=SimpleNamespace(signing_key=lambda:self.key),
            auth=SimpleNamespace(account=dict(id=42,login="TestUser")),
            development=SimpleNamespace(build=threading.Lock(),resolve=lambda i,c:(None,profile)))
        self.pub=publisher.Publisher(self.service)
        self.base=dict(board="desk",id="project",connection="",confirm=True)
        self.params=dict(self.base,op="prepare",online=True,app="clock",version="1.2.3")

    def test_prepare_not_publish_and_single_use(self):
        with patch("boardduet.publisher.execute",return_value=dict(
                base=BASE,receipt=self.row,folder=str(self.root))) as host:
            for bad in [dict(confirm=False),dict(key="/tmp"),dict(repo="evil/other"),dict(app="menu"),
                        dict(version="1.0.0-dev"),dict(version="current")]:
                with self.assertRaises(Fault):
                    self.pub.request(dict(self.params,**bad),"owner","tab")
            host.assert_not_called()
            result=self.pub.request(self.params,"owner","tab")
            self.assertEqual(host.call_args.args[2]["operation"],"prepare")
            self.assertTrue(result["create"])
            confirm=dict(self.base,op="publish",ticket=result["ticket"])
            for who,tab in [("owner","other"),("guest","tab")]:
                with self.assertRaises(Fault):
                    self.pub.request(confirm,who,tab)
            host.return_value=dict(repo=REPO,tag="v1.2.3")
            self.assertEqual(self.pub.request(confirm,"owner","tab"),host.return_value)
            with self.assertRaises(Fault):
                self.pub.request(confirm,"owner","tab")
            self.assertEqual(host.call_count,2)

    def test_stale_or_tampered_artifacts_stop_before_writing(self):
        data=dict(self.params,receipt=self.row,base=BASE)
        with patch.object(publish_host,"inspect",return_value=(dict(BASE,previous="changed"),None)), \
             patch.object(publish_host,"api") as api:
            with self.assertRaisesRegex(publish_host.Stop,"PUBLISH_STALE"):
                publish_host.submit(data,self.root)
            (self.root/"index.json").write_bytes(b"changed")
            with self.assertRaisesRegex(publish_host.Stop,"ARTIFACT_CHANGED"):
                publish_host.submit(data,self.root)
            api.assert_not_called()

    def test_draft_requires_readback_before_publish(self):
        data=dict(self.params,receipt=self.row,base=BASE,account=42)
        names=sorted(self.row["files"])
        draft=dict(id=12,draft=True,tag_name="v1.2.3",
                   assets=[dict(id=i,name=n,size=len(n)) for i,n in enumerate(names)])
        writes=[]
        def api(path,method="GET",body=None,**kw):
            if method=="POST":
                self.assertTrue(body["auto_init"] and not body["private"])
                return dict(full_name=REPO,private=False,owner=dict(id=42))
            if method=="PATCH":
                writes.append(body)
                return dict(draft=False)
            if path.endswith("latest"):
                return dict(id=12) if writes else None
            return [draft]
        with patch.object(publish_host,"inspect",return_value=(BASE,None)), \
             patch.object(publish_host,"api",side_effect=api),patch.object(publish_host,"gh") as gh:
            gh.return_value=b"damaged"
            with self.assertRaisesRegex(publish_host.Stop,"PUBLISH_UNKNOWN"):
                publish_host.submit(data,self.root)
            self.assertFalse(writes)
            gh.side_effect=lambda *args,**kw: b"" if args[0]=="release" else names[int(args[-1].split("/")[-1])].encode()
            result=publish_host.submit(data,self.root)
            self.assertEqual(result,dict(repo=REPO,tag="v1.2.3"))
            self.assertEqual(writes,[dict(draft=False,make_latest="true")])

    def test_account_and_repo_collision(self):
        data=dict(app="clock",account=42,version="1.2.3")
        with patch.object(publish_host,"api",return_value=dict(login="Other",id=88)):
            with self.assertRaisesRegex(publish_host.Stop,"WRONG_ACCOUNT"):
                publish_host.inspect(data)
        with patch.object(publish_host,"api",side_effect=[
                dict(login="TestUser",id=42),dict(full_name=REPO,owner=dict(id=42),private=True)]):
            with self.assertRaisesRegex(publish_host.Stop,"REPO_CONFLICT"):
                publish_host.inspect(data)

    def test_publish_signer_gets_only_selected_files_and_previous_index(self):
        files={name:b"bytes" for name in identity_files.FILES}
        files.update({identity_files.PUBLISH_TOOL:b"helper","previous.json":b"{}","extra":b"other"})
        with tarfile.open(fileobj=io.BytesIO(identity_files.payload(files,self.key))) as archive:
            self.assertEqual(archive.extractfile("pgs/tools/pgs_publish.py").read(),b"helper")
            self.assertEqual(archive.extractfile("pgs/previous.json").read(),b"{}")
            self.assertNotIn("pgs/extra",archive.getnames())
        with self.assertRaises(Fault):
            publisher.check_receipt(dict(self.row,files={**self.row["files"],"secret.key":"a"*64}),
                                    "clock","1.2.3",REPO)
