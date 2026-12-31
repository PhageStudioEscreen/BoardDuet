"""The login grant stays in the workstation and is never a general GitHub proxy."""
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

from boardduet import dev_releases, dev_sources, github_api, updates
from boardduet.backend import Backend
from boardduet.core import Fault
from boardduet.github_login import Identity
from boardduet.web_auth import WebAuth
from tests.fixtures import listener
from tests.test_dev_releases import feeds
from tests.test_workstation import request

URL=dev_releases.API+"sdk/releases?per_page=50&page=1"
SECRET="fixture-only-access"
OWNER=dict(id=42,login="TestUser")


def reply(data,etag=None):
    stream=io.BytesIO(json.dumps(data).encode())
    stream.status=200
    stream.headers={"ETag":etag}
    return stream


def limit_error():
    return HTTPError(URL,403,"private response",{"X-RateLimit-Remaining":"0",
                     "X-RateLimit-Reset":str(int(time.time())+600)},io.BytesIO(b"hidden"))


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.origin="http://127.0.0.1:1234"
        self.auth=WebAuth(self.home)
        self.open=self.enterContext(patch("boardduet.github_api.build_opener")).return_value.open

    def sign_in(self,ttl=3600,lan=False):
        with patch.object(self.auth.github,"poll",return_value=Identity(OWNER,SECRET,ttl)):
            return self.auth.github_login(self.origin,dict(github="poll",challenge="fixture"),lan)

    def test_owner_only_memory_and_expiry(self):
        session=self.sign_in()
        device=self.auth.remember(session,self.origin)
        resumed=self.auth.resume(self.origin,*device)
        with self.auth.query_scope(resumed) as scope:
            self.assertTrue(scope.info()["authenticated"])
        self.assertNotIn(SECRET,json.dumps(self.auth.account))
        self.assertNotIn(SECRET,json.dumps(Identity(OWNER,SECRET,3600)))
        self.assertTrue(all(SECRET.encode() not in f.read_bytes() for f in self.home.iterdir() if f.is_file()))
        fresh=WebAuth(self.home)
        restored=fresh.resume(self.origin,*device)
        with fresh.query_scope(restored) as scope:
            self.assertTrue(scope.info()["authenticated"])
        with self.auth.query_scope(self.sign_in(lan=True)) as scope:
            self.assertFalse(scope.info()["authenticated"])
        self.auth.logout(session)
        with self.auth.query_scope(resumed) as scope:
            self.assertFalse(scope.info()["authenticated"])
        current=self.sign_in(ttl=1)
        future=time.time()+2
        with patch("time.time",return_value=future):
            self.auth.expire_queries()
            self.assertNotIn(current,self.auth.query_clients)
            self.assertTrue(self.auth.valid(current))

    def test_exact_origin_and_path_and_no_redirect(self):
        session=self.sign_in()
        self.open.side_effect=lambda *a,**k:reply([])
        with self.auth.query_scope(session):
            dev_sources.fetch(URL)
            self.assertFalse(updates.check_update()["newer"])
            dev_sources.fetch(dev_releases.API+"escreen/git/ref/heads/master")
            for args in self.open.call_args_list:
                req=args.args[0]
                self.assertEqual(req.get_method(),"GET")
                self.assertEqual(req.get_header("Authorization"),"Bearer "+SECRET)
                self.assertNotIn("Authorization",req.headers)
                self.assertNotIn(SECRET,req.full_url)
            self.assertEqual(self.open.call_count,3)
            for unsafe in (dev_sources.CHANNEL,URL.replace("api.github.com","api.github.com.example.invalid"),
                           URL.replace("PhageStudioEscreen","someone"),URL+"&other=1",
                           dev_releases.API+"escreen/git/ref/heads/../../secrets",
                           "https://github.com/PhageStudioEscreen/sdk/releases/download/toolchain-v0.9.0/test"):
                self.assertIsNone(github_api.metadata(unsafe,2048))
                with self.assertRaises(Fault):
                    github_api.CURRENT.get().client.get(unsafe,2048)
            with patch("urllib.request.build_opener") as plain:
                plain.return_value.open.return_value=reply({})
                dev_sources.fetch(dev_sources.CHANNEL)
                self.assertFalse(plain.return_value.open.call_args.args[0].has_header("Authorization"))
        self.assertIsNone(github_api.metadata(URL,2048))
        self.assertIsNone(github_api.NoRedirect().redirect_request(None,None,302,"",{},"https://elsewhere.invalid"))

    def test_etag_and_coalescing_and_install_revalidation(self):
        session=self.sign_in()
        not_modified=HTTPError(URL,304,"Not modified",{},None)
        self.open.side_effect=[reply([123],'"release"'),not_modified]
        with self.auth.query_scope(session):
            first=dev_sources.fetch(URL)
            self.assertEqual(dev_sources.fetch(URL),first)
            self.assertEqual(self.open.call_count,1)
        with self.auth.query_scope(session,revalidate=True):
            self.assertEqual(dev_sources.fetch(URL),first)
            self.assertEqual(self.open.call_args.args[0].get_header("If-none-match"),'"release"')
        self.assertEqual(self.open.call_count,2)

    def test_expired_grant_falls_back_without_signing_out(self):
        session=self.sign_in()
        self.open.side_effect=[HTTPError(URL,401,"never echo",{},None),reply([123])]
        with self.auth.query_scope(session) as query:
            self.assertEqual(dev_sources.fetch(URL),b"[123]")
            self.assertFalse(query.info()["authenticated"])
            self.assertEqual(query.info()["code"],"GITHUB_REAUTHORIZE")
            self.assertFalse(self.open.call_args.args[0].has_header("Authorization"))
        self.assertTrue(self.auth.valid(session))

    def test_rate_limit_cooldown_anonymous_and_account_are_separate(self):
        self.open.side_effect=[limit_error(),HTTPError(URL,429,"private",{"Retry-After":"30"},None)]
        for session,expected in [("","GITHUB_ANON_LIMIT"),(self.sign_in(),"GITHUB_LIMIT")]:
            with self.auth.query_scope(session) as query:
                for url in (URL,updates.LATEST):
                    with self.assertRaises(Fault) as caught:
                        dev_sources.fetch(url)
                    self.assertEqual(caught.exception.code,expected)
                    self.assertNotIn("private",str(caught.exception))
                    self.assertIn("限流",str(caught.exception))
                self.assertEqual(query.info()["code"],expected)
        self.assertEqual(self.open.call_count,2)

    def test_cache_error_is_not_presented_as_a_network_outage(self):
        folder=self.home/"assets"
        with patch.object(dev_releases,"github",side_effect=lambda k:feeds()[k]):
            rows,_=dev_releases.discover(folder)
        self.assertEqual(dev_releases.discover(folder,"auto"),(rows,"cache"))
        self.open.assert_not_called()
        self.open.side_effect=limit_error()
        with self.auth.query_scope(None) as query:
            self.assertEqual(dev_releases.discover(folder,True),(rows,"offline"))
            self.assertEqual(query.info()["code"],"GITHUB_ANON_LIMIT")
            self.assertIn("预计",query.info()["message"])
        self.assertEqual(dev_releases.load(folder),rows)
        with self.auth.query_scope(self.sign_in()) as query:
            self.open.side_effect=HTTPError(URL,403,"not limited",{},None)
            self.assertEqual(dev_releases.discover(folder,True),(rows,"offline"))
            self.assertEqual(query.info()["code"],"SOURCES_ACCESS")

    def test_only_remembered_device_can_restore_and_invalid_data_does_not_block_login(self):
        session=self.sign_in()
        self.assertFalse(self.auth.query_path.exists())
        first=self.auth.remember(session,self.origin)
        other=self.sign_in()
        second=self.auth.remember(other,self.origin)
        saved=self.auth.query_path.read_bytes()
        for secret in [SECRET,session,other,*first,*second]:
            self.assertNotIn(secret.encode(),saved)
        records=json.loads(saved)
        k1,k2=records
        records[k1],records[k2]=records[k2],records[k1]
        self.auth.query_path.write_text(json.dumps(records))
        restored=WebAuth(self.home)
        for device in (first,second):
            token=restored.resume(self.origin,*device)
            self.assertTrue(restored.valid(token))
            with restored.query_scope(token) as query:
                self.assertFalse(query.info()["authenticated"])
        self.assertFalse(restored.query_path.exists())

    def test_failed_secure_storage_does_not_write_plaintext_or_deny_login(self):
        session=self.sign_in()
        with patch("boardduet.query_store.seal",return_value=None):
            device=self.auth.remember(session,self.origin)
        self.assertFalse(self.auth.query_path.exists())
        self.assertTrue(self.auth.valid(session))
        fresh=WebAuth(self.home)
        restored=fresh.resume(self.origin,*device)
        self.assertTrue(fresh.valid(restored))
        with fresh.query_scope(restored) as query:
            self.assertFalse(query.info()["authenticated"])

    def test_login_query_is_removed_on_logout_and_invalidated_by_401(self):
        session=self.sign_in()
        device=self.auth.remember(session,self.origin)
        self.assertTrue(self.auth.query_path.is_file())
        self.open.side_effect=[HTTPError(URL,401,"expired",{},None),reply([])]
        with self.auth.query_scope(session):
            dev_sources.fetch(URL)
        self.auth.expire_queries()
        self.assertFalse(self.auth.query_path.exists())
        self.assertTrue(self.auth.valid(self.auth.resume(self.origin,*device)))
        self.auth.remember(self.sign_in(),self.origin)
        another=self.sign_in()
        self.auth.remember(another,self.origin)
        self.auth.logout(another)
        self.assertEqual(len(self.auth.saved_queries),1)

    def test_bound_first_login_and_live_authenticated_version_check(self):
        b=Backend(self.home)
        self.addCleanup(b.journal.db.close)
        with listener(b) as server:
            port=server.server_port
            with patch.object(server.auth.github,"poll",return_value=Identity(OWNER,SECRET,1000)):
                session=server.auth.github_login(self.origin,dict(github="poll",challenge="test"),False)
            def access(action,**params):
                return request(port,action,session,params=params)
            self.assertFalse(request(port,"ui.development",params=dict(op="releaseList"))["ok"])
            with patch.object(server.auth.github,"poll",return_value=Identity(dict(OWNER,id=43),"wrong-owner",1000)):
                with self.assertRaises(Fault):
                    server.auth.github_login(self.origin,dict(github="poll",challenge="test"),False)
            self.assertTrue(server.auth.valid(session))
            self.open.side_effect=lambda req,**kw:reply(feeds()[req.full_url.split("/")[5]])
            with patch("sys.platform","linux"):
                result=access("ui.development",op="releaseList",scope="app",mode="local",refresh=True)
            self.assertTrue(result["ok"],result)
            self.assertTrue(result["result"]["github"]["authenticated"])
            self.assertNotIn(SECRET,json.dumps(result))
            self.assertEqual(self.open.call_count,3)
            for args in self.open.call_args_list:
                self.assertEqual(args.args[0].get_header("Authorization"),"Bearer "+SECRET)
            self.assertTrue(all(SECRET.encode() not in item.read_bytes() for item in b.state.rglob("*.json")))
