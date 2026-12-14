# abox: Instruktionen (instructions/)

Globale Instruktionen für die Agents in den Boxen: Regeln, die bei **jeder** Anfrage gelten. Jede Box wählt
eine Basis und ihre Erweiterungen (`INSTRUCTIONS` in `$ABOX_HOME/boxes/<box>/box.env`). `abox up` und `abox update`
fügen sie zu einer Datei zusammen und installieren sie als persönliche Instruktionen des Box-Agents.

| Ort | Inhalt |
| --- | --- |
| [base.md](base.md) (Repository) | Basis für alle Boxen: Arbeitsweise, Qualität, Sicherheit, Git, Kommunikation, Umgebung |
| `$ABOX_HOME/instructions/<name>.md` | eigene Erweiterungen (z. B. `work.md`, `private.md` für die gleichnamigen Boxen); eine eigene `base.md` ersetzt die des Repositorys |

`abox instructions` zeigt in der Spalte `FROM`, woher eine Datei kommt (`own` oder `abox`).

## Basis und Box-Erweiterung

```sh
# $ABOX_HOME/boxes/<box>/box.env
INSTRUCTIONS="base work"
```

Die Dateien werden **in dieser Reihenfolge** aneinandergehängt, unter einer Kopfzeile, die ihre Quellen nennt:
zuerst die Basis, dann die Erweiterungen. Eine Erweiterung ergänzt die Basis. Sie sollte ihr nicht
widersprechen, denn bei widersprüchlichen Regeln verhält sich ein Agent unvorhersehbar. Muss eine Box
strenger oder lockerer sein, formuliert die Erweiterung das ausdrücklich ("In this box, … instead of …").

Neue Boxen bekommen von `abox new` die Zeile `INSTRUCTIONS="base"`.

```sh
abox instructions                     # alle Dateien mit Länge
abox instructions --box <box>         # gewählt (*), in der VM installiert, Projekt-Dateien im Workspace
abox instructions --box <box> --show  # die zusammengesetzte Datei, die der Agent bekommt
abox up --box <box>                   # installieren (auch: abox update --box <box>)
```

Ein laufender Agent liest die Instruktionen erst beim nächsten Start.

## Regeln für die Dateien

- Dateiname `<name>.md` in Kleinbuchstaben, Ziffern und Bindestrichen. `README.md` und Dateien mit `_` am
  Anfang gelten nicht als Instruktion (z. B. für Entwürfe).
- Markdown, UTF-8, keine Symlinks, zusammen höchstens 64 KiB.
- **Kurz halten:** Die Datei wird bei jeder Anfrage mitgeladen. Ab 80 Zeilen weist `abox instructions`
  darauf hin, und `just test` verlangt das für `base.md`. Ausführliche Abläufe gehören in einen Skill
  ([../skills/](../skills)), die Instruktion verweist dann nur darauf.
- Geschrieben für den Agent, deshalb auf Englisch. Die Sprache, in der er mit dir spricht, legt
  `base.md` fest.
- Keine Secrets: Die Dateien werden in die VM kopiert, die des Repositorys sind zudem im Git.

`abox up --box <box>` und `abox check --box <box>` prüfen die Auswahl der Box. Für die Entwicklung prüft `just test`
(Repository-Root) die Dateien des Repositorys.

## In der VM

```text
/opt/abox/instructions/AGENTS.md      root:root 0644, die zusammengesetzte Datei (für den Agent nur lesbar)
/opt/abox/instructions/.abox-sha256   Hash (agentctl instructions hash)
~agent/.claude/CLAUDE.md               -> /opt/abox/instructions/AGENTS.md  (claude)
~agent/.copilot/copilot-instructions.md -> …                               (copilot)
~agent/.pi/agent/AGENTS.md             -> …                               (pi)
```

- Der Agent kann die Instruktionen nicht verändern. Den Symlink kann er löschen, dann meldet `abox check`
  das und `abox up` legt ihn neu an.
- Liegt an dieser Stelle schon eine **eigene Datei** (z. B. eine von Hand angelegte `~/.claude/CLAUDE.md`),
  wird sie nicht überschrieben. `agentctl instructions sync` warnt dann, und `abox check` meldet "NOT LINKED".
  Übernimm ihren Inhalt in eine Datei hier, lösche sie in der VM und führe `abox up --box <box>` aus.
- Bei pi hat `~/.pi/agent/AGENTS.override.md` Vorrang. `abox check` meldet eine solche Datei als "OVERRIDDEN".

## Projekt-Instruktionen im Workspace

Zusätzlich lesen die Agents Instruktionen aus den Projekten in `/workspace`: `CLAUDE.md` und `.claude/rules/`
(Claude Code), `.github/copilot-instructions.md`, `AGENTS.md`, `CLAUDE.md` und `.github/instructions/`
(Copilot), `AGENTS.md` und `CLAUDE.md` (pi). abox verwaltet sie nicht und verhindert sie nicht.
`abox check --box <box>` und `abox instructions --box <box>` melden sie.
