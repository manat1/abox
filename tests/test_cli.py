"""scripts/abox (Python): parsing, translation to scripts/abox-core, help, completion, the interactive CLI."""

import importlib.machinery
import importlib.util
import io
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "abox"


@pytest.fixture()
def abox(tmp_path, monkeypatch):
    """The module scripts/abox with ABOX_HOME in tmp_path and the boxes box1 (claude) and box2 (copilot)."""
    home = tmp_path / "home"
    ws = tmp_path / "ws"
    (ws / "api" / "src").mkdir(parents=True)
    (ws / "web").mkdir()
    for box, agent in (("box1", "claude"), ("box2", "copilot")):
        (home / "boxes" / box).mkdir(parents=True)
        (home / "boxes" / box / "box.env").write_text(
            f'AGENT={agent}\nWORKSPACE={ws}\nSSH_PORT=2201\nTUNNEL_PORTS="3000 8080:80"\n')
    monkeypatch.setenv("ABOX_HOME", str(home))
    monkeypatch.setenv("ABOX_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("NO_COLOR", "1")
    loader = importlib.machinery.SourceFileLoader("abox_cli", str(SCRIPT))
    spec = importlib.util.spec_from_loader("abox_cli", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def core(abox, line, target=None, interactive=False):
    return abox.parse(line.split(), target, interactive).core


@pytest.mark.parametrize("line, expected", [
    ("list", ["list"]),
    ("ls", ["list"]),
    ("new box3 --agent claude", ["new", "box3", "claude"]),
    ("proxy status", ["proxy-status"]),
    ("proxy update --latest", ["proxy-update", "--latest"]),
    ("proxy-setup", ["proxy-setup"]),
    ("logs", ["logs"]),
    ("logs --box box1 --connections", ["logs", "box1", "-a"]),
    ("skills", ["skills"]),
    ("skills -b box2", ["skills", "box2"]),
    ("instructions --box box1 --show", ["instructions", "box1", "--show"]),
    ("mcp --box box1", ["mcp", "box1"]),
    ("run --box box1", ["run", "box1", "."]),
    ("run --box box1 -p api --agent shell -- -x y", ["run", "box1", "api", "shell", "--", "-x", "y"]),
    ("shell --box box1 -- ls -la", ["shell", "box1", ".", "--", "ls", "-la"]),
    ("root --box box1 --project api", ["root", "box1", "api"]),
    ("vscode --box box1 -p web", ["code", "box1", "web"]),
    ("code --box box1", ["code", "box1", "."]),
    ("tunnel --box box1", ["tunnel", "box1"]),
    ("tunnel --box box1 --port 3000 --port 8080:80", ["tunnel", "box1", "3000", "8080:80"]),
    ("up --box box1", ["up", "box1"]),
    ("stop --box box1", ["stop", "box1"]),
    ("update --box box1 --recreate", ["update", "box1", "--recreate"]),
    ("destroy --box box1 -y", ["destroy", "box1", "--yes"]),
    ("check --box box1", ["check", "box1"]),
    ("denied --box box1", ["denied", "box1", "7"]),
    ("denied --box box1 -d 3", ["denied", "box1", "3"]),
    ("policy --box box1", ["policy", "box1"]),
    ("cred add --box box1", ["cred-add", "box1"]),
    ("cred add --box box1 --identity shell --identity vscode", ["cred-add", "box1", "shell", "vscode"]),
    ("cred list --box box1", ["cred-list", "box1"]),
    ("cred-list --box box1", ["cred-list", "box1"]),
    ("cred rm --box box1 --host api.example.com", ["cred-rm", "box1", "api.example.com"]),
])
def test_translation_to_core(abox, line, expected):
    assert core(abox, line) == expected


def test_new_expands_the_workspace(abox):
    assert core(abox, "new box3 --agent pi --workspace ~/ws") == ["new", "box3", "pi", os.path.expanduser("~/ws")]


def test_target_and_box_override(abox):
    assert core(abox, "denied", target="box1", interactive=True) == ["denied", "box1", "7"]
    assert core(abox, "denied --box box2", target="box1", interactive=True) == ["denied", "box2", "7"]
    assert core(abox, "skills", target="box1", interactive=True) == ["skills", "box1"]
    assert core(abox, "skills --all", target="box1", interactive=True) == ["skills"]
    assert core(abox, "list", target="box1", interactive=True) == ["list"]
    assert core(abox, "proxy status", target="box1", interactive=True) == ["proxy-status"]


@pytest.mark.parametrize("line, message", [
    ("denied", "needs a box: --box <box>"),
    ("denied --box nope", "unknown box 'nope'"),
    ("denied --box box1 --days 0", "not a positive number"),
    ("denied --box box1 3", "unrecognized arguments"),
    ("list --box box1", "a global command"),
    ("logs --all --box box1", "exclude each other"),
    ("mcp --show", "--show needs a box"),
    ("cred rm --box box1", "--host"),
    ("cred add --box box1 --identity root", "invalid choice"),
    ("cred foo", "unknown sub-command"),
    ("new box3", "--agent"),
    ("run --box box1 extra", "unrecognized arguments"),
    ("frobnicate", "unknown command"),
])
def test_usage_errors(abox, line, message):
    with pytest.raises(abox.UsageError, match=message):
        abox.parse(line.split(), None, False)


def test_help_is_raised_for_help_options(abox):
    with pytest.raises(abox.ShowHelp) as e:
        abox.parse(["cred", "rm", "--help"], None, False)
    assert e.value.topic == ["cred", "rm"]
    with pytest.raises(abox.ShowHelp):
        abox.parse(["proxy"], None, False)
    # After --, --help belongs to the program in the box.
    assert core(abox, "run --box box1 -- --help") == ["run", "box1", ".", "--", "--help"]


def test_every_command_has_details_and_overview_lists_all(abox):
    out = io.StringIO()
    abox.overview(False, None, out)
    text = out.getvalue()
    for c in abox.COMMANDS:
        assert f"  {c.name} " in text or text.count(f"  {c.name}\n")
        assert c.details and c.summary
    for name in abox.SESSION_COMMANDS:
        assert f"  {name}" in text


def test_details_usage_lines(abox):
    out = io.StringIO()
    abox.details(["denied"], False, None, out)
    assert out.getvalue().startswith("usage: abox denied --box <box> [--days <n>]")
    out = io.StringIO()
    abox.details(["denied"], True, "box1", out)
    assert out.getvalue().startswith("usage: denied [--box <box>] [--days <n>]")
    out = io.StringIO()
    assert abox.details(["cred"], True, None, out)
    assert out.getvalue().count("usage: cred ") == 3
    assert not abox.details(["nope"], True, None, io.StringIO())


def test_completion(abox):
    c = abox.complete
    assert "target" in c([], "", None, True) and "target" not in c([], "", None, False)
    assert c([], "cr", None, True) == ["cred"]
    assert c(["cred"], "", None, True) == ["add", "list", "rm"]
    assert c(["target"], "", None, True) == ["box1", "box2"]
    assert c(["denied", "--box"], "b", None, True) == ["box1", "box2"]
    assert c(["denied"], "--", "box1", True) == ["--box", "--days", "--help"]
    assert c(["cred", "add", "--identity"], "", "box1", True) == ["shell", "vscode"]
    assert c(["run", "--project"], "", "box1", True) == ["api/", "web/"]
    assert c(["run", "--project"], "api/", "box1", True) == ["api/src/"]
    assert c(["run", "-b", "box2", "--project"], "w", None, True) == ["web/"]
    assert c(["tunnel", "--port"], "", "box1", True) == ["3000", "8080:80"]
    assert c(["run", "--"], "", "box1", True) == []
    assert c(["--box"], "", None, False) == ["box1", "box2"]
    assert c(["--box", "box1", "run", "--project"], "", None, False) == ["api/", "web/"]
    assert c(["help"], "pro", None, True) == ["proxy"]


def run_repl(abox, script, target=None):
    out, err = io.StringIO(), io.StringIO()
    calls = []
    abox.run_core = lambda inv: calls.append(inv.core) or 0
    abox.box_info = lambda box: f"info {box}"
    repl = abox.Repl(target)
    repl.tty = False
    with redirect_stdout(out), redirect_stderr(err):
        for line in script:
            if repl.execute(line) == "exit":
                break
    return repl, calls, out.getvalue(), err.getvalue()


def test_repl_session(abox):
    repl, calls, out, err = run_repl(abox, [
        "denied",                      # no target: error
        "target box1",
        "denied",
        "cred add --identity shell",
        "abox up --box box2",          # pasted hint
        "proxy status",
        "target box2",
        "skills",
        "skills --all",
        "clear",
        "list",
        "target nope",
        "exit",
        "list",                        # not reached
    ])
    assert calls == [
        ["denied", "box1", "7"], ["cred-add", "box1", "shell"], ["up", "box2"], ["proxy-status"],
        ["skills", "box2"], ["skills"], ["list"],
    ]
    assert "needs a box: --box <box> or target <box>" in err
    assert "unknown box 'nope'" in err
    assert repl.target is None
    assert "info box1" in out and "info box2" in out


def test_repl_prompt_and_new_targets_the_box(abox):
    repl, calls, out, _ = run_repl(abox, ["new box3 --agent pi"], target="box1")
    assert calls == [["new", "box3", "pi"]]
    assert repl.target == "box3" and repl.prompt() == "abox-box3> "
    repl.execute("untarget")
    assert repl.prompt() == "abox> "


def test_one_shot_help_and_errors():
    env = {**os.environ, "NO_COLOR": "1"}
    r = subprocess.run([sys.executable, str(SCRIPT), "help", "cred", "rm"], capture_output=True, text=True, env=env)
    assert r.returncode == 0 and r.stdout.startswith("usage: abox cred rm --box <box> --host <host>")
    r = subprocess.run([sys.executable, str(SCRIPT), "target", "x"], capture_output=True, text=True, env=env)
    assert r.returncode == 2 and "interactive CLI only" in r.stderr
    r = subprocess.run([sys.executable, str(SCRIPT), "--zsh-completion"], capture_output=True, text=True, env=env)
    assert "compdef _abox abox" in r.stdout
