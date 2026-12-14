#!/bin/sh
# Entrypoint of the mcp-inspector container (MCP lab): routes all MCP traffic through the egress proxy with
# the lab identity, then starts the MCP Inspector. The container is only on the internal network mcp-lab,
# where the egress proxy is the only peer; there is no route to anything else.
#
# The proxy token is read from a file ($ABOX_STATE/secrets/egress/mcp-lab/, `just lab-init`), so that it does not
# appear in the compose file, in .env or in `podman inspect`.
set -eu

CLIENT=mcp-lab.inspector
TOKEN_FILE=/config/secrets/inspector.token

if [ ! -r "$TOKEN_FILE" ]; then
  echo "ERROR: $TOKEN_FILE missing - run 'just lab-init' in egress/" >&2
  exit 1
fi
token=$(tr -d '[:space:]' <"$TOKEN_FILE")
case $token in
  "" | *[!A-Za-z0-9_-]*) echo "ERROR: $TOKEN_FILE is not a valid proxy token" >&2; exit 1 ;;
esac

proxy="http://$CLIENT:$token@egress-proxy:8888"
unset token
export HTTPS_PROXY="$proxy" HTTP_PROXY="$proxy" https_proxy="$proxy" http_proxy="$proxy"
export NO_PROXY=localhost,127.0.0.1,::1 no_proxy=localhost,127.0.0.1,::1

exec mcp-inspector "$@"
