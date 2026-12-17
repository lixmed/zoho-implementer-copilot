"""The human, in tests: a real approval key with a known passphrase, used through the same
functions the CLI uses. Nothing here exists in the shipped package."""

from copilot.auth import console, keys, secrets
from copilot.auth.oauth import LEVEL1_SCOPES
from copilot.changes import apply as ap
from copilot.orgs.registry import OrgProfile, OrgRegistry
from copilot.orgs.write_access import save_write_token
from copilot.planner import store

PASSPHRASE = "correct horse battery"


def unlock() -> keys.UnlockedKey:
    if not keys.exists():
        return keys.create(PASSPHRASE, scrypt_n=16)  # cheap KDF: these are tests
    return keys.unlock(PASSPHRASE)


def connect_org(slug, api_domain, accounts, write_scopes, environment="test") -> OrgProfile:
    """What `copilot connect --allow-writes` leaves behind: two tokens, one of them encrypted."""
    org = OrgProfile(
        slug=slug, name="Dev", environment=environment, dc="us", accounts_server=accounts,
        api_domain=api_domain, scopes=list(LEVEL1_SCOPES), write_scopes=list(write_scopes),
    )  # fmt: skip
    secrets.save_read_token(slug, "read-rt")
    save_write_token(org, "write-rt", unlock())
    OrgRegistry().upsert(org)
    return org


def approve(project, version, note=None):
    return store.approve(project, store.prepare_approval(project, version, note), unlock())


def apply(project):
    return ap.apply(project, lambda _: True, lambda _: False, unlock)


def at_console(monkeypatch, line="", secret=PASSPHRASE) -> None:
    """Somebody sits at the console, types `line` at questions and `secret` at hidden ones."""
    monkeypatch.setattr(console, "require", lambda: None)
    monkeypatch.setattr(console, "show", lambda text: None)
    monkeypatch.setattr(console, "read_line", lambda prompt: line)
    monkeypatch.setattr(console, "read_secret", lambda prompt: secret)
