"""Scoped credentials and the fixed SSH bootstrap shared by the CLI and Web UI."""
import base64
import datetime as dt
import hashlib
import json
import os
import secrets
import shlex
import threading

from boardduet.core import ROOT, atomic_json, require

# Nothing supplied by the browser is interpolated into the remote command.
INSTALL = """
import base64, json, os, pathlib, sys, tempfile, subprocess
if sys.version_info < (3, 9):
    sys.exit('Python 3.9+ required')
home = pathlib.Path.home()
files = [home / '.local/bin/rkctl-remote', home / '.config/rkctl/client.json']
if sys.argv[1] == 'join':
    # Only an SSH login as the user running BoardDuet can request a device session.
    # The Linux management credential stays on the server.
    import http.client
    path = pathlib.Path(os.environ.get('RKCTL_HOME', home / '.rkctl')) / 'local.json'
    if not path.is_file() or path.stat().st_mode & 0o077:
        sys.exit('No private BoardDuet profile')
    local = json.loads(path.read_text(encoding='utf-8'))
    c = http.client.HTTPConnection('127.0.0.1', int(local['port']), timeout=10)
    c.request('POST', '/v1', json.dumps(dict(v=1, action='station.attach', params=json.load(sys.stdin))),
              {'Authorization':'Bearer ' + local['token'], 'Content-Type':'application/json'})
    reply = json.load(c.getresponse())
    if not reply.get('ok'):
        sys.exit('Station unavailable')
    print(json.dumps(reply['result']))
elif sys.argv[1] == 'ports':
    # An SSH daemon with GatewayPorts=yes silently widens a loopback request.
    ports = json.load(sys.stdin)
    found = set()
    for name in ('tcp', 'tcp6'):
        table = pathlib.Path('/proc/net') / name
        if not table.is_file():
            continue
        for row in table.read_text().splitlines()[1:]:
            fields = row.split()
            address, port = fields[1].split(':')
            if fields[3] == '0A' and int(port, 16) in ports:
                if address not in ('0100007F', '00000000000000000000000001000000'):
                    sys.exit('Non-loopback listener')
                if name == 'tcp':
                    found.add(int(port, 16))
    if sys.platform == 'linux' and found != set(ports):
        sys.exit('Loopback listener not found')
elif sys.argv[1] in ('verify', 'update-client'):
    import hashlib, http.client, re, stat
    update = sys.argv[1] == 'update-client'
    request = json.load(sys.stdin)
    rpc, web = request['ports'] if update else request
    program, profile = files
    credentials = profile.read_bytes()
    if json.loads(credentials)['port'] != rpc:
        sys.exit('Agent port mismatch')
    c = http.client.HTTPConnection('127.0.0.1', web, timeout=5)
    c.request('GET', '/role')
    if not json.load(c.getresponse())['remote']:
        sys.exit('Web port mismatch')
    c.close()
    env = dict(os.environ, RKCTL_PROFILE=str(profile))

    def verify(path):
        cli = [sys.executable, str(path)]
        doctor = subprocess.run(cli + ['doctor', '--json'], env=env, capture_output=True, timeout=10)
        if doctor.returncode or not json.loads(doctor.stdout).get('ok'):
            sys.exit('Pairing check failed')
        help_text = subprocess.run(cli + ['--help'], env=env, capture_output=True, timeout=5)
        return help_text.returncode == 0 and bool(re.search(b'[{,]notify[,}]', help_text.stdout))

    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def replaceable():
        info = program.lstat()
        return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                and not profile.is_symlink() and profile.is_file())

    if update:
        if not replaceable() or digest(program) != request['before']:
            sys.exit('Client changed')
        data = base64.b64decode(request['program'], validate=True)
        if hashlib.sha256(data).hexdigest() != request['after']:
            sys.exit('Client checksum mismatch')
        fd, name = tempfile.mkstemp(dir=program.parent)
        tmp = pathlib.Path(name)
        try:
            with os.fdopen(fd, 'wb') as f:
                os.fchmod(f.fileno(), 0o700)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if not verify(tmp) or digest(tmp) != request['after']:
                sys.exit('Client verification failed')
            if not replaceable() or digest(program) != request['before'] or profile.read_bytes() != credentials:
                sys.exit('Client changed')
            os.replace(tmp, program)
        finally:
            tmp.unlink(missing_ok=True)
        notify = True
    else:
        notify = verify(program)
    print(json.dumps(dict(sha256=digest(program), notify=notify, replaceable=replaceable())))
elif sys.argv[1] == 'check':
    if any(p.exists() or p.is_symlink() for p in files):
        sys.exit('Existing rkctl installation; specify --replace to replace it.')
elif sys.argv[1] in ('create', 'install'):
    os.umask(0o077)
    data = json.load(sys.stdin)
    for path, contents, mode in zip(files, data, (0o700, 0o600)):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            f.write(base64.b64decode(contents))
        try:
            os.chmod(f.name, mode)
            if sys.argv[1] == 'create':
                os.link(f.name, path)
            else:
                os.replace(f.name, path)
        finally:
            pathlib.Path(f.name).unlink(missing_ok=True)
    print('Installed ~/.local/bin/rkctl-remote and ~/.config/rkctl/client.json')
else:
    sys.exit('Unknown operation')
"""
COMMAND = "python3 -c " + shlex.quote(INSTALL) + " "


_cert_lock = threading.Lock()


def profile(state, port):
    # A user can start a workstation and an Agent connection simultaneously.
    with _cert_lock:
        return _profile(state, port)


def _profile(state, port):
    # Avoid an external openssl.exe requirement on Windows.
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    require(1 <= port <= 65535, "BAD_PORT", "配对端口无效")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    cert, key = state / "server.pem", state / "key.pem"
    if not cert.exists() or not key.exists():
        private = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "rkctl.local")])
        now = dt.datetime.now(dt.timezone.utc)
        certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                       .public_key(private.public_key()).serial_number(x509.random_serial_number())
                       .not_valid_before(now - dt.timedelta(days=1))
                       .not_valid_after(now + dt.timedelta(days=730)).sign(private, hashes.SHA256()))
        pem = serialization.Encoding.PEM
        with os.fdopen(os.open(key, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
            out.write(private.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        cert.write_bytes(certificate.public_bytes(pem))
    pin = x509.load_pem_x509_certificate(cert.read_bytes()).fingerprint(hashes.SHA256()).hex()
    return dict(v=1, port=port, pin=pin, token=secrets.token_urlsafe(40))


def client_program():
    # The downloadable single file must run the same fixed simulator as the
    # desktop, under the project user's own UID, not the USB manager's.
    client = (ROOT / "rkctl_remote.py").read_bytes().replace(b"\r\n", b"\n")
    helper = (ROOT / "boardduet/sim_session.py").read_text("utf-8")
    return client.replace(b"SIM_SOURCE = None", b"SIM_SOURCE = " + ascii(helper).encode("ascii"), 1)


def payload(client):
    return json.dumps([base64.b64encode(data).decode() for data in
                       (client_program(), json.dumps(client).encode())])


def activate(state, client):
    atomic_json(state / "paired.json", {"hash": hashlib.sha256(client["token"].encode()).hexdigest()})


def pair(state, outfile, port):
    require(not outfile.exists(), "FILE_EXISTS", "配对文件已存在，请选择新文件名")
    client = profile(state, port)
    outfile.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(outfile, client)
    activate(state, client)
    print(f"已生成配对文件 {outfile}；旧客户端凭据已撤销。请安全传输并限制为本人可读。")
