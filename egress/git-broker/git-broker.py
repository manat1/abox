#!/usr/bin/env python3
"""Git SSH broker: forced command for every client key (see authorized-keys.py).

Checks SSH_ORIGINAL_COMMAND (git-upload-pack / git-receive-pack / git-lfs-authenticate) against the
instance's git policy and forwards allowed commands to its single upstream (e.g. gitlab.example.com or
github.com) with the broker's own key. The real upstream key never leaves the broker.
One broker instance per upstream ($ABOX_HOME/git/brokers.conf); its upstream and policy file come from upstream.env.
"""

from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, "/usr/local/lib/git-broker")
import git_policy as gp  # noqa: E402
import policy_engine as pe  # noqa: E402

CLIENTS = "/config/clients/clients.yaml"
POLICY_DIR = "/config/policy"
RUN = "/run/git-broker"
AUDIT_LOG = f"{RUN}/audit.log"


def audit(**entry) -> None:
    entry = {"ts": round(time.time(), 3), "component": "git-broker", **entry}
    conn = os.environ.get("SSH_CONNECTION", "").split()
    if conn:
        entry["src"] = conn[0]
    try:
        with open(AUDIT_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({k: v for k, v in entry.items() if v not in (None, "")}, separators=(",", ":")) + "\n")
    except OSError:
        pass


def fail(message: str, **entry) -> int:
    audit(decision="deny", reason=message, **entry)
    print(f"git-broker: {message}", file=sys.stderr)
    return 1


def upstream_env() -> dict[str, str]:
    env: dict[str, str] = {}
    with open(f"{RUN}/upstream.env", encoding="utf-8") as f:
        for line in f:
            key, _, value = line.strip().partition("=")
            if key:
                env[key] = value
    return env


def main() -> int:
    if len(sys.argv) != 2:
        return fail("misconfigured broker")
    name = sys.argv[1]
    try:
        up = upstream_env()
        client = pe.load_clients(CLIENTS).get(name)
        policy = gp.load_git_policy(f"{POLICY_DIR}/{up['GIT_POLICY']}", gp.policy_variables(up))
    except (OSError, KeyError, ValueError) as e:
        return fail(f"policy unavailable: {e}", client=name)
    if client is None or client.disabled:
        return fail("client unknown or disabled", client=name)

    original = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    if not original:
        audit(decision="hello", client=name, upstream=up["UPSTREAM_SSH_HOST"])
        print(f"git-broker: authenticated as {name} (upstream {up['UPSTREAM_SSH_HOST']}). "
              "Only git fetch/push is supported.", file=sys.stderr)
        return 0
    try:
        cmd = gp.parse_command(original)
    except ValueError as e:
        return fail(str(e), client=name, command=original[:200])

    decision = policy.evaluate(client.name, client.groups, cmd.repo, cmd.operation)
    if not decision.allowed:
        return fail(
            f"{cmd.operation} of {cmd.canonical_repo!r} denied by egress git policy (rule {decision.rule})",
            client=name, upstream=up["UPSTREAM_SSH_HOST"], repo=cmd.canonical_repo, operation=cmd.operation,
            rule=decision.rule,
        )
    audit(decision="allow", client=name, upstream=up["UPSTREAM_SSH_HOST"], repo=cmd.canonical_repo,
          operation=cmd.operation, command=cmd.command, rule=decision.rule)

    argv = [
        "ssh", "-T",
        "-i", f"{RUN}/upstream_key",
        "-p", up["UPSTREAM_SSH_PORT"],
        "-o", "BatchMode=yes",
        "-o", "IdentitiesOnly=yes",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={RUN}/upstream_known_hosts",
        "-o", "SendEnv=GIT_PROTOCOL",
        "-o", "ServerAliveInterval=30",
        "-o", "ConnectTimeout=15",
        "-F", "/dev/null",
        f"{up['UPSTREAM_SSH_USER']}@{up['UPSTREAM_SSH_HOST']}",
        cmd.upstream_command(),
    ]
    env = {"PATH": "/usr/bin:/bin", "HOME": RUN}
    if os.environ.get("GIT_PROTOCOL"):
        env["GIT_PROTOCOL"] = os.environ["GIT_PROTOCOL"]
    os.execvpe("ssh", argv, env)
    return 1  # not reached


if __name__ == "__main__":
    sys.exit(main())
