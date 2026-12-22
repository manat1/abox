# abox: Boxes (box/)

Lima MicroVM (Debian 13 trixie, `vz`) for coding agents. All network access goes through the egress proxy in
[../egress](../egress) (mitmproxy with TLS interception and policies). A firewall blocks everything else.

Part 1 explains how a box works and uses only `abox` ([../README.md](../README.md)). Part 2 describes the
building blocks below it for development ([Development](#part-2-development-boxjustfile)).

```text
macOS host
├── egress-proxy       (container, 127.0.0.1:8888) ──> upstream proxy (optional) ──> Internet
├── git-broker-<name>  (container per line of brokers.conf, e.g. 127.0.0.1:2222) ──> e.g. github.com:22
└── Lima VM "<box>" (vz), one per box
    ├── nftables (root): egress ONLY to 192.168.5.2:8888 + git broker ports from GIT_HOSTS (= host 127.0.0.1) + DHCP
    ├── admin user (Lima, sudo)  ── agentctl run <agent> ──┐
    └── user "agent" (no sudo)  <─────────────────────────┘  HTTPS_PROXY=http://<box>.<agent>:<token>@…
        one agent per box (copilot | claude | pi) + shell, rootless Docker, /workspace (virtiofs, writable)
```

# Part 1: Usage

## Defining a box

`abox new <box> --agent <agent> [--workspace <dir>]` creates `$ABOX_HOME/boxes/<box>/box.env` and `policy.yaml`
(next free SSH port, workspace `~/Workspace/agent-workspace-<box>` or `--workspace`). `box.env` is a POSIX sh
fragment:

| Variable | Meaning |
| --- | --- |
| `AGENT` | the box agent: `copilot`, `claude` or `pi` (plus always `shell`) |
| `SSH_PORT` | fixed host port for SSH into the VM (VS Code, tunnels), unique per box |
| `WORKSPACE` | host folder mounted as `/workspace`, the only shared folder |
| `GIT_HOSTS` | git hosts over SSH as `host=port …`, port = listen port of the broker (default: all brokers of `$ABOX_HOME/git/brokers.conf`) |
| `TUNNEL_PORTS` | ports for `abox tunnel --box <box>`: `<port>` or `<host-port>:<box-port>` |
| `SKILLS`, `INSTRUCTIONS`, `MCP_SERVERS` | selection of skills, instructions and MCP servers (see below) |

`abox up` checks `box.env` first: valid name, known agent, unique `SSH_PORT`, valid `TUNNEL_PORTS`, absolute
`WORKSPACE`. The workspace must not be `/` or `$HOME`. It must also be neither the repository nor `ABOX_HOME` or
`ABOX_STATE`, contain none of them and not lie inside one, because secrets would otherwise end up in the VM.

```sh
abox new mybox --agent claude  # define a box
abox list                      # all boxes with agent, port, VM status, workspace, plus the proxy
abox up --box mybox            # start the proxy if needed, identities, VM, credentials
abox run --box mybox           # start the agent
abox destroy --box mybox       # remove VM, proxy identities, broker keys, $ABOX_STATE/secrets/boxes/mybox/
```

`destroy` asks first and keeps `$ABOX_HOME/boxes/<box>/` (`box.env`, `policy.yaml`) and the workspace. To change
the agent of an existing box: change `AGENT`, then `abox destroy --box <box>` and `abox up --box <box>`.

## Updating a box

Lima embeds the template and guest scripts (`abox.yaml`, `guest/`) into `~/.lima/<box>/lima.yaml` at creation.
Later changes therefore reach an existing VM only through `abox update --box <box>`:

1. make sure identities, box policy and git keys exist
2. regenerate the VM config from `abox.yaml`, `guest/` and `box.env` and apply it if it differs
   (stops the VM only then; the previous config stays as `lima.yaml.abox-bak`)
3. start the VM and transfer credentials, sync `agents.conf`, skills, instructions and MCP servers
4. `apt-get full-upgrade`, extra tools (`agentctl tools`: gh, rsvg-convert, drawio), agent CLIs
   (`agentctl update`), reboot if the packages require it

`abox check --box <box>` reports an outdated VM config. The package and agent part of `guest/provision.sh` runs
only on a new VM. For such changes and a new Debian base image there is `abox update --box <box> --recreate`. It
deletes the VM **including its local data and agent logins** and asks first. The host workspace and the secrets
in `ABOX_STATE` stay. `abox vscode` sets up VS Code again by itself afterwards.

## Proxy identities

`abox up` creates these identities at the egress proxy. The tokens are in
`$ABOX_STATE/secrets/boxes/<box>/<identity>.token` (0600; identity `system` = the VM itself):

| Client | Groups | Used by |
| --- | --- | --- |
| `<box>.system` | `abox-system` | root: apt, `agentctl tools`, `agentctl update` (through the Lima param `EgressToken`) |
| `<box>.docker` | `abox-docker` | rootless Docker daemon (image pulls) |
| `<box>.vscode` | `abox-agents`, `abox-vscode`, `abox-<agent>` | VS Code Remote-SSH sessions (incl. git key), with the rights of the box agent |
| `<box>.<agent>` | `abox-agents`, `abox-<agent>` | the box agent and its containers; plus its own SSH key for the git broker (`<agent>.ssh`) |
| `<box>.shell` | `abox-agents` | `shell` (Git, Docker, debugging), own SSH key |

Which rules apply to them is described in [../README.md](../README.md#egress-policies): tool rules in
[../policy/](../policy/), own rules in `$ABOX_HOME/policy/`, box rules in `$ABOX_HOME/boxes/<box>/policy.yaml`
(`abox policy --box <box>`). Git rules: `$ABOX_HOME/git/`. Denied requests: `abox denied --box <box>`, live:
`abox logs --box <box>`.

In the VM, the credentials are in `/etc/abox/credentials` (root, 0600). An agent gets only its own token through
the environment (`HTTPS_PROXY`). `agentctl run` keeps the agent's runtime files only in the tmpfs
`/run/user/<uid>/abox/<agent>/`, never on disk: the Docker client config with the proxy for containers
(`DOCKER_CONFIG`) and the SSH key and SSH config for Git (`GIT_SSH_COMMAND`). It also sets
`NODE_EXTRA_CA_CERTS`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE` and `NODE_USE_ENV_PROXY`.
`GH_TELEMETRY=false` and `DO_NOT_TRACK=true` turn off the usage telemetry documented for GitHub CLI 2.91.0+ (and
opt out other programs that honor `DO_NOT_TRACK`). The Copilot CLI agent is started with
`--disable-client-telemetry` to turn off its first-party client telemetry. This option turns off neither
server-side session data collection nor telemetry of third-party tools. Details:
[GitHub CLI changelog](https://github.blog/changelog/2026-04-22-github-cli-opt-out-usage-telemetry/) and
[Copilot CLI documentation](https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/configure-copilot-cli#disabling-client-side-telemetry).

## Skills, instructions, MCP servers

`SKILLS`, `INSTRUCTIONS` and `MCP_SERVERS` in `box.env` select from the defaults in the repository and the own
files in `ABOX_HOME` (same name: the own one wins). `abox up` and `abox update` install the selection owned by
root under `/opt/abox/` and link it, as user `agent`, to where the box agent reads it. They do not replace an own
file of the agent at that place. They recreate missing links on every run.

| Selection | in the VM | linked as | Details |
| --- | --- | --- | --- |
| `SKILLS` | `/opt/abox/skills/<name>/` | `~/.claude/skills`, `~/.copilot/skills`, `~/.pi/agent/skills` | [../skills/README.md](../skills/README.md) |
| `INSTRUCTIONS` | `/opt/abox/instructions/AGENTS.md` | `~/.claude/CLAUDE.md`, `~/.copilot/copilot-instructions.md`, `~/.pi/agent/AGENTS.md` | [../instructions/README.md](../instructions/README.md) |
| `MCP_SERVERS` | `/opt/abox/mcp/mcp.json` | `~/.pi/agent/mcp.json`, `~/.copilot/mcp-config.json`, `/etc/claude-code/managed-mcp.json` (root) | [../mcp/README.md](../mcp/README.md) |

```sh
abox skills --box <box>                 # available / selected / installed, project skills in the workspace
abox instructions --box <box> [--show]  # selected / installed / project files; --show: the joined file
abox mcp --box <box> [--show]           # selected / installed / policy and token per server; --show: the config
```

The MCP config contains no secrets; rules and tokens are in the proxy. A VM whose `agentctl` does not know one of
these functions yet gets it with `abox update --box <box>`.

## Git over SSH (git broker)

`git clone git@github.com:owner/repo.git` works unchanged in every agent. `GIT_SSH_COMMAND` sends the connection
with the agent's SSH key to the git broker of the git host (`192.168.5.2:<listen>`, host key pinned as
`abox-git-broker`). The broker checks repo and operation (fetch/push) against its policy and talks to the git
server with its own key. That key does not exist in the VM.

SSH does not transmit the target host, so each git server has its own broker instance with its own port, defined
in `$ABOX_HOME/git/brokers.conf` (see
[../egress/README.md](../egress/README.md#multiple-git-servers-brokersconf)). All instances share the same host
key, so the VM pins only one key. The firewall opens all ports from `GIT_HOSTS`. Without `GIT_HOSTS`, a box uses
all brokers. To enable only some:

```sh
# $ABOX_HOME/boxes/<box>/box.env: host=<listen port from brokers.conf>
GIT_HOSTS="github.com=2222"
```

```sh
abox up --box <box>     # applies GIT_HOSTS (and WORKSPACE) to the VM (stops it only on a change)
abox check --box <box>  # shows e.g. "git github.com ok"
abox shell --box <box> -- git ls-remote git@github.com:owner/repo.git
```

## VS Code Remote-SSH

`abox vscode --box <box> [--project <p>]` opens the box in VS Code. The first time, it sets up access: login key
for user `agent`, `$ABOX_STATE/secrets/boxes/<box>/ssh_config` and an `Include …/ssh_config` line at the top of
`~/.ssh/config` (with backup).

SSH hosts of a box: **`abox-<box>`** (user `agent`, no sudo, for VS Code and work with the agent's rights) and
`lima-<box>` (Lima admin with sudo, for administration only; from Lima in `~/.lima/<box>/ssh.config`).

Required client settings in the VS Code user settings. The VM downloads nothing itself; the host downloads
server and extensions and copies them in:

```json
"remote.SSH.localServerDownload": "always",
"remote.downloadExtensionsLocally": true
```

- VS Code connects as `agent` (no sudo) through the fixed port `SSH_PORT`. The login key is in
  `/etc/ssh/authorized_keys/agent`. The file belongs to root, so the agent cannot add keys. Only local forwarding
  to the VM's loopback is allowed (`PermitOpen 127.0.0.1:*`), so SSH access is no tunnel to the outside. Agent
  and X11 forwarding are off.
- Server, extension host, terminals and `ssh abox-<box>` run with their own identity `<box>.vscode` (groups
  `abox-agents`, `abox-vscode` and those of the box agent), with CA and git broker. VS Code reads
  `~/.vscode-server/server-env-setup`, which points to `/run/user/<uid>/abox/vscode/env` (tmpfs).
  `abox-vscode-env.service` creates this file at boot.
- Copilot Chat in the remote window goes through the Copilot rules. The egress proxy denies telemetry, cloud
  metadata queries and updates from the VM (see the audit log).
- `remote.autoForwardPorts: false` applies per VM (`~/.vscode-server/data/Machine/settings.json`).
- Do not turn off Workspace Trust for `/workspace`: agents can change `.vscode/tasks.json` and `settings.json`,
  and VS Code runs tasks on request.

It also works without Remote: open the `WORKSPACE` locally (the same folder as `/workspace`) and start the agents
with `abox run …`.

## Box services from the host (tunnels)

```sh
abox tunnel --box <box>                             # ports from TUNNEL_PORTS in box.env
abox tunnel --box <box> --port 3000 --port 8000:80  # or as arguments: <port> or <host-port>:<box-port>
sudo abox tunnel --box <box>                        # host ports below 1024 (e.g. 80)
```

The tunnel is an SSH connection as `agent` (host `abox-<box>`, like VS Code) with local forwarding:
`localhost:<host-port>` on the host → `localhost:<box-port>` in the VM. It runs in the foreground until Ctrl-C.
On the host it binds only `127.0.0.1`, so the ports are not visible on the network. sshd in the VM resolves the
target `localhost` and tries `127.0.0.1` and `::1`. The service may therefore listen on `localhost`,
`127.0.0.1`, `::1` or `0.0.0.0` (Node/Vite sometimes bind `localhost` only to `::1`). If a host port is taken
(e.g. 8888 by the egress proxy or the listen ports of the git brokers), the tunnel stops with a message
(`ExitOnForwardFailure`). Lima's `portForwards` stay blocked; the direction is host → box only, the box reaches
nothing on the host through the tunnel.

Host ports below 1024 can only be bound by root (also on `127.0.0.1` under macOS), hence `sudo abox tunnel`.
Then proxy, box and SSH access are still prepared as the invoking user (`$SUDO_USER`, their `$ABOX_HOME` and
`$ABOX_STATE`), so no file there becomes root's; only the `ssh` of the tunnel runs as root, with the user's
`ssh_config` and login key. All other commands refuse `sudo`.

## Security model

- **Firewall** (`table inet abox`, root): egress is allowed only to the egress proxy and the git brokers;
  everything else is rejected and logged (`abox-egress-drop:`). This also applies to DNS, NTP and other services
  on the host (e.g. a local upstream proxy). The rules are loaded at the first boot, before any package is
  installed. On later boots a systemd unit loads them before the network. If nftables cannot be installed,
  `boot.sh` removes the default route (fail closed).
- **No root**: agents run as `agent` without sudo and without a password and can neither change nor read the
  firewall or the credentials. The Lima admin user has another UID and a private home.
- **No host mounts** except the `WORKSPACE`. The default mount of the home directory would be a leak: `~/.ssh`,
  tokens and the CA keys of the egress proxy (`ABOX_STATE`) would otherwise be in the VM.
- `propagateProxyEnv: false` (otherwise Lima sets the host proxy and bypasses mitmproxy), no SSH agent
  forwarding, no port forwarding, no containerd.
- `dev.tty.legacy_tiocsti=0`: an agent cannot inject keystrokes into the terminal of the sudo user.
- Docker runs rootless only. The root daemon is disabled.
- Lima syncs the time through the guest agent. NTP is blocked and not needed.

### Limits

- Box agent, `shell` and VS Code Remote run under the same UID. They are isolated from the VM, but not from each
  other: what runs in `shell` (e.g. `npm install` scripts) can read the box agent's login (`~/.claude` etc.) as
  well as its proxy token and SSH key (`/proc/<pid>/environ`, `/run/user/<uid>/abox/`). That is why each box has
  only one agent; other agents run in their own boxes.
- Boxes with the same `WORKSPACE` can influence each other through files (git hooks, `.vscode/tasks.json`,
  `.envrc`). `abox new` therefore gives every box its own workspace.
- A VM from before abox (without the Lima param `Agent`) still allows all agents until it is recreated with
  `abox destroy` and `abox up`.
- The Docker token (`<box>.docker`) is in the daemon config of user `agent` and readable by agents. It must
  therefore allow only registry downloads.
- Containers do not trust the egress CA automatically. For TLS from containers, mount the CA certificate, e.g.
  `-v /etc/ssl/certs/ca-certificates.crt:/etc/ssl/certs/ca-certificates.crt:ro`.
- Git over SSH works only through the git broker instances to the `GitHosts`. Other SSH is blocked. The broker
  sees repo and operation, but not the content, so neither commits nor branches.
- The agent user has the host UID so that it can write in the virtiofs workspace.

# Part 2: Development (box/Justfile)

General topics (layers, contract with the CLI, worktree): [../docs/development.md](../docs/development.md).

| File | Purpose |
| --- | --- |
| [abox.yaml](abox.yaml) | Lima template |
| [guest/boot.sh](guest/boot.sh) | early at every boot: VM credential, apt proxy, firewall rules + systemd unit, sysctls |
| [guest/firewall.sh](guest/firewall.sh) | installs nftables through the proxy and activates the firewall before Lima installs packages |
| [guest/provision.sh](guest/provision.sh) | Node (NodeSource), Python, just, Docker (rootless), agent user, agents |
| [guest/agentctl](guest/agentctl) | starts agents and manages their proxy credentials, skills, instructions, MCP |
| [guest/agents.conf](guest/agents.conf) | agent name → command (catalog; per box only its agent and `shell` can be started) |
| [guest/selftest.sh](guest/selftest.sh) | security and function test (`just verify`, part of `abox check`) |
| [Justfile](Justfile) | host side: identities, VM lifecycle, credentials, skills, VS Code Remote-SSH |
| [abox_paths.py](abox_paths.py) | locations (repository, `ABOX_HOME`, `ABOX_STATE`) and search path for skills, instructions, MCP |
| [skills.py](skills.py) | skills: list, check, pack for a box, report project skills |
| [instructions.py](instructions.py) | instructions: list, check, join for a box, report project files |
| [mcp.py](mcp.py) | MCP servers: list, check, generate the box agent's MCP config |
| [tests/](tests) | tests of `skills.py`, `instructions.py`, `mcp.py` and their counterparts in `agentctl` (`just test`) |

The recipes run in the folder `box/` (`cd box && just`; from the root `just --justfile box/Justfile <recipe>`).
`BOX` selects the box (required, there is no default; `VM_NAME` still works). Its definition is in
`$ABOX_HOME/boxes/<name>/box.env`. `abox <command> --box <box>` takes the box as an option instead.

```sh
export BOX=mybox         # select the box
just up                  # identities in the egress proxy + create VM + start + transfer credentials
just verify              # self-test (firewall, isolation, proxy, tools, Docker)
just run copilot         # start the box agent in /workspace (the agent from box.env; always also: shell)
just run --workdir myproject copilot  # relative paths start under /workspace
just run shell -- docker run --rm hello-world
just config-diff [-v]    # is the VM config outdated? (-v: diff, without tokens)
just reconfigure         # apply only the VM config (part of abox update)
just identities | create | start | creds | sync | stop | delete
```

Skills, instructions and MCP servers: `just skills-sync`, `instructions-sync` and `mcp-sync` (part of `up` and
`update`) create the file on the host (`skills.py pack` deterministically, `instructions.py render`,
`mcp.py render` in the agent's format) and pass it through stdin to `agentctl … sync`. `agentctl skills sync`
checks the archive (only folders and files under valid skill names, no links). `just skills-diff`,
`instructions-diff` and `mcp-diff` compare the hash with `agentctl … hash` in the VM; `just mcp-check` checks
with `eval` whether the box policy allows `initialize` for the agent and whether the proxy has a token.

VS Code: `just vscode-setup <box>` (login key, proxy environment, `ssh_config`), `just vscode-ssh-config`
(include in `~/.ssh/config`), `just vscode`. `abox vscode` calls the first two by itself if needed.

In the VM (as the Lima admin):

```sh
agentctl list | status | check
agentctl creds set copilot < token        # client name becomes <box>.copilot
agentctl run --workdir /workspace/myproject claude -- --help
agentctl update                            # update the agent CLIs
agentctl tools                             # install/update gh, rsvg-convert, drawio
agentctl skills list | hash, agentctl instructions list | hash, agentctl mcp list | hash
```

Adding a new agent: [../docs/development.md](../docs/development.md#adding-an-agent).

## Parameters

Settable at creation (`limactl create --param KEY=VALUE`; the Justfile sets the first three rows and the absolute
path of the egress CA under `caCerts`):

| Param | Default | |
| --- | --- | --- |
| `EgressClient` / `EgressToken` | `<box>.system` (from `just create`) / – | VM identity |
| `Agent` | – | box agent (`AGENT` from `box.env`); empty = all agents (VMs from before abox) |
| `AgentUID` | `501` | host UID (`id -u`) |
| `EgressProxyHost` / `EgressProxyPort` | `192.168.5.2` / `8888` | proxy as seen from the VM |
| `EgressGitPort` / `GitHosts` | `2223` / – | port for entries without `=port` / git hosts as `host[=port] …` (`GIT_HOSTS` from `box.env`, default: all brokers of `brokers.conf`) |
| `NodeMajor` | `26` | NodeSource major version |
