"""Owner-only development identity. Private keys and backup paths never cross the UI API."""
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from boardduet import registration, signing
from boardduet.core import Fault, atomic_json, require
from boardduet.program_memory import identity
from boardduet.web_auth import read_private

FORMAT = "boardduet.developer.v1"
# SHA-256 of the firmware's DER SubjectPublicKeyInfo, not a key supplied by a project.
OFFICIAL = "5acd7c72b9b987a25a7895f5edb893da4f6d386cea87a09a3f0a8282ef05cfa2"


def fingerprint(key):
    public = key.public_key().public_bytes(serialization.Encoding.DER,
                                           serialization.PublicFormat.SubjectPublicKeyInfo)
    value = hashlib.sha256(public).hexdigest()
    require(value != OFFICIAL, "OFFICIAL_KEY", "不能使用官方发布密钥作为开发签名。")
    return value


def private_bytes(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def parse_key(raw):
    try:
        key = serialization.load_pem_private_key(raw, password=None)
        if isinstance(key, Ed25519PrivateKey) and raw.strip() == private_bytes(key).strip():
            fingerprint(key)
            return key
    except (TypeError, ValueError, UnsupportedAlgorithm):
        pass
    raise Fault("BAD_KEY", "不是有效的 Ed25519 开发密钥，未修改原文件。")


def write_new(path, data):
    # Exclusive creation, including backups: never truncate a file selected by mistake.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os,"O_BINARY",0), 0o600)
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        path.unlink(missing_ok=True)
        raise


def choose_backup(save):
    """The OS user selects the file; do not accept arbitrary paths from the browser."""
    if sys.platform == "win32":
        dialog = "SaveFileDialog" if save else "OpenFileDialog"
        script = """
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms
$d=New-Object System.Windows.Forms.%s
$d.Filter='BoardDuet (*.bdidentity)|*.bdidentity'
$d.DefaultExt='bdidentity'
$d.FileName='%s'
if ($d.ShowDialog() -eq 'OK') { [Console]::Write($d.FileName) }
""" % (dialog, "BoardDuet.bdidentity" if save else "")
        exe = Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
        args = [str(exe),"-NoProfile","-STA","-NonInteractive","-Command",script]
    elif shutil.which("zenity"):
        args = ["zenity","--file-selection","--file-filter=*.bdidentity"]
        if save:
            args.extend(["--save","--filename=BoardDuet.bdidentity"])
    elif shutil.which("kdialog"):
        args = ["kdialog","--getsavefilename" if save else "--getopenfilename",str(Path.home()),"*.bdidentity"]
    else:
        raise Fault("PICKER_MISSING","未找到系统文件选择器。请在本机桌面安装 zenity 或 kdialog。")
    proc = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=180,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    value = proc.stdout.decode("utf8").rstrip("\r\n")
    if not value and proc.returncode in (0,1):
        return None
    path = Path(value)
    require(not proc.returncode and path.is_absolute() and not path.drive.startswith("\\\\")
            and not path.is_symlink(), "BAD_BACKUP", "请选择本机上的普通备份文件。")
    return path


class DeveloperIdentity:
    def __init__(self, server):
        self.server = server
        self.folder = (Path.home()/".config/escreen/development" if sys.platform=="linux" else
                       server.backend.state/"development-identity")
        self.key_path = self.folder/"developer-v1.key"
        self.owner_path = self.folder/"boardduet-owner.json"
        self.lock = threading.RLock()
        self.dialog = threading.Lock()
        self.reviews = {}

    def account(self):
        user = self.server.auth.account
        require(user and sys.platform in ("win32","linux"), "DENIED", "请在已登录的本机开发电脑管理签名。")
        return user

    def compiler_link(self, verified, requested=None):
        """Associate only the proven public fingerprint; never fetch a compiler's key."""
        user = self.server.auth.account
        digest = verified.get("fingerprint")
        require(user and isinstance(digest,str) and signing.DIGEST.fullmatch(digest),
                "BAD_PROOF","无法核对编译账户公钥。")
        with self.lock:
            folder = self.server.backend.state/"development-identity"
            require(not folder.is_symlink(),"BAD_KEY","签名目录不能是软链接。")
            path = folder/("compiler-"+digest+".json")
            expected = dict(id=user["id"],fingerprint=digest)
            saved = read_private(path,2048)
            if requested is not None:
                require(requested==digest and not verified.get("changed") and verified["state"]=="trusted",
                        "KEY_CHANGED","请先核对当前编译公钥和键盘信任。")
                require(not saved or json.loads(saved)==expected,"IDENTITY_OWNER","此编译签名已关联其他账号。")
                if saved is None:
                    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
                    atomic_json(path,expected)
                    return True
            return bool(saved and json.loads(saved)==expected)

    def _read(self):
        user = self.account()
        require(not self.folder.is_symlink(), "BAD_KEY", "签名目录不能是软链接。")
        record = read_private(self.owner_path,2048)
        owner = json.loads(record) if record is not None else None
        if record is not None:
            require(isinstance(owner,dict) and owner.get("id")==user["id"]
                    and signing.DIGEST.fullmatch(str(owner.get("fingerprint",""))),
                    "IDENTITY_OWNER","该签名属于其他账号或关联记录损坏。请核对原 GitHub 账号。")
        raw = read_private(self.key_path,4096)
        key = parse_key(raw) if raw is not None else None
        current = fingerprint(key) if key else ""
        if owner and key:
            require(owner["fingerprint"]==current, "KEY_CHANGED","本机私钥与已关联指纹不符。请先核对原密钥。")
        return key, dict(login=user["login"], github_id=str(user["id"]), fingerprint=current,
                         previous=owner["fingerprint"] if owner else "", linked=bool(owner and key),
                         native=sys.platform=="linux")

    def _bind(self,key):
        atomic_json(self.owner_path,dict(id=self.account()["id"],fingerprint=fingerprint(key)))

    def _create(self):
        self.folder.mkdir(mode=0o700,parents=True,exist_ok=True)
        key = Ed25519PrivateKey.generate()
        write_new(self.key_path,private_bytes(key))
        self._bind(key)
        return key

    def signing_key(self):
        with self.lock:
            key, status = self._read()
            if not key and not status["previous"]:
                key = self._create()
            elif not status["linked"]:
                raise Fault("KEY_MISSING","请先打开「开发者身份」，关联已有签名或恢复原备份。")
            return key

    def _backup(self,key):
        record = dict(format=FORMAT,github_id=str(self.account()["id"]),fingerprint=fingerprint(key),
                      private_key=private_bytes(key).decode("ascii"))
        return json.dumps(record,indent=2).encode()

    def _load(self,path):
        require(path.is_file() and not path.is_symlink() and path.stat().st_size<=8192,
                "BAD_BACKUP","请选择 BoardDuet 开发者身份备份。")
        with path.open("rb") as f:
            data = json.loads(f.read(8193))
        require(isinstance(data,dict) and data.get("format")==FORMAT,"BAD_BACKUP","备份格式不正确。")
        require(data.get("github_id")==str(self.account()["id"]),"IDENTITY_OWNER","备份关联的 GitHub 账号不一致。")
        key = parse_key(data["private_key"].encode("ascii"))
        require(fingerprint(key)==data.get("fingerprint"),"BAD_BACKUP","备份指纹不匹配，未恢复。")
        return key

    def _restore(self,key,old):
        if old and fingerprint(old)==fingerprint(key):
            return
        self.folder.mkdir(mode=0o700,parents=True,exist_ok=True)
        if old:
            # Require an explicit review before rotation; retain a recoverable backup.
            write_new(self.folder/("previous-"+secrets.token_hex(8)+".bdidentity"),self._backup(old))
        with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
            staged = Path(tmp)/"developer-v1.key"
            write_new(staged,private_bytes(key))
            if old:
                require(read_private(self.key_path,4096)==private_bytes(old),"KEY_CHANGED","原签名已变化，请重新核对。")
                os.replace(staged,self.key_path)
            else:
                write_new(self.key_path,private_bytes(key))
            try:
                self._bind(key)
            except OSError:
                if old:
                    write_new(staged,private_bytes(old))
                    os.replace(staged,self.key_path)
                else:
                    self.key_path.unlink()
                raise

    def _device(self,p,key,review):
        board = self.server.backend
        with board.exclusive(p.get("board")):
            require(p.get("board")==board.cfg["board"] and p.get("adb") and p["adb"]==board.cfg["adb"],
                    "TARGET_CHANGED","请先连接并绑定当前键盘的 ADB，再核对公钥。")
            binding = board.programs.binding()
            request = signing.local_proof(key)
            if review:
                require(binding==review["binding"],"TARGET_CHANGED","键盘绑定已变化，请重新核对。")
                state = review["state"]
                # This button never grants updates to another publisher's apps.
                request["confirm"] = dict(fingerprint=fingerprint(key),revision=state["revision"],apps=[],system=[])
            result = signing._exchange(board,p["board"],request)
            if review:
                require(result["state"]=="trusted",
                        "BAD_REPLY","未能确认键盘信任，请重新核对。")
                board.journal.add("system","本机开发签名已确认 · "+fingerprint(key)[:12])
            return result,binding

    def request(self,p,token,session):
        try:
            return self._request(p,token,session)
        except FileExistsError as exc:
            raise Fault("EXISTS","文件已存在，未覆盖。请另选文件名或重新核对。") from exc
        except (OSError,ValueError,KeyError,AttributeError,TypeError,subprocess.SubprocessError) as exc:
            raise Fault("IDENTITY_FAILED","无法读取或保存开发者身份，请检查文件、权限和备份格式。") from exc

    def _request(self,p,token,session):
        op = p["op"]
        if op in ("compilerInfo","compilerApply"):
            auth = self.server.auth
            user = auth.account
            require(user and auth.valid(token) and not self.server.reset_requested and isinstance(session,str)
                    and set(p)<={"op","board","id","connection","fingerprint","confirm"},
                    "DENIED","请在本机重新登录并连接原开发机。")
            # Never hold the local key lock across SSH. The association, if
            # present, must belong to this account; do not grant device trust.
            data = registration.remote(self.server.development,p,user,OFFICIAL)
            with self.lock:
                require(auth.valid(token) and auth.account==user and not self.server.reset_requested,
                        "UNAUTHORIZED","请重新登录。")
                digest = data["fingerprint"]
                folder = self.server.backend.state/"development-identity"
                require(not folder.is_symlink(),"BAD_KEY","签名目录不能是软链接。")
                saved = read_private(folder/("compiler-"+digest+".json"),2048)
                require(not saved or json.loads(saved)==dict(id=user["id"],fingerprint=digest),
                        "IDENTITY_OWNER","此编译签名已关联其他账号。")
                return data
        require(set(p)<={"op","board","adb","fingerprint","confirm","review"} and isinstance(session,str),
                "BAD_INPUT","请在本机开发者身份页面操作。")
        user = self.account()
        caller = identity(token,session,user["id"])
        if op in ("backup","preview"):
            require(p.get("confirm") is True,"CONFIRM_REQUIRED","请确认在本机选择备份文件。")
            require(self.dialog.acquire(False),"BUSY","请先完成已打开的文件选择。")
            try:
                path = choose_backup(op=="backup")
            finally:
                self.dialog.release()
            if not path:
                return dict(cancelled=True)
        with self.lock:
            require(self.server.auth.valid(token) and self.account()["id"]==user["id"]
                    and not self.server.reset_requested,"UNAUTHORIZED","请重新登录。")
            key,status = self._read()
            if op=="status":
                return status
            if op=="application":
                require(status["linked"] and p.get("confirm") is True,
                        "CONFIRM_REQUIRED","请先关联签名并确认生成公开申请。")
                require(p.get("fingerprint")==status["fingerprint"],"KEY_CHANGED","签名已变化，请重新核对。")
                return registration.local(user,key)
            now = time.monotonic()
            self.reviews = {k:v for k,v in self.reviews.items() if v["until"]>now}
            old = self.reviews.pop(caller,None)
            require(p.get("fingerprint")==status["fingerprint"],"KEY_CHANGED","本机签名已变化，请重新核对。")
            if op in ("create","link","restore","trust"):
                require(p.get("confirm") is True,"CONFIRM_REQUIRED","请先确认此次操作。")
            if op in ("create","link","restore"):
                require(not self.server.development.build.locked(),"BUSY","请等待签名打包结束。")
            if op=="create":
                require(not key and not status["previous"],"KEY_CHANGED","已有签名，请先核对或恢复。")
                self._create()
            elif op=="link":
                require(key and not status["linked"],"KEY_CHANGED","请重新核对待关联的本机签名。")
                self._bind(key)
            elif op=="preview":
                require(not key or status["linked"],"KEY_CHANGED","请先确认已有本机签名的归属。")
                restored = self._load(path)
                digest = fingerprint(restored)
                require(key or not status["previous"] or status["previous"]==digest,"KEY_CHANGED","请恢复原指纹对应的备份。")
                return self._review(caller,"restore",status,path=path,digest=digest)
            elif op=="restore":
                self._consume(old,p,status)
                restored = self._load(old["path"])
                require(fingerprint(restored)==old["digest"],"KEY_CHANGED","选择的备份已变化，请重新选择。")
                self._restore(restored,key)
            else:
                require(status["linked"],"KEY_MISSING","请先创建、关联或恢复开发者身份。")
                if op=="backup":
                    write_new(path,self._backup(key))
                    return dict(saved=True)
                require(op in ("check","trust"),"BAD_INPUT","请选择开发者身份操作。")
                if op=="trust":
                    self._consume(old,p,status)
                result,binding = self._device(p,key,old if op=="trust" else None)
                if result["state"] in ("missing","limited"):
                    result.update(self._review(caller,"trust",status,binding=binding,state=dict(result)))
                return result
            return self._read()[1]

    def _review(self,caller,op,status,**info):
        require(len(self.reviews)<32,"BUSY","待确认的操作过多，请稍后重新核对。")
        nonce = secrets.token_hex(16)
        self.reviews[caller] = dict(info,op=op,nonce=nonce,status=status,until=time.monotonic()+300)
        return dict(review=nonce,**({"digest":info["digest"]} if op=="restore" else {}))

    @staticmethod
    def _consume(review,p,status):
        require(review and review["nonce"]==p.get("review") and review["op"]==p["op"]
                and review["status"]==status,"STALE_REQUEST","本次确认已失效，请重新核对。")
