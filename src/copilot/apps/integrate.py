"""Checks an integration between two Zoho apps before its code is written.

A plan item says: when this happens in app A, create or update a record in app B, with this
mapping. Both sides are compared with the connected apps, so that a wrong field, an id of the
wrong app or a missing customer is seen while planning. `codegen` writes the code.
"""

from __future__ import annotations

import re
from datetime import date

from copilot.apps import profiles
from copilot.apps.codegen import generate, only_custom_fields
from copilot.apps.sides import (
    CRM,
    CUSTOM_MODULE,
    FINANCE,
    HELD,
    FieldInfo,
    Side,
    planned_names,
    record_spec,
    side,
    spec,
)
from copilot.apps.start_record import (
    CAN_STORE,
    CUSTOM_FIELD_CALLS,
    READS_RECORD,
    own_connection,
)
from copilot.planner.schema import (
    AppFunctionItem,
    ConnectionItem,
    FieldMap,
    Find,
    FunctionItem,
    IntegrationItem,
    ValueMap,
)

__all__ = ["CRM", "Side", "check", "generate", "planned_names", "side", "spec", "why_not"]

TAKES_LINES = ("crm", "creator", *FINANCE)
_FITS = {"number": ("number",), "boolean": ("boolean",), "date": ("date", "datetime"), "datetime": ("datetime",)}  # fmt: skip
_A = {"text": "a text", "number": "a number", "boolean": "yes or no", "date": "a date", "datetime": "a date with time",
      "lookup": "an id", "owner": "a user", "list": "a list of values"}  # fmt: skip
_POINTS_TO = {"customer_id": "contact", "vendor_id": "contact"}  # Books and Inventory
_NOT_ONE_VALUE = {"lookup": "a lookup itself", "owner": "a lookup itself", "lines": "a list of lines", "file": "a file"}  # fmt: skip
_NO_SEARCH = ("lookup", "owner", "list", "lines", "group", "file", "date", "datetime")


def finds(it: IntegrationItem) -> list[tuple[FieldMap, Find]]:
    maps = [*it.mapping, *(it.lines.mapping if it.lines else [])]
    return [(m, m.find) for m in maps if m.find]


def check(it: IntegrationItem, items: list, org) -> list[tuple[str, str]]:
    """("error" | "warning", message) for one integration of a plan."""
    known = profiles.all_profiles()
    for app in (it.source_app, it.target_app):
        if app != "crm" and app not in known:
            return [("error", f"unknown app '{app}' (known: crm, {', '.join(sorted(known))})")]
    return _Check(it, items, org).run()


def why_not(it: IntegrationItem, org, items: list = ()) -> str | None:
    """Why no code can be written for it, whatever its fields are."""
    if spec(it.target_app) is None:
        return f"how Deluge creates records in {profiles.title(it.target_app)} is not known"
    bad = _cant(it) + [
        m for lv, m in connections(it, list(items)) if lv == "error" and "needs" in m
    ]
    if it.action != "create":
        bad += [m for lv, m in _check_update(it, org) if lv == "error" and "no report" not in m]
    return "; ".join(bad) or None


def in_the_way(found: list[tuple[str, str]]) -> str | None:
    """The errors that keep code from being written. Where it will be placed is not one of them."""
    later = ("to hold the code", "must list the connection")
    return "; ".join(m for lv, m in found if lv == "error" and not any(s in m for s in later)) or None  # fmt: skip


def _cant(it: IntegrationItem) -> list[str]:
    """What generated code can't do."""
    out, d = [], spec(it.target_app)
    source, target = profiles.title(it.source_app), profiles.title(it.target_app)
    if ln := it.lines:
        if it.action != "create":
            out.append("lines can only be sent with a new record: an update would double them or delete the others")  # fmt: skip
        if ln.source and it.source_app not in READS_RECORD:
            out.append(f"lines can't be read from {source} in generated code: write that function by hand")  # fmt: skip
        if ln.related_list and it.source_app != "crm":
            out.append("related_list is only for records of the CRM")
        if it.target_app not in TAKES_LINES:
            out.append(f"generated code can't send lines ('{ln.target}') to {target}")
    if d and finds(it) and d.search_call is None:
        out.append(f"{target} can't be searched in generated code, so `find` does not work there")
    return out


def connections(it, items: list) -> list[tuple[str, str]]:
    """Does the code have the connections it needs? For integrations, commands and reads."""
    out: list[tuple[str, str]] = []
    runs_in = it.target_app if it.kind == "pull" else it.source_app
    goes_to = it.source_app if it.kind == "pull" else it.target_app
    here, there = profiles.title(runs_in), profiles.title(goes_to)
    d = spec(goes_to)
    none = it.kind != "command" and d is not None and runs_in in d.no_connection_in and not getattr(it, "lines", None)  # fmt: skip
    if none and it.connection:
        out.append(("warning", f"code in {here} takes no connection for {there}, so '{it.connection}' is left out of it"))  # fmt: skip
    elif not none and not it.connection:
        out.append(("error", f"code in {here} needs a connection to {there}: name it in `connection`"))  # fmt: skip
    if runs_in == "books" and it.kind != "pull" and not own_connection(it):
        writes = any(getattr(it, n, None) for n in ("store_id_in", "result_in", "last_sent_in"))
        if it.source_where.startswith(CUSTOM_MODULE) or writes:
            why = "to read a record of a custom module" if it.source_where.startswith(CUSTOM_MODULE) else "to write back to the record"  # fmt: skip
            out.append(("error", f"code in {here} needs a connection to Zoho Books itself {why}: name it in `source_connection`"))  # fmt: skip
    fn = next((i for i in items if isinstance(i, (FunctionItem, AppFunctionItem)) and i.name == it.function), None)  # fmt: skip
    for link in dict.fromkeys(x for x in (None if none else it.connection, getattr(it, "source_connection", None)) if x):  # fmt: skip
        if fn and link not in fn.connections:
            out.append(("error", f"the function '{it.function}' must list the connection '{link}'"))
        if not any(isinstance(i, ConnectionItem) and i.link_name == link for i in items):
            out.append(("warning", f"connection '{link}' is not in this plan, so it must exist already"))  # fmt: skip
    return out


def holds_code(it, runs_in: str, items: list) -> list[tuple[str, str]]:
    """Is there a function for its code, in the app where it has to run?"""
    fn = next((i for i in items if isinstance(i, (FunctionItem, AppFunctionItem)) and i.name == it.function), None)  # fmt: skip
    if fn is None:
        return [("error", f"the plan has no function '{it.function}' to hold the code")]
    has = fn.app if isinstance(fn, AppFunctionItem) else "crm"
    if has != runs_in:
        what = {"command": "command", "pull": "data"}.get(it.kind, "integration")
        verb = "belongs in" if it.kind == "pull" else "starts in"
        return [("error", f"'{it.function}' runs in {profiles.title(has)}, but the {what} {verb} {profiles.title(runs_in)}")]  # fmt: skip
    others = [i.id for i in items if i.kind in ("integration", "command", "pull") and i.id != it.id and i.function == it.function]  # fmt: skip
    if others:
        return [("warning", f"{', '.join(others)} uses the function '{it.function}' as well: draft_integration writes code for one item, so join them by hand or give each its own")]  # fmt: skip
    return []


def missing_scopes(it, needed: set[str], items: list, link: str | None = None) -> list[tuple[str, str]]:  # fmt: skip
    """What the connection must allow and doesn't list."""
    link = link or it.connection
    conn = next((i for i in items if isinstance(i, ConnectionItem) and i.link_name == link), None)
    if conn is None:
        return []
    has = {s.scope.casefold() for s in conn.scopes}
    missing = [n for n in sorted(needed) if not {n.casefold(), f"{n.rpartition('.')[0]}.all".casefold()} & has]  # fmt: skip
    if missing and not any("fullaccess" in h for h in has):
        return [("warning", f"connection '{link}' also needs {', '.join(missing)}")]
    return []


def custom_field_scopes(where: str) -> set[str]:
    """What writing the custom fields of a record in Books needs."""
    if where.startswith(CUSTOM_MODULE):
        return {"ZohoBooks.custommodules.ALL"}
    doc = record_spec("books", where)
    return {"ZohoBooks.settings.READ", *([f"{doc.scope}.UPDATE"] if doc else [])}


_PREDICTED = "the app itself names the fields this plan makes, so these names are only predicted"  # fmt: skip


class _Check:
    """One integration, compared with the setup of both apps."""

    def __init__(self, it: IntegrationItem, items: list, org):
        self.it, self.items, self.org = it, items, org
        self.out: list[tuple[str, str]] = []
        self.predicted: list[str] = []  # names of fields that don't exist yet
        self.from_title, self.to_title = profiles.title(it.source_app), profiles.title(it.target_app)  # fmt: skip

    def error(self, text: str) -> None:
        self.out.append(("error", text))

    def warning(self, text: str) -> None:
        if ("warning", text) not in self.out:
            self.out.append(("warning", text))

    def side(self, app: str, where: str, not_checked: str) -> Side | None:
        found = side(app, where, self.items, self.org)
        if isinstance(found, Side):
            return found
        if found.startswith("!"):
            self.error(found[1:])
        else:
            self.warning(f"{found}, so {not_checked}")
        return None

    def run(self) -> list[tuple[str, str]]:
        it = self.it
        if spec(it.target_app) is None:
            self.warning(f"how Deluge creates records in {self.to_title} is not known, so no code is generated")  # fmt: skip
        self.function()
        self.source = self.side(it.source_app, it.source_where, "the source fields were not checked")  # fmt: skip
        self.target = self.side(it.target_app, it.target_where, "the target fields were not checked")  # fmt: skip
        self.out += [("error", m) for m in _cant(it)]
        for m in it.mapping:
            self.value(m, self.source, it.source_where, self.target, it.target_where)
        if it.lines:
            self.lines()
        if self.target and it.action != "update":
            filled = {m.target for m in it.mapping} | ({it.lines.target} if it.lines else set())
            self.required(self.target, filled, f"'{it.target_where}'", "the mapping")
        if it.action != "create":
            self.out += _check_update(it, self.org)
        self.out += _check_circles(it, self.items)
        if it.last_sent_in and it.action == "create":
            self.error("last_sent_in is only for updates: a new record is sent once, see store_id_in")  # fmt: skip
        if it.store_id_in is None and it.action == "create":
            self.warning("without store_id_in, running twice creates the record twice")
        self.stored()
        self.scopes()
        if it.source_app == "books":
            self.out += notes_for_books(it, self.items)
        if it.target_app != "crm":  # what the docs leave open about something this code does
            said = [*(["Updating:"] if it.action != "create" else []), *(["Searching:"] if it.match_by or finds(it) else [])]  # fmt: skip
            for note in profiles.get(it.target_app).unverified:
                if said and note.startswith(tuple(said)):
                    self.warning(note)
        return self.out

    # ------------------------------------------------------------ around the code

    def function(self) -> None:
        self.out += holds_code(self.it, self.it.source_app, self.items)
        self.out += connections(self.it, self.items)

    def stored(self) -> None:
        """The fields of the source record that the code writes to."""
        it, can = self.it, self.it.source_app in CAN_STORE
        for name in ("last_sent_in", "result_in"):
            value = getattr(it, name, None)
            if value is None:
                continue
            if not can:
                self.error(
                    f"{name} works only for integrations that start in CRM, Creator or Books"
                )
            elif self.source and value not in self.source.names | self.source.planned:
                self.error(f"{name}: '{value}' does not exist on '{it.source_where}'")
        if it.store_id_in and not can:
            self.warning(f"generated code can't write store_id_in back in {self.from_title}: add that part by hand")  # fmt: skip
        elif (
            it.store_id_in
            and self.source
            and it.store_id_in not in self.source.names | self.source.planned
        ):
            self.error(f"store_id_in: '{it.store_id_in}' does not exist on '{it.source_where}'")
        self.out += can_write_back(it)

    def scopes(self) -> None:
        """What the connection must allow, as far as the profile of the app says it."""
        it = self.it
        verbs = {"create": ["CREATE"], "update": ["UPDATE"], "update_or_create": ["CREATE", "UPDATE"]}  # fmt: skip
        uses = [(it.target_where, v) for v in (*verbs[it.action], *(["READ"] if it.match_by else []))]  # fmt: skip
        for _, f in finds(it):
            uses += [(f.where, "READ"), *([(f.where, "CREATE")] if f.if_missing == "create" else [])]  # fmt: skip
        needed = {f"{doc.scope}.{verb}" for where, verb in uses if (doc := record_spec(it.target_app, where))}  # fmt: skip
        if it.target_app == "books" and any(w.startswith(CUSTOM_MODULE) for w, _ in uses):
            needed.add("ZohoBooks.custommodules.ALL")
        if it.action != "create" and only_custom_fields(it):
            needed |= custom_field_scopes(it.target_where)
        own = own_scopes(it)
        if (link := own_connection(it)) == it.connection:
            needed |= own
        elif own:
            self.out += missing_scopes(it, own, self.items, link)
        self.out += missing_scopes(it, needed, self.items)

    # ------------------------------------------------------------ fields

    def value(self, m: ValueMap, source: Side | None, from_where: str, target: Side | None, to_where: str) -> None:  # fmt: skip
        """One mapped field: do both ends exist, and does the value fit?"""
        if m.source is not None and not self.can_read(m.source, source, from_where):
            return
        info = self.can_write(m.target, target, to_where)
        if isinstance(m, FieldMap) and m.find:
            self.find(m, info, source, from_where)
        elif info and m.constant is not None:
            self.constant(m, info)
        elif info:
            self.fits(m.source, source, m.target, info)

    def can_read(self, name: str, source: Side | None, where: str) -> bool:
        base, _, part = name.partition(".")
        if part and self.it.source_app not in READS_RECORD:
            self.error(f"'{name}' can't be read in {self.from_title}: code there gets single values as arguments")  # fmt: skip
            return False
        if source is None:
            return True
        info, end = source.fields.get(base), "source" if where == self.it.source_where else "line"
        if info is None:
            return self.unknown(end, base, source, where)
        self.guessed(base, source)
        why = None
        if info.kind == "file":
            why = f"'{base}' is a file: generated code can't send it"
        elif info.kind == "lines":
            why = f"'{base}' holds lines: use `lines`"
        elif part and info.kind and info.kind not in ("lookup", "owner", "group"):
            why = f"'{base}' is not a lookup, so it has no '.{part}'"
        elif part and info.parts and part not in info.parts:
            why = f"'{base}' has no '.{part}' (it has {', '.join('.' + p for p in sorted(info.parts))})"  # fmt: skip
            if info.to and set(info.parts) - set(
                HELD["lookup"]
            ):  # the fields of that module are known
                why = f"'{info.to}' has no field '{part}'"
        elif part and self.it.source_app == "crm" and info.parts.get(part) in _NOT_ONE_VALUE:
            why = f"'{name}' is {_NOT_ONE_VALUE[info.parts[part]]}: generated code can't follow it further"  # fmt: skip
        elif not part and info.kind == "group":
            why = f"'{base}' is a group of fields: name the part, like '{base}.{min(info.parts, default='part')}'"  # fmt: skip
        elif not part and info.kind in ("lookup", "owner") and self.it.source_app == "crm":
            why = f"'{base}' is a lookup: use '{base}.name' or '{base}.id'"
        if why:
            self.error(why)
            return False
        if info.kind == "list":
            self.warning(f"'{base}' holds several values: check how they arrive in {self.to_title}")
        return True

    def can_write(self, name: str, target: Side | None, where: str) -> FieldInfo | None:
        if name == "send" and self.it.target_app in FINANCE:
            self.warning(f"'send' mails the new {where} to the customer: leave it out unless that is wanted")  # fmt: skip
            return None
        if target is None:
            return None
        info = target.fields.get(name)
        if info:
            self.guessed(name, target)
        if name == "ID" and self.it.target_app == "creator":
            self.error("Creator gives every record its ID: it can't be filled")
        elif info is None:
            known = self.unknown("target", name, target, where)
            if known and target.documented and name not in target.planned:
                self.warning(f"'{name}' is not in Zoho's docs for a new '{where}': check the name")
        elif info.kind == "file":
            self.error(f"'{name}' is a file: generated code can't fill it")
        elif info.kind == "lines":
            self.error(f"'{name}' holds lines: use `lines`")
        elif info.kind == "group":
            self.error(f"'{name}' is a list or a group of fields, which one value can't fill: add that part to the code by hand")  # fmt: skip
        else:
            return info
        return None

    def guessed(self, name: str, where_from: Side) -> None:
        """One warning for all fields that the plan makes and the app names."""
        if name not in where_from.planned or name in self.predicted:
            return
        self.out = [x for x in self.out if not x[1].startswith(_PREDICTED)]
        self.predicted.append(name)
        self.warning(f"{_PREDICTED}: {', '.join(self.predicted)}. `copilot apply` compares them in Books, elsewhere look after they were made")  # fmt: skip

    def unknown(self, end: str, name: str, where_from: Side, where: str) -> bool:
        """Says what is known about a field that was not found. False: it can't be right."""
        if name in where_from.planned:
            self.guessed(name, where_from)
        elif where_from.complete or name.startswith("cf_"):
            self.error(f"{end} field '{name}' does not exist on '{where}'")
            return False
        return True

    def is_id(self, name: str, source: Side | None) -> bool:
        """Does it hold the id of a record in the source app? That id means nothing elsewhere."""
        base, _, part = name.partition(".")
        if (part or base).casefold() == "id":
            return True
        if self.it.source_app in FINANCE and base.endswith("_id") and not base.startswith("cf_"):
            return True
        return bool(source and not part and source.kind(base) in ("lookup", "owner"))

    def fits(self, name: str, source: Side | None, into: str, info: FieldInfo) -> None:
        it, have = self.it, source.kind(name) if source else ""
        if info.kind in ("lookup", "owner"):
            same, is_id = it.source_app == it.target_app, self.is_id(name, source)
            hint = "add `find`" if info.kind == "lookup" else "users can't be looked up in generated code"  # fmt: skip
            base = source.fields.get(name.partition(".")[0]) if source else None
            if is_id and not same:
                self.error(f"'{name}' is an id in {self.from_title}, but '{into}' needs one of {self.to_title}: {hint}")  # fmt: skip
            elif is_id and base and base.to and info.to and base.to != info.to:
                self.error(f"'{name}' is a record of '{base.to}', but '{into}' needs one of '{info.to}'")  # fmt: skip
            elif not is_id:
                self.warning(f"'{into}' needs an id of {self.to_title}: '{name}' must hold it, or {hint}")  # fmt: skip
        elif info.kind == "list":
            self.warning(f"'{into}' takes several values: check how '{name}' arrives there")
        elif have and info.kind in _FITS and have not in _FITS[info.kind]:
            self.warning(f"'{name}' is {_A.get(have, have)}, but '{into}' needs {_A[info.kind]}")
        if info.kind == "date":
            self.date_format()

    def date_format(self) -> None:
        d = spec(self.it.target_app)
        if d and d.date_format == "dd-MMM-yyyy":
            self.warning(f"dates are sent as dd-MMM-yyyy (24-Dec-2026): change it in the code if {self.to_title} is set to another format")  # fmt: skip

    def constant(self, m: ValueMap, info: FieldInfo) -> None:
        value, kind = m.constant, info.kind
        if kind == "number" and not re.fullmatch(r"-?\d+(\.\d+)?", value):
            self.error(f"'{value}' is not a number, which '{m.target}' needs")
        elif kind == "boolean" and value not in ("true", "false"):
            self.error(f"'{m.target}' needs true or false, not '{value}'")
        elif kind == "date":
            try:
                date.fromisoformat(value)
                self.date_format()
            except ValueError:
                self.error(f"'{value}' is not a date like 2026-12-31, which '{m.target}' needs")
        elif kind in ("lookup", "owner") and not value.isdigit():
            self.error(f"'{m.target}' needs the id of a record, not the text '{value}': add `find`")
        elif info.options and value not in info.options:
            self.warning(f"'{value}' is not an option of '{m.target}'")

    def required(self, target: Side, filled: set[str], where: str, by: str) -> None:
        for name in sorted(target.required - filled):
            self.error(f"{where} requires '{name}', which {by} does not fill")
        for name in sorted(target.asks_for - filled):
            self.warning(f"Zoho's docs ask for '{name}' in {'every line' if by == 'lines' else where}")  # fmt: skip

    # ------------------------------------------------------------ records to find, and lines

    def find(self, m: FieldMap, info: FieldInfo | None, source: Side | None, from_where: str) -> None:  # fmt: skip
        f, app = m.find, self.it.target_app
        d, doc = spec(app), record_spec(app, f.where)
        if d is None or d.search_call is None:
            return  # said in _cant
        other = self.side(app, f.where, f"`find` on '{f.where}' was not checked")
        if doc:
            if f.by not in (by := [*doc.search_by, *doc.search_by_id]):
                said = f"its docs name: {', '.join(by)}" if by else f"its docs name no field to search '{f.where}' by"  # fmt: skip
                self.error(f"{self.to_title} can't be searched by '{f.by}' ({said})")
        elif other:
            by = other.fields.get(f.by)
            if by is None:
                self.unknown("search", f.by, other, f.where)
            elif by.kind in _NO_SEARCH:
                self.error(f"'{f.by}' holds {_A.get(by.kind, 'something else')}, so it can't be searched in generated code: use a text or number field")  # fmt: skip
        points_to = info.to if info else None
        if app in FINANCE:
            points_to = _POINTS_TO.get(m.target) or m.target.removesuffix("_id")
            points_to = points_to if record_spec(app, points_to) else None
        if points_to and points_to != f.where.rpartition("/")[2]:
            self.error(f"'{m.target}' points to '{points_to}', not to '{f.where}'")
        elif info and info.kind == "owner":
            self.error(f"'{m.target}' needs a user, and users can't be looked up in generated code")
        if app == "creator":
            self.out += _check_report(f.where, f.report, self.org, "searching Creator needs `report`: the report to search")  # fmt: skip
        if f.if_missing != "create":
            if f.new_fields:
                self.warning("new_fields is only used with if_missing: create")
            return
        if doc and f.by in doc.search_by_id:
            self.error(f"a new '{f.where}' can't be given '{f.by}': use if_missing stop")
        for n in f.new_fields:
            self.value(n, source, from_where, other, f.where)
        if other:
            self.required(other, {f.by, *(n.target for n in f.new_fields)}, f"a new '{f.where}'", "new_fields")  # fmt: skip

    def lines(self) -> None:
        it, ln = self.it, self.it.lines
        rows, from_where = self.source, it.source_where  # one line, filled from the record itself
        if ln.related_list:
            self.warning(f"the related list '{ln.source}' was not checked. The products of a deal have no quantity there")  # fmt: skip
            found = side("crm", ln.source, self.items, self.org) if it.source_app == "crm" else ""
            rows, from_where = found if isinstance(found, Side) else None, ln.source
        elif ln.source:
            rows, from_where = self.line_fields(self.source, ln.source, it.source_where, "source"), ln.source  # fmt: skip
        entry = self.line_fields(self.target, ln.target, it.target_where, "target")
        for m in ln.mapping:
            if m.target.startswith("cf_") and it.target_app in FINANCE:
                self.error(f"'{m.target}': custom fields of a line are not supported in generated code")  # fmt: skip
            else:
                self.value(m, rows, from_where, entry, ln.target)
        if entry:
            self.required(entry, {m.target for m in ln.mapping}, f"a line of '{ln.target}'", "lines")  # fmt: skip

    def line_fields(self, of: Side | None, name: str, where: str, end: str) -> Side | None:
        if of is None:
            return None
        info = of.fields.get(name)
        if info is None:
            if self.unknown(end, name, of, where) and of.documented:
                self.error(f"'{where}' has no '{name}'")
        elif info.kind != "lines":
            self.error(f"'{name}' has no lines")
        else:
            return info.lines
        return None


def _check_report(where: str, report: str | None, org, needed: str) -> list[tuple[str, str]]:
    app = where.partition("/")[0]
    known = next((s.apps[app]["reports"] for s in org.apps or []
                  if s.connection.app == "creator" and app in s.apps), None)  # fmt: skip
    if report is None:
        return [("error", needed)]
    if known is None:
        return [("warning", f"the reports of '{app}' are not known, so '{report}' was not checked")]
    if report not in known:
        return [("error", f"the Creator app '{app}' has no report '{report}'")]
    return []


def _check_update(it: IntegrationItem, org) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    d, name = spec(it.target_app, it.target_where), profiles.title(it.target_app)
    if d is None:
        return out  # already said: no code is generated
    if d.update_call is None:
        return [("error", f"how Deluge updates records in {name} is not known: write that function by hand")]  # fmt: skip
    if it.target_where in d.no_update and not only_custom_fields(it):
        more = (". Its custom fields can: map only cf_ fields, or look for a command in get_app_operations"
                if it.target_app == "books" and it.target_where in CUSTOM_FIELD_CALLS else ". Write that function by hand")  # fmt: skip
        out.append(("error", f"{name} '{it.target_where}' can't be updated from a field mapping: its docs require the whole "
                    f"list of lines (line_items) and delete the ones left out{more}"))  # fmt: skip
    if only_custom_fields(it) and it.action == "update_or_create":
        out.append(("error", f"a new '{it.target_where}' needs more than custom fields: use action update"))  # fmt: skip
    if it.store_id_in is None and it.match_by is None:
        out.append(("error", f"action '{it.action}' needs store_id_in or match_by to find the record"))  # fmt: skip
    elif it.action == "update_or_create" and it.match_by is None and it.source_app not in CAN_STORE:
        out.append(("error", f"generated code can't store the new id in {profiles.title(it.source_app)}, so every run "
                    "would create a record: add match_by"))  # fmt: skip
    if it.match_by:
        doc = record_spec(it.target_app, it.target_where)
        flat = it.target_app == "creator" or it.target_where.startswith(CUSTOM_MODULE)
        if d.search_call is None or (it.match_by.startswith("cf_") and not flat):
            out.append(("error", f"{name} can't be searched by '{it.match_by}' in generated code: use store_id_in"))  # fmt: skip
        elif doc and it.match_by not in doc.search_by:
            said = f"its docs name: {', '.join(doc.search_by)}" if doc.search_by else "its docs name no field for this"  # fmt: skip
            out.append(("warning", f"{name} may not search '{it.target_where}' by '{it.match_by}' ({said}): then no record is found"))  # fmt: skip
        by = next((m for m in it.mapping if m.target == it.match_by), None)
        if by is None or not by.source:
            out.append(("error", f"match_by '{it.match_by}' must be filled from a source field in the mapping"))  # fmt: skip
        elif by.find:
            out.append(("error", f"match_by '{it.match_by}' holds the id of another record: match by a text or number field"))  # fmt: skip
        out.append(("warning", f"records are matched by '{it.match_by}': it must be unique in {name}"))  # fmt: skip
    if it.target_app == "creator":
        out += _check_report(it.target_where, it.target_report, org,
                             "updating Creator needs target_report: records are updated through a report")  # fmt: skip
    return out


def own_scopes(it) -> set[str]:
    """What code in Books needs to read its record and to write back to it."""
    if it.source_app != "books":
        return set()
    if it.source_where.startswith(CUSTOM_MODULE):
        return {"ZohoBooks.custommodules.ALL"}
    writes = any(getattr(it, n, None) for n in ("store_id_in", "result_in", "last_sent_in"))
    return custom_field_scopes(it.source_where) if writes else set()


def can_write_back(it) -> list[tuple[str, str]]:
    """Books lets code write custom fields only, and not on every kind of record."""
    names = {n: v for n in ("store_id_in", "result_in", "last_sent_in") if (v := getattr(it, n, None))}  # fmt: skip
    if it.source_app != "books" or not names:
        return []
    if not it.source_where.startswith(CUSTOM_MODULE) and it.source_where not in CUSTOM_FIELD_CALLS:
        return [("error", f"how to write a custom field of '{it.source_where}' is not in Zoho's docs, so {', '.join(names)} can't be used there")]  # fmt: skip
    return [("error", f"{n}: '{v}' is not a custom field, and generated code in Books writes only those") for n, v in names.items() if not v.startswith("cf_")]  # fmt: skip


def notes_for_books(it, items: list) -> list[tuple[str, str]]:
    """What Zoho's docs leave open about code that starts in Books."""
    out = []
    if it.source_where.startswith(CUSTOM_MODULE):
        out.append(("warning", f"what a function gets from a record of '{it.source_where}' is not in Zoho's docs: when you place the code, "
                    "check the name of the variable in its first line"))  # fmt: skip
    return out


def _ends(it: IntegrationItem) -> tuple[tuple[str, str], tuple[str, str]]:
    return (it.source_app, it.source_where.casefold()), (it.target_app, it.target_where.casefold())


def _check_circles(it: IntegrationItem, items: list) -> list[tuple[str, str]]:
    """Integrations of this plan that could start each other. Workflows that are already in the
    apps are not seen here."""
    out: list[tuple[str, str]] = []
    others = [i for i in items if isinstance(i, IntegrationItem) and i.id != it.id]
    start, end = _ends(it)
    if start == end:
        return [("error", "it writes to the module it starts from, so it would start itself")]

    def quiet(i: IntegrationItem) -> bool:
        """Its writing starts no workflow. A new CRM record is meant to start them, an update not."""
        d = spec(i.target_app)
        return bool(d and d.quiet) and not (i.target_app == "crm" and i.action == "create")

    for back in (o for o in others if _ends(o) == (end, start)):
        out.append(("warning", f"with {back.id} this goes both ways: if both records change at once, the last change wins"))  # fmt: skip
        own_id = {m.target for m in it.mapping if m.source and m.source.casefold() == "id"}
        if it.action != "update" and back.action != "update" and back.store_id_in not in own_id:
            out.append(("error", f"{back.id} would create a duplicate of the source record: map the source id into "
                        f"'{back.store_id_in or '(the store_id_in of ' + back.id + ')'}', so it knows its partner"))  # fmt: skip
        if not (quiet(it) or quiet(back) or it.last_sent_in or back.last_sent_in) and "create" not in (it.action, back.action):  # fmt: skip
            out.append(("error", f"it and {back.id} could start each other forever: give one of them last_sent_in"))  # fmt: skip

    def circle(at, path: list[IntegrationItem]) -> bool:
        """A circle of three or more, with no step that is known to start no workflow."""
        for o in others:
            if o in path or quiet(o) or _ends(o)[0] != at:
                continue
            if _ends(o)[1] == start and len(path) >= 1:
                return True
            if circle(_ends(o)[1], [*path, o]):
                return True
        return False

    if not quiet(it) and circle(end, []):
        out.append(("error", "with other integrations of this plan it forms a circle that could run forever: remove one step"))  # fmt: skip
    for _, f in finds(it):
        made = (it.target_app, f.where.casefold())
        for o in others:
            if f.if_missing == "create" and _ends(o)[0] == made and o.action != "update":
                out.append(("warning", f"it creates a '{f.where}' when none is found, and {o.id} starts from new ones there: check that {o.id} does not create a second record"))  # fmt: skip
    return out
