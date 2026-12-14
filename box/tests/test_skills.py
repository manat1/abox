"""Tests of box/skills.py (skills/ in the repository) and of the archive check of agentctl skills sync."""

import hashlib
import io
import re
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

BOX = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BOX))

import skills as sk  # noqa: E402

AGENTS = ["copilot", "claude", "pi"]
REPO_SKILLS = BOX.parent / "skills"


def write_skill(root: Path, name: str, frontmatter: str, files: dict[str, str] | None = None) -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\n{frontmatter}---\n\nDo it.\n", encoding="utf-8")
    for rel, content in (files or {}).items():
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8")
    return d


# ------------------------------------------------------------------------------------------- the real skills


def test_repository_skills_are_valid():
    skills, errors = sk.load_all(REPO_SKILLS)
    assert not errors
    assert "abox-environment" in skills


@pytest.mark.parametrize("path", sk.skill_dirs(REPO_SKILLS), ids=lambda p: p.name)
def test_repository_skill_fits_some_agent(path):
    skill = sk.load_skill(path)
    assert any(skill.fits(a) for a in sk.known_agents())


def test_project_dirs_cover_all_agents():
    assert set(sk.PROJECT_SKILL_DIRS) == set(sk.known_agents())


def test_agentctl_knows_the_skill_dir_of_every_agent():
    agentctl = (BOX / "guest" / "agentctl").read_text(encoding="utf-8")
    block = re.search(r"declare -A SKILL_DIR=\((.*?)\)", agentctl, re.S).group(1)
    assert set(re.findall(r"\[([a-z]+)\]=", block)) == set(sk.known_agents())


# ------------------------------------------------------------------------------------------- frontmatter


def test_frontmatter_plain_quoted_and_continuation():
    meta = sk.parse_frontmatter(
        "---\nname: a-b\ndescription: first line\n  second line\nlicense: 'it''s MIT'\n"
        'compatibility: "needs \\"git\\""\n---\nbody\n'
    )
    assert meta == {
        "name": "a-b",
        "description": "first line second line",
        "license": "it's MIT",
        "compatibility": 'needs "git"',
    }


def test_frontmatter_block_scalars():
    meta = sk.parse_frontmatter("---\nname: x\ndescription: >\n  folded\n  text\n\n  next\nnotes: |\n  a\n   b\n---\n")
    assert meta["description"] == "folded text\nnext"
    assert meta["notes"] == "a\n b"


def test_frontmatter_metadata_mapping_and_comments():
    meta = sk.parse_frontmatter("---\n# comment\nname: x  # trailing\nmetadata:\n  abox-agents: claude pi\n  v: '1'\n---\n")
    assert meta["name"] == "x"
    assert meta["metadata"] == {"abox-agents": "claude pi", "v": "1"}


def test_frontmatter_keeps_unicode():
    assert sk.parse_frontmatter('---\ndescription: "Grüsse – ok"\n---\n')["description"] == "Grüsse – ok"


@pytest.mark.parametrize(
    "text,message",
    [
        ("name: x\n", "must start"),
        ("---\nname: x\n", "not closed"),
        ("---\n  name: x\n---\n", "indentation"),
        ("---\nname x\n---\n", "key: value"),
        ("---\nmetadata: {a: b}\n---\n", "block mapping"),
        ("---\nmetadata:\n  a: b\n    c: d\n---\n", "nesting"),
    ],
)
def test_frontmatter_errors(text, message):
    with pytest.raises(sk.SkillError, match=message):
        sk.parse_frontmatter(text)


# ------------------------------------------------------------------------------------------- skill checks


def test_valid_skill_with_agent_restriction(tmp_path):
    write_skill(tmp_path, "only-pi", "name: only-pi\ndescription: d\nmetadata:\n  abox-agents: pi\n")
    skill = sk.load_skill(tmp_path / "only-pi", AGENTS)
    assert skill.agents == ["pi"] and skill.fits("pi") and not skill.fits("claude")


@pytest.mark.parametrize(
    "name,frontmatter,message",
    [
        ("Bad_Name", "name: Bad_Name\ndescription: d\n", "directory name"),
        ("a--b", "name: a--b\ndescription: d\n", "directory name"),
        ("x", "name: y\ndescription: d\n", "directory name 'x'"),
        ("x", "name: x\n", "description missing"),
        ("x", "name: x\ndescription: ''\n", "description missing"),
        ("x", "name: x\ndescription: " + "a" * 1025 + "\n", "longer than"),
        ("x", "name: x\ndescription: d\nmetadata:\n  abox-agents: gemini\n", "abox-agents"),
    ],
)
def test_invalid_skills(tmp_path, name, frontmatter, message):
    write_skill(tmp_path, name, frontmatter)
    with pytest.raises(sk.SkillError, match=message):
        sk.load_skill(tmp_path / name, AGENTS)


def test_symlinks_are_rejected(tmp_path):
    d = write_skill(tmp_path, "x", "name: x\ndescription: d\n")
    (d / "link").symlink_to("/etc/passwd")
    with pytest.raises(sk.SkillError, match="no links"):
        sk.load_skill(d, AGENTS)


def test_select_reports_all_problems(tmp_path):
    write_skill(tmp_path, "a", "name: a\ndescription: d\n")
    write_skill(tmp_path, "c", "name: c\ndescription: d\nmetadata:\n  abox-agents: pi\n")
    with pytest.raises(sk.SkillError) as e:
        sk.select(["a", "a", "b", "c"], "claude", tmp_path)
    assert "listed twice: a" in str(e.value)
    assert "unknown skill 'b'" in str(e.value)
    assert "only for pi, not claude" in str(e.value)
    assert [s.name for s in sk.select(["c", "a"], "pi", tmp_path)] == ["c", "a"]


def test_hidden_and_underscore_dirs_are_no_skills(tmp_path):
    write_skill(tmp_path, "a", "name: a\ndescription: d\n")
    (tmp_path / "_draft").mkdir()
    (tmp_path / ".git").mkdir()
    assert [p.name for p in sk.skill_dirs(tmp_path)] == ["a"]
    with pytest.raises(sk.SkillError, match="unknown skill '_draft'"):
        sk.select(["_draft"], None, tmp_path)


# ------------------------------------------------------------------------------------------- pack


def test_pack_is_deterministic_and_normalized(tmp_path):
    d = write_skill(tmp_path, "b", "name: b\ndescription: d\n", {"scripts/run.sh": "#!/bin/sh\n", ".DS_Store": "x"})
    (d / "scripts" / "run.sh").chmod(0o700)
    (d / "SKILL.md").chmod(0o600)
    write_skill(tmp_path, "a", "name: a\ndescription: d\n")
    chosen = sk.select(["b", "a"], None, tmp_path)
    first = sk.pack(chosen)
    (d / "SKILL.md").touch()
    assert sk.pack(list(reversed(chosen))) == first
    with tarfile.open(fileobj=io.BytesIO(first)) as tar:
        members = {m.name: m for m in tar.getmembers()}
    assert list(members) == ["a", "a/SKILL.md", "b", "b/SKILL.md", "b/scripts", "b/scripts/run.sh"]
    assert {m.mtime for m in members.values()} == {0}
    assert {(m.uid, m.gid) for m in members.values()} == {(0, 0)}
    assert members["b/SKILL.md"].mode == 0o644
    assert members["b/scripts/run.sh"].mode == 0o755
    assert members["b"].mode == 0o755


def test_hash_of_empty_selection_is_empty():
    assert sk.digest([]) == ""


def test_pack_cli_prints_the_sha256(tmp_path):
    out = tmp_path / "s.tar"
    res = subprocess.run(
        [sys.executable, str(BOX / "skills.py"), "pack", str(out), "abox-environment"],
        capture_output=True, text=True, check=True,
    )
    assert res.stdout.strip() == hashlib.sha256(out.read_bytes()).hexdigest()


# ------------------------------------------------------------------------------------------- project skills


def test_project_skills_are_found_per_agent(tmp_path):
    write_skill(tmp_path / "app" / ".claude" / "skills", "x", "name: x\ndescription: d\n")
    write_skill(tmp_path / "app" / ".github" / "skills", "y", "name: y\ndescription: d\n")
    write_skill(tmp_path / "lib" / "node_modules" / "p" / ".claude" / "skills", "z", "name: z\ndescription: d\n")
    claude = {p.relative_to(tmp_path).as_posix(): n for p, n in sk.project_skills(tmp_path, "claude")}
    copilot = {p.relative_to(tmp_path).as_posix(): n for p, n in sk.project_skills(tmp_path, "copilot")}
    pi = {p.relative_to(tmp_path).as_posix(): n for p, n in sk.project_skills(tmp_path, "pi")}
    assert claude == {"app/.claude/skills": ["x"]}
    assert copilot == {"app/.github/skills": ["y"], "app/.claude/skills": ["x"]}
    # .claude/skills is always reported, even for agents that do not load it.
    assert pi == {"app/.claude/skills": ["x"]}


def test_project_cli_reports_name_clashes(tmp_path):
    write_skill(tmp_path / ".claude" / "skills", "abox-environment", "name: abox-environment\ndescription: d\n")
    res = subprocess.run(
        [sys.executable, str(BOX / "skills.py"), "project", str(tmp_path), "claude", "abox-environment"],
        capture_output=True, text=True, check=True,
    )
    assert "/workspace/.claude/skills: abox-environment" in res.stdout
    assert "same name as a box skill: abox-environment" in res.stdout


# ------------------------------------------------------------------------------------------- agentctl archive check


def _extract_script() -> str:
    agentctl = (BOX / "guest" / "agentctl").read_text(encoding="utf-8")
    return re.search(r"extract_skills\(\) \{\n  python3 - \"\$1\" \"\$2\" <<'PY'\n(.*?)\nPY\n", agentctl, re.S).group(1)


def _tar(tmp_path: Path, *members: tarfile.TarInfo, data: bytes = b"x") -> Path:
    path = tmp_path / "in.tar"
    with tarfile.open(path, "w") as tar:
        for m in members:
            if m.isfile():
                m.size = len(data)
                tar.addfile(m, io.BytesIO(data))
            else:
                tar.addfile(m)
    return path


def _info(name: str, kind: bytes = tarfile.REGTYPE, linkname: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, linkname
    return info


def _run_extract(tmp_path: Path, archive: Path) -> subprocess.CompletedProcess:
    dest = tmp_path / "out"
    dest.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, "-c", _extract_script(), str(archive), str(dest)], capture_output=True, text=True
    )


def test_agentctl_accepts_packed_skills(tmp_path):
    archive = tmp_path / "s.tar"
    archive.write_bytes(sk.pack(sk.select(["abox-environment"], None)))
    res = _run_extract(tmp_path, archive)
    assert res.returncode == 0, res.stderr
    assert (tmp_path / "out" / "abox-environment" / "SKILL.md").is_file()


@pytest.mark.parametrize(
    "members,message",
    [
        ([_info("a/SKILL.md"), _info("a/l", tarfile.SYMTYPE, "/etc/passwd")], "invalid entry"),
        ([_info("a/SKILL.md"), _info("a/h", tarfile.LNKTYPE, "a/SKILL.md")], "invalid entry"),
        ([_info("/a/SKILL.md")], "invalid entry"),
        ([_info("a/../../x")], "invalid entry"),
        ([_info("Bad/SKILL.md")], "invalid skill name"),
        ([_info("a/SKILL.md"), _info("b/x.md")], "without SKILL.md: b"),
    ],
)
def test_agentctl_rejects_bad_archives(tmp_path, members, message):
    res = _run_extract(tmp_path, _tar(tmp_path, *members))
    assert res.returncode != 0
    assert message in res.stderr
    assert not any((tmp_path / "out").iterdir())
