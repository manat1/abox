"""Tests of box/mcp.py (mcp/ in the repository) and its counterpart in agentctl."""

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

BOX = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BOX))

import mcp  # noqa: E402
import skills as sk  # noqa: E402

AGENTCTL = (BOX / "guest" / "agentctl").read_text(encoding="utf-8")


def write(directory: Path, name: str, text: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.yaml"
    path.write_text(text, encoding="utf-8")
    return path


# ------------------------------------------------------------------------------------------- the real files


def test_repository_servers_are_valid():
    for path in mcp.files(BOX.parent / "mcp"):
        mcp.load(path)


def test_agentctl_knows_the_mcp_file_of_every_agent():
    block = re.search(r"declare -A MCP_FILE=\((.*?)\)", AGENTCTL, re.S).group(1)
    assert set(re.findall(r"\[([a-z]+)\]=", block)) == set(sk.known_agents()) == set(mcp.AGENTS)


def test_size_limit_matches_agentctl():
    kib = int(re.search(r"MCP_MAX_BYTES=\$\(\((\d+) \* 1024\)\)", AGENTCTL).group(1))
    assert kib * 1024 == mcp.MAX_BYTES


# ------------------------------------------------------------------------------------------- load


def test_load_reads_flat_keys_comments_and_quotes(tmp_path):
    path = write(tmp_path, "wiki", "# comment\n\nurl: https://wiki.example.com/mcp\ndescription: 'Search: the wiki'\n")
    assert mcp.load(path) == {"url": "https://wiki.example.com/mcp", "description": "Search: the wiki"}


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("description: x\n", "url missing"),
        ("url: https://a.example.com/mcp\nurl: https://b.example.com/mcp\n", "given twice"),
        ("url: https://a.example.com/mcp\nheaders: x\n", "expected one of"),
        ("url: https://a.example.com/mcp\n  nested: x\n", "expected one of"),
        ("url: http://a.example.com/mcp\n", "url must be https"),
        ("url: https://user:pw@a.example.com/mcp\n", "url must be https"),
        ("url: https://a.example.com/mcp?token=x\n", "url must be https"),
        ("url: https://a.example.com/mcp\ndescription: " + "x" * 201 + "\n", "longer than"),
        ("url: https://a.example.com/mcp\nexposure: visible\n", "exposure must be one of"),
    ],
)
def test_load_rejects_invalid(tmp_path, text, error):
    with pytest.raises(mcp.McpError, match=error):
        mcp.load(write(tmp_path, "bad", text))


def test_links_and_non_utf8_are_rejected(tmp_path):
    target = write(tmp_path, "real", "url: https://a.example.com/mcp\n")
    (tmp_path / "link.yaml").symlink_to(target)
    with pytest.raises(mcp.McpError, match="regular file"):
        mcp.load(tmp_path / "link.yaml")
    (tmp_path / "latin.yaml").write_bytes(b"url: https://a.example.com/mcp\ndescription: \xe9\n")
    with pytest.raises(mcp.McpError, match="not UTF-8"):
        mcp.load(tmp_path / "latin.yaml")


def test_readme_and_drafts_are_no_servers(tmp_path):
    write(tmp_path, "wiki", "url: https://a.example.com/mcp\n")
    write(tmp_path, "_draft", "url: https://a.example.com/mcp\n")
    (tmp_path / "README.md").write_text("x")
    assert [p.stem for p in mcp.files(tmp_path)] == ["wiki"]


def test_select_reports_all_problems(tmp_path):
    write(tmp_path, "wiki", "url: https://a.example.com/mcp\n")
    write(tmp_path, "broken", "url: http://a.example.com/mcp\n")
    with pytest.raises(mcp.McpError) as e:
        mcp.select(["wiki", "wiki", "missing", "broken"], tmp_path)
    assert "listed twice: wiki" in str(e.value)
    assert "unknown MCP server 'missing' (available: broken wiki)" in str(e.value)
    assert "broken.yaml: url must be https" in str(e.value)


# ------------------------------------------------------------------------------------------- render


@pytest.fixture
def chosen(tmp_path):
    write(tmp_path, "wiki", "url: https://wiki.example.com/mcp\ndescription: The wiki\n")
    write(tmp_path, "docs", "url: https://docs.example.com/mcp\n")
    return mcp.select(["wiki", "docs"], tmp_path)


def test_render_formats_per_agent_without_credentials(chosen):
    pi = json.loads(mcp.render("pi", chosen))
    assert pi == {"mcpServers": {
        "wiki": {"url": "https://wiki.example.com/mcp", "description": "The wiki"},
        "docs": {"url": "https://docs.example.com/mcp"},
    }}
    assert list(pi["mcpServers"]) == ["wiki", "docs"]  # order of MCP_SERVERS
    copilot = json.loads(mcp.render("copilot", chosen))
    assert copilot["mcpServers"]["wiki"] == {"type": "http", "url": "https://wiki.example.com/mcp", "tools": ["*"]}
    claude = json.loads(mcp.render("claude", chosen))
    assert claude["mcpServers"]["docs"] == {"type": "http", "url": "https://docs.example.com/mcp"}
    for agent in mcp.AGENTS:
        assert set(json.loads(mcp.render(agent, chosen))) == {"mcpServers"}
        assert not re.search(r"headers|authorization|env|oauth", mcp.render(agent, chosen).decode(), re.I)


def test_exposure_only_for_pi(tmp_path):
    write(tmp_path, "wiki", "url: https://wiki.example.com/mcp\nexposure: direct\n")
    chosen = mcp.select(["wiki"], tmp_path)
    assert json.loads(mcp.render("pi", chosen))["mcpServers"]["wiki"]["exposure"] == "direct"
    for agent in ("copilot", "claude"):
        assert "exposure" not in json.loads(mcp.render(agent, chosen))["mcpServers"]["wiki"]


def test_render_unknown_agent_and_empty_selection(chosen):
    with pytest.raises(mcp.McpError, match="no MCP configuration"):
        mcp.render("shell", chosen)
    assert mcp.render("pi", []) == b"" and mcp.digest("pi", []) == ""
    assert mcp.digest("pi", chosen) != mcp.digest("copilot", chosen)


def test_render_and_urls_cli(tmp_path, chosen):
    env = {"ABOX_MCP_DIR": str(tmp_path), "PATH": "/usr/bin:/bin"}
    out = tmp_path / "out.json"
    run = lambda *a: subprocess.run([sys.executable, str(BOX / "mcp.py"), *a], capture_output=True, text=True, env=env)
    r = run("render", str(out), "pi", "wiki", "docs")
    assert r.returncode == 0 and r.stdout.strip() == hashlib.sha256(out.read_bytes()).hexdigest()
    assert run("hash", "pi", "wiki", "docs").stdout == r.stdout
    assert run("urls", "wiki", "docs").stdout.splitlines() == [
        "wiki wiki.example.com https://wiki.example.com/mcp",
        "docs docs.example.com https://docs.example.com/mcp",
    ]
    r = run("render", str(out), "pi")
    assert r.returncode == 0 and r.stdout.strip() == "" and out.read_bytes() == b""
    r = run("check", "nope")
    assert r.returncode == 1 and "unknown MCP server 'nope'" in r.stderr
