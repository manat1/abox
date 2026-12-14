#!/usr/bin/env python3
"""Global instructions of abox (instructions/<name>.md): list, validate, render for a box, report project files.

Files come from $ABOX_HOME/instructions/ (own) and instructions/ in the repository (defaults); an own file
replaces a default of the same name (abox_paths.search_path).

Host side only, Python standard library only. Used by box/Justfile and scripts/abox:

  instructions.py list [--selected NAME ...]      available instruction files (* = selected)
  instructions.py check [NAME ...]                selected files exist and are valid
  instructions.py lint                            validate all files (just test)
  instructions.py render <out> [NAME ...]         the box's instructions file, prints its sha256
  instructions.py hash [NAME ...]                 sha256 of that file ("" if nothing is selected)
  instructions.py project <workspace> <agent>     project instruction files in the workspace (report only)

A box selects files with INSTRUCTIONS="base <box extension> ..." in its box.env; they are concatenated in
that order (base first, extensions after it) below a header naming them. The result is the agent's global
instructions file in the VM (agentctl instructions sync): always loaded, so keep it short.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

import abox_paths  # noqa: E402

# Lookup order: own ($ABOX_HOME/instructions), then the defaults of the repository; ABOX_INSTRUCTIONS_DIR replaces both.
INSTRUCTIONS_DIRS = abox_paths.search_path("instructions", "ABOX_INSTRUCTIONS_DIR")

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
# Same limit as agentctl instructions sync (INSTRUCTIONS_MAX_BYTES).
MAX_BYTES = 64 * 1024
# Above this the file costs noticeable context in every request; reported by list, not an error.
LONG_LINES = 80
# Project instruction files each agent loads from the repository / working directory.
PROJECT_FILES = {
    "claude": ["CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"],
    "copilot": [".github/copilot-instructions.md", "AGENTS.md", "CLAUDE.md", "GEMINI.md"],
    "pi": ["AGENTS.override.md", "AGENTS.md", "CLAUDE.md"],
}
PROJECT_DIRS = {"copilot": [".github/instructions", ".claude/rules"], "claude": [".claude/rules"]}
PRUNE_DIRS = {".git", "node_modules", ".venv", "venv", "vendor", "target", "dist", "build", "__pycache__"}
PROJECT_SCAN_DEPTH = 4


class InstructionsError(Exception):
    pass


def files(dirs: Path | list[Path] = INSTRUCTIONS_DIRS) -> list[Path]:
    """Instruction files: lowercase <name>.md (README.md and files starting with '_' are not), by name.
    With several directories the first one that has a name wins."""
    found: dict[str, Path] = {}
    for directory in abox_paths.as_dirs(dirs):
        if directory.is_dir():
            for p in directory.glob("*.md"):
                if NAME_RE.match(p.stem):
                    found.setdefault(p.stem, p)
    return [found[n] for n in sorted(found)]


def load(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise InstructionsError(f"{path.name}: must be a regular file (no link)")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise InstructionsError(f"{path.name}: not UTF-8") from None
    if not text.strip():
        raise InstructionsError(f"{path.name}: empty")
    if "\0" in text:
        raise InstructionsError(f"{path.name}: contains NUL bytes")
    return text


def select(names: list[str], dirs: Path | list[Path] = INSTRUCTIONS_DIRS) -> list[tuple[str, str]]:
    """The selected files as (name, text), in the given order; raises with all problems."""
    problems = []
    if len(set(names)) != len(names):
        problems.append("listed twice: " + " ".join(sorted({n for n in names if names.count(n) > 1})))
    chosen = []
    available_files = {p.stem: p for p in files(dirs)}
    for name in dict.fromkeys(names):
        path = available_files.get(name)
        if not NAME_RE.match(name) or path is None:
            available = " ".join(available_files) or "(none)"
            problems.append(f"unknown instructions '{name}' (available: {available})")
            continue
        try:
            chosen.append((name, load(path)))
        except InstructionsError as e:
            problems.append(str(e))
    if problems:
        raise InstructionsError("; ".join(problems))
    return chosen


def render(chosen: list[tuple[str, str]]) -> bytes:
    """The instructions file of a box: header + the selected files, each separated by a blank line."""
    if not chosen:
        return b""
    sources = ", ".join(f"instructions/{name}.md" for name, _ in chosen)
    parts = [
        f"<!-- Managed by abox from {sources} (abox repository). "
        "Changes here are overwritten; edit those files and run `abox up --box <box>`. -->"
    ]
    parts += [text.strip("\n") for _, text in chosen]
    data = ("\n\n".join(parts) + "\n").encode("utf-8")
    if len(data) > MAX_BYTES:
        raise InstructionsError(f"selected instructions are larger than {MAX_BYTES // 1024} KiB")
    return data


def digest(chosen: list[tuple[str, str]]) -> str:
    return hashlib.sha256(render(chosen)).hexdigest() if chosen else ""


def project_files(workspace: Path, agent: str) -> list[Path]:
    """Project instruction files in the workspace that the agent loads besides the box instructions."""
    names = PROJECT_FILES.get(agent, [])
    dirs = PROJECT_DIRS.get(agent, [])
    found: list[Path] = []
    if not workspace.is_dir():
        return found
    base_depth = len(workspace.parts)
    for root, subdirs, _ in os.walk(workspace):
        rootp = Path(root)
        found += [rootp / n for n in names if (rootp / n).is_file()]
        found += [rootp / d for d in dirs if (rootp / d).is_dir() and any((rootp / d).rglob("*.md"))]
        if len(rootp.parts) - base_depth >= PROJECT_SCAN_DEPTH:
            subdirs[:] = []
        else:
            subdirs[:] = sorted(d for d in subdirs if d not in PRUNE_DIRS and not d.startswith("."))
    return sorted(dict.fromkeys(found))


# ------------------------------------------------------------------------------------------- commands


def _first_heading(text: str) -> str:
    return next((line.lstrip("# ").strip() for line in text.splitlines() if line.startswith("#")), "")


def cmd_list(args: list[str]) -> int:
    selected: list[str] = []
    if args:
        if args[0] != "--selected":
            return usage()
        selected = args[1:]
    rc = 0
    paths = files()
    if not paths:
        print(f"no instructions in {' or '.join(str(d) for d in INSTRUCTIONS_DIRS)}")
    else:
        width = max(len(p.stem) for p in paths)
        print(f"  {'FILE':<{width}}  {'FROM':<4}  {'LINES':>5}  TITLE")
        for p in paths:
            mark = "*" if p.stem in selected else " "
            try:
                text = load(p)
            except InstructionsError as e:
                print(f"! {e}", file=sys.stderr)
                rc = 1
                continue
            lines = len(text.splitlines())
            note = f"  (long: {lines} lines are loaded with every request)" if lines > LONG_LINES else ""
            print(f"{mark} {p.stem:<{width}}  {abox_paths.origin(p):<4}  {lines:>5}  {_first_heading(text)}{note}")
    if selected:
        print(f"order in the box: {' + '.join(selected)}")
    names = {p.stem for p in paths}
    for name in selected:
        if name not in names:
            print(f"! {name}: not available", file=sys.stderr)
            rc = 1
    return rc


def cmd_check(args: list[str]) -> int:
    try:
        render(select(args))
    except InstructionsError as e:
        print(f"INSTRUCTIONS: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_lint(args: list[str]) -> int:
    if args:
        return usage()
    errors = []
    for p in files():
        try:
            load(p)
        except InstructionsError as e:
            errors.append(f"{p.parent}/{e}")
    for e in errors:
        print(e, file=sys.stderr)
    if not errors:
        print(f"{len(files())} instruction files ok")
    return 1 if errors else 0


def cmd_render(args: list[str]) -> int:
    if not args:
        return usage()
    try:
        chosen = select(args[1:])
        data = render(chosen)
    except InstructionsError as e:
        print(f"INSTRUCTIONS: {e}", file=sys.stderr)
        return 1
    Path(args[0]).write_bytes(data)
    print(hashlib.sha256(data).hexdigest() if chosen else "")
    return 0


def cmd_hash(args: list[str]) -> int:
    try:
        print(digest(select(args)))
    except InstructionsError as e:
        print(f"INSTRUCTIONS: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_project(args: list[str]) -> int:
    if len(args) != 2:
        return usage()
    workspace, agent = Path(args[0]), args[1]
    found = project_files(workspace, agent)
    if not found:
        print(f"no project instruction files in {workspace}")
        return 0
    print(f"project instruction files in the workspace ({agent} loads them besides the box instructions):")
    for p in found:
        print(f"  /workspace/{p.relative_to(workspace)}{'/' if p.is_dir() else ''}")
    return 0


COMMANDS = {
    "list": cmd_list,
    "check": cmd_check,
    "lint": cmd_lint,
    "render": cmd_render,
    "hash": cmd_hash,
    "project": cmd_project,
}


def usage() -> int:
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in COMMANDS:
        return usage()
    return COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
