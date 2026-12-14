# abox: Skills (skills/)

Skills for the agents in the boxes. Defaults are in the repository under `skills/`, own skills under
`$ABOX_HOME/skills/` (same layout; an own skill replaces a default of the same name). Each box selects its
skills (`SKILLS` in `$ABOX_HOME/boxes/<box>/box.env`). `abox up` and `abox update` install them into the VM.

```text
skills/
├── README.md
└── <name>/
    ├── SKILL.md          front matter (name, description) + instructions for the agent
    ├── references/…      optional: further documents that SKILL.md refers to
    └── scripts/…         optional: scripts (run as user agent, with the agent's rights)
```

| Skill | Agents | Purpose |
| --- | --- | --- |
| [abox-environment](abox-environment/SKILL.md) | all | rules of the box: egress proxy, TLS, no sudo, git broker, Docker |

## Format

Skills follow the open [Agent Skills format](https://agentskills.io), which Claude Code, Copilot CLI and pi
read. A skill therefore works for all agents.

```markdown
---
name: release-notes
description: >
  Draft release notes from the commits since the last tag. Use when the user asks for release notes or a
  changelog entry.
---

List the commits since the last tag and group them into features and fixes.
```

- `name` equals the folder name: lowercase letters, digits, single hyphens, at most 64 characters.
- `description` is required, at most 1024 characters. The agent selects the skill by this text, so it should
  say what the skill does **and when** it applies.
- If a skill is meant only for certain agents, the front matter says so. `abox` then rejects it for boxes with
  another agent:

  ```yaml
  metadata:
    abox-agents: claude pi
  ```

- `box/skills.py` reads the front matter with a simple YAML parser. It understands `key: value` (also quoted
  and across lines), `|`/`>` blocks and one nested level under `metadata:` (block style, not `{…}`).
- Only regular files, no symlinks, at most 10 MiB per box. Editor and OS leftovers (`.DS_Store`,
  `__pycache__`, `*~`, …) are not copied.
- No secrets: skills are copied into the VM. Company-specific skills belong in `$ABOX_HOME/skills/`, not in the
  repository.
- Folders starting with `_` or `.` are not skills (e.g. for drafts or templates).

`abox skills` lists all skills with their source (`FROM`: `own` or `abox`), `abox up --box <box>` checks the
selection. For development, `just test` (repository root) checks the repository's skills.

## Assigning skills to a box

```sh
# $ABOX_HOME/boxes/<box>/box.env
SKILLS="abox-environment"
```

```sh
abox skills --box <box>  # available / selected (*) / installed in the VM, project skills in the workspace
abox up --box <box>      # installs the selected skills (also: abox update --box <box>)
```

`abox up --box <box>` applies a change of `SKILLS` or of a skill; the VM need not restart. A running agent sees
new skills only after its restart (or with `/reload` and the like). `abox check --box <box>` reports when the VM
does not have the selected skills.

## In the VM

```text
/opt/abox/skills/<name>/       root:root, read-only for the agent
/opt/abox/skills/.abox-sha256  hash of the installed selection (agentctl skills hash)
~agent/.claude/skills/<name>   -> /opt/abox/skills/<name>  (claude)
~agent/.copilot/skills/<name>  -> /opt/abox/skills/<name>  (copilot)
~agent/.pi/agent/skills/<name> -> /opt/abox/skills/<name>  (pi)
```

- The agent cannot change the skills, so a prompt injection cannot persist in a skill. It can delete a
  symlink; `abox check` reports it, `abox up` creates it again.
- `agentctl skills sync` leaves symlinks that do not point to `/opt/abox/skills` and the agent's own skills in
  the same folder alone. If an own skill has the same name as a box skill, the box skill is not linked
  (warning).
- A skill's scripts run as `agent`, with the agent's proxy token and behind the firewall. If a skill needs
  more hosts, its `SKILL.md` lists them. They are allowed deliberately with `abox policy --box <box>`, never
  automatically. The same applies to packages: `provision.sh` or the box administrator installs them.

## Project skills in the workspace

Agents also load skills from the projects in `/workspace`, e.g. `.claude/skills/` (Claude Code, Copilot),
`.github/skills/` and `.agents/skills/` (Copilot), `.pi/skills/` and `.agents/skills/` (pi). abox neither
manages nor prevents these skills. `abox check --box <box>` and `abox skills --box <box>` report them and point
out names that a box skill also has.
