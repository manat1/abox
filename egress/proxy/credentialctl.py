#!/usr/bin/env python3
"""Interactively save exact-host credentials from a pasted cURL request or a bare token."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import credentials

ROOT = Path(__file__).resolve().parent.parent
# Credential profiles: $ABOX_STATE/credentials (mounted read-only into the egress proxy as /config/credentials).
ABOX_STATE = Path(os.environ.get("ABOX_STATE") or Path.home() / ".local" / "state" / "abox")
DEFAULT_DIR = ABOX_STATE / "credentials"
_HEADERS = credentials.SUPPORTED_HEADERS
_NAME_RE = credentials.PROFILE_NAME_RE
_VALUE_OPTIONS = {
    "-A", "--user-agent", "-b", "--cookie", "-d", "--data", "--data-ascii",
    "--data-binary", "--data-raw", "--data-urlencode", "-e", "--referer",
    "-H", "--header", "-m", "--max-time", "-o", "--output",
    "-x", "--proxy", "-u", "--user", "-X", "--request", "--cacert", "--cert",
    "--key", "--connect-timeout", "--retry", "-w", "--write-out",
}


class ProxyRestartError(RuntimeError):
    pass


def _recreate_proxy() -> None:
    just = shutil.which("just")
    if just is None:
        raise ProxyRestartError("`just` wurde nicht gefunden.")
    try:
        # Output only on failure: the compose output says nothing useful otherwise.
        subprocess.run(
            [just, "--justfile", str(ROOT / "Justfile"), "recreate-proxy"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as e:
        tail = "\n".join(((e.stdout or "") + (e.stderr or "")).strip().splitlines()[-8:])
        raise ProxyRestartError("`just recreate-proxy` ist fehlgeschlagen." + (f"\n{tail}" if tail else "")) from None
    except OSError:
        raise ProxyRestartError("`just recreate-proxy` ist fehlgeschlagen.") from None


def _clean(text: str) -> str:
    """Removes bracketed-paste markers and carriage returns of a pasted text."""
    return text.replace("\x1b[200~", "").replace("\x1b[201~", "").replace("\r", "")


def _exact_host(host: str | None) -> str:
    try:
        host = (host or "").encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError:
        raise ValueError("Invalid host name.") from None
    if not credentials.HOST_RE.fullmatch(host):
        raise ValueError("Not a valid, exact DNS host name.")
    return host


def _parse_host(text: str) -> str:
    """Host for a token: an exact host name or an HTTPS URL, whose host is used (path and query are ignored)."""
    text = _clean(text).strip()
    if "://" not in text:
        return _exact_host(text)
    url = None
    try:
        url = urlsplit(text)
        host = url.hostname
        _ = url.port
    except ValueError:
        host = None
    if url is None or not host or url.username is not None or url.password is not None or not _secure_scheme(url.scheme, host):
        raise ValueError("The URL must be an absolute HTTPS URL without user/password (HTTP only for services on the host).")
    return _exact_host(host)


def _secure_scheme(scheme: str, host: str) -> bool:
    """HTTPS, or HTTP for a service on the proxy's host (credentials.LOCAL_HOSTS: the request stays on the machine)."""
    return scheme == "https" or (scheme == "http" and host.lower().rstrip(".") in credentials.LOCAL_HOSTS)


# A bare token (API key, personal access token): one line, characters of RFC 6750 b64token.
_TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/=-]{8,16000}")
# Schemes kept as given when the token is pasted with them ("Bearer <token>", "token <token>").
_TOKEN_SCHEMES = {"bearer", "token"}


def _is_curl(text: str) -> bool:
    words = _clean(text).split(maxsplit=1)
    return bool(words) and words[0] in {"curl", "curl.exe"}


def _parse_token(text: str) -> str:
    """The Authorization value for a pasted token: `Bearer <token>`, or the pasted `<scheme> <token>`."""
    text = _clean(text).strip()
    scheme, _, rest = text.partition(" ")
    if rest and scheme.lower() in _TOKEN_SCHEMES:
        token, value = rest.strip(), f"{scheme} {rest.strip()}"
    else:
        token, value = text, f"Bearer {text}"
    if not _TOKEN_RE.fullmatch(token):
        raise ValueError(
            "Neither a cURL command nor a single token "
            "(one line, letters, digits and . _ ~ + / = -, at least 8 characters)."
        )
    return value


def _parse_secret(text: str, ask_host) -> tuple[str, dict[str, str], bool]:
    """A pasted cURL command (host and headers from it) or a bare token (host from ask_host(), stored as
    Authorization). Returns host, header values and whether it was a token."""
    if _is_curl(text):
        host, values = _parse_curl(text)
        return host, values, False
    value = _parse_token(text)
    return _parse_host(ask_host()), {"authorization": value}, True


def _parse_curl(text: str) -> tuple[str, dict[str, str]]:
    text = _clean(text)
    try:
        args = shlex.split(text, comments=False, posix=True)
    except ValueError:
        raise ValueError("The cURL command has unclosed quotes.") from None
    if not args or args[0] not in {"curl", "curl.exe"}:
        raise ValueError("Not a cURL command (it must start with curl).")

    headers: list[tuple[str, str]] = []
    urls: list[str] = []
    i = 1
    while i < len(args):
        arg = args[i]
        content = None
        if arg in {"-H", "--header", "-b", "--cookie"}:
            if i + 1 >= len(args):
                raise ValueError(f"Value missing after {arg}.")
            i += 1
            content = args[i] if arg in {"-H", "--header"} else f"Cookie: {args[i]}"
            if arg in {"-b", "--cookie"} and content[8:].startswith("@"):
                raise ValueError("Cookie file references are not supported; copy the header value instead.")
        elif arg.startswith("--header="):
            content = arg[len("--header="):]
        elif arg.startswith("--cookie="):
            value = arg[len("--cookie="):]
            if value.startswith("@"):
                raise ValueError("Cookie file references are not supported; copy the header value instead.")
            content = f"Cookie: {value}"
        elif arg.startswith("-H") and len(arg) > 2:
            content = arg[2:]
        elif arg.startswith("-b") and len(arg) > 2:
            value = arg[2:]
            if value.startswith("@"):
                raise ValueError("Cookie file references are not supported; copy the header value instead.")
            content = f"Cookie: {value}"
        elif arg == "--url":
            if i + 1 >= len(args):
                raise ValueError("URL missing after --url.")
            i += 1
            urls.append(args[i])
        elif arg.startswith("--url="):
            urls.append(arg[len("--url="):])
        elif arg in _VALUE_OPTIONS:
            if i + 1 >= len(args):
                raise ValueError(f"Value missing after {arg}.")
            i += 1
        elif not arg.startswith("-") and "://" in arg:
            urls.append(arg)

        if content is not None:
            name, sep, value = content.partition(":")
            if sep and name.strip().lower() in _HEADERS:
                value = value.strip()
                if not value:
                    raise ValueError(f"Empty {name.strip()} header.")
                headers.append((name.strip().lower(), value))
        i += 1

    if len(urls) != 1:
        raise ValueError("The cURL command must contain exactly one target URL.")
    url = None
    try:
        url = urlsplit(urls[0])
        host = url.hostname
        _ = url.port
    except ValueError:
        host = None
    if (
        url is None or not host or url.username is not None
        or url.password is not None or not _secure_scheme(url.scheme, host)
    ):
        raise ValueError("The target URL must be an absolute HTTPS URL without user/password (HTTP only for services on the host).")
    try:
        host = _exact_host(host)
    except ValueError:
        raise ValueError("The target URL must contain a valid, exact DNS host name.") from None

    found: dict[str, str] = {}
    for name, value in headers:
        if name in found:
            raise ValueError(f"More than one {name} header.")
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError(f"The {name} header contains an invalid control character.")
        found[name] = value
    if not found:
        raise ValueError("No Authorization or Cookie header found.")
    return host, found


def _parse_names(value: str, label: str) -> list[str]:
    names = [item.strip() for item in value.split(",") if item.strip()]
    if any(not _NAME_RE.fullmatch(item) for item in names):
        raise ValueError(f"{label}: Namen dürfen Buchstaben, Ziffern, Punkt, Unterstrich und Bindestrich enthalten.")
    if len(names) != len(set(names)):
        raise ValueError(f"{label}: doppelte Namen sind nicht erlaubt.")
    return names


def _read_paste() -> str:
    if not sys.stdin.isatty():
        raise ValueError("Bitte in einem interaktiven Terminal starten (abox cred add --box <box>).")
    print("  paste the cURL or token (hidden; ends after the last line without \\, or a line END)")
    import termios

    fd = sys.stdin.fileno()
    old_attrs = termios.tcgetattr(fd)
    new_attrs = list(old_attrs)
    new_attrs[3] &= ~termios.ECHO
    termios.tcsetattr(fd, termios.TCSADRAIN, new_attrs)
    lines: list[str] = []
    try:
        while True:
            line = sys.stdin.readline()
            if line == "":
                raise ValueError("Eingabe wurde vor END beendet.")
            line = line.rstrip("\r\n")
            if line == "END":
                break
            if not line.strip() and not lines:
                continue
            lines.append(line)
            if not line.rstrip().endswith("\\"):
                break
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
    return "\n".join(lines)


def _read_clipboard() -> str:
    """Reads the clipboard and clears it right away: it holds a secret (cURL with headers, or a token)."""
    try:
        text = subprocess.run(["pbpaste"], check=True, capture_output=True, text=True).stdout
    except (OSError, subprocess.CalledProcessError):
        raise ValueError("Could not read the clipboard.") from None
    try:
        subprocess.run(["pbcopy"], input="", check=True, capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError):
        print("warning: could not clear the clipboard; clear it yourself (pbcopy </dev/null)", file=sys.stderr)
    return text


def _key(prompt: str, allowed: set[str]) -> str:
    """Reads one key without Enter: "enter", "esc" or the character. Other keys are ignored."""
    import termios
    import tty
    import select
    print(prompt, end="", flush=True)
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        while True:
            ch = os.read(fd, 1).decode(errors="ignore")
            if ch == "\x1b":
                if select.select([fd], [], [], 0.05)[0]:
                    os.read(fd, 16)  # escape sequence (arrow key etc.), not a bare ESC
                    continue
                key = "esc"
            elif ch in ("\r", "\n"):
                key = "enter"
            else:
                key = ch
            if key in allowed:
                print()
                return key
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _read_request() -> str:
    if shutil.which("pbpaste"):
        choice = input("cURL oder Token: 1) Zwischenablage lesen (empfohlen, wird geleert)  2) Hier einfügen [1]: ").strip() or "1"
        if choice == "1":
            return _read_clipboard()
        if choice == "2":
            return _read_paste()
        raise ValueError("Bitte 1 oder 2 eingeben.")
    return _read_paste()


def _atomic_write(path: Path, data: bytes) -> None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"Ungültiges Secret-Ziel: {path.name}")
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


def _load_profiles(directory: Path) -> dict:
    config = directory / "credentials.json"
    if not config.exists():
        return {}
    credentials.load_credentials(config)
    raw = json.loads(config.read_text(encoding="utf-8"))
    return raw["profiles"]


def save_profile(directory: Path, host: str, clients: list[str], groups: list[str], values: dict[str, str]) -> None:
    if not credentials.HOST_RE.fullmatch(host) or credentials.normalize_host(host) != host:
        raise ValueError("Credential-Profile benötigen einen exakten, normalisierten Hostnamen.")
    if not clients and not groups:
        raise ValueError("Mindestens eine Client-ID oder Gruppe muss freigegeben werden.")
    if any(not _NAME_RE.fullmatch(name) for name in [*clients, *groups]):
        raise ValueError("Ungültige Client-ID oder Gruppe.")
    if not values or set(values) - _HEADERS:
        raise ValueError("Es dürfen nur Authorization- und Cookie-Header gespeichert werden.")
    if any(
        not value or len(value.encode("utf-8")) > 16_384
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        for value in values.values()
    ):
        raise ValueError("Credential-Werte müssen einzeilig und höchstens 16384 Bytes lang sein.")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Credential-Verzeichnis muss ein echtes Verzeichnis sein.")
    os.chmod(directory, 0o700)
    config = directory / "credentials.json"
    profiles = _load_profiles(directory)
    existing = profiles.get(host, {})
    merged_headers = set(existing.get("headers", [])) | set(values)
    for header, value in values.items():
        path = directory / f"{host}-{header}-credential"
        _atomic_write(path, value.encode("utf-8"))
    profiles[host] = {
        "clients": sorted(clients),
        "groups": sorted(groups),
        "headers": sorted(merged_headers),
    }
    _atomic_write(config, (json.dumps({"profiles": profiles}, indent=2, sort_keys=True) + "\n").encode())


def remove_profile(directory: Path, host: str) -> None:
    config = directory / "credentials.json"
    profiles = _load_profiles(directory)
    profile = profiles.pop(host, None)
    if profile is None:
        raise ValueError(f"Kein Credential-Profil für {host!r} gefunden.")
    _atomic_write(config, (json.dumps({"profiles": profiles}, indent=2, sort_keys=True) + "\n").encode())
    for header in profile["headers"]:
        path = directory / f"{host}-{header}-credential"
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            path.unlink()


def owned_by(profile: dict, box: str) -> bool:
    """A profile belongs to a box if it is granted only to identities of that box (<box>.<suffix>)."""
    clients = profile.get("clients", [])
    return bool(clients) and not profile.get("groups") and all(c.startswith(box + ".") for c in clients)


def box_profiles(directory: Path, box: str) -> dict:
    return {h: p for h, p in _load_profiles(directory).items() if owned_by(p, box)}


def _save_interactive(directory: Path, box: str | None = None, box_clients: list[str] | None = None) -> None:
    text = _read_request()
    host, values, token = _parse_secret(text, lambda: input("Token erkannt. Host oder URL dafür: "))
    del text
    profiles = _load_profiles(directory)
    current = profiles.get(host, {})
    print(f"Host: {host}")
    print(f"Gefundene Header: {', '.join(sorted(values))}" + (" (aus Token)" if token else ""))
    if box is not None:
        # Box mode: granted to the given identities of the box, no free choice of clients/groups.
        if current and not owned_by(current, box):
            raise ValueError(f"{host} hat bereits ein Credential-Profil, das nicht (nur) zur Box {box} gehört.")
        clients = list(box_clients or [])
        if not clients or any(not c.startswith(box + ".") for c in clients):
            raise ValueError(f"Freigabe nur für Identitäten der Box {box} (<box>.<name>).")
        print(f"Freigabe: {', '.join(clients)}")
        _confirm_and_save(directory, host, clients, [], values, bool(current))
        return
    if current:
        print(f"Aktuelle Freigabe: Clients {current['clients'] or '—'}, Gruppen {current['groups'] or '—'}")
    default_clients = ",".join(current.get("clients", []))
    default_groups = ",".join(current.get("groups", []))
    client_input = input(f"Freigegebene Client-IDs [{default_clients}] (- zum Leeren): ").strip()
    group_input = input(f"Freigegebene Gruppen [{default_groups}] (- zum Leeren): ").strip()
    clients = _parse_names(
        default_clients if not client_input else ("" if client_input == "-" else client_input),
        "Client-IDs",
    )
    groups = _parse_names(
        default_groups if not group_input else ("" if group_input == "-" else group_input),
        "Gruppen",
    )
    if not clients and not groups:
        raise ValueError("Mindestens eine Client-ID oder Gruppe muss freigegeben werden.")
    _confirm_and_save(directory, host, clients, groups, values, bool(current))


def _confirm_and_save(directory: Path, host: str, clients: list[str], groups: list[str], values: dict[str, str],
                      replace: bool) -> None:
    prompt = "Gespeicherte Werte ersetzen" if replace else "Credentials speichern"
    if input(f"{prompt} für {host}? [y/N]: ").strip().lower() not in {"y", "yes", "j", "ja"}:
        print("Abgebrochen; gespeicherte Credentials blieben unverändert.")
        return
    save_profile(directory, host, clients, groups, values)
    try:
        _recreate_proxy()
    except ProxyRestartError as e:
        raise ProxyRestartError(
            f"Credentials für {host} wurden gespeichert, aber der Proxy konnte nicht neu gestartet werden: "
            f"{e} Bitte `just recreate-proxy` erneut ausführen."
        ) from None
    print(f"Credentials für {host} lokal gespeichert (Dateirechte 600).")
    print("Der egress-proxy wurde neu gestartet.")


class _Style:
    """ANSI styles for the interactive session; empty when stdout is no terminal or NO_COLOR is set."""

    def __init__(self) -> None:
        on = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        c = (lambda code: f"\x1b[{code}m" if on else "")
        self.on, self.off = on, c("0")
        self.dim, self.bold, self.cyan = c("2"), c("1"), c("36")
        self.green, self.red, self.yellow = c("32"), c("31"), c("33")

    def terminal(self, title: str) -> None:
        """Clears the screen and sets the window title (the previous title is saved on the title stack)."""
        if self.on:
            print(f"\x1b[22;0t\x1b]0;{title}\x07\x1b[H\x1b[2J", end="", flush=True)

    def restore(self) -> None:
        if self.on:
            print("\x1b[23;0t", end="", flush=True)


def box_session(directory: Path, box: str, clients: list[str]) -> None:
    """abox cred add: per cURL command or token show what will be stored, save on Enter, start over until q/Esc."""
    if not clients or any(not c.startswith(box + ".") for c in clients):
        raise ValueError(f"Only identities of box {box} can be granted (<box>.<name>).")
    if not sys.stdin.isatty():
        raise ValueError("Needs an interactive terminal (abox cred add --box <box>).")
    st = _Style()
    clipboard = shutil.which("pbpaste") is not None
    grant = ", ".join(clients)
    saved = skipped = 0
    st.terminal(f"abox cred add --box {box}")
    try:
        print(f"{st.bold}Credentials for box {box}{st.off} {st.dim}→{st.off} {grant}")
        step = 0
        while True:
            step += 1
            print(f"\n{st.dim}── cURL or token {step} {'─' * 39}{st.off}")
            if clipboard:
                key = _key(f"{st.cyan}?{st.off} {st.bold}Copy a cURL or a token, then press Enter{st.off}  "
                           f"{st.dim}(p paste · q quit){st.off} ", {"enter", "p", "q", "esc"})
            else:
                key = _key(f"{st.cyan}?{st.off} {st.bold}Press Enter to paste a cURL or a token{st.off}  "
                           f"{st.dim}(q quit){st.off} ", {"enter", "q", "esc"})
                key = "p" if key == "enter" else key
            if key in ("q", "esc"):
                break
            try:
                if key == "enter":
                    text = _read_clipboard()
                    print(f"  {st.dim}clipboard read and cleared{st.off}")
                else:
                    text = _read_paste()
                host, values, token = _parse_secret(
                    text, lambda: input(f"{st.cyan}?{st.off} {st.bold}Token: host or URL{st.off} ")
                )
                del text
                current = _load_profiles(directory).get(host, {})
                if current and not owned_by(current, box):
                    raise ValueError(f"{host} has a credential profile of another box or group")
            except ValueError as e:
                print(f"{st.red}✗ {str(e).rstrip('.')}{st.off}")
                continue
            kinds = ", ".join(sorted(values)) + (" (from token)" if token else "")
            print(f"  {st.dim}host{st.off}      {host}")
            print(f"  {st.dim}headers{st.off}   {kinds}" + (f"   {st.yellow}(replaces stored){st.off}" if current else ""))
            print(f"  {st.dim}grant{st.off}     {grant}")
            if _key(f"{st.cyan}?{st.off} {st.bold}Save and restart proxy?{st.off} {st.dim}[Y/n]{st.off} ",
                    {"enter", "y", "Y", "n", "N", "esc"}) in ("n", "N", "esc"):
                print(f"{st.yellow}– Skipped{st.off}")
                skipped += 1
                continue
            save_profile(directory, host, clients, [], values)
            saved += 1
            try:
                _recreate_proxy()
            except ProxyRestartError as e:
                print(f"{st.red}✗ Saved, but the proxy restart failed: {e}{st.off}")
                print(f"  {st.dim}retry: cd egress && just recreate-proxy{st.off}")
                continue
            print(f"{st.green}✔ Saved · proxy restarted{st.off}")
            print(f"  {st.dim}remove: abox cred rm --box {box} --host {host}{st.off}")
        print(f"\nDone: {saved} saved, {skipped} skipped")
    finally:
        st.restore()


def _remove(directory: Path, host: str, box: str | None) -> None:
    if box is not None and host not in box_profiles(directory, box):
        raise ValueError(f"Kein Credential-Profil der Box {box} für {host!r}.")
    remove_profile(directory, host)
    try:
        _recreate_proxy()
    except ProxyRestartError as e:
        raise ProxyRestartError(
            f"Credential-Profil für {host} wurde entfernt, aber der Proxy konnte nicht neu "
            f"gestartet werden: {e} Bitte `just recreate-proxy` erneut ausführen."
        ) from None
    print(f"Credential-Profil für {host} entfernt; egress-proxy neu gestartet.")


def _list(directory: Path, box: str | None) -> None:
    profiles = box_profiles(directory, box) if box is not None else _load_profiles(directory)
    if not profiles:
        print("keine Credential-Profile" + (f" der Box {box}" if box else ""))
        return
    for host, p in sorted(profiles.items()):
        grants = ", ".join([*p.get("clients", []), *(f"group:{g}" for g in p.get("groups", []))])
        print(f"{host:<40} {', '.join(p.get('headers', [])):<22} {grants}")


USAGE = """Verwendung:
  credentialctl.py                                   interaktiv (Clients/Gruppen frei wählbar)
  credentialctl.py add --box <box> --clients <c,…>   aus cURL, nur für Identitäten der Box
  credentialctl.py list [--box <box>]                Profile (Hosts, Header-Arten, Freigaben; keine Werte)
  credentialctl.py remove <host> [--box <box>]"""


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    box = None
    clients: list[str] = []
    rest: list[str] = []
    try:
        while args:
            a = args.pop(0)
            if a in {"--box", "--clients"} and args:
                v = args.pop(0)
                if a == "--box":
                    if not _NAME_RE.fullmatch(v):
                        raise ValueError(f"Ungültiger Box-Name {v!r}.")
                    box = v
                else:
                    clients = _parse_names(v, "Clients")
            else:
                rest.append(a)
        if rest == ["add"] and box is not None:
            box_session(DEFAULT_DIR, box, clients)
            return 0
        if rest == ["list"]:
            _list(DEFAULT_DIR, box)
            return 0
        if len(rest) == 2 and rest[0] == "remove":
            _remove(DEFAULT_DIR, rest[1], box)
            return 0
        if rest or box is not None or clients:
            print(USAGE, file=sys.stderr)
            return 2
        while True:
            _save_interactive(DEFAULT_DIR)
            if input("Weiteres Profil bearbeiten? [y/N]: ").strip().lower() not in {"y", "yes", "j", "ja"}:
                break
        return 0
    except ProxyRestartError as e:
        print(f"Fehler: {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        print(f"Fehler: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print()
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
