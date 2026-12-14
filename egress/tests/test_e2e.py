"""End-to-end: real mitmdump with the addon, a local HTTPS upstream, curl as client."""

import json
import re
import shlex
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import ssl

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "proxy"))
import policy_engine as pe  # noqa: E402

MITMDUMP = Path(sys.executable).parent / "mitmdump"
pytestmark = pytest.mark.skipif(
    not (MITMDUMP.exists() and shutil.which("curl") and shutil.which("openssl")),
    reason="needs mitmdump, curl and openssl",
)

TOKEN = pe.generate_token()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(*cmd, **kw):
    subprocess.run(cmd, check=True, capture_output=True, **kw)


class Echo(BaseHTTPRequestHandler):
    def _reply(self):
        if self.path.startswith("/repos/acme/big"):
            out = b"x" * 50_000
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        out = json.dumps(
            {"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body.decode()}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        if self.path.startswith("/credential"):
            self.send_header("Set-Cookie", "upstream-session=private; HttpOnly")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_DELETE = _reply

    def log_message(self, *args):
        pass


POLICY = """
default_action: deny
rules:
  - name: no-delete
    match:
      methods: [DELETE]
    action: deny
  - name: read
    clients: [vm1]
    match:
      hosts: [localhost]
      ports: [{port}]
      methods: [GET]
      paths: ["/repos/acme/**"]
      query: {{per_page: {{lte: 100}}}}
    action: allow
  - name: credential-vm1
    clients: [vm1]
    match:
      hosts: [localhost]
      ports: [{port}]
      methods: [GET]
      paths: [/credential]
    action: allow
  - name: credential-vm2
    clients: [vm2]
    match:
      hosts: [localhost]
      ports: [{port}]
      methods: [GET]
      paths: [/credential]
    action: allow
  - name: llm
    groups: [agents]
    match:
      hosts: [localhost]
      ports: [{port}]
      methods: [POST]
      paths: [/v1/chat]
      json:
        model: [m1]
        "messages[*].role": {{in: [user]}}
    action: allow
  - name: mcp-tools
    clients: [vm1]
    match:
      hosts: [localhost]
      ports: [{port}]
      methods: [POST]
      paths: [/mcp]
      json:
        method: tools/call
        params.name: [search]
    action: allow
  - name: pinned
    clients: [vm1]
    match:
      hosts: ["127.0.0.1"]
      ports: [{port}]
    action: passthrough
  - name: device-noverify
    clients: [vm1]
    match:
      hosts: [localhost]
      ports: [{device_port}]
      paths: ["/insecure/**"]
    upstream_tls_verify: false
    action: allow
  - name: device-verify
    clients: [vm1]
    match:
      hosts: [localhost]
      ports: [{device_port}]
      paths: ["/strict/**"]
    action: allow
  - name: plain-http
    clients: [vm1]
    match:
      hosts: [localhost]
      ports: [{http_port}]
      schemes: [http]
    action: allow
"""


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e")

    # Interception PKI via the real script.
    run(str(ROOT / "scripts" / "init-ca.sh"), env={**os.environ, "PKI_DIR": str(tmp / "pki")}, cwd=ROOT)
    confdir = tmp / "conf"
    confdir.mkdir()
    shutil.copy(tmp / "pki" / "mitmproxy" / "mitmproxy-ca.pem", confdir / "mitmproxy-ca.pem")

    # Upstream server PKI (independent of the interception CA).
    up = tmp / "upstream"
    up.mkdir()
    run("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
        "-keyout", str(up / "ca.key"), "-out", str(up / "ca.crt"), "-days", "2", "-subj", "/CN=Upstream Test CA",
        "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign")
    run("openssl", "req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
        "-keyout", str(up / "srv.key"), "-out", str(up / "srv.csr"), "-subj", "/CN=localhost")
    (up / "ext").write_text("subjectAltName=DNS:localhost,IP:127.0.0.1\nextendedKeyUsage=serverAuth\n")
    run("openssl", "x509", "-req", "-in", str(up / "srv.csr"), "-CA", str(up / "ca.crt"), "-CAkey", str(up / "ca.key"),
        "-CAcreateserial", "-days", "2", "-extfile", str(up / "ext"), "-out", str(up / "srv.crt"))

    # Self-signed device certificate without SAN (like a LAN appliance), not in the trusted bundle.
    run("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
        "-keyout", str(up / "device.key"), "-out", str(up / "device.crt"), "-days", "2", "-subj", "/CN=SomeDevice")

    https = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(up / "srv.crt", up / "srv.key")
    https.socket = sctx.wrap_socket(https.socket, server_side=True)
    device = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    dctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    dctx.load_cert_chain(up / "device.crt", up / "device.key")
    device.socket = dctx.wrap_socket(device.socket, server_side=True)
    plain = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    for srv in (https, device, plain):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    port, http_port, device_port = https.server_address[1], plain.server_address[1], device.server_address[1]

    policy_file = tmp / "policy.yaml"
    policy_file.write_text(POLICY.format(port=port, http_port=http_port, device_port=device_port))
    credential_dir = tmp / "credentials"
    credential_dir.mkdir()
    (credential_dir / "localhost-authorization-credential").write_text("Bearer injected-token")
    (credential_dir / "localhost-authorization-credential").chmod(0o600)
    (credential_dir / "localhost-cookie-credential").write_text("session=injected-cookie")
    (credential_dir / "localhost-cookie-credential").chmod(0o600)
    credentials_file = credential_dir / "credentials.json"
    credentials_file.write_text(json.dumps({
        "profiles": {
            "localhost": {
                "clients": ["vm1"],
                "groups": [],
                "headers": ["authorization", "cookie"],
            }
        }
    }))
    credentials_file.chmod(0o600)
    clients_file = tmp / "clients.yaml"
    clients_file.write_text(
        "clients:\n"
        f"  vm1: {{token_hash: '{pe.hash_token(TOKEN)}', groups: [agents]}}\n"
        f"  vm2: {{token_hash: '{pe.hash_token(TOKEN)}', groups: [other]}}\n"
        f"  vm3: {{token_hash: '{pe.hash_token(TOKEN)}', groups: [agents], source_cidrs: [10.99.0.0/16]}}\n"
    )

    proxy_port = free_port()
    log = open(tmp / "mitmdump.log", "w")
    proc = subprocess.Popen(
        [str(MITMDUMP), "-s", str(ROOT / "proxy" / "egress_addon.py"),
         "--listen-host", "127.0.0.1", "--listen-port", str(proxy_port),
         "--set", f"confdir={confdir}", "--set", "connection_strategy=lazy", "--set", "onboarding=false",
         "--set", "http3=false", "--set", f"ssl_verify_upstream_trusted_ca={up / 'ca.crt'}",
         "--set", "flow_detail=0", "--set", f"egress_policy={policy_file}",
         "--set", f"egress_clients={clients_file}", "--set", f"egress_credentials={credentials_file}",
         "--set", "egress_reload_interval_ms=100",
         "--set", "egress_max_request_body=10k"],
        stdout=log, stderr=subprocess.STDOUT, env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    deadline = time.time() + 20
    while True:
        try:
            socket.create_connection(("127.0.0.1", proxy_port), timeout=0.5).close()
            break
        except OSError:
            if proc.poll() is not None or time.time() > deadline:
                raise RuntimeError((tmp / "mitmdump.log").read_text())
            time.sleep(0.2)

    yield {
        "proxy": f"http://127.0.0.1:{proxy_port}",
        "root_ca": tmp / "pki" / "abox-egress-root-ca.crt",
        "base": f"https://localhost:{port}",
        "port": port,
        "upstream_ca": up / "ca.crt",
        "http_base": f"http://localhost:{http_port}",
        "policy_file": policy_file,
        "credentials_file": credentials_file,
        "log": tmp / "mitmdump.log",
        "confdir": confdir,
        "clients_file": clients_file,
        "http_port": http_port,
        "device_port": device_port,
        "tmp": tmp,
    }
    proc.terminate()
    proc.wait(10)
    https.shutdown()
    device.shutdown()
    plain.shutdown()


def curl(env, url, *args, user="vm1", token=TOKEN):
    cmd = ["curl", "-sS", "--noproxy", "", "--proxy", env["proxy"], "--cacert", str(env["root_ca"]),
           "-w", "\n%{http_code} %{http_connect}", *args, url]
    if user:
        cmd[1:1] = ["--proxy-user", f"{user}:{token}"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    body, _, codes = out.stdout.rpartition("\n")
    code, connect = codes.split()
    return int(code), int(connect), body, out.stderr


def test_requires_proxy_authorization(env):
    code, connect, _, _ = curl(env, env["base"] + "/repos/acme/x", user=None)
    assert 407 in (code, connect)
    code, connect, _, _ = curl(env, env["base"] + "/repos/acme/x", token="wrong")
    assert 407 in (code, connect)


def test_source_cidr_binding(env):
    code, connect, _, _ = curl(env, env["base"] + "/repos/acme/x", user="vm3")
    assert 407 in (code, connect)


def test_allowed_request_is_intercepted_with_own_ca(env):
    code, connect, body, err = curl(env, env["base"] + "/repos/acme/x?per_page=10", "-v")
    assert (connect, code) == (200, 200), err
    upstream = json.loads(body)
    assert "proxy-authorization" not in upstream["headers"]
    assert "Agent Egress Interception CA" in err  # leaf issued by our intermediate


def test_denied_path_query_method(env):
    for url, args in [
        ("/repos/other/x", ()),
        ("/repos/acme/%2e%2e/other", ()),
        ("/repos/acme/x?per_page=1000", ()),
        ("/repos/acme/x", ("-X", "DELETE")),
    ]:
        code, _, body, _ = curl(env, env["base"] + url, *args)
        assert code == 403, url
        assert json.loads(body)["error"] == "egress_policy_denied"


def test_json_body_policy(env):
    url = env["base"] + "/v1/chat"
    ok = {"model": "m1", "messages": [{"role": "user", "content": "hi"}]}
    code, _, body, _ = curl(env, url, "-H", "Content-Type: application/json", "--data", json.dumps(ok))
    assert code == 200 and json.loads(json.loads(body)["body"]) == ok
    bad = {"model": "m2", "messages": [{"role": "user"}]}
    code, _, body, _ = curl(env, url, "--data", json.dumps(bad))
    assert code == 403 and json.loads(body)["rule"] == "<default>"
    # Group-based: vm2 is not in 'agents'; the host is not allowed for it at all -> CONNECT denied.
    code, connect, _, _ = curl(env, url, "--data", json.dumps(ok), user="vm2")
    assert 403 in (code, connect)


def test_mcp_tool_calls_are_checked_and_logged(env):
    url = env["base"] + "/mcp"
    json_header = ("-H", "Content-Type: application/json")

    def call(name, **extra):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": extra}}
        return curl(env, url, *json_header, "--data", json.dumps(body))[0]

    assert call("search", query="secret-argument") == 200
    assert call("delete_doc") == 403
    assert call("bad name!") == 403
    assert curl(env, url, *json_header, "--data", '{"jsonrpc":"2.0","id":2,"method":"tools/list"}')[0] == 403
    assert curl(env, url, *json_header, "--data", '{"jsonrpc":"2.0","id":3,"result":{}}')[0] == 403
    assert curl(env, url, *json_header, "--data", '[{"jsonrpc":"2.0","id":4,"method":"ping"}]')[0] == 403
    assert curl(env, url, *json_header, "--data", '{"plain":"json"}')[0] == 403

    lines = [l for l in env["log"].read_text().splitlines() if " POST " in l and "/mcp" in l]
    assert any(re.search(r"dec=allow .* rule=mcp-tools mcp=tools/call:search stat=200", l) for l in lines)
    assert any(re.search(r"dec=deny .* rule=<default> mcp=tools/call:delete_doc", l) for l in lines)
    for summary in ("tools/call:\\?", "tools/list", "response", "batch"):
        assert any(re.search(rf"dec=deny .* mcp={summary}( |$)", l) for l in lines), summary
    assert sum(" mcp=" not in l for l in lines) == 1  # the non-JSON-RPC body
    assert not any("secret-argument" in l for l in lines)


@pytest.fixture(scope="module")
def upstream_env(env):
    """A second proxy in upstream mode with an unreachable upstream proxy; localhost counts as a local host."""
    dead = free_port()  # nothing listens here: every connection through the upstream proxy fails
    port = free_port()
    log = open(env["tmp"] / "mitmdump-upstream.log", "w")
    proc = subprocess.Popen(
        [str(MITMDUMP), "-s", str(ROOT / "proxy" / "egress_addon.py"),
         "--mode", f"upstream:http://127.0.0.1:{dead}",
         "--listen-host", "127.0.0.1", "--listen-port", str(port),
         "--set", f"confdir={env['confdir']}", "--set", "connection_strategy=lazy", "--set", "onboarding=false",
         "--set", "http3=false", "--set", f"ssl_verify_upstream_trusted_ca={env['upstream_ca']}",
         "--set", "flow_detail=0", "--set", f"egress_policy={env['policy_file']}",
         "--set", f"egress_clients={env['clients_file']}", "--set", f"egress_credentials={env['credentials_file']}",
         "--set", "egress_local_hosts=localhost"],
        stdout=log, stderr=subprocess.STDOUT, env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    deadline = time.time() + 20
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            break
        except OSError:
            if proc.poll() is not None or time.time() > deadline:
                raise RuntimeError((env["tmp"] / "mitmdump-upstream.log").read_text())
            time.sleep(0.2)
    yield {**env, "proxy": f"http://127.0.0.1:{port}"}
    proc.terminate()
    proc.wait(10)


def test_local_hosts_bypass_upstream_and_get_credentials_over_http(upstream_env):
    # localhost is a local host here: direct connection despite the dead upstream proxy, and the credential
    # profile of localhost is injected although the request is plain HTTP.
    code, _, body, _ = curl(upstream_env, f"http://localhost:{upstream_env['http_port']}/anything",
                            "-H", "Authorization: Bearer client-value")
    assert code == 200
    headers = json.loads(body)["headers"]
    assert headers["authorization"] == "Bearer injected-token" and "proxy-authorization" not in headers
    # Not granted to vm2: the policy denies it, nothing is injected.
    assert curl(upstream_env, f"http://localhost:{upstream_env['http_port']}/anything", user="vm2")[0] == 403
    # The same through a CONNECT tunnel (Node's env proxy tunnels plain HTTP, too).
    code, connect, body, _ = curl(upstream_env, f"http://localhost:{upstream_env['http_port']}/anything", "--proxytunnel")
    assert (code, connect) == (200, 200)
    assert json.loads(body)["headers"]["authorization"] == "Bearer injected-token"


def test_host_header_mismatch_is_denied(env):
    code, _, body, _ = curl(env, env["base"] + "/repos/acme/x", "-H", "Host: evil.example")
    assert code == 403 and json.loads(body)["rule"] == "<host-check>"


def test_plain_http_proxy_request(env):
    code, _, body, _ = curl(env, env["http_base"] + "/anything")
    headers = json.loads(body)["headers"]
    assert code == 200 and "proxy-authorization" not in headers
    assert "authorization" not in headers and "cookie" not in headers
    code, _, _, _ = curl(env, env["http_base"] + "/anything", user="vm2")
    assert code == 403


def test_credentials_injected_only_for_selected_client_and_set_cookie_filtered(env):
    url = env["base"] + "/credential"
    code, _, response, _ = curl(
        env, url, "-H", "Authorization: Bearer client-value", "-H", "Cookie: client=session"
    )
    assert code == 200
    upstream = json.loads(response)
    assert upstream["headers"]["authorization"] == "Bearer injected-token"
    assert upstream["headers"]["cookie"] == "session=injected-cookie"
    code, _, response_headers, _ = curl(env, url, "-D", "-", "-o", "/dev/null")
    assert code == 200 and "set-cookie:" not in response_headers.lower()

    code, _, response, _ = curl(env, url, user="vm2")
    assert code == 200
    upstream = json.loads(response)
    assert "authorization" not in upstream["headers"]
    assert "cookie" not in upstream["headers"]
    code, _, response_headers, _ = curl(env, url, "-D", "-", "-o", "/dev/null", user="vm2")
    assert code == 200
    assert "set-cookie: upstream-session=private" in response_headers.lower()


def test_credentials_hot_reload(env):
    secret = env["credentials_file"].parent / "localhost-authorization-credential"
    original = secret.read_text()
    try:
        secret.write_text("Bearer updated-token")
        secret.chmod(0o600)
        time.sleep(0.2)
        code, _, body, _ = curl(env, env["base"] + "/credential")
        assert code == 200
        assert json.loads(body)["headers"]["authorization"] == "Bearer updated-token"
    finally:
        secret.write_text(original)
        secret.chmod(0o600)
        time.sleep(0.2)


def test_unknown_host_denied_at_connect(env):
    code, connect, _, _ = curl(env, "https://example.invalid/")
    assert connect == 403 or code == 403


def test_audit_log_written(env):
    lines = [l for l in env["log"].read_text().splitlines() if "dec=" in l]
    entries = [dict(f.split("=", 1) for f in shlex.split(l[l.index("dec="):]) if "=" in f) for l in lines]
    assert any(e["dec"] == "allow" and e["clt"] == "vm1" for e in entries)
    assert any(e["dec"] == "unauth" for e in entries)
    allow = next(l for l in lines if re.search(r"dec=allow .* GET ", l))
    assert '"ts"' not in allow and re.search(r"dec=allow  clt=vm1 GET https://[^ ]+:\d+/", allow)
    # An allowed tunnel is dec=allow as well; the CONNECT request line tells it apart.
    connect = next(l for l in lines if re.search(r"dec=allow .* CONNECT ", l))
    assert re.search(r"dec=allow  clt=vm1 CONNECT [^ ]+:\d+ rule=\S+ tls=inspect", connect)
    assert "phase=connect" not in connect
    # Same [ip:port] prefix as mitmproxy's connection log lines, no separate src field.
    assert all(re.match(r"\[[\d:.]+\]\[127\.0\.0\.1:\d+\] dec=", l) for l in lines)
    assert not any(" src=" in l for l in lines)
    # Allowed requests are logged when finished; query names are part of the URL.
    done = next(l for l in lines if "dec=allow" in l and "?per_page " in l)
    assert re.search(r"/repos/acme/x\?per_page rule=read stat=200 dur=\d+\.\d{3}s b=\d+", done)
    assert "query=" not in done
    injected = next(l for l in lines if "GET " in l and "/credential " in l and "clt=vm1" in l)
    assert "cred=token,cookie" in injected
    assert "injected-token" not in injected and "injected-cookie" not in injected
    # The default rule's reason is not repeated.
    assert not any("rule=<default>" in l and "reason=" in l for l in lines)


def test_hot_reload(env):
    url = env["base"] + "/repos/acme/x?per_page=1"
    assert curl(env, url)[0] == 200
    original = env["policy_file"].read_text()
    try:
        env["policy_file"].write_text(original.replace('"/repos/acme/**"', '"/repos/nobody/**"'))
        time.sleep(0.3)
        assert curl(env, url)[0] == 403
        env["policy_file"].write_text("rules: [{action: bogus}]")  # invalid -> keep previous policy
        time.sleep(0.3)
        assert curl(env, url)[0] == 403
    finally:
        env["policy_file"].write_text(original)
        time.sleep(0.3)
    assert curl(env, url)[0] == 200


def test_passthrough_is_not_intercepted(env):
    url = f"https://127.0.0.1:{env['port']}/anything"
    code, connect, body, err = curl(env, url, "--cacert", str(env["upstream_ca"]))
    assert (connect, code) == (200, 200), err
    assert json.loads(body)["path"] == "/anything"


def test_sni_mismatch_is_denied(env):
    import base64

    sock = socket.create_connection(("127.0.0.1", int(env["proxy"].rsplit(":", 1)[1])), timeout=10)
    auth = base64.b64encode(f"vm1:{TOKEN}".encode()).decode()
    target = f"localhost:{env['port']}"
    sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\nProxy-Authorization: Basic {auth}\r\n\r\n".encode())
    assert sock.recv(4096).startswith(b"HTTP/1.1 200")
    ctx = ssl.create_default_context(cafile=str(env["root_ca"]))
    tls = ctx.wrap_socket(sock, server_hostname="evil.example")
    tls.sendall(f"GET /repos/acme/x?per_page=1 HTTP/1.1\r\nHost: {target}\r\nConnection: close\r\n\r\n".encode())
    data = b""
    while chunk := tls.recv(4096):
        data += chunk
    tls.close()
    assert data.startswith(b"HTTP/1.1 403")
    assert b"<sni-check>" in data


def test_large_responses_stream_and_large_requests_are_rejected(env):
    code, _, body, _ = curl(env, env["base"] + "/repos/acme/big?per_page=1")
    assert code == 200 and len(body) == 50_000
    big = json.dumps({"model": "m1", "messages": [{"role": "user", "content": "x" * 20_000}]})
    code, _, body, _ = curl(env, env["base"] + "/v1/chat", "--data", big)
    assert code == 413 and json.loads(body)["error"] == "request_body_too_large"
    code, _, _, _ = curl(env, env["base"] + "/v1/chat", "-H", "Transfer-Encoding: chunked", "--data", big)
    assert code == 413


def test_upstream_tls_verify_false_only_for_its_rule(env):
    base = f"https://localhost:{env['device_port']}"
    # The proxy rejects the self-signed device certificate by default ...
    code, connect, _, _ = curl(env, base + "/strict/x")
    assert (connect, code) == (200, 502)
    # ... but not for requests allowed by a rule with upstream_tls_verify: false.
    code, connect, body, err = curl(env, base + "/insecure/x")
    assert (connect, code) == (200, 200), err
    upstream = json.loads(body)
    assert upstream["path"] == "/insecure/x"
    assert "authorization" not in upstream["headers"]  # no credentials to an unverified server
    # The client side stays intercepted with the proxy CA; the log marks the unverified request.
    line = next(l for l in env["log"].read_text().splitlines() if "dec=allow" in l and "/insecure/x " in l)
    assert "rule=device-noverify" in line and "tls=noverify" in line
    # A normal HTTPS upstream is still verified.
    assert curl(env, env["base"] + "/repos/acme/x?per_page=1")[0] == 200
