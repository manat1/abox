#!/usr/bin/env bash
# Creates the egress interception PKI:
#   <PKI_DIR>/root/ca.{key,crt}            Root CA (10y). Keep the key offline; distribute ca.crt to the VMs.
#   <PKI_DIR>/intermediate/ca.{key,crt}    Issuing CA used by mitmproxy (default 397d, pathlen 0, EKU serverAuth).
#   <PKI_DIR>/mitmproxy/mitmproxy-ca.pem   Intermediate key + cert + root cert (format expected by mitmproxy).
#   <PKI_DIR>/abox-egress-root-ca.crt     Copy of the root certificate for distribution.
#
# Usage: scripts/init-ca.sh                  create what is missing
#        scripts/init-ca.sh --renew-intermediate
set -euo pipefail

cd "$(dirname "$0")/.."
# Default: secrets/egress/pki in the repository root (outside the code directory).
PKI="${PKI_DIR:-../secrets/egress/pki}"
CA_ORG="${CA_ORG:-Agent Platform}"
ROOT_CN="${ROOT_CA_CN:-Agent Egress Root CA}"
INT_CN="${INT_CA_CN:-Agent Egress Interception CA}"
ROOT_DAYS="${ROOT_CA_DAYS:-3650}"
INT_DAYS="${INT_CA_DAYS:-397}"

renew_intermediate=false
case "${1:-}" in
  --renew-intermediate) renew_intermediate=true ;;
  "") ;;
  *) echo "usage: $0 [--renew-intermediate]" >&2; exit 2 ;;
esac

umask 077
mkdir -p "$PKI/root" "$PKI/intermediate" "$PKI/mitmproxy"

if [[ ! -f "$PKI/root/ca.key" ]]; then
  echo ">> creating root CA: $ROOT_CN"
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-384 -out "$PKI/root/ca.key"
  openssl req -x509 -new -key "$PKI/root/ca.key" -sha384 -days "$ROOT_DAYS" \
    -subj "/O=$CA_ORG/CN=$ROOT_CN" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" \
    -out "$PKI/root/ca.crt"
  renew_intermediate=true
else
  echo ">> root CA exists: $PKI/root/ca.crt"
fi

if [[ ! -f "$PKI/intermediate/ca.key" || "$renew_intermediate" == true ]]; then
  echo ">> creating intermediate CA: $INT_CN"
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$PKI/intermediate/ca.key.new"
  openssl req -new -key "$PKI/intermediate/ca.key.new" -subj "/O=$CA_ORG/CN=$INT_CN" \
    -out "$PKI/intermediate/ca.csr"
  ext="$(mktemp)"
  trap 'rm -f "$ext"' EXIT
  cat >"$ext" <<'EOF'
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,digitalSignature,keyCertSign,cRLSign
extendedKeyUsage=serverAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid:always
EOF
  openssl x509 -req -in "$PKI/intermediate/ca.csr" -CA "$PKI/root/ca.crt" -CAkey "$PKI/root/ca.key" \
    -CAcreateserial -sha384 -days "$INT_DAYS" -extfile "$ext" -out "$PKI/intermediate/ca.crt.new"
  mv "$PKI/intermediate/ca.key.new" "$PKI/intermediate/ca.key"
  mv "$PKI/intermediate/ca.crt.new" "$PKI/intermediate/ca.crt"
  rm -f "$PKI/intermediate/ca.csr"
else
  echo ">> intermediate CA exists: $PKI/intermediate/ca.crt"
fi

openssl verify -CAfile "$PKI/root/ca.crt" "$PKI/intermediate/ca.crt" >/dev/null

# mitmproxy: private key, signing certificate, then chain.
openssl pkey -in "$PKI/intermediate/ca.key" >"$PKI/mitmproxy/mitmproxy-ca.pem"
cat "$PKI/intermediate/ca.crt" "$PKI/root/ca.crt" >>"$PKI/mitmproxy/mitmproxy-ca.pem"
# The container copies this file into its tmpfs at start; it must be readable by the container user.
chmod 644 "$PKI/mitmproxy/mitmproxy-ca.pem"
install -m 644 "$PKI/root/ca.crt" "$PKI/abox-egress-root-ca.crt"

echo
openssl x509 -in "$PKI/intermediate/ca.crt" -noout -subject -issuer -enddate
echo ">> distribute to VMs: $PKI/abox-egress-root-ca.crt"
echo ">> SHA256 fingerprint: $(openssl x509 -in "$PKI/root/ca.crt" -noout -fingerprint -sha256 | cut -d= -f2)"
