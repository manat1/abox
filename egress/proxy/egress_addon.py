"""mitmproxy addon: per-VM proxy authentication and egress policy enforcement.

Load with:  mitmdump -s egress_addon.py --set egress_policy=... --set egress_clients=...
"""

from __future__ import annotations

import binascii
import json
import logging
import os
import re
import time
import weakref
from pathlib import Path
from typing import Any

from mitmproxy import connection, ctx, exceptions, http, tcp, tls
from mitmproxy.utils import human
from OpenSSL import SSL

import credentials as cred
import policy_engine as pe

audit = logging.getLogger("egress.audit")

REALM = "abox-egress"


def _parse_basic(value: str) -> tuple[str, str] | None:
    try:
        scheme, data = value.split(None, 1)
        if scheme.lower() != "basic":
            return None
        user, _, token = binascii.a2b_base64(data.strip()).decode("utf-8").partition(":")
        return (user, token) if user and token else None
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None


def _host_only(authority: str) -> str:
    authority = authority.strip().lower()
    if authority.startswith("["):
        return authority[1 : authority.find("]")] if "]" in authority else authority
    return authority.rsplit(":", 1)[0] if authority.count(":") == 1 else authority


# Audit log fields that come first, in this order; all others follow in insertion order.
# "request" is written without a key, e.g. `GET https://example.com/path?q` or `CONNECT example.com:443`.
# Short keys: dec=decision, clt=client, stat=HTTP status, b=response body bytes.
_LOG_FIELD_ORDER = ("dec", "clt", "request", "rule", "mcp", "tls", "stat", "dur", "b")
_LOGFMT_PLAIN = re.compile(r"[^\s\"=\\]+")


def _logfmt_value(value: Any) -> str:
    if isinstance(value, bool):
        value = str(value).lower()
    elif isinstance(value, (list, tuple, set)):
        value = ",".join(map(str, value))
    elif isinstance(value, dict):
        value = json.dumps(value, separators=(",", ":"))
    else:
        value = str(value)
    return value if _LOGFMT_PLAIN.fullmatch(value) else json.dumps(value)


def _logfmt(entry: dict[str, Any]) -> str:
    """Formats an audit entry as logfmt (key=value), skipping empty values."""
    keys = [k for k in _LOG_FIELD_ORDER if k in entry] + [k for k in entry if k not in _LOG_FIELD_ORDER]
    return " ".join(_logfmt_field(k, entry[k]) for k in keys if entry[k] not in (None, ""))


# dec values are padded to the same width so that the following fields line up.
_DECISIONS = ("allow", "deny", "unauth")
_DECISION_WIDTH = max(map(len, _DECISIONS))


def _logfmt_field(key: str, value: Any) -> str:
    if key == "request":
        return str(value)
    if key == "dec":
        return f"dec={_logfmt_value(value):<{_DECISION_WIDTH}}"
    return f"{key}={_logfmt_value(value)}"


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _request_line(req: http.Request) -> str:
    """`METHOD scheme://host[:port]/path?query` (port only if not the default, query names only unless
    egress_log_query_values is set) or `CONNECT host:port`."""
    host = f"[{req.host}]" if ":" in req.host else req.host
    if req.method == "CONNECT":
        return f"CONNECT {host}:{req.port}"
    port = "" if _DEFAULT_PORTS.get(req.scheme) == req.port else f":{req.port}"
    path, _, query = req.path.partition("?")
    if query and not ctx.options.egress_log_query_values:
        query = "&".join(dict.fromkeys(req.query.keys()))
    return f"{req.method} {req.scheme}://{host}{port}{path}{'?' + query if query else ''}"


# JSON-RPC method and tool/prompt names as they are logged; anything else is logged as "?".
_MCP_NAME_RE = re.compile(r"[A-Za-z0-9_./:-]{1,128}")
# Methods whose params.name is logged as well (method:name).
_MCP_NAMED_METHODS = frozenset({"tools/call", "prompts/get"})


def _mcp_summary(headers: http.Headers, body: bytes | None) -> str | None:
    """Short description of an MCP (JSON-RPC 2.0) request body for the audit log, e.g. `tools/call:search`,
    `initialize`, `response` (a client's answer to a server request) or `batch`. Only method and tool
    or prompt names, never arguments. None if the body is not JSON-RPC."""
    if not body or "json" not in headers.get("content-type", "").lower():
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if isinstance(data, list):
        return "batch" if data and all(isinstance(m, dict) and m.get("jsonrpc") == "2.0" for m in data) else None
    if not isinstance(data, dict) or data.get("jsonrpc") != "2.0":
        return None
    method = data.get("method")
    if method is None:
        return "response" if "result" in data or "error" in data else "?"
    if not isinstance(method, str) or not _MCP_NAME_RE.fullmatch(method):
        return "?"
    if method in _MCP_NAMED_METHODS:
        params = data.get("params")
        name = params.get("name") if isinstance(params, dict) else None
        return f"{method}:{name if isinstance(name, str) and _MCP_NAME_RE.fullmatch(name) else '?'}"
    return method


def _emit(client_conn: connection.Client | None, entry: dict[str, Any]) -> None:
    """Writes an audit line; with the client address it gets the same `[ip:port]` prefix as mitmproxy's
    own connection log lines, so that both can be correlated."""
    peer = client_conn.peername if client_conn is not None else None
    audit.info(_logfmt(entry), extra={"client": peer} if peer else None)


def _json_response(status: int, payload: dict[str, Any], headers: dict[str, str] | None = None) -> http.Response:
    h = {"Content-Type": "application/json", "Cache-Control": "no-store"}
    h.update(headers or {})
    return http.Response.make(status, json.dumps(payload).encode() + b"\n", h)


class EgressPolicy:
    def __init__(self) -> None:
        self.policy: pe.Policy | None = None
        self.clients: dict[str, pe.Client] = {}
        self.credentials: dict[str, cred.CredentialProfile] = {}
        self._credential_files: list[str] = []
        self._mtimes: dict[str, int | None] = {}
        self._last_check = 0.0
        # Identity bound to a client connection after a successful CONNECT.
        self.identities: weakref.WeakKeyDictionary[connection.Client, pe.Client] = weakref.WeakKeyDictionary()
        # Client connections whose TLS SNI did not match the CONNECT target.
        self.sni_mismatch: weakref.WeakKeyDictionary[connection.Client, str] = weakref.WeakKeyDictionary()
        # Upstream (host, port) per client connection whose last allowed request came from a rule with
        # upstream_tls_verify: false. Read in tls_start_server (connection_strategy=lazy: after request()).
        self.unverified_upstream: weakref.WeakKeyDictionary[connection.Client, set[tuple[str, int]]] = (
            weakref.WeakKeyDictionary()
        )
        self.max_request_body: int | None = None
        # Hosts on the proxy's own machine (egress_local_hosts): direct connection, credentials also over HTTP.
        self.local_hosts: frozenset[str] = frozenset()

    # ------------------------------------------------------------------ options / loading

    def load(self, loader) -> None:
        loader.add_option("egress_policy", str, "/config/policy/policy.yaml", "Path to the egress policy YAML.")
        loader.add_option("egress_clients", str, "/config/clients/clients.yaml", "Path to the clients YAML.")
        loader.add_option(
            "egress_credentials",
            str,
            "/config/credentials/credentials.json",
            "Path to the local, exact-host credential profiles.",
        )
        loader.add_option(
            "egress_reload_interval_ms", int, 2000, "Milliseconds between policy file change checks (0 disables)."
        )
        loader.add_option(
            "egress_max_request_body",
            str,
            "10m",
            "Maximum request body size. Request bodies are always buffered completely so that JSON rules "
            "see the whole body; larger requests are rejected with 413. Responses are streamed and not limited.",
        )
        loader.add_option(
            "egress_log_query_values", bool, False, "Log query parameter values (default: only parameter names)."
        )
        loader.add_option(
            "egress_local_hosts",
            str,
            ",".join(cred.LOCAL_HOSTS),
            "Comma-separated exact host names of services on the proxy's host (e.g. a local model server). They "
            "are always connected directly, never through the upstream proxy, and credential profiles are also "
            "injected over plain HTTP, which does not leave the machine. Policy rules still decide (pin the port).",
        )

    def configure(self, updated: set[str]) -> None:
        if "egress_local_hosts" in updated:
            hosts = {cred.normalize_host(h.strip()) for h in ctx.options.egress_local_hosts.split(",") if h.strip()}
            invalid = sorted(h for h in hosts if not cred.HOST_RE.fullmatch(h))
            if invalid:
                raise exceptions.OptionsError(f"egress_local_hosts: invalid host names {invalid}")
            self.local_hosts = frozenset(hosts)
        if "egress_max_request_body" in updated:
            try:
                self.max_request_body = human.parse_size(ctx.options.egress_max_request_body)
            except ValueError as e:
                raise exceptions.OptionsError(f"egress_max_request_body: {e}") from e
        if updated & {"egress_policy", "egress_clients", "egress_credentials"}:
            try:
                self._load()
            except (OSError, pe.PolicyError, ValueError) as e:
                raise exceptions.OptionsError(f"egress policy: {e}") from e

    def _paths(self) -> list[str]:
        return [
            ctx.options.egress_policy,
            ctx.options.egress_clients,
            ctx.options.egress_credentials,
            *self._credential_files,
            # Included rule files: all YAML files of the policy directory, so that a new or fixed include
            # triggers a reload even after a failed load (the last valid policy does not list it yet).
            *(str(f) for f in sorted(Path(ctx.options.egress_policy).parent.glob("*.y*ml"))),
            *(str(f) for f in (self.policy.files if self.policy else [])),
            # Box policies (<boxes>/<box>/policy.yaml): a new box must trigger a reload, too.
            *(str(f) for d in (self.policy.box_dirs if self.policy else []) for f in sorted(d.glob("*/policy.y*ml"))),
            # Own rule files ({dir: <dir>}, ABOX_HOME/policy/): a new file must trigger a reload, too.
            *(str(f) for d in (self.policy.rule_dirs if self.policy else []) for f in sorted(d.glob("*.y*ml"))),
        ]

    def _snapshot(self) -> dict[str, int | None]:
        result = {}
        for path in self._paths():
            try:
                result[path] = os.stat(path).st_mtime_ns
            except FileNotFoundError:
                result[path] = None
        return result

    def _load(self) -> None:
        policy = pe.load_policy(ctx.options.egress_policy)
        clients = pe.load_clients(ctx.options.egress_clients)
        credentials, credential_files = cred.load_credentials(ctx.options.egress_credentials)
        self.policy, self.clients, self.credentials = policy, clients, credentials
        self._credential_files = credential_files[1:]
        self._mtimes = self._snapshot()
        logging.info(
            f"egress policy loaded: {len(policy.rules)} rules ({len(policy.files)} included files), "
            f"{len(clients)} clients, "
            f"{len(credentials)} credential profiles, default_action={policy.default_action}"
        )

    def _maybe_reload(self) -> None:
        interval = ctx.options.egress_reload_interval_ms / 1000
        now = time.monotonic()
        if interval <= 0 or now - self._last_check < interval:
            return
        self._last_check = now
        try:
            changed = self._snapshot() != self._mtimes
        except OSError as e:
            logging.error(f"egress policy: cannot stat policy files: {e}")
            return
        if changed:
            try:
                self._load()
            except (OSError, pe.PolicyError, ValueError) as e:
                # Keep the last valid policy; a broken file must not open or close everything.
                logging.error(f"egress policy reload failed, keeping previous policy: {e}")
                self._mtimes = self._snapshot()

    # ------------------------------------------------------------------ helpers

    def _authenticate(self, flow: http.HTTPFlow) -> pe.Client | None:
        creds = _parse_basic(flow.request.headers.get("Proxy-Authorization", ""))
        if not creds:
            return None
        client = self.clients.get(creds[0])
        if client is None or client.disabled or not client.verify(creds[1]):
            return None
        peer = flow.client_conn.peername[0] if flow.client_conn.peername else None
        if not client.source_allowed(peer):
            return None
        return client

    def _auth_required(self, flow: http.HTTPFlow, phase: str) -> None:
        user = (_parse_basic(flow.request.headers.get("Proxy-Authorization", "")) or ("", ""))[0]
        self._audit(flow, "unauth", None, phase=phase, user=user or None)
        flow.response = _json_response(
            407,
            {"error": "proxy_authentication_required"},
            {"Proxy-Authenticate": f'Basic realm="{REALM}"'},
        )

    def _too_large(self, flow: http.HTTPFlow, client: pe.Client | None, size: int) -> None:
        self._audit(flow, "deny", client, phase="request", rule="<body-size>", reason=f"request body {size} bytes")
        flow.response = _json_response(
            413, {"error": "request_body_too_large", "limit": ctx.options.egress_max_request_body}
        )

    def _deny(self, flow: http.HTTPFlow, decision: pe.Decision, client: pe.Client | None, phase: str) -> None:
        self._audit(
            flow, "deny", client, phase=phase, rule=decision.rule, reason=decision.reason,
            mcp=flow.metadata.get("egress_mcp"),
        )
        flow.response = _json_response(
            403,
            {"error": "egress_policy_denied", "rule": decision.rule, "reason": decision.reason},
            {"X-Egress-Policy": f"deny; rule={decision.rule}"},
        )

    def _audit(self, flow: http.HTTPFlow | None, decision: str, client: pe.Client | None, **extra: Any) -> None:
        entry: dict[str, Any] = {"dec": decision}
        if client:
            entry["clt"] = client.name
        if flow is not None:
            entry["request"] = _request_line(flow.request)
        if extra.get("phase") == "connect":
            del extra["phase"]  # already evident from the CONNECT request line
        if extra.get("rule") == "<default>":
            extra.pop("reason", None)  # the default rule's reason only repeats "no rule matched"
        entry.update({k: v for k, v in extra.items() if v not in (None, "")})
        _emit(flow.client_conn if flow is not None else None, entry)

    def _host_header_mismatch(self, flow: http.HTTPFlow) -> str | None:
        host_header = flow.request.host_header
        if not host_header:
            return None
        if _host_only(host_header).rstrip(".") != flow.request.host.lower().rstrip("."):
            return f"Host header {host_header!r} does not match target {flow.request.host!r}"
        return None

    # ------------------------------------------------------------------ hooks

    def http_connect(self, flow: http.HTTPFlow) -> None:
        self._maybe_reload()
        client = self._authenticate(flow)
        if client is None:
            return self._auth_required(flow, "connect")
        assert self.policy is not None
        decision = self.policy.evaluate_connect(client.name, client.groups, flow.request.host, flow.request.port)
        if not decision.allowed:
            return self._deny(flow, decision, client, "connect")
        self.identities[flow.client_conn] = client
        flow.metadata["egress_client"] = client.name
        tls_mode = "passthrough" if decision.action == pe.PASSTHROUGH else "inspect"
        self._audit(flow, "allow", client, rule=decision.rule, tls=tls_mode)

    def tls_clienthello(self, data: tls.ClientHelloData) -> None:
        client_conn = data.context.client
        client = self.identities.get(client_conn)
        if client is None or self.policy is None or not data.context.server.address:
            return
        host, port = data.context.server.address
        sni = data.client_hello.sni
        if sni and sni.lower().rstrip(".") != str(host).lower().rstrip("."):
            # Prevent domain fronting via SNI; the connection is intercepted and every request denied.
            self.sni_mismatch[client_conn] = sni
            return
        decision = self.policy.evaluate_connect(client.name, client.groups, host, port)
        if decision.action == pe.PASSTHROUGH:
            data.ignore_connection = True

    def tls_start_server(self, data: tls.TlsData) -> None:
        # Only the TLS session to the target itself, never one to an upstream proxy (data.conn is then the proxy).
        if data.conn is not data.context.server or data.ssl_conn is not None or not data.conn.address:
            return
        host, port = data.conn.address
        if (str(host).lower().rstrip("."), port) not in self.unverified_upstream.get(data.context.client, ()):
            return
        # Script addons run before mitmproxy's TlsConfig: let it build the connection (VERIFY_PEER, SNI,
        # ALPN, CA bundle) and only switch off certificate verification afterwards. TlsConfig then skips it.
        tlsconfig = ctx.master.addons.get("tlsconfig")
        if tlsconfig is None:
            logging.error("egress: tlsconfig addon not found, upstream TLS stays verified")
            return
        tlsconfig.tls_start_server(data)
        if data.ssl_conn is not None:
            data.ssl_conn.set_verify(SSL.VERIFY_NONE)

    def requestheaders(self, flow: http.HTTPFlow) -> None:
        if flow.request.method == "CONNECT":
            return
        client = self.identities.get(flow.client_conn)
        if client is None:
            # Plain HTTP request sent directly to the proxy (absolute-form URL).
            self._maybe_reload()
            client = self._authenticate(flow)
            if client is None:
                return self._auth_required(flow, "request")
        flow.metadata["egress_client"] = client.name
        flow.request.headers.pop("Proxy-Authorization", None)
        # Reject early if the announced size is too large (chunked bodies are checked in request()).
        try:
            announced = int(flow.request.headers.get("Content-Length", "0"))
        except ValueError:
            announced = 0
        if self.max_request_body is not None and announced > self.max_request_body:
            return self._too_large(flow, client, announced)

    def request(self, flow: http.HTTPFlow) -> None:
        if flow.response is not None or flow.request.method == "CONNECT":
            return
        self._maybe_reload()
        assert self.policy is not None
        client = self.clients.get(flow.metadata.get("egress_client", ""))
        if client is None or client.disabled:
            return self._auth_required(flow, "request")
        if sni := self.sni_mismatch.get(flow.client_conn):
            return self._deny(flow, pe.Decision(pe.DENY, "<sni-check>", f"TLS SNI {sni!r} does not match target"), client, "request")
        if reason := self._host_header_mismatch(flow):
            return self._deny(flow, pe.Decision(pe.DENY, "<host-check>", reason), client, "request")

        raw_size = len(flow.request.raw_content or b"")
        if self.max_request_body is not None and raw_size > self.max_request_body:
            return self._too_large(flow, client, raw_size)
        try:
            body = flow.request.get_content(strict=True)
        except ValueError:
            body = None  # undecodable Content-Encoding: JSON conditions cannot match
        req = flow.request
        flow.metadata["egress_mcp"] = _mcp_summary(req.headers, body)
        decision = self.policy.evaluate(
            pe.Request(
                client=client.name,
                groups=client.groups,
                method=req.method,
                scheme=req.scheme,
                host=req.host,
                port=req.port,
                path=req.path,
                query=list(req.query.items(multi=True)),
                headers=list(req.headers.items(multi=True)),
                body=body,
            )
        )
        if not decision.allowed:
            return self._deny(flow, decision, client, "request")
        unverified = req.scheme == "https" and not decision.upstream_tls_verify
        target = (req.host.lower().rstrip("."), req.port)
        if unverified:
            self.unverified_upstream.setdefault(flow.client_conn, set()).add(target)
            flow.metadata["egress_tls"] = "noverify"
        elif target in self.unverified_upstream.get(flow.client_conn, ()):
            self.unverified_upstream[flow.client_conn].discard(target)
        local = cred.normalize_host(req.host) in self.local_hosts
        if local:
            # A service on the proxy's host: never through the upstream proxy (it cannot reach or resolve it).
            flow.server_conn.via = None
        profile = self.credentials.get(cred.normalize_host(req.host))
        if (
            (req.scheme == "https" or local)
            and not unverified  # never hand credentials to an unauthenticated server
            and profile
            and profile.authorizes(client.name, client.groups, req.host)
        ):
            for name, value in profile.headers.items():
                req.headers[name] = value
            flow.metadata["egress_credential_profile"] = profile.host
            flow.metadata["egress_credential_types"] = ",".join(cred.credential_kinds(profile.headers))
        # Logged when the request is finished (response() / error()), with status, duration and size.
        flow.metadata["egress_allow"] = (client, decision.rule)

    def responseheaders(self, flow: http.HTTPFlow) -> None:
        # Responses are never inspected: stream them (large downloads, SSE/LLM token streaming),
        # counting the bytes for the audit log.
        if flow.response is not None:
            if flow.metadata.pop("egress_credential_profile", None) is not None:
                flow.response.headers.pop("set-cookie", None)
            flow.metadata["egress_bytes"] = 0

            def count(chunk: bytes) -> bytes:
                flow.metadata["egress_bytes"] += len(chunk)
                return chunk

            flow.response.stream = count

    def response(self, flow: http.HTTPFlow) -> None:
        self._audit_allowed(flow)

    def error(self, flow: http.HTTPFlow) -> None:
        self._audit_allowed(flow)

    def _audit_allowed(self, flow: http.HTTPFlow) -> None:
        allowed = flow.metadata.pop("egress_allow", None)
        if allowed is None:
            return
        client, rule = allowed
        end = (flow.response and flow.response.timestamp_end) or time.time()
        self._audit(
            flow,
            "allow",
            client,
            rule=rule,
            mcp=flow.metadata.get("egress_mcp"),
            tls=flow.metadata.get("egress_tls"),
            stat=flow.response.status_code if flow.response else None,
            dur=f"{end - flow.request.timestamp_start:.3f}s",
            b=flow.metadata.get("egress_bytes"),
            cred=flow.metadata.get("egress_credential_types"),
            error=flow.error.msg if flow.error else None,
        )

    def tcp_start(self, flow: tcp.TCPFlow) -> None:
        # Non-HTTP payloads inside a CONNECT tunnel are not inspectable -> block.
        client = self.identities.get(flow.client_conn)
        _emit(
            flow.client_conn,
            {
                "dec": "deny",
                "clt": client.name if client else None,
                "phase": "tcp",
                "server": ":".join(map(str, flow.server_conn.address or ())),
                "reason": "non-HTTP traffic is not allowed (use a passthrough rule)",
            },
        )
        flow.kill()


addons = [EgressPolicy()]
