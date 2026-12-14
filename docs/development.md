# Developing abox

For everyone who changes abox itself. Using and managing boxes: [../README.md](../README.md).

## Overview

![abox overview: box VM, egress proxy, git brokers, MCP lab and their files](overview.png)

Source: [overview.drawio](overview.drawio). After changing it, export the PNG again (draw.io desktop):
`/Applications/draw.io.app/Contents/MacOS/draw.io -x -f png -b 20 -o docs/overview.png docs/overview.drawio`.

## Layers

```text
scripts/abox                CLI for box users and administrators (Python: parser, interactive CLI, help,
  │                         completion); checks the arguments, translates them into positional arguments
  ▼
scripts/abox-core           backend (bash): one command, abox-core <command> <box> [<arguments>]
  │  calls only recipes of the group "cli"
  ▼
box/Justfile                box lifecycle: identities, Lima VM, credentials, skills, instructions, MCP
egress/Justfile             proxy and brokers: Compose, CA, identities (policyctl), credentials, MCP lab
  │
  ▼
box/*.py, egress/proxy/*.py, egress/compose.yaml, egress/git-broker/brokers.sh,
box/abox.yaml + box/guest/                                                    (building blocks)
```

The Justfiles are developer tools. `just --list` in `box/` or `egress/` shows the development recipes first,
then, under `[cli]`, the recipes that `scripts/abox-core` builds on.

### Contract between CLI and Justfiles

- A recipe called by `scripts/abox-core` (`jb <recipe>`, `je <recipe>`, `just --justfile "$box_just" …`) has
  `[group("cli")]`. Conversely, no other recipe has this group.
- Changing the name or the arguments of a `cli` recipe means changing `scripts/abox-core` in the same commit.
- A new command or option goes into `COMMANDS` in `scripts/abox` (syntax, help, translation to `abox-core`);
  [tests/test_cli.py](../tests/test_cli.py) checks the translation, errors, completion and the CLI.
- [tests/test_cli_contract.py](../tests/test_cli_contract.py) checks both, plus all calls of `box/Justfile` in
  `egress/Justfile` and in itself. It reads the Justfiles with `just --dump` (without evaluation, so `BOX` is not
  needed).

## Locations

The defaults are defined in five places and must stay the same: [scripts/abox](../scripts/abox) and
[scripts/abox-core](../scripts/abox-core), the three Justfiles (`export ABOX_HOME := …`),
[box/abox_paths.py](../box/abox_paths.py), and `policyctl.py` and `credentialctl.py` (host defaults).

| Variable | Default | Set by |
| --- | --- | --- |
| Repository | directory above `scripts/`, resolved through symlinks | `ABOX_DIR` (only `scripts/abox`, `scripts/abox-core`) |
| `ABOX_HOME` | `~/.config/abox` | environment; the CLI and the Justfiles export it |
| `ABOX_STATE` | `~/.local/state/abox` | environment; the CLI and the Justfiles export it |

On every recipe call, `egress/Justfile` creates the mount sources (`ABOX_HOME/{policy,boxes,git,ca}`,
`ABOX_STATE/{clients,credentials,secrets/egress,logs}` with `0700`), so that Compose and `policyctl` find them.

Skills, instructions and MCP servers are found through a search path (`abox_paths.search_path`):
`$ABOX_HOME/<kind>` before `<repo>/<kind>`, the first match per name wins. `ABOX_SKILLS_DIR`,
`ABOX_INSTRUCTIONS_DIR` and `ABOX_MCP_DIR` (directories separated by `:`) replace the search path, e.g. in tests.

### Git brokers

The broker containers are not defined in `egress/compose.yaml`. One line of `$ABOX_HOME/git/brokers.conf` defines
one broker. [egress/git-broker/brokers.sh](../egress/git-broker/brokers.sh) reads the file. It uses only POSIX sh
and awk, because it runs on every `just` call on the host, where abox needs no Python packages. It has three
outputs:

| Command | Output | Used by |
| --- | --- | --- |
| `brokers.sh list <conf>` | validated rows: name, user, host, port, listen port, policy | `egress/Justfile` (loops over brokers, `--git-policy` arguments of `policyctl`) |
| `brokers.sh compose <conf> <egress dir> [<env>]` | Compose services `git-broker-<name>` | `egress/Justfile`, written to `$ABOX_STATE/compose.brokers.yaml` |
| `brokers.sh git-hosts <conf>` | `host=listen …`, the first broker per host | `box/Justfile`: default `GIT_HOSTS` of a box |

- `egress/Justfile` regenerates `compose.brokers.yaml` on every call and passes both Compose files with `-f`.
  An invalid `brokers.conf` stops every `just` call with the file name and line number.
- `just` evaluates top-level variables in alphabetical order, not in file order. A variable must therefore not rely
  on a side effect of another one: `_brokers` creates its target directory itself instead of relying on `_dirs`.
- Each broker container carries its line of `brokers.conf` as the label `abox.broker.config`. Before every
  start, `_broker-sync` removes containers whose line has changed or that are no longer listed, so that `up`
  creates them anew. Podman refuses to remove a container while a dependent one (`depends_on`) exists, so
  `_broker-sync` retries until all are removed.
- Only `POLICY_*` settings from `egress.env` reach the brokers. Upstream proxy credentials never do.
- All brokers share the host key in `$ABOX_STATE/secrets/egress/git-broker/`, so the VMs pin only one key.
  Each broker has its own upstream key in `git-broker-<name>/`.

### Containers

| Container path | Host | |
| --- | --- | --- |
| `/config/proxy` | `egress/proxy/` | add-on code (ro) |
| `/config/policy` | `policy/` (proxy) or `$ABOX_HOME/git/` (broker) | tool rules or git policies (ro) |
| `/config/site` | `$ABOX_HOME/policy/` | own rules, `{dir: ../site}` (ro) |
| `/config/boxes` | `$ABOX_HOME/boxes/` | box rules, `{boxes: ../boxes}` (ro) |
| `/config/clients` | `$ABOX_STATE/clients/` | `clients.yaml` (ro; writable only in the `policyctl` container) |
| `/config/credentials` | `$ABOX_STATE/credentials/` | credential profiles (ro) |
| `/config/pki`, `/config/secrets` | `$ABOX_STATE/secrets/egress/…` | CA key, upstream key of the broker, lab token (ro) |
| `/config/hostkey` | `$ABOX_STATE/secrets/egress/git-broker/ssh_host_ed25519_key` | host key shared by all brokers (ro) |
| `/config/ca` | `$ABOX_HOME/ca/` | corporate CAs for upstream TLS (ro) |
| `/logs` | `$ABOX_STATE/logs/` | daily files |

The broker image gets the corporate CAs as the build argument `CA_BUNDLE` (for `apk` behind a corporate proxy
with TLS interception), not as a file in the build context. All brokers use the same image; the first broker in
`brokers.conf` builds it. The Lima template gets the absolute path of the egress CA when it is rendered
(`_render`); Lima reads it at every start.

## Working on abox without disturbing running boxes

`~/.local/bin/abox` is a symlink to the working copy: whatever is there applies to all boxes immediately.
The proxy containers also mount `egress/proxy/` and `policy/` of the working copy they were started from;
the proxy picks up rule changes through hot reload. So develop in a separate worktree:

```sh
git worktree add ../abox-dev -b my-change
cd ../abox-dev
just test
./scripts/abox check --box <box>       # the worktree's CLI (finds its own repository), same boxes and secrets
```

Limits: the Compose project is always named `abox`, and the ports are fixed. `proxy-*` commands, `just start`,
`just recreate` etc. from the worktree therefore replace the running proxy and brokers, which then mount the
worktree's files. Read-only commands (`check`, `eval`, `git-eval`, `list`, `denied`) are safe. A second, separate
set of boxes needs its own `ABOX_HOME`/`ABOX_STATE`, and currently also its own proxy host.

## Justfiles

```sh
cd egress && just         # proxy: test, check, eval, git-eval, git-broker-init, git-broker-build, recreate, status, versions, lab …
cd box && BOX=<box> just  # one box: create, reconfigure, config-diff, verify, creds, vscode-setup …
just test                 # all tests (repository root)
just migrate [<dir>]      # copy configuration and secrets of an old working copy to ABOX_HOME/ABOX_STATE
```

Details on the building blocks: [box/README.md](../box/README.md#teil-2-entwicklung-boxjustfile) and
[egress/README.md](../egress/README.md#entwicklung-egressjustfile).

## Tests

| Location | Checks |
| --- | --- |
| [egress/tests/](../egress/tests) | policy engine (incl. `{dir: …}` and `{boxes: …}`), git policy, `brokers.sh` (parsing, errors, Compose services), credentials, end-to-end with a real `mitmdump` |
| [box/tests/](../box/tests) | `skills.py`, `instructions.py`, `mcp.py` (search path, repository defaults), their counterparts in `agentctl` |
| [tests/](../tests) | CLI (`scripts/abox`), contract `scripts/abox-core` ↔ Justfiles |

The tests check only the repository. Your own configuration (boxes, own rules, `brokers.conf`) is checked by
`abox check --box <box>` or `cd egress && just check`.

## Adding an agent

Add it to [box/guest/agents.conf](../box/guest/agents.conf). If it has an npm CLI, add it to `NPM_PACKAGE` in
[box/guest/agentctl](../box/guest/agentctl). Its personal skill directory goes into `SKILL_DIR`, its instructions
file into `INSTRUCTIONS_FILE` and its MCP file into `MCP_FILE`. Its endpoints go into
`policy/policy-agent-<agent>.yaml`, included in `policy/policy.yaml` with `groups: [abox-<agent>]`. Then a box
can use it as `AGENT`. The tests in `box/tests/` check that the tables in `agentctl` know all agents.
