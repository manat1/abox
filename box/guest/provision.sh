#!/bin/bash
# Lima "system" provisioning: runs as root on every boot after the firewall is active.
# All downloads go through the egress proxy with the VM identity. Must be idempotent.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

AGENT_USER=agent
AGENT_UID="{{.Param.AgentUID}}"
NODE_MAJOR="{{.Param.NodeMajor}}"
ADMIN_HOME="{{.Home}}"
MARKER=/var/lib/abox/provisioned

# shellcheck source=/dev/null
. /etc/abox/egress.env
# shellcheck source=/dev/null
. /etc/abox/credentials/system
PROXY_URL="http://$CLIENT:$TOKEN@$EGRESS_PROXY_HOST:$EGRESS_PROXY_PORT"
export http_proxy=$PROXY_URL https_proxy=$PROXY_URL HTTP_PROXY=$PROXY_URL HTTPS_PROXY=$PROXY_URL
export no_proxy=localhost,127.0.0.1,::1 NO_PROXY=localhost,127.0.0.1,::1
export NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt
export npm_config_update_notifier=false npm_config_fund=false npm_config_audit=false

# The Lima admin user has sudo; keep its home private from the agent user.
chmod 700 "$ADMIN_HOME"

# ---------------------------------------------------------------- agent user (no sudo)
if ! id "$AGENT_USER" >/dev/null 2>&1; then
  useradd --create-home --uid "$AGENT_UID" --user-group --shell /bin/bash "$AGENT_USER"
  passwd -l "$AGENT_USER" >/dev/null
fi
chmod 700 "/home/$AGENT_USER"
grep -q "^$AGENT_USER:" /etc/subuid || usermod --add-subuids 100000-165535 "$AGENT_USER"
grep -q "^$AGENT_USER:" /etc/subgid || usermod --add-subgids 100000-165535 "$AGENT_USER"
loginctl enable-linger "$AGENT_USER"
# Earlier versions kept per-agent Docker configs (with proxy tokens) on disk.
rm -rf "/home/$AGENT_USER/.docker-agents"

# ---------------------------------------------------------------- VS Code Remote-SSH as user "agent"
# Keys only from a root-owned file (agentctl vscode-authorize); only local forwarding to the guest's own
# loopback (VS Code server tunnel). The egress firewall applies to everything sshd opens for the agent.
install -d -m 755 /etc/ssh/authorized_keys
cat >/etc/ssh/sshd_config.d/50-abox.conf <<EOF
Match User $AGENT_USER
    AuthorizedKeysFile /etc/ssh/authorized_keys/%u
    AllowTcpForwarding local
    PermitOpen 127.0.0.1:* localhost:*
    AllowStreamLocalForwarding no
    AllowAgentForwarding no
    X11Forwarding no
    PermitTunnel no
    PermitUserRC no
    GatewayPorts no
EOF
sshd -t && systemctl reload ssh

cat >/etc/systemd/system/abox-vscode-env.service <<EOF
[Unit]
Description=abox: VS Code Remote-SSH environment in /run/user/$AGENT_UID
Requires=user-runtime-dir@$AGENT_UID.service
After=user-runtime-dir@$AGENT_UID.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/bin/agentctl vscode-env --quiet

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable abox-vscode-env.service >/dev/null 2>&1

# SSH login shells of the agent user (e.g. `ssh abox`) get the same environment as VS Code.
cat >/etc/profile.d/abox-vscode.sh <<EOF
if [ "\$(id -u)" = "$AGENT_UID" ] && [ -n "\${SSH_CONNECTION:-}" ] && [ -r /run/user/$AGENT_UID/abox/vscode/env ]; then
  . /run/user/$AGENT_UID/abox/vscode/env
fi
EOF

if [[ -f "$MARKER" ]]; then
  echo "abox: already provisioned (agentctl update upgrades the agents)"
  exit 0
fi

# ---------------------------------------------------------------- packages
apt-get update -q
apt-get install -y -q --no-install-recommends \
  ca-certificates curl gnupg git jq just less ripgrep fd-find unzip xz-utils file tree \
  python3 python3-venv python3-pip python-is-python3 pipx \
  uidmap dbus-user-session slirp4netns iptables

install -d -m 755 /etc/apt/keyrings
if [[ ! -f /etc/apt/keyrings/nodesource.gpg ]]; then
  curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key | gpg --dearmor -o /etc/apt/keyrings/nodesource.gpg
fi
echo "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_${NODE_MAJOR}.x nodistro main" \
  >/etc/apt/sources.list.d/nodesource.list

if [[ ! -f /etc/apt/keyrings/docker.asc ]]; then
  curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
fi
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian trixie stable" \
  >/etc/apt/sources.list.d/docker.list

apt-get update -q
apt-get install -y -q --no-install-recommends \
  nodejs \
  docker-ce docker-ce-cli containerd.io docker-ce-rootless-extras docker-buildx-plugin docker-compose-plugin

# Rootless only: no system daemon (its socket would be a root equivalent).
systemctl disable --now docker.service docker.socket containerd.service >/dev/null 2>&1 || true

# ---------------------------------------------------------------- extra tools, agents
/usr/local/bin/agentctl tools
/usr/local/bin/agentctl update

# ---------------------------------------------------------------- rootless Docker for the agent user
runtime_dir="/run/user/$AGENT_UID"
for _ in $(seq 1 30); do [[ -S "$runtime_dir/bus" ]] && break; sleep 1; done
as_agent() {
  runuser -u "$AGENT_USER" -- env HOME="/home/$AGENT_USER" XDG_RUNTIME_DIR="$runtime_dir" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=$runtime_dir/bus" PATH=/usr/bin:/bin "$@"
}
if [[ ! -f "/home/$AGENT_USER/.config/systemd/user/docker.service" ]]; then
  as_agent dockerd-rootless-setuptool.sh install
fi
as_agent systemctl --user enable docker.service >/dev/null 2>&1

install -d -m 755 /var/lib/abox
date -Is >"$MARKER"
echo "abox: provisioning finished"
