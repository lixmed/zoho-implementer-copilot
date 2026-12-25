"""The two ends of an integration: which fields a module or form has, and what they hold.

Zoho's apps name the same kinds of fields differently, so every type is turned into one word:
text, number, boolean, date, datetime, lookup, owner, list, lines, group, file, or "" when it is
not known.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from copilot.apps import profiles
from copilot.apps.setup import BOOKS_ENTITIES
from copilot.planner.schema import AppFieldItem, FieldItem

CRM = profiles.DelugeSpec(
    service="crm", container_at=0, create={"createRecord": 1}, update={"updateRecord": 2},
    create_call='zoho.crm.createRecord("{where}", {values}, quiet, "{connection}")', new_id='response.get("id")',
    update_call='zoho.crm.updateRecord("{where}", {record}.toLong(), {values}, quiet, "{connection}")',
    updated='response.get("id") != null', quiet=True, search_refuses='"\\', search_escapes="(),", date_format="yyyy-MM-dd",
    search_call='zoho.crm.searchRecords("{where}", "({key}:equals:" + {match} + ")", 1, 200, Map(), "{connection}")',
    no_connection_in=["creator"],  # the V8 tasks take one there, too
)  # fmt: skip
FINANCE = ("books", "inventory")
RECORD_IN = {"estimate": "quote"}  # what a function in Books calls its record, if not by the entity
CUSTOM_FIELDS_AS_TEXT = ("purchaseorder", "expense", "bill")  # in the docs' samples for functions
HELD = {"lookup": ("id", "name"), "owner": ("id", "name", "email")}  # what a CRM lookup carries
ROLES = {"customer_id": "customer", "vendor_id": "vendor"}  # contact_type in Books and Inventory
_KINDS = {
    "number": "number integer bigint double decimal currency percent amount autonumber",
    "boolean": "boolean decisionbox checkbox",
    "date": "date",
    "datetime": "datetime dateandtime",
    "lookup": "lookup",
    "owner": "ownerlookup userlookup",
    "list": "multiselectpicklist multiselectlookup multiuserlookup multiselect",
    "lines": "subform",
    "group": "name address",
    "file": "fileupload imageupload profileimage image signature attachment",
    "text": "text textarea singleline multiline string email emailid phone picklist dropdown radio url website",
}  # fmt: skip
_KIND = {word: kind for kind, words in _KINDS.items() for word in words.split()}


def kind(app: str, name: str | None) -> str:
    word = re.sub(r"[^a-z]", "", str(name or "").lower())
    if app == "creator" and word == "checkbox":
        return "list"  # several choices. The one with yes or no is called decision box
    if app != "creator" and word == "autonumber":
        return "text"  # with a prefix, like INV-0001
    return _KIND.get(word, "")


@dataclass
class FieldInfo:
    kind: str = ""
    required: bool = False
    to: str | None = None  # lookup: the module or form it points to
    parts: dict[str, str] = field(default_factory=dict)  # what can come after the dot -> kind
    options: set[str] = field(default_factory=set)
    lines: Side | None = None  # lines: their columns


@dataclass
class Side:
    """The fields of one end of an integration, or of its lines."""

    fields: dict[str, FieldInfo] = field(default_factory=dict)
    planned: set[str] = field(default_factory=set)  # api names we expect for fields of this plan
    complete: bool = True  # False: the app lists only custom fields
    documented: bool = False  # the other fields come from Zoho's API docs
    asks_for: set[str] = field(default_factory=set)  # required in the docs, maybe not in practice

    @property
    def names(self) -> set[str]:
        return set(self.fields)

    @property
    def required(self) -> set[str]:
        return {n for n, f in self.fields.items() if f.required}

    def kind(self, name: str | None) -> str:
        """Of 'Account_Name' or 'Account_Name.name'."""
        base, _, part = (name or "").partition(".")
        info = self.fields.get(base)
        if info is None:
            return ""
        return info.parts.get(part, "") if part else info.kind


def spec(app: str) -> profiles.DelugeSpec | None:
    if app == "crm":
        return CRM
    p = profiles.all_profiles().get(app)
    return p.deluge if p else None


def record_spec(app: str, where: str) -> profiles.RecordSpec | None:
    p = profiles.all_profiles().get(app)
    return p.records.get(where) if p else None


def module_name(app: str, where: str) -> str:
    """How Deluge calls it: 'invoices' in Books, 'SalesOrders' in Inventory."""
    if app == "books":
        return next((k for k, v in BOOKS_ENTITIES.items() if v == where), where)
    d = spec(app)
    return d.modules.get(where, where) if d else where


def account(app: str, org) -> str:
    setup = next((s for s in org.apps or [] if s.connection.app == app), None)
    return setup.connection.account if setup else "ORGANIZATION_ID"


def planned_names(label: str) -> set[str]:
    """Names an app is likely to give a new field. Known for sure only after it was created."""
    word = re.sub(r"\W+", "_", label.strip()).strip("_")
    return {word, f"cf_{word.lower()}"}


def side(app: str, where: str, items: Iterable, org) -> Side | str:
    """The fields of `where`, or why they are not known ("!..." when that is a mistake)."""
    read = {"crm": _crm, "books": _books, "creator": _creator}.get(app, _by_profile)
    out = read(app, where, org)
    if isinstance(out, Side):
        for i in items:
            if isinstance(i, AppFieldItem) and (i.app, i.where) == (app, where):
                out.planned |= planned_names(i.label)
            elif app == "crm" and isinstance(i, FieldItem) and i.module == where:
                out.planned.add(i.api_name)
    return out


def _crm(app: str, where: str, org) -> Side | str:
    if not org.available:
        return "the CRM setup could not be read"
    if not org.has_module(where):
        return f"!CRM has no module '{where}'"
    out = _crm_module(where, org)
    for info in out.fields.values():
        if info.kind == "lines" and info.to and org.has_module(info.to):
            info.lines = _crm_module(info.to, org)
    out.fields["id"] = FieldInfo()
    return out


def _crm_module(where: str, org, follow: bool = True) -> Side:
    known, needed = org.details.get(where, {}), org.required.get(where, set())
    out = Side()
    for name in org.fields_by_module[where]:
        f = known.get(name, {})
        info = out.fields[name] = FieldInfo(
            kind=kind("crm", f.get("data_type")),
            required=bool(f.get("system_mandatory")) or name in needed,
            to=f.get("lookup_module") or f.get("subform_module"),
            options={str(p.get("actual_value")) for p in f.get("pick_list_values") or []},
        )
        if follow and info.kind == "lookup" and info.to and org.has_module(info.to):
            behind = _crm_module(info.to, org, follow=False)  # the code can read that record too
            info.parts = {n: f.kind for n, f in behind.fields.items()}
        info.parts |= dict.fromkeys(HELD.get(info.kind, ()), "text")
    return out


def _setups(app: str, org) -> list | str:
    found = [s for s in org.apps or [] if s.connection.app == app]
    return found or f"no {profiles.title(app)} connected"


def _documented(app: str, where: str, custom: dict[str, FieldInfo]) -> Side:
    """Custom fields from the settings, together with what the API docs say about the others."""
    doc = record_spec(app, where)
    out = Side(custom, complete=False, documented=doc is not None)
    if doc is None:
        return out
    out.fields = _from_docs(doc) | custom
    out.asks_for = set(doc.asks_for)
    if doc.lines is not None:
        out.fields["line_items"].kind = "lines"
        out.fields["line_items"].lines = Side(
            _from_docs(doc.lines),
            complete=False,
            documented=True,
            asks_for=set(doc.lines.asks_for),
        )
    return out


def _from_docs(doc: profiles.RecordSpec) -> dict[str, FieldInfo]:
    kinds = {"text": doc.text, "number": doc.number, "boolean": doc.boolean, "date": doc.date, "group": doc.nested}  # fmt: skip
    out = {n: FieldInfo(k, n in doc.required) for k, names in kinds.items() for n in names}
    for name, info in out.items():
        if info.kind == "text" and name.endswith("_id"):
            info.kind = "lookup"  # the id of another record in the same app
    return out


def _books(app: str, where: str, org) -> Side | str:
    setups = _setups(app, org)
    if isinstance(setups, str):
        return setups
    rows = next((s.fields[where] for s in setups if where in s.fields), None)
    if rows is None:
        known = where in BOOKS_ENTITIES.values()
        return f"the fields of '{where}' could not be read" if known else f"!Books has no entity '{where}'"  # fmt: skip
    custom = {f.get("api_name"): FieldInfo(kind(app, f.get("data_type")), bool(f.get("is_mandatory"))) for f in rows}  # fmt: skip
    return _documented(app, where, custom)


def _creator(app: str, where: str, org) -> Side | str:
    setups = _setups(app, org)
    if isinstance(setups, str):
        return setups
    link, _, form = where.partition("/")
    entry = next((s.apps[link] for s in setups if link in s.apps), None)
    if entry is None:
        return f"!the connected Creator workspace has no app '{link}'"
    if form not in (entry["forms"] or {}):
        return f"!the Creator app '{link}' has no form '{form}'"
    rows = entry["forms"][form]["fields"]
    if rows is None:
        return f"the fields of '{where}' could not be read"
    return Side(_creator_fields(rows, entry["forms"]))


def _creator_fields(rows: list[dict], forms: dict) -> dict[str, FieldInfo]:
    out = {}
    for f in rows:
        to = f.get("ref_form") if f.get("is_lookup_field") else None
        info = FieldInfo(
            "lookup" if to else kind("creator", f.get("type")),
            bool(f.get("mandatory")),
            to,
            parts=dict.fromkeys(f.get("subfields") or [], "text"),
            options=set() if to else {str(c) for c in f.get("choices") or []},
        )
        if to:
            other = (forms.get(to) or {}).get("fields") or []
            info.parts = {x["link_name"]: kind("creator", x.get("type")) for x in other}
            info.parts |= {"ID": "number"} if other else {}
        if info.kind == "lines" and f.get("fields"):
            info.lines = Side(_creator_fields(f["fields"], forms))
        out[f["link_name"]] = info
    return out


def _by_profile(app: str, where: str, org) -> Side | str:
    setups, title = _setups(app, org), profiles.title(app)
    if isinstance(setups, str):
        return setups
    entry = next((s.forms[where] for s in setups if where in s.forms), None)
    if entry is None:
        return f"!{title} has no form or module '{where}'"
    if entry["fields"] is None:
        return f"the fields of '{where}' could not be read"
    listed = profiles.get(app).fields
    fields = {f["link_name"]: FieldInfo(kind(app, f.get("type")), bool(f.get("mandatory")) and not f.get("section"))
              for f in entry["fields"]}  # fmt: skip
    if listed and listed.custom_only:
        return _documented(app, where, fields)
    return Side(fields)
