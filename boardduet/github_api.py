"""Session-scoped GETs for public metadata only. Never pass credentials to installers."""
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from http.client import HTTPException
import re
import threading
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from boardduet.core import Fault, https_context, require


# Exact HTTPS origin and fixed owner/repository paths, not a URL prefix check.
ALLOWED = re.compile(
    r"https://api\.github\.com/repos/PhageStudioEscreen/(?:"
    r"(?:sdk|docker|escreen)/releases\?per_page=50&page=(?:[1-9]|10)|"
    r"escreen/git/ref/heads/[a-zA-Z0-9][a-zA-Z0-9_./-]{0,119}|"
    r"BoardDuet/releases\?per_page=100)"
)
CURRENT = ContextVar("boardduet_github_metadata",default=None)
INVALID = "GitHub 返回的版本信息无效。"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def number(value):
    return int(value) if value and re.fullmatch("[0-9]{1,12}",value) else 0


def limited(until,authenticated):
    mode = "账号" if authenticated else "匿名"
    when = time.strftime("%H:%M:%S",time.localtime(until))
    return Fault("GITHUB_LIMIT" if authenticated else "GITHUB_ANON_LIMIT",
                 f"GitHub {mode}查询已限流，预计 {when} 后可重试。")


class Client:
    """One in-memory credential, cache and cooldown per login (or anonymous service)."""
    def __init__(self,access=None,expires=None):
        self._access=access
        self.expires=expires
        self.rejected=False
        self.lock=threading.Lock()
        self.cache=OrderedDict()
        self.retry_at=0

    def authenticated(self):
        return bool(self._access and (self.expires is None or time.time()<self.expires))

    def seal(self,*binding):
        from boardduet import query_store
        if self.authenticated():
            return query_store.seal([self._access,self.expires],*binding)

    @classmethod
    def restore(cls,record,*binding):
        from boardduet import query_store
        data=query_store.open_grant(record,*binding)
        if isinstance(data,list) and len(data)==2:
            token,expiry=data
            if (isinstance(token,str) and token and token.isascii() and token.isprintable() and len(token)<=4096
                    and (expiry is None or type(expiry) in (float,int) and expiry>time.time())):
                return cls(token,expiry)

    def invalidate(self):
        # Do not block logout or session expiry on a pending network request.
        self._access=None

    def get(self,url,limit,revalidate=False):
        require(ALLOWED.fullmatch(url) and ".." not in url,"BAD_SOURCES",INVALID)
        with self.lock:
            if self.rejected or self._access and not self.authenticated():
                raise Fault("GITHUB_REAUTHORIZE","GitHub 查询授权已过期。")
            saved=self.cache.get(url)
            if saved and not revalidate and time.monotonic()-saved[0]<10:
                require(len(saved[2])<=limit,"BAD_SOURCES",INVALID)
                return saved[2]
            if self.retry_at>time.time():
                raise limited(self.retry_at,self.authenticated())
            req=Request(url,headers={"User-Agent":"BoardDuet","Accept":"application/vnd.github+json",
                                     "Accept-Encoding":"identity"})
            access=self._access
            if access:
                req.add_unredirected_header("Authorization","Bearer "+access)
            if saved and saved[1]:
                req.add_header("If-None-Match",saved[1])
            try:
                opener=build_opener(NoRedirect(),HTTPSHandler(context=https_context()))
                with opener.open(req,timeout=10) as response:
                    require(response.status==200,"BAD_SOURCES",INVALID)
                    data=response.read(limit+1)
                    etag=response.headers.get("ETag")
                    if etag and (len(etag)>256 or not etag.isascii() or not etag.isprintable()):
                        etag=None
            except HTTPError as exc:
                headers=exc.headers or {}
                exc.close()
                if exc.code==304 and saved:
                    _,etag,data=saved
                elif exc.code==401 and access:
                    self.rejected=True
                    self.invalidate()
                    raise Fault("GITHUB_REAUTHORIZE","GitHub 查询授权已失效。") from None
                elif exc.code==429 or (exc.code==403 and (
                        headers.get("X-RateLimit-Remaining")=="0" or headers.get("Retry-After"))):
                    now=time.time()
                    delay=number(headers.get("Retry-After"))
                    reset=number(headers.get("X-RateLimit-Reset")) if headers.get("X-RateLimit-Remaining")=="0" else 0
                    self.retry_at=min(now+86400,max(now+delay,reset))
                    if self.retry_at<=now:
                        self.retry_at=now+60
                    raise limited(self.retry_at,bool(access)) from None
                elif exc.code in (404,410):
                    raise Fault("SOURCES_MISSING","找不到所需的公开版本。") from None
                elif exc.code in (401,403):
                    raise Fault("SOURCES_ACCESS","GitHub 拒绝访问发布信息，请检查账号或访问限制。") from None
                else:
                    raise Fault("GITHUB_HTTP",f"GitHub 版本查询失败（HTTP {exc.code}）。") from None
            except (OSError,HTTPException,ValueError):
                raise Fault("SOURCES_NETWORK","无法连接 GitHub，请检查网络或代理。") from None
            require(0<len(data)<=limit,"BAD_SOURCES",INVALID)
            self.cache[url]=(time.monotonic(),etag,data)
            self.cache.move_to_end(url)
            while len(self.cache)>32 or sum(len(v[2]) for v in self.cache.values())>12*1024*1024:
                self.cache.popitem(last=False)
            return data


class Query:
    def __init__(self,client,public,revalidate):
        self.client=client
        self.public=public
        self.revalidate=revalidate
        self.notice=None

    def info(self):
        result=dict(authenticated=self.client.authenticated())
        if self.notice:
            result.update(code=self.notice.code,message=str(self.notice))
        return result


@contextmanager
def scope(client,public,*,revalidate=False):
    """Only the authenticated local request is scoped; worker payloads contain no token."""
    query=Query(client,public,revalidate)
    previous=CURRENT.set(query)
    try:
        yield query
    finally:
        CURRENT.reset(previous)


def note(exc):
    query=CURRENT.get()
    if query and not query.notice:
        query.notice=exc if isinstance(exc,Fault) else Fault("BAD_SOURCES",INVALID)


def metadata(url,limit):
    query=CURRENT.get()
    if not query or not ALLOWED.fullmatch(url):
        return None
    try:
        try:
            return query.client.get(url,limit,query.revalidate)
        except Fault as exc:
            if exc.code!="GITHUB_REAUTHORIZE":
                raise
            query.client=query.public
            data=query.public.get(url,limit,query.revalidate)
            note(exc)
            return data
    except Fault as exc:
        note(exc)
        raise
