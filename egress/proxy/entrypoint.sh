#!/bin/sh
# Container entrypoint: prepares the mitmproxy confdir in tmpfs and starts mitmdump.
set -eu

CONF=/tmp/mitmproxy
mkdir -p "$CONF"
chmod 700 "$CONF"

# Console and log file: all output below also goes to <LOG_DIR>/<LOG_NAME>-YYYY-MM-DD.log ($ABOX_STATE/logs on the host).
if [ -n "${LOG_DIR:-}" ]; then
  mkfifo /tmp/log.fifo
  python3 /config/proxy/logtee.py "$LOG_DIR" "${LOG_NAME:-egress-proxy}" </tmp/log.fifo &
  exec >/tmp/log.fifo 2>&1
fi

if [ ! -r /config/pki/mitmproxy-ca.pem ]; then
  echo "ERROR: /config/pki/mitmproxy-ca.pem missing - run 'just ca' first" >&2
  exit 1
fi
if [ ! -r /config/clients/clients.yaml ]; then
  echo "ERROR: /config/clients/clients.yaml (\$ABOX_STATE/clients/) missing - run 'just add-client <name>' first" >&2
  exit 1
fi
cp /config/pki/mitmproxy-ca.pem "$CONF/mitmproxy-ca.pem"
chmod 600 "$CONF/mitmproxy-ca.pem"

# Upstream trust: public roots plus corporate CAs (needed if the upstream proxy intercepts TLS itself).
bundle="$CONF/upstream-ca-bundle.pem"
cat "$(python3 -c 'import certifi; print(certifi.where())')" >"$bundle"
for f in /config/ca/*.pem /config/ca/*.crt; do
  [ -f "$f" ] && { cat "$f"; echo; } >>"$bundle"
done

set -- \
  -s /config/proxy/egress_addon.py \
  --set confdir="$CONF" \
  --listen-host 0.0.0.0 --listen-port 8888 \
  --set connection_strategy=lazy \
  --set onboarding=false \
  --set http3=false \
  --set block_global=false \
  --set ssl_verify_upstream_trusted_ca="$bundle" \
  --set egress_max_request_body="${MAX_REQUEST_BODY:-10m}" \
  --set flow_detail=0 \
  --set egress_policy=/config/policy/policy.yaml \
  --set egress_clients=/config/clients/clients.yaml \
  --set egress_credentials=/config/credentials/credentials.json \
  --set egress_log_query_values="${LOG_QUERY_VALUES:-false}" \
  "$@"

# Name of the host: host.containers.internal (podman) or host.docker.internal (Docker Desktop).
case ${UPSTREAM_PROXY:-} in
  *host.containers.internal*)
    python3 -c 'import socket; socket.getaddrinfo("host.containers.internal", None)' 2>/dev/null \
      || UPSTREAM_PROXY=$(printf '%s' "$UPSTREAM_PROXY" | sed 's/host\.containers\.internal/host.docker.internal/') ;;
esac

# Fallback: if the upstream proxy (e.g. a local proxy on the host) is not reachable at startup,
# connect directly (UPSTREAM_PROXY_FALLBACK=direct, default) or refuse to start (=fail).
if [ -n "${UPSTREAM_PROXY:-}" ] && ! python3 -c '
import socket, sys, urllib.parse
u = urllib.parse.urlsplit(sys.argv[1])
socket.create_connection((u.hostname, u.port or 8888), timeout=3).close()
' "$UPSTREAM_PROXY" 2>/dev/null; then
  case "${UPSTREAM_PROXY_FALLBACK:-direct}" in
    direct)
      echo "egress proxy: WARNING upstream proxy ${UPSTREAM_PROXY} unreachable - falling back to direct mode" >&2
      UPSTREAM_PROXY= ;;
    *)
      echo "ERROR: upstream proxy ${UPSTREAM_PROXY} unreachable (UPSTREAM_PROXY_FALLBACK=${UPSTREAM_PROXY_FALLBACK})" >&2
      exit 1 ;;
  esac
fi

if [ -n "${UPSTREAM_PROXY:-}" ]; then
  set -- --mode "upstream:${UPSTREAM_PROXY}" "$@"
  [ -n "${UPSTREAM_PROXY_AUTH:-}" ] && set -- --set upstream_auth="${UPSTREAM_PROXY_AUTH}" "$@"
  echo "egress proxy: upstream mode via ${UPSTREAM_PROXY}"
else
  echo "egress proxy: direct mode (no upstream proxy)"
fi

exec mitmdump "$@"
