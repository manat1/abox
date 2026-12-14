#!/usr/bin/env python3
"""MCP servers of abox (mcp/<name>.yaml): list, validate, render the box agent's MCP configuration.

Files come from $ABOX_HOME/mcp/ (own) and mcp/ in the repository (defaults); an own file replaces a default of
the same name (abox_paths.search_path).

Host side only, Python standard library only. Used by box/Justfile and scripts/abox:

  mcp.py list [--selected NAME ...]        available servers (* = selected)
  mcp.py check NAME ...                     selected servers exist and are valid
  mcp.py lint                               validate all files (just test)
  mcp.py render <out> <agent> [NAME ...]    the agent's MCP configuration of the box, prints its sha256
  mcp.py hash <agent> [NAME ...]            sha256 of that file ("" if nothing is selected)
  mcp.py urls [NAME ...]                    "<name> <host> <url>" per selected server (abox check)

A box selects servers with MCP_SERVERS="name ..." in its box.env. The rendered file is installed root-owned in
the VM (agentctl mcp sync) as the agent's MCP configuration. It contains no secrets: the egress proxy injects
the server's token (abox cred add) and decides which requests and tools are allowed ($ABOX_HOME/boxes/<box>/policy.yaml).

A server file is flat `key: value` (a YAML subset, no nesting):

  url: https://wiki.example.com/mcp        required, Streamable HTTP endpoint, https only
  description: Search and read the wiki    optional, one line (shown to the agent)
  exposure: direct                          optional, pi only: codemode (pi's default) | deferred | direct | hidden
                                            (direct: tools declared like built-in tools, easiest for local models)
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import abox_paths  # noqa: E402

# Lookup order: own ($ABOX_HOME/mcp), then the defaults of the repository; ABOX_MCP_DIR replaces both.
MCP_DIRS = abox_paths.search_path("mcp", "ABOX_MCP_DIR")

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
# Exact DNS host name (same as egress/proxy/credentials.py HOST_RE).
HOST_RE = re.compile(
    r"^(?:localhost|[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*)$"
)
LINE_RE = re.compile(r"^([a-z_]+):[ \t]*(.*?)[ \t]*$")
KEYS = {"url", "description", "exposure"}
# pi's tool exposure of an MCP server (docs/mcp.md of pi); other agents have no equivalent.
EXPOSURES = ("codemode", "deferred", "direct", "hidden")
MAX_DESCRIPTION = 200
# Same limit as agentctl mcp sync (MCP_MAX_BYTES).
MAX_BYTES = 64 * 1024
# Agents with MCP support and the format of their configuration file.
AGENTS = ("claude", "copilot", "pi")


class McpError(Exception):
    pass


def files(dirs: Path | list[Path] = MCP_DIRS) -> list[Path]:
    """Server files: lowercase <name>.yaml (README.md and files starting with '_' are not), by name.
    With several directories the first one that has a name wins."""
    found: dict[str, Path] = {}
    for directory in abox_paths.as_dirs(dirs):
        if directory.is_dir():
            for p in directory.glob("*.yaml"):
                if NAME_RE.match(p.stem):
                    found.setdefault(p.stem, p)
    return [found[n] for n in sorted(found)]


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def load(path: Path) -> dict[str, str]:
    """One server definition: {"url": ..., "description": ...}."""
    name = path.name
    if path.is_symlink() or not path.is_file():
        raise McpError(f"{name}: must be a regular file (no link)")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise McpError(f"{name}: not UTF-8") from None
    server: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = LINE_RE.match(line)
        if not m or m.group(1) not in KEYS:
            raise McpError(f"{name}:{number}: expected one of {', '.join(sorted(KEYS))} as 'key: value'")
        key, value = m.group(1), _unquote(m.group(2))
        if key in server:
            raise McpError(f"{name}:{number}: {key} given twice")
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise McpError(f"{name}:{number}: control character in {key}")
        server[key] = value
    if "url" not in server:
        raise McpError(f"{name}: url missing")
    host(server["url"], name)
    if "exposure" in server and server["exposure"] not in EXPOSURES:
        raise McpError(f"{name}: exposure must be one of {', '.join(EXPOSURES)}")
    if len(server.get("description", "")) > MAX_DESCRIPTION:
        raise McpError(f"{name}: description longer than {MAX_DESCRIPTION} characters")
    return server


def host(url: str, label: str = "url") -> str:
    """The exact host of an MCP server URL; raises unless it is a plain https URL."""
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
        _ = parts.port
    except ValueError:
        raise McpError(f"{label}: invalid url") from None
    if (
        parts.scheme != "https" or not hostname or parts.username is not None or parts.password is not None
        or parts.query or parts.fragment or not HOST_RE.match(hostname) or hostname.rstrip(".") != hostname
    ):
        raise McpError(f"{label}: url must be https://<exact host>[:port]/<path> without user, query or fragment")
    return hostname


def select(names: list[str], dirs: Path | list[Path] = MCP_DIRS) -> list[tuple[str, dict[str, str]]]:
    """The selected servers as (name, definition), in the given order; raises with all problems."""
    problems = []
    if len(set(names)) != len(names):
        problems.append("listed twice: " + " ".join(sorted({n for n in names if names.count(n) > 1})))
    chosen = []
    available_files = {p.stem: p for p in files(dirs)}
    for name in dict.fromkeys(names):
        path = available_files.get(name)
        if not NAME_RE.match(name) or path is None:
            available = " ".join(available_files) or "(none)"
            problems.append(f"unknown MCP server '{name}' (available: {available})")
            continue
        try:
            chosen.append((name, load(path)))
        except McpError as e:
            problems.append(str(e))
    if problems:
        raise McpError("; ".join(problems))
    return chosen


def _entry(agent: str, server: dict[str, str]) -> dict:
    # No headers: the egress proxy injects the token. Without a 401 no client starts an OAuth flow.
    if agent == "pi":
        entry = {"url": server["url"]}
        if server.get("description"):
            entry["description"] = server["description"]
        if server.get("exposure"):
            entry["exposure"] = server["exposure"]
        return entry
    if agent == "copilot":
        return {"type": "http", "url": server["url"], "tools": ["*"]}
    if agent == "claude":
        return {"type": "http", "url": server["url"]}
    raise McpError(f"agent {agent!r} has no MCP configuration (known: {', '.join(AGENTS)})")


def render(agent: str, chosen: list[tuple[str, dict[str, str]]]) -> bytes:
    """The agent's MCP configuration of a box (JSON, same `mcpServers` shape for all agents)."""
    if agent not in AGENTS:
        raise McpError(f"agent {agent!r} has no MCP configuration (known: {', '.join(AGENTS)})")
    if not chosen:
        return b""
    # Only mcpServers: an unknown top-level key could make a client reject the file. That abox manages it is
    # shown by agentctl mcp list (root-owned link target in /opt/abox/mcp).
    doc = {"mcpServers": {name: _entry(agent, server) for name, server in chosen}}
    data = (json.dumps(doc, indent=2) + "\n").encode("utf-8")
    if len(data) > MAX_BYTES:
        raise McpError(f"MCP configuration larger than {MAX_BYTES // 1024} KiB")
    return data


def digest(agent: str, chosen: list[tuple[str, dict[str, str]]]) -> str:
    return hashlib.sha256(render(agent, chosen)).hexdigest() if chosen else ""


# ------------------------------------------------------------------------------------------- commands


def cmd_list(args: list[str]) -> int:
    selected: list[str] = []
    if args:
        if args[0] != "--selected":
            return usage()
        selected = args[1:]
    rc = 0
    paths = files()
    if not paths:
        print(f"no MCP servers in {' or '.join(str(d) for d in MCP_DIRS)}")
    else:
        width = max(len(p.stem) for p in paths)
        print(f"  {'SERVER':<{width}}  {'FROM':<4}  URL")
        for p in paths:
            mark = "*" if p.stem in selected else " "
            try:
                server = load(p)
            except McpError as e:
                print(f"! {e}", file=sys.stderr)
                rc = 1
                continue
            description = f"  ({server['description']})" if server.get("description") else ""
            print(f"{mark} {p.stem:<{width}}  {abox_paths.origin(p):<4}  {server['url']}{description}")
    names = {p.stem for p in paths}
    for name in selected:
        if name not in names:
            print(f"! {name}: not available", file=sys.stderr)
            rc = 1
    return rc


def cmd_check(args: list[str]) -> int:
    try:
        select(args)
    except McpError as e:
        print(f"MCP: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_lint(args: list[str]) -> int:
    if args:
        return usage()
    errors = []
    for p in files():
        try:
            load(p)
        except McpError as e:
            errors.append(f"{p.parent}/{e}")
    for e in errors:
        print(e, file=sys.stderr)
    if not errors:
        print(f"{len(files())} MCP server files ok")
    return 1 if errors else 0


def cmd_render(args: list[str]) -> int:
    if len(args) < 2:
        return usage()
    try:
        chosen = select(args[2:])
        data = render(args[1], chosen)
    except McpError as e:
        print(f"MCP: {e}", file=sys.stderr)
        return 1
    Path(args[0]).write_bytes(data)
    print(hashlib.sha256(data).hexdigest() if chosen else "")
    return 0


def cmd_hash(args: list[str]) -> int:
    if not args:
        return usage()
    try:
        print(digest(args[0], select(args[1:])))
    except McpError as e:
        print(f"MCP: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_urls(args: list[str]) -> int:
    try:
        for name, server in select(args):
            print(name, host(server["url"]), server["url"])
    except McpError as e:
        print(f"MCP: {e}", file=sys.stderr)
        return 1
    return 0


COMMANDS = {
    "list": cmd_list,
    "check": cmd_check,
    "lint": cmd_lint,
    "render": cmd_render,
    "hash": cmd_hash,
    "urls": cmd_urls,
}


def usage() -> int:
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in COMMANDS:
        return usage()
    return COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
