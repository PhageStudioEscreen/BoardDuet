"""Release check: anonymous GHCR manifests, exact Docker pull and offline smoke test."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from http.client import HTTPException

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "phagestudioescreen/escreen-ubuntu"
REGISTRY = "https://ghcr.io"
SOURCE = "https://github.com/PhageStudioEscreen/docker"
ACCEPT = ", ".join(("application/vnd.oci.image.index.v1+json", "application/vnd.oci.image.manifest.v1+json",
                    "application/vnd.docker.distribution.manifest.list.v2+json",
                    "application/vnd.docker.distribution.manifest.v2+json"))


def anonymous_manifests(version, digest):
    # No GitHub login, Docker config, browser cookies or workstation credentials.
    # Neither endpoint needs to redirect. Never forward the registry's bearer grant.
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler())
    grant = f"{REGISTRY}/token?service=ghcr.io&scope=repository:{REPOSITORY}:pull"
    with opener.open(grant, timeout=15) as response:
        token = json.loads(response.read(65536))["token"]
    for tag in (version, "22.04"):
        url = f"{REGISTRY}/v2/{REPOSITORY}/manifests/{tag}"
        request = urllib.request.Request(url, headers={"Accept": ACCEPT})
        request.add_unredirected_header("Authorization", "Bearer " + token)
        with opener.open(request, timeout=15) as response:
            content = response.read(4 * 1024 * 1024)
            actual = "sha256:" + hashlib.sha256(content).hexdigest()
            if actual != digest or response.headers.get("Docker-Content-Digest", actual) != actual:
                raise ValueError(f"GHCR {tag} does not match the release digest")
            if json.loads(content).get("schemaVersion") != 2:
                raise ValueError(f"Invalid image manifest: {tag}")
        print(f"Verified anonymous manifest: {tag} {actual}")


def check_image(reference, revision, smoke):
    # Force a local engine, with a fresh client config and no stored GHCR credentials.
    endpoint = "npipe:////./pipe/dockerDesktopLinuxEngine" if os.name == "nt" else "unix:///var/run/docker.sock"
    with tempfile.TemporaryDirectory(prefix="bd-image-") as folder:
        # An unrelated empty entry also prevents CLI auto-discovery of native credential stores.
        (Path(folder)/"config.json").write_text('{"auths":{"unused.invalid":{}}}', "ascii")
        env = {k: v for k, v in os.environ.items() if not k.startswith("DOCKER_")}
        cmd = ["docker", "--config", folder, "--host", endpoint]
        subprocess.run([*cmd, "pull", "--platform=linux/amd64", reference], check=True, timeout=2400, env=env)
        info = json.loads(subprocess.check_output([*cmd, "image", "inspect", reference], timeout=30, env=env))[0]
        labels = info["Config"].get("Labels") or {}
        if ((info["Os"], info["Architecture"]) != ("linux", "amd64")
                or labels.get("org.opencontainers.image.revision") != revision
                or labels.get("org.opencontainers.image.source") != SOURCE):
            raise ValueError("Wrong platform or source revision")
        subprocess.run([*cmd, "run", "--pull=never", "--rm", "-i", "--network=none", "--cap-drop=ALL",
                        "--security-opt=no-new-privileges", "--read-only", "--tmpfs", "/tmp:exec,mode=1777",
                        "--mount", "type=volume,target=/output", reference, "bash", "-s"],
                       input=smoke, check=True, timeout=120, env=env)


def verify(version, digest, repo, manifests_only=False):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("Expected a release version X.Y.Z and its sha256: digest")
    git = ["git", "-C", str(repo)]
    revision = subprocess.check_output([*git, "rev-parse", f"v{version}^{{commit}}"], text=True).strip()
    recipe = subprocess.check_output([*git, "show", revision + ":Dockerfile"])
    if recipe != (ROOT/"environment/Dockerfile").read_bytes().replace(b"\r\n", b"\n"):
        raise ValueError("Release Dockerfile and BoardDuet's fallback recipe differ")
    anonymous_manifests(version, digest)
    if manifests_only:
        print("Metadata only; the full anonymous pull and tool checks are still required.")
        return
    reference = f"ghcr.io/{REPOSITORY}:{version}@{digest}"
    smoke = subprocess.check_output([*git, "show", revision + ":check.sh"])
    check_image(reference, revision, smoke)
    print("Verified image for environment/sources.json:", json.dumps(reference))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", help="Published version, e.g. 1.0.0")
    parser.add_argument("digest", help="Expected sha256:... from the release workflow")
    parser.add_argument("--docker-repo", type=Path, default=ROOT.parent/"docker")
    parser.add_argument("--manifests-only", action="store_true", help="Do not pull or start a container")
    args = parser.parse_args()
    try:
        verify(args.version, args.digest, args.docker_repo, args.manifests_only)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code in (401, 403):
            sys.exit(f"GHCR denied anonymous access (HTTP {exc.code}). Check the package visibility, not the repository.")
        sys.exit(f"GHCR returned HTTP {exc.code}.")
    except (KeyError, TypeError, IndexError, OSError, ValueError, HTTPException, subprocess.SubprocessError) as exc:
        sys.exit(f"Image verification failed: {exc}")
