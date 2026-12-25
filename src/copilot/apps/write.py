"""Writing to Zoho Books: custom modules, fields, functions and workflow rules, nothing else.

Only to Books organizations the human marked as test orgs when connecting, with a token that is
encrypted with their key and bound to that organization. Every call is in the audit log.

The request shapes come from Zoho's published OpenAPI files for Books, which are not in the menu of
its API docs. What one function or rule looks like in the answer is described only as "object", so
the id of a new one is looked for under the names Zoho uses elsewhere, and its absence is an error.
A rule can only be switched off here. Switching it on, or running it, is up to a person.
"""

from __future__ import annotations

import json
import re

import httpx

from copilot.apps.connection import WRITE_SCOPES, AppConnection
from copilot.audit.log import AuditLog
from copilot.auth import secrets
from copilot.auth.keys import UnlockedKey
from copilot.auth.oauth import TokenManager
from copilot.zoho.write import WriteRefusedError, ZohoWriteResult

_WRITES = {
    "POST": re.compile(
        r"/books/v3/(settings/(fields|modules|workflows|workflows/\d+/inactive)|integrations/customfunctions)"
    ),  # fmt: skip
    "PUT": re.compile(r"/books/v3/settings/fields/cf_\w+/status"),
    "DELETE": re.compile(
        r"/books/v3/((settings/(fields|workflows)|integrations/customfunctions)/\d+|settings/modules/cm_\w+)"
    ),  # fmt: skip
}


def require_test(c: AppConnection) -> None:
    if c.app != "books":
        raise WriteRefusedError(f"this tool does not write to Zoho {c.app.capitalize()}")
    if c.environment != "test":
        raise WriteRefusedError(
            f"'{c.slug}' is not marked as a test organization, so it is never written to"
        )


def _binding(c: AppConnection) -> bytes:
    return json.dumps({"purpose": "app-write-token:" + ",".join(sorted(c.write_scopes)), "slug": c.slug,
                       "app": c.app, "account": c.account, "environment": c.environment, "dc": c.dc,
                       "accounts_server": c.accounts_server, "api_domain": c.api_domain}, sort_keys=True).encode()  # fmt: skip


def save_write_token(c: AppConnection, token: str, key: UnlockedKey) -> None:
    require_test(c)
    secrets.save_sealed_app_write_token(c.slug, key.seal(token, _binding(c)))


def load_write_token(c: AppConnection, key: UnlockedKey) -> str:
    sealed = secrets.load_sealed_app_write_token(c.slug)
    if not sealed:
        raise secrets.MissingSecretError(
            f"'{c.slug}' has no write access. Connect it again with --test --allow-writes"
        )
    return key.open(sealed, _binding(c))


class BooksWriter:
    def __init__(self, c: AppConnection, tokens, http: httpx.Client, audit: AuditLog,
                 project: str | None = None, plan_version: int | None = None):  # fmt: skip
        require_test(c)
        missing = sorted(set(WRITE_SCOPES["books"]) - set(c.write_scopes))
        if missing:
            raise WriteRefusedError(f"'{c.slug}' lacks write scopes {missing}")
        self.c, self.tokens, self.http, self.audit = c, tokens, http, audit
        self.project, self.plan_version = project, plan_version

    def _call(self, method: str, path: str, action: str, target: str, body: dict | None = None,
              params: dict | None = None) -> ZohoWriteResult:  # fmt: skip
        if not _WRITES[method].fullmatch(path):
            raise WriteRefusedError(f"this tool does not {method} {path}")
        params = {**(params or {}), "organization_id": self.c.account}
        headers = {"Authorization": f"Zoho-oauthtoken {self.tokens.get()}"}
        try:
            resp = self.http.request(method, f"{self.c.api_domain.rstrip('/')}{path}", params=params, json=body, headers=headers)  # fmt: skip
            data = resp.json() if resp.content else {}
        except (httpx.HTTPError, ValueError) as exc:
            result = ZohoWriteResult(status="error", code=type(exc).__name__, message=str(exc))
        else:
            ok = resp.status_code in (200, 201) and data.get("code") == 0
            result = ZohoWriteResult(status="success" if ok else "error", code=str(data.get("code")),
                                     message=str(data.get("message") or "")[:300], details=data)  # fmt: skip
        self.audit.record(org=f"books:{self.c.slug}", environment=self.c.environment, action=action, target=target,
                          result=result.get("status"), after=body, detail=result.get("message"),
                          project=self.project, plan_version=self.plan_version)  # fmt: skip
        return result

    def create_field(self, body: dict) -> ZohoWriteResult:
        return self._call("POST", "/books/v3/settings/fields", "books.create_field", f"{body['entity']}.{body['label']}", body)  # fmt: skip

    def set_field_active(self, api_name: str, entity: str, active: bool) -> ZohoWriteResult:
        return self._call("PUT", f"/books/v3/settings/fields/{api_name}/status", "books.field_status",
                          f"{entity}.{api_name}", params={"entity": entity, "active": str(active).lower()})  # fmt: skip

    def delete_field(self, field_id: str, entity: str) -> ZohoWriteResult:
        return self._call("DELETE", f"/books/v3/settings/fields/{field_id}", "books.delete_field", f"{entity}.{field_id}", params={"entity": entity})  # fmt: skip

    def create_module(self, body: dict) -> ZohoWriteResult:
        return self._call("POST", "/books/v3/settings/modules", "books.create_module", body["module_name"], body)  # fmt: skip

    def delete_module(self, api_name: str) -> ZohoWriteResult:
        """With all its records."""
        return self._call("DELETE", f"/books/v3/settings/modules/{api_name}", "books.delete_module", api_name)  # fmt: skip

    def create_workflow(self, body: dict) -> ZohoWriteResult:
        """It is switched on until switch_workflow_off: Books' API can't make it switched off."""
        return self._call("POST", "/books/v3/settings/workflows", "books.create_workflow", f"{body['entity']}.{body['workflow_name']}", body)  # fmt: skip

    def switch_workflow_off(self, workflow_id: str) -> ZohoWriteResult:
        return self._call("POST", f"/books/v3/settings/workflows/{workflow_id}/inactive", "books.workflow_off", workflow_id)  # fmt: skip

    def delete_workflow(self, workflow_id: str) -> ZohoWriteResult:
        return self._call("DELETE", f"/books/v3/settings/workflows/{workflow_id}", "books.delete_workflow", workflow_id)  # fmt: skip

    def create_function(self, body: dict) -> ZohoWriteResult:
        return self._call("POST", "/books/v3/integrations/customfunctions", "books.create_function", body["function_name"], body)  # fmt: skip

    def delete_function(self, function_id: str) -> ZohoWriteResult:
        return self._call("DELETE", f"/books/v3/integrations/customfunctions/{function_id}", "books.delete_function", function_id)  # fmt: skip


def open_books_writer(c: AppConnection, key: UnlockedKey, http: httpx.Client | None, audit: AuditLog | None,
                      project: str | None, plan_version: int | None) -> BooksWriter:  # fmt: skip
    require_test(c)
    creds = secrets.load_client()
    http = http or httpx.Client(timeout=30.0)
    tokens = TokenManager(http=http, accounts_server=c.accounts_server, client_id=creds.client_id,
                          client_secret=creds.secret_for(c.dc), refresh_token=load_write_token(c, key))  # fmt: skip
    return BooksWriter(c, tokens, http, audit or AuditLog(), project, plan_version)


def created_id(result: ZohoWriteResult, kind: str) -> tuple[str | None, str | None]:
    """(id, api name) of what was just created. Books' files describe a new function or rule only
    as "object", so these are the names Zoho uses in its lists. A module goes by its API name."""
    data = result.get("details") or {}
    if kind == "module":
        name = (data.get("module") or {}).get("module_api_name")
        return name, name
    if kind == "workflow":
        w = data.get("workflow") or {}
        rule_id = w.get("workflow_id") or w.get("id")
        return (str(rule_id) if rule_id else None), None
    if kind == "field":
        f = data.get("field") or {}
        return (str(f["field_id"]) if f.get("field_id") else None), f.get("api_name")
    f = data.get("customfunction") or {}
    fid = f.get("customfunction_id") or f.get("function_id") or f.get("id")
    return (str(fid) if fid else None), None
