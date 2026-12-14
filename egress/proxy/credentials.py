"""Load host-scoped credentials from local files without exposing them in policy or logs."""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HOST_RE = re.compile(
    r"^(?:localhost|[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*)$"
)
PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SUPPORTED_HEADERS = frozenset({"authorization", "cookie"})
# Services on the proxy's own host (e.g. a local model server): the only targets that may get credentials over
# plain HTTP, which does not leave the machine. Default of the addon option egress_local_hosts.
LOCAL_HOSTS = ("host.containers.internal", "host.docker.internal")
_MAX_CREDENTIAL_BYTES = 16_384


class CredentialError(ValueError):
    pass


@dataclass(frozen=True)
class CredentialProfile:
    host: str
    clients: frozenset[str]
    groups: frozenset[str]
    headers: dict[str, str]

    def authorizes(self, client: str, groups: frozenset[str], host: str) -> bool:
        return (
            self.host == normalize_host(host)
            and (client in self.clients or not self.groups.isdisjoint(groups))
        )


def credential_kinds(headers: dict[str, str]) -> tuple[str, ...]:
    kinds = []
    if "authorization" in headers:
        scheme = headers["authorization"].split(maxsplit=1)[0].lower()
        kinds.append("token" if scheme in {"bearer", "token"} else "authorization")
    if "cookie" in headers:
        kinds.append("cookie")
    return tuple(kinds)


def normalize_host(host: str) -> str:
    return host.rstrip(".").lower()


def _validate_names(value: Any, label: str, *, required: bool = False) -> frozenset[str]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not PROFILE_NAME_RE.fullmatch(item) for item in value
    ):
        raise CredentialError(f"credentials: {label} must be a list of valid names")
    names = frozenset(value)
    if required and not names:
        raise CredentialError("credentials: each profile must list clients and/or groups")
    return names


def _read_secret(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise CredentialError(f"credentials: secret must be a regular, non-symlink file: {path.name}")
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise CredentialError(f"credentials: secret file permissions must be 600: {path.name}")
    raw = path.read_bytes()
    if not raw or len(raw) > _MAX_CREDENTIAL_BYTES:
        raise CredentialError(f"credentials: secret must be between 1 and {_MAX_CREDENTIAL_BYTES} bytes")
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise CredentialError(f"credentials: secret is not valid UTF-8: {path.name}") from None
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise CredentialError(f"credentials: secret contains a control character: {path.name}")
    return value


def load_credentials(path: str | os.PathLike[str]) -> tuple[dict[str, CredentialProfile], list[str]]:
    config_path = Path(path)
    watched = [str(config_path)]
    if not config_path.exists():
        return {}, watched
    if config_path.is_symlink() or not config_path.is_file():
        raise CredentialError("credentials: configuration must be a regular, non-symlink file")

    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise CredentialError(f"credentials: cannot read configuration: {e}") from None
    if not isinstance(data, dict) or set(data) != {"profiles"} or not isinstance(data["profiles"], dict):
        raise CredentialError("credentials: configuration must contain only a 'profiles' mapping")

    profiles: dict[str, CredentialProfile] = {}
    secret_dir = config_path.parent.resolve()
    for host, spec in data["profiles"].items():
        if not isinstance(host, str) or not HOST_RE.fullmatch(host) or normalize_host(host) != host:
            raise CredentialError(f"credentials: invalid exact host {host!r}")
        if not isinstance(spec, dict) or set(spec) != {"clients", "groups", "headers"}:
            raise CredentialError(f"credentials: profile for {host!r} has invalid fields")
        clients = _validate_names(spec["clients"], f"{host}.clients")
        groups = _validate_names(spec["groups"], f"{host}.groups")
        if not clients and not groups:
            raise CredentialError(f"credentials: profile for {host!r} must list clients and/or groups")
        headers = spec["headers"]
        if not isinstance(headers, list) or not headers or any(h not in SUPPORTED_HEADERS for h in headers):
            raise CredentialError(f"credentials: profile for {host!r} headers must contain authorization and/or cookie")
        if len(set(headers)) != len(headers):
            raise CredentialError(f"credentials: profile for {host!r} has duplicate headers")

        values: dict[str, str] = {}
        for header in headers:
            secret_path = config_path.parent / f"{host}-{header}-credential"
            if secret_path.resolve().parent != secret_dir:
                raise CredentialError(f"credentials: secret path for {host!r} escapes its directory")
            values[header] = _read_secret(secret_path)
            watched.append(str(secret_path))
        profiles[host] = CredentialProfile(host, clients, groups, values)
    return profiles, watched
