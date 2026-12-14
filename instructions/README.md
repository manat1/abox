# abox: Instructions (instructions/)

Global instructions for the agents in the boxes: rules that apply to **every** request. Each box selects a base
and its extensions (`INSTRUCTIONS` in `$ABOX_HOME/boxes/<box>/box.env`). `abox up` and `abox update` join them
into one file and install it as the personal instructions of the box agent.

| Location | Content |
| --- | --- |
| [base.md](base.md) (repository) | base for all boxes: way of working, quality, security, Git, communication, environment |
| `$ABOX_HOME/instructions/<name>.md` | own extensions (e.g. `work.md`, `private.md` for the boxes of the same name); an own `base.md` replaces the repository's |

`abox instructions` shows in the column `FROM` where a file comes from (`own` or `abox`).

## Base and box extensions

```sh
# $ABOX_HOME/boxes/<box>/box.env
INSTRUCTIONS="base work"
```

The files are joined **in this order**, below a header line that names their sources: the base first, then
the extensions. An extension adds to the base. It should not contradict it, because an agent behaves
unpredictably with contradicting rules. If a box must be stricter or looser, the extension says so explicitly
("In this box, … instead of …").

New boxes get the line `INSTRUCTIONS="base"` from `abox new`.

```sh
abox instructions                     # all files with their length
abox instructions --box <box>         # selected (*), installed in the VM, project files in the workspace
abox instructions --box <box> --show  # the joined file the agent gets
abox up --box <box>                   # install (also: abox update --box <box>)
```

A running agent reads the instructions only at its next start.

## Rules for the files

- File name `<name>.md` with lowercase letters, digits and hyphens. `README.md` and files starting with `_`
  are not instructions (e.g. for drafts).
- Markdown, UTF-8, no symlinks, at most 64 KiB in total.
- **Keep them short:** the file is loaded with every request. From 80 lines on, `abox instructions` points
  this out, and `just test` requires it for `base.md`. Detailed procedures belong in a skill
  ([../skills/](../skills)); the instruction only refers to it.
- Written for the agent, therefore in English. `base.md` sets the language in which the agent talks to you.
- No secrets: the files are copied into the VM, and those of the repository are in Git.

`abox up --box <box>` and `abox check --box <box>` check the box's selection. For development, `just test`
(repository root) checks the repository's files.

## In the VM

```text
/opt/abox/instructions/AGENTS.md      root:root 0644, the joined file (read-only for the agent)
/opt/abox/instructions/.abox-sha256   hash (agentctl instructions hash)
~agent/.claude/CLAUDE.md               -> /opt/abox/instructions/AGENTS.md  (claude)
~agent/.copilot/copilot-instructions.md -> …                               (copilot)
~agent/.pi/agent/AGENTS.md             -> …                               (pi)
```

- The agent cannot change the instructions. It can delete the symlink; `abox check` then reports it and
  `abox up` creates it again.
- If an **own file** already exists at this place (e.g. a hand-made `~/.claude/CLAUDE.md`), it is not
  overwritten. `agentctl instructions sync` then warns, and `abox check` reports "NOT LINKED". Move its
  content into a file here, delete it in the VM and run `abox up --box <box>`.
- With pi, `~/.pi/agent/AGENTS.override.md` takes precedence. `abox check` reports such a file as "OVERRIDDEN".

## Project instructions in the workspace

The agents also read instructions from the projects in `/workspace`: `CLAUDE.md` and `.claude/rules/`
(Claude Code), `.github/copilot-instructions.md`, `AGENTS.md`, `CLAUDE.md` and `.github/instructions/`
(Copilot), `AGENTS.md` and `CLAUDE.md` (pi). abox neither manages nor prevents them.
`abox check --box <box>` and `abox instructions --box <box>` report them.
