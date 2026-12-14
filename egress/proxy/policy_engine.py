"""Egress policy engine: client authentication and request policy evaluation.

Pure Python (only depends on ruamel.yaml, which ships with mitmproxy), so it can be
unit-tested and used by the CLI without a running proxy.
"""

from __future__ import annotations

import fnmatch
import hashlib
import hmac
import ipaddress
import json
import math
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import unquote

from ruamel.yaml import YAML

ALLOW = "allow"
DENY = "deny"
PASSTHROUGH = "passthrough"
ACTIONS = (ALLOW, DENY, PASSTHROUGH)

DEFAULT_PORTS = (80, 443)

CLIENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SSH_KEY_RE = re.compile(
    r"^(ssh-ed25519|ecdsa-sha2-nistp(?:256|384|521)|ssh-rsa|sk-ssh-ed25519@openssh\.com|"
    r"sk-ecdsa-sha2-nistp256@openssh\.com) ([A-Za-z0-9+/]+={0,3})(?: [^\r\n]*)?$"
)

CONNECT_KEYS = {"hosts", "ports"}
REQUEST_KEYS = {"schemes", "methods", "paths", "path_regex", "query", "query_strict", "headers", "json"}
RULE_KEYS = {"name", "description", "clients", "groups", "match", "action", "upstream_tls_verify"}
# upstream_tls_verify: false needs literal hosts (no glob, wildcard or regex), e.g. a LAN device.
LITERAL_HOST_RE = re.compile(r"^[a-z0-9][a-z0-9.:_-]*$")
INCLUDE_KEYS = {"file", "box", "groups", "optional"}
# Include entry {boxes: <dir>}: <dir>/<box>/policy.yaml of every box, each scoped to that box (box: <box>).
BOXES_DIR_RE = re.compile(r"^(\.\./)?[A-Za-z0-9][A-Za-z0-9._-]*$")
BOX_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
BOX_POLICY_FILE = "policy.yaml"
# Include entry {dir: <dir>}: every <name>.yaml directly in <dir> (sorted by name), rules as written. For the
# operator's own rules (ABOX_HOME/policy/); a missing directory includes nothing. Same path rule as boxes.
INCLUDE_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.ya?ml$")

OPERATORS = {
    "equals", "not_equals", "in", "not_in", "regex", "not_regex", "glob", "prefix",
    "contains", "present", "optional", "lt", "lte", "gt", "gte", "type", "max_length", "match",
}
JSON_TYPES = {"string", "number", "integer", "boolean", "null", "object", "array"}


class PolicyError(ValueError):
    pass


class DuplicateKeyError(ValueError):
    pass


# --------------------------------------------------------------------------- tokens


def hash_token(token: str) -> str:
    # Tokens are 256-bit random values, so a fast hash is sufficient (no password stretching needed).
    return "sha256:" + hashlib.sha256(token.encode()).hexdigest()


def generate_token() -> str:
    return secrets.token_urlsafe(32)


# --------------------------------------------------------------------------- clients


@dataclass(frozen=True)
class Client:
    name: str
    token_hash: str
    groups: frozenset[str] = frozenset()
    source_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()
    disabled: bool = False
    # Public keys for the git SSH broker, normalized to "<type> <base64>" (no comment).
    ssh_keys: tuple[str, ...] = ()

    def verify(self, token: str) -> bool:
        return hmac.compare_digest(hash_token(token), self.token_hash)

    def source_allowed(self, ip: str | None) -> bool:
        if not self.source_networks:
            return True
        if not ip:
            return False
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return any(addr in net for net in self.source_networks)


def parse_clients(data: Any) -> dict[str, Client]:
    if data is None:
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("clients", {}), dict):
        raise PolicyError("clients file must be a mapping with a 'clients' mapping")
    clients: dict[str, Client] = {}
    seen_keys: dict[str, str] = {}
    for name, spec in (data.get("clients") or {}).items():
        name = str(name)
        if not CLIENT_NAME_RE.match(name):
            raise PolicyError(f"client {name!r}: invalid name (allowed: {CLIENT_NAME_RE.pattern})")
        if not isinstance(spec, dict):
            raise PolicyError(f"client {name!r}: must be a mapping")
        unknown = set(spec) - {"token_hash", "groups", "source_cidrs", "disabled", "description", "ssh_keys"}
        if unknown:
            raise PolicyError(f"client {name!r}: unknown keys {sorted(unknown)}")
        token_hash = str(spec.get("token_hash", ""))
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", token_hash):
            raise PolicyError(f"client {name!r}: token_hash must be 'sha256:<64 hex>'")
        try:
            nets = tuple(ipaddress.ip_network(str(c), strict=False) for c in spec.get("source_cidrs") or [])
        except ValueError as e:
            raise PolicyError(f"client {name!r}: invalid source_cidrs: {e}") from None
        ssh_keys = []
        for key in spec.get("ssh_keys") or []:
            normalized = normalize_ssh_key(str(key))
            if normalized is None:
                raise PolicyError(f"client {name!r}: invalid ssh key {str(key)[:40]!r}")
            if normalized in seen_keys:
                raise PolicyError(f"client {name!r}: ssh key already used by client {seen_keys[normalized]!r}")
            seen_keys[normalized] = name
            ssh_keys.append(normalized)
        clients[name] = Client(
            name=name,
            token_hash=token_hash,
            groups=frozenset(str(g) for g in spec.get("groups") or []),
            source_networks=nets,
            disabled=bool(spec.get("disabled", False)),
            ssh_keys=tuple(ssh_keys),
        )
    return clients


def normalize_ssh_key(key: str) -> str | None:
    m = SSH_KEY_RE.match(key.strip())
    return f"{m.group(1)} {m.group(2)}" if m else None


# --------------------------------------------------------------------------- request model

_NO_JSON = object()


@dataclass
class Request:
    client: str
    method: str
    scheme: str
    host: str
    port: int
    path: str = "/"
    query: list[tuple[str, str]] = field(default_factory=list)
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytes | None = None
    groups: frozenset[str] = frozenset()

    _json_cache: Any = field(default=_NO_JSON, init=False, repr=False)
    _json_parsed: bool = field(default=False, init=False, repr=False)

    def json_body(self) -> tuple[bool, Any]:
        """Returns (ok, value). Bodies with duplicate keys are rejected to avoid parser-differential bypasses."""
        if not self._json_parsed:
            self._json_parsed = True
            if self.body:
                try:
                    self._json_cache = json.loads(self.body, object_pairs_hook=_no_duplicates)
                except (ValueError, UnicodeDecodeError, RecursionError):
                    self._json_cache = _NO_JSON
        return (self._json_cache is not _NO_JSON, self._json_cache)


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    d: dict[str, Any] = {}
    for k, v in pairs:
        if k in d:
            raise DuplicateKeyError(f"duplicate JSON key {k!r}")
        d[k] = v
    return d


def normalize_path(raw_path: str) -> str:
    """Percent-decode, collapse duplicate slashes and resolve dot segments.

    Matching on the canonical form prevents bypasses like '/a/%2e%2e/b' or '/a//../b'.
    """
    path = raw_path.split("?", 1)[0].split("#", 1)[0]
    path = unquote(path).replace("\\", "/")
    out: list[str] = []
    for seg in path.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if out:
                out.pop()
            continue
        out.append(seg)
    trailing = "/" if path.endswith("/") and out else ""
    return "/" + "/".join(out) + trailing


# --------------------------------------------------------------------------- patterns


def _glob_regex(pattern: str, sep: str) -> re.Pattern[str]:
    """'**' matches anything, '*' matches within one segment, '?' one char (not sep)."""
    s = re.escape(sep)
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append(f"[^{s}]*")
            i += 1
        elif pattern[i] == "?":
            out.append(f"[^{s}]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out), re.DOTALL)


def _regex(pattern: str, where: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern, re.DOTALL)
    except re.error as e:
        raise PolicyError(f"{where}: invalid regex {pattern!r}: {e}") from None


def _compile_host(pattern: str, where: str) -> re.Pattern[str]:
    p = pattern.strip().lower().rstrip(".")
    if p.startswith("~"):
        return _regex(p[1:], where)
    if p.startswith("*."):
        # '*.example.com' matches any subdomain depth, but not the apex.
        return re.compile(r"(?:[^.]+\.)+" + re.escape(p[2:]))
    return _glob_regex(p, ".")


def _compile_path(pattern: str, where: str) -> re.Pattern[str]:
    if pattern.startswith("~"):
        return _regex(pattern[1:], where)
    return _glob_regex(pattern, "/")


# --------------------------------------------------------------------------- value matchers


def _json_type(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "unknown"


def _to_str(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return ""
    return str(v)


def _eq(a: Any, b: Any, as_string: bool) -> bool:
    if as_string:
        return str(a) == _to_str(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            f = float(v.strip())
        except ValueError:
            return None
        return f if math.isfinite(f) else None
    return None


class ValueMatcher:
    """Matches a list of extracted values (query values, header values, JSON path results).

    Shorthand: a scalar means 'equals', a list means 'in'.
    """

    def __init__(self, spec: Any, where: str, as_string: bool):
        self.as_string = as_string
        if not isinstance(spec, dict):
            spec = {"in": list(spec)} if isinstance(spec, list) else {"equals": spec}
        unknown = set(spec) - OPERATORS
        if unknown:
            raise PolicyError(f"{where}: unknown operators {sorted(unknown)}")
        self.spec = dict(spec)
        self.quantifier = self.spec.pop("match", "all")
        if self.quantifier not in ("all", "any"):
            raise PolicyError(f"{where}: 'match' must be 'all' or 'any'")
        self.present = self.spec.pop("present", None)
        if self.present is not None and not isinstance(self.present, bool):
            raise PolicyError(f"{where}: 'present' must be true or false")
        self.optional = self.spec.pop("optional", False)
        if not isinstance(self.optional, bool) or (self.optional and self.present is not None):
            raise PolicyError(f"{where}: 'optional' must be a boolean and cannot be combined with 'present'")
        for key in ("in", "not_in"):
            if key in self.spec and not isinstance(self.spec[key], list):
                raise PolicyError(f"{where}: '{key}' must be a list")
        self.regex = {k: _regex(str(self.spec[k]), where) for k in ("regex", "not_regex") if k in self.spec}
        self.glob = re.compile(fnmatch.translate(str(self.spec["glob"]))) if "glob" in self.spec else None
        for key in ("lt", "lte", "gt", "gte", "max_length"):
            if key in self.spec and _num(self.spec[key]) is None:
                raise PolicyError(f"{where}: '{key}' must be a number")
        if "type" in self.spec and self.spec["type"] not in JSON_TYPES:
            raise PolicyError(f"{where}: 'type' must be one of {sorted(JSON_TYPES)}")

    def matches(self, values: list[Any]) -> bool:
        if self.present is False:
            return not values
        if not values:
            return self.optional
        if not self.spec:
            return True
        check = all if self.quantifier == "all" else any
        return check(self._match_one(v) for v in values)

    def _match_one(self, v: Any) -> bool:
        s = self.spec
        if "equals" in s and not _eq(v, s["equals"], self.as_string):
            return False
        if "not_equals" in s and _eq(v, s["not_equals"], self.as_string):
            return False
        if "in" in s and not any(_eq(v, x, self.as_string) for x in s["in"]):
            return False
        if "not_in" in s and any(_eq(v, x, self.as_string) for x in s["not_in"]):
            return False
        if "regex" in s and not (isinstance(v, str) and self.regex["regex"].fullmatch(v)):
            return False
        if "not_regex" in s and isinstance(v, str) and self.regex["not_regex"].search(v):
            return False
        if self.glob and not (isinstance(v, str) and self.glob.match(v)):
            return False
        if "prefix" in s and not (isinstance(v, str) and v.startswith(str(s["prefix"]))):
            return False
        if "contains" in s:
            needle = s["contains"]
            if isinstance(v, str):
                if _to_str(needle) not in v:
                    return False
            elif isinstance(v, list):
                if not any(_eq(x, needle, False) for x in v):
                    return False
            else:
                return False
        for op, cmp in (("lt", float.__lt__), ("lte", float.__le__), ("gt", float.__gt__), ("gte", float.__ge__)):
            if op in s:
                # Query/header values are strings and may be numeric; JSON strings are never treated as numbers.
                n = _num(v) if self.as_string or not isinstance(v, str) else None
                if n is None or not cmp(n, float(s[op])):
                    return False
        if "max_length" in s:
            if not isinstance(v, (str, list, dict)) or len(v) > int(s["max_length"]):
                return False
        if "type" in s:
            t, want = _json_type(v), s["type"]
            if not (t == want or (want == "number" and t == "integer")):
                return False
        return True


# --------------------------------------------------------------------------- JSON paths

_PATH_TOKEN_RE = re.compile(r'\.?([A-Za-z_$][A-Za-z0-9_$-]*|\*)|\[(\*|-?\d+|"(?:[^"\\]|\\.)*"|\'[^\']*\')\]')


def parse_json_path(path: str) -> list[str | int]:
    """Parses 'a.b[0].c', 'messages[*].role', '["key.with.dots"]', with optional leading '$'."""
    p = path.strip()
    if p.startswith("$"):
        p = p[1:]
    if not p:
        return []
    tokens: list[str | int] = []
    pos = 0
    while pos < len(p):
        m = _PATH_TOKEN_RE.match(p, pos)
        if not m or m.end() == pos:
            raise PolicyError(f"invalid JSON path {path!r} at position {pos}")
        if m.group(1) is not None:
            tokens.append(m.group(1))
        else:
            t = m.group(2)
            if t == "*":
                tokens.append("*")
            elif t[0] == '"':
                tokens.append(json.loads(t))
            elif t[0] == "'":
                tokens.append(t[1:-1])
            else:
                tokens.append(int(t))
        pos = m.end()
    return tokens


def resolve_json_path(doc: Any, tokens: list[str | int]) -> list[Any]:
    current = [doc]
    for tok in tokens:
        nxt: list[Any] = []
        for node in current:
            if tok == "*":
                if isinstance(node, list):
                    nxt.extend(node)
                elif isinstance(node, dict):
                    nxt.extend(node.values())
            elif isinstance(tok, int):
                if isinstance(node, list) and -len(node) <= tok < len(node):
                    nxt.append(node[tok])
            elif isinstance(node, dict) and tok in node:
                nxt.append(node[tok])
        current = nxt
    return current


# --------------------------------------------------------------------------- rules


@dataclass
class Decision:
    action: str
    rule: str
    reason: str = ""
    # False: the proxy does not verify the upstream TLS certificate (rule option upstream_tls_verify).
    upstream_tls_verify: bool = True

    @property
    def allowed(self) -> bool:
        return self.action in (ALLOW, PASSTHROUGH)


def _as_list(v: Any) -> list[Any]:
    if v is None:
        return []
    return list(v) if isinstance(v, (list, tuple, set, frozenset)) else [v]


@dataclass(frozen=True)
class Scope:
    """Restriction of all rules of an included file, on top of the rules' own clients/groups.

    box:    only the identities of that box: "<box>.<suffix>" (system, docker, <agent>, shell, vscode)
    groups: only clients in at least one of these groups
    """

    box: str | None = None
    groups: frozenset[str] = frozenset()

    def allows(self, client: str, groups: frozenset[str]) -> bool:
        if self.box is not None and not client.startswith(self.box + "."):
            return False
        return not self.groups or bool(self.groups & groups)

    def __str__(self) -> str:
        parts = ([f"box={self.box}"] if self.box else []) + ([f"groups={sorted(self.groups)}"] if self.groups else [])
        return ", ".join(parts)


class Rule:
    def __init__(self, spec: Any, index: int, source: str = "", scope: Scope | None = None):
        if not isinstance(spec, dict):
            raise PolicyError(f"{source + ': ' if source else ''}rule #{index}: must be a mapping")
        self.name = str(spec.get("name") or f"rule-{index}")
        self.source = source
        self.scope = scope
        where = f"{source + ': ' if source else ''}rule {self.name!r}"
        unknown = set(spec) - RULE_KEYS
        if unknown:
            raise PolicyError(f"{where}: unknown keys {sorted(unknown)}")
        self.action = spec.get("action")
        if self.action not in ACTIONS:
            raise PolicyError(f"{where}: action must be one of {ACTIONS}")
        self.clients = frozenset(str(c) for c in _as_list(spec.get("clients")))
        self.groups = frozenset(str(g) for g in _as_list(spec.get("groups")))
        match = spec.get("match") or {}
        if not isinstance(match, dict):
            raise PolicyError(f"{where}: match must be a mapping")
        unknown = set(match) - CONNECT_KEYS - REQUEST_KEYS
        if unknown:
            raise PolicyError(f"{where}: unknown match keys {sorted(unknown)}")
        self.request_level = bool(set(match) & REQUEST_KEYS)
        if self.action == PASSTHROUGH and self.request_level:
            raise PolicyError(f"{where}: passthrough rules may only match clients, groups, hosts and ports")

        self.hosts = [_compile_host(str(h), where) for h in _as_list(match.get("hosts"))]
        self.upstream_tls_verify = spec.get("upstream_tls_verify", True)
        if not isinstance(self.upstream_tls_verify, bool):
            raise PolicyError(f"{where}: upstream_tls_verify must be true or false")
        if not self.upstream_tls_verify:
            if self.action != ALLOW:
                raise PolicyError(f"{where}: upstream_tls_verify: false is only allowed with action: allow")
            hosts = [str(h).strip().lower().rstrip(".") for h in _as_list(match.get("hosts"))]
            if not hosts or not all(LITERAL_HOST_RE.match(h) for h in hosts):
                raise PolicyError(f"{where}: upstream_tls_verify: false needs match.hosts with exact host names or IPs")
        ports = match.get("ports", list(DEFAULT_PORTS))
        try:
            self.ports = None if ports in ("*", "any") else frozenset(int(p) for p in _as_list(ports))
        except (TypeError, ValueError):
            raise PolicyError(f"{where}: ports must be a list of integers or '*'") from None
        self.schemes = frozenset(str(s).lower() for s in _as_list(match.get("schemes")))
        self.methods = frozenset(str(m).upper() for m in _as_list(match.get("methods")))
        self.paths = [_compile_path(str(p), where) for p in _as_list(match.get("paths"))]
        self.path_regex = _regex(str(match["path_regex"]), where) if match.get("path_regex") else None
        for key in ("query", "headers", "json"):
            if not isinstance(match.get(key) or {}, dict):
                raise PolicyError(f"{where}: {key} must be a mapping")
        self.query = {
            str(k): ValueMatcher(v, f"{where} query.{k}", as_string=True)
            for k, v in (match.get("query") or {}).items()
        }
        self.query_strict = bool(match.get("query_strict", False))
        self.headers = {
            str(k).lower(): ValueMatcher(v, f"{where} headers.{k}", as_string=True)
            for k, v in (match.get("headers") or {}).items()
        }
        self.json = [
            (parse_json_path(str(k)), ValueMatcher(v, f"{where} json.{k}", as_string=False))
            for k, v in (match.get("json") or {}).items()
        ]

    def applies_to(self, client: str, groups: frozenset[str]) -> bool:
        if self.scope is not None and not self.scope.allows(client, groups):
            return False
        if not self.clients and not self.groups:
            return True
        return client in self.clients or bool(self.groups & groups)

    def matches_connect(self, host: str, port: int) -> bool:
        host = host.lower().rstrip(".")
        if self.hosts and not any(h.fullmatch(host) for h in self.hosts):
            return False
        if self.ports is not None and port not in self.ports:
            return False
        return True

    def matches_request(self, req: Request) -> bool:
        if self.schemes and req.scheme.lower() not in self.schemes:
            return False
        if self.methods and req.method.upper() not in self.methods:
            return False
        if self.paths or self.path_regex:
            path = normalize_path(req.path)
            if self.paths and not any(p.fullmatch(path) for p in self.paths):
                return False
            if self.path_regex and not self.path_regex.fullmatch(path):
                return False
        if self.query or self.query_strict:
            if self.query_strict and any(k not in self.query for k, _ in req.query):
                return False
            for key, matcher in self.query.items():
                if not matcher.matches([v for k, v in req.query if k == key]):
                    return False
        for name, matcher in self.headers.items():
            if not matcher.matches([v for k, v in req.headers if k.lower() == name]):
                return False
        if self.json:
            ok, doc = req.json_body()
            if not ok:
                return False
            for tokens, matcher in self.json:
                if not matcher.matches(resolve_json_path(doc, tokens)):
                    return False
        return True


def _parse_include(spec: Any, index: int) -> tuple[str, Scope | None, bool]:
    if isinstance(spec, str):
        spec = {"file": spec}
    if not isinstance(spec, dict):
        raise PolicyError(f"include #{index}: must be a file name or a mapping")
    unknown = set(spec) - INCLUDE_KEYS
    if unknown:
        raise PolicyError(f"include #{index}: unknown keys {sorted(unknown)}")
    name = str(spec.get("file") or "")
    if not INCLUDE_FILE_RE.match(name):
        raise PolicyError(f"include #{index}: file must be a .yaml file name in the policy directory, got {name!r}")
    box = spec.get("box")
    if box is not None and not CLIENT_NAME_RE.match(str(box)):
        raise PolicyError(f"include {name!r}: invalid box name {box!r}")
    groups = frozenset(str(g) for g in _as_list(spec.get("groups")))
    scope = Scope(None if box is None else str(box), groups) if box is not None or groups else None
    return name, scope, bool(spec.get("optional", False))


class Policy:
    """A policy file with `rules` and/or an ordered `include` list of rule files (same directory).

    Order of evaluation: the file's own rules, then the included files in list order. First match wins.
    Included files contain only `rules`; an include entry may restrict them with `box` and/or `groups`.
    """

    def __init__(self, data: Any, base_dir: str | Path | None = None):
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise PolicyError("policy file must be a mapping")
        unknown = set(data) - {"default_action", "rules", "include"}
        if unknown:
            raise PolicyError(f"policy: unknown top-level keys {sorted(unknown)}")
        self.default_action = data.get("default_action", DENY)
        if self.default_action not in (ALLOW, DENY):
            raise PolicyError("default_action must be 'allow' or 'deny'")
        self.rules = self._parse_rules(data.get("rules"), "")
        # Included files (also the missing optional ones), watched for hot reload, with their display names.
        self.files: list[Path] = []
        self.labels: dict[Path, str] = {}
        # Directories of {boxes: <dir>} entries: new <dir>/<box>/policy.yaml files must trigger a reload, too.
        self.box_dirs: list[Path] = []
        # Directories of {dir: <dir>} entries: new <dir>/<name>.yaml files must trigger a reload, too.
        self.rule_dirs: list[Path] = []
        includes = data.get("include") or []
        if not isinstance(includes, list):
            raise PolicyError("include must be a list")
        if includes and base_dir is None:
            raise PolicyError("include needs the policy file's directory")
        seen: set[str] = set()
        for i, spec in enumerate(includes, start=1):
            if isinstance(spec, dict) and "boxes" in spec:
                for name, path, scope in self._box_includes(spec, i, Path(base_dir)):
                    if name in seen:
                        raise PolicyError(f"include {name!r}: listed twice")
                    seen.add(name)
                    self._include(name, path, scope, optional=True)
                continue
            if isinstance(spec, dict) and "dir" in spec:
                for name, path in self._dir_includes(spec, i, Path(base_dir)):
                    if name in seen:
                        raise PolicyError(f"include {name!r}: listed twice")
                    seen.add(name)
                    self._include(name, path, None, optional=True)
                continue
            name, scope, optional = _parse_include(spec, i)
            if name in seen:
                raise PolicyError(f"include {name!r}: listed twice")
            seen.add(name)
            self._include(name, Path(base_dir) / name, scope, optional)
        names = [r.name for r in self.rules]
        dupes = {n for n in names if names.count(n) > 1}
        if dupes:
            raise PolicyError(f"duplicate rule names: {sorted(dupes)}")

    def _include(self, name: str, path: Path, scope: Scope | None, optional: bool) -> None:
        self.files.append(path)
        self.labels[path] = name
        if optional and not path.exists():
            return
        sub = load_yaml(path)
        if sub is None:
            sub = {}
        if not isinstance(sub, dict) or set(sub) - {"rules"}:
            raise PolicyError(f"{name}: an included file may only contain 'rules'")
        self.rules += self._parse_rules(sub.get("rules"), name, scope)

    def _box_includes(self, spec: dict, index: int, base_dir: Path) -> list[tuple[str, Path, Scope]]:
        """{boxes: <dir>}: one include per box directory <dir>/<box>/ with a policy.yaml, scope box=<box>.
        The box name comes from the directory, so a box policy can never apply to another box."""
        unknown = set(spec) - {"boxes"}
        if unknown:
            raise PolicyError(f"include #{index}: 'boxes' takes no other keys, got {sorted(unknown)}")
        rel = str(spec.get("boxes") or "")
        if not BOXES_DIR_RE.match(rel):
            raise PolicyError(f"include #{index}: boxes must be a directory next to or below the policy directory, got {rel!r}")
        root = base_dir / rel
        self.box_dirs.append(root)
        result = []
        for box_dir in sorted(root.iterdir()) if root.is_dir() else []:
            path = box_dir / BOX_POLICY_FILE
            if box_dir.is_dir() and BOX_NAME_RE.match(box_dir.name) and path.is_file():
                result.append((f"{box_dir.name}/{BOX_POLICY_FILE}", path, Scope(box_dir.name)))
        return result

    def _dir_includes(self, spec: dict, index: int, base_dir: Path) -> list[tuple[str, Path]]:
        """{dir: <dir>}: one include per <dir>/<name>.yaml (not starting with '_' or '.'), sorted by name."""
        unknown = set(spec) - {"dir"}
        if unknown:
            raise PolicyError(f"include #{index}: 'dir' takes no other keys, got {sorted(unknown)}")
        rel = str(spec.get("dir") or "")
        if not BOXES_DIR_RE.match(rel):
            raise PolicyError(f"include #{index}: dir must be a directory next to or below the policy directory, got {rel!r}")
        root = base_dir / rel
        self.rule_dirs.append(root)
        label = Path(rel).name
        return [
            (f"{label}/{f.name}", f)
            for f in (sorted(root.iterdir()) if root.is_dir() else [])
            if f.is_file() and INCLUDE_FILE_RE.match(f.name)
        ]

    @staticmethod
    def _parse_rules(specs: Any, source: str, scope: Scope | None = None) -> list[Rule]:
        if specs is None:
            return []
        if not isinstance(specs, list):
            raise PolicyError(f"{source + ': ' if source else ''}rules must be a list")
        return [Rule(r, i, source, scope) for i, r in enumerate(specs, start=1)]

    def _candidates(self, client: str, groups: frozenset[str], host: str, port: int) -> Iterable[Rule]:
        for rule in self.rules:
            if rule.applies_to(client, groups) and rule.matches_connect(host, port):
                yield rule

    def evaluate_connect(self, client: str, groups: frozenset[str], host: str, port: int) -> Decision:
        """Decision at CONNECT time (before TLS). 'allow' means: intercept and decide per request."""
        for rule in self._candidates(client, groups, host, port):
            if not rule.request_level:
                return Decision(rule.action, rule.name)
            if rule.action == ALLOW:
                return Decision(ALLOW, rule.name, "request-level rules apply")
        if self.default_action == ALLOW:
            return Decision(ALLOW, "<default>")
        return Decision(DENY, "<default>", "no rule allows this host for this client")

    def evaluate(self, req: Request) -> Decision:
        """First matching rule wins."""
        for rule in self._candidates(req.client, req.groups, req.host, req.port):
            if rule.matches_request(req):
                return Decision(
                    ALLOW if rule.action == PASSTHROUGH else rule.action,
                    rule.name,
                    upstream_tls_verify=rule.upstream_tls_verify,
                )
        return Decision(self.default_action, "<default>", "no rule matched")


# --------------------------------------------------------------------------- loading


def load_yaml(path: str | Path) -> Any:
    yaml = YAML(typ="safe", pure=True)
    yaml.allow_duplicate_keys = False
    with open(path, encoding="utf-8") as f:
        return yaml.load(f)


def load_policy(path: str | Path) -> Policy:
    return Policy(load_yaml(path), Path(path).parent)


def load_clients(path: str | Path) -> dict[str, Client]:
    return parse_clients(load_yaml(path))
