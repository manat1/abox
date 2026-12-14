"""egress/git-broker/brokers.sh: brokers.conf -> broker list, compose services, default GIT_HOSTS of the boxes."""

import subprocess
from pathlib import Path

import pytest
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parent.parent
BROKERS_SH = ROOT / "git-broker" / "brokers.sh"
EXAMPLE = ROOT.parent / "policy" / "examples" / "brokers.conf"
load = YAML(typ="safe").load

CONF = """\
# name  upstream                      listen  policy
gitlab  git@gitlab.example.com:2222   2223    git-policy-work.yaml   # trailing comment
github  github.com                    2222    git-policy-github.yaml
gh-alt  me@github.com:443             2224    git-policy-alt.yml
"""


def run(*args, check=True):
    return subprocess.run([str(BROKERS_SH), *map(str, args)], capture_output=True, text=True, check=check,
                          stdin=subprocess.DEVNULL, timeout=10)


@pytest.fixture
def conf(tmp_path):
    path = tmp_path / "brokers.conf"
    path.write_text(CONF)
    return path


def test_list_parses_defaults(conf):
    rows = [line.split("\t") for line in run("list", conf).stdout.splitlines()]
    assert rows == [
        ["gitlab", "git", "gitlab.example.com", "2222", "2223", "git-policy-work.yaml"],
        ["github", "git", "github.com", "22", "2222", "git-policy-github.yaml"],
        ["gh-alt", "me", "github.com", "443", "2224", "git-policy-alt.yml"],
    ]


def test_missing_conf_means_no_brokers(tmp_path):
    assert run("list", tmp_path / "none.conf").stdout == ""
    assert run("git-hosts", tmp_path / "none.conf").stdout == ""
    assert load(run("compose", tmp_path / "none.conf", ROOT).stdout) == {"services": {}}


def test_git_hosts_first_broker_per_host(conf):
    assert run("git-hosts", conf).stdout == "gitlab.example.com=2223 github.com=2222"


def test_example_is_valid():
    assert run("list", EXAMPLE).stdout.split("\t")[0] == "github"


def test_compose_services(conf, tmp_path):
    env = tmp_path / "egress.env"
    env.write_text("POLICY_A=x\nPOLICY_B=\nUPSTREAM_PROXY_AUTH=secret\n")
    services = load(run("compose", conf, ROOT, env).stdout)["services"]
    assert list(services) == ["git-broker-gitlab", "git-broker-github", "git-broker-gh-alt"]
    gl, gh = services["git-broker-gitlab"], services["git-broker-gh-alt"]
    assert "depends_on" not in gl and gh["depends_on"] == ["git-broker-gitlab"]
    assert gl["build"]["context"] == str(ROOT)
    assert gl["ports"] == ["${LISTEN_ADDR:-127.0.0.1}:2223:2222"]
    assert gl["labels"]["abox.broker.config"] == "gitlab git gitlab.example.com 2222 2223 git-policy-work.yaml"
    e = gh["environment"]
    assert (e["UPSTREAM_SSH_HOST"], e["UPSTREAM_SSH_PORT"], e["UPSTREAM_SSH_USER"]) == ("github.com", "443", "me")
    assert e["GIT_POLICY"] == "git-policy-alt.yml" and e["LOG_NAME"] == "git-broker-gh-alt"
    # Only POLICY_* settings reach the brokers, never other egress.env values.
    assert e["POLICY_A"] == "${POLICY_A:-}" and "POLICY_B" in e
    assert not any("UPSTREAM_PROXY" in k for k in e)
    assert "${ABOX_STATE:?set by egress/Justfile}/secrets/egress/git-broker-gh-alt:/config/secrets:ro" in gh["volumes"]


@pytest.mark.parametrize(
    "line,error",
    [
        ("Bad h 1 p.yaml", "broker name"),
        ("a h 1", "got 3 fields"),
        ("a h:x 1 p.yaml", "upstream port"),
        ("a h 99999 p.yaml", "listen port"),
        ("a -h 1 p.yaml", "upstream host"),
        ("a h 1 ../p.yaml", "policy must be"),
        ("a h 1 .p.yaml", "policy must be"),
        ("a h 1 p.txt", "policy must be"),
        ("a h 1 p.yaml\nb h 1 q.yaml", "listen port 1 is also used"),
        ("a h 1 p.yaml\na h 2 q.yaml", "given twice"),
    ],
)
def test_invalid_lines_fail_with_line_number(tmp_path, line, error):
    path = tmp_path / "brokers.conf"
    path.write_text(line + "\n")
    for cmd in (("list", path), ("git-hosts", path), ("compose", path, ROOT)):
        r = run(*cmd, check=False)
        assert r.returncode != 0 and error in r.stderr and f"{path}:" in r.stderr, (cmd, r.stderr)
