"""Secret storage in the OS keychain (Windows Credential Manager / macOS Keychain / Secret Service).

Nothing in this module ever writes a secret to disk or logs it.

Keychain layout (service = SERVICE):
    "client"              -> JSON {"client_id": str, "secrets": {dc_key: client_secret}}
    "org:<slug>:read"     -> refresh token limited to READ scopes. All the MCP server can load.
    "org:<slug>:write"    -> refresh token with write scopes, encrypted with the human's key
                             (copilot.auth.keys). Useless without the passphrase.
    "app:<slug>:read"     -> refresh token for Zoho Creator or Books, READ scopes only
    "approval-key"        -> the human's key record (copilot.auth.keys)
    "org:<slug>:refresh"  -> LEGACY: one token for everything. Never loaded, only cleaned up.

Zoho issues one client id, but a different client secret per data centre
(once multi-DC is enabled in the API console), hence the per-DC map.
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass, field

import keyring
import keyring.errors

SERVICE = "zoho-implementer-copilot"
_CLIENT_KEY = "client"


class MissingSecretError(LookupError):
    pass


@dataclass
class ClientCredentials:
    client_id: str
    secrets: dict[str, str] = field(default_factory=dict)

    def secret_for(self, dc_key: str) -> str:
        try:
            return self.secrets[dc_key]
        except KeyError:
            raise MissingSecretError(
                f"no client secret stored for data centre {dc_key!r}. "
                f"Run: copilot client set --dc {dc_key}"
            ) from None

    def __repr__(self) -> str:  # never print secrets by accident
        return f"ClientCredentials(client_id={self.client_id!r}, dcs={sorted(self.secrets)})"


def _refuse_in_tests() -> None:
    """A test that runs without tests/conftest.py would replace real tokens with made-up ones."""
    real = type(keyring.get_keyring()).__module__.startswith(("keyring.", "keyrings."))
    if real and "PYTEST_CURRENT_TEST" in os.environ:
        raise RuntimeError(
            "a test tried to change the real keychain. tests/conftest.py replaces it"
        )


def put(name: str, value: str) -> None:
    """The only place that writes into the keychain."""
    _refuse_in_tests()
    keyring.set_password(SERVICE, name, value)


def drop(name: str) -> None:
    """The only place that deletes from it."""
    _refuse_in_tests()
    with contextlib.suppress(keyring.errors.PasswordDeleteError):
        keyring.delete_password(SERVICE, name)


def save_client(creds: ClientCredentials) -> None:
    payload = json.dumps({"client_id": creds.client_id, "secrets": creds.secrets})
    put(_CLIENT_KEY, payload)


def load_client() -> ClientCredentials:
    raw = keyring.get_password(SERVICE, _CLIENT_KEY)
    if not raw:
        raise MissingSecretError("no Zoho API client configured. Run: copilot client set")
    data = json.loads(raw)
    return ClientCredentials(client_id=data["client_id"], secrets=dict(data.get("secrets", {})))


def save_read_token(slug: str, token: str) -> None:
    put(f"org:{slug}:read", token)


def load_read_token(slug: str) -> str:
    token = keyring.get_password(SERVICE, f"org:{slug}:read")
    if token:
        return token
    if load_legacy_token(slug):
        raise MissingSecretError(
            f"org {slug!r} was connected by an older version that kept one token for reading and "
            "writing. Reconnect it, so reading uses a read-only token: "
            f"copilot connect --name ... --slug {slug} --env ..."
        )
    raise MissingSecretError(f"no read token for org {slug!r}. Reconnect with: copilot connect")


def save_app_token(slug: str, token: str) -> None:
    put(f"app:{slug}:read", token)


def load_app_token(slug: str) -> str:
    token = keyring.get_password(SERVICE, f"app:{slug}:read")
    if not token:
        raise MissingSecretError(f"no token for {slug!r}. Connect it again: copilot connect-app")
    return token


def delete_app_token(slug: str) -> None:
    drop(f"app:{slug}:read")
    drop(f"app:{slug}:write")


def save_sealed_app_write_token(slug: str, sealed: str) -> None:
    put(f"app:{slug}:write", sealed)


def load_sealed_app_write_token(slug: str) -> str | None:
    """ENCRYPTED. Only copilot.apps.write can make use of it."""
    return keyring.get_password(SERVICE, f"app:{slug}:write")


def save_sealed_write_token(slug: str, sealed: str) -> None:
    put(f"org:{slug}:write", sealed)


def load_sealed_write_token(slug: str) -> str | None:
    """The ENCRYPTED write token. Only copilot.orgs.write_access can make use of it."""
    return keyring.get_password(SERVICE, f"org:{slug}:write")


def load_legacy_token(slug: str) -> str | None:
    return keyring.get_password(SERVICE, f"org:{slug}:refresh")


def delete_legacy_token(slug: str) -> None:
    drop(f"org:{slug}:refresh")


def delete_org_tokens(slug: str) -> None:
    for kind in ("read", "write", "refresh"):
        drop(f"org:{slug}:{kind}")
