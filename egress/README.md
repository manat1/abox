# egress-proxy (abox)

Teil von [abox](../README.md). Dieses Dokument erklärt, wie Proxy, Policies, Credentials und Git-Broker
funktionieren; im Alltag bedient man sie mit `abox` (`abox proxy setup`, `abox policy --box <box>`, `abox cred add --box <box>`,
`abox logs`, `abox proxy update`). Die `just`-Befehle gelten im Ordner `egress/` und sind für die Entwicklung
und Sonderfälle ([Entwicklung](#entwicklung-egressjustfile)).

Egress-Proxy für Agent-VMs auf Basis von [mitmproxy](https://mitmproxy.org) mit TLS-Interception
über eine eigene Root-CA. Jede VM authentisiert sich per `Proxy-Authorization`. Policies greifen auf
**Client/Gruppe, Domain, Port, Methode, URL-Pfad, Query-Parameter, Header und JSON-Werte im Body**.

```text
VM (HTTPS_PROXY=http://<vm>:<token>@proxy:8888, vertraut der Root-CA)
  │  CONNECT host:443 + Proxy-Authorization
  ▼
mitmproxy (egress_addon.py)
  1. Auth:       Client + Token (sha256-Hash) [+ optional Quell-CIDR]   → sonst 407
  2. CONNECT:    Client/Gruppe + Host + Port vorprüfen                  → sonst 403 (keine TLS-Interception)
  3. TLS:        Zertifikat vom Intermediate signiert; SNI muss zum CONNECT-Ziel passen
                 (Ausnahme: Passthrough-Regeln ohne Inspektion)
  4. Request:    Methode, Pfad, Query, Header, JSON-Body → erste passende Regel entscheidet → 403 + Audit-Log
  ▼
Upstream-Proxy (optional, z. B. host.containers.internal:3128) → Internet
```

## Struktur

| Pfad | Inhalt |
| --- | --- |
| [compose.yaml](compose.yaml) | mitmproxy- und Broker-Container (read-only, ohne Capabilities, unprivilegierter User); Mounts: [../docs/development.md](../docs/development.md#container) |
| [proxy/egress_addon.py](proxy/egress_addon.py) | mitmproxy-Addon: Auth, Policy-Durchsetzung, Audit-Log, Hot-Reload |
| [proxy/policy_engine.py](proxy/policy_engine.py) | Policy-Engine (ohne mitmproxy-Abhängigkeit, testbar) |
| [proxy/policyctl.py](proxy/policyctl.py) | CLI: Clients anlegen/rotieren/löschen, Policy prüfen, Requests evaluieren |
| [proxy/entrypoint.sh](proxy/entrypoint.sh) | Startet `mitmdump` (Upstream-Modus, CA-Bundle, sichere Defaults) |
| [../policy/policy.yaml](../policy/policy.yaml) | Einstieg: globale Regeln (Guards, VM-Provisionierung, alle Agents), Liste der Regeldateien (`include`), Referenz im Kopfkommentar |
| `../policy/policy-docker.yaml`, `policy-agent-<agent>.yaml` | Docker-Daemons bzw. ein Agent-Typ in allen Boxen (auf die Gruppe beschränkt) |
| [../policy/examples/](../policy/examples/) | Vorlagen: `brokers.conf` und Git-Policies (`abox proxy setup` kopiert sie nach `$ABOX_HOME/git/`), `clients.yaml` |
| [scripts/init-ca.sh](scripts/init-ca.sh) | Root-CA + Intermediate-CA erzeugen |
| [git-broker/](git-broker/) | Git-over-SSH-Broker (OpenSSH mit erzwungenem Befehl), eine Instanz pro Zeile in `brokers.conf` ([brokers.sh](git-broker/brokers.sh) erzeugt die Compose-Dienste) |
| [mcp-lab/](mcp-lab/) | MCP-Lab: Entrypoint des MCP Inspectors (Proxy-Identität) und TCP-Relay für den Browser |
| `$ABOX_HOME/policy/<name>.yaml` | eigene Regeln für alle Boxen (ohne Scope; z. B. Recherche-Hosts, MCP-Lab mit `groups: [abox-mcp-lab]`) |
| `$ABOX_HOME/boxes/<box>/policy.yaml` | Regeln, die nur für eine Box gelten (auf deren Identitäten beschränkt; `abox policy --box <box>`) |
| `$ABOX_HOME/git/brokers.conf` | Git-Broker: Name, Upstream, Listen-Port, Policy-Datei (eine Zeile pro Broker) |
| `$ABOX_HOME/git/<policy>.yaml` | Git-Regeln pro Broker-Instanz: Client/Gruppe × Repo × fetch/push (Dateiname aus `brokers.conf`) |
| `$ABOX_HOME/ca/` | Firmen-CAs, denen Proxy und Broker upstream vertrauen (z. B. wenn der Firmenproxy selbst TLS aufbricht) |
| `$ABOX_HOME/egress.env` | Einstellungen (aus [.env.example](.env.example)): Upstream-Proxy, Ports, `POLICY_*` |
| `$ABOX_STATE/clients/clients.yaml` | VM-Identitäten: Token-Hashes, Gruppen, Git-Keys |
| `$ABOX_STATE/credentials/` | Credential-Profile (`abox cred add`) |
| `$ABOX_STATE/secrets/egress/pki/` | Generierte CA-Dateien |
| `$ABOX_STATE/secrets/egress/git-broker/` | Host-Key des Brokers (gilt für alle Instanzen) |
| `$ABOX_STATE/secrets/egress/git-broker-<name>/` | Upstream-Key und gepinnte Upstream-Host-Keys einer Broker-Instanz |
| `$ABOX_STATE/compose.brokers.yaml` | Compose-Dienste der Broker, bei jedem `just`-Aufruf aus `brokers.conf` erzeugt (nicht bearbeiten) |
| `$ABOX_STATE/secrets/egress/mcp-lab/` | Proxy-Token der Identität `mcp-lab.inspector` |
| `$ABOX_STATE/logs/` | Logdateien von Proxy und Brokern |

## Einrichten

```sh
abox proxy setup   # egress.env und Git-Policies aus den Vorlagen, CA, Broker-Keys, Broker-Image, Start
abox proxy status  # laufen Proxy und Broker, antwortet der Proxy?
abox proxy update  # Images aktualisieren, laufende Container ersetzen (--latest: gepinnte Versionen anheben)
```

Danach `$ABOX_HOME/egress.env` prüfen (`UPSTREAM_PROXY`, `POLICY_*`) und die ausgegebenen Broker-Keys bei GitLab
bzw. GitHub registrieren. Voraussetzungen: Podman oder Docker, `just`, `openssl`.

Die Engine wählt das Justfile selbst: `ENGINE` (`podman`/`docker`), falls gesetzt, sonst die Engine, in der die
abox-Container schon laufen, sonst die erste erreichbare (Podman vor Docker). `just help` zeigt sie an.
Für `podman compose` genügt `podman-compose` oder `docker-compose` als Provider: vom Compose-Programm werden nur
`build`, `pull`, `up`, `stop`, `down` und `config --services` verwendet, alles andere läuft direkt über die Engine.
`COMPOSE` setzt einen eigenen Compose-Befehl. Beim Wechsel der Engine zuerst `just down` mit der alten
(`ENGINE=docker just down`), sonst sind die Ports belegt. `host.containers.internal` in `UPSTREAM_PROXY`
gilt für beide (unter Docker Desktop wird daraus `host.docker.internal`).

## PKI

`abox proxy setup` (`just ca`) erzeugt in `$ABOX_STATE/secrets/egress/pki/`:

- **Root-CA** (`root/`, EC P-384, 10 Jahre). Nur `abox-egress-root-ca.crt` wird auf die VMs
  verteilt. Den Root-Key nach der Erstellung offline ablegen. Er wird nur zum Erneuern des Intermediate gebraucht.
- **Intermediate-CA** (`intermediate/`, EC P-256, 397 Tage, `pathlen:0`, EKU `serverAuth`). Nur dieser
  Key kommt in den Container (`mitmproxy/mitmproxy-ca.pem` = Key + Intermediate + Root). Er wird beim Start
  in ein tmpfs kopiert.

Erneuern: `just ca-renew && just recreate`. Die VMs müssen nichts ändern, weil die Root-CA gleich bleibt.
Namen und Laufzeiten lassen sich über `CA_ORG`, `ROOT_CA_CN`, `INT_CA_CN`, `ROOT_CA_DAYS` und `INT_CA_DAYS`
anpassen.

## Eine VM ohne abox anbinden

abox richtet seine Boxen selbst ein. Eine andere VM braucht die Root-CA, eine Identität (`just add-client`, siehe
unten) und die Proxy-Variablen:

```sh
# Root-CA installieren (Debian/Ubuntu)
sudo cp abox-egress-root-ca.crt /usr/local/share/ca-certificates/ && sudo update-ca-certificates
# RHEL/Fedora: /etc/pki/ca-trust/source/anchors/ + update-ca-trust

export HTTPS_PROXY=http://vm-agent-01:<token>@<proxy-host>:8888
export HTTP_PROXY=$HTTPS_PROXY NO_PROXY=localhost,127.0.0.1
# Laufzeiten mit eigenem CA-Store:
export NODE_EXTRA_CA_CERTS=/usr/local/share/ca-certificates/abox-egress-root-ca.crt
export REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
```

Zusätzlich muss der direkte Egress der VMs per Firewall blockiert sein, sodass nur der Proxy erreichbar ist.
Ohne diese Sperre lässt sich der Proxy umgehen.

## Clients (VM-Identitäten)

`abox up --box <box>` legt die Identitäten einer Box selbst an. Von Hand (in `egress/`):

```sh
just add-client vm-build-01 --group build --cidr 10.20.0.15/32 --description "Build runner"
just rotate-client vm-build-01      # neuer Token, alter wird ungültig
just remove-client vm-build-01
```

In `$ABOX_STATE/clients/clients.yaml` steht nur der SHA-256-Hash eines 256-Bit-Zufallstokens. Mit `disabled: true` wird eine VM
gesperrt. Das gilt per Hot-Reload auch für bereits offene Verbindungen. `source_cidrs` bindet die Identität an
Quellnetze. Achtung: Mit Rootless-Podman und Port-Forwarding (z. B. auf macOS) sieht der Proxy statt der
echten VM-IP die Gateway-IP.

## Policies

Siehe Kopfkommentar in [../policy/policy.yaml](../policy/policy.yaml). Die Regeln sind auf drei Ebenen und
mehrere Dateien verteilt. `policy.yaml` listet sie unter `include` in Auswertungsreihenfolge (eigene Regeln
zuerst, dann die Dateien der Reihe nach, erste passende Regel gewinnt):

```yaml
rules:                                   # globale Regeln (Werkzeug), vor allen Dateien
  - {name: deny-destructive-methods, match: {methods: [DELETE]}, action: deny}
include:
  - {dir: ../site}                                              # $ABOX_HOME/policy/*.yaml, ohne Einschränkung
  - {boxes: ../boxes}                                           # $ABOX_HOME/boxes/<box>/policy.yaml, je nur <box>.*
  - {file: policy-agent-copilot.yaml, groups: [abox-copilot]}   # nur Clients dieser Gruppe
  - policy-x.yaml                                               # ohne Einschränkung
```

`box` und `groups` schränken alle Regeln der Datei zusätzlich zu deren eigenen `clients`/`groups` ein.
Eine Box-Datei kann also nie einer anderen Box etwas erlauben. Die globalen Regeln in `policy.yaml` gelten vor
allen Dateien: Was dort erlaubt oder verboten ist, kann keine andere Datei ändern.

- `{dir: ../site}` bindet jede `<name>.yaml` in `$ABOX_HOME/policy/` ein (im Container `/config/site`, nach Namen
  sortiert; Dateien mit `_` am Anfang nicht). Diese Regeln gelten wie geschrieben, also für **jede** Identität,
  die sie nicht selbst mit `clients`/`groups` einschränken. Sie stehen vor den Box-Regeln: Eine Box kann
  eigene Regeln nicht aufheben.
- `{boxes: ../boxes}` bindet `policy.yaml` jeder Box ein (im Container `/config/boxes`), den Scope `box: <box>`
  leitet der Proxy aus dem Ordnernamen ab. Neue Boxen brauchen deshalb keinen Eintrag; `abox new` legt die Datei
  an, der Proxy lädt sie automatisch.

Aufbau einer Regel:

```yaml
default_action: deny
rules:                         # erste passende Regel gewinnt
  - name: llm-chat
    groups: [agents]           # oder clients: [vm-agent-01]
    match:
      hosts: [api.openai.com]  # exakt, "*.example.com", Glob, "~regex"
      methods: [POST]
      paths: [/v1/chat/completions]   # "*" = ein Segment, "**" = beliebig tief
      query:
        api-version: {in: ["2024-10-21"], optional: true}
      headers:
        content-type: {prefix: application/json}
      json:
        model: [gpt-4.1, gpt-4.1-mini]              # Liste = in
        max_tokens: {type: integer, lte: 8192, optional: true}
        "messages[*].role": {in: [system, user, assistant, tool]}
        "tools[*].type": {not_in: [web_search], optional: true}
    action: allow              # allow | deny | passthrough
    # upstream_tls_verify: false   # nur für LAN-Geräte mit selbstsigniertem Zertifikat, siehe unten
```

Policies vor dem Ausrollen testen (in `egress/`):

```sh
just eval --client vm-agent-01 POST https://api.openai.com/v1/chat/completions \
  --json '{"model":"gpt-4.1","messages":[{"role":"user","content":"hi"}]}'
# connect: allow  rule=llm-chat-completions
# request: allow  rule=llm-chat-completions
```

Änderungen an `policy.yaml`, an allen eingebundenen Dateien (auch neuen in `$ABOX_HOME/policy/` und neuen Boxen) und an `clients.yaml` werden ohne Neustart übernommen. Änderungen am Python-Code
(`proxy/*.py`) brauchen `just recreate`. Eine ungültige Datei wird
abgelehnt und geloggt, die vorherige Policy bleibt aktiv. Auf macOS mit podman-Machine kann die Übernahme
wegen des virtiofs-Cachings einige Sekunden dauern.

### Lokale Credentials

Mit `abox cred add --box <box>` lassen sich `Authorization`- und `Cookie`-Header aus einem cURL-Aufruf
übernehmen, oder ein nackter Token (API-Key, Personal Access Token): Ist der eingefügte Text kein cURL-Aufruf,
fragt das CLI nach dem Host oder einer HTTPS-URL und speichert `Authorization: Bearer <token>`. Ein Token, der
schon mit `Bearer ` oder `token ` beginnt, bleibt so. Basic-Auth und Cookies gehen nur per cURL. Die
Zwischenablage wird nach dem Lesen geleert. Freigegeben sind sie für den Agent der Box, optional auch für `shell` und `vscode`
(`abox cred add --box <box> --identity shell --identity vscode`). Ein Profil gehört damit genau einer Box: `abox cred list --box <box>` zeigt nur
deren Profile, `abox cred rm --box <box> --host <host>` entfernt nur eigene. Für Sonderfälle (Gruppen, mehrere Boxen) fragt
`just credentials` in `egress/` frei nach Client-IDs und Gruppen. Das Tool leitet den exakten Host aus der URL ab
und speichert Werte getrennt mit Dateirechten `600` unter `$ABOX_STATE/credentials/`
(im Container nur lesbar). Der Proxy ersetzt diese Header erst nach einer erfolgreichen Policy-Prüfung,
und nur für den passenden Host und freigegebenen Client bzw. Gruppe. Bei diesen Requests entfernt
er `Set-Cookie` aus der Antwort. TLS-Passthrough-Verbindungen können nicht injiziert werden.

```sh
abox cred add --box mybox                 # Agent von mybox
abox cred list --box mybox
abox cred rm --box mybox --host api.example.com
```

Nach dem Speichern, Aktualisieren oder Entfernen eines Profils startet das CLI nur den `egress-proxy`
neu, damit die Änderungen sofort aktiv sind. Bei einem Neustartfehler bleiben die Dateien gespeichert
bzw. entfernt; das CLI meldet den Fehler samt erneutem `just recreate-proxy`-Befehl.
Credentials sollten nur für notwendige Hosts und dedizierte Clients/Gruppen freigegeben werden;
eine Egress-Allow-Regel für den Host bleibt zusätzlich erforderlich. Die Eingabe (cURL-Aufruf oder Token)
wird nicht angezeigt und nicht ausgeführt.

### Dienste auf dem Host (z. B. oMLX)

Ein Dienst, der auf dem Mac nur auf `127.0.0.1` lauscht (z. B. ein lokaler Modell-Server), ist für die Boxen
über den Proxy als `host.containers.internal:<port>` erreichbar (unter Docker auch `host.docker.internal`). Für
diese Hosts (Option `egress_local_hosts`, Default `credentials.LOCAL_HOSTS`) gilt:

- Der Proxy verbindet immer **direkt**, nie über den Upstream-Proxy, der sie weder erreicht noch auflöst.
- Credential-Profile werden auch über **HTTP** eingesetzt (sonst nur HTTPS), denn der Request verlässt den Mac
  nicht. `abox cred add` nimmt deshalb auch `http://host.containers.internal:<port>/…` an, für andere Hosts nur
  HTTPS.
- `host.containers.internal` führt zu **jedem** Dienst auf dem localhost des Macs. Regeln dafür immer mit
  `ports: [<port>]` und Pfaden einschränken.

Beispiel: pi in einer Box `mybox` nutzt nur oMLX (OpenAI-API auf Port 8000) und keine Cloud-Modelle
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

In pi ist oMLX ein Provider in `~/.pi/agent/models.json` (`baseUrl: http://host.containers.internal:8000/v1`,
`api: openai-completions`, `apiKey` nur ein Platzhalter); den echten Key setzt der Proxy ein
(`abox cred add --box mybox`, Host `host.containers.internal`).

### Semantik und Schutzmechanismen

- **Pfade** werden vor dem Vergleich normalisiert: Percent-Decoding, `//` wird zu `/`, `.`/`..` werden aufgelöst.
  Damit greifen Umgehungen wie `/a/%2e%2e/b` nicht.
- **Mehrfachwerte** (wiederholte Query-Parameter, `[*]` im JSON-Pfad) müssen standardmäßig *alle* passen
  (`match: all`). Für Deny-Regeln ist meist `match: any` sinnvoll.
- **Fehlende Werte** matchen nicht, ausser mit `optional: true` oder `present: false`.
  `query_strict: true` lehnt zusätzlich nicht gelistete Parameter ab.
- **JSON**: strikte Typen (`"10"` ≠ `10`, `0` ≠ `false`). Bodies mit doppelten Keys und nicht parsebare
  Bodies erfüllen keine JSON-Bedingung. `Content-Encoding` (gzip etc.) wird vorher dekodiert.
- **Domain-Fronting**: Host-Header und TLS-SNI müssen zum CONNECT-Ziel passen.
- **Ports**: Ohne Angabe gelten nur 80 und 443 (`ports: "*"` für alle).
- **Nicht-HTTP-Verkehr** in CONNECT-Tunneln wird blockiert. HTTP/3 ist deaktiviert.
  Für Endpunkte mit Certificate-Pinning oder mTLS gibt es `action: passthrough`, das nur mit
  Client/Gruppe/Host/Port kombinierbar ist und keine Inspektion erlaubt.
- **Upstream-Zertifikat nicht prüfen**: `upstream_tls_verify: false` auf einer Regel schaltet die Prüfung des
  Server-Zertifikats (Kette und Hostname) nur für HTTPS-Requests ab, die diese Regel erlaubt, z. B. für ein
  LAN-Gerät mit selbstsigniertem Zertifikat ohne passenden Hostnamen. Gegenüber dem Client bleibt alles gleich
  (Interception mit der Proxy-CA, Policy pro Request). Nur mit `action: allow` und exakten `hosts` (keine
  Wildcards, Globs oder Regex). Credential-Profile werden für solche Requests nie injiziert. Die Entscheidung
  fällt pro Upstream-Verbindung beim ersten Request, weitere Requests auf derselben Verbindung nutzen sie mit.
  Im Log steht `tls=noverify`.
- Request-Bodies werden immer vollständig gepuffert, damit JSON-Regeln den ganzen Body sehen. Requests über
  `MAX_REQUEST_BODY` (Default 10 MB) werden mit 413 abgewiesen. Responses werden nicht inspiziert und ungepuffert
  gestreamt (grosse Downloads, SSE-Token-Streaming von LLM-APIs).

### Bekannte Grenzen

- `Proxy-Authorization` geht zwischen VM und Proxy im Klartext über die Leitung (Basic-Auth). Proxy und VMs
  sollten deshalb in einem isolierten Netz oder hinter WireGuard/IPsec laufen.
- WebSocket-Upgrades werden geprüft, die einzelnen Nachrichten danach nicht.
- Prüfungen auf Form-Bodies (`application/x-www-form-urlencoded`, multipart) gibt es nicht. Allow-Listen mit
  JSON-Bedingungen sind deshalb sicherer als Deny-Regeln.
- Ziele mit internen IPs werden nicht automatisch geblockt. Erlaubte Hosts gezielt definieren.

## MCP-Lab (MCP Inspector)

Zum Erkunden von Remote-MCP-Servern und zum Ableiten von Policies läuft der
[MCP Inspector](https://github.com/modelcontextprotocol/inspector) (offizielles Image, Version in
[compose.yaml](compose.yaml)) als Container neben dem Proxy, unabhängig von jeder Box:

```text
Browser (Host) ── 127.0.0.1:6274 ──► mcp-inspector-ui (Relay, Netz egress + mcp-lab)
                                        │
                                        ▼  Netz mcp-lab (internal: kein Gateway, kein Internet, kein Host)
                                     mcp-inspector ── HTTPS_PROXY (mcp-lab.inspector) ──► egress-proxy:8888
                                                                                            │ eigene Regeln,
                                                                                            │ Token-Injektion, Audit-Log
                                                                                            ▼
                                                                                         MCP-Server
```

- Der Inspector hängt nur am internen Netz `mcp-lab`. Sein einziger Partner dort ist der egress-proxy.
  Externe Namen lösen nicht auf, direkte IPs und der Host sind nicht erreichbar. Jeder Request geht deshalb
  über den Proxy, mit eigener Identität `mcp-lab.inspector` (Gruppe `abox-mcp-lab`). Box-Regeln gelten dafür
  nie, die Lab-Regeln nie für eine Box.
- Docker publiziert keine Ports von Containern in internen Netzen. Den Browser-Zugang übernimmt deshalb ein
  kleiner TCP-Relay ([mcp-lab/relay.mjs](mcp-lab/relay.mjs), gleiches Image), nur auf `127.0.0.1`. Die Boxen
  erreichen diese Ports nicht: Ihre Firewall lässt nur den Proxy- und die Broker-Ports zu.
- Tokens der MCP-Server bleiben im Proxy (`just lab-cred`, wie `abox cred add`). Im Inspector bleibt die
  Authentisierung leer. Eigene Secrets des Inspectors (z. B. in der UI eingegebene Header) liegen nur im
  Speicher (`MCP_INSPECTOR_SECRET_STORE=memory`); das Volume `mcp-lab-data` speichert nur die Serverliste.
- `just start` startet das Lab nicht (Compose-Profil `mcp-lab`). `just stop` und `just down` beziehen es ein.
- Das Lab hat keine Regeln im Repository. Die Server, die es erkunden darf, stehen in `$ABOX_HOME/policy/`
  (z. B. `mcp-lab.yaml`), jede Regel mit `groups: [abox-mcp-lab]`, sonst gälte sie für alle Identitäten.

```sh
just lab                 # einmalig Identität + Token (lab-init), dann Inspector starten → http://localhost:6274
just lab-cred            # Token eines MCP-Servers hinterlegen: API-Key kopieren, Enter, Host/URL eingeben
just lab-cred list       # bzw. rm <host>
just lab-logs            # Audit-Log nur des Labs, mit mcp=<Methode>[:<Tool>]
just lab-stop
```

Im Browser: Transport **Streamable HTTP**, URL des Servers (z. B. `https://wiki.example.com/mcp`), keine
Authentisierung. Ohne hinterlegtes Token antwortet ein Server mit 401, und der Inspector bietet OAuth an.
Das ist bewusst nicht freigegeben (die Lab-Regel erlaubt nur `/mcp`, nicht `/.well-known/oauth-*` und die
Login-Pfade): Mit OAuth läge das Token beim Client. Stattdessen einen API-Key mit `just lab-cred` hinterlegen,
z. B. für Outline: unter Settings → API Keys erzeugen und kopieren, `just lab-cred`, Enter, als Host
`wiki.example.com` (oder die URL des Servers) eingeben. Ohne Browser gibt es den CLI-Modus:

```sh
podman exec abox_mcp-inspector_1 sh /lab/entrypoint.sh --cli https://wiki.example.com/mcp --transport http --method tools/list
```

Vorgehen beim Ableiten: Server in `$ABOX_HOME/policy/mcp-lab.yaml` mit `groups: [abox-mcp-lab]` breit
freigeben (Host, `/mcp`, GET/POST), im Inspector durchspielen, in `just lab-logs` ablesen, welche Methoden
und Tools gebraucht werden, dann schmale Regeln für den Box-Agent schreiben und mit `just eval` prüfen:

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

Für das Erkunden einen API-Key nur mit Leserechten verwenden: Die Lab-Regel schränkt `tools/call` nicht ein.
Credential-Profile gelten pro Host: Soll später auch ein Box-Agent denselben Server nutzen, teilen sich Lab und
Box dasselbe Token (`just credentials`, beide Clients freigeben).

## Git über SSH (git-broker)

Der GitLab-Server (z. B. `gitlab.example.com`) ist oft nur per SSH erreichbar (hier Port 2222). Durch einen
HTTP-Proxy liesse sich SSH nicht inspizieren. Deshalb gibt es einen eigenen Broker:

```text
VM: git@gitlab.example.com:team/repo.git ──ssh (Agent-Key)──> 192.168.5.2:2223 = git-broker (Host 127.0.0.1:2223)
  sshd: AuthorizedKeysCommand ordnet den Key einer Identität aus $ABOX_STATE/clients/clients.yaml zu
        (restrict,command="git-broker.py <client>": keine Shell, kein PTY, kein Forwarding)
  git-broker.py: SSH_ORIGINAL_COMMAND prüfen → Policy der Instanz ($ABOX_HOME/git/<policy>.yaml) → Audit-Log
        └─ ssh -i <Broker-Key> git@gitlab.example.com:2222 "git-upload-pack 'team/repo.git'"
```

- Erlaubt sind nur `git-upload-pack` und `git-upload-archive` (fetch), `git-receive-pack` (push) sowie
  `git-lfs-authenticate`. Repo-Pfade werden validiert (keine `..`, nur sichere Zeichen) und neu gequotet
  weitergereicht.
- Der echte Upstream-Key bleibt im Broker. Die VMs haben nur eigene Keys, die ausschliesslich beim Broker gelten.
  Gesperrt werden sie mit `disabled: true` oder `just remove-ssh-keys <client>`, ohne Neustart.
- Die SSH-Keys hängen an den bestehenden Identitäten in `clients.yaml` (`ssh_keys`). Gruppen gelten deshalb
  für HTTP und Git gleich.

`abox proxy setup` richtet die Keys ein (`just git-broker-init`) und gibt die Public Keys aus. Von Hand, in `egress/`:

```sh
just git-broker-init                         # Broker-Host-Key, Keys + gepinnte Host-Keys aller Broker (Fingerprints prüfen!)
# Die ausgegebenen Public Keys beim jeweiligen Git-Server registrieren, am besten bei einem Service-Account
# mit Zugriff nur auf die nötigen Projekte. Er begrenzt alles, was die Policy erlaubt.
just add-ssh-key vm-agent-01 < vm-key.pub    # Key einer Identität zuordnen
just git-eval --client vm-agent-01 push team/repo   # Policy des ersten Brokers; sonst --broker <name>
just start                                   # startet egress-proxy und alle git-broker
```

Die Regeln in der Policy-Datei einer Instanz werden bei jeder Verbindung neu gelesen. Platzhalter
`${POLICY_*}` (z. B. der eigene GitLab-Namespace) kommen aus `egress.env`. Code-Änderungen am Broker
brauchen `just git-broker-build && just recreate`. `just update` (= `abox proxy update`) zieht das mitmproxy-Image
neu, baut den Broker ohne Cache auf dem neuesten Alpine-Patchstand und ersetzt laufende Container; `just versions`
zeigt die Image-Stände und ob neuere Releases verfügbar sind. Der Broker baut die Verbindung zum Git-Server direkt auf, nicht
über den mitmproxy, und das Ziel ist fest konfiguriert (Upstream in `brokers.conf`). Firmen-CAs aus
`$ABOX_HOME/ca/` bekommt das Image beim Build (für `apk` hinter einem Firmenproxy).

Auf der VM-Seite (Box) sorgt `GIT_SSH_COMMAND` dafür, dass `git@gitlab.example.com:…` mit dem Key
des Agents zum Broker geht. Remote-URLs bleiben unverändert.

### Mehrere Git-Server (brokers.conf)

SSH überträgt den Zielhost nicht (anders als SNI bei TLS). Jeder Git-Server bekommt deshalb eine eigene
Broker-Instanz mit eigenem Port, eigenem Upstream-Key und eigener Policy. Der Broker-Host-Key und die
Agent-Keys sind für alle Instanzen gleich. Die Instanzen stehen in `$ABOX_HOME/git/brokers.conf`, eine pro
Zeile, beliebig viele:

```text
# name    upstream                        listen  policy
github    git@github.com:22               2222    git-policy-github.yaml
gitlab    git@gitlab.example.com:2222     2223    git-policy-gitlab.yaml
```

| Feld | Bedeutung |
| --- | --- |
| `name` | Container `git-broker-<name>`, Secrets in `secrets/egress/git-broker-<name>/`, Log `logs/git-broker-<name>-*.log` |
| `upstream` | `[<user>@]<host>[:<port>]` des Git-Servers (Default User `git`, Port 22) |
| `listen` | Host-Port `127.0.0.1:<listen>`, aus der VM `192.168.5.2:<listen>` |
| `policy` | Policy-Datei in `$ABOX_HOME/git/`; fehlt sie, legt `just init` sie aus `policy/examples/` an |

Das Justfile erzeugt daraus bei jedem Aufruf `$ABOX_STATE/compose.brokers.yaml` und übergibt es Compose mit
`-f`. Eine ungültige Zeile bricht jeden `just`-Aufruf mit Datei und Zeilennummer ab. Vor jedem Start
entfernt `_broker-sync` die Container von Brokern, die nicht mehr in `brokers.conf` stehen oder deren Zeile
sich geändert hat. `up` erzeugt sie dann neu.

```sh
just init                                    # fehlende Policy-Dateien aus den Vorlagen anlegen
just git-broker-init <name>                  # Key erzeugen, Host-Keys pinnen (Fingerprints prüfen!)
# Public Key beim Git-Server registrieren: Service-/Machine-User mit Zugriff nur auf die nötigen Repos, oder Deploy-Key
just git-eval --broker <name> --client vm-agent-01 push owner/repo
just start
```

Ist Port 22 im Firmennetz gesperrt, für GitHub `git@ssh.github.com:443` als Upstream eintragen (vor
`git-broker-init`, damit die richtigen Host-Keys gepinnt werden). Die Boxen nutzen ohne `GIT_HOSTS` in
`box.env` alle Broker (`<host>=<listen>`, bei gleichem Host der erste). Mit `GIT_HOSTS` wählt eine Box
einzelne aus, z. B. `GIT_HOSTS="github.com=2222"`.

## Audit-Log

Jede Entscheidung erzeugt eine Key-Value-Zeile auf stdout (`abox logs [--box <box>]`, `just logs`). Wie bei den Verbindungsmeldungen
von mitmproxy stehen Zeitstempel und Client-Adresse (`[ip:port]`) als Präfix davor, so lassen sich alle
Zeilen einer Verbindung zuordnen (`just logs -a | grep 10.20.0.15:51234`).

```
[21:27:22.184][10.20.0.15:51234] dec=allow  clt=vm-agent-01 CONNECT example.com:443 rule=example tls=inspect
[21:27:22.255][10.20.0.15:51234] dec=allow  clt=vm-agent-01 GET https://example.com/search?q rule=example cred=token,cookie stat=200 dur=0.071s b=5120
[21:27:22.699][10.20.0.15:51240] dec=deny   clt=vm-agent-01 CONNECT www.srf.ch:443 rule=<default>
```

Die Felder in dieser Reihenfolge (einige Keys sind abgekürzt, damit die Zeilen kurz bleiben):

| Feld | Steht für | Bedeutung |
|---|---|---|
| `dec` | decision | `allow` / `deny` für den Tunnel (`CONNECT`) oder den einzelnen Request, `unauth` (Proxy-Auth fehlgeschlagen); auf gleiche Breite aufgefüllt |
| `clt` | client | Authentifizierter Client |
| Request (ohne Key) | | `CONNECT host:port` oder `METHOD scheme://host[:port]/path?query`; der Port nur, wenn er vom Standard abweicht |
| `rule` | | Regel, die entschieden hat (`<default>`, wenn keine passt) |
| `mcp` | | Nur bei JSON-RPC-Bodies (MCP): Methode, bei `tools/call` und `prompts/get` mit Name (`tools/call:search`), `response` (Antwort des Clients auf einen Server-Request), `batch`; ungültige Namen als `?`. Nie Argumente |
| `tls` | | Bei `CONNECT`: `inspect` (TLS wird aufgebrochen, Requests einzeln geprüft) oder `passthrough`; bei Requests `noverify`, wenn das Upstream-Zertifikat nicht geprüft wurde (`upstream_tls_verify: false`) |
| `stat` | status | Nur bei erlaubten Requests: HTTP-Status der Antwort |
| `dur` | duration | Nur bei erlaubten Requests: Dauer bis zum Ende der Antwort |
| `b` | bytes | Nur bei erlaubten Requests: Grösse des Response-Body in Bytes |
| `cred` | credentials | Nur wenn injiziert: `token`, `cookie`, `token,cookie` oder bei anderem `Authorization`-Schema `authorization`; niemals die Credential-Werte |
| `reason`, `phase`, `error`, … | | Zusätzliche Details, z. B. der Grund eines Deny (nicht bei `<default>`) |

Erlaubte Requests werden erst geloggt, wenn sie abgeschlossen sind. Lange Streams (z. B. LLM-Antworten)
erscheinen also erst am Ende. Bricht ein Request ab, steht `error=` statt `stat=` in der Zeile. Von der Query
werden nur die Namen geloggt, die Werte nur mit `LOG_QUERY_VALUES=true`. Werte mit Leerzeichen stehen in
Anführungszeichen, leere Felder werden weggelassen.

`just logs` färbt `dec` ein und blendet die Verbindungsmeldungen von mitmproxy aus (`client/server
connect/disconnect`, `Streaming response`). `just logs -a` zeigt alle Zeilen, `LOGS_HIDE` (Regex) legt fest,
was ausgeblendet wird.

Der git-broker schreibt weiterhin JSON, mit `"component":"git-broker"` sowie `repo` und `operation`.

## Logdateien

Zusätzlich zur Konsole (`abox logs`) schreiben egress-proxy und alle git-broker jede Zeile in eine
Tagesdatei unter `$ABOX_STATE/logs/` (`abox denied --box <box>` wertet sie aus):

```text
logs/egress-proxy-YYYY-MM-DD.log
logs/git-broker-<name>-YYYY-MM-DD.log
```

Jede Zeile beginnt mit Datum und Uhrzeit in der lokalen Zeitzone des Hosts. Bei mitmproxy-Zeilen folgt eine
Spalte `conn=<Port>` (Client-Port, auf 5 Stellen aufgefüllt; leer bei Zeilen ohne Verbindung), danach die
Meldung ohne mitmproxys eigenen `[Zeit][IP:Port]`-Präfix:

```text
2026-11-22T16:56:57 conn=57542 dec=allow  clt=home.claude CONNECT api.anthropic.com:443 rule=anthropic-api tls=inspect
2026-11-22T16:56:57 conn=57542 dec=allow  clt=home.claude POST https://api.anthropic.com/v1/messages?beta rule=anthropic-api stat=200 dur=6.697s b=3821
2026-11-22T16:56:58 conn=4000  dec=deny   clt=home.shell CONNECT www.srf.ch:443 rule=<default>
```

Der Port fasst alle Zeilen einer Verbindung zusammen (`grep 'conn=57542 '`); die IP ist immer das Gateway des
Container-Netzes und entfällt deshalb. Er wird nach dem Ende einer Verbindung wiederverwendet, eindeutig ist er
also nur zusammen mit der Zeit. `client connect`/`client disconnect` stehen nur auf der Konsole. Die Dateien
enthalten keine ANSI-Farbcodes; farbig ist `just logs`, im Editor z. B. über eine Log-Highlighter-Erweiterung.
Die Zeitzone übernimmt das Justfile als POSIX-Regel aus `/etc/localtime`
(inkl. Sommerzeit) und gibt sie den Containern als `TZ`. Sie gilt auch für die Uhrzeit, die mitmproxy auf der Konsole
schreibt. Überschreiben mit `ABOX_TZ` in der Umgebung. Compose direkt (ohne Justfile) braucht `ABOX_HOME` und `ABOX_STATE` in der Umgebung und `--env-file`; die Zeitzone ist dann UTC. Dateien älter als `LOG_KEEP_DAYS` (`egress.env`, Default 30, `0` = alle behalten) werden beim
Tageswechsel gelöscht. Das erledigt [proxy/logtee.py](proxy/logtee.py), das die Ausgabe der Container über
eine Named Pipe liest. mitmdump bzw. sshd bleiben PID 1. Ist das Log-Verzeichnis nicht beschreibbar, läuft das Logging
mit einer Warnung nur auf der Konsole weiter. Nach Änderungen an `logtee.py` braucht der Broker
`just git-broker-build && just recreate`.

## Entwicklung (egress/Justfile)

Allgemeines (Schichten, Vertrag mit der CLI, Worktree, Container-Mounts): [../docs/development.md](../docs/development.md).
Die Rezepte gelten im Ordner `egress/` (`cd egress && just`; vom Root aus `just --justfile egress/Justfile <rezept>`).
Sie lesen `ABOX_HOME` und `ABOX_STATE` aus der Umgebung (Defaults wie die CLI).

```sh
just init                                         # egress.env und Git-Policies in ABOX_HOME aus den Vorlagen (bestehende bleiben)
just ca                                           # Root-CA + Intermediate-CA in $ABOX_STATE/secrets/egress/pki/
just add-client vm-agent-01 --group agents        # gibt den Token EINMALIG aus
just check                                        # Policy + Clients validieren
just eval … | git-eval …                          # Requests bzw. Git-Zugriffe gegen die Policies prüfen
just start | stop | down | recreate | recreate-proxy
just ensure-running                               # Bei Bedarf starten und Erreichbarkeit prüfen
just curl vm-agent-01 <token> https://example.com # Testrequest
just logs                                         # Audit-Log (-a: alle Zeilen)
just status [-v] | versions | update [--latest]
just lab | lab-cred | lab-logs | lab-stop         # MCP-Lab
just test                                         # Unit-Tests der Engine + End-to-End (echter mitmdump, lokaler HTTPS-Upstream, curl)
```

`policyctl` läuft über `just` im mitmproxy-Image, lokal ist also kein Python nötig. Änderungen an `proxy/*.py`
brauchen `just recreate`, am Broker `just git-broker-build && just recreate`.
