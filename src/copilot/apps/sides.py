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
from copilot.planner.schema import AppField, AppFieldItem, AppModuleItem, FieldItem

CRM = profiles.DelugeSpec(
    service="crm", container_at=0, create={"createRecord": 1}, update={"updateRecord": 2},
    create_call='zoho.crm.createRecord("{where}", {values}, quiet, "{connection}")', new_id='response.get("id")',
    update_call='zoho.crm.updateRecord("{where}", {record}.toLong(), {values}, quiet, "{connection}")',
    updated='response.get("id") != null', quiet=True, search_refuses='"\\', search_escapes="(),", date_format="yyyy-MM-dd",
    search_call='zoho.crm.searchRecords("{where}", "({key}:equals:" + {match} + ")", 1, 200, Map(), "{connection}")',
    no_connection_in=["creator"],  # the V8 tasks take one there, too
)  # fmt: skip
CRM_LIST = profiles.ListSpec(call='zoho.crm.getRecords("{where}", at, 200)', counts="pages", id="id")  # fmt: skip
FINANCE = ("books", "inventory")
CUSTOM_MODULE = "cm_"  # how names of custom modules in Books start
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
    type: str = ""  # as the app or the plan calls it
    required: bool = False
    to: str | None = None  # lookup: the module or form it points to
    parts: dict[str, str] = field(default_factory=dict)  # what can come after the dot -> kind
    options: set[str] = field(default_factory=set)
    lines: Side | None = None  # lines: their columns


@dataclass
class Side:
    """The fields of one end of an integration, or of its lines."""

    fields: dict[str, FieldInfo] = field(default_factory=dict)
    planned: set[str] = field(default_factory=set)  # names the app will probably give new fields
    new: bool = False  # the plan makes this form or module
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


def spec(app: str, where: str = "") -> profiles.DelugeSpec | None:
    if app == "crm":
        return CRM
    p = profiles.all_profiles().get(app)
    if p and p.custom_module and where.startswith(CUSTOM_MODULE):
        return p.custom_module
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


def host(app: str, org) -> str:
    """Where the REST API of the connected account is. Without one: the US data centre."""
    setup = next((s for s in org.apps or [] if s.connection.app == app), None)
    if setup:
        return setup.connection.api_domain.rstrip("/")
    return "https://people.zoho.com" if app == "people" else "https://www.zohoapis.com"


def planned_names(label: str) -> set[str]:
    """Names an app is likely to give a new field. Known for sure only after it was created."""
    word = re.sub(r"\W+", "_", label.strip()).strip("_")
    return {word, f"cf_{word.lower()}"}


def an(text: str) -> str:
    """'an invoice', 'a contact'."""
    return f"{'an' if text[:1].lower() in 'aeiou' else 'a'} {text}"


def name_of(app: str, f: AppField) -> str:
    """The name of a new field. Creator takes ours, the others make their own from the label."""
    word = re.sub(r"\W+", "_", f.label.strip()).strip("_")
    if app in (*FINANCE, "desk"):
        return f"cf_{word.lower()}"
    return (app == "creator" and f.name) or word


def filled_by_code(items: Iterable) -> dict[tuple[str, str], list[str]]:
    """(app, form or module) -> its fields that only functions write: ids, outcomes, what was sent."""
    out: dict[tuple[str, str], list[str]] = {}
    for i in items:
        names = [getattr(i, n, None) for n in ("result_in", "last_sent_in")]
        if getattr(i, "action", None) != "update":  # an update only reads the id
            names.append(getattr(i, "store_id_in", None))
        for name in filter(None, names):
            mine = out.setdefault((i.source_app, i.source_where), [])
            mine += [] if name in mine else [name]
    return out


def planned_module(app: str, where: str, items: Iterable) -> AppModuleItem | None:
    return next((i for i in items if isinstance(i, AppModuleItem) and (i.app, i.where) == (app, where)), None)  # fmt: skip


def new_creator_app(link: str, org) -> bool:
    """The app does not exist, so the plan makes it. Its names are certain: they are in our file."""
    return not any(link in s.apps for s in org.apps or [] if s.connection.app == "creator")


def makes_app(link: str, items: Iterable) -> bool:
    return any(isinstance(i, AppModuleItem) and i.app == "creator" and i.where.startswith(f"{link}/") for i in items)  # fmt: skip


def new_apps(items: Iterable, org) -> list[str]:
    """Creator apps that the plan makes from nothing. They come as a file to import."""
    named = [i.where.partition("/")[0] for i in items if isinstance(i, AppModuleItem) and i.app == "creator" and i.app_label]  # fmt: skip
    return [x for x in dict.fromkeys(named) if new_creator_app(x, org)]


def side(app: str, where: str, items: Iterable, org, follow: bool = True) -> Side | str:
    """The fields of `where`, or why they are not known ("!..." when that is a mistake). What this
    plan makes counts as there. `follow`: also say what is behind lookups."""
    items = list(items)
    read = {"crm": _crm, "books": _books, "creator": _creator}.get(app, _by_profile)
    out, made = read(app, where, org), planned_module(app, where, items)
    if made and not isinstance(out, Side):
        out = Side(new=True, fields={"record_name": FieldInfo("text", required=True)} if app == "books" else {})  # fmt: skip
    if not isinstance(out, Side):
        link, _, form = where.partition("/")
        if app == "creator" and new_creator_app(link, org) and makes_app(link, items):
            return f"!the plan makes no form '{form}' in the new app '{link}'"
        return out
    if app == "creator":
        out.fields.setdefault("ID", FieldInfo("number"))
    certain = app == "creator" and new_creator_app(where.partition("/")[0], org)
    fields = [*(made.fields if made else []),
              *(i for i in items if isinstance(i, AppFieldItem) and (i.app, i.where) == (app, where))]  # fmt: skip
    for f in fields:
        if (name := name_of(app, f)) not in out.fields:
            out.fields[name] = _planned(app, f, items, org, follow)
            out.planned |= set() if certain else planned_names(f.label) | {name}
    for i in items:
        if app == "crm" and isinstance(i, FieldItem) and i.module == where:
            out.planned.add(i.api_name)
    return out


def _planned(app: str, f: AppField, items: list, org, follow: bool) -> FieldInfo:
    info = FieldInfo(kind(app, f.data_type), f.data_type, f.required, options=set(f.options))
    if f.lookup_to:
        info.kind, info.to = "lookup", f.lookup_to.rpartition("/")[2]
        info.parts = {"id": "text", "name": "text"} if app == "books" else {}
        if follow and app == "creator":
            behind = side(app, f.lookup_to, items, org, follow=False)
            info.parts = {n: x.kind for n, x in behind.fields.items()} if isinstance(behind, Side) else {}  # fmt: skip
    if f.columns:
        info.kind = "lines"
        info.lines = Side({name_of(app, c): _planned(app, c, items, org, follow) for c in f.columns})  # fmt: skip
    return info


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
            type=str(f.get("data_type") or ""),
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
    out = {n: FieldInfo(k, required=n in doc.required) for k, names in kinds.items() for n in names}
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
        known = where in BOOKS_ENTITIES.values() or any(m.get("module_api_name") == where for s in setups for m in s.modules)  # fmt: skip
        return f"the fields of '{where}' could not be read" if known else f"!Books has no entity '{where}'"  # fmt: skip
    custom = {f.get("api_name"): FieldInfo(kind(app, f.get("data_type")), str(f.get("data_type") or ""), bool(f.get("is_mandatory")),
                                           options={str(o) for o in f.get("options") or []}) for f in rows}  # fmt: skip
    for info in custom.values():
        info.parts = {"id": "text", "name": "text"} if info.kind == "lookup" else {}
    if where.startswith(CUSTOM_MODULE):  # it has no fields besides the name and its own
        return Side({"record_name": FieldInfo("text", required=True)} | custom)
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
            str(f.get("type") or ""),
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
    fields = {f["link_name"]: FieldInfo(kind(app, f.get("type")), str(f.get("type") or ""), bool(f.get("mandatory")) and not f.get("section"))
              for f in entry["fields"]}  # fmt: skip
    if listed and listed.custom_only:
        return _documented(app, where, fields)
    return Side(fields)
