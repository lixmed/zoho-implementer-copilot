"""Read-only Zoho CRM API client.

This class deliberately exposes only GET. The read tier is enforced structurally:
it has no write methods, and the token it gets has READ scopes only. Writing lives in
copilot.zoho.write and needs the human's passphrase (copilot.orgs.write_access).
"""

from __future__ import annotations

import contextlib
import logging
import time
from typing import Any, Protocol

import httpx

API_VERSION = "v8"
PAGE_SIZE = 200  # the most Zoho returns per page
PAGE_REACH = 2000  # entries that `page` can reach; after that a page_token is needed
MAX_PAGES = 500
log = logging.getLogger(__name__)


class TokenSource(Protocol):
    def get(self, force_refresh: bool = False) -> str: ...


class ZohoAPIError(RuntimeError):
    def __init__(self, status: int, code: str, message: str, details: Any = None):
        super().__init__(f"Zoho API {status} {code}: {message}")
        self.status, self.code, self.message, self.details = status, code, message, details


class RateLimitedError(ZohoAPIError):
    pass


class IncompleteListError(ZohoAPIError):
    """A list has more entries than we could fetch. Raised instead of returning part of it: code
    that sees half a list concludes that things do not exist."""

    def __init__(self, path: str, why: str):
        super().__init__(200, "INCOMPLETE_LIST", f"could not read all of {path}: {why}")


class ZohoReadClient:
    def __init__(
        self,
        api_domain: str,
        tokens: TokenSource,
        http: httpx.Client | None = None,
        cache_ttl: float = 300.0,
    ):
        self.base = f"{api_domain.rstrip('/')}/crm/{API_VERSION}"
        self._tokens = tokens
        self._http = http or httpx.Client(timeout=30.0)
        self._ttl = cache_ttl
        self._cache: dict[tuple[str, tuple], tuple[float, dict]] = {}
        self.credits_remaining: int | None = None
        self.calls_made = 0

    @property
    def tokens(self) -> TokenSource:
        """Shared with the write client so both use one token cache (and one refresh budget)."""
        return self._tokens

    def get(self, path: str, params: dict[str, Any] | None = None, use_cache: bool = True) -> dict:
        key = (path, tuple(sorted((params or {}).items())))
        if use_cache and key in self._cache:
            stored_at, body = self._cache[key]
            if time.monotonic() - stored_at < self._ttl:
                return body
        body = self._request(path, params, retry_auth=True)
        self._cache[key] = (time.monotonic(), body)
        return body

    def get_all(
        self, path: str, key: str, params: dict[str, Any] | None = None, use_cache: bool = True
    ) -> list[dict]:
        """Every entry of a paginated list, or an error. Never a partial list.

        v8 lists return at most 200 entries with `info.more_records`. `page` only reaches the first
        2,000; after that `info.next_page_token` is needed (documented for functions).
        """
        rows: list[dict] = []
        seen: set[str] = set()
        page, query = 1, {"page": 1, "per_page": PAGE_SIZE}
        while True:
            body = self.get(path, {**(params or {}), **query}, use_cache)
            part, info = body.get(key) or [], body.get("info") or {}
            for row in part:
                if row.get("id") is not None:
                    if str(row["id"]) in seen:
                        raise IncompleteListError(path, "the same entry came back twice")
                    seen.add(str(row["id"]))
            rows += part
            # without `info`, a full page means there may be another one
            more = info.get("more_records", len(part) >= PAGE_SIZE)
            if not more or (not part and not info):
                return rows
            if not part:
                raise IncompleteListError(path, "Zoho announced more entries but sent none")
            page += 1
            if page > MAX_PAGES:
                raise IncompleteListError(path, f"more than {MAX_PAGES} pages")
            token = info.get("next_page_token")
            if len(rows) >= PAGE_REACH and token:
                query = {"page_token": token}
            else:
                query = {"page": page, "per_page": PAGE_SIZE}

    def get_bytes(self, path: str) -> bytes:
        """A file download (function code). Not cached."""
        return self._send(path, None, retry_auth=True).content

    def clear_cache(self) -> None:
        self._cache.clear()

    def _request(self, path: str, params: dict | None, retry_auth: bool) -> dict:
        resp = self._send(path, params, retry_auth)
        return {} if resp.status_code == 204 else resp.json()  # 204: the list is empty

    def _send(self, path: str, params: dict | None, retry_auth: bool) -> httpx.Response:
        token = self._tokens.get()
        resp = self._http.get(
            f"{self.base}{path}",
            params=params,
            headers={"Authorization": f"Zoho-oauthtoken {token}"},
        )
        self.calls_made += 1
        if (remaining := resp.headers.get("X-API-CREDITS-REMAINING")) is not None:
            with contextlib.suppress(ValueError):
                self.credits_remaining = int(remaining)

        if resp.status_code in (200, 204):
            return resp

        code, message, details = _parse_error(resp)
        if resp.status_code == 401 and code == "INVALID_TOKEN" and retry_auth:
            self._tokens.get(force_refresh=True)
            return self._send(path, params, retry_auth=False)
        if resp.status_code == 429 or code == "TOO_MANY_REQUESTS":
            raise RateLimitedError(resp.status_code, code, message, details)
        raise ZohoAPIError(resp.status_code, code, message, details)


def _parse_error(resp: httpx.Response) -> tuple[str, str, Any]:
    try:
        body = resp.json()
    except ValueError:
        return "HTTP_ERROR", resp.text[:200], None
    # Error bodies come either flat {code,message} or wrapped {data:[{code,...}]}
    if isinstance(body.get("data"), list) and body["data"]:
        body = body["data"][0]
    return body.get("code", "UNKNOWN"), body.get("message", ""), body.get("details")
