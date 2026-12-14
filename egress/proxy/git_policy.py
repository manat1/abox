"""Git-over-SSH policy: which client may fetch/push which repository.

Used by the git SSH broker (git-broker/). Repository paths are matched case-insensitively,
without leading slash and without a trailing ".git".
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import policy_engine as pe

FETCH = "fetch"
PUSH = "push"
OPERATIONS = (FETCH, PUSH)

# Commands a git client sends over SSH -> operation.
GIT_COMMANDS = {
    "git-upload-pack": FETCH,
    "git-upload-archive": FETCH,
    "git-receive-pack": PUSH,
}
LFS_COMMAND = "git-lfs-authenticate"
LFS_OPERATIONS = {"download": FETCH, "upload": PUSH}

REPO_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")
RULE_KEYS = {"name", "description", "clients", "groups", "repos", "operations", "action"}

# Placeholders in repo patterns, e.g. "${POLICY_GITLAB_USER}/**". Values come from POLICY_* variables
# (egress/.env), so personal namespaces need not be committed. Unset placeholders fail closed.
VAR_PREFIX = "POLICY_"
VAR_RE = re.compile(r"\$\{(" + VAR_PREFIX + r"[A-Z0-9_]+)\}")
VAR_VALUE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*)*$")


def policy_variables(env: Mapping[str, str]) -> dict[str, str]:
    """The POLICY_* entries of `env` with a non-empty value."""
    return {k: v for k, v in env.items() if k.startswith(VAR_PREFIX) and v}


def expand_variables(pattern: str, variables: Mapping[str, str], where: str) -> str:
    """Replaces ${POLICY_*} placeholders; values are literal path segments (escaped in "~regex" patterns)."""

    def sub(m: re.Match[str]) -> str:
        name = m.group(1)
        value = variables.get(name)
        if not value:
            raise pe.PolicyError(f"{where}: variable ${{{name}}} is not set (egress/.env)")
        if not VAR_VALUE_RE.match(value):
            raise pe.PolicyError(f"{where}: variable {name} must be a repository path, got {value!r}")
        return re.escape(value) if pattern.startswith("~") else value

    expanded = VAR_RE.sub(sub, pattern)
    if "${" in expanded:
        raise pe.PolicyError(f"{where}: invalid placeholder in {pattern!r} (use ${{{VAR_PREFIX}NAME}})")
    return expanded


@dataclass(frozen=True)
class GitCommand:
    command: str
    repo: str  # validated path as requested, without leading slash
    operation: str
    extra: tuple[str, ...] = ()

    @property
    def canonical_repo(self) -> str:
        return canonical_repo(self.repo)

    def upstream_command(self) -> str:
        return " ".join(shlex.quote(a) for a in (self.command, self.repo, *self.extra))


def canonical_repo(path: str) -> str:
    path = path.strip("/").lower()
    return path[:-4] if path.endswith(".git") else path


def validate_repo(path: str) -> str:
    """Returns the path without leading slash or raises ValueError (no traversal, no exotic characters)."""
    p = path.lstrip("/")
    if p.endswith("/"):
        p = p.rstrip("/")
    segments = p.split("/")
    if len(segments) < 2 or any(not REPO_SEGMENT_RE.match(s) for s in segments):
        raise ValueError(f"invalid repository path {path!r}")
    return p


def parse_command(original: str) -> GitCommand:
    try:
        argv = shlex.split(original)
    except ValueError as e:
        raise ValueError(f"cannot parse command: {e}") from None
    if not argv:
        raise ValueError("empty command")
    cmd = argv[0]
    if cmd in GIT_COMMANDS and len(argv) == 2:
        return GitCommand(cmd, validate_repo(argv[1]), GIT_COMMANDS[cmd])
    if cmd == LFS_COMMAND and len(argv) == 3 and argv[2] in LFS_OPERATIONS:
        return GitCommand(cmd, validate_repo(argv[1]), LFS_OPERATIONS[argv[2]], (argv[2],))
    raise ValueError(f"command not allowed: {cmd!r}")


class GitRule:
    def __init__(self, spec: Any, index: int, variables: Mapping[str, str]):
        if not isinstance(spec, dict):
            raise pe.PolicyError(f"git rule #{index}: must be a mapping")
        self.name = str(spec.get("name") or f"git-rule-{index}")
        where = f"git rule {self.name!r}"
        unknown = set(spec) - RULE_KEYS
        if unknown:
            raise pe.PolicyError(f"{where}: unknown keys {sorted(unknown)}")
        self.action = spec.get("action")
        if self.action not in (pe.ALLOW, pe.DENY):
            raise pe.PolicyError(f"{where}: action must be 'allow' or 'deny'")
        self.clients = frozenset(str(c) for c in pe._as_list(spec.get("clients")))
        self.groups = frozenset(str(g) for g in pe._as_list(spec.get("groups")))
        repos = [expand_variables(str(r), variables, where) for r in pe._as_list(spec.get("repos"))]
        if not repos:
            raise pe.PolicyError(f"{where}: repos is required (use '**' for all)")
        self.repos = [pe._compile_path(canonical_repo(r) if not r.startswith("~") else r, where) for r in repos]
        self.operations = frozenset(str(o) for o in pe._as_list(spec.get("operations"))) or frozenset(OPERATIONS)
        if not self.operations <= set(OPERATIONS):
            raise pe.PolicyError(f"{where}: operations must be a subset of {OPERATIONS}")

    def matches(self, client: str, groups: frozenset[str], repo: str, operation: str) -> bool:
        if (self.clients or self.groups) and not (client in self.clients or self.groups & groups):
            return False
        if operation not in self.operations:
            return False
        return any(p.fullmatch(repo) for p in self.repos)


class GitPolicy:
    def __init__(self, data: Any, variables: Mapping[str, str] | None = None):
        variables = policy_variables(os.environ) if variables is None else variables
        data = data or {}
        if not isinstance(data, dict):
            raise pe.PolicyError("git policy must be a mapping")
        unknown = set(data) - {"default_action", "rules"}
        if unknown:
            raise pe.PolicyError(f"git policy: unknown top-level keys {sorted(unknown)}")
        self.default_action = data.get("default_action", pe.DENY)
        if self.default_action not in (pe.ALLOW, pe.DENY):
            raise pe.PolicyError("git policy: default_action must be 'allow' or 'deny'")
        self.rules = [GitRule(r, i, variables) for i, r in enumerate(data.get("rules") or [], start=1)]
        names = [r.name for r in self.rules]
        dupes = {n for n in names if names.count(n) > 1}
        if dupes:
            raise pe.PolicyError(f"git policy: duplicate rule names {sorted(dupes)}")

    def evaluate(self, client: str, groups: frozenset[str], repo: str, operation: str) -> pe.Decision:
        """First matching rule wins. `repo` is canonicalized here."""
        repo = canonical_repo(repo)
        for rule in self.rules:
            if rule.matches(client, groups, repo, operation):
                return pe.Decision(rule.action, rule.name)
        return pe.Decision(self.default_action, "<default>", "no rule matched")


def load_git_policy(path: str | Path, variables: Mapping[str, str] | None = None) -> GitPolicy:
    """`variables`: POLICY_* placeholder values, default: the process environment."""
    return GitPolicy(pe.load_yaml(path), variables)
