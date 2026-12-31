"""Anonymous HTTPS checks, independent of OAuth and the Docker engine."""
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.client import HTTPException, HTTPSConnection

if __name__ == "__main__":
    # A standalone copy runs on the selected Linux host, using its own CA store.
    https_context = ssl.create_default_context
else:
    from boardduet.core import https_context

REGISTRY = ("registry-1.docker.io", "/v2/")
TARGETS = {"github": ("github.com", "/"), "docker": REGISTRY}
TIMEOUT = 4.0


def _status(host, path, code, headers):
    if 200 <= code < 300:
        return "ok"
    challenge = headers.get("WWW-Authenticate", "")
    if ((host, path) == REGISTRY and code == 401 and challenge.lower().startswith("bearer ")
            and 'service="registry.docker.io"' in challenge):
        # The normal anonymous Registry v2 challenge proves reachability.
        return "ok"
    if code == 429 or code == 403 and headers.get("X-RateLimit-Remaining") == "0":
        return "limit"
    return "denied" if code in (401, 403, 407) else "http"


def _failure(exc):
    cause = getattr(exc, "reason", exc)
    for kind, status in ((socket.gaierror, "dns"), (TimeoutError, "timeout"),
                         (ssl.SSLCertVerificationError, "certificate"), (ssl.SSLError, "tls")):
        if isinstance(cause, kind):
            return status
    return "offline"


def probe(host, path="/"):
    """Separate one-shot test for editor downloads (not a latency sample)."""
    from boardduet.github_login import NoRedirect
    try:
        opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=https_context()))
        request = urllib.request.Request(f"https://{host}{path}", headers={"User-Agent": "BoardDuet"})
        with opener.open(request, timeout=3) as response:
            return _status(host, path, response.code, response.headers)
    except urllib.error.HTTPError as exc:
        exc.close()
        return _status(host, path, exc.code, exc.headers or {})
    except (OSError, HTTPException, ValueError) as exc:
        return _failure(exc)


def _connection(host):
    # http.client supports keep-alive but does not consult system proxies itself.
    proxy = urllib.request.getproxies().get("https")
    context = https_context()
    if not proxy or urllib.request.proxy_bypass(host):
        return HTTPSConnection(host, timeout=TIMEOUT, context=context)
    target = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
    if not target.hostname or target.scheme not in ("http", "https"):
        raise ValueError("Unsupported proxy")
    conn = HTTPSConnection(target.hostname, target.port or (443 if target.scheme == "https" else 80),
                           timeout=TIMEOUT, context=context)
    conn.set_tunnel(host, 443)
    return conn


def measure(host, path):
    """Two HEADs on one TLS socket. Never label a reconnect as a warm sample."""
    result = {}
    conn = None
    try:
        conn = _connection(host)
        start = time.perf_counter()
        conn.connect()
        for key in ("first_ms", "ms"):
            if conn.sock is None:
                return dict(result, status="closed")
            now = time.perf_counter()
            remaining = TIMEOUT - (now - start)
            if remaining <= 0:
                return dict(result, status="timeout")
            conn.sock.settimeout(remaining)
            conn.request("HEAD", path, headers={"User-Agent": "BoardDuet"})
            with conn.getresponse() as response:
                response.read()  # HEAD has no body; finish the response before reuse.
                end = time.perf_counter()
                if end - start >= TIMEOUT:
                    return dict(result, status="timeout")
                status = _status(host, path, response.status, response.headers)
                if status != "ok":
                    return dict(result, status=status)
                result[key] = max(1, round((end - (start if key == "first_ms" else now)) * 1000))
        return dict(result, status="ok")
    except (OSError, HTTPException, ValueError) as exc:
        return dict(result, status=_failure(exc))
    finally:
        if conn:
            conn.close()


class NetworkLatency:
    """One bounded pair per round. A stuck system resolver cannot spawn more workers."""
    def __init__(self, probes=None, timeout=None):
        self.probes = probes or {name: lambda addr=addr: measure(*addr) for name, addr in TARGETS.items()}
        self.timeout = timeout or TIMEOUT
        self.lock = threading.Lock()
        self.workers = {}
        self.results = {}
        self.started = None

    def _run(self, results, name, deadline):
        result = self.probes[name]()
        with self.lock:
            if time.monotonic() <= deadline:
                results[name] = result

    def check(self):
        with self.lock:
            now = time.monotonic()
            if self.started is None or (now - self.started >= 2 and
                    (now - self.started >= self.timeout or not any(w.is_alive() for w in self.workers.values()))):
                self.started = now
                self.results = {name: dict(status="timeout") for name in self.probes}
                for name in self.probes:
                    if name not in self.workers or not self.workers[name].is_alive():
                        worker = threading.Thread(target=self._run, args=(self.results, name, now + self.timeout), daemon=True)
                        self.workers[name] = worker
                        worker.start()
            deadline = self.started + self.timeout
            workers = list(self.workers.values())
            results = self.results
        for worker in workers:
            worker.join(max(0, deadline - time.monotonic()))
        with self.lock:
            return results.copy()


def github_latency():
    return measure(*TARGETS["github"])


if __name__ == "__main__":
    import json
    # No URL, credentials or forwarding settings are accepted from the caller.
    print(json.dumps(NetworkLatency({"github": github_latency}).check()["github"]))
