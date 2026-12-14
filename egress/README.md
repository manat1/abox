# egress-proxy (abox)

Part of [abox](../README.md). This document explains how the proxy, policies, credentials and git brokers work;
day to day you use them through `abox` (`abox proxy setup`, `abox policy --box <box>`, `abox cred add --box <box>`,
`abox logs`, `abox proxy update`). The `just` commands run in the folder `egress/` and are for development and
special cases ([Development](#development-egressjustfile)).

Egress proxy for agent VMs based on [mitmproxy](https://mitmproxy.org), with TLS interception through its own
root CA. Every VM authenticates with `Proxy-Authorization`. Policies match on **client/group, domain, port,
method, URL path, query parameters, headers and JSON values in the body**.

```text
VM (HTTPS_PROXY=http://<vm>:<token>@proxy:8888, trusts the root CA)
  │  CONNECT host:443 + Proxy-Authorization
  ▼
mitmproxy (egress_addon.py)
  1. Auth:       client + token (sha256 hash) [+ optional source CIDR]  → else 407
  2. CONNECT:    pre-check client/group + host + port                   → else 403 (no TLS interception)
  3. TLS:        certificate signed by the intermediate; SNI must match the CONNECT target
                 (exception: passthrough rules without inspection)
  4. Request:    method, path, query, headers, JSON body → first matching rule decides → 403 + audit log
  ▼
upstream proxy (optional, e.g. host.containers.internal:3128) → Internet
```

## Structure

| Path | Content |
| --- | --- |
| [compose.yaml](compose.yaml) | mitmproxy and MCP lab containers (read-only, no capabilities, unprivileged user); mounts: [../docs/development.md](../docs/development.md#containers) |
| [proxy/egress_addon.py](proxy/egress_addon.py) | mitmproxy add-on: auth, policy enforcement, audit log, hot reload |
| [proxy/policy_engine.py](proxy/policy_engine.py) | policy engine (no mitmproxy dependency, testable) |
| [proxy/policyctl.py](proxy/policyctl.py) | CLI: create/rotate/delete clients, check the policy, evaluate requests |
| [proxy/entrypoint.sh](proxy/entrypoint.sh) | starts `mitmdump` (upstream mode, CA bundle, safe defaults) |
| [../policy/policy.yaml](../policy/policy.yaml) | entry point: global rules (guards, VM provisioning, all agents), list of rule files (`include`), reference in the header comment |
| `../policy/policy-docker.yaml`, `policy-agent-<agent>.yaml` | Docker daemons or one agent type in all boxes (restricted to the group) |
| [../policy/examples/](../policy/examples/) | templates: `brokers.conf` and git policies (`abox proxy setup` copies them to `$ABOX_HOME/git/`), `clients.yaml` |
| [scripts/init-ca.sh](scripts/init-ca.sh) | creates the root CA + intermediate CA |
| [git-broker/](git-broker/) | Git-over-SSH broker (OpenSSH with a forced command), one instance per line of `brokers.conf` ([brokers.sh](git-broker/brokers.sh) generates the Compose services) |
| [mcp-lab/](mcp-lab/) | MCP lab: entrypoint of the MCP Inspector (proxy identity) and TCP relay for the browser |
| `$ABOX_HOME/policy/<name>.yaml` | own rules for all boxes (no scope; e.g. research hosts, MCP lab with `groups: [abox-mcp-lab]`) |
| `$ABOX_HOME/boxes/<box>/policy.yaml` | rules for one box only (restricted to its identities; `abox policy --box <box>`) |
| `$ABOX_HOME/git/brokers.conf` | git brokers: name, upstream, listen port, policy file (one line per broker) |
| `$ABOX_HOME/git/<policy>.yaml` | git rules per broker instance: client/group × repo × fetch/push (file name from `brokers.conf`) |
| `$ABOX_HOME/ca/` | corporate CAs that proxy and brokers trust upstream (e.g. if the corporate proxy breaks up TLS itself) |
| `$ABOX_HOME/egress.env` | settings (from [.env.example](.env.example)): upstream proxy, ports, `POLICY_*` |
| `$ABOX_STATE/clients/clients.yaml` | VM identities: token hashes, groups, git keys |
| `$ABOX_STATE/credentials/` | credential profiles (`abox cred add`) |
| `$ABOX_STATE/secrets/egress/pki/` | generated CA files |
| `$ABOX_STATE/secrets/egress/git-broker/` | host key of the brokers (shared by all instances) |
| `$ABOX_STATE/secrets/egress/git-broker-<name>/` | upstream key and pinned upstream host keys of one broker instance |
| `$ABOX_STATE/compose.brokers.yaml` | Compose services of the brokers, generated from `brokers.conf` on every `just` call (do not edit) |
| `$ABOX_STATE/secrets/egress/mcp-lab/` | proxy token of the identity `mcp-lab.inspector` |
| `$ABOX_STATE/logs/` | log files of proxy and brokers |

## Setup

```sh
abox proxy setup   # egress.env, brokers.conf and git policies from the templates, CA, broker keys, broker image, start
abox proxy status  # are proxy and brokers running, does the proxy answer?
abox proxy update  # update images, replace running containers (--latest: raise pinned versions)
```

Then check `$ABOX_HOME/egress.env` (`UPSTREAM_PROXY`, `POLICY_*`) and `$ABOX_HOME/git/brokers.conf`, and register
the printed broker keys at the git servers. Prerequisites: Podman or Docker, `just`, `openssl`.

The Justfile chooses the engine itself: `ENGINE` (`podman`/`docker`) if set, else the engine in which the abox
containers already run, else the first reachable one (Podman before Docker). `just help` shows it. For
`podman compose`, `podman-compose` or `docker-compose` as the provider is enough: only `build`, `pull`, `up`,
`stop`, `down` and `config --services` are used from the Compose program, everything else goes directly through
the engine. `COMPOSE` sets an own Compose command. When switching the engine, run `just down` with the old one
first (`ENGINE=docker just down`), otherwise the ports are taken. `host.containers.internal` in `UPSTREAM_PROXY`
works for both (Docker Desktop turns it into `host.docker.internal`).

## PKI

`abox proxy setup` (`just ca`) creates in `$ABOX_STATE/secrets/egress/pki/`:

- **Root CA** (`root/`, EC P-384, 10 years). Only `abox-egress-root-ca.crt` is distributed to the VMs. Store the
  root key offline after creation. It is only needed to renew the intermediate.
- **Intermediate CA** (`intermediate/`, EC P-256, 397 days, `pathlen:0`, EKU `serverAuth`). Only this key goes
  into the container (`mitmproxy/mitmproxy-ca.pem` = key + intermediate + root). It is copied to a tmpfs at
  start.

Renew: `just ca-renew && just recreate`. The VMs need no change, because the root CA stays the same. Names and
lifetimes can be set with `CA_ORG`, `ROOT_CA_CN`, `INT_CA_CN`, `ROOT_CA_DAYS` and `INT_CA_DAYS`.

## Connecting a VM without abox

abox sets up its boxes itself. Another VM needs the root CA, an identity (`just add-client`, see below) and the
proxy variables:

```sh
# Install the root CA (Debian/Ubuntu)
sudo cp abox-egress-root-ca.crt /usr/local/share/ca-certificates/ && sudo update-ca-certificates
# RHEL/Fedora: /etc/pki/ca-trust/source/anchors/ + update-ca-trust

export HTTPS_PROXY=http://vm-agent-01:<token>@<proxy-host>:8888
export HTTP_PROXY=$HTTPS_PROXY NO_PROXY=localhost,127.0.0.1
# Runtimes with their own CA store:
export NODE_EXTRA_CA_CERTS=/usr/local/share/ca-certificates/abox-egress-root-ca.crt
export REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
```

In addition, a firewall must block the VMs' direct egress so that only the proxy is reachable. Without this
block, the proxy can be bypassed.

## Clients (VM identities)

`abox up --box <box>` creates the identities of a box itself. By hand (in `egress/`):

```sh
just add-client vm-build-01 --group build --cidr 10.20.0.15/32 --description "Build runner"
just rotate-client vm-build-01      # new token, the old one becomes invalid
just remove-client vm-build-01
```

`$ABOX_STATE/clients/clients.yaml` holds only the SHA-256 hash of a 256-bit random token. `disabled: true`
blocks a VM; through hot reload this also applies to connections that are already open. `source_cidrs` binds
the identity to source networks. Note: with rootless Podman and port forwarding (e.g. on macOS), the proxy sees
the gateway IP instead of the real VM IP.

## Policies

See the header comment in [../policy/policy.yaml](../policy/policy.yaml). The rules are spread over three levels
and several files. `policy.yaml` lists them under `include` in evaluation order (own rules first, then the files
in order; the first matching rule wins):

```yaml
rules:                                   # global rules (tool), before all files
  - {name: deny-destructive-methods, match: {methods: [DELETE]}, action: deny}
include:
  - {dir: ../site}                                              # $ABOX_HOME/policy/*.yaml, unrestricted
  - {boxes: ../boxes}                                           # $ABOX_HOME/boxes/<box>/policy.yaml, each only <box>.*
  - {file: policy-agent-copilot.yaml, groups: [abox-copilot]}   # only clients of this group
  - policy-x.yaml                                               # unrestricted
```

`box` and `groups` restrict all rules of the file in addition to their own `clients`/`groups`. A box file can
therefore never allow anything for another box. The global rules in `policy.yaml` apply before all files: what
they allow or deny, no other file can change.

- `{dir: ../site}` includes every `<name>.yaml` in `$ABOX_HOME/policy/` (in the container `/config/site`, sorted
  by name; not files starting with `_`). These rules apply as written, that is to **every** identity unless
  they restrict themselves with `clients`/`groups`. They come before the box rules: a box cannot override own
  rules.
- `{boxes: ../boxes}` includes the `policy.yaml` of every box (in the container `/config/boxes`); the proxy
  derives the scope `box: <box>` from the folder name. New boxes therefore need no entry; `abox new` creates the
  file and the proxy loads it automatically.

Structure of a rule:

```yaml
default_action: deny
rules:                         # the first matching rule wins
  - name: llm-chat
    groups: [agents]           # or clients: [vm-agent-01]
    match:
      hosts: [api.openai.com]  # exact, "*.example.com", glob, "~regex"
      methods: [POST]
      paths: [/v1/chat/completions]   # "*" = one segment, "**" = any depth
      query:
        api-version: {in: ["2024-10-21"], optional: true}
      headers:
        content-type: {prefix: application/json}
      json:
        model: [gpt-4.1, gpt-4.1-mini]              # list = in
        max_tokens: {type: integer, lte: 8192, optional: true}
        "messages[*].role": {in: [system, user, assistant, tool]}
        "tools[*].type": {not_in: [web_search], optional: true}
    action: allow              # allow | deny | passthrough
    # upstream_tls_verify: false   # only for LAN devices with a self-signed certificate, see below
```

Test policies before rolling them out (in `egress/`):

```sh
just eval --client vm-agent-01 POST https://api.openai.com/v1/chat/completions \
  --json '{"model":"gpt-4.1","messages":[{"role":"user","content":"hi"}]}'
# connect: allow  rule=llm-chat-completions
# request: allow  rule=llm-chat-completions
```

Changes to `policy.yaml`, to all included files (also new ones in `$ABOX_HOME/policy/` and new boxes) and to
`clients.yaml` take effect without a restart. Changes to the Python code (`proxy/*.py`) need `just recreate`. An
invalid file is rejected and logged; the previous policy stays active. On macOS with a Podman machine, taking
over a change can take a few seconds because of virtiofs caching.

### Local credentials

`abox cred add --box <box>` takes `Authorization` and `Cookie` headers from a cURL command, or a bare token
(API key, personal access token): if the pasted text is not a cURL command, the CLI asks for the host or an
HTTPS URL and stores `Authorization: Bearer <token>`. A token that already starts with `Bearer ` or `token `
stays as it is. Basic auth and cookies work only through cURL. The clipboard is cleared after reading. The
credentials are allowed for the box agent, optionally also for `shell` and `vscode`
(`abox cred add --box <box> --identity shell --identity vscode`). A profile therefore belongs to exactly one box:
`abox cred list --box <box>` shows only its profiles, `abox cred rm --box <box> --host <host>` removes only its
own. For special cases (groups, several boxes), `just credentials` in `egress/` asks freely for client IDs and
groups. The tool derives the exact host from the URL and stores the values separately with file mode `600` under
`$ABOX_STATE/credentials/` (read-only in the container). The proxy replaces these headers only after a
successful policy check, and only for the matching host and allowed client or group. For these requests it
removes `Set-Cookie` from the response. TLS passthrough connections cannot be injected.

```sh
abox cred add --box mybox                 # agent of mybox
abox cred list --box mybox
abox cred rm --box mybox --host api.example.com
```

After saving, updating or removing a profile, the CLI restarts only the `egress-proxy`, so the changes take
effect immediately. If the restart fails, the files stay saved or removed; the CLI reports the error together
with the `just recreate-proxy` command to run again. Allow credentials only for necessary hosts and dedicated
clients or groups; an egress allow rule for the host is still required. The input (cURL command or token) is
neither shown nor executed.

### Services on the host (e.g. oMLX)

A service that listens only on `127.0.0.1` on the Mac (e.g. a local model server) is reachable for the boxes
through the proxy as `host.containers.internal:<port>` (with Docker also `host.docker.internal`). For these hosts
(option `egress_local_hosts`, default `credentials.LOCAL_HOSTS`):

- The proxy always connects **directly**, never through the upstream proxy, which can neither reach nor resolve
  them.
- Credential profiles are also injected over **HTTP** (otherwise only HTTPS), because the request does not leave
  the Mac. `abox cred add` therefore also accepts `http://host.containers.internal:<port>/…`; for other hosts
  only HTTPS.
- `host.containers.internal` leads to **every** service on the Mac's localhost. Always restrict rules for it
  with `ports: [<port>]` and paths.

Example: pi in a box `mybox` uses only oMLX (OpenAI API on port 8000) and no cloud models
(in `$ABOX_HOME/boxes/mybox/policy.yaml`):

```yaml
- name: mybox-omlx-chat
  clients: [mybox.pi]
  match:
    hosts: [host.containers.internal]
    ports: [8000]
    schemes: [http]
    methods: [POST]
    paths: [/v1/chat/completions]
    json:
      model: [Qwen2.5-Coder-14B-Instruct-4bit]
  action: allow
```

In pi, oMLX is a provider in `~/.pi/agent/models.json` (`baseUrl: http://host.containers.internal:8000/v1`,
`api: openai-completions`, `apiKey` only a placeholder); the proxy injects the real key
(`abox cred add --box mybox`, host `host.containers.internal`).

### Semantics and safeguards

- **Paths** are normalized before matching: percent decoding, `//` becomes `/`, `.`/`..` are resolved. Bypasses
  such as `/a/%2e%2e/b` therefore do not work.
- **Multiple values** (repeated query parameters, `[*]` in the JSON path) must *all* match by default
  (`match: all`). For deny rules, `match: any` is usually what you want.
- **Missing values** do not match, except with `optional: true` or `present: false`. `query_strict: true` also
  rejects parameters that are not listed.
- **JSON**: strict types (`"10"` ≠ `10`, `0` ≠ `false`). Bodies with duplicate keys and bodies that cannot be
  parsed meet no JSON condition. `Content-Encoding` (gzip etc.) is decoded first.
- **Domain fronting**: the Host header and TLS SNI must match the CONNECT target.
- **Ports**: without `ports`, only 80 and 443 apply (`ports: "*"` for all).
- **Non-HTTP traffic** in CONNECT tunnels is blocked. HTTP/3 is disabled. For endpoints with certificate pinning
  or mTLS there is `action: passthrough`, which can only be combined with client/group/host/port and allows no
  inspection.
- **Not verifying the upstream certificate**: `upstream_tls_verify: false` on a rule turns off the check of the
  server certificate (chain and host name) only for HTTPS requests that this rule allows, e.g. for a LAN device
  with a self-signed certificate without a matching host name. Towards the client nothing changes (interception
  with the proxy CA, policy per request). Only with `action: allow` and exact `hosts` (no wildcards, globs or
  regex). Credential profiles are never injected into such requests. The decision is made per upstream
  connection at the first request; further requests on the same connection reuse it. The log shows
  `tls=noverify`.
- Request bodies are always buffered completely, so JSON rules see the whole body. Requests above
  `MAX_REQUEST_BODY` (default 10 MB) are rejected with 413. Responses are not inspected and are streamed
  unbuffered (large downloads, SSE token streaming of LLM APIs).

### Known limits

- `Proxy-Authorization` travels in clear text between VM and proxy (basic auth). Proxy and VMs should therefore
  run in an isolated network or behind WireGuard/IPsec.
- WebSocket upgrades are checked, the individual messages afterwards are not.
- There are no checks on form bodies (`application/x-www-form-urlencoded`, multipart). Allow lists with JSON
  conditions are therefore safer than deny rules.
- Targets with internal IPs are not blocked automatically. Define allowed hosts deliberately.

## MCP lab (MCP Inspector)

To explore remote MCP servers and derive policies, the
[MCP Inspector](https://github.com/modelcontextprotocol/inspector) (official image, version in
[compose.yaml](compose.yaml)) runs as a container next to the proxy, independent of any box:

```text
browser (host) ── 127.0.0.1:6274 ──► mcp-inspector-ui (relay, networks egress + mcp-lab)
                                        │
                                        ▼  network mcp-lab (internal: no gateway, no Internet, no host)
                                     mcp-inspector ── HTTPS_PROXY (mcp-lab.inspector) ──► egress-proxy:8888
                                                                                            │ own rules,
                                                                                            │ token injection, audit log
                                                                                            ▼
                                                                                         MCP server
```

- The Inspector is attached only to the internal network `mcp-lab`. Its only peer there is the egress proxy.
  External names do not resolve, direct IPs and the host are unreachable. Every request therefore goes through
  the proxy, with its own identity `mcp-lab.inspector` (group `abox-mcp-lab`). Box rules never apply to it, and
  the lab rules never to a box.
- Docker publishes no ports of containers in internal networks. A small TCP relay
  ([mcp-lab/relay.mjs](mcp-lab/relay.mjs), same image) therefore provides browser access, only on `127.0.0.1`.
  The boxes cannot reach these ports: their firewall allows only the proxy and broker ports.
- Tokens of the MCP servers stay in the proxy (`just lab-cred`, like `abox cred add`). Authentication stays empty
  in the Inspector. The Inspector's own secrets (e.g. headers entered in the UI) are kept only in memory
  (`MCP_INSPECTOR_SECRET_STORE=memory`); the volume `mcp-lab-data` stores only the server list.
- `just start` does not start the lab (Compose profile `mcp-lab`). `just stop` and `just down` include it.
- The lab has no rules in the repository. The servers it may explore are listed in `$ABOX_HOME/policy/`
  (e.g. `mcp-lab.yaml`), each rule with `groups: [abox-mcp-lab]`, otherwise it would apply to all identities.

```sh
just lab                 # once identity + token (lab-init), then start the Inspector → http://localhost:6274
just lab-cred            # store the token of an MCP server: copy the API key, Enter, enter host/URL
just lab-cred list       # or rm <host>
just lab-logs            # audit log of the lab only, with mcp=<method>[:<tool>]
just lab-stop
```

In the browser: transport **Streamable HTTP**, URL of the server (e.g. `https://wiki.example.com/mcp`), no
authentication. Without a stored token a server answers with 401, and the Inspector offers OAuth. This is
deliberately not allowed (the lab rule allows only `/mcp`, not `/.well-known/oauth-*` and the login paths): with
OAuth, the token would be with the client. Store an API key with `just lab-cred` instead, e.g. for Outline:
create and copy it under Settings → API Keys, `just lab-cred`, Enter, enter `wiki.example.com` (or the server's
URL) as host. Without a browser there is the CLI mode:

```sh
podman exec abox_mcp-inspector_1 sh /lab/entrypoint.sh --cli https://wiki.example.com/mcp --transport http --method tools/list
```

Deriving a policy: allow the server broadly in `$ABOX_HOME/policy/mcp-lab.yaml` with `groups: [abox-mcp-lab]`
(host, `/mcp`, GET/POST), try it in the Inspector, read the needed methods and tools in `just lab-logs`, then
write narrow rules for the box agent and check them with `just eval`:

```yaml
- name: mybox-outline-mcp-read
  clients: [mybox.pi]
  match:
    hosts: [wiki.example.com]
    paths: [/mcp]
    methods: [POST]
    json:
      method: tools/call
      params.name: [search_documents, read_document]
  action: allow
```

Use a read-only API key for exploring: the lab rule does not restrict `tools/call`. Credential profiles apply per
host: if a box agent later uses the same server, lab and box share the same token (`just credentials`, allow
both clients).

## Git over SSH (git broker)

Git servers are often reachable over SSH only (e.g. GitLab on port 2222). An HTTP proxy cannot inspect SSH,
so there is a separate broker:

```text
VM: git@gitlab.example.com:team/repo.git ──ssh (agent key)──> 192.168.5.2:2223 = git-broker (host 127.0.0.1:2223)
  sshd: AuthorizedKeysCommand maps the key to an identity from $ABOX_STATE/clients/clients.yaml
        (restrict,command="git-broker.py <client>": no shell, no PTY, no forwarding)
  git-broker.py: check SSH_ORIGINAL_COMMAND → policy of the instance ($ABOX_HOME/git/<policy>.yaml) → audit log
        └─ ssh -i <broker key> git@gitlab.example.com:2222 "git-upload-pack 'team/repo.git'"
```

- Only `git-upload-pack` and `git-upload-archive` (fetch), `git-receive-pack` (push) and `git-lfs-authenticate`
  are allowed. Repo paths are validated (no `..`, only safe characters) and passed on re-quoted.
- The real upstream key stays in the broker. The VMs have only their own keys, which are valid only at the
  broker. Block them with `disabled: true` or `just remove-ssh-keys <client>`, without a restart.
- The SSH keys belong to the existing identities in `clients.yaml` (`ssh_keys`). Groups therefore apply to HTTP
  and Git alike.

`abox proxy setup` sets up the keys (`just git-broker-init`) and prints the public keys. By hand, in `egress/`:

```sh
just git-broker-init                         # broker host key, keys + pinned host keys of all brokers (check the fingerprints!)
# Register the printed public keys at each git server, ideally on a service account
# with access only to the needed projects. It limits everything the policy allows.
just add-ssh-key vm-agent-01 < vm-key.pub    # assign a key to an identity
just git-eval --client vm-agent-01 push team/repo   # policy of the first broker; otherwise --broker <name>
just start                                   # starts egress-proxy and all git brokers
```

The rules in an instance's policy file are read again on every connection. Placeholders `${POLICY_*}` (e.g. your
own GitLab namespace) come from `egress.env`. Code changes to the broker need
`just git-broker-build && just recreate`. `just update` (= `abox proxy update`) pulls the mitmproxy image again,
rebuilds the broker without cache on the latest Alpine patch level and replaces running containers;
`just versions` shows the image versions and whether newer releases are available. The broker connects to the
git server directly, not through mitmproxy, and the target is fixed (upstream in `brokers.conf`). The image gets
the corporate CAs from `$ABOX_HOME/ca/` at build time (for `apk` behind a corporate proxy).

On the VM side (box), `GIT_SSH_COMMAND` makes `git@gitlab.example.com:…` go to the broker with the agent's key.
Remote URLs stay unchanged.

### Multiple git servers (brokers.conf)

SSH does not transmit the target host (unlike SNI with TLS). Each git server therefore gets its own broker
instance with its own port, upstream key and policy. The broker host key and the agent keys are the same for all
instances. The instances are listed in `$ABOX_HOME/git/brokers.conf`, one per line, any number of them:

```text
# name    upstream                        listen  policy
github    git@github.com:22               2222    git-policy-github.yaml
gitlab    git@gitlab.example.com:2222     2223    git-policy-gitlab.yaml
```

| Field | Meaning |
| --- | --- |
| `name` | container `git-broker-<name>`, secrets in `secrets/egress/git-broker-<name>/`, log `logs/git-broker-<name>-*.log` |
| `upstream` | `[<user>@]<host>[:<port>]` of the git server (default user `git`, port 22) |
| `listen` | host port `127.0.0.1:<listen>`, from the VM `192.168.5.2:<listen>` |
| `policy` | policy file in `$ABOX_HOME/git/`; if it is missing, `just init` creates it from `policy/examples/` |

From it, the Justfile generates `$ABOX_STATE/compose.brokers.yaml` on every call and passes it to Compose with
`-f`. An invalid line stops every `just` call with the file name and line number. Before every start,
`_broker-sync` removes the containers of brokers that are no longer in `brokers.conf` or whose line has changed.
`up` then creates them again.

```sh
just init                                    # create missing policy files from the templates
just git-broker-init <name>                  # create the key, pin the host keys (check the fingerprints!)
# Register the public key at the git server: service/machine user with access only to the needed repos, or a deploy key
just git-eval --broker <name> --client vm-agent-01 push owner/repo
just start
```

If port 22 is blocked in the corporate network, use `git@ssh.github.com:443` as the upstream for GitHub (before
`git-broker-init`, so that the right host keys are pinned). Without `GIT_HOSTS` in `box.env`, the boxes use all
brokers (`<host>=<listen>`, the first one for the same host). With `GIT_HOSTS`, a box selects some of them, e.g.
`GIT_HOSTS="github.com=2222"`.

## Audit log

Every decision produces a key-value line on stdout (`abox logs [--box <box>]`, `just logs`). Like mitmproxy's
connection messages, the timestamp and client address (`[ip:port]`) come first as a prefix, so all lines of a
connection can be grouped (`just logs -a | grep 10.20.0.15:51234`).

```
[21:27:22.184][10.20.0.15:51234] dec=allow  clt=vm-agent-01 CONNECT example.com:443 rule=example tls=inspect
[21:27:22.255][10.20.0.15:51234] dec=allow  clt=vm-agent-01 GET https://example.com/search?q rule=example cred=token,cookie stat=200 dur=0.071s b=5120
[21:27:22.699][10.20.0.15:51240] dec=deny   clt=vm-agent-01 CONNECT www.example.org:443 rule=<default>
```

The fields in this order (some keys are abbreviated to keep the lines short):

| Field | Stands for | Meaning |
|---|---|---|
| `dec` | decision | `allow` / `deny` for the tunnel (`CONNECT`) or the single request, `unauth` (proxy auth failed); padded to the same width |
| `clt` | client | authenticated client |
| request (no key) | | `CONNECT host:port` or `METHOD scheme://host[:port]/path?query`; the port only if it differs from the default |
| `rule` | | the rule that decided (`<default>` if none matches) |
| `mcp` | | only for JSON-RPC bodies (MCP): method, for `tools/call` and `prompts/get` with the name (`tools/call:search`), `response` (the client's answer to a server request), `batch`; invalid names as `?`. Never arguments |
| `tls` | | for `CONNECT`: `inspect` (TLS is broken up, requests checked one by one) or `passthrough`; for requests `noverify` if the upstream certificate was not verified (`upstream_tls_verify: false`) |
| `stat` | status | only for allowed requests: HTTP status of the response |
| `dur` | duration | only for allowed requests: time until the end of the response |
| `b` | bytes | only for allowed requests: size of the response body in bytes |
| `cred` | credentials | only if injected: `token`, `cookie`, `token,cookie`, or `authorization` for another `Authorization` scheme; never the credential values |
| `reason`, `phase`, `error`, … | | additional details, e.g. the reason for a deny (not for `<default>`) |

Allowed requests are logged only when they are complete. Long streams (e.g. LLM responses) therefore appear only
at the end. If a request is aborted, the line has `error=` instead of `stat=`. Of the query, only the names are
logged, the values only with `LOG_QUERY_VALUES=true`. Values with spaces are quoted, empty fields are left out.

`just logs` colors `dec` and hides mitmproxy's connection messages (`client/server connect/disconnect`,
`Streaming response`). `just logs -a` shows all lines; `LOGS_HIDE` (regex) sets what is hidden.

The git broker writes JSON, with `"component":"git-broker"` as well as `repo` and `operation`.

## Log files

In addition to the console (`abox logs`), egress-proxy and all git brokers write every line to a daily file under
`$ABOX_STATE/logs/` (`abox denied --box <box>` evaluates them):

```text
logs/egress-proxy-YYYY-MM-DD.log
logs/git-broker-<name>-YYYY-MM-DD.log
```

Every line starts with date and time in the host's local time zone. mitmproxy lines are followed by a column
`conn=<port>` (client port, padded to 5 digits; empty for lines without a connection), then the message without
mitmproxy's own `[time][IP:port]` prefix:

```text
2026-11-22T16:56:57 conn=57542 dec=allow  clt=mybox.claude CONNECT api.anthropic.com:443 rule=anthropic-api tls=inspect
2026-11-22T16:56:57 conn=57542 dec=allow  clt=mybox.claude POST https://api.anthropic.com/v1/messages?beta rule=anthropic-api stat=200 dur=6.697s b=3821
2026-11-22T16:56:58 conn=4000  dec=deny   clt=mybox.shell CONNECT www.example.org:443 rule=<default>
```

The port groups all lines of a connection (`grep 'conn=57542 '`); the IP is always the gateway of the container
network and is therefore left out. The port is reused after a connection ends, so it is unique only together with
the time. `client connect`/`client disconnect` appear only on the console. The files contain no ANSI color codes;
`just logs` is colored, in an editor e.g. through a log highlighter extension. The Justfile takes the time zone
as a POSIX rule from `/etc/localtime` (incl. daylight saving time) and passes it to the containers as `TZ`. It
also applies to the time mitmproxy writes on the console. Override it with `ABOX_TZ` in the environment. Compose
used directly (without the Justfile) needs `ABOX_HOME` and `ABOX_STATE` in the environment and `--env-file`; the
time zone is then UTC. Files older than `LOG_KEEP_DAYS` (`egress.env`, default 30, `0` = keep all) are deleted at
the change of day. [proxy/logtee.py](proxy/logtee.py) does this; it reads the containers' output through a named
pipe. mitmdump or sshd stays PID 1. If the log directory is not writable, logging continues on the console only,
with a warning. After changes to `logtee.py`, the broker needs `just git-broker-build && just recreate`.

## Development (egress/Justfile)

General topics (layers, contract with the CLI, worktree, container mounts, git brokers):
[../docs/development.md](../docs/development.md). The recipes run in the folder `egress/` (`cd egress && just`;
from the root `just --justfile egress/Justfile <recipe>`). They read `ABOX_HOME` and `ABOX_STATE` from the
environment (same defaults as the CLI).

```sh
just init                                         # egress.env, brokers.conf and git policies in ABOX_HOME from the templates (existing ones stay)
just ca                                           # root CA + intermediate CA in $ABOX_STATE/secrets/egress/pki/
just add-client vm-agent-01 --group agents        # prints the token ONCE
just check                                        # validate policy + clients
just eval … | git-eval …                          # check requests or git access against the policies
just start | stop | down | recreate | recreate-proxy
just ensure-running                               # start if needed and check reachability
just curl vm-agent-01 <token> https://example.com # test request
just logs                                         # audit log (-a: all lines)
just status [-v] | versions | update [--latest]
just lab | lab-cred | lab-logs | lab-stop         # MCP lab
just test                                         # unit tests of the engine + end-to-end (real mitmdump, local HTTPS upstream, curl)
```

`policyctl` runs through `just` in the mitmproxy image, so no local Python is needed. Changes to `proxy/*.py` need
`just recreate`, changes to the broker `just git-broker-build && just recreate`.
