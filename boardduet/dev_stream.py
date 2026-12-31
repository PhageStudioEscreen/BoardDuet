"""Bounded line protocol for setup workers. Never relay command output to the UI."""
import asyncio
import json
import subprocess
import threading

from boardduet.core import require

LIMIT = 65536
GIT_PHASES = ("gitConnect", "gitReceive", "gitResolve", "gitCheckout")
SDK_PHASES = ("download", "verify", "import", "testSdk")
INVALID = "开发电脑的进度数据异常，请重新核对安装状态。"


class Reader:
    def __init__(self, report):
        self.report = report
        self.result = None

    def feed(self, line):
        require(len(line) <= LIMIT and self.result is None, "BAD_REPLY", INVALID)
        row = json.loads(line)
        require(isinstance(row,dict), "BAD_REPLY", INVALID)
        if "transfer" not in row:
            self.result = line
            return
        values = row["transfer"]
        require(isinstance(values,list) and (len(values)==5 or len(values)==6 and values[0]=="gitReceive"),
                "BAD_REPLY", INVALID)
        phase, done, total, source, rate, *received = values
        require((phase in GIT_PHASES and source in ("escreen","lvgl","cherryrb") or
                 phase in SDK_PHASES and source=="") and
                all(type(n) is int and 0<=n<2**50 for n in (done,total,rate,*received)) and done<=total,
                "BAD_REPLY", INVALID)
        self.report(*values)

    def finish(self, code):
        require(code==0 and self.result is not None, "HOST_FAILED", "开发电脑连接中断，请重新检查。")
        return self.result


def local(cmd, data, timeout, report):
    reader = Reader(report)
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as proc:
        timer = threading.Timer(timeout,proc.kill)
        timer.daemon = True
        timer.start()
        try:
            with proc.stdin:
                proc.stdin.write(data)
            while line := proc.stdout.readline(LIMIT+1):
                reader.feed(line)
            return subprocess.CompletedProcess(cmd,proc.wait(),stdout=reader.finish(proc.returncode))
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()


async def remote(conn, command, data, timeout, report):
    import asyncssh
    async def read():
        reader = Reader(report)
        async with conn.create_process(command,input=data,stderr=asyncssh.DEVNULL) as proc:
            while line := await proc.stdout.readline():
                reader.feed(line)
            await proc.wait_closed()
            return reader.finish(proc.exit_status)
    return await asyncio.wait_for(read(),timeout)


def import_archive(cmd, source, timeout, report):
    """Measure bytes actually handed to the extractor, not elapsed time."""
    source.seek(0, 2)
    total = source.tell()
    source.seek(0)
    report("import",0,total)
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as proc:
        timer=threading.Timer(timeout,proc.kill)
        timer.daemon=True
        timer.start()
        try:
            with proc.stdin:
                while block := source.read(256*1024):
                    proc.stdin.write(block)
                    report("import",source.tell(),total)
            report("testSdk")
            return subprocess.CompletedProcess(cmd,proc.wait())
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
