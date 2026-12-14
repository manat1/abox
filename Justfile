# abox: VMs for coding agents ("boxes", box/) whose egress goes through the egress proxy (egress/).
#
# Box users and administrators use the abox CLI (scripts/abox, linked by `just install`): abox <command> --box <box>.
# Developers of abox use the Justfiles in egress/ and box/ (cd egress && just, cd box && BOX=<box> just).
#
# Locations: this repository (code, tool rules, defaults), ABOX_HOME (own configuration), ABOX_STATE (secrets,
# runtime data); see box/abox_paths.py.

export ABOX_HOME := env("ABOX_HOME", home_directory() / ".config" / "abox")
export ABOX_STATE := env("ABOX_STATE", home_directory() / ".local" / "state" / "abox")
venv := justfile_directory() / "egress" / ".venv"

[private]
default:
    @just --justfile "{{justfile()}}" --list

# Install the abox CLI: symlink ~/.local/bin/abox -> scripts/abox (updates of this checkout apply directly)
install:
    #!/usr/bin/env bash
    set -euo pipefail
    bin="$HOME/.local/bin/abox" src="{{justfile_directory()}}/scripts/abox"
    mkdir -p "$(dirname "$bin")"
    if [[ -e $bin && ! -L $bin ]]; then
      echo "replacing the copy $bin by a symlink"
    fi
    ln -sfn "$src" "$bin"
    echo "installed: $bin -> $src"

# Run all tests (egress proxy, git broker, policies, credentials, skills, CLI interface)
test *args:
    @just --justfile "{{justfile_directory()}}/egress/Justfile" test {{args}}
    @"{{venv}}/bin/pytest" -q "{{justfile_directory()}}/box/tests" "{{justfile_directory()}}/tests"

# Copy configuration and secrets of an old checkout (boxes/, secrets/, policy/clients.yaml, …) to ABOX_HOME/ABOX_STATE
[positional-arguments]
migrate from=justfile_directory():
    #!/usr/bin/env bash
    set -euo pipefail
    old=$(cd "$1" && pwd -P) new=$(cd "{{justfile_directory()}}" && pwd -P)
    H=$ABOX_HOME S=$ABOX_STATE
    echo "from:   $old (layout before ABOX_HOME)"
    echo "config: $H"
    echo "state:  $S"
    echo
    # Copies a file or directory tree; never overwrites (an existing target is kept), the source stays.
    copy() {
      [[ -e $1 ]] || return 0
      if [[ -e $2 ]]; then echo "kept:   $2 (exists)"; return 0; fi
      mkdir -p "$(dirname "$2")"
      cp -Rp "$1" "$2"
      echo "copied: ${1#"$old"/} -> $2"
    }
    shopt -s nullglob
    mkdir -p "$H"
    (umask 077 && mkdir -p "$S")
    echo "== configuration"
    for d in "$old"/boxes/*/; do copy "${d%/}" "$H/boxes/$(basename "$d")"; done
    for f in "$old"/policy/git-policy-*.yaml; do copy "$f" "$H/git/$(basename "$f")"; done
    for f in "$old"/egress/ca/*.pem "$old"/egress/ca/*.crt; do copy "$f" "$H/ca/$(basename "$f")"; done
    copy "$old/egress/.env" "$H/egress.env"
    # Own instructions, MCP servers and skills: everything that is not (identically) a default of this checkout.
    for kind in instructions mcp skills; do
      for f in "$old/$kind"/*; do
        n=$(basename "$f")
        [[ $n == README.md ]] && continue
        [[ -e "$new/$kind/$n" ]] && diff -rq "$f" "$new/$kind/$n" >/dev/null && continue
        copy "$f" "$H/$kind/$n"
      done
    done
    echo "== secrets and runtime data"
    (
      umask 077
      for d in "$old"/secrets/egress/* "$old"/secrets/boxes/*; do copy "$d" "$S/secrets/${d#"$old"/secrets/}"; done
      copy "$old/policy/clients.yaml" "$S/clients/clients.yaml"
      for f in "$old"/egress/proxy-credentials/*; do
        [[ $(basename "$f") == README.md ]] || copy "$f" "$S/credentials/$(basename "$f")"
      done
      for f in "$old"/logs/*.log; do [[ -e "$S/logs/$(basename "$f")" ]] || copy "$f" "$S/logs/$(basename "$f")"; done
    )
    # VS Code SSH configs name their login key with an absolute path.
    for f in "$S"/secrets/boxes/*/ssh_config; do
      if grep -qF "$old/secrets/" "$f"; then
        sed -i.bak "s|$old/secrets/|$S/secrets/|g" "$f" && rm -f "$f.bak"
        echo "fixed:  $f (key path)"
      fi
    done
    echo
    echo "== not copied: own rules in $old/policy/ (policy.yaml and files that are not part of abox)"
    for f in "$old"/policy/*.yaml; do
      n=$(basename "$f")
      [[ $n == clients.yaml || $n == git-policy-*.yaml ]] && continue
      if [[ ! -e "$new/policy/$n" ]]; then
        echo "  $n: not part of abox; own rules go to $H/policy/$n (add groups/clients, they are not scoped)"
      elif ! diff -q "$f" "$new/policy/$n" >/dev/null; then
        echo "  $n: differs from abox; move own rules to $H/policy/<name>.yaml"
      fi
    done
    echo
    echo "next:"
    echo "  1. just install                      (abox -> this checkout, symlink)"
    echo "  2. abox proxy update                 (rebuild the broker image, recreate the containers with the new mounts)"
    if grep -qF "Include $old/secrets/" "$HOME/.ssh/config" 2>/dev/null; then
      echo "  3. ~/.ssh/config: Include lines still name $old/secrets/:"
      echo "     sed -i.bak 's|Include $old/secrets/|Include $S/secrets/|' ~/.ssh/config"
    fi
    echo "  4. abox check --box <box> for every box; then remove the old copies:"
    echo "     rm -rf $old/secrets $old/logs $old/egress/proxy-credentials $old/policy/clients.yaml $old/egress/.env"
