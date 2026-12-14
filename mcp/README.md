# abox: MCP servers (mcp/)

Remote MCP servers (Streamable HTTP) for the agents in the boxes. Each box selects its servers
(`MCP_SERVERS` in `$ABOX_HOME/boxes/<box>/box.env`). `abox up` and `abox update` write the MCP configuration of
the box agent from them, owned by root and **without secrets**. What the agent may do with them is decided by
the egress proxy alone:

| What | Where | Command |
| --- | --- | --- |
| server (URL, description) | `$ABOX_HOME/mcp/<name>.yaml` (own), `mcp/` in the repository (defaults) | `abox mcp` |
| selection per box | `MCP_SERVERS="name ..."` in `$ABOX_HOME/boxes/<box>/box.env` | `abox up --box <box>` |
| allowed requests and tools | `$ABOX_HOME/boxes/<box>/policy.yaml` (by hand, per box) | `abox policy --box <box>` |
| token of the server | proxy (`$ABOX_STATE/credentials/`), never in the box | `abox cred add --box <box>` |

The repository currently ships no servers; servers of a company or a team belong in `$ABOX_HOME/mcp/`. An own
server replaces a default of the same name.

## Server file

Flat `key: value` (a YAML subset without nesting, so it can be read without a YAML library):

```yaml
# $ABOX_HOME/mcp/outline-wiki.yaml
url: https://wiki.example.com/mcp                       # required: Streamable HTTP, https only, no query
description: Outline wiki of the team - search and read documents  # optional, one line, for the agent
exposure: direct                                         # optional, pi only: codemode (default) | deferred | direct | hidden
```

`exposure` decides how pi passes the tools to the model. With `codemode` (pi's default), the model must write a
script that finds and calls the tools; local models (e.g. via oMLX) often fail at this. `direct` declares the
tools like built-in tools, suitable for servers with few tools. copilot and claude ignore the key.

The file name is the server name (`a-z`, `0-9`, `-`) under which the agent sees the tools, e.g.
`mcp__outline-wiki__search_documents`. There are deliberately no headers, tokens or OAuth settings.

## Bringing a server into a box

```sh
# 1. Define the server: $ABOX_HOME/mcp/<name>.yaml (see above)
# 2. Select it: in $ABOX_HOME/boxes/<box>/box.env
MCP_SERVERS="outline-wiki"
# 3. Rule for the box agent: abox policy --box <box> (template below)
# 4. Token: abox cred add --box <box>, copy the API key, Enter, enter the host
# 5. Install and check
abox up --box <box>
abox mcp --box <box>
```

`abox mcp --box <box>` shows per server whether the box policy allows `initialize` for the agent and whether the
proxy has a token for it. `abox check --box <box>` checks the same and reports an error if something is missing.

### Policy template

Explore in the MCP lab first (`cd egress && just lab`, see
[../egress/README.md](../egress/README.md#mcp-lab-mcp-inspector)): which methods and tools are needed?
`just lab-logs` shows them as `mcp=<method>[:<tool>]`. Then in `$ABOX_HOME/boxes/<box>/policy.yaml`:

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

Check without an agent: `cd egress && just eval --client <box>.<agent> POST https://wiki.example.com/mcp
--json '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search_documents"}}'`. The proxy answers a
tool that is not allowed with 403; the agent sees an error on the call. Denied calls appear in
`abox denied --box <box>` and in `abox logs --box <box>` (with `mcp=tools/call:<tool>`).

### Token

A credential profile applies per host. If only the box uses the server: `abox cred add --box <box>`. If the MCP
lab or another box also uses it with the same key: `cd egress && just credentials` and allow all clients
(e.g. `mcp-lab.inspector,mybox.pi`).

## What ends up in the box

| Agent | File | Format |
| --- | --- | --- |
| pi | `~/.pi/agent/mcp.json` → `/opt/abox/mcp/mcp.json` | `{"mcpServers": {"<name>": {"url": …, "description": …}}}` |
| copilot | `~/.copilot/mcp-config.json` → `/opt/abox/mcp/mcp.json` | `{"type": "http", "url": …, "tools": ["*"]}` |
| claude | `/etc/claude-code/managed-mcp.json` → `/opt/abox/mcp/mcp.json` | `{"type": "http", "url": …}`; managed configuration: Claude Code uses only these servers, also in VS Code |

- No headers: the proxy injects the token, so the server never answers with 401 and no agent starts an OAuth
  flow.
- Owned by root and read-only for the agent. Settings an agent wants to write into this file (with pi e.g. the
  exposure from `/mcp`) cannot be saved. abox does not replace an own file of the agent at this place
  (`agentctl mcp list` reports it); its servers belong here.
- Enforcement happens in the proxy: a server that an agent adds by itself fails at the policy.

```sh
abox mcp                     # all servers (own and defaults)
abox mcp --box <box>         # selected (*), installed in the VM, policy and token per server
abox mcp --box <box> --show  # the configuration the agent gets
```

## Limits

- Only remote servers over Streamable HTTP. An agent can start local stdio servers itself; their network
  traffic goes through the proxy like any other.
- MCP in the VS Code extensions (VS Code's own `mcp.json`) is not managed, except for Claude Code through the
  managed file.
- Server responses are not inspected (tool results, prompt injection).
