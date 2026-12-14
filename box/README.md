# abox: Boxen (box/)

Lima-MicroVM (Debian 13 trixie, `vz`) für Coding-Agents. Jeder Netzwerkzugriff läuft über den
egress-proxy in [../egress](../egress) (mitmproxy mit TLS-Interception und Policies). Alles andere ist per
Firewall blockiert.

Teil 1 erklärt, wie eine Box funktioniert, und nutzt nur `abox` ([../README.md](../README.md)). Teil 2 beschreibt
die Bausteine darunter für die Entwicklung ([Entwicklung](#teil-2-entwicklung-boxjustfile)).

```text
macOS host
├── egress-proxy       (Container, 127.0.0.1:8888) ──> Upstream-Proxy (optional) ──> Internet
├── git-broker-<name>   (Container pro Zeile in brokers.conf, z. B. 127.0.0.1:2222) ──> z. B. github.com:22
└── Lima VM "<box>" (vz), eine pro Box
    ├── nftables (root): Ausgang NUR 192.168.5.2:8888 + Git-Broker-Ports aus GIT_HOSTS (= Host-127.0.0.1) + DHCP
    ├── Admin-User (Lima, sudo)  ── agentctl run <agent> ──┐
    └── User "agent" (ohne sudo)  <───────────────────────┘  HTTPS_PROXY=http://<box>.<agent>:<token>@…
        ein Agent pro Box (copilot | claude | pi) + shell, rootless Docker, /workspace (virtiofs, schreibbar)
```

# Teil 1: Benutzung

## Box definieren

`abox new <box> --agent <agent> [--workspace <workspace>]` legt `$ABOX_HOME/boxes/<box>/box.env` und `policy.yaml` an (nächster freier
SSH-Port, Workspace `~/Workspace/agent-workspace-<box>` oder das 3. Argument). `box.env` ist ein POSIX-sh-Fragment:

| Variable | Bedeutung |
| --- | --- |
| `AGENT` | der Box-Agent: `copilot`, `claude` oder `pi` (dazu immer `shell`) |
| `SSH_PORT` | fester Host-Port für SSH in die VM (VS Code, Tunnel), eindeutig pro Box |
| `WORKSPACE` | Host-Ordner, gemountet als `/workspace`, der einzige geteilte Ordner |
| `GIT_HOSTS` | Git-Hosts über SSH als `host=port …`, Port = Listen-Port des Brokers (Default: alle Broker aus `$ABOX_HOME/git/brokers.conf`) |
| `TUNNEL_PORTS` | Ports für `abox tunnel --box <box>`: `<port>` oder `<host-port>:<box-port>` |
| `SKILLS`, `INSTRUCTIONS`, `MCP_SERVERS` | Auswahl aus Skills, Instruktionen und MCP-Servern (siehe unten) |

`abox up` prüft `box.env` vorher: gültiger Name, bekannter Agent, eindeutiger `SSH_PORT`, gültige
`TUNNEL_PORTS`, absoluter `WORKSPACE`. Der Workspace darf nicht `/` oder `$HOME` sein. Er darf auch weder das
Repository noch `ABOX_HOME` oder `ABOX_STATE` sein, keinen dieser Orte enthalten und nicht darin liegen,
denn sonst lägen Secrets in der VM.

```sh
abox new mybox --agent claude  # Box definieren
abox list                      # alle Boxen mit Agent, Port, VM-Status, Workspace, dazu der Proxy
abox up --box mybox            # Proxy bei Bedarf starten, Identitäten, VM, Credentials
abox run --box mybox           # Agent starten
abox destroy --box mybox       # VM, Proxy-Identitäten, Broker-Keys, $ABOX_STATE/secrets/boxes/mybox/ entfernen
```

`destroy` fragt nach und lässt `$ABOX_HOME/boxes/<box>/` (`box.env`, `policy.yaml`) und den Workspace stehen.
Den Agent einer bestehenden Box zu wechseln heisst: `AGENT` ändern, `abox destroy --box <box>` und `abox up --box <box>`.

## Box aktualisieren

Lima bettet Vorlage und Gast-Skripte (`abox.yaml`, `guest/`) beim Erstellen in `~/.lima/<box>/lima.yaml` ein.
Spätere Änderungen erreichen eine bestehende VM deshalb nur über `abox update --box <box>`:

1. Identitäten, Box-Policy und Git-Keys sicherstellen
2. VM-Konfiguration aus `abox.yaml`, `guest/` und `box.env` neu erzeugen und bei Abweichung übernehmen
   (stoppt die VM nur dann; die vorherige Konfiguration bleibt als `lima.yaml.abox-bak`)
3. VM starten und Credentials übertragen, `agents.conf`, Skills, Instruktionen und MCP-Server abgleichen
4. `apt-get full-upgrade`, Zusatz-Tools (`agentctl tools`: gh, rsvg-convert, drawio), Agent-CLIs (`agentctl update`), Neustart falls von den Paketen verlangt

`abox check --box <box>` meldet eine veraltete VM-Konfiguration. Der Paket- und Agent-Teil von `guest/provision.sh`
läuft nur auf einer neuen VM. Für solche Änderungen und ein neues Debian-Basis-Image gibt es
`abox update --box <box> --recreate`. Es löscht die VM **inklusive ihrer lokalen Daten und Agent-Logins** und fragt
vorher nach. Der Host-Workspace und die Secrets in `ABOX_STATE` bleiben erhalten. VS Code richtet `abox vscode`
danach selbst neu ein.

## Proxy-Identitäten

`abox up` legt beim egress-proxy diese Identitäten an. Die Tokens liegen unter
`$ABOX_STATE/secrets/boxes/<box>/<identität>.token` (0600; Identität `system` = die VM selbst):

| Client | Gruppen | Verwendet von |
| --- | --- | --- |
| `<box>.system` | `abox-system` | root: apt, `agentctl tools`, `agentctl update` (über Lima-Param `EgressToken`) |
| `<box>.docker` | `abox-docker` | rootless Docker-Daemon (Image-Pulls) |
| `<box>.vscode` | `abox-agents`, `abox-vscode`, `abox-<agent>` | VS Code Remote-SSH-Sitzungen (inkl. Git-Key), mit den Rechten des Box-Agents |
| `<box>.<agent>` | `abox-agents`, `abox-<agent>` | der Box-Agent und seine Container; zusätzlich ein eigener SSH-Key für den git-broker (`<agent>.ssh`) |
| `<box>.shell` | `abox-agents` | `shell` (Git, Docker, Debugging), eigener SSH-Key |

Welche Regeln für sie gelten, beschreibt [../README.md](../README.md#regeln-drei-ebenen): Werkzeug-Regeln in
[../policy/](../policy/), eigene Regeln in `$ABOX_HOME/policy/`, Box-Regeln in `$ABOX_HOME/boxes/<box>/policy.yaml`
(`abox policy --box <box>`). Git-Regeln: `$ABOX_HOME/git/`. Abgelehnte Requests: `abox denied --box <box>`, laufend:
`abox logs --box <box>`.

Die Credentials liegen in der VM in `/etc/abox/credentials` (root, 0600). Ein Agent bekommt nur seinen eigenen Token
über die Umgebung (`HTTPS_PROXY`). Seine Laufzeitdateien legt `agentctl run` nur im tmpfs
`/run/user/<uid>/abox/<agent>/` ab, nie auf der Platte: die Docker-Client-Konfiguration mit dem Proxy für
Container (`DOCKER_CONFIG`) sowie SSH-Key und SSH-Konfiguration für Git (`GIT_SSH_COMMAND`). Gesetzt werden ausserdem
`NODE_EXTRA_CA_CERTS`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE` und `NODE_USE_ENV_PROXY`.
`GH_TELEMETRY=false` und `DO_NOT_TRACK=true` deaktivieren die in GitHub CLI 2.91.0+ dokumentierte
Nutzungs-Telemetrie (und Opt-outs anderer Programme, die `DO_NOT_TRACK` beachten). Der Copilot-CLI-Agent
wird mit `--disable-client-telemetry` gestartet, um dessen First-Party-Client-Telemetrie abzuschalten.
Diese Option deaktiviert weder serverseitige Session-Datenerfassung noch Telemetrie von Drittanbieter-Tools.
Details: [GitHub CLI-Changelog](https://github.blog/changelog/2026-04-22-github-cli-opt-out-usage-telemetry/)
und [Copilot CLI-Dokumentation](https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/configure-copilot-cli#disabling-client-side-telemetry).

## Skills, Instruktionen, MCP-Server

`SKILLS`, `INSTRUCTIONS` und `MCP_SERVERS` in `box.env` wählen aus den Defaults im Repository und den eigenen
Dateien in `ABOX_HOME` (gleicher Name: die eigene gewinnt). `abox up` und `abox update` installieren die
Auswahl root-eigen unter `/opt/abox/` und verlinken sie als User `agent` an die Stelle, an der der Box-Agent
sie liest. Eine eigene Datei des Agents an dieser Stelle ersetzen sie nicht. Fehlende Links legen sie bei
jedem Aufruf neu an.

| Auswahl | in der VM | verlinkt als | Details |
| --- | --- | --- | --- |
| `SKILLS` | `/opt/abox/skills/<name>/` | `~/.claude/skills`, `~/.copilot/skills`, `~/.pi/agent/skills` | [../skills/README.md](../skills/README.md) |
| `INSTRUCTIONS` | `/opt/abox/instructions/AGENTS.md` | `~/.claude/CLAUDE.md`, `~/.copilot/copilot-instructions.md`, `~/.pi/agent/AGENTS.md` | [../instructions/README.md](../instructions/README.md) |
| `MCP_SERVERS` | `/opt/abox/mcp/mcp.json` | `~/.pi/agent/mcp.json`, `~/.copilot/mcp-config.json`, `/etc/claude-code/managed-mcp.json` (root) | [../mcp/README.md](../mcp/README.md) |

```sh
abox skills --box <box>                 # verfügbar / gewählt / installiert, Projekt-Skills im Workspace
abox instructions --box <box> [--show]  # gewählt / installiert / Projekt-Dateien; --show: die zusammengesetzte Datei
abox mcp --box <box> [--show]           # gewählt / installiert / Policy und Token pro Server; --show: die Konfiguration
```

Die MCP-Konfiguration enthält keine Secrets; Regeln und Token liegen im Proxy. Eine VM, deren `agentctl` eine
dieser Funktionen noch nicht kennt, bekommt sie mit `abox update --box <box>`.

## Git über SSH (git-broker)

`git clone git@github.com:owner/repo.git` funktioniert in jedem Agent unverändert. `GIT_SSH_COMMAND`
leitet die Verbindung mit dem SSH-Key des Agents an den git-broker des Git-Hosts weiter
(`192.168.5.2:<listen>`, Host-Key gepinnt als `abox-git-broker`). Der Broker prüft Repo und Aktion (fetch/push)
gegen seine Policy und spricht mit seinem eigenen Key mit dem Git-Server. Diesen Key gibt es in der VM nicht.

SSH überträgt den Zielhost nicht, deshalb hat jeder Git-Server eine eigene Broker-Instanz mit eigenem Port,
definiert in `$ABOX_HOME/git/brokers.conf` (siehe [../egress/README.md](../egress/README.md#mehrere-git-server-brokersconf)).
Alle Instanzen teilen denselben Host-Key, die VM pinnt also nur einen Key. Die Firewall öffnet alle Ports aus
`GIT_HOSTS`. Ohne `GIT_HOSTS` nutzt eine Box alle Broker. Nur einzelne freischalten:

```sh
# $ABOX_HOME/boxes/<box>/box.env: host=<listen port aus brokers.conf>
GIT_HOSTS="github.com=2222"
```

```sh
abox up --box <box>     # übernimmt GIT_HOSTS (und WORKSPACE) in die VM (stoppt sie nur bei Änderung)
abox check --box <box>  # zeigt u. a. "git github.com ok"
abox shell --box <box> -- git ls-remote git@github.com:owner/repo.git
```

## VS Code Remote-SSH

`abox vscode --box <box> [--project <projekt>]` öffnet die Box in VS Code. Beim ersten Mal richtet es den Zugang ein: Login-Key
für User `agent`, `$ABOX_STATE/secrets/boxes/<box>/ssh_config` und eine Zeile `Include …/ssh_config` oben in
`~/.ssh/config` (mit Backup).

SSH-Hosts einer Box: **`abox-<box>`** (User `agent`, ohne sudo, für VS Code und Arbeiten mit Agent-Rechten)
und `lima-<box>` (Lima-Admin mit sudo, nur für Administration; von Lima in `~/.lima/<box>/ssh.config`).

Benötigte Client-Einstellungen in den VS-Code-User-Settings. Die VM lädt nichts selbst, der Host lädt
Server und Extensions und kopiert sie hinein:

```json
"remote.SSH.localServerDownload": "always",
"remote.downloadExtensionsLocally": true
```

- VS Code verbindet sich als `agent` (ohne sudo) über den festen Port `SSH_PORT`. Der Login-Key steht in
  `/etc/ssh/authorized_keys/agent`. Die Datei gehört root, der Agent kann also keine
  Keys hinzufügen. Erlaubt ist nur lokales Forwarding zum Loopback der VM (`PermitOpen 127.0.0.1:*`), damit
  ist der SSH-Zugang kein Tunnel nach aussen. Agent- und X11-Forwarding sind aus.
- Server, Extension Host, Terminals und `ssh abox-<box>` laufen mit einer eigenen Identität `<box>.vscode`
  (Gruppen `abox-agents`, `abox-vscode` und die des Box-Agents), samt CA und Git-Broker. VS Code liest
  `~/.vscode-server/server-env-setup`, das auf `/run/user/<uid>/abox/vscode/env` (tmpfs) verweist. Beim
  Boot legt `abox-vscode-env.service` diese Datei an.
- Copilot Chat im Remote-Fenster läuft über die Copilot-Regeln. Telemetrie, Cloud-Metadaten-Abfragen und
  Updates aus der VM lehnt der egress-proxy ab (siehe Audit-Log).
- Pro VM gilt `remote.autoForwardPorts: false` (`~/.vscode-server/data/Machine/settings.json`).
- Workspace Trust für `/workspace` nicht abschalten: Agents können `.vscode/tasks.json` und `settings.json`
  verändern, und VS Code führt Tasks auf Wunsch aus.

Ohne Remote geht es auch: den `WORKSPACE` lokal öffnen (derselbe Ordner wie `/workspace`) und die Agents mit
`abox run …` starten.

## Services der Box vom Host aus (Tunnel)

```sh
abox tunnel --box <box>                             # Ports aus TUNNEL_PORTS in box.env
abox tunnel --box <box> --port 3000 --port 8000:80  # oder als Argumente: <port> bzw. <host-port>:<box-port>
```

Der Tunnel ist eine SSH-Verbindung als `agent` (Host `abox-<box>`, wie VS Code) mit lokalem Forwarding:
`localhost:<host-port>` auf dem Host → `localhost:<box-port>` in der VM. Er läuft im Vordergrund bis Ctrl-C.
Auf dem Host wird nur `127.0.0.1` gebunden, die Ports sind also nicht im Netzwerk sichtbar. Das Ziel `localhost` löst
sshd in der VM auf und probiert `127.0.0.1` und `::1`. Der Service darf also auf `localhost`, `127.0.0.1`,
`::1` oder `0.0.0.0` lauschen (Node/Vite binden `localhost` teils nur an `::1`). Ist ein Host-Port belegt (z. B. 8888 vom egress-proxy oder
die Listen-Ports der Git-Broker), bricht der Tunnel mit einer Meldung ab (`ExitOnForwardFailure`). Die
`portForwards` von Lima bleiben gesperrt; die Richtung ist nur Host → Box, die Box erreicht über den Tunnel
nichts auf dem Host.

## Sicherheitsmodell

- **Firewall** (`table inet abox`, root): Ausgang ist nur zum egress-proxy und zum git-broker erlaubt, alles andere wird
  abgelehnt und geloggt (`abox-egress-drop:`). Das gilt auch für DNS, NTP und andere Dienste auf dem Host
  (z. B. ein lokaler Upstream-Proxy). Die Regeln werden beim ersten Boot geladen, bevor Pakete installiert werden. Auf späteren
  Boots lädt sie eine systemd-Unit vor dem Netzwerk. Kann nftables nicht installiert werden, entfernt
  `boot.sh` die Default-Route (fail closed).
- **Ohne Root**: Agents laufen als `agent` ohne sudo und ohne Passwort und können weder die Firewall noch die
  Credentials ändern oder lesen. Der Lima-Admin-User hat eine andere UID und ein privates Home.
- **Keine Host-Mounts** ausser dem `WORKSPACE`. Der Default-Mount des Home-Verzeichnisses wäre ein Leck:
  `~/.ssh`, Tokens und die CA-Keys des egress-proxys (`ABOX_STATE`) lägen sonst in der VM.
- `propagateProxyEnv: false` (sonst setzt Lima den Host-Proxy und umgeht den mitmproxy), kein
  SSH-Agent-Forwarding, keine Portweiterleitungen, kein containerd.
- `dev.tty.legacy_tiocsti=0`: Ein Agent kann keine Tastendrücke in das Terminal des sudo-fähigen Users
  einschleusen.
- Docker läuft nur rootless. Der root-Daemon ist deaktiviert.
- Die Uhrzeit synchronisiert Lima über den Guest-Agent. NTP ist blockiert und nicht nötig.

### Grenzen

- Box-Agent, `shell` und VS Code Remote laufen unter derselben UID. Sie sind gegen die VM isoliert, aber nicht
  gegeneinander: Was in `shell` läuft (z.B. `npm install`-Skripte), kann den Login des Box-Agents
  (`~/.claude` usw.) sowie seinen Proxy-Token und SSH-Key (`/proc/<pid>/environ`, `/run/user/<uid>/abox/`)
  lesen. Deshalb hat jede Box nur einen Agent; andere Agents laufen in eigenen Boxen.
- Boxen mit demselben `WORKSPACE` können sich über Dateien beeinflussen (Git-Hooks, `.vscode/tasks.json`,
  `.envrc`). `abox new` gibt deshalb jeder Box einen eigenen Workspace.
- Eine VM aus der Zeit vor abox (ohne Lima-Param `Agent`) lässt weiterhin alle Agents zu, bis sie mit
  `abox destroy` und `abox up` neu erstellt wird.
- Der Docker-Token (`<box>.docker`) liegt in der Daemon-Konfiguration des Users `agent` und ist für Agents
  lesbar. Er darf deshalb nur Registry-Downloads erlauben.
- Container vertrauen der egress-CA nicht automatisch. Für TLS aus Containern das CA-Zertifikat einbinden,
  z. B. `-v /etc/ssl/certs/ca-certificates.crt:/etc/ssl/certs/ca-certificates.crt:ro`.
- Git über SSH geht nur über die git-broker-Instanzen zu den `GitHosts`. Anderes SSH ist blockiert. Der Broker sieht
  Repo und Aktion, aber nicht den Inhalt, also weder Commits noch Branches.
- Der Agent-User hat die Host-UID, damit er im virtiofs-Workspace schreiben kann.

# Teil 2: Entwicklung (box/Justfile)

Allgemeines zur Entwicklung (Schichten, Vertrag mit der CLI, Worktree): [../docs/development.md](../docs/development.md).

| Datei | Zweck |
| --- | --- |
| [abox.yaml](abox.yaml) | Lima-Template |
| [guest/boot.sh](guest/boot.sh) | Bei jedem Boot früh: VM-Credential, apt-Proxy, Firewall-Regeln + systemd-Unit, sysctls |
| [guest/firewall.sh](guest/firewall.sh) | Installiert nftables über den Proxy und aktiviert die Firewall, bevor Lima Pakete installiert |
| [guest/provision.sh](guest/provision.sh) | Node (NodeSource), Python, just, Docker (rootless), Agent-User, Agents |
| [guest/agentctl](guest/agentctl) | Startet Agents und verwaltet deren Proxy-Credentials, Skills, Instruktionen, MCP |
| [guest/agents.conf](guest/agents.conf) | Agent-Name → Befehl (Katalog; pro Box startbar sind nur ihr Agent und `shell`) |
| [guest/selftest.sh](guest/selftest.sh) | Sicherheits- und Funktionstest (`just verify`, Teil von `abox check`) |
| [Justfile](Justfile) | Host-Seite: Identitäten, VM-Lebenszyklus, Credentials, Skills, VS Code Remote-SSH |
| [abox_paths.py](abox_paths.py) | Orte (Repository, `ABOX_HOME`, `ABOX_STATE`) und Suchpfad für Skills, Instruktionen, MCP |
| [skills.py](skills.py) | Skills: auflisten, prüfen, für eine Box packen, Projekt-Skills melden |
| [instructions.py](instructions.py) | Instruktionen: auflisten, prüfen, für eine Box zusammensetzen, Projekt-Dateien melden |
| [mcp.py](mcp.py) | MCP-Server: auflisten, prüfen, die MCP-Konfiguration des Box-Agents erzeugen |
| [tests/](tests) | Tests von `skills.py`, `instructions.py`, `mcp.py` und der Gegenstücke in `agentctl` (`just test`) |

Die Rezepte gelten im Ordner `box/` (`cd box && just`; vom Root aus `just --justfile box/Justfile <rezept>`).
Welche Box gemeint ist, bestimmt `BOX` (Pflicht, es gibt keinen Default; `VM_NAME` geht weiterhin). Ihre
Definition steht in `$ABOX_HOME/boxes/<name>/box.env`. `abox <befehl> <box>` nimmt die Box dagegen als Argument.

```sh
export BOX=mybox         # Box wählen
just up                  # Identitäten im egress-proxy + VM erstellen + starten + Credentials übertragen
just verify              # Selbsttest (Firewall, Isolation, Proxy, Tools, Docker)
just run copilot         # Box-Agent in /workspace starten (der Agent aus box.env; immer auch: shell)
just run --workdir dependency-management copilot  # Relative Pfade beginnen unter /workspace
just run shell -- docker run --rm hello-world
just config-diff [-v]    # ist die VM-Konfiguration veraltet? (-v: Diff, ohne Token)
just reconfigure         # nur die VM-Konfiguration übernehmen (Teil von abox update)
just identities | create | start | creds | sync | stop | delete
```

Skills, Instruktionen und MCP-Server: `just skills-sync`, `instructions-sync` und `mcp-sync` (Teil von `up` und
`update`) erzeugen die Datei auf dem Host (`skills.py pack` deterministisch, `instructions.py render`,
`mcp.py render` im Format des Agents) und übergeben sie per stdin an `agentctl … sync`. `agentctl skills sync`
prüft das Archiv (nur Ordner und Dateien unter gültigen Skill-Namen, keine Links). `just skills-diff`,
`instructions-diff` und `mcp-diff` vergleichen den Hash mit `agentctl … hash` in der VM; `just mcp-check`
prüft per `eval`, ob die Box-Policy dem Agent `initialize` erlaubt und ob der Proxy einen Token hat.

VS Code: `just vscode-setup <box>` (Login-Key, Proxy-Umgebung, `ssh_config`), `just vscode-ssh-config` (Include in
`~/.ssh/config`), `just vscode`. `abox vscode` ruft die ersten beiden bei Bedarf selbst auf.

In der VM (als Lima-Admin):

```sh
agentctl list | status | check
agentctl creds set copilot < token        # Client-Name wird zu <box>.copilot
agentctl run --workdir /workspace/dependency-management claude -- --help
agentctl update                            # Agent-CLIs aktualisieren
agentctl tools                             # gh, rsvg-convert, drawio installieren/aktualisieren
agentctl skills list | hash, agentctl instructions list | hash, agentctl mcp list | hash
```

Einen neuen Agent hinzufügen: [../docs/development.md](../docs/development.md#einen-agent-hinzufügen).

## Parameter

Beim Erstellen setzbar (`limactl create --param KEY=VALUE`, das Justfile setzt die ersten drei Zeilen und den
absoluten Pfad der egress-CA unter `caCerts`):

| Param | Default | |
| --- | --- | --- |
| `EgressClient` / `EgressToken` | `<box>.system` (von `just create`) / – | VM-Identität |
| `Agent` | – | Box-Agent (`AGENT` aus `box.env`); leer = alle Agents (VMs vor abox) |
| `AgentUID` | `501` | Host-UID (`id -u`) |
| `EgressProxyHost` / `EgressProxyPort` | `192.168.5.2` / `8888` | Proxy aus Sicht der VM |
| `EgressGitPort` / `GitHosts` | `2223` / – | Port für Einträge ohne `=port` / Git-Hosts als `host[=port] …` (`GIT_HOSTS` aus `box.env`, Default: alle Broker aus `brokers.conf`) |
| `NodeMajor` | `26` | NodeSource-Major-Version |
