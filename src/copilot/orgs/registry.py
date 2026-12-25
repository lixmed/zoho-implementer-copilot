"""Org registry: one profile per connected Zoho org. Contains NO secrets.

Stored as JSON in the user data dir (override with COPILOT_HOME, e.g. for tests).
"""

from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import platformdirs
from pydantic import BaseModel, Field

Environment = Literal["production", "sandbox", "developer", "test"]
# The only environments anything may write to. An allowlist: whatever is not here is refused.
WRITABLE_ENVS = ("developer", "sandbox", "test")
# In place of an org, for a project that uses other Zoho apps but not CRM. slugify never makes these.
NO_CRM, NO_CRM_LIVE = "_apps", "_apps_live"


def shown(org: str | None) -> str:
    names = {NO_CRM: "the connected apps", NO_CRM_LIVE: "the connected live apps"}
    return names.get(org, org or "-")


class OrgProfile(BaseModel):
    slug: str
    name: str
    environment: Environment
    dc: str
    accounts_server: str
    api_domain: str
    scopes: list[str]  # of the read token
    write_scopes: list[str] = Field(default_factory=list)  # of the separate, encrypted write token
    zoho_org_id: str | None = None
    edition: str | None = None
    connected_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RegistryFile(BaseModel):
    version: int = 1
    orgs: dict[str, OrgProfile] = Field(default_factory=dict)


class OrgNotFoundError(LookupError):
    pass


def home_dir() -> Path:
    override = os.environ.get("COPILOT_HOME")
    if not override and "PYTEST_CURRENT_TEST" in os.environ:
        raise RuntimeError(
            "a test tried to use the real data folder. tests/conftest.py sets another"
        )
    path = Path(override) if override else Path(platformdirs.user_data_dir("zoho-copilot", False))
    path.mkdir(parents=True, exist_ok=True)
    return path


# Arabic letters by sound, only so that "طلبات العميل" and "محضر الاجتماع" get different slugs
_ARABIC = str.maketrans({
    **dict(zip("ابتثجحخدذرزسشصضطظعغفقكلمنهويىةءأإآؤئ", ["a", "b", "t", "th", "j", "h", "kh", "d", "dh", "r", "z", "s", "sh", "s", "d", "t", "z", "a", "gh", "f", "q", "k", "l", "m", "n", "h", "w", "y", "a", "h", "a", "a", "a", "a", "w", "y"], strict=True)),
    **{chr(0x660 + n): str(n) for n in range(10)}, "\u0640": None,
})  # fmt: skip


def slugify(name: str) -> str:
    # accents and vowel marks are characters of their own after NFKD
    plain = unicodedata.normalize(
        "NFKD", unicodedata.normalize("NFC", name.lower()).translate(_ARABIC)
    )
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")
    if slug:
        return slug
    if not any(c.isalnum() for c in name):
        raise ValueError(f"cannot make a slug from {name!r}")
    return "x" + hashlib.sha256(name.encode()).hexdigest()[:8]  # a script not handled above


def environment_from_api_domain(api_domain: str) -> Environment:
    """Zoho uses sandbox.zohoapis.<tld> and developer.zohoapis.<tld> for non-production envs."""
    host = urlsplit(api_domain).hostname or ""
    if host.startswith("sandbox."):
        return "sandbox"
    if host.startswith("developer."):
        return "developer"
    return "production"


class OrgRegistry:
    def __init__(self, path: Path | None = None):
        self.path = path or home_dir() / "orgs.json"

    def _load(self) -> RegistryFile:
        if not self.path.exists():
            return RegistryFile()
        return RegistryFile.model_validate_json(self.path.read_text(encoding="utf-8"))

    def _save(self, data: RegistryFile) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(data.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def list(self) -> list[OrgProfile]:
        return list(self._load().orgs.values())

    def get(self, slug: str) -> OrgProfile:
        data = self._load()
        try:
            return data.orgs[slug]
        except KeyError:
            known = ", ".join(data.orgs) or "none"
            raise OrgNotFoundError(f"unknown org {slug!r} (connected: {known})") from None

    def upsert(self, profile: OrgProfile) -> None:
        data = self._load()
        data.orgs[profile.slug] = profile
        self._save(data)

    def remove(self, slug: str) -> None:
        data = self._load()
        if data.orgs.pop(slug, None) is None:
            raise OrgNotFoundError(f"unknown org {slug!r}")
        self._save(data)
