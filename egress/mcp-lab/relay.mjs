// TCP relay of the MCP lab (service mcp-inspector-ui): forwards the published host ports to the MCP Inspector.
//
// The inspector container sits only on the internal network mcp-lab (no internet, only the egress proxy).
// Docker does not publish ports of containers on internal networks, so this relay, on mcp-lab and on the
// normal network egress, carries the browser connections. It only forwards bytes to fixed targets and
// is never used for outgoing traffic.
//
//   RELAY="<listen port>:<host>:<port> ..."   e.g. "6274:mcp-inspector:6274 6275:mcp-inspector:6275"
import net from "node:net";

const specs = (process.env.RELAY ?? "").split(/\s+/).filter(Boolean);
if (specs.length === 0) {
  console.error("relay: RELAY is empty");
  process.exit(1);
}

for (const spec of specs) {
  const m = /^(\d{1,5}):([A-Za-z0-9.-]+):(\d{1,5})$/.exec(spec);
  if (!m) {
    console.error(`relay: invalid entry ${JSON.stringify(spec)} (<listen port>:<host>:<port>)`);
    process.exit(1);
  }
  const [, listen, host, port] = m;
  const server = net.createServer((client) => {
    const upstream = net.connect(Number(port), host);
    const close = () => {
      client.destroy();
      upstream.destroy();
    };
    client.on("error", close).on("close", close);
    upstream.on("error", close).on("close", close);
    client.pipe(upstream);
    upstream.pipe(client);
  });
  server.on("error", (err) => {
    console.error(`relay: ${listen}: ${err.message}`);
    process.exit(1);
  });
  server.listen(Number(listen), "0.0.0.0", () => console.log(`relay: :${listen} -> ${host}:${port}`));
}

for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => process.exit(0));
