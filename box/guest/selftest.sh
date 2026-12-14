#!/bin/bash
# Self-test, run as root inside the VM: just verify
set -uo pipefail

fail=0
ok() { printf 'ok    %s\n' "$1"; }
bad() { printf 'FAIL  %s\n' "$1"; fail=1; }
expect_ok() { local d=$1; shift; if "$@" </dev/null >/dev/null 2>&1; then ok "$d"; else bad "$d"; fi; }
expect_fail() { local d=$1; shift; if "$@" </dev/null >/dev/null 2>&1; then bad "$d"; else ok "$d"; fi; }
as_agent() { runuser -u agent -- env -i HOME=/home/agent PATH=/usr/bin:/bin "$@"; }
in_agent() { agentctl run "$1" -- "${@:2}"; }

. /etc/abox/egress.env
# Agent CLIs of this box (BOX_AGENT empty = boxes before abox with all agents).
BOX_AGENTS=${BOX_AGENT:-copilot claude pi}

echo "== isolation"
expect_ok "firewall table loaded" nft list table inet abox
expect_ok "firewall output policy is drop" bash -c "nft list chain inet abox output | grep -q 'policy drop'"
expect_fail "direct HTTPS without proxy" as_agent curl -sS --max-time 5 --noproxy '*' https://1.1.1.1
expect_fail "host loopback services (e.g. a local proxy :3128)" as_agent curl -sS --max-time 5 --noproxy '*' "http://$EGRESS_PROXY_HOST:3128"
expect_fail "DNS resolution" as_agent timeout 10 getent ahosts example.com
expect_fail "agent user has no sudo" as_agent sudo -n true
expect_fail "agent user cannot read credentials" as_agent cat /etc/abox/credentials/system
expect_fail "agent user cannot change the firewall" as_agent nft flush ruleset
expect_fail "agent user cannot read the admin home" as_agent ls "$(getent passwd 1500 | cut -d: -f6)"
expect_ok "TIOCSTI disabled" bash -c "[ \"\$(sysctl -n dev.tty.legacy_tiocsti)\" = 0 ]"
expect_fail "host home is not mounted" bash -c "mount | grep -q ' /Users'"

echo "== proxy"
expect_ok "all credentials accepted by the proxy" agentctl check
expect_ok "GitHub CLI telemetry opt-out environment is set" \
  in_agent shell sh -c '[ "$GH_TELEMETRY" = false ] && [ "$DO_NOT_TRACK" = true ]'
if [[ " $BOX_AGENTS " == *" copilot "* ]]; then
  expect_ok "Copilot CLI starts with client telemetry disabled" \
    bash -c "agentctl list | grep -Fq 'copilot --disable-client-telemetry'"
fi
if [[ -n ${BOX_AGENT:-} ]]; then
  for other in copilot claude pi; do
    [[ $other == "$BOX_AGENT" ]] && continue
    expect_fail "agent '$other' cannot be started in a $BOX_AGENT box" agentctl run "$other" -- true
  done
fi
expect_ok "TLS intercepted with abox-egress CA (shell agent, npm registry)" \
  bash -c "agentctl run shell -- curl -sS -v -o /dev/null https://registry.npmjs.org/-/ping 2>&1 | grep -q 'issuer:.*Agent Egress'"
expect_fail "policy denies other hosts (shell agent)" in_agent shell curl -fsS --max-time 10 https://example.com

echo "== git over SSH (broker)"
if [[ -z ${GIT_HOSTS// } ]]; then
  echo "  (no git hosts: no brokers in brokers.conf and no GIT_HOSTS in box.env)"
else
  for entry in $GIT_HOSTS; do
    h=${entry%%=*}
    expect_ok "shell agent authenticates at the git broker for $h" \
      bash -c "agentctl run shell -- bash -c '\$GIT_SSH_COMMAND -T -o BatchMode=yes $h' 2>&1 | grep -q 'authenticated as.*upstream [^)]*$h'"
  done
  GIT_HOST=${GIT_HOSTS%% *}
  GIT_HOST=${GIT_HOST%%=*}
  expect_fail "git broker rejects a shell command" \
    bash -c "agentctl run shell -- bash -c '\$GIT_SSH_COMMAND -T -o BatchMode=yes $GIT_HOST id' 2>&1 | grep -q uid="
  expect_fail "git policy denies an unlisted repository" \
    in_agent shell git ls-remote "git@$GIT_HOST:abox-selftest/not-allowed.git"
  if [[ -n ${SELFTEST_GIT_REPO:-} ]]; then
    expect_ok "git ls-remote $SELFTEST_GIT_REPO" in_agent shell git ls-remote "git@$GIT_HOST:$SELFTEST_GIT_REPO"
  fi
fi
expect_fail "SSH key is not stored in the agent home" grep -rqsx -- '-----BEGIN OPENSSH PRIVATE KEY-----' /home/agent

echo "== VS Code Remote-SSH (user agent)"
AUID=$(id -u agent)
expect_ok "sshd reads agent keys only from a root-owned file" \
  bash -c "sshd -T -C user=agent,host=localhost,addr=127.0.0.1 | grep -qx 'authorizedkeysfile /etc/ssh/authorized_keys/%u'"
expect_ok "sshd allows only local forwarding for agent" \
  bash -c "sshd -T -C user=agent,host=localhost,addr=127.0.0.1 | grep -qx 'allowtcpforwarding local'"
expect_fail "agent user cannot change its SSH login keys" as_agent sh -c 'echo x >>/etc/ssh/authorized_keys/agent'
if [[ -f /etc/abox/credentials/vscode ]]; then
  expect_ok "VS Code environment prepared (tmpfs)" test -s "/run/user/$AUID/abox/vscode/env"
  expect_ok "server-env-setup sources it" grep -q "abox/vscode/env" /home/agent/.vscode-server/server-env-setup
  expect_ok "VS Code GitHub CLI telemetry opt-out is set" \
    grep -qx 'export GH_TELEMETRY=false' "/run/user/$AUID/abox/vscode/env"
  expect_ok "VS Code DO_NOT_TRACK opt-out is set" \
    grep -qx 'export DO_NOT_TRACK=true' "/run/user/$AUID/abox/vscode/env"
fi

echo "== skills"
if [[ -n $(agentctl skills hash 2>/dev/null) ]]; then
  expect_ok "box skills are linked for the box agent" agentctl skills list
  expect_ok "box skills are owned by root" bash -c '[ -z "$(find /opt/abox/skills ! -user root -print -quit)" ]'
  expect_fail "agent user cannot add box skills" as_agent mkdir /opt/abox/skills/abox-selftest
  expect_fail "agent user cannot change box skills" \
    as_agent bash -c 'for f in /opt/abox/skills/*/SKILL.md; do echo x >>"$f" && exit 0; done; exit 1'
  expect_fail "agent user cannot replace the skill directory" as_agent mv /opt/abox/skills /opt/abox/skills.x
else
  ok "no box skills selected (SKILLS in box.env)"
fi

echo "== instructions"
if [[ -n $(agentctl instructions hash 2>/dev/null) ]]; then
  expect_ok "box instructions are linked for the box agent (and not overridden)" agentctl instructions list
  expect_ok "box instructions are owned by root" \
    bash -c '[ -z "$(find /opt/abox/instructions ! -user root -print -quit)" ]'
  expect_fail "agent user cannot change the box instructions" \
    as_agent sh -c 'echo x >>/opt/abox/instructions/AGENTS.md'
  expect_fail "agent user cannot replace the box instructions" \
    as_agent mv /opt/abox/instructions /opt/abox/instructions.x
else
  ok "no box instructions selected (INSTRUCTIONS in box.env)"
fi

echo "== mcp"
if [[ -n $(agentctl mcp hash 2>/dev/null) ]]; then
  expect_ok "box MCP servers are linked for the box agent" agentctl mcp list
  expect_ok "box MCP configuration is owned by root" bash -c '[ -z "$(find /opt/abox/mcp ! -user root -print -quit)" ]'
  expect_fail "agent user cannot change the box MCP configuration" as_agent sh -c 'echo x >>/opt/abox/mcp/mcp.json'
  expect_fail "agent user cannot replace the box MCP configuration" as_agent mv /opt/abox/mcp /opt/abox/mcp.x
  expect_fail "box MCP configuration contains no credentials" grep -qiE '"(headers|authorization|env)"' /opt/abox/mcp/mcp.json
else
  ok "no box MCP servers selected (MCP_SERVERS in box.env)"
fi

echo "== tooling"
for c in "node --version" "npm --version" "python3 --version" "pip --version" "just --version" "docker --version"; do
  expect_ok "$c" in_agent shell $c
done
for a in $BOX_AGENTS; do
  expect_ok "$a --version" in_agent shell $a --version
done
expect_ok "workspace writable by agent" in_agent shell bash -c 'touch /workspace/.abox-test && rm /workspace/.abox-test'
expect_ok "rootless docker daemon running" in_agent shell docker info
expect_ok "docker pull + run through proxy" in_agent shell docker run --rm docker.io/library/hello-world

exit $fail
