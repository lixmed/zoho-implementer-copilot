"""Connections to other Zoho apps. Read-only, setup data only.

Creator, Books and People have their own reader. Every other app is described by a profile
(copilot.apps.profiles).

Each has its own token, with only the scopes below. The client can do GET requests to a short list
of paths and nothing else, so what the token could read beyond that stays unread.
"""

from __future__ import annotations

import re
import time
from collections import defaultdict, deque
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from copilot.apps import profiles
from copilot.auth import secrets
from copilot.auth.oauth import TokenManager
from copilot.orgs.registry import home_dir
from copilot.zoho.client import IncompleteListError, RateLimitedError, ZohoAPIError

SCOPES: dict[str, tuple[str, ...]] = {
    "creator": (
        "ZohoCreator.dashboard.READ",  # the list of applications
        "ZohoCreator.meta.application.READ",  # their forms and reports
        "ZohoCreator.meta.form.READ",  # the fields of a form
    ),
    # Books has one scope for all settings. It would also allow reading items, taxes and users,
    # which this client never requests. It gives no access to customers, invoices or payments.
    "books": ("ZohoBooks.settings.READ",),
    # The scopes page calls it "forms", the forms API pages "form". The scopes page is used.
    "people": ("ZOHOPEOPLE.forms.READ",),
}
# Written by the Builder, only to Books organizations marked as test orgs.
WRITE_SCOPES: dict[str, tuple[str, ...]] = {
    "books": (
        "ZohoBooks.settings.CREATE",
        "ZohoBooks.settings.UPDATE",
        "ZohoBooks.settings.DELETE",
    ),
}
_NAME = r"[A-Za-z0-9_.@-]+"
ALLOWED_PATHS = {
    "creator": re.compile(
        rf"/creator/v2\.1/meta/(applications|{_NAME}/{_NAME}/(forms|reports|form/{_NAME}/fields))"
    ),
    "books": re.compile(
        r"/books/v3/(organizations|settings/(fields|modules|workflows|webhooks|custombuttons)"
        r"|integrations/customfunctions(/\d+)?|customschedulers)"
    ),
    "people": re.compile(rf"/people/api/forms(/{_NAME}/components)?"),
}
SUCCESS = {"creator": 3000, "books": 0, "people": 0}


def scopes_for(app: str) -> tuple[str, ...]:
    return SCOPES[app] if app in SCOPES else tuple(profiles.get(app).scopes)


def base_url(app: str, accounts_server: str, api_domain: str) -> str:
    """Most apps answer on Zoho's shared API host. Others have their own per data centre, like
    accounts.zoho.eu -> desk.zoho.eu. Zoho's docs mostly show only the US host; the others follow
    the same pattern and are unverified."""
    host = profiles.get(app).host
    return (
        api_domain if host == "api" else accounts_server.replace("://accounts.", f"://{host}.", 1)
    )


CREATOR_PER_MINUTE = 45  # Zoho allows 50 per minute for each endpoint
MAX_PAGES = 200


class AppConnection(BaseModel):
    slug: str
    app: str
    name: str
    dc: str
    accounts_server: str
    api_domain: str
    scopes: list[str]
    account: str  # Creator: the workspace (account owner). Books: the organization id
    stage: str | None = None  # Creator only: development or stage; None = production
    environment: Literal["production", "test"] = "production"  # "test" = may be written to
    write_scopes: list[str] = Field(default_factory=list)  # of the separate, encrypted token
    connected_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @property
    def live(self) -> bool:
        """What the client works in, not a test organization or Creator's Development."""
        return self.environment == "production" and self.stage is None

    def label(self) -> str:
        """Such as: Zoho Books 'Client Books' (test account)"""
        kind = (
            "live" if self.live else f"environment {self.stage}" if self.stage else "test account"
        )
        return f"{profiles.title(self.app)} '{self.name}' ({kind})"


class _File(BaseModel):
    apps: dict[str, AppConnection] = Field(default_factory=dict)


class AppRegistry:
    """apps.json next to orgs.json. No secrets."""

    def __init__(self, path: Path | None = None):
        self.path = path or home_dir() / "apps.json"

    def _load(self) -> _File:
        return (
            _File.model_validate_json(self.path.read_text("utf-8"))
            if self.path.exists()
            else _File()
        )

    def _save(self, data: _File) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(data.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def list(self) -> list[AppConnection]:
        return list(self._load().apps.values())

    def get(self, slug: str) -> AppConnection:
        data = self._load()
        if slug not in data.apps:
            known = ", ".join(data.apps) or "none"
            raise LookupError(f"unknown app connection {slug!r} (connected: {known})")
        return data.apps[slug]

    def upsert(self, c: AppConnection) -> None:
        data = self._load()
        data.apps[c.slug] = c
        self._save(data)

    def remove(self, slug: str) -> None:
        data = self._load()
        del data.apps[slug]
        self._save(data)


class AppClient:
    """GET only, and only to ALLOWED_PATHS."""

    def __init__(
        self,
        app: str,
        api_domain: str,
        tokens,
        http: httpx.Client,
        organization_id: str | None = None,
        stage: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.app, self._base, self._tokens, self._http = app, api_domain.rstrip("/"), tokens, http
        self.profile = None if app in ALLOWED_PATHS else profiles.get(app)
        self._allowed = ALLOWED_PATHS[app] if self.profile is None else self.profile.allowed()
        self.organization_id, self._stage = organization_id, stage
        self._sleep, self._clock = sleep, clock
        self._recent: dict[str, deque] = defaultdict(deque)
        self._limited: RateLimitedError | None = None
        self.calls_made = 0

    def get(self, path: str, params: dict | None = None) -> dict:
        if not self._allowed.fullmatch(path):
            raise PermissionError(f"this tool does not read {path}")
        if self._limited:
            raise self._limited
        if self.app == "creator":
            self._wait(path)
        params = dict(params or {})
        if self.app == "books" and path != "/books/v3/organizations":
            params["organization_id"] = self.organization_id
        account = self.profile.account if self.profile else None
        if account and account.send_as == "param" and path != account.path:
            params[account.send_name] = self.organization_id
        resp = self._send(path, params, False)
        if resp.status_code == 401:
            resp = self._send(path, params, True)
        if self.profile and resp.status_code == 204:
            return {}  # an empty list
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if self.app == "people":  # {"response": {"result": .., "status": 0, "errors": ..}}
            inner = body.get("response") if isinstance(body.get("response"), dict) else {}
            code, body = inner.get("status"), inner
            errors = inner.get("errors")
            if isinstance(errors, dict):
                body = {**inner, "message": errors.get("message"), "code": errors.get("code")}
        else:
            code = body.get("code") if isinstance(body, dict) else None
        expected = SUCCESS[self.app] if self.profile is None else self.profile.ok_code
        if resp.status_code == 200 and isinstance(body, dict) and (
            code == expected or (self.profile is not None and expected is None and body)
        ):  # fmt: skip
            return body
        body = body if isinstance(body, dict) else {}
        code = body.get("code", code)
        message = str(body.get("message") or body.get("description") or "")[:200]
        if resp.status_code == 429:
            self._limited = RateLimitedError(429, str(code), message)
            raise self._limited
        raise ZohoAPIError(
            resp.status_code, str(code if code is not None else "HTTP_ERROR"), message
        )

    def _send(self, path: str, params: dict, refresh: bool) -> httpx.Response:
        headers = {"Authorization": f"Zoho-oauthtoken {self._tokens.get(force_refresh=refresh)}"}
        if self._stage:
            headers["environment"] = self._stage
        account = self.profile.account if self.profile else None
        if account and account.send_as == "header" and path != account.path:
            headers[account.send_name] = str(self.organization_id)
        self.calls_made += 1
        return self._http.get(f"{self._base}{path}", params=params, headers=headers)

    def _wait(self, path: str) -> None:
        recent = self._recent[path.rsplit("/", 1)[1]]  # applications, forms, reports, fields
        now = self._clock()
        while recent and now - recent[0] >= 60:
            recent.popleft()
        if len(recent) >= CREATOR_PER_MINUTE:
            self._sleep(60 - (now - recent[0]))
            recent.popleft()
        recent.append(self._clock())

    def books_list(self, path: str, key: str, params: dict | None = None) -> list[dict]:
        """Every page, or an error. Books says in `page_context` whether there is more."""
        rows: list[dict] = []
        for page in range(1, MAX_PAGES + 1):
            body = self.get(path, {**(params or {}), "page": page, "per_page": 200})
            part = body.get(key)
            if not isinstance(part, list):
                raise ValueError(f"no {key} in the answer")
            rows += part
            context = body.get("page_context") or {}
            if not context.get("has_more_page", len(part) >= 200) or not part:
                return rows
        raise IncompleteListError(path, f"more than {MAX_PAGES} pages")


def rows_at(body: dict, where: str) -> list[dict]:
    """The list at a dotted place in an answer. A missing one is an error, not an empty list."""
    value: object = body
    if body == {}:
        return []
    for part in where.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    if not isinstance(value, list):
        raise ValueError(f"no list at '{where}' in the answer")
    return [r for r in value if isinstance(r, dict)]


def people_host(accounts_server: str) -> str:
    """People has its own host per data centre, like accounts.zoho.eu -> people.zoho.eu. Zoho's docs
    show only people.zoho.com; the others follow the same pattern and are unverified."""
    return base_url("people", accounts_server, "")


def open_app(slug: str, http: httpx.Client | None = None) -> tuple[AppConnection, AppClient]:
    c = AppRegistry().get(slug)
    creds = secrets.load_client()
    http = http or httpx.Client(timeout=30.0)
    tokens = TokenManager(
        http=http, accounts_server=c.accounts_server, client_id=creds.client_id,
        client_secret=creds.secret_for(c.dc), refresh_token=secrets.load_app_token(slug),
    )  # fmt: skip
    org = None if c.app in ("creator", "people") else c.account
    return c, AppClient(c.app, c.api_domain, tokens, http, org, c.stage)


# ---------------------------------------------------------------- who is this account?


def accounts(client: AppClient) -> dict[str, str]:
    """id -> what to show, for the human to confirm. No emails or names of people."""
    if client.app == "books":
        rows = client.get("/books/v3/organizations").get("organizations") or []
        return {str(o["organization_id"]): str(o.get("name") or "?") for o in rows}
    if client.app == "people":  # the API names no organization, so its forms are shown
        forms = client.get("/people/api/forms").get("result") or []
        names = [str(f.get("displayName")) for f in forms]
        return {"people": f"{len(names)} forms: {', '.join(names[:10])}"}
    if client.profile:
        spec = client.profile.account
        if spec is None:  # the API names no organization: the human types the app's name
            return {client.app: f"the {client.profile.title} account you signed in to"}
        return {
            str(o[spec.id]): str(o.get(spec.name) or "?")
            for o in rows_at(client.get(spec.path), spec.rows)
        }
    found: dict[str, list[str]] = defaultdict(list)
    for a in client.get("/creator/v2.1/meta/applications").get("applications") or []:
        found[str(a["workspace_name"])].append(str(a.get("application_name")))
    return {w: f"{len(names)} apps: {', '.join(names[:8])}" for w, names in found.items()}
