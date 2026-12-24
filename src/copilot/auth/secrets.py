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


def save_client(creds: ClientCredentials) -> None:
    payload = json.dumps({"client_id": creds.client_id, "secrets": creds.secrets})
    keyring.set_password(SERVICE, _CLIENT_KEY, payload)


def load_client() -> ClientCredentials:
    raw = keyring.get_password(SERVICE, _CLIENT_KEY)
    if not raw:
        raise MissingSecretError("no Zoho API client configured. Run: copilot client set")
    data = json.loads(raw)
    return ClientCredentials(client_id=data["client_id"], secrets=dict(data.get("secrets", {})))


def _delete(name: str) -> None:
    with contextlib.suppress(keyring.errors.PasswordDeleteError):
        keyring.delete_password(SERVICE, name)


def save_read_token(slug: str, token: str) -> None:
    keyring.set_password(SERVICE, f"org:{slug}:read", token)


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
    keyring.set_password(SERVICE, f"app:{slug}:read", token)


def load_app_token(slug: str) -> str:
    token = keyring.get_password(SERVICE, f"app:{slug}:read")
    if not token:
        raise MissingSecretError(f"no token for {slug!r}. Connect it again: copilot connect-app")
    return token


def delete_app_token(slug: str) -> None:
    _delete(f"app:{slug}:read")
    _delete(f"app:{slug}:write")


def save_sealed_app_write_token(slug: str, sealed: str) -> None:
    keyring.set_password(SERVICE, f"app:{slug}:write", sealed)


def load_sealed_app_write_token(slug: str) -> str | None:
    """ENCRYPTED. Only copilot.apps.write can make use of it."""
    return keyring.get_password(SERVICE, f"app:{slug}:write")


def save_sealed_write_token(slug: str, sealed: str) -> None:
    keyring.set_password(SERVICE, f"org:{slug}:write", sealed)


def load_sealed_write_token(slug: str) -> str | None:
    """The ENCRYPTED write token. Only copilot.orgs.write_access can make use of it."""
    return keyring.get_password(SERVICE, f"org:{slug}:write")


def load_legacy_token(slug: str) -> str | None:
    return keyring.get_password(SERVICE, f"org:{slug}:refresh")


def delete_legacy_token(slug: str) -> None:
    _delete(f"org:{slug}:refresh")


def delete_org_tokens(slug: str) -> None:
    for kind in ("read", "write", "refresh"):
        _delete(f"org:{slug}:{kind}")
