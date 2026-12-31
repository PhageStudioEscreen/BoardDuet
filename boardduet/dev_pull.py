"""Read the local Docker Engine's JSON progress stream over its existing CLI transport."""
import http.client
import json
import re
import subprocess
import threading
from urllib.parse import urlencode

from boardduet.core import Fault, require


class Pipe:
    def __init__(self, stream):
        self.stream=stream

    def makefile(self, *_):
        return self.stream


class Layers:
    def __init__(self, report, sizes):
        self.report=report
        self.sizes=dict(sizes)
        self.received={}
        self.expected=set(sizes)
        self.extracted=set()
        self.extracting=None

    def update(self, event):
        label=event.get("status","").lower()
        key=event.get("id","").removeprefix("sha256:")[:12]
        if not key:
            return
        progress=event.get("progressDetail") or {}
        if label=="pulling fs layer":
            self.expected.add(key)
        if label=="downloading" and progress.get("total",0)>0:
            self.expected.add(key)
            self.sizes[key]=int(progress["total"])
            self.received[key]=min(self.sizes[key],max(self.received.get(key,0),int(progress.get("current",0))))
        elif label=="already exists":
            # Cached layers cost no network bytes; don't count them in the rate.
            self.expected.discard(key)
            self.sizes.pop(key,None)
            self.received.pop(key,None)
        elif label in ("download complete","pull complete","extracting"):
            if label=="pull complete":
                self.extracted.add(key)
            if key in self.sizes:
                self.received[key]=self.sizes[key]
            else:
                self.expected.discard(key)
        else:
            return
        total=sum(self.sizes.values()) if self.expected.issubset(self.sizes) else 0
        current=sum(self.received.values())
        if total and current>=total:
            if label=="extracting" and progress.get("total",0)>0:
                if key!=self.extracting:
                    self.report("extract",0,int(progress["total"]))
                    self.extracting=key
                self.report("extract",int(progress.get("current",0)),int(progress["total"]))
            elif label!="extracting" or self.extracting is None:
                self.report("extractLayers",len(self.extracted & self.expected),len(self.expected))
        else:
            self.report("pull",current,total)


def pull(container,ref,report):
    # The daemon, not the web UI, resolves and downloads the public image.
    require(re.fullmatch(r"ghcr\.io/[a-z0-9._-]+/[a-z0-9._-]+(?::[0-9.]+)?@sha256:[0-9a-f]{64}",ref),
            "IMAGE_ID","镜像地址或摘要无效。")
    name,digest=ref.split("@")
    query=urlencode(dict(fromImage=name.split(":")[0],tag=digest,platform="linux/amd64"))
    layers=Layers(report,getattr(container,"layer_sizes",{}))
    reply=container.execute(["version","--format","{{.Server.APIVersion}}"],check=False)
    version=(reply.stdout or b"").decode().strip()
    if not re.fullmatch(r"1\.\d+",version):
        return container.execute(["pull","--platform=linux/amd64",ref],timeout=2400,check=False)
    cmd=[*container.cmd,"system","dial-stdio"]
    request=f"POST /v{version}/images/create?{query} HTTP/1.1\r\nHost: docker\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    try:
        with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as proc:
            timer=threading.Timer(2400,proc.kill)
            timer.daemon=True
            timer.start()
            try:
                proc.stdin.write(request.encode("ascii"))
                proc.stdin.flush()
                response=http.client.HTTPResponse(Pipe(proc.stdout))
                response.begin()
                if response.status!=200:
                    return subprocess.CompletedProcess(cmd,1,stderr=response.read(8192))
                finished=False
                while line:=response.readline(1024*1024):
                    event=json.loads(line)
                    if event.get("error") or event.get("errorDetail"):
                        return subprocess.CompletedProcess(cmd,1,stderr=line)
                    layers.update(event)
                    finished=True
                require(finished,"IMAGE_PULL","没有收到镜像下载结果，请核对 Docker 后重试。")
                return subprocess.CompletedProcess(cmd,0)
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
    except (OSError,ValueError,TypeError,http.client.HTTPException) as exc:
        raise Fault("IMAGE_PULL","下载中断，请核对 Docker Desktop 和网络后重试。") from exc
