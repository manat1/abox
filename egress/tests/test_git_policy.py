import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "proxy"))

import git_policy as gp  # noqa: E402
import policy_engine as pe  # noqa: E402

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGq5RmqgCJ4nT6Q2b0Zr3UOK0qGc9uU0h8KZbXk1qA7n"


@pytest.mark.parametrize("name", ["git-policy-gitlab.yaml", "git-policy-github.yaml"])
def test_example_git_policy_is_valid(name):
    path = ROOT.parent / "policy" / "examples" / name
    variables = {v: "someone" for v in gp.VAR_RE.findall(path.read_text(encoding="utf-8"))}
    gp.load_git_policy(path, variables)


def _policy(repos, variables):
    return gp.GitPolicy({"rules": [{"name": "r", "repos": repos, "action": "allow"}]}, variables)


def test_placeholder_is_expanded():
    p = _policy(["${POLICY_USER}/**"], {"POLICY_USER": "Some.One"})
    assert p.evaluate("c", frozenset(), "some.one/sub/repo", "push").allowed
    assert not p.evaluate("c", frozenset(), "other/repo", "push").allowed


def test_placeholder_in_regex_is_literal():
    p = _policy(["~^${POLICY_USER}/app$"], {"POLICY_USER": "a.b"})
    assert p.evaluate("c", frozenset(), "a.b/app", "fetch").allowed
    assert not p.evaluate("c", frozenset(), "axb/app", "fetch").allowed


@pytest.mark.parametrize(
    "repos,variables",
    [
        (["${POLICY_USER}/**"], {}),
        (["${POLICY_USER}/**"], {"POLICY_USER": ""}),
        (["${POLICY_USER}/**"], {"POLICY_USER": "**"}),
        (["${POLICY_USER}/**"], {"POLICY_USER": "../x"}),
        (["${HOME}/**"], {"HOME": "x"}),
    ],
)
def test_placeholder_fails_closed(repos, variables):
    with pytest.raises(pe.PolicyError):
        _policy(repos, variables)


def test_policy_variables_filters_prefix_and_empty():
    assert gp.policy_variables({"POLICY_A": "x", "POLICY_B": "", "OTHER": "y"}) == {"POLICY_A": "x"}


@pytest.mark.parametrize(
    "original,cmd,repo,op",
    [
        ("git-upload-pack 'team/app.git'", "git-upload-pack", "team/app.git", "fetch"),
        ("git-upload-pack '/team/sub/app.git'", "git-upload-pack", "team/sub/app.git", "fetch"),
        ("git-receive-pack 'team/app.git'", "git-receive-pack", "team/app.git", "push"),
        ("git-upload-archive 'team/app'", "git-upload-archive", "team/app", "fetch"),
        ("git-lfs-authenticate 'team/app.git' upload", "git-lfs-authenticate", "team/app.git", "push"),
    ],
)
def test_parse_command(original, cmd, repo, op):
    c = gp.parse_command(original)
    assert (c.command, c.repo, c.operation) == (cmd, repo, op)


@pytest.mark.parametrize(
    "original",
    [
        "",
        "bash",
        "git-upload-pack 'team/../other/app.git'",
        "git-upload-pack 'app.git'",
        "git-upload-pack 'team/app.git'; rm -rf /",
        "git-upload-pack 'team/app.git' extra",
        "git-upload-pack '$(id)/app'",
        "git-lfs-authenticate 'team/app.git' delete",
        "git-upload-pack 'team/.hidden/app'",
    ],
)
def test_parse_command_rejects(original):
    with pytest.raises(ValueError):
        gp.parse_command(original)


def test_upstream_command_is_requoted():
    c = gp.parse_command("git-upload-pack '/Team/App.git'")
    assert c.upstream_command() == "git-upload-pack Team/App.git"
    assert c.canonical_repo == "team/app"


def test_policy_first_match_wins_and_operations():
    p = gp.GitPolicy(
        {
            "rules": [
                {"name": "no-push-infra", "groups": ["agents"], "repos": ["**/infra-*"], "operations": ["push"],
                 "action": "deny"},
                {"name": "team", "groups": ["agents"], "repos": ["team/**"], "action": "allow"},
                {"name": "read-shared", "clients": ["vm1"], "repos": ["shared/*"], "operations": ["fetch"],
                 "action": "allow"},
            ]
        }
    )
    g = frozenset({"agents"})
    assert p.evaluate("vm2", g, "team/sub/App.git", "push").rule == "team"
    assert p.evaluate("vm2", g, "team/infra-prod", "push").rule == "no-push-infra"
    assert p.evaluate("vm2", g, "team/infra-prod", "fetch").allowed
    assert p.evaluate("vm1", frozenset(), "shared/lib", "fetch").allowed
    assert not p.evaluate("vm1", frozenset(), "shared/lib", "push").allowed
    assert not p.evaluate("vm1", frozenset(), "shared/a/lib", "fetch").allowed
    assert p.evaluate("vm3", g, "other/x", "fetch").rule == "<default>"


@pytest.mark.parametrize(
    "rule",
    [
        {"repos": ["a/**"], "action": "passthrough"},
        {"action": "allow"},
        {"repos": ["a/**"], "operations": ["delete"], "action": "allow"},
        {"repos": ["a/**"], "paths": ["x"], "action": "allow"},
    ],
)
def test_git_policy_validation(rule):
    with pytest.raises(pe.PolicyError):
        gp.GitPolicy({"rules": [rule]})


def test_client_ssh_keys_are_normalized_and_unique():
    h = pe.hash_token("t")
    clients = pe.parse_clients({"clients": {"vm1": {"token_hash": h, "ssh_keys": [KEY + " comment with spaces"]}}})
    assert clients["vm1"].ssh_keys == (KEY,)
    with pytest.raises(pe.PolicyError, match="already used"):
        pe.parse_clients({"clients": {"a": {"token_hash": h, "ssh_keys": [KEY]}, "b": {"token_hash": h, "ssh_keys": [KEY]}}})
    with pytest.raises(pe.PolicyError, match="invalid ssh key"):
        pe.parse_clients({"clients": {"a": {"token_hash": h, "ssh_keys": ["ssh-ed25519 AAAA\ncommand=x"]}}})
