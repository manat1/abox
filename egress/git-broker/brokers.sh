#!/bin/sh
# Git broker instances from $ABOX_HOME/git/brokers.conf (one line per broker, see policy/examples/brokers.conf):
#
#   <name>  [<user>@]<host>[:<port>]  <listen port>  <policy file>
#
# POSIX sh + awk only: called on every `just` run in egress/ and box/, without Python dependencies on the host.
#
#   brokers.sh list <conf>                         name user host port listen policy (tab-separated, validated)
#   brokers.sh compose <conf> <egress dir> [<env>] compose services git-broker-<name> (YAML on stdout)
#   brokers.sh git-hosts <conf>                    default GIT_HOSTS of the boxes: "host=listen ..." (first per host)
#
# A missing conf file means no brokers. Invalid lines fail with the file and line number.
set -eu

usage() { echo "usage: brokers.sh list|git-hosts <conf> | compose <conf> <egress dir> [<env file>]" >&2; exit 2; }

list() {
  [ -f "$1" ] || return 0
  awk -v file="$1" '
    function fail(msg) { printf "%s:%d: %s\n", file, NR, msg > "/dev/stderr"; exit 1 }
    { sub(/#.*/, "") }
    NF == 0 { next }
    NF != 4 { fail("expected <name> [<user>@]<host>[:<port>] <listen port> <policy file> (got " NF " fields)") }
    {
      name = $1; up = $2; listen = $3; policy = $4
      if (name !~ /^[a-z0-9][a-z0-9-]*$/) fail("broker name must be lowercase letters, digits and - (got \"" name "\")")
      if (name in names) fail("broker name \"" name "\" given twice")
      names[name] = 1
      user = "git"; port = 22
      if (index(up, "@")) { user = substr(up, 1, index(up, "@") - 1); up = substr(up, index(up, "@") + 1) }
      if (index(up, ":")) { port = substr(up, index(up, ":") + 1); up = substr(up, 1, index(up, ":") - 1) }
      host = up
      if (user !~ /^[A-Za-z0-9._-]+$/) fail("invalid upstream user \"" user "\"")
      if (host !~ /^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$/) fail("invalid upstream host \"" host "\"")
      if (port !~ /^[0-9]+$/ || port < 1 || port > 65535) fail("invalid upstream port \"" port "\"")
      if (listen !~ /^[0-9]+$/ || listen < 1 || listen > 65535) fail("invalid listen port \"" listen "\"")
      if (listen in ports) fail("listen port " listen " is also used by broker \"" ports[listen] "\"")
      ports[listen] = name
      if (policy !~ /^[A-Za-z0-9_-][A-Za-z0-9._-]*\.ya?ml$/) fail("policy must be a .yaml file name in $ABOX_HOME/git/ (got \"" policy "\")")
      print name "\t" user "\t" host "\t" port "\t" listen "\t" policy
    }' "$1"
}

compose() {
  rows=$(list "$1")
  egress=$2
  # Placeholder values of the git policies (${POLICY_*}): only these settings of egress.env reach the brokers.
  vars=$( { [ -n "${3:-}" ] && [ -f "$3" ] && grep -oE '^POLICY_[A-Z0-9_]+' "$3"; } | sort -u | tr '\n' ' ' || true)
  echo "# Generated from \$ABOX_HOME/git/brokers.conf by egress/git-broker/brokers.sh on every just run - do not edit."
  if [ -z "$rows" ]; then echo "services: {}"; return; fi
  echo "services:"
  printf '%s\n' "$rows" | awk -F '\t' -v egress="$egress" -v vars="$vars" '
    function q(s) { gsub(/"/, "\\\"", s); return "\"" s "\"" }
    {
      svc = "git-broker-" $1
      print "  " svc ":"
      print "    build:"
      print "      context: " q(egress)
      print "      dockerfile: git-broker/Containerfile"
      print "      args:"
      print "        # Corporate CAs ($ABOX_HOME/ca/*.pem) for apk at build time, set by egress/Justfile."
      print "        CA_BUNDLE: ${ABOX_CA_BUNDLE:-}"
      print "    image: localhost/abox-git-broker:latest"
      # One image for all instances: the others wait for the first one (no parallel builds of the same image).
      if (NR == 1) first = svc; else print "    depends_on: [" first "]"
      print "    restart: unless-stopped"
      # Its line of brokers.conf: egress/Justfile (_broker-sync) recreates the container when the line changes.
      print "    labels:"
      print "      abox.broker.config: " q($1 " " $2 " " $3 " " $4 " " $5 " " $6)
      print "    read_only: true"
      print "    tmpfs: [/run, /tmp]"
      print "    cap_drop: [ALL]"
      print "    # sshd: privilege separation (setuid/setgid/chroot), entrypoint: chown of the key copies."
      print "    cap_add: [CHOWN, SETUID, SETGID, SYS_CHROOT, AUDIT_WRITE]"
      print "    security_opt: [\"no-new-privileges:true\"]"
      print "    environment:"
      print "      UPSTREAM_SSH_HOST: " q($3)
      print "      UPSTREAM_SSH_PORT: " q($4)
      print "      UPSTREAM_SSH_USER: " q($2)
      print "      GIT_POLICY: " q($6)
      print "      LOG_NAME: " svc
      print "      HOST_KEY: /config/hostkey/ssh_host_ed25519_key"
      print "      INIT_HINT: " q("just git-broker-init " $1)
      print "      TZ: ${ABOX_TZ:-UTC0}"
      print "      LOG_DIR: /logs"
      print "      LOG_KEEP_DAYS: ${LOG_KEEP_DAYS:-30}"
      n = split(vars, v, " ")
      for (i = 1; i <= n; i++) if (v[i] != "") print "      " v[i] ": ${" v[i] ":-}"
      print "    ports:"
      print "      - \"${LISTEN_ADDR:-127.0.0.1}:" $5 ":2222\""
      print "    volumes:"
      print "      - ${ABOX_HOME:?set by egress/Justfile}/git:/config/policy:ro"
      print "      - ${ABOX_STATE:?set by egress/Justfile}/clients:/config/clients:ro"
      print "      # Upstream key and pinned host keys of this instance only."
      print "      - ${ABOX_STATE:?set by egress/Justfile}/secrets/egress/" svc ":/config/secrets:ro"
      print "      # Host key shared by all instances (the VMs pin one key)."
      print "      - ${ABOX_STATE:?set by egress/Justfile}/secrets/egress/git-broker/ssh_host_ed25519_key:/config/hostkey/ssh_host_ed25519_key:ro"
      print "      - ${ABOX_STATE:?set by egress/Justfile}/logs:/logs"
      print "    networks: [egress]"
    }'
}

git_hosts() {
  rows=$(list "$1")
  [ -n "$rows" ] || return 0
  printf '%s\n' "$rows" | awk -F '\t' '!seen[$3]++ { printf "%s%s=%s", sep, $3, $5; sep = " " }'
}

[ $# -ge 2 ] || usage
cmd=$1; shift
case $cmd in
  list) [ $# -eq 1 ] || usage; list "$1" ;;
  compose) [ $# -ge 2 ] && [ $# -le 3 ] || usage; compose "$@" ;;
  git-hosts) [ $# -eq 1 ] || usage; git_hosts "$1" ;;
  *) usage ;;
esac
