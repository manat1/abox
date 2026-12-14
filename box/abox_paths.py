"""Locations of abox, the same as in scripts/abox and the Justfiles:

  repository   code, tool policies and defaults (skills/, instructions/, mcp/): this checkout
  ABOX_HOME    own configuration (default ~/.config/abox): boxes/, policy/, git/, skills/, instructions/, mcp/,
               ca/, egress.env. Can be a private git repository; contains no secrets.
  ABOX_STATE   secrets and runtime data (default ~/.local/state/abox): secrets/, clients/, credentials/, logs/.
               Never in git, never mounted into a box.
"""

from __future__ import annotations

import os
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def home() -> Path:
    return Path(os.environ.get("ABOX_HOME") or Path.home() / ".config" / "abox")


def state() -> Path:
    return Path(os.environ.get("ABOX_STATE") or Path.home() / ".local" / "state" / "abox")


def search_path(kind: str, env: str) -> list[Path]:
    """Directories of <kind> (skills, instructions, mcp), in lookup order: own (ABOX_HOME/<kind>) before the
    defaults of the repository, so an own file replaces a default of the same name. The environment variable
    <env> (directories separated by os.pathsep) replaces both, e.g. for tests."""
    value = os.environ.get(env)
    if value:
        return [Path(p) for p in value.split(os.pathsep) if p]
    return [home() / kind, REPO / kind]


def as_dirs(dirs: Path | str | list[Path]) -> list[Path]:
    return [Path(d) for d in dirs] if isinstance(dirs, list) else [Path(dirs)]


def origin(path: Path) -> str:
    """Short label of where a file comes from: 'own' (ABOX_HOME) or 'abox' (repository)."""
    try:
        path.resolve().relative_to(REPO)
        return "abox"
    except ValueError:
        return "own"
