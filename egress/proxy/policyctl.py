#!/usr/bin/env python3
"""Egress policy management CLI.

  policyctl.py add-client vm-agent-01 --group agents [--cidr 10.0.0.5/32]
  policyctl.py rotate-client vm-agent-01
  policyctl.py check
  policyctl.py eval --client vm-agent-01 POST https://api.example.com/v1/x?y=1 --json '{"model":"a"}'
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from ruamel.yaml import YAML

sys.path.insert(0, str(Path(__file__).resolve().parent))
import git_policy as gp  # noqa: E402
import policy_engine as pe  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
# Defaults when run on the host (egress/Justfile runs it in the mitmproxy image with explicit paths): tool rules in
# the repository, identities in ABOX_STATE, git policies in ABOX_HOME (box/abox_paths.py has the same defaults).
POLICY_DIR = ROOT.parent / "policy"
ABOX_HOME = Path(os.environ.get("ABOX_HOME") or Path.home() / ".config" / "abox")
ABOX_STATE = Path(os.environ.get("ABOX_STATE") or Path.home() / ".local" / "state" / "abox")
DEFAULT_POLICY = os.environ.get("EGRESS_POLICY", str(POLICY_DIR / "policy.yaml"))
DEFAULT_CLIENTS = os.environ.get("EGRESS_CLIENTS", str(ABOX_STATE / "clients" / "clients.yaml"))
DEFAULT_GIT_POLICY = os.environ.get("EGRESS_GIT_POLICY", str(ABOX_HOME / "git" / "git-policy-gitlab.yaml"))


def _rt_yaml() -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.indent(mapping=2, sequence=4, offset=2)
    y.width = 4096
    return y


def _read_clients_doc(path: Path):
    y = _rt_yaml()
    if path.exists():
        doc = y.load(path.read_text(encoding="utf-8")) or {}
    else:
        doc = {}
    if doc.get("clients") is None:
        doc["clients"] = {}
    return y, doc


# Order of the identities of a box in clients.yaml: system, shell, IDE, tools, then the agents (alphabetical).
CLIENT_ORDER = {"system": 0, "shell": 1, "vscode": 2, "docker": 3}


def client_sort_key(name: str) -> tuple[str, int, str]:
    """Groups clients by box ("<box>.<suffix>", alphabetical) and orders the suffixes by CLIENT_ORDER."""
    box, _, suffix = name.partition(".")
    if not suffix:
        return (box, -1, "")
    return (box, CLIENT_ORDER.get(suffix, len(CLIENT_ORDER)), suffix)


def _sort_clients(doc) -> None:
    clients = doc["clients"]
    items = sorted(clients.items(), key=lambda kv: client_sort_key(str(kv[0])))
    if [k for k, _ in items] == list(clients):
        return
    for k, _ in items:
        del clients[k]
    for k, v in items:
        clients[k] = v


def _write_atomic(path: Path, y: YAML, doc) -> None:
    _sort_clients(doc)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".clients.", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            y.dump(doc, f)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def _print_token(name: str, token: str) -> None:
    print(f"client: {name}")
    print(f"token:  {token}")
    print()
    print("The token is shown only once. Configure the VM with e.g.:")
    print(f"  export HTTPS_PROXY=http://{name}:{token}@<proxy-host>:8888")
    print("  export HTTP_PROXY=$HTTPS_PROXY")


def cmd_add_client(args) -> int:
    if not pe.CLIENT_NAME_RE.match(args.name):
        print(f"invalid client name (allowed: {pe.CLIENT_NAME_RE.pattern})", file=sys.stderr)
        return 2
    path = Path(args.clients)
    y, doc = _read_clients_doc(path)
    if args.name in doc["clients"]:
        print(f"client {args.name!r} already exists (use rotate-client)", file=sys.stderr)
        return 1
    token = pe.generate_token()
    entry = {"token_hash": pe.hash_token(token)}
    if args.description:
        entry["description"] = args.description
    if args.group:
        entry["groups"] = args.group
    if args.cidr:
        entry["source_cidrs"] = args.cidr
    doc["clients"][args.name] = entry
    pe.parse_clients(doc)
    _write_atomic(path, y, doc)
    _print_token(args.name, token)
    return 0


def cmd_rotate_client(args) -> int:
    path = Path(args.clients)
    y, doc = _read_clients_doc(path)
    if args.name not in doc["clients"]:
        print(f"client {args.name!r} not found", file=sys.stderr)
        return 1
    token = pe.generate_token()
    doc["clients"][args.name]["token_hash"] = pe.hash_token(token)
    _write_atomic(path, y, doc)
    _print_token(args.name, token)
    return 0


def cmd_remove_client(args) -> int:
    path = Path(args.clients)
    y, doc = _read_clients_doc(path)
    if doc["clients"].pop(args.name, None) is None:
        print(f"client {args.name!r} not found", file=sys.stderr)
        return 1
    _write_atomic(path, y, doc)
    print(f"removed {args.name}")
    return 0


def cmd_add_ssh_key(args) -> int:
    key = pe.normalize_ssh_key(sys.stdin.read())
    if key is None:
        print("expected one OpenSSH public key on stdin", file=sys.stderr)
        return 2
    path = Path(args.clients)
    y, doc = _read_clients_doc(path)
    entry = doc["clients"].get(args.name)
    if entry is None:
        print(f"client {args.name!r} not found", file=sys.stderr)
        return 1
    keys = list(entry.get("ssh_keys") or [])
    if key in keys:
        print(f"key already registered for {args.name}")
        return 0
    entry["ssh_keys"] = keys + [key]
    pe.parse_clients(doc)
    _write_atomic(path, y, doc)
    print(f"added ssh key to {args.name}")
    return 0


def cmd_remove_ssh_keys(args) -> int:
    path = Path(args.clients)
    y, doc = _read_clients_doc(path)
    entry = doc["clients"].get(args.name)
    if entry is None or "ssh_keys" not in entry:
        print(f"no ssh keys for {args.name!r}", file=sys.stderr)
        return 1
    del entry["ssh_keys"]
    _write_atomic(path, y, doc)
    print(f"removed ssh keys of {args.name}")
    return 0


def cmd_git_eval(args) -> int:
    if len(args.git_policy) != 1:
        print("git-eval needs exactly one --git-policy", file=sys.stderr)
        return 2
    policy = gp.load_git_policy(args.git_policy[0])
    clients = pe.load_clients(args.clients) if Path(args.clients).exists() else {}
    client = clients.get(args.client)
    groups = client.groups if client else frozenset(args.group or [])
    if client is not None and client.disabled:
        print("deny        client disabled")
        return 1
    d = policy.evaluate(args.client, groups, args.repo, args.operation)
    print(f"{d.action:<11} rule={d.rule}" + (f"  ({d.reason})" if d.reason else ""))
    return 0 if d.allowed else 1


def cmd_check(args) -> int:
    try:
        policy = pe.load_policy(args.policy)
        clients = pe.load_clients(args.clients) if Path(args.clients).exists() else {}
        # One git policy per broker instance (brokers.conf); missing files are skipped.
        git_policies = {Path(f).name: gp.load_git_policy(f) for f in args.git_policy if Path(f).exists()}
    except (OSError, pe.PolicyError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    known_groups = {g for c in clients.values() for g in c.groups}
    warnings = 0
    git_rules = [r for gpol in git_policies.values() for r in gpol.rules]
    for rule in policy.rules + git_rules:
        for c in sorted(rule.clients - set(clients)):
            print(f"WARN: rule {rule.name!r} references unknown client {c!r}")
            warnings += 1
        for g in sorted(rule.groups - known_groups):
            print(f"WARN: rule {rule.name!r} references group {g!r} that no client has")
            warnings += 1
    scopes = {r.scope for r in policy.rules if r.scope is not None}
    for scope in sorted(scopes, key=str):
        if scope.box is not None and not any(scope.allows(n, c.groups) for n, c in clients.items()):
            print(f"WARN: include scope {scope} matches no client (box without identities?)")
            warnings += 1
        for g in sorted(scope.groups - known_groups):
            print(f"WARN: include scope references group {g!r} that no client has")
            warnings += 1
    if not Path(args.clients).exists():
        print(f"WARN: clients file {args.clients} does not exist")
    for path in policy.files:
        label = policy.labels.get(path, path.name)
        n = sum(1 for r in policy.rules if r.source == label)
        print(f"OK: {label}: {n} rules" if path.exists() else f"OK: {label}: missing (optional)")
    for fname, gpol in git_policies.items():
        print(f"OK: git policy {fname}: {len(gpol.rules)} rules, default_action={gpol.default_action}")
    print(
        f"OK: {len(policy.rules)} rules, {len(clients)} clients, default_action={policy.default_action}"
        + (f", {warnings} warnings" if warnings else "")
    )
    return 0


def cmd_eval(args) -> int:
    policy = pe.load_policy(args.policy)
    clients = pe.load_clients(args.clients) if Path(args.clients).exists() else {}
    client = clients.get(args.client)
    groups = client.groups if client else frozenset(args.group or [])
    if client is None and not args.group:
        print(f"note: client {args.client!r} not in clients file; evaluating without groups", file=sys.stderr)

    u = urlsplit(args.url)
    if u.scheme not in ("http", "https") or not u.hostname:
        print("url must be absolute http(s)://host/...", file=sys.stderr)
        return 2
    port = u.port or (443 if u.scheme == "https" else 80)
    body: bytes | None = None
    headers = []
    if args.json is not None:
        body = args.json.encode()
        headers.append(("content-type", "application/json"))
    elif args.body_file:
        body = Path(args.body_file).read_bytes()
    for h in args.header or []:
        k, _, v = h.partition(":")
        headers.append((k.strip(), v.strip()))

    if u.scheme == "https":
        c = policy.evaluate_connect(args.client, groups, u.hostname, port)
        print(f"connect: {c.action:<11} rule={c.rule}" + (f"  ({c.reason})" if c.reason else ""))
        if not c.allowed:
            return 1
        if c.action == pe.PASSTHROUGH:
            print("request: (not inspected, TLS passthrough)")
            return 0
    req = pe.Request(
        client=args.client,
        groups=groups,
        method=args.method.upper(),
        scheme=u.scheme,
        host=u.hostname,
        port=port,
        path=u.path or "/",
        query=parse_qsl(u.query, keep_blank_values=True),
        headers=headers,
        body=body,
    )
    d = policy.evaluate(req)
    print(f"request: {d.action:<11} rule={d.rule}" + (f"  ({d.reason})" if d.reason else ""))
    return 0 if d.allowed else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--policy", default=DEFAULT_POLICY)
    p.add_argument("--clients", default=DEFAULT_CLIENTS)
    p.add_argument("--git-policy", action="append", help="git policy file (repeatable; one per broker in brokers.conf; default: git-policy-gitlab.yaml)")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add-client", help="create a VM identity and print its token once")
    a.add_argument("name")
    a.add_argument("--group", action="append", help="group membership (repeatable)")
    a.add_argument("--cidr", action="append", help="allowed source network (repeatable)")
    a.add_argument("--description")
    a.set_defaults(fn=cmd_add_client)

    r = sub.add_parser("rotate-client", help="issue a new token for a VM identity")
    r.add_argument("name")
    r.set_defaults(fn=cmd_rotate_client)

    d = sub.add_parser("remove-client", help="delete a VM identity")
    d.add_argument("name")
    d.set_defaults(fn=cmd_remove_client)

    k = sub.add_parser("add-ssh-key", help="add an SSH public key (stdin) for the git broker to a client")
    k.add_argument("name")
    k.set_defaults(fn=cmd_add_ssh_key)

    k = sub.add_parser("remove-ssh-keys", help="remove all SSH keys of a client")
    k.add_argument("name")
    k.set_defaults(fn=cmd_remove_ssh_keys)

    g = sub.add_parser("git-eval", help="evaluate a git operation against one git policy")
    g.add_argument("--client", required=True)
    g.add_argument("--group", action="append", help="groups to assume if the client is unknown")
    g.add_argument("operation", choices=gp.OPERATIONS)
    g.add_argument("repo")
    g.set_defaults(fn=cmd_git_eval)

    c = sub.add_parser("check", help="validate policy, git policy and clients files")
    c.set_defaults(fn=cmd_check)

    e = sub.add_parser("eval", help="evaluate a hypothetical request against the policy")
    e.add_argument("--client", required=True)
    e.add_argument("--group", action="append", help="groups to assume if the client is unknown")
    e.add_argument("method")
    e.add_argument("url")
    body = e.add_mutually_exclusive_group()
    body.add_argument("--json", help="JSON request body")
    body.add_argument("--body-file")
    e.add_argument("-H", "--header", action="append", help="'Name: value' (repeatable)")
    e.set_defaults(fn=cmd_eval)

    args = p.parse_args(argv)
    args.git_policy = args.git_policy or [DEFAULT_GIT_POLICY]
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
