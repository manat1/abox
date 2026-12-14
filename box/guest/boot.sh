#!/bin/sh
# Lima "boot" provisioning: runs as root at the very beginning of every boot (cloud-init init stage).
# Writes the egress configuration and firewall rules. Must not print secrets.
set -eu

PROXY_HOST="{{.Param.EgressProxyHost}}"
PROXY_PORT="{{.Param.EgressProxyPort}}"
GIT_PORT="{{.Param.EgressGitPort}}"
GIT_HOSTS="{{.Param.GitHosts}}"
CLIENT="{{.Param.EgressClient}}"
TOKEN="{{.Param.EgressToken}}"
BOX_AGENT="{{.Param.Agent}}"

case $BOX_AGENT in
  *[!a-z0-9_-]*) echo "abox: invalid Agent param '$BOX_AGENT'" >&2; exit 1 ;;
esac
case $CLIENT in
  *[!a-z0-9.-]* | .* | *.*.* | *.) echo "abox: EgressClient param must be <box>.system (got '$CLIENT')" >&2; exit 1 ;;
  *.system) ;;
  *) echo "abox: EgressClient param must be <box>.system (got '$CLIENT')" >&2; exit 1 ;;
esac

# GIT_HOSTS: "host[=port] ...", one git broker instance (port) per upstream, default port GIT_PORT.
GIT_PORTS=$GIT_PORT
for entry in $GIT_HOSTS; do
  case $entry in
    *=*) port=${entry#*=} ;;
    *) port=$GIT_PORT ;;
  esac
  case $port in
    ''|*[!0-9]*) echo "abox: invalid port in GitHosts entry '$entry'" >&2; exit 1 ;;
  esac
  case ", $GIT_PORTS," in
    *", $port,"*) ;;
    *) GIT_PORTS="$GIT_PORTS, $port" ;;
  esac
done

if [ -z "$TOKEN" ]; then
  echo "abox: EgressToken param is empty; apt will fail with 407" >&2
fi

umask 077
mkdir -p /etc/abox/credentials
chmod 755 /etc/abox
chmod 700 /etc/abox/credentials

cat >/etc/abox/egress.env <<EOF
EGRESS_PROXY_HOST=$PROXY_HOST
EGRESS_PROXY_PORT=$PROXY_PORT
EGRESS_CLIENT=$CLIENT
EGRESS_GIT_PORT=$GIT_PORT
GIT_HOSTS="$GIT_HOSTS"
BOX_AGENT=$BOX_AGENT
EOF
chmod 644 /etc/abox/egress.env

# VM identity, used by root only (apt, agentctl update).
printf 'CLIENT=%s\nTOKEN=%s\n' "$CLIENT" "$TOKEN" >/etc/abox/credentials/system
chmod 600 /etc/abox/credentials/system

PROXY_URL="http://$CLIENT:$TOKEN@$PROXY_HOST:$PROXY_PORT"
cat >/etc/apt/apt.conf.d/90abox-proxy <<EOF
Acquire::http::Proxy "$PROXY_URL";
Acquire::https::Proxy "$PROXY_URL";
Acquire::Retries "3";
Dpkg::Options { "--force-confdef"; "--force-confold"; };
EOF
chmod 600 /etc/apt/apt.conf.d/90abox-proxy
# Source package indexes are not needed (and large).
sed -i 's/^Types: deb deb-src$/Types: deb/' /etc/apt/sources.list.d/debian.sources 2>/dev/null || true

# Egress firewall: only the egress proxy, the git SSH broker instances (and DHCP lease renewal) are reachable.
# Inbound is not restricted: Lima uses SSH/vsock from the host.
# Only our own table is replaced; other tables (e.g. Lima's) stay untouched.
umask 022
cat >/etc/abox/nftables.conf <<EOF
#!/usr/sbin/nft -f
# Managed by abox (guest/boot.sh). Changes are overwritten at boot.
table inet abox
delete table inet abox

table inet abox {
  chain output {
    type filter hook output priority filter; policy drop;
    oifname "lo" accept
    ct state established,related accept
    ct state invalid drop
    ip daddr $PROXY_HOST tcp dport $PROXY_PORT accept
    ip daddr $PROXY_HOST tcp dport { $GIT_PORTS } accept
    udp sport 68 udp dport 67 accept
    limit rate 10/minute burst 20 packets log prefix "abox-egress-drop: " level info
    meta l4proto tcp reject with tcp reset
    reject with icmpx admin-prohibited
  }

  chain forward {
    type filter hook forward priority filter; policy drop;
  }
}
EOF

# Loads the rules on later boots before any network interface is configured.
cat >/etc/systemd/system/abox-firewall.service <<EOF
[Unit]
Description=abox egress firewall
DefaultDependencies=no
Before=network-pre.target
Wants=network-pre.target
After=local-fs.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/abox/nftables.conf

[Install]
WantedBy=sysinit.target
EOF

if command -v nft >/dev/null 2>&1 && nft -f /etc/abox/nftables.conf; then
  :
else
  # Fail closed until guest/firewall.sh has installed nftables: without a default route only the
  # on-link Lima network (and thus the egress proxy) is reachable.
  ip route del default 2>/dev/null || true
  echo "abox: nftables not available yet, default route removed" >&2
fi

# Prevent an agent from injecting keystrokes into the terminal of the invoking (sudo-capable) user.
cat >/etc/sysctl.d/90-abox.conf <<EOF
dev.tty.legacy_tiocsti = 0
kernel.dmesg_restrict = 1
EOF
sysctl -q -p /etc/sysctl.d/90-abox.conf || true
