#!/bin/bash
# Lima "dependency" provisioning: runs as root before Lima installs its own packages.
# Installs nftables (through the egress proxy) and activates the egress firewall.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

if ! command -v nft >/dev/null 2>&1 || ! dpkg-query -W -f='${Status}' nftables 2>/dev/null | grep -q "ok installed"; then
  dpkg --configure -a || true
  apt-get update -q
  apt-get install -y -q --no-install-recommends nftables
fi

# nftables.service would load /etc/nftables.conf ("flush ruleset") and remove our table.
systemctl disable --now nftables.service >/dev/null 2>&1 || true
systemctl daemon-reload
systemctl enable abox-firewall.service >/dev/null 2>&1
nft -f /etc/abox/nftables.conf
echo "abox: egress firewall active"
