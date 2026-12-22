# abox

abox lets coding agents (Claude Code, GitHub Copilot CLI, pi) work autonomously and securely on macOS. Each
agent runs in its own MicroVM ("box") without access to your Mac. A box can only reach the egress proxy and
the git broker; a firewall blocks everything else. The proxy checks every request against policies per
identity and injects credentials, so secrets never enter the VM. You control everything with one CLI, `abox`.

| Component | Built on | Runs in | Role |
| --- | --- | --- | --- |
| Box | [Lima](https://lima-vm.io) VM (`vz`, Debian 13), nftables, rootless Docker | Lima, one VM per box | runs one agent with its shell and containers |
| egress-proxy | [mitmproxy](https://mitmproxy.org) with own CA and policy addon | Podman or Docker container | TLS interception, policies, credential injection, audit log |
| git-broker | OpenSSH (Alpine), one instance per git server (`brokers.conf`) | Podman or Docker container | Git over SSH with repo and fetch/push rules |
| MCP lab (optional) | [MCP Inspector](https://github.com/modelcontextprotocol/inspector) | Podman or Docker container | explore MCP servers and derive policies |
| CLI | Python 3, [just](https://just.systems) | macOS host | `abox` |

To work on abox itself, see [docs/development.md](docs/development.md).

## At a glance

```text
macOS host
├── egress-proxy        (container, 127.0.0.1:8888) ──> upstream proxy (optional) ──> Internet
├── git-broker-<name>   (container per broker, e.g. 127.0.0.1:2222) ──> e.g. github.com:22 (Git over SSH)
└── Lima VM "<box>", one per box
    ├── nftables: egress ONLY to proxy and broker ports
    ├── admin user (Lima, sudo)
    └── user "agent" (no sudo): one agent + shell, rootless Docker, /workspace (shared with the host)
```

The editable diagram is [docs/overview.drawio](docs/overview.drawio).

## 1. Installation

abox needs a few tools on the Mac and installs itself as a symlink in `~/.local/bin`. The steps below lead
from a fresh Mac to a running agent.

### Prerequisites

| Tool | Version |
| --- | --- |
| [Lima](https://lima-vm.io/docs/installation/) (`limactl`) | ≥ 2.0 |
| [just](https://just.systems) | any |
| [Podman](https://podman.io/docs/installation) or [Docker](https://docs.docker.com/desktop/setup/install/mac-install/) | any |
| `openssl` | any |
| `git`, Python 3 | standard library only |

Install them with [Homebrew](https://brew.sh):

```sh
xcode-select --install                 # Xcode Command Line Tools: git, python3
brew install lima just podman openssl
podman machine init                    # once: Linux VM for the containers
podman machine start
```

With Docker Desktop instead of Podman, skip the `podman` lines.

### Installing abox

```sh
cd ~/Workspace                                    # any folder for the working copy
git clone https://github.com/manat1/abox.git
cd abox
just install                                      # symlink ~/.local/bin/abox -> scripts/abox
echo 'eval "$(abox --zsh-completion)"' >> ~/.zshrc   # tab completion; must come after compinit
```

The symlink points to this working copy, so `git pull` updates abox. To develop abox without disturbing
running boxes, use a second working copy or a `git worktree` ([docs/development.md](docs/development.md)).

### First box

```sh
abox proxy setup               # once: proxy, CA, git broker (see 3. Setup)
abox new mybox --agent claude  # define a box
abox up --box mybox            # create and start the VM
abox run --box mybox           # start the agent
```

### Verifying the installation

```sh
abox                # interactive CLI; shows the locations in use, `help` lists all commands
abox proxy status   # exit code 0 if proxy and git brokers run
abox check --box mybox
```

`abox help <command>` (or `<command> --help`) shows the details of a command.

### The abox CLI

Run any command directly from the shell, or start `abox` without arguments for an interactive CLI:

```text
abox                                                 # interactive CLI, prompt "abox> "
abox --box <box>                                     # interactive CLI with a target, prompt "abox-<box>> "
abox <command> [--box <box>] [<options>] [-- ARGS]   # run one command
abox help [<command>]                                # all commands, or details of one (also: <command> --help)
```

Box commands need a box: `--box <box>` (short `-b`) or, in the interactive CLI, a target. `target <box>`
selects the box for the following commands and changes the prompt to `abox-<box>>`. `untarget` (or `clear`)
goes back to `abox>`, `exit` (or `quit`, Ctrl-D) leaves the CLI. `--box` overrides the target for a single
command. Global commands work with a target, too.

```text
$ abox
abox> denied --box mybox --days 3
abox> target mybox
mybox: claude, Running, workspace ~/Workspace/agent-workspace-mybox
abox-mybox> denied
abox-mybox> cred add --identity shell
abox-mybox> skills                 # skills of mybox
abox-mybox> skills --all           # skills of all boxes
abox-mybox> untarget
abox> exit
```

- Tab completes commands, boxes, projects, agents, identities, hosts and ports. The history is kept in
  `$ABOX_STATE/history`.
- The proxy and the box start automatically when a command needs them.
- Hints in the output, such as `abox up --box mybox`, can be pasted into the interactive CLI including `abox`.

#### Commands

`--project <p>` (short `-p`) is a folder in the box's workspace, `/workspace/<p>`; without it, `/workspace`.

| Command | Does |
| --- | --- |
| **Global** | |
| `list` | boxes, VM status and proxy |
| `new <box> --agent <agent> [--workspace <dir>]` | define a box: `$ABOX_HOME/boxes/<box>/box.env` and `policy.yaml` |
| `proxy status` | whether proxy and git brokers run (exit code 1 if not) |
| `proxy setup` | once: `egress.env`, `brokers.conf`, git policies, CA, broker keys, image, start |
| `proxy update [--latest]` | update proxy and broker images |
| **Global or box** (without a box: all boxes; `--all`: all boxes despite a target) | |
| `logs [--connections] [--all]` | live audit log of proxy and brokers until Ctrl-C; `--connections`: also per-connection lines |
| `skills [--all]` | skills: available, selected, installed, project skills |
| `instructions [--show] [--all]` | instruction files; `--show`: the file the agent gets |
| `mcp [--show] [--all]` | MCP servers: selected, installed, policy and token |
| **Box** (needs `--box <box>` or a target) | |
| `run [--project <p>] [--agent <a>] [-- ARGS]` | start the agent; `ARGS` go to the agent |
| `shell [--project <p>] [-- CMD]` | shell as user `agent` (no sudo), or run `CMD` |
| `root [--project <p>] [-- CMD]` | admin shell with sudo, or run `CMD` |
| `vscode [--project <p>]` | VS Code Remote-SSH as user `agent` |
| `tunnel [--port <port>]...` | ports of the box on `localhost` of the Mac until Ctrl-C |
| `up` | set up and start: identities, VM, credentials |
| `stop` | stop the box (the proxy stops after the last box) |
| `update [--recreate]` | VM config, packages, agent CLIs, skills, instructions, MCP |
| `destroy [--yes]` | remove VM, identities, keys and secrets (the box definition stays) |
| `check` | all checks and versions |
| `denied [--days <n>]` | denied hosts and requests (default: 7 days) |
| `policy` | edit the box rules; validated on save |
| `cred add [--identity <id>]...` | add a token or cookie for the agent (and `shell`/`vscode`) |
| `cred list` | credentials of the box (hosts, never values) |
| `cred rm --host <host>` | remove a credential |

## 2. Locations

abox keeps code, your configuration and secrets in separate places. This keeps secrets out of Git and out of
the VMs.

### Repository, ABOX_HOME, ABOX_STATE

| Location | Default | Content | Git |
| --- | --- | --- | --- |
| Repository | this working copy | code, tool rules (`policy/`), defaults for skills, instructions, MCP servers | yes (abox) |
| `ABOX_HOME` | `~/.config/abox` | your configuration: boxes, own rules, git policies, corporate CAs, proxy settings | optional, own private repo |
| `ABOX_STATE` | `~/.local/state/abox` | secrets and runtime data: tokens, keys, CA, identities, credentials, logs | never |

```text
~/.config/abox/                      ABOX_HOME: configuration, no secrets
├── boxes/<box>/                     box.env, policy.yaml (rules of this box only)
├── policy/<name>.yaml               own rules for all boxes
├── git/brokers.conf                  git brokers: name, upstream, listen port, policy file
├── git/<policy>.yaml                git rules per broker (file name from brokers.conf)
├── skills/ instructions/ mcp/       own skills, instructions, MCP servers (override defaults of the same name)
├── ca/*.pem                         corporate CAs trusted by proxy and broker
└── egress.env                       upstream proxy, ports, POLICY_* values

~/.local/state/abox/                 ABOX_STATE: never in Git, never mounted into a VM
├── secrets/egress/                  pki/ (egress CA), git-broker/ (host key), git-broker-<name>/, mcp-lab/
├── secrets/boxes/<box>/             <identity>.token, <agent>.ssh, vscode-login, ssh_config
├── clients/clients.yaml             token hashes and git keys of all identities
├── compose.brokers.yaml             broker containers, generated from brokers.conf (do not edit)
├── credentials/                     tokens and cookies the proxy injects (abox cred add)
├── history                          history of the interactive CLI
└── logs/                            log files of egress proxy and git brokers
```

### Credentials and secrets

All secrets live in `ABOX_STATE`: proxy tokens, SSH keys, CA keys and the credentials from `abox cred add`.
A VM gets only its own proxy tokens and git keys, readable by root only. API keys and cookies for external
services stay in the proxy.

### Workspace mount

Each box mounts one host folder, `WORKSPACE`, as `/workspace` (read-write, virtiofs). It is the only shared
folder. Default: `~/Workspace/agent-workspace-<box>`. It must be absolute and must not be `/`, `$HOME`, the
repository, `ABOX_HOME` or `ABOX_STATE`, nor contain or lie inside one of them (`abox up` checks this).

### SSH configuration and ports

| What | Where |
| --- | --- |
| CLI | `~/.local/bin/abox` |
| SSH config of a box (host `abox-<box>`) | `$ABOX_STATE/secrets/boxes/<box>/ssh_config`, included in `~/.ssh/config` |
| Lima admin access (host `lima-<box>`) | `~/.lima/<box>/ssh.config` |
| SSH port of a box | `SSH_PORT` in `box.env`, unique per box |
| Egress proxy | `127.0.0.1:8888` (`LISTEN_PORT` in `egress.env`) |
| Git brokers | `127.0.0.1:<listen port>` per broker in `$ABOX_HOME/git/brokers.conf` (example: `2222` GitHub) |
| MCP lab | `127.0.0.1:6274`, `127.0.0.1:6275` |

### Changing locations

Set `ABOX_HOME` and `ABOX_STATE` in the environment. `abox` without arguments shows the locations in use.

## 3. Setup

Run once per Mac: proxy, trust, credentials and SSH access.

### Setting up the proxy

```sh
abox proxy setup
```

This creates `$ABOX_HOME/egress.env`, `$ABOX_HOME/git/brokers.conf` and the git policies from templates, the
egress CA, the broker keys and image, and starts the containers. Then check:

- `UPSTREAM_PROXY` in `egress.env`: your corporate or local proxy; empty for direct connections.
- `POLICY_*` in `egress.env`, e.g. `POLICY_GITHUB_OWNER`: your namespaces, used in the git policies.
- `git/brokers.conf`: the git servers, see [Git access via the broker](#git-access-via-the-broker).

Details: [egress/README.md](egress/README.md#setup).

### Corporate CAs

If your corporate proxy breaks up TLS, put its CA certificates as `*.pem` into `$ABOX_HOME/ca/`. Proxy and
broker then trust them upstream. Run `abox proxy update` after adding a CA.

### Minimal policies

Without rules, the proxy denies everything (`default_action: deny`). The tool rules in [policy/](policy/)
already allow what a box needs: OS packages, package registries, Docker images and the API endpoints of each
agent. Add own rules only for additional hosts, e.g. documentation sites or company services. See
[Egress policies](#egress-policies).

### Choosing an agent

| Agent | `--agent` | Docs |
| --- | --- | --- |
| Claude Code | `claude` | [Claude Code](https://docs.claude.com/en/docs/claude-code/overview) |
| GitHub Copilot CLI | `copilot` | [Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli) |
| pi | `pi` | [pi coding agent](https://github.com/badlogic/pi-mono) |

Each box has exactly one agent, set with `abox new <box> --agent <agent>`. Log in to the agent on its first
`abox run`. To change the agent: edit `AGENT` in `box.env`, then `abox destroy` and `abox up`.

### Egress credentials

The proxy adds `Authorization` and `Cookie` headers to requests, so the agent never sees the secret.

```sh
abox cred add --box mybox                     # paste a cURL command or a bare token, then the host
abox cred add --box mybox --identity shell    # also for the shell (and/or vscode)
abox cred list --box mybox                    # hosts only, never values
abox cred rm --box mybox --host api.example.com
```

A credential also needs an allow rule for its host. Details: [egress/README.md](egress/README.md#local-credentials).

### Git access via the broker

An HTTP proxy cannot inspect SSH, so Git over SSH goes through a broker. The broker checks repo and operation
(fetch/push) and connects upstream with its own key. It handles only git fetch/push, no shell or forwarding.

There is one broker container per git server, any number of them. Each line in `$ABOX_HOME/git/brokers.conf`
defines one:

```text
# name    upstream                        listen  policy
github    git@github.com:22               2222    git-policy-github.yaml
gitlab    git@gitlab.example.com:2222     2223    git-policy-gitlab.yaml
```

| Field | Meaning |
| --- | --- |
| `name` | container `git-broker-<name>`, keys in `$ABOX_STATE/secrets/egress/git-broker-<name>/` |
| `upstream` | `[<user>@]<host>[:<port>]` of the git server; default user `git`, port `22` |
| `listen` | host port `127.0.0.1:<listen>`; the boxes reach it as `192.168.5.2:<listen>` |
| `policy` | git policy file in `$ABOX_HOME/git/`, any name; created from a template if missing |

1. Add or change brokers in `brokers.conf`, then run `abox proxy setup`. It creates the missing keys and
   policy files, pins the host keys of the git server and starts the containers. The containers of removed
   brokers are removed.
2. Register the public key printed for each broker at the git server, ideally on a service account with access
   only to the needed repos.
3. Adjust the rules in the broker's policy file. Test them with
   `just git-eval --broker <name> --client <box>.<agent> push group/repo` in `egress/`.
4. Apply to the boxes: `abox update --box <box>`. A box uses all brokers by default. To use only some, set
   `GIT_HOSTS="github.com=2222"` in `box.env` (`host=<listen port>`).

All brokers share one SSH host key, so the boxes pin only one key. Remote URLs stay unchanged
(`git@github.com:owner/repo.git`). Details: [egress/README.md](egress/README.md#git-over-ssh-git-broker).

### SSH access to the MicroVM

```sh
abox shell --box mybox [--project <p>]   # shell as user agent (no sudo)
abox root --box mybox                    # admin shell with sudo
abox vscode --box mybox [--project <p>]  # VS Code Remote-SSH as user agent
```

On first use, `abox vscode` creates a login key, the box's `ssh_config` and an `Include` line at the top of
`~/.ssh/config` (with backup). VS Code needs these user settings, so the VM downloads nothing itself:

```json
"remote.SSH.localServerDownload": "always",
"remote.downloadExtensionsLocally": true
```

See [VS Code Remote-SSH](https://code.visualstudio.com/docs/remote/ssh).

## 4. Box configuration

A box is defined in `$ABOX_HOME/boxes/<box>/`. `abox new` creates it, `abox up` applies it.

### box.env

A POSIX shell fragment:

| Variable | Meaning |
| --- | --- |
| `AGENT` | `claude`, `copilot` or `pi` |
| `SSH_PORT` | host port for SSH into the VM, unique per box |
| `WORKSPACE` | host folder mounted as `/workspace` |
| `GIT_HOSTS` | git hosts as `host=port …`, port = listen port of the broker; default: all brokers in `brokers.conf` |
| `TUNNEL_PORTS` | ports for `abox tunnel`: `<port>` or `<host-port>:<box-port>` |
| `SKILLS`, `INSTRUCTIONS`, `MCP_SERVERS` | agent configuration, see [5. Agent configuration](#5-agent-configuration) |

```sh
abox new mybox --agent claude [--workspace <dir>]
abox up --box mybox    # applies changes; stops the VM only if needed
```

### Identities

Each process group in a box has its own proxy identity `<box>.<identity>`, so policies can tell them apart:

| Identity | Groups | Used by |
| --- | --- | --- |
| `<box>.system` | `abox-system` | root: apt, tool and agent updates |
| `<box>.docker` | `abox-docker` | rootless Docker daemon (image pulls) |
| `<box>.<agent>` | `abox-agents`, `abox-<agent>` | the agent and its containers |
| `<box>.shell` | `abox-agents` | `abox shell` |
| `<box>.vscode` | `abox-agents`, `abox-vscode`, `abox-<agent>` | VS Code Remote-SSH sessions |

Tokens are stored in `$ABOX_STATE/secrets/boxes/<box>/<identity>.token`.

### SSH keys

| Key | Purpose |
| --- | --- |
| `<agent>.ssh`, shell key | authenticate agent or shell at the git broker; valid only there |
| `vscode-login` | login as user `agent` for VS Code and tunnels |
| broker keys (`secrets/egress/git-broker-<name>/`) | broker → git server; never in a VM |

### Egress policies

The proxy evaluates rules in this order; the first match wins:

1. **Tool rules** in [policy/](policy/) (repository): global guards (no `DELETE`, no telemetry), packages,
   agent endpoints, Docker. No other file can override the guards.
2. **Own rules** in `$ABOX_HOME/policy/<name>.yaml`: for all boxes and every identity, unless the rule sets
   `clients` or `groups`.
3. **Box rules** in `$ABOX_HOME/boxes/<box>/policy.yaml`: only for the identities of this box, whatever
   `clients` or `groups` they name. A box rule cannot allow anything for another box.

When an agent cannot reach a host:

```sh
abox denied --box mybox [--days 3]   # denied hosts and requests
abox policy --box mybox              # edit box rules; validated on save, active within seconds
```

A rule matches on host, port, method, path, query, headers and JSON body:

```yaml
- name: mybox-docs
  clients: [mybox.claude]
  match:
    hosts: [docs.example.com]
    methods: [GET]
  action: allow
```

Reference: header of [policy/policy.yaml](policy/policy.yaml), [egress/README.md](egress/README.md#policies).

### Tunnels and ports

Reach services of a box (e.g. a dev server) from the Mac:

```sh
abox tunnel --box mybox                             # ports from TUNNEL_PORTS
abox tunnel --box mybox --port 3000 --port 8000:80  # or as arguments
sudo abox tunnel --box mybox                        # host ports below 1024 (e.g. 80) need root
```

The tunnel binds only `127.0.0.1` on the host and runs until Ctrl-C. It works host → box only. Under `sudo`
only `ssh` runs as root; `tunnel` is the only command that accepts `sudo`.

## 5. Agent configuration

Each box selects skills, instructions and MCP servers in `box.env`. Defaults are in the repository; files with
the same name in `$ABOX_HOME` override them. `abox up` installs the selection read-only into the VM.

### Skills

Skills are task guides in the open [Agent Skills format](https://agentskills.io). All three agents read them.

```sh
SKILLS="abox-environment"   # in box.env
abox skills --box mybox     # available, selected, installed, project skills
```

Details: [skills/README.md](skills/README.md).

### Instructions

Instructions are rules for every request. The selected files are joined in order and installed as
`CLAUDE.md`, `copilot-instructions.md` or `AGENTS.md`.

```sh
INSTRUCTIONS="base company"           # in box.env: base first, then extensions
abox instructions --box mybox --show  # the file the agent gets
```

Keep them short: they are loaded with every request. Details: [instructions/README.md](instructions/README.md).

### MCP servers

Remote MCP servers ([Streamable HTTP](https://modelcontextprotocol.io/specification/latest/basic/transports))
are defined in `$ABOX_HOME/mcp/<name>.yaml`. The config in the VM holds no secrets. A server needs three steps:

```sh
MCP_SERVERS="wiki"          # 1. select it in box.env
abox policy --box mybox     # 2. allow its requests and tools
abox cred add --box mybox   # 3. add its token
abox mcp --box mybox        # shows what is missing
```

Use the MCP lab to find the needed tools before writing rules. Details: [mcp/README.md](mcp/README.md),
[egress/README.md](egress/README.md#mcp-lab-mcp-inspector).

### Tools in the box

Each box runs Debian 13 with rootless Docker and the extra tools `gh`, `rsvg-convert` and draw.io. Install
more as admin (`abox root --box mybox`); their hosts need a rule for the identity `<box>.system`. Manually
installed packages are lost with `abox update --recreate`.

### Overriding defaults

Put a file with the same name into `$ABOX_HOME/skills/`, `instructions/` or `mcp/`. The column `FROM` in
`abox skills`, `abox instructions` and `abox mcp` shows the source (`own` or `abox`).

## 6. Maintenance

Keep abox, the boxes and the proxy up to date.

### Updating abox

```sh
git pull   # in the repository; the symlink picks it up
```

Then update proxy and boxes as below. `abox check --box <box>` shows what is out of date.

### Updating boxes

```sh
abox update --box mybox              # VM config, packages, agent CLIs, skills, instructions, MCP
abox update --box mybox --recreate   # new VM from a fresh base image
```

`--recreate` deletes the VM including its local data and agent logins. Workspace and secrets stay. Details:
[box/README.md](box/README.md#updating-a-box).

### Updating proxy and broker

```sh
abox proxy update            # pull and rebuild images, replace running containers
abox proxy update --latest   # also raise pinned versions
```

### Logs, checks and troubleshooting

| Command | Shows |
| --- | --- |
| `abox list` | boxes, VM status and proxy |
| `abox check --box mybox` | all checks and versions of a box |
| `abox denied --box mybox` | denied hosts and requests |
| `abox logs [--box mybox]` | live audit log of proxy and brokers |
| `abox proxy status` | whether proxy and brokers run |

Log files are in `$ABOX_STATE/logs/`, one per day, kept for 30 days (`LOG_KEEP_DAYS`). Format:
[egress/README.md](egress/README.md#audit-log).

### Removing boxes

```sh
abox stop --box mybox              # stop the VM (the proxy stops after the last box)
abox destroy --box mybox [--yes]   # remove VM, identities, keys and secrets
```

`destroy` keeps `$ABOX_HOME/boxes/<box>/` and the workspace.

### Migrating from older versions

Older versions kept boxes and secrets in the repository. `just migrate [<old working copy>]` copies them to
`ABOX_HOME` and `ABOX_STATE`. It never overwrites and keeps the source. Follow the printed next steps. Move own
rules from the old `policy/policy.yaml` to `$ABOX_HOME/policy/` by hand.

## 7. Concepts

Why abox is built this way.

### One MicroVM per box

Each box is a Lima VM (`vz`, Debian 13) with one agent, one workspace and its own identities. The VM isolates
the agent from the Mac and from other boxes. There is only one agent per box, because processes of the same
user are not isolated from each other.

### Root only at startup

Root sets up the VM: firewall, packages, credentials. The agent then works as user `agent` without sudo and
cannot change the firewall or read the credentials. The firewall is loaded before any package is installed.

### Agents and rootless Docker

Agent, shell and VS Code run as `agent`. Docker runs rootless with its own proxy identity; the root daemon is
disabled. Containers do not trust the egress CA by default; mount it for TLS:
`-v /etc/ssl/certs/ca-certificates.crt:/etc/ssl/certs/ca-certificates.crt:ro`.

### Identities

The proxy authenticates every connection as an identity `<box>.<name>` with groups. Rules select identities by
`clients` or `groups`, so the agent, the shell and the package manager can have different rights.

### Egress proxy and git broker

The egress proxy is [mitmproxy](https://docs.mitmproxy.org) with its own CA. It breaks up TLS and checks each
request: host, method, path, query, headers and JSON body. The git broker is an OpenSSH server that allows only
git commands and checks repo and operation. Both run as containers on the Mac.

### Proxy authorization

Each process gets `HTTPS_PROXY=http://<box>.<identity>:<token>@…`. The proxy stores only token hashes; unknown
or disabled tokens get `407`. The nftables firewall in the VM allows only the proxy and broker ports, so the
proxy cannot be bypassed.

### Credential injection

The proxy adds stored headers only after a request passed the policy, only for the exact host and only for
released identities. It removes `Set-Cookie` from those responses. The agent works with placeholder keys.

### Limits of the security model

- Agent, shell and VS Code share one UID: code run in the shell can read the agent's login and token.
- Boxes sharing a workspace can influence each other through files (git hooks, `.vscode/tasks.json`).
- The Docker token is readable by the agent; its rules may only allow registry downloads.
- The broker sees repo and operation, not commits or branches.
- `Proxy-Authorization` is sent in clear text between VM and proxy (local network only).
- WebSocket messages and form bodies are not inspected.

Details: [box/README.md](box/README.md#security-model), [egress/README.md](egress/README.md#known-limits).

## Further documentation

| Document | Content |
| --- | --- |
| [box/README.md](box/README.md) | boxes, identities, VS Code, tunnels, security model |
| [egress/README.md](egress/README.md) | proxy, policies, credentials, git broker, MCP lab, logs |
| [skills/README.md](skills/README.md) | skill format and installation |
| [instructions/README.md](instructions/README.md) | instruction files |
| [mcp/README.md](mcp/README.md) | MCP servers and policy templates |
| [docs/development.md](docs/development.md) | working on abox |
