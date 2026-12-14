#!/usr/bin/env python3
"""sshd AuthorizedKeysCommand: maps an offered public key to a client identity.

Called as: authorized-keys <user> <key-type> <base64-key>
Prints one authorized_keys line that forces the git broker for that identity, or nothing.
"""

import sys

sys.path.insert(0, "/usr/local/lib/git-broker")
import policy_engine as pe  # noqa: E402

CLIENTS = "/config/clients/clients.yaml"
BROKER = "/usr/local/lib/git-broker/git-broker.py"


def main() -> int:
    if len(sys.argv) != 4 or sys.argv[1] != "git":
        return 0
    offered = pe.normalize_ssh_key(f"{sys.argv[2]} {sys.argv[3]}")
    if offered is None:
        return 0
    try:
        clients = pe.load_clients(CLIENTS)
    except Exception as e:  # never let a broken file grant access
        print(f"authorized-keys: cannot load clients: {e}", file=sys.stderr)
        return 0
    for client in clients.values():
        if offered in client.ssh_keys and not client.disabled:
            print(f'restrict,command="{BROKER} {client.name}" {offered}')
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
