"""Synthetic channel, never packaged and never used by a production request."""
import hashlib
import json


def compose():
    return dict(name="boardduet-firmware", volumes={"home": {}}, services=dict(ubuntu=dict(
        platform="linux/amd64", image="${BOARDDUET_IMAGE:?image required}", pull_policy="never",
        working_dir="/home/builder/rk3506", init=True, command=["sleep", "infinity"],
        cap_drop=["ALL"], security_opt=["no-new-privileges:true"], volumes=["home:/home/builder"])))


def catalog():
    return dict(version=1, repository="https://github.com/PhageStudioEscreen/escreen.git", branch="master",
                submodules={"lvgl":"https://github.com/test/lvgl.git",
                            "modules/cherryrb":"https://github.com/test/ring.git"},
                image="ghcr.io/phagestudioescreen/escreen-ubuntu:4.5.6@sha256:"+"1"*64,
                dockerfile=dict(revision="2"*40, sha256=hashlib.sha256(b"recipe").hexdigest()),
                firmware=dict(revision="3"*40, sha256=hashlib.sha256(json.dumps(compose()).encode()).hexdigest()),
                sdk=dict(target="rk3506", version=1, sha256="4"*64, size=96*1048576,
                         url="https://github.com/PhageStudioEscreen/sdk/releases/download/toolchain-v2.3.4/rk3506-sdk.tar.zst"))


def project():
    data = catalog()
    return {k: data[k] for k in ("repository", "branch", "submodules")}
