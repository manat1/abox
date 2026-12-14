import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, os.path.join(ROOT, "proxy"))

import credentialctl  # noqa: E402
import credentials  # noqa: E402


def test_parse_curl_extracts_authorization_cookie_and_exact_host():
    host, headers = credentialctl._parse_curl(
        "curl 'https://Api.Example.com/v1?q=1' "
        "-H 'Authorization: Bearer token-value' --cookie 'session=abc; theme=dark'"
    )
    assert host == "api.example.com"
    assert headers == {
        "authorization": "Bearer token-value",
        "cookie": "session=abc; theme=dark",
    }


@pytest.mark.parametrize(
    "command",
    [
        "curl https://example.com -H 'Authorization: one' -H 'Authorization: two'",
        "curl https://example.com -b @cookies.txt",
        "curl https://example.com -H 'Cookie: x' https://other.example",
        "curl https://user:pass@example.com -H 'Authorization: Bearer x'",
        "curl http://example.com -H 'Authorization: Bearer x'",
    ],
)
def test_parse_curl_rejects_ambiguous_or_unsafe_credentials(command):
    with pytest.raises(ValueError):
        credentialctl._parse_curl(command)


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"authorization": "Bearer secret"}, ("token",)),
        ({"cookie": "session=secret"}, ("cookie",)),
        ({"authorization": "Bearer secret", "cookie": "session=secret"}, ("token", "cookie")),
        ({"authorization": "Basic secret"}, ("authorization",)),
    ],
)
def test_credential_kinds_never_include_values(headers, expected):
    kinds = credentials.credential_kinds(headers)
    assert kinds == expected
    assert all(value not in ",".join(kinds) for value in headers.values())


def test_profile_is_scoped_to_exact_host_and_selected_client_or_group(tmp_path):
    credentialctl.save_profile(
        tmp_path, "api.example.com", ["vm1"], ["agents"], {"authorization": "Bearer secret"}
    )
    profiles, watched = credentials.load_credentials(tmp_path / "credentials.json")
    profile = profiles["api.example.com"]

    assert profile.authorizes("vm1", frozenset(), "api.example.com")
    assert profile.authorizes("other", frozenset({"agents"}), "api.example.com")
    assert not profile.authorizes("other", frozenset({"other"}), "api.example.com")
    assert not profile.authorizes("vm1", frozenset(), "sub.api.example.com")
    assert len(watched) == 2
    assert (tmp_path / "api.example.com-authorization-credential").stat().st_mode & 0o777 == 0o600


def test_loader_rejects_unscoped_or_insecure_secret(tmp_path):
    secret = tmp_path / "api.example.com-cookie-credential"
    secret.write_text("session=secret")
    secret.chmod(0o644)
    config = tmp_path / "credentials.json"
    config.write_text(json.dumps({
        "profiles": {
            "api.example.com": {"clients": [], "groups": ["agents"], "headers": ["cookie"]}
        }
    }))

    with pytest.raises(credentials.CredentialError, match="permissions must be 600"):
        credentials.load_credentials(config)

    secret.chmod(0o600)
    config.write_text(json.dumps({
        "profiles": {
            "api.example.com": {"clients": [], "groups": [], "headers": ["cookie"]}
        }
    }))
    with pytest.raises(credentials.CredentialError, match="must list clients and/or groups"):
        credentials.load_credentials(config)


def test_remove_profile_deletes_its_secret_files(tmp_path):
    credentialctl.save_profile(tmp_path, "api.example.com", ["vm1"], [], {"cookie": "session=x"})

    credentialctl.remove_profile(tmp_path, "api.example.com")

    assert json.loads((tmp_path / "credentials.json").read_text()) == {"profiles": {}}
    assert not (tmp_path / "api.example.com-cookie-credential").exists()


def test_recreate_proxy_targets_only_egress_service(monkeypatch):
    calls = []
    monkeypatch.setattr(credentialctl.shutil, "which", lambda command: "/usr/bin/just")
    monkeypatch.setattr(
        credentialctl.subprocess,
        "run",
        lambda command, **kwargs: calls.append((command, kwargs)),
    )

    credentialctl._recreate_proxy()

    command, options = calls[0]
    assert command == [
        "/usr/bin/just",
        "--justfile",
        str(credentialctl.ROOT / "Justfile"),
        "recreate-proxy",
    ]
    assert options["cwd"] == credentialctl.ROOT
    assert options["check"] is True


def test_recreate_proxy_reports_failure(monkeypatch):
    monkeypatch.setattr(credentialctl.shutil, "which", lambda command: "/usr/bin/just")

    def fail_run(*args, **kwargs):
        raise credentialctl.subprocess.CalledProcessError(1, args[0])

    monkeypatch.setattr(
        credentialctl.subprocess,
        "run",
        fail_run,
    )

    with pytest.raises(credentialctl.ProxyRestartError, match="recreate-proxy.*fehlgeschlagen"):
        credentialctl._recreate_proxy()


def test_saving_profile_restarts_proxy(monkeypatch, tmp_path):
    inputs = iter(["vm1", "", "y"])
    restarts = []
    monkeypatch.setattr(
        credentialctl,
        "_read_request",
        lambda: "curl https://api.example.com/path -H 'Authorization: Bearer token'",
    )
    monkeypatch.setattr("builtins.input", lambda prompt: next(inputs))
    monkeypatch.setattr(credentialctl, "_recreate_proxy", lambda: restarts.append(True))

    credentialctl._save_interactive(tmp_path)

    assert restarts == [True]
    profile, _ = credentials.load_credentials(tmp_path / "credentials.json")
    assert profile["api.example.com"].headers == {"authorization": "Bearer token"}


def test_box_profiles_only_own_identities(tmp_path):
    credentialctl.save_profile(tmp_path, "a.example.com", ["box1.claude"], [], {"cookie": "x=1"})
    credentialctl.save_profile(tmp_path, "b.example.com", ["box1.claude", "box2.claude"], [], {"cookie": "x=2"})
    credentialctl.save_profile(tmp_path, "c.example.com", ["box1.claude"], ["abox-agents"], {"cookie": "x=3"})
    credentialctl.save_profile(tmp_path, "d.example.com", ["box10.claude"], [], {"cookie": "x=4"})
    assert list(credentialctl.box_profiles(tmp_path, "box1")) == ["a.example.com"]


def test_box_save_refuses_foreign_profile_and_clients(monkeypatch, tmp_path):
    credentialctl.save_profile(tmp_path, "api.example.com", ["box2.claude"], [], {"cookie": "x=1"})
    monkeypatch.setattr(credentialctl, "_read_request",
                        lambda: "curl https://api.example.com/ -H 'Authorization: Bearer t'")
    with pytest.raises(ValueError, match="does not belong \\(only\\) to box box1"):
        credentialctl._save_interactive(tmp_path, "box1", ["box1.claude"])
    monkeypatch.setattr(credentialctl, "_read_request",
                        lambda: "curl https://new.example.com/ -H 'Authorization: Bearer t'")
    with pytest.raises(ValueError, match="Only identities of box box1"):
        credentialctl._save_interactive(tmp_path, "box1", ["box2.claude"])


def test_box_save_and_remove(monkeypatch, tmp_path):
    monkeypatch.setattr(credentialctl, "_read_request",
                        lambda: "curl https://api.example.com/ -H 'Authorization: Bearer t'")
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    monkeypatch.setattr(credentialctl, "_recreate_proxy", lambda: None)
    credentialctl._save_interactive(tmp_path, "box1", ["box1.claude"])
    assert credentialctl.box_profiles(tmp_path, "box1")["api.example.com"]["clients"] == ["box1.claude"]
    with pytest.raises(ValueError, match="Box box2"):
        credentialctl._remove(tmp_path, "api.example.com", "box2")
    credentialctl._remove(tmp_path, "api.example.com", "box1")
    assert credentialctl.box_profiles(tmp_path, "box1") == {}


def _session(monkeypatch, tmp_path, keys, curls):
    keys, curls, restarts = iter(keys), iter(curls), []
    monkeypatch.setattr(credentialctl.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(credentialctl.shutil, "which", lambda c: "/usr/bin/pbpaste")
    monkeypatch.setattr(credentialctl, "_key", lambda prompt, allowed: next(keys))
    monkeypatch.setattr(credentialctl, "_read_clipboard", lambda: next(curls))
    monkeypatch.setattr(credentialctl, "_recreate_proxy", lambda: restarts.append(True))
    credentialctl.box_session(tmp_path, "box1", ["box1.claude"])
    return restarts


def test_box_session_save_skip_and_error(monkeypatch, tmp_path, capsys):
    ok = "curl https://api.example.com/ -H 'Authorization: Bearer t' -b 'sid=1'"
    restarts = _session(monkeypatch, tmp_path,
                        ["enter", "enter",      # read, save (Enter = yes)
                         "enter", "n",          # read, skip
                         "enter",               # read: invalid
                         "q"],                  # quit
                        [ok, ok, "no curl"])
    out = capsys.readouterr().out
    assert restarts == [True]
    assert "headers   authorization, cookie" in out and "(replaces stored)" in out
    assert "✔ Saved" in out and "– Skipped" in out and "✗ Neither a cURL command nor a single token" in out
    assert "remove: abox cred rm --box box1 --host api.example.com" in out and "Done: 1 saved, 1 skipped" in out
    assert "Bearer t" not in out and "sid=1" not in out and "\x1b" not in out   # no colors without a terminal
    assert credentialctl.box_profiles(tmp_path, "box1")["api.example.com"]["headers"] == ["authorization", "cookie"]


def test_box_session_refuses_foreign_host(monkeypatch, tmp_path, capsys):
    credentialctl.save_profile(tmp_path, "api.example.com", ["box2.claude"], [], {"cookie": "x=1"})
    restarts = _session(monkeypatch, tmp_path, ["enter", "esc"],
                        ["curl https://api.example.com/ -H 'Authorization: Bearer t'"])
    assert restarts == [] and "another box or group" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("pasted", "expected"),
    [
        ("ol_api_AbC123xyz", "Bearer ol_api_AbC123xyz"),
        ("  ol_api_AbC123xyz\n", "Bearer ol_api_AbC123xyz"),
        ("\x1b[200~ol_api_AbC123xyz\x1b[201~", "Bearer ol_api_AbC123xyz"),
        ("Bearer eyJhbGciOi.eyJzdWIi.c2ln", "Bearer eyJhbGciOi.eyJzdWIi.c2ln"),
        ("token ghp_0123456789abcdef", "token ghp_0123456789abcdef"),
    ],
)
def test_parse_token_builds_authorization(pasted, expected):
    assert credentialctl._parse_token(pasted) == expected


@pytest.mark.parametrize(
    "pasted",
    ["", "short", "no curl", "two\nlines-of-token", "tok'en12345", "Basic dXNlcjpwYXNz", "Bearer a b c d e f"],
)
def test_parse_token_rejects_non_tokens(pasted):
    with pytest.raises(ValueError, match="Neither a cURL command nor a single token"):
        credentialctl._parse_token(pasted)


@pytest.mark.parametrize(
    ("given", "host"),
    [
        ("wiki.example.com", "wiki.example.com"),
        (" Wiki.Example.com. ", "wiki.example.com"),
        ("https://wiki.example.com/mcp?x=1", "wiki.example.com"),
        ("https://wiki.example.com:8443/", "wiki.example.com"),
    ],
)
def test_parse_host_accepts_host_or_https_url(given, host):
    assert credentialctl._parse_host(given) == host


@pytest.mark.parametrize(
    "given", ["", "http://wiki.example.com/mcp", "https://user:pw@wiki.example.com/", "wiki.example.com/mcp", "a b"]
)
def test_parse_host_rejects_invalid(given):
    with pytest.raises(ValueError):
        credentialctl._parse_host(given)


def test_parse_secret_asks_host_only_for_tokens():
    asked = []
    curl = "curl https://api.example.com/ -H 'Authorization: Bearer t'"
    assert credentialctl._parse_secret(curl, lambda: asked.append(1)) == (
        "api.example.com", {"authorization": "Bearer t"}, False)
    assert asked == []
    assert credentialctl._parse_secret("ol_api_AbC123xyz", lambda: "https://wiki.example.com/mcp") == (
        "wiki.example.com", {"authorization": "Bearer ol_api_AbC123xyz"}, True)


def test_read_clipboard_clears_it(monkeypatch):
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw.get("input")))
        return credentialctl.subprocess.CompletedProcess(cmd, 0, stdout="ol_api_AbC123xyz" if cmd == ["pbpaste"] else "")

    monkeypatch.setattr(credentialctl.subprocess, "run", run)
    assert credentialctl._read_clipboard() == "ol_api_AbC123xyz"
    assert calls == [(["pbpaste"], None), (["pbcopy"], "")]


def test_box_session_with_token_asks_host(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("builtins.input", lambda prompt="": "https://wiki.example.com/mcp")
    restarts = _session(monkeypatch, tmp_path, ["enter", "enter", "q"], ["ol_api_SeCrEt123456"])
    out = capsys.readouterr().out
    assert restarts == [True]
    assert "host      wiki.example.com" in out and "authorization (from token)" in out
    assert "clipboard read and cleared" in out and "SeCrEt" not in out
    profiles, _ = credentials.load_credentials(tmp_path / "credentials.json")
    assert profiles["wiki.example.com"].headers == {"authorization": "Bearer ol_api_SeCrEt123456"}
    assert profiles["wiki.example.com"].clients == frozenset({"box1.claude"})


def test_interactive_save_with_token(monkeypatch, tmp_path, capsys):
    inputs = iter(["wiki.example.com", "mcp-lab.inspector,mybox.pi", "", "y"])
    monkeypatch.setattr(credentialctl, "_read_request", lambda: "ol_api_SeCrEt123456")
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))
    monkeypatch.setattr(credentialctl, "_recreate_proxy", lambda: None)
    credentialctl._save_interactive(tmp_path)
    assert "SeCrEt" not in capsys.readouterr().out
    profiles, _ = credentials.load_credentials(tmp_path / "credentials.json")
    assert profiles["wiki.example.com"].clients == frozenset({"mcp-lab.inspector", "mybox.pi"})


def test_http_only_for_services_on_the_host():
    assert credentialctl._parse_host("http://host.containers.internal:8000/v1") == "host.containers.internal"
    assert credentialctl._parse_host("host.docker.internal") == "host.docker.internal"
    host, values = credentialctl._parse_curl(
        "curl http://host.containers.internal:8000/v1/models -H 'Authorization: Bearer omlx-key'")
    assert host == "host.containers.internal" and values == {"authorization": "Bearer omlx-key"}
    for url in ("http://wiki.example.com/mcp", "http://localhost:8000/"):
        with pytest.raises(ValueError, match="HTTP only for services on the host"):
            credentialctl._parse_host(url)
        with pytest.raises(ValueError, match="HTTP only for services on the host"):
            credentialctl._parse_curl(f"curl {url} -H 'Authorization: Bearer x'")
