"""The setup of a connected Creator workspace or Books organization, and code that uses CRM.

Sources and how sure they are:
- Creator: forms, reports and fields from the documented metadata API. There is no API for its
  scripts, so they come from the app's exported .ds file, which the human puts into the project.
- People: forms and their fields from the documented forms API. Its lookup fields come with their
  values, which can be names of employees: those are dropped here.
- Books: from Zoho's published OpenAPI files. Custom fields, workflows, custom functions, webhooks,
  buttons and schedulers are in those files but not in the menu of Zoho's API docs, and the answer
  for one function is described only as "object". Anything unexpected counts as not read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from copilot.apps import profiles
from copilot.apps.connection import AppClient, AppConnection, rows_at
from copilot.impact.code_refs import Code
from copilot.impact.collect import ERRORS, _status, reason
from copilot.impact.schema import FunctionSource, SourceStatus
from copilot.privacy.masking import pick
from copilot.projects.workspace import Project

# Module names in Books' API and Deluge tasks -> `entity` in its settings API. Zoho's files name
# invoice, contact, bill and expense. The others follow the same pattern and are unverified: if one
# is wrong, reading its fields fails and is reported.
BOOKS_ENTITIES = {
    "invoices": "invoice", "contacts": "contact", "estimates": "estimate",
    "salesorders": "salesorder", "purchaseorders": "purchaseorder", "bills": "bill",
    "expenses": "expense", "items": "item", "creditnotes": "creditnote", "projects": "project",
    "customerpayments": "customer_payment", "vendorpayments": "vendor_payment",
    "vendorcredits": "vendor_credit", "recurringinvoices": "recurring_invoice",
}  # fmt: skip
CREATOR_TYPES = {
    1: "single line", 2: "multi line", 3: "email", 4: "rich text", 5: "number", 6: "decimal",
    7: "percent", 8: "currency", 9: "auto number", 10: "date", 11: "date-time", 12: "dropdown",
    13: "radio", 14: "multi select", 15: "checkbox", 16: "decision box", 17: "url", 18: "image",
    19: "file upload", 20: "formula", 21: "subform", 22: "Zoho CRM", 23: "Zoho CRM link",
    24: "note", 25: "signature", 26: "users", 27: "phone", 29: "name", 30: "address",
    31: "integration", 34: "time",
}  # fmt: skip
USES_CRM = re.compile(r"\bzoho\.crm\.|/crm/v\d|\bZohoCRM\b", re.I)
MAX_BLOCK_LINES = 150
# A line that defines a form or field in an export, not a script: "type = picklist" has no ";".
_DEFINITION = re.compile(r"^\s*(type|displayname|values|width|height)\s*=[^;]*$", re.M)


@dataclass
class AppSetup:
    connection: AppConnection
    # Creator: app link name -> {"name", "forms": {link name: {"name", "fields"}}, "reports": [..]}
    apps: dict[str, dict] = field(default_factory=dict)
    # People and every app with a profile: form or module name -> {"name", "custom", "fields": [..] or None}
    forms: dict[str, dict] = field(default_factory=dict)
    # Books
    fields: dict[str, list[dict]] = field(default_factory=dict)  # entity -> custom fields
    modules: list[dict] = field(default_factory=list)
    workflows: list[dict] = field(default_factory=list)
    buttons: list[dict] = field(default_factory=list)
    schedulers: list[dict] = field(default_factory=list)
    webhooks: list[dict] = field(default_factory=list)
    functions: list[FunctionSource] = field(default_factory=list)  # code is kept in memory only
    sources: list[SourceStatus] = field(default_factory=list)

    def read(self, area: str) -> bool:
        return any(s.area == area and s.status != "failed" for s in self.sources)


def load(connection: AppConnection, client: AppClient) -> AppSetup:
    out = AppSetup(connection)
    own = {"creator": _creator, "books": _books, "people": _people}
    own.get(connection.app, _by_profile)(out, client)
    return out


# ---------------------------------------------------------------- any app with a profile


def _by_profile(out: AppSetup, client: AppClient) -> None:
    """Modules and their fields. Only names, types and flags are kept: never options or lookups,
    because what they hold differs per app and can be data about people."""
    p, problems = profiles.get(out.connection.app), []
    area, c, f = f"{p.title} fields", p.containers, p.fields
    try:
        found = {n: n for n in c.names} or {
            str(r[c.id]): str(r.get(c.name) or r[c.id]) for r in rows_at(client.get(c.path), c.rows)
        }
    except ERRORS as exc:
        out.sources.append(_status(area, 0, [reason(exc)], failed=True))
        return
    for link, name in found.items():
        entry = {"name": name, "custom": False, "fields": None}
        out.forms[link] = entry
        try:
            params = {k: v.replace("{container}", link) for k, v in f.params.items()}
            rows = rows_at(client.get(f.path.replace("{container}", link), params), f.rows)
            entry["fields"] = [
                {"link_name": str(r[f.id]), "display_name": str(r.get(f.name) or r[f.id]),
                 "type": str(r.get(f.type)), "mandatory": bool(f.required and r.get(f.required))}
                for r in rows
            ]  # fmt: skip
        except ERRORS as exc:
            problems.append(f"'{link}': {reason(exc)}")
    out.sources.append(
        _status(area, len(found), problems, failed=bool(found) and len(problems) == len(found))
    )


# ---------------------------------------------------------------- People


def people_fields(client: AppClient, form: str) -> list[dict]:
    rows = client.get(f"/people/api/forms/{form}/components").get("result") or []
    return _people_rows(rows)


def _people_rows(rows: list) -> list[dict]:
    """Allowlisted keys only. `Options` of a lookup lists record values (names), so it is dropped."""
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        for section in r.get("tabularSections") or []:
            for name, fields in section.items():
                if isinstance(fields, list):
                    out += [{**f, "section": name} for f in _people_rows(fields)]
        if "labelname" in r:
            row = {"link_name": r["labelname"], "display_name": r.get("displayname"),
                   "type": r.get("comptype"), "mandatory": bool(r.get("ismandatory"))}  # fmt: skip
            if r.get("ReferedFormName"):
                row["lookup"] = f"{r['ReferedFormName']}.{r.get('ReferedFieldName')}"
            out.append(row)
    return out


def _people(out: AppSetup, client: AppClient) -> None:
    area, problems = "People forms", []
    try:
        forms = client.get("/people/api/forms").get("result") or []
    except ERRORS as exc:
        out.sources.append(_status(area, 0, [reason(exc)], failed=True))
        return
    for f in forms:
        link = str(f.get("formLinkName"))
        entry = {"name": f.get("displayName"), "custom": bool(f.get("iscustom")), "fields": None}
        out.forms[link] = entry
        try:
            entry["fields"] = people_fields(client, link)
        except ERRORS as exc:
            problems.append(f"fields of '{link}': {reason(exc)}")
    out.sources.append(_status(area, len(forms), problems))


# ---------------------------------------------------------------- Creator


_FIELD_KEYS = ("link_name", "display_name", "mandatory", "is_lookup_field", "ref_form",
               "ref_application")  # fmt: skip


def creator_fields(client: AppClient, workspace: str, app: str, form: str) -> list[dict]:
    rows = client.get(f"/creator/v2.1/meta/{workspace}/{app}/form/{form}/fields")["fields"]
    return [_creator_field(f) for f in rows]


def _creator_field(f: dict) -> dict:
    out = pick(f, _FIELD_KEYS)
    out["type"] = CREATOR_TYPES.get(f.get("type"), f"type {f.get('type')}")
    if f.get("choices"):
        out["choices"] = [c.get("value") for c in f["choices"]]
    if f.get("subfields"):
        out["subfields"] = [s.get("link_name") for s in f["subfields"]]
    if isinstance(f.get("fields"), list):
        out["fields"] = [_creator_field(x) for x in f["fields"]]
    return out


def _creator(out: AppSetup, client: AppClient) -> None:
    workspace, problems, forms = out.connection.account, [], 0
    area = f"Creator apps of '{workspace}'"
    try:
        rows = client.get("/creator/v2.1/meta/applications")["applications"]
    except ERRORS as exc:
        out.sources.append(_status(area, 0, [reason(exc)], failed=True))
        return
    for a in rows:
        if a.get("workspace_name") != workspace:
            continue
        link = a["link_name"]
        base = f"/creator/v2.1/meta/{workspace}/{link}"
        entry = {"name": a.get("application_name"), "forms": {}, "reports": None}
        out.apps[link] = entry
        try:
            entry["reports"] = [
                r["link_name"] for r in client.get(f"{base}/reports").get("reports") or []
            ]
        except ERRORS as exc:
            problems.append(f"reports of '{link}': {reason(exc)}")
        try:
            listed = client.get(f"{base}/forms").get("forms") or []
        except ERRORS as exc:
            entry["forms"] = None
            problems.append(f"forms of '{link}': {reason(exc)}")
            continue
        for f in listed:
            forms += 1
            entry["forms"][f["link_name"]] = form = {"name": f.get("display_name"), "fields": None}
            try:
                form["fields"] = creator_fields(client, workspace, link, f["link_name"])
            except ERRORS as exc:
                problems.append(f"fields of '{link}/{f['link_name']}': {reason(exc)}")
    out.sources.append(_status(area, forms, problems))


# ---------------------------------------------------------------- Books


def books_fields(client: AppClient, entity: str) -> list[dict]:
    params = {"entity": entity, "filter_custom_fields": "true"}
    keys = ("field_id", "label", "api_name", "data_type", "is_active", "is_mandatory")
    out = []
    for f in client.get("/books/v3/settings/fields", params)["fields"]:
        row = pick(f, keys)
        if f.get("values"):
            row["options"] = [v.get("name") for v in f["values"]]
        out.append(row)
    return out


def _books(out: AppSetup, client: AppClient) -> None:
    problems, count = [], 0
    for entity in BOOKS_ENTITIES.values():
        try:
            out.fields[entity] = books_fields(client, entity)
            count += len(out.fields[entity])
        except ERRORS as exc:
            problems.append(f"{entity}: {reason(exc)}")
    out.sources.append(_status("Books custom fields", count, problems, failed=not out.fields))
    plain = (
        ("Books custom modules", "modules", "/books/v3/settings/modules", "modules",
         ("module_api_name", "module_name", "is_active")),
        ("Books workflows", "workflows", "/books/v3/settings/workflows", "workflows",
         ("workflow_id", "workflow_name", "entity", "rule_type", "is_active")),
        ("Books buttons", "buttons", "/books/v3/settings/custombuttons", "custom_buttons",
         ("custombutton_id", "button_name", "entity", "is_active")),
        ("Books schedulers", "schedulers", "/books/v3/customschedulers", "custom_schedulers",
         ("customscheduler_id", "scheduler_name", "frequency", "is_active")),
    )  # fmt: skip
    for area, attr, path, key, keys in plain:
        try:
            rows = [pick(r, keys) for r in client.books_list(path, key)]
            setattr(out, attr, rows)
            out.sources.append(_status(area, len(rows), []))
        except ERRORS as exc:
            out.sources.append(_status(area, 0, [reason(exc)], failed=True))
    try:  # a webhook's URL can hold a key, so only the host is kept
        for w in client.books_list("/books/v3/settings/webhooks", "webhooks"):
            row = pick(w, ("webhook_id", "webhook_name", "entity", "method", "is_active"))
            out.webhooks.append(row | {"host": urlsplit(str(w.get("url") or "")).hostname})
        out.sources.append(_status("Books webhooks", len(out.webhooks), []))
    except ERRORS as exc:
        out.sources.append(_status("Books webhooks", 0, [reason(exc)], failed=True))
    _books_functions(out, client)


def _books_functions(out: AppSetup, client: AppClient) -> None:
    area, problems = "Books functions", []
    try:
        rows = client.books_list("/books/v3/integrations/customfunctions", "customfunctions")
    except ERRORS as exc:
        out.sources.append(_status(area, 0, [reason(exc)], failed=True))
        return
    for f in rows:
        fid, name, code = str(f["customfunction_id"]), str(f.get("function_name")), None
        if str(f.get("language") or "deluge").casefold() != "deluge":
            problems.append(
                f"the code of '{name}' was not checked (it is written in {f['language']})"
            )
        else:
            try:
                detail = client.get(f"/books/v3/integrations/customfunctions/{fid}")[
                    "customfunction"
                ]
                code = detail.get(
                    "script"
                )  # the name used when creating one; unverified for reading
                if not isinstance(code, str):
                    raise ValueError("no script in the answer")
            except ERRORS as exc:
                code = None
                problems.append(f"the code of '{name}' was not checked ({reason(exc)})")
        state = "" if f.get("is_active", True) else ", inactive"
        out.functions.append(FunctionSource(
            id=f"books:{fid}", api_name=name, category=f"Books function on {f.get('entity')}{state}", code=code,
            where=f.get("entity"), active=not state))  # fmt: skip
    out.sources.append(_status(area, len(rows), problems))


# ---------------------------------------------------------------- Creator's exported .ds files


def ds_dir(project: Project) -> Path:
    return project.path / "apps"


def ds_files(project: Project) -> list[Path]:
    return sorted(ds_dir(project).glob("*.ds"))


def ds_scripts(project: Project) -> tuple[list[FunctionSource], SourceStatus | None]:
    """The parts of exported Creator apps that use CRM. None if the project has no .ds file."""
    files, out, problems, dates = ds_files(project), [], [], []
    if not files:
        return [], None
    for path in files:
        try:
            text = path.read_text("utf-8-sig")
        except UnicodeDecodeError:
            problems.append(f"{path.name} is not a text file")
            continue
        if "{" not in text:
            problems.append(f"{path.name} does not look like a Creator export")
            continue
        dates.append(
            f"{path.name} from {datetime.fromtimestamp(path.stat().st_mtime, UTC):%Y-%m-%d}"
        )
        for n, (first, last, block) in enumerate(_crm_blocks(text), 1):
            out.append(FunctionSource(
                id=f"creator:{path.stem}:{n}", api_name=f"{path.stem} lines {first}-{last}",
                category="Creator app, exported file", code=block, by_line=True))  # fmt: skip
    status = _status("Creator scripts (exported files)", len(files), problems)
    if not problems:
        status.detail = f"as exported: {', '.join(dates)}"
    return out, status


def _crm_blocks(text: str) -> list[tuple[int, int, str]]:
    """(first line, last line, code) around each use of CRM. The code is padded with empty lines,
    so line numbers are those of the file. An export is one big block of nested braces: this takes
    the largest one around the call that still has the size of a script."""
    bare = Code(text, by_line=True).bare
    spans, stack = [], []
    for m in re.finditer(r"[{}]", bare):
        if m.group(0) == "{":
            stack.append(m.start())
        elif stack:
            spans.append((stack.pop(), m.end()))

    def lines(a: int, b: int) -> tuple[int, int]:
        return text.count("\n", 0, a) + 1, text.count("\n", 0, b) + 1

    found: list[tuple[int, int]] = []
    for hit in USES_CRM.finditer(text):
        around = [(a, b) for a, b in spans if a <= hit.start() < b]
        fitting = [s for s in around if lines(*s)[1] - lines(*s)[0] < MAX_BLOCK_LINES
                   and not _DEFINITION.search(text, s[0], s[1])]  # fmt: skip
        if fitting:
            span = max(fitting, key=lambda s: s[1] - s[0])
        elif around:
            span = min(around, key=lambda s: s[1] - s[0])
        else:
            span = (0, len(text))
        if span not in found:
            found.append(span)
    out = []
    for a, b in sorted(found):
        if not any(x <= a and b <= y and (x, y) != (a, b) for x, y in found):
            first, last = lines(a, b)
            out.append((first, last, "\n" * (first - 1) + text[a:b]))
    return out


def uses_crm(f: FunctionSource) -> bool:
    return f.code is not None and bool(USES_CRM.search(f.code))
