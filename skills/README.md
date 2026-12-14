# abox: Skills (skills/)

Skills für die Agents in den Boxen. Defaults liegen im Repository unter `skills/`, eigene unter
`$ABOX_HOME/skills/` (gleicher Aufbau; ein eigener Skill ersetzt einen gleichnamigen Default). Jede Box wählt
ihre Skills selbst aus (`SKILLS` in `$ABOX_HOME/boxes/<box>/box.env`). `abox up` und `abox update` installieren
sie in die VM.

```text
skills/
├── README.md
└── <name>/
    ├── SKILL.md          Frontmatter (name, description) + Anleitung für den Agent
    ├── references/…      optional: weitere Dokumente, die SKILL.md nennt
    └── scripts/…         optional: Skripte (laufen als User agent, mit den Rechten des Agents)
```

| Skill | Agents | Zweck |
| --- | --- | --- |
| [abox-environment](abox-environment/SKILL.md) | alle | Regeln der Box: egress-proxy, TLS, kein sudo, Git-Broker, Docker |

## Format

Skills folgen dem offenen [Agent-Skills-Format](https://agentskills.io), das Claude Code, Copilot CLI
und pi lesen. Ein Skill gilt damit für alle Agents.

```markdown
---
name: release-notes
description: >
  Draft release notes from the commits since the last tag. Use when the user asks for release notes or a
  changelog entry.
---

List the commits since the last tag and group them into features and fixes.
```

- `name` ist gleich dem Ordnernamen: Kleinbuchstaben, Ziffern, einzelne Bindestriche, höchstens 64 Zeichen.
- `description` ist Pflicht und hat höchstens 1024 Zeichen. Der Agent wählt den Skill anhand dieses
  Texts, deshalb sollte sie sagen, was der Skill tut **und wann** er greift.
- Wenn ein Skill nur für bestimmte Agents gedacht ist, steht das im Frontmatter. `abox` lehnt ihn dann für
  Boxen mit einem anderen Agent ab:

  ```yaml
  metadata:
    abox-agents: claude pi
  ```

- Das Frontmatter liest `box/skills.py` mit einem einfachen YAML-Parser. Er versteht `key: value` (auch
  in Anführungszeichen und über mehrere Zeilen), `|`/`>`-Blöcke und eine verschachtelte Ebene unter
  `metadata:` (Block-Schreibweise, nicht `{…}`).
- Nur normale Dateien sind erlaubt, keine Symlinks, höchstens 10 MiB pro Box. Editor- und OS-Reste
  (`.DS_Store`, `__pycache__`, `*~`, …) werden nicht mitkopiert.
- Keine Secrets: Skills werden in die VM kopiert. Firmenspezifische Skills gehören nach `$ABOX_HOME/skills/`,
  nicht ins Repository.
- Ordner, die mit `_` oder `.` beginnen, gelten nicht als Skill (z. B. für Entwürfe oder Vorlagen).

`abox skills` listet alle Skills mit ihrer Herkunft (`FROM`: `own` oder `abox`), `abox up --box <box>` prüft die
Auswahl. Für die Entwicklung prüft `just test` (Repository-Root) die Skills des Repositorys.

## Einer Box zuweisen

```sh
# $ABOX_HOME/boxes/<box>/box.env
SKILLS="abox-environment"
```

```sh
abox skills --box <box>  # verfügbar / gewählt (*) / in der VM installiert, Projekt-Skills im Workspace
abox up --box <box>      # installiert die gewählten Skills (auch: abox update --box <box>)
```

Eine Änderung an `SKILLS` oder an einem Skill übernimmt `abox up --box <box>`, ein Neustart der VM ist nicht
nötig. Ein laufender Agent sieht neue Skills erst nach seinem Neustart (oder mit `/reload` u. Ä.).
`abox check --box <box>` meldet, wenn die VM nicht die gewählten Skills hat.

## In der VM

```text
/opt/abox/skills/<name>/       root:root, für den Agent nur lesbar
/opt/abox/skills/.abox-sha256  Hash der installierten Auswahl (agentctl skills hash)
~agent/.claude/skills/<name>   -> /opt/abox/skills/<name>  (claude)
~agent/.copilot/skills/<name>  -> /opt/abox/skills/<name>  (copilot)
~agent/.pi/agent/skills/<name> -> /opt/abox/skills/<name>  (pi)
```

- Der Agent kann die Skills nicht verändern, eine Prompt-Injection kann sich also nicht in einem Skill
  festsetzen. Einen Symlink kann er löschen. `abox check` meldet das, `abox up` legt ihn neu an.
- Symlinks, die nicht auf `/opt/abox/skills` zeigen, und eigene Skills des Agents im selben Ordner lässt
  `agentctl skills sync` stehen. Hat ein eigener Skill denselben Namen wie ein Box-Skill, wird dieser nicht
  verlinkt (Warnung).
- Skripte eines Skills laufen als `agent`, mit dem Proxy-Token des Agents und hinter der Firewall. Braucht
  ein Skill weitere Hosts, stehen sie in seiner `SKILL.md`. Freigeschaltet werden sie bewusst mit
  `abox policy --box <box>`, nie automatisch. Dasselbe gilt für Pakete: `provision.sh` bzw. der Box-Administrator
  installiert sie.

## Projekt-Skills im Workspace

Agents laden zusätzlich Skills aus den Projekten in `/workspace`, z. B. `.claude/skills/` (Claude Code, Copilot),
`.github/skills/` und `.agents/skills/` (Copilot), `.pi/skills/` und `.agents/skills/` (pi). Diese Skills
verwaltet abox nicht und verhindert sie nicht. `abox check --box <box>` und `abox skills --box <box>` melden sie
und weisen auf Namen hin, die auch ein Box-Skill trägt.
