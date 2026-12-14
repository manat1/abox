#!/usr/bin/env python3
"""Skills of abox (skills/<name>/SKILL.md): list, validate, pack for a box, report project skills.

Skills come from $ABOX_HOME/skills/ (own) and skills/ in the repository (defaults); an own skill replaces a
default of the same name (abox_paths.search_path).

Host side only, Python standard library only (no PyYAML on the host). Used by box/Justfile and scripts/abox:

  skills.py list [--agent A] [--selected NAME ...]   available skills (* = selected)
  skills.py check <agent> [NAME ...]                 selected skills exist and fit the box agent
  skills.py lint                                     validate all skills (just test)
  skills.py pack <out.tar> [NAME ...]                deterministic tar of the skills, prints its sha256
  skills.py hash [NAME ...]                          sha256 of that tar ("" if no skill is selected)
  skills.py project <workspace> <agent> [NAME ...]   project skill dirs in the workspace (report only)

A skill follows the Agent Skills format: a directory with SKILL.md that starts with YAML frontmatter
(name = directory name, description). The frontmatter is read with a small YAML subset parser: top-level
`key: value` (plain or quoted, continuation lines), block scalars (| and >) and one nested block mapping
(metadata:). Optional restriction to agents:

  metadata:
    abox-agents: claude pi

The tar is identical for identical content (sorted, mtime 0, owner root, modes 644/755), so its sha256
tells whether a box has the selected skills (agentctl skills hash in the VM).
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import sys
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

import abox_paths  # noqa: E402

BOX_DIR = Path(__file__).resolve().parent
# Lookup order: own ($ABOX_HOME/skills), then the defaults of the repository; ABOX_SKILLS_DIR replaces both.
SKILLS_DIRS = abox_paths.search_path("skills", "ABOX_SKILLS_DIR")
AGENTS_CONF = BOX_DIR / "guest" / "agents.conf"

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
MAX_NAME = 64
MAX_DESCRIPTION = 1024
# Per skill and for the whole tar (agentctl skills sync enforces the same total limit).
MAX_BYTES = 10 * 1024 * 1024
# Files that never belong to a skill (editor and OS leftovers); skipped when packing.
JUNK_RE = re.compile(r"^(\.DS_Store|\.AppleDouble|__pycache__|.*\.pyc|.*~|\..*\.sw[a-p]|\.#.*)$")
# Project skill directories each agent loads from the workspace (in addition to its personal ones).
# .claude/skills is always reported: other agents (e.g. Copilot) read it too.
PROJECT_SKILL_DIRS = {
    "claude": [".claude/skills"],
    "copilot": [".github/skills", ".agents/skills", ".claude/skills"],
    "pi": [".pi/skills", ".agents/skills"],
}
PRUNE_DIRS = {".git", "node_modules", ".venv", "venv", "vendor", "target", "dist", "build", "__pycache__"}
PROJECT_SCAN_DEPTH = 5


class SkillError(Exception):
    pass


@dataclass
class Skill:
    name: str
    path: Path
    description: str
    agents: list[str] = field(default_factory=list)  # empty = all agents

    def fits(self, agent: str) -> bool:
        return not self.agents or agent in self.agents


# ------------------------------------------------------------------------------------------- frontmatter


def _scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        inner = value[1:-1]
        if value[0] == "'":
            return inner.replace("''", "'")
        escapes = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "/": "/"}
        return re.sub(r"\\(.)", lambda m: escapes.get(m.group(1), m.group(0)), inner)
    return re.sub(r"\s+#.*$", "", value)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def parse_frontmatter(text: str) -> dict[str, object]:
    """Parses the YAML frontmatter of a SKILL.md (subset, see module docstring)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise SkillError("SKILL.md must start with '---' (YAML frontmatter)")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise SkillError("frontmatter is not closed with '---'") from None
    body = lines[1:end]
    result: dict[str, object] = {}
    i = 0
    while i < len(body):
        line = body[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        if "\t" in line[: _indent(line) + 1]:
            raise SkillError(f"frontmatter line {i + 2}: tabs are not allowed for indentation")
        if _indent(line):
            raise SkillError(f"frontmatter line {i + 2}: unexpected indentation")
        m = re.match(r"^([A-Za-z0-9_-]+):(?:\s+(.*))?$", line.rstrip())
        if not m:
            raise SkillError(f"frontmatter line {i + 2}: expected 'key: value'")
        key, value = m.group(1), (m.group(2) or "").strip()
        i += 1
        # Indented lines that belong to this key.
        block: list[str] = []
        while i < len(body) and (not body[i].strip() or _indent(body[i]) > 0):
            block.append(body[i])
            i += 1
        while block and not block[-1].strip():
            block.pop()
        if re.fullmatch(r"[|>][+-]?", value):
            width = min((_indent(b) for b in block if b.strip()), default=0)
            texts = [b[width:] for b in block]
            if value[0] == "|":
                result[key] = "\n".join(texts)
            else:
                paragraphs = "\n".join(texts).split("\n\n")
                result[key] = "\n".join(" ".join(p.split()) for p in paragraphs)
        elif value:
            if value[0] in "[{" and key == "metadata":
                raise SkillError("metadata must be a block mapping (one 'key: value' per indented line)")
            result[key] = " ".join([_scalar(value)] + [b.strip() for b in block if b.strip()])
        elif block and all(re.match(r"^\s+[A-Za-z0-9_.-]+:(\s|$)", b) for b in block if b.strip()):
            width = min(_indent(b) for b in block if b.strip())
            if any(_indent(b) != width for b in block if b.strip()):
                raise SkillError(f"{key}: only one nesting level is supported")
            mapping: dict[str, str] = {}
            for b in block:
                if b.strip():
                    k, _, v = b.strip().partition(":")
                    mapping[k] = _scalar(v)
            result[key] = mapping
        else:
            # Lists and other structures: kept raw, abox does not interpret them.
            result[key] = "\n".join(block)
    return result


# ------------------------------------------------------------------------------------------- skills


def known_agents() -> list[str]:
    names = []
    for line in AGENTS_CONF.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            name = line.split("=", 1)[0].strip()
            if name != "shell":
                names.append(name)
    return names


def _files(path: Path) -> list[Path]:
    """Files and directories of a skill (sorted, junk skipped); rejects links and special files."""
    out = []
    for root, dirs, files in os.walk(path, followlinks=False):
        rootp = Path(root)
        for d in list(dirs):
            if JUNK_RE.match(d):
                dirs.remove(d)
            elif (rootp / d).is_symlink():
                raise SkillError(f"{(rootp / d).relative_to(path)}: symbolic links are not allowed")
        dirs.sort()
        out.extend(rootp / d for d in dirs)
        for f in sorted(files):
            p = rootp / f
            if JUNK_RE.match(f):
                continue
            if p.is_symlink() or not p.is_file():
                raise SkillError(f"{p.relative_to(path)}: only regular files are allowed (no links)")
            out.append(p)
    return sorted(out, key=lambda p: p.relative_to(path).as_posix())


def load_skill(path: Path, agents: list[str] | None = None) -> Skill:
    name = path.name
    if not NAME_RE.match(name) or len(name) > MAX_NAME:
        raise SkillError(f"directory name must be lowercase a-z, 0-9 and single hyphens, max {MAX_NAME}")
    skill_md = path / "SKILL.md"
    if skill_md.is_symlink() or not skill_md.is_file():
        raise SkillError("SKILL.md missing")
    meta = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
    if meta.get("name") != name:
        raise SkillError(f"frontmatter name must be the directory name '{name}' (got {meta.get('name')!r})")
    description = meta.get("description")
    if not isinstance(description, str) or not description.strip():
        raise SkillError("frontmatter description missing")
    if len(description) > MAX_DESCRIPTION:
        raise SkillError(f"description longer than {MAX_DESCRIPTION} characters")
    restrict: list[str] = []
    metadata = meta.get("metadata", {})
    if metadata and not isinstance(metadata, dict):
        raise SkillError("metadata must be a block mapping")
    if isinstance(metadata, dict) and "abox-agents" in metadata:
        restrict = metadata["abox-agents"].split()
        known = agents if agents is not None else known_agents()
        unknown = [a for a in restrict if a not in known]
        if not restrict or unknown:
            raise SkillError(f"metadata.abox-agents must list agents of {' '.join(known)} (got {metadata['abox-agents']!r})")
    size = sum(p.stat().st_size for p in _files(path) if p.is_file())
    if size > MAX_BYTES:
        raise SkillError(f"larger than {MAX_BYTES // (1024 * 1024)} MiB")
    return Skill(name, path, " ".join(description.split()), restrict)


def skill_dirs(dirs: Path | list[Path] = SKILLS_DIRS) -> list[Path]:
    """Skill directories: every directory in skills/ except hidden ones and those starting with '_', by name.
    With several skills directories the first one that has a name wins."""
    found: dict[str, Path] = {}
    for skills_dir in abox_paths.as_dirs(dirs):
        if skills_dir.is_dir():
            for p in skills_dir.iterdir():
                if p.is_dir() and not p.name.startswith((".", "_")):
                    found.setdefault(p.name, p)
    return [found[n] for n in sorted(found)]


def load_all(skills_dir: Path | list[Path] = SKILLS_DIRS) -> tuple[dict[str, Skill], list[str]]:
    skills, errors = {}, []
    agents = known_agents()
    for path in skill_dirs(skills_dir):
        try:
            skills[path.name] = load_skill(path, agents)
        except SkillError as e:
            errors.append(f"{path}: {e}")
    return skills, errors


def select(names: list[str], agent: str | None, skills_dir: Path | list[Path] = SKILLS_DIRS) -> list[Skill]:
    """The selected skills (SKILLS of a box); raises SkillError with all problems."""
    problems = []
    if len(set(names)) != len(names):
        problems.append("listed twice: " + " ".join(sorted({n for n in names if names.count(n) > 1})))
    agents = known_agents()
    chosen = []
    available_dirs = {p.name: p for p in skill_dirs(skills_dir)}
    for name in dict.fromkeys(names):
        path = available_dirs.get(name)
        if not NAME_RE.match(name) or path is None:
            available = " ".join(available_dirs) or "(none)"
            problems.append(f"unknown skill '{name}' (available: {available})")
            continue
        try:
            skill = load_skill(path, agents)
        except SkillError as e:
            problems.append(f"{path}: {e}")
            continue
        if agent and not skill.fits(agent):
            problems.append(f"skill '{name}' is only for {' '.join(skill.agents)}, not {agent}")
        chosen.append(skill)
    if problems:
        raise SkillError("; ".join(problems))
    return chosen


def pack(skills: list[Skill]) -> bytes:
    """Deterministic tar of the skills: <name>/... entries, sorted, mtime 0, root-owned, modes 644/755."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for skill in sorted(skills, key=lambda s: s.name):
            entries = [skill.path] + _files(skill.path)
            for p in entries:
                rel = p.relative_to(skill.path).as_posix()
                info = tarfile.TarInfo(skill.name if rel == "." else f"{skill.name}/{rel}")
                info.mtime = 0
                info.uid = info.gid = 0
                info.uname = info.gname = "root"
                if p.is_dir():
                    info.type, info.mode = tarfile.DIRTYPE, 0o755
                    tar.addfile(info)
                else:
                    info.mode = 0o755 if p.stat().st_mode & 0o111 else 0o644
                    info.size = p.stat().st_size
                    with p.open("rb") as f:
                        tar.addfile(info, f)
    data = buf.getvalue()
    if len(data) > MAX_BYTES:
        raise SkillError(f"selected skills are larger than {MAX_BYTES // (1024 * 1024)} MiB")
    return data


def digest(skills: list[Skill]) -> str:
    return hashlib.sha256(pack(skills)).hexdigest() if skills else ""


def project_skills(workspace: Path, agent: str) -> list[tuple[Path, list[str]]]:
    """Project skill directories in the workspace that the agent loads (and always .claude/skills)."""
    wanted = list(dict.fromkeys(PROJECT_SKILL_DIRS.get(agent, []) + [".claude/skills"]))
    found = []
    if not workspace.is_dir():
        return found
    base_depth = len(workspace.parts)
    for root, dirs, _ in os.walk(workspace):
        rootp = Path(root)
        for rel in wanted:
            cand = rootp / rel
            if cand.is_dir():
                names = sorted(p.name for p in cand.iterdir() if (p / "SKILL.md").is_file() or p.suffix == ".md")
                found.append((cand, names))
        if len(rootp.parts) - base_depth >= PROJECT_SCAN_DEPTH:
            dirs[:] = []
        else:
            # .claude, .github, .agents, .pi are checked directly above; do not walk into them.
            dirs[:] = sorted(d for d in dirs if d not in PRUNE_DIRS and d not in {".claude", ".github", ".agents", ".pi"})
    return found


# ------------------------------------------------------------------------------------------- commands


def _shorten(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def cmd_list(args: list[str]) -> int:
    agent, selected = None, []
    while args:
        if args[0] == "--agent" and len(args) > 1:
            agent, args = args[1], args[2:]
        elif args[0] == "--selected":
            selected, args = args[1:], []
        else:
            return usage()
    skills, errors = load_all()
    shown = [s for s in skills.values() if agent is None or s.fits(agent)]
    if not shown and not errors:
        print(f"no skills in {' or '.join(str(d) for d in SKILLS_DIRS)}" + (f" for {agent}" if agent else ""))
    if shown:
        width = max(len(s.name) for s in shown)
        print(f"  {'SKILL':<{width}}  {'FROM':<4}  {'AGENTS':<20} DESCRIPTION")
        for s in shown:
            mark = "*" if s.name in selected else " "
            agents = " ".join(s.agents) or "all"
            print(f"{mark} {s.name:<{width}}  {abox_paths.origin(s.path):<4}  {agents:<20} {_shorten(s.description, 80)}")
    for name in selected:
        if name not in skills:
            print(f"! {name}: not available", file=sys.stderr)
    for e in errors:
        print(f"! {e}", file=sys.stderr)
    return 1 if errors else 0


def cmd_check(args: list[str]) -> int:
    if not args:
        return usage()
    try:
        select(args[1:], args[0])
    except SkillError as e:
        print(f"SKILLS: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_lint(args: list[str]) -> int:
    if args:
        return usage()
    skills, errors = load_all()
    for e in errors:
        print(e, file=sys.stderr)
    if not errors:
        print(f"{len(skills)} skills ok")
    return 1 if errors else 0


def cmd_pack(args: list[str]) -> int:
    if not args:
        return usage()
    try:
        chosen = select(args[1:], None)
        data = pack(chosen)
    except SkillError as e:
        print(f"SKILLS: {e}", file=sys.stderr)
        return 1
    Path(args[0]).write_bytes(data)
    print(hashlib.sha256(data).hexdigest() if chosen else "")
    return 0


def cmd_hash(args: list[str]) -> int:
    try:
        print(digest(select(args, None)))
    except SkillError as e:
        print(f"SKILLS: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_project(args: list[str]) -> int:
    if len(args) < 2:
        return usage()
    workspace, agent, box_skills = Path(args[0]), args[1], set(args[2:])
    found = project_skills(workspace, agent)
    if not found:
        print(f"no project skills in {workspace}")
        return 0
    print(f"project skills in the workspace ({agent} loads them besides the box skills; not managed by abox):")
    for path, names in found:
        print(f"  /workspace/{path.relative_to(workspace)}: {' '.join(names) or '(empty)'}")
        clash = sorted(box_skills.intersection(names))
        if clash:
            print(f"    same name as a box skill: {' '.join(clash)} (the agent loads only one of them)")
    return 0


COMMANDS = {
    "list": cmd_list,
    "check": cmd_check,
    "lint": cmd_lint,
    "pack": cmd_pack,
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
