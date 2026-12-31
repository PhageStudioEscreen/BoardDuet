"""Pinned PGS signing tool snapshot. Project code is never run with a signing key."""
import base64
import hashlib
import io
import json
import tarfile

from boardduet.core import require
from boardduet.developer_identity import private_bytes

# PGS CLI 0.8.0. Only these exact regular files
# may enter the signer's tmpfs. Extra project files (including .pyc) are ignored.
FILES = """
tools/escreen
tools/escreen_cli/__init__.py
tools/escreen_cli/appcheck.py
tools/escreen_cli/cli.py
tools/escreen_cli/development.py
tools/escreen_cli/device.py
tools/escreen_cli/project.py
tools/escreen_cli/screenshot.py
tools/escreen_cli/workspace.py
tools/pgs_pack.py
tools/pgs_pkg/cache.py
tools/pgs_pkg/client.py
tools/pgs_pkg/deployment.py
tools/pgs_pkg/developer.py
tools/pgs_pkg/enrollment.py
tools/pgs_pkg/formats.py
tools/pgs_pkg/install.py
tools/pgs_pkg/launch.py
tools/pgs_pkg/local.py
tools/pgs_pkg/official.pub
tools/pgs_pkg/sources.py
""".split()
# Compare whole sets, never per-file alternatives. No project-provided pins.
TOOLSETS = {
    "2d0fcbc": "a7e932fa9303a7eb0cecb644e804366246565c486ecb89acb9f01febf2d496f9",
    "81b98eb": "db67ba278d541b07c1851fe6642d2b959706dca1ae8b89c20e268a304b8026d6",
    "2e69f80": "edf3e439cda586680bee58973884c91fc93d65ff5f32332b40428827581bb837",
}
PUBLISH_TOOL = "tools/pgs_publish.py"
PUBLISH_SHA = "e913f5f15b6a45dfb40c65dbcb4dfb20f4b2c204d79a435d61341b4c0dde3a7d"
READ = """
import base64, json, sys
from pathlib import Path
files={}
for name in json.load(sys.stdin):
    path=Path.cwd()/name
    if path.resolve()!=path or not path.is_file() or path.stat().st_size > 256*1024:
        sys.exit(1)
    with path.open("rb") as f:
        content=f.read(256*1024+1)
    files[name]=base64.b64encode(content).decode("ascii")
print(json.dumps(files))
"""


def verified_tools(container, task, *, publish=False):
    wanted = FILES + ([PUBLISH_TOOL] if publish else [])
    result = container.execute(["exec","-i",task,
                                "python3","-I","-B","-c",READ],
                               input=json.dumps(wanted).encode(),check=False)
    digest = hashlib.sha256()
    files = {}
    try:
        data = json.loads(result.stdout)
        for name in FILES:
            content = base64.b64decode(data[name],validate=True)
            digest.update(name.encode()+b"\0"+hashlib.sha256(content).digest())
            files[name] = content
        if publish:
            helper = base64.b64decode(data[PUBLISH_TOOL],validate=True)
            require(hashlib.sha256(helper).hexdigest()==PUBLISH_SHA,"SIGNER_CHANGED",
                    "请更新工程中的个人发布工具，未交付私钥。")
            files[PUBLISH_TOOL] = helper
    except (KeyError,ValueError,TypeError):
        files.clear()
    require(not result.returncode and files and digest.hexdigest() in TOOLSETS.values(),
            "SIGNER_CHANGED","工程内的签名工具与已核验版本不一致。未交付私钥，请核对 PGS CLI 或更新 BoardDuet。")
    return files


def payload(files, key):
    data = io.BytesIO()
    with tarfile.open(fileobj=data,mode="w") as out:
        entries = {"pgs/"+path:files[path] for path in FILES}
        if PUBLISH_TOOL in files:
            entries["pgs/"+PUBLISH_TOOL] = files[PUBLISH_TOOL]
            if "previous.json" in files:
                entries["pgs/previous.json"] = files["previous.json"]
        entries[".config/escreen/development/developer-v1.key"] = private_bytes(key)
        for name,content in entries.items():
            entry=tarfile.TarInfo(name)
            entry.size=len(content)
            entry.mode=0o600
            out.addfile(entry,io.BytesIO(content))
    return data.getvalue()
