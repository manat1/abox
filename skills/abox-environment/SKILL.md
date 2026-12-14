---
name: abox-environment
description: >
  Rules of the abox sandbox this agent runs in: all network access goes through an egress proxy with
  an allow-list, TLS is intercepted, no sudo, git over SSH only via a broker, rootless Docker. Use it when
  a download, API call, git push, package install or Docker pull fails (403 egress_policy_denied, TLS or
  certificate errors, DNS failures, permission denied), or before setting up tooling in the box.
---

# Working inside an abox box

You run as the unprivileged user `agent` in a Linux VM (a "box"). The box is a sandbox: its limits are
intentional and enforced outside your reach. Work within them and tell the user what is blocked; never try
to get around them.

## Network: egress proxy with an allow-list

- Every connection goes through the egress proxy (`HTTPS_PROXY`/`HTTP_PROXY` are set). Direct connections,
  DNS lookups (`dig`, `nslookup`, `ping`), NTP and other ports are blocked by a firewall. That is expected;
  name resolution happens in the proxy.
- A host or request that the policy does not allow gets **HTTP 403** with the JSON body
  `{"error": "egress_policy_denied", "rule": ..., "reason": ...}` and the header `X-Egress-Policy`.
  For `CONNECT` the tunnel is refused.
- When a request is denied:
  1. Do not retry through other mirrors, other protocols, `--noproxy`, unsetting the proxy or similar.
  2. Tell the user the exact host (and path if relevant) and why it is needed.
  3. The user can list denied requests with `abox denied --box <box>` and allow hosts with `abox policy --box <box>`
     on the host. The proxy picks up the change within seconds, then retry.

## MCP servers

- Remote MCP servers of this box are configured by abox (read-only). Their traffic goes through the egress
  proxy like everything else, which adds the server's token: do not configure tokens or sign in with OAuth.
- A tool call answered with HTTP 403 (`egress_policy_denied`) means this tool is not allowed for the box.
  Tell the user the server and tool name; the user can allow it in the box policy. Do not add other MCP
  servers or call the server another way to get around it.

## TLS is intercepted

- The proxy re-signs TLS with its own CA. It is in the system bundle `/etc/ssl/certs/ca-certificates.crt`,
  and `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE` and `NODE_EXTRA_CA_CERTS` point to it.
- For a tool that ignores these variables, point its own CA setting to that bundle (e.g.
  `pip --cert`, `git -c http.sslCAInfo=...`, Java `-Djavax.net.ssl.trustStore...`).
- Never disable certificate verification (`-k`, `verify=False`, `NODE_TLS_REJECT_UNAUTHORIZED=0`,
  `strict-ssl=false`). If verification still fails, report it to the user.

## No root

- There is no `sudo` and no password. `apt-get install` is not possible for you.
- Install tools in user space instead: project dependencies (`npm install`, `uv`/`pip` in a venv),
  `pipx install`, `npm install --prefix ~/.local`, binaries in `~/.local/bin`.
- If a system package is really needed, ask the user; the box administrator installs it.

## Git

- `git clone git@<host>:group/repo.git` works unchanged for the git hosts of this box: SSH goes to a git
  broker, which checks the repository and the action (fetch/push) against a git policy and talks to the real
  server with its own key. There is no SSH key in your home and other SSH destinations are blocked.
- A denied fetch or push means the repository or the action is not allowed for this box. Tell the user;
  do not switch to HTTPS remotes or other accounts to get around it.

## Files

- `/workspace` is the host folder shared with the user, and the only place that survives recreating the
  box. Keep work there.
- Files in `/workspace` are seen by the user's tools on the host. Do not add or change git hooks,
  `.vscode/tasks.json`, `.envrc` or similar auto-run files unless the user asks for it.

## Docker (rootless)

- `docker` talks to a rootless daemon of the `agent` user. Containers get the proxy settings through the
  Docker client configuration; image pulls go through the proxy too.
- Containers do not trust the proxy CA by default. For TLS inside a container mount the bundle:
  `-v /etc/ssl/certs/ca-certificates.crt:/etc/ssl/certs/ca-certificates.crt:ro` (and set the tool's CA
  variable if it does not use the system bundle).
- Ports in the box are not exposed to the host. To open a service in the host browser, the user runs
  `abox tunnel --box <box> --port <port>` on the host; tell them which port.
