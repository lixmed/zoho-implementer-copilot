"""Everything that turns the human's unlocked key into write access to one org.

Kept apart from copilot.orgs.session (the read path the MCP server uses): every function here
takes an UnlockedKey, so write credentials cannot be reached without the passphrase.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx

from copilot.audit.log import AuditLog
from copilot.auth import secrets
from copilot.auth.keys import UnlockedKey
from copilot.auth.oauth import TokenManager
from copilot.orgs.registry import OrgProfile
from copilot.zoho.write import ZohoWriteClient, require_writable

Unlock = Callable[[], UnlockedKey]  # asks the human when, and only when, a write is about to happen


def binding(org: OrgProfile, purpose: str) -> bytes:
    """What a sealed credential is tied to. orgs.json is an ordinary file, so without this an
    edit there could relabel a production org as a test org, or send the token to another host."""
    return json.dumps({
        "purpose": purpose, "slug": org.slug, "org_id": org.zoho_org_id, "dc": org.dc,
        "environment": org.environment, "accounts_server": org.accounts_server,
        "api_domain": org.api_domain,
    }, sort_keys=True).encode()  # fmt: skip


def _token_binding(org: OrgProfile) -> bytes:
    return binding(org, "write-token:" + ",".join(sorted(org.write_scopes)))


def save_write_token(org: OrgProfile, token: str, key: UnlockedKey) -> None:
    require_writable(org)
    secrets.save_sealed_write_token(org.slug, key.seal(token, _token_binding(org)))


def load_write_token(org: OrgProfile, key: UnlockedKey) -> str:
    sealed = secrets.load_sealed_write_token(org.slug)
    if not sealed:
        raise secrets.MissingSecretError(
            f"org {org.slug!r} has no write access. Reconnect with: copilot connect "
            f"--name '{org.name}' --slug {org.slug} --env {org.environment} --allow-writes"
        )
    return key.open(sealed, _token_binding(org))


def open_write_client(
    org: OrgProfile,
    key: UnlockedKey,
    http: httpx.Client | None = None,
    audit: AuditLog | None = None,
    project: str | None = None,
    plan_version: int | None = None,
) -> ZohoWriteClient:
    require_writable(org)
    creds = secrets.load_client()
    tokens = TokenManager(
        http=http or httpx.Client(timeout=30.0),
        accounts_server=org.accounts_server,
        client_id=creds.client_id,
        client_secret=creds.secret_for(org.dc),
        refresh_token=load_write_token(org, key),
    )
    return ZohoWriteClient(
        org, tokens, audit or AuditLog(), http=http, project=project, plan_version=plan_version
    )
