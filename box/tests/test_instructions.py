"""Tests of box/instructions.py (instructions/ in the repository) and its counterpart in agentctl."""

import hashlib
import re
import subprocess
import sys
from pathlib import Path

import pytest

BOX = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BOX))

import instructions as ins  # noqa: E402
import skills as sk  # noqa: E402

AGENTCTL = (BOX / "guest" / "agentctl").read_text(encoding="utf-8")


def write(directory: Path, name: str, text: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.md"
    path.write_text(text, encoding="utf-8")
    return path


# ------------------------------------------------------------------------------------------- the real files


REPO_INSTRUCTIONS = BOX.parent / "instructions"


def test_repository_instructions_are_valid():
    paths = ins.files(REPO_INSTRUCTIONS)
    assert "base" in [p.stem for p in paths]
    for path in paths:
        ins.load(path)


def test_base_stays_short():
    # Loaded with every request: keep it compact (see instructions/README.md).
    assert len(ins.load(REPO_INSTRUCTIONS / "base.md").splitlines()) <= ins.LONG_LINES


def test_own_files_replace_defaults_of_the_same_name(tmp_path):
    own, default = tmp_path / "own", tmp_path / "default"
    write(default, "base", "# default base\n")
    write(default, "shared", "# default shared\n")
    write(own, "base", "# own base\n")
    write(own, "team", "# own team\n")
    assert [p.parent.name + "/" + p.stem for p in ins.files([own, default])] == [
        "own/base", "default/shared", "own/team"]
    assert ins.select(["base", "shared"], [own, default]) == [("base", "# own base\n"), ("shared", "# default shared\n")]


def test_agentctl_knows_the_instructions_file_of_every_agent():
    block = re.search(r"declare -A INSTRUCTIONS_FILE=\((.*?)\)", AGENTCTL, re.S).group(1)
    assert set(re.findall(r"\[([a-z]+)\]=", block)) == set(sk.known_agents())


def test_project_files_cover_all_agents():
    assert set(ins.PROJECT_FILES) == set(sk.known_agents())


def test_size_limit_matches_agentctl():
    kib = int(re.search(r"INSTRUCTIONS_MAX_BYTES=\$\(\((\d+) \* 1024\)\)", AGENTCTL).group(1))
    assert kib * 1024 == ins.MAX_BYTES


# ------------------------------------------------------------------------------------------- select, render


def test_render_concatenates_in_order_below_a_header(tmp_path):
    write(tmp_path, "base", "# Base\n\n- one\n\n\n")
    write(tmp_path, "ext", "\n# Ext\n- two\n")
    data = ins.render(ins.select(["base", "ext"], tmp_path)).decode()
    header, rest = data.split("\n\n", 1)
    assert header.startswith("<!-- Managed by abox from instructions/base.md, instructions/ext.md")
    assert rest == "# Base\n\n- one\n\n# Ext\n- two\n"
    other = ins.render(ins.select(["ext", "base"], tmp_path)).decode()
    assert other.index("# Ext") < other.index("# Base")


def test_render_is_stable_and_empty_selection_is_empty(tmp_path):
    write(tmp_path, "base", "# Base\n")
    chosen = ins.select(["base"], tmp_path)
    assert ins.render(chosen) == ins.render(chosen)
    assert ins.render([]) == b"" and ins.digest([]) == ""


def test_select_reports_all_problems(tmp_path):
    write(tmp_path, "base", "# Base\n")
    write(tmp_path, "empty", "  \n")
    with pytest.raises(ins.InstructionsError) as e:
        ins.select(["base", "base", "nope", "empty", "Bad"], tmp_path)
    text = str(e.value)
    assert "listed twice: base" in text
    assert "unknown instructions 'nope'" in text
    assert "empty.md: empty" in text
    assert "unknown instructions 'Bad'" in text


def test_links_and_non_utf8_are_rejected(tmp_path):
    (tmp_path / "real.md").write_text("# x\n")
    (tmp_path / "link.md").symlink_to(tmp_path / "real.md")
    (tmp_path / "latin.md").write_bytes("# Grüsse\n".encode("latin-1"))
    with pytest.raises(ins.InstructionsError, match="no link"):
        ins.select(["link"], tmp_path)
    with pytest.raises(ins.InstructionsError, match="not UTF-8"):
        ins.select(["latin"], tmp_path)


def test_too_large_is_rejected(tmp_path):
    write(tmp_path, "big", "x" * (ins.MAX_BYTES + 1))
    with pytest.raises(ins.InstructionsError, match="larger than"):
        ins.render(ins.select(["big"], tmp_path))


def test_readme_and_drafts_are_no_instructions(tmp_path):
    for name in ["README", "_draft", "base"]:
        write(tmp_path, name, "# x\n")
    assert [p.stem for p in ins.files(tmp_path)] == ["base"]


def test_render_cli_prints_the_sha256(tmp_path):
    out = tmp_path / "AGENTS.md"
    res = subprocess.run(
        [sys.executable, str(BOX / "instructions.py"), "render", str(out), "base"],
        capture_output=True, text=True, check=True,
    )
    assert res.stdout.strip() == hashlib.sha256(out.read_bytes()).hexdigest()


# ------------------------------------------------------------------------------------------- project files


def test_project_files_per_agent(tmp_path):
    (tmp_path / "app" / ".github").mkdir(parents=True)
    (tmp_path / "app" / "CLAUDE.md").write_text("x")
    (tmp_path / "app" / "AGENTS.md").write_text("x")
    (tmp_path / "app" / ".github" / "copilot-instructions.md").write_text("x")
    write(tmp_path / "app" / ".claude" / "rules", "style", "x")
    (tmp_path / "lib" / "node_modules" / "p").mkdir(parents=True)
    (tmp_path / "lib" / "node_modules" / "p" / "AGENTS.md").write_text("x")

    def rel(agent):
        return [p.relative_to(tmp_path).as_posix() for p in ins.project_files(tmp_path, agent)]

    assert rel("claude") == ["app/.claude/rules", "app/CLAUDE.md"]
    assert rel("copilot") == ["app/.claude/rules", "app/.github/copilot-instructions.md", "app/AGENTS.md", "app/CLAUDE.md"]
    assert rel("pi") == ["app/AGENTS.md", "app/CLAUDE.md"]
