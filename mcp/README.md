# abox: MCP-Server (mcp/)

Remote-MCP-Server (Streamable HTTP) für die Agents in den Boxen. Jede Box wählt ihre Server
(`MCP_SERVERS` in `$ABOX_HOME/boxes/<box>/box.env`). `abox up` und `abox update` schreiben daraus die MCP-Konfiguration
des Box-Agents, root-eigen und **ohne Secrets**. Was der Agent damit tun darf, entscheidet allein der
egress-proxy:

| Was | Wo | Befehl |
| --- | --- | --- |
| Server (URL, Beschreibung) | `$ABOX_HOME/mcp/<name>.yaml` (eigene), `mcp/` im Repository (Defaults) | `abox mcp` |
| Auswahl pro Box | `MCP_SERVERS="name ..."` in `$ABOX_HOME/boxes/<box>/box.env` | `abox up --box <box>` |
| Erlaubte Requests und Tools | `$ABOX_HOME/boxes/<box>/policy.yaml` (von Hand, pro Box) | `abox policy --box <box>` |
| Token des Servers | Proxy (`$ABOX_STATE/credentials/`), nie in der Box | `abox cred add --box <box>` |

Das Repository liefert derzeit keine Server mit; Server einer Firma oder eines Teams gehören nach
`$ABOX_HOME/mcp/`. Ein eigener Server ersetzt einen gleichnamigen Default.

## Server-Datei

Flach `key: value` (eine YAML-Teilmenge ohne Verschachtelung, damit sie ohne YAML-Bibliothek lesbar ist):

```yaml
# $ABOX_HOME/mcp/outline-wiki.yaml
url: https://wiki.example.com/mcp                       # Pflicht: Streamable HTTP, nur https, ohne Query
description: Outline wiki of the team - search and read documents  # optional, eine Zeile, für den Agent
exposure: direct                                         # optional, nur pi: codemode (Default) | deferred | direct | hidden
```

`exposure` bestimmt bei pi, wie die Tools zum Modell kommen. Mit `codemode` (Default von pi) muss das Modell ein
Skript schreiben, das die Tools sucht und aufruft; lokale Modelle (z. B. über oMLX) scheitern daran oft.
`direct` deklariert die Tools wie eingebaute Tools, geeignet für Server mit wenigen Tools. copilot und claude
ignorieren den Schlüssel.

Der Dateiname ist der Server-Name (`a-z`, `0-9`, `-`), unter dem der Agent die Tools sieht, z. B.
`mcp__outline-wiki__search_documents`. Header, Tokens oder OAuth-Einstellungen gibt es bewusst nicht.

## Einen Server in eine Box bringen

```sh
# 1. Server definieren: $ABOX_HOME/mcp/<name>.yaml (siehe oben)
# 2. Auswählen: in $ABOX_HOME/boxes/<box>/box.env
MCP_SERVERS="outline-wiki"
# 3. Regel für den Box-Agent: abox policy --box <box> (Vorlage unten)
# 4. Token: abox cred add --box <box>, API-Key kopieren, Enter, Host eingeben
# 5. Installieren und prüfen
abox up --box <box>
abox mcp --box <box>
```

`abox mcp --box <box>` zeigt pro Server, ob die Box-Policy dem Agent `initialize` erlaubt und ob der Proxy einen
Token für ihn hat. `abox check --box <box>` prüft dasselbe und meldet einen Fehler, wenn etwas fehlt.

### Policy-Vorlage

Zuerst im MCP-Lab erkunden (`cd egress && just lab`, siehe
[../egress/README.md](../egress/README.md#mcp-lab-mcp-inspector)): Welche Methoden und Tools braucht es?
`just lab-logs` zeigt sie als `mcp=<Methode>[:<Tool>]`. Dann in `$ABOX_HOME/boxes/<box>/policy.yaml`:

```yaml
  # MCP protocol: handshake, lists, notifications, ping (no tool calls).
  - name: <box>-outline-mcp-protocol
    clients: [<box>.<agent>]
    match:
      hosts: [wiki.example.com]
      schemes: [https]
      paths: [/mcp]
      methods: [POST]
      json:
        method: [initialize, notifications/initialized, notifications/cancelled, ping,
                 tools/list, resources/list, resources/templates/list, prompts/list]
    action: allow
  # Only these tools.
  - name: <box>-outline-mcp-tools
    clients: [<box>.<agent>]
    match:
      hosts: [wiki.example.com]
      schemes: [https]
      paths: [/mcp]
      methods: [POST]
      json:
        method: tools/call
        params.name: [search_documents, read_document]
    action: allow
  # Stream for server messages (Streamable HTTP).
  - name: <box>-outline-mcp-stream
    clients: [<box>.<agent>]
    match:
      hosts: [wiki.example.com]
      schemes: [https]
      paths: [/mcp]
      methods: [GET]
    action: allow
```

Prüfen ohne Agent: `cd egress && just eval --client <box>.<agent> POST https://wiki.example.com/mcp
--json '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search_documents"}}'`. Ein nicht
freigegebenes Tool beantwortet der Proxy mit 403; der Agent sieht einen Fehler beim Aufruf. Abgelehnte
Aufrufe stehen in `abox denied --box <box>` und in `abox logs --box <box>` (mit `mcp=tools/call:<tool>`).

### Token

Ein Credential-Profil gilt pro Host. Nutzt nur die Box den Server: `abox cred add --box <box>`. Nutzen ihn auch das
MCP-Lab oder eine andere Box mit demselben Key: `cd egress && just credentials` und alle Clients freigeben
(z. B. `mcp-lab.inspector,mybox.pi`).

## Was in der Box landet

| Agent | Datei | Format |
| --- | --- | --- |
| pi | `~/.pi/agent/mcp.json` → `/opt/abox/mcp/mcp.json` | `{"mcpServers": {"<name>": {"url": …, "description": …}}}` |
| copilot | `~/.copilot/mcp-config.json` → `/opt/abox/mcp/mcp.json` | `{"type": "http", "url": …, "tools": ["*"]}` |
| claude | `/etc/claude-code/managed-mcp.json` → `/opt/abox/mcp/mcp.json` | `{"type": "http", "url": …}`; Managed-Konfiguration: Claude Code nutzt nur diese Server, auch in VS Code |

- Keine Header: Der Proxy setzt den Token ein, der Server antwortet deshalb nie mit 401, und kein Agent
  startet einen OAuth-Flow.
- Root-eigen und für den Agent nur lesbar. Einstellungen, die ein Agent in diese Datei schreiben möchte (bei pi
  z. B. die Exposure aus `/mcp`), lassen sich nicht speichern. Eine eigene Datei des Agents an dieser Stelle
  ersetzt abox nicht (`agentctl mcp list` meldet sie); ihre Server gehören hierher.
- Durchgesetzt wird im Proxy: Ein Server, den sich ein Agent selbst einträgt, scheitert an der Policy.

```sh
abox mcp                     # alle Server (eigene und Defaults)
abox mcp --box <box>         # gewählt (*), in der VM installiert, Policy und Token pro Server
abox mcp --box <box> --show  # die Konfiguration, die der Agent bekommt
```

## Grenzen

- Nur Remote-Server über Streamable HTTP. Lokale stdio-Server kann ein Agent selbst starten; ihr Netzverkehr
  läuft wie jeder andere über den Proxy.
- MCP in den VS-Code-Erweiterungen (eigene `mcp.json` von VS Code) wird nicht verwaltet, ausser bei Claude Code
  über die Managed-Datei.
- Antworten der Server werden nicht inspiziert (Tool-Resultate, Prompt-Injection).
