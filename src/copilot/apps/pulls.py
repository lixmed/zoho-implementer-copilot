"""Reading records of another Zoho app into a Creator app.

sync: a schedule reads all of them, page by page, and keeps a copy that is found again by its id.
fill: somebody types a value into the open form, and the matching record fills in the rest.

A record that disappears in the other app stays in the Creator app: nothing is ever deleted here.
"""

from __future__ import annotations

from types import SimpleNamespace

from copilot.apps import conditions, integrate, profiles
from copilot.apps.codegen import escaped, fill, search
from copilot.apps.deluge_text import attempt, block, when
from copilot.apps.sides import (
    CRM_LIST,
    CUSTOM_MODULE,
    HELD,
    FieldInfo,
    Side,
    account,
    kind,
    record_spec,
    side,
    spec,
)
from copilot.planner.schema import PullItem, ValueMap

Found = list[tuple[str, str]]
_CANT_FILL = {
    "lookup": "is a lookup, which needs the ID of a record in this app. Read the name into a text field instead",
    "list": "takes several values", "datetime": "is a date with time", "owner": "is a user",
}  # fmt: skip


def lists(app: str) -> profiles.ListSpec | None:
    if app == "crm":
        return CRM_LIST
    p = profiles.all_profiles().get(app)
    return p.lists if p else None


def id_field(app: str, where: str) -> str:
    """The field that holds the id of a record in the answer."""
    if app == "books" and where.startswith(CUSTOM_MODULE):
        return "module_record_id"
    found = lists(app)
    return found.id.replace("{singular}", where) if found else "id"


# ---------------------------------------------------------------- checks


def check(it: PullItem, items: list, org) -> Found:
    known = profiles.all_profiles()
    for app in (it.source_app, it.target_app):
        if app != "crm" and app not in known:
            return [("error", f"unknown app '{app}' (known: crm, {', '.join(sorted(known))})")]
    if it.target_app != "creator":
        return [("error", f"records can only be read into a Creator app, not into {profiles.title(it.target_app)}. "
                          "To fill another app, start an integration where the record is made")]  # fmt: skip
    if it.source_app == "creator":
        return [("error", "a Creator app shows records of another Creator app with a lookup field: no copy is needed")]  # fmt: skip
    if it.mode == "sync" and lists(it.source_app) is None:
        return [("error", f"how to read all records of {profiles.title(it.source_app)} is not known")]  # fmt: skip
    if it.mode == "fill" and getattr(spec(it.source_app, it.source_where), "search_call", None) is None:  # fmt: skip
        return [("error", f"{profiles.title(it.source_app)} can't be searched in generated code")]
    return _Check(it, items, org).run()


class _Check(integrate._Check):
    def run(self) -> Found:
        it = self.it
        self.out += integrate.holds_code(it, it.target_app, self.items) + integrate.connections(it, self.items)  # fmt: skip
        self.source = self.side(it.source_app, it.source_where, "the source fields were not checked")  # fmt: skip
        self.target = self.side(it.target_app, it.target_where, "the target fields were not checked")  # fmt: skip
        if self.source:
            self.source.fields.setdefault(id_field(it.source_app, it.source_where), FieldInfo("text"))  # fmt: skip
        seen: set[str] = set()
        for m in it.mapping:
            if m.target in seen:
                self.error(f"'{m.target}' is filled twice")
            seen.add(m.target)
            self.pair(m)
        by = next((m for m in it.mapping if m.target == it.match_by), None)
        if by is None or not by.source:
            self.error(f"match_by '{it.match_by}' must be filled from a source field in the mapping")  # fmt: skip
        elif it.mode == "sync":
            self.sync(by, seen)
        else:
            self.fill(by)
        self.scopes()
        return self.out

    def scopes(self) -> None:
        it = self.it
        if it.source_app == "books":
            doc = record_spec("books", it.source_where)
            custom = it.source_where.startswith(CUSTOM_MODULE)
            needed = {"ZohoBooks.custommodules.ALL"} if custom else {f"{doc.scope}.READ"} if doc else set()  # fmt: skip
            self.out += integrate.missing_scopes(it, needed, self.items)

    def pair(self, m: ValueMap) -> None:
        it = self.it
        info = self.can_write(m.target, self.target, it.target_where)
        if info and info.kind in _CANT_FILL:
            self.error(f"'{m.target}' {_CANT_FILL[info.kind]}: generated code can't fill it from another app")  # fmt: skip
            info = None
        if m.source is None:
            if info:
                self.constant(m, info)
            return
        base, _, part = m.source.partition(".")
        have = self.source.fields.get(base) if self.source else None
        if self.source and have is None:
            self.unknown("source", base, self.source, it.source_where)
            return
        if it.source_app == "books" and base.startswith("cf_") and not it.source_where.startswith(CUSTOM_MODULE):  # fmt: skip
            self.error(f"'{base}': Zoho's docs don't show custom fields in the list of {it.source_where} records")  # fmt: skip
        elif part and part not in HELD.get(have.kind if have else "lookup", ()):
            self.error(f"'{m.source}' can't be read: only .id and .name of a lookup come with the record")  # fmt: skip
        elif have and have.kind in ("file", "lines", "list"):
            self.error(f"'{base}' holds {integrate._A.get(have.kind, 'files or lines')}: generated code can't read it")  # fmt: skip
        elif have and it.source_app == "crm" and have.kind in ("lookup", "owner") and not part:
            self.error(f"'{base}' is a lookup: use '{base}.name' or '{base}.id'")
        elif info and have and info.kind in ("number", "date", "boolean") and have.kind not in ("", info.kind, "datetime"):  # fmt: skip
            self.warning(f"'{m.source}' is {integrate._A.get(have.kind, have.kind)}, but '{m.target}' needs {integrate._A[info.kind]}")  # fmt: skip
        if info and info.kind == "date" and it.source_app == "people":
            self.warning("dates are read as dd-MMM-yyyy (24-Dec-2026): change it in the code if Zoho People is set to another format")  # fmt: skip

    def sync(self, by: ValueMap, filled: set[str]) -> None:
        it = self.it
        if self.target:
            self.required(self.target, filled, f"'{it.target_where}'", "the mapping")
            empty = [m.target for m in it.mapping if m.source and self.target.fields.get(m.target, FieldInfo()).required
                     and self.source and not self.source.fields.get(m.source.partition(".")[0], FieldInfo()).required
                     and m.source != id_field(it.source_app, it.source_where)]  # fmt: skip
            if empty:
                self.warning(f"a record without {', '.join(empty)} can't be saved, because the form requires it. The outcome counts those")  # fmt: skip
        best = id_field(it.source_app, it.source_where)
        if by.source != best:
            self.warning(f"records are matched by '{by.source}'. If it changes, a second record is made: '{best}' never does")  # fmt: skip
        for c in it.only:
            info = self.source.fields.get(c.field.partition(".")[0]) if self.source else None
            if self.source and info is None:
                self.unknown("source", c.field, self.source, it.source_where)
            elif info:
                self.out += [(lv, f"only: {m}") for lv, m in conditions.problems(c, info.kind, info.options)]  # fmt: skip
        if it.only:
            self.warning("a record that no longer fits `only` stays in the app as it was. To see who left, read the status too, and filter in the list")  # fmt: skip
        cost = it.max_records * (10 + 3 * len(it.mapping) + len(it.only))
        if cost > 5000:
            self.warning(f"reading {it.max_records} records takes about {round(cost, -3)} statements in one run. Creator allows 5000 to 50000, depending on the plan")  # fmt: skip
        if it.source_app == "people":
            names = ", ".join(m.source for m in it.mapping if m.source)
            self.warning(f"the app will hold a copy of these fields of '{it.source_where}': {names}. Check who may open the app")  # fmt: skip

    def fill(self, by: ValueMap) -> None:
        it, d = self.it, spec(self.it.source_app, self.it.source_where)
        if it.only:
            self.error("`only` is for mode sync")
        if len(it.mapping) < 2:
            self.error("the mapping fills nothing but the field that is typed in")
        doc = record_spec(it.source_app, it.source_where)
        have = self.source.kind(by.source) if self.source else ""
        if doc and by.source not in doc.search_by:
            said = f"its docs name: {', '.join(doc.search_by)}" if doc.search_by else "its docs name no field for this"  # fmt: skip
            self.error(f"{self.from_title} can't be searched by '{by.source}' ({said})")
        elif have in integrate._NO_SEARCH or "." in by.source:
            self.error(f"'{by.source}' can't be searched in generated code: use a text or number field")  # fmt: skip
        elif by.source == id_field(it.source_app, it.source_where):
            self.warning(f"nobody types in '{by.source}': match by a mail address or a number people know")  # fmt: skip
        for note in profiles.get(it.source_app).unverified if it.source_app != "crm" else []:
            if note.startswith("Searching:") and d:
                self.warning(note)


# ---------------------------------------------------------------- code


class _Writer:
    def __init__(self, it: PullItem, org, items: list):
        self.it, self.org = it, org
        found = [side(a, w, items, org) for a, w in ((it.source_app, it.source_where), (it.target_app, it.target_where))]  # fmt: skip
        self.source, self.target = (f if isinstance(f, Side) else Side() for f in found)
        self.form = it.target_where.rpartition("/")[2]
        self.d = spec(it.source_app, it.source_where)
        # the templates of the profile talk to the app of the records, which is the source here
        self.there = SimpleNamespace(target_app=it.source_app, connection=it.connection, target_report=None)  # fmt: skip

    def template(self, text: str, **more: str) -> str:
        if self.it.target_app in self.d.no_connection_in:
            text = text.replace(', "{connection}"', "")
        return fill(text, self.there, self.org, account(self.it.source_app, self.org), False, self.it.source_where, **more)  # fmt: skip

    def read(self, name: str) -> str:
        base, _, part = name.partition(".")
        return f'ifnull(source.get("{base}"), Map()).get("{part}")' if part else f'source.get("{name}")'  # fmt: skip

    def take(self, m: ValueMap, into: str) -> list[str]:
        """Statements that set `into` to the value in the type of the field."""
        info = self.target.fields.get(m.target) or FieldInfo("text")
        if m.constant is not None:
            bare = info.kind in ("number", "boolean")
            value = m.constant if bare else f'"{m.constant}"'
            return [f"{into} = {value};" if info.kind != "date" else f'{into} = "{m.constant}".toDate("yyyy-MM-dd");']  # fmt: skip
        text = f'ifnull({self.read(m.source)}, "").toString()'
        if info.kind == "boolean":
            return [f"{into} = false;", *when(f'{text} == "true"', [f"{into} = true;"])]
        if info.kind not in ("number", "date"):
            return [f"{into} = {text};"]
        if info.kind == "number":
            whole = kind("creator", info.type) == "number" and info.type.casefold() in ("number", "integer")  # fmt: skip
            value = f"{text}.{'toLong' if whole else 'toDecimal'}()"
        elif self.it.source_app == "people":
            value = f'{text}.toDate("dd-MMM-yyyy")'
        else:
            value = f'{text}.subString(0, 10).toDate("yyyy-MM-dd")'
        return [f"{into} = null;", *when(f'{text} != ""', [f"{into} = {value};"])]

    # ------------------------------------------------------------ sync

    def save(self) -> list[str]:
        """One record of the other app becomes or updates one here."""
        others = [m for m in self.it.mapping if m.target != self.it.match_by]
        by, here = self.it.match_by, f"{self.form}[{self.it.match_by} == key]"
        put = [f"{by} = key", *(f"{m.target} = new_{m.target.lower()}" for m in others)]
        return [
            *(x for m in others for x in self.take(m, f"new_{m.target.lower()}")),
            *when(f"ifnull({here}.count(), 0) == 0",
                  ["made = insert into " + self.form, "[", *(f"\t{p}" for p in put), "];", "added = added + 1;"],
                  [f"own = {here};", *(f"own.{m.target} = new_{m.target.lower()};" for m in others), "updated = updated + 1;"]),
        ]  # fmt: skip

    def sync(self) -> dict[str, str]:
        it, ls = self.it, lists(self.it.source_app)
        by = next(m for m in it.mapping if m.target == it.match_by)
        number = (self.target.fields.get(it.match_by) or FieldInfo("text")).kind == "number"
        key = f'ifnull({self.read(by.source)}, "").toString()'
        pages = range(max(1, -(-it.max_records // ls.size)))
        at = [str(p * ls.size + 1 if ls.counts == "records" else p + 1) for p in pages]
        rows = 'response.get("module_record")' if it.source_where.startswith(CUSTOM_MODULE) else ls.rows  # fmt: skip
        save = attempt(self.save(), ("failed = failed + 1;",))
        if number:
            save = ["key = key.toLong();", *save]
        if it.only:
            asked = [conditions.ask(c, self.read(c.field), self.source.kind(c.field), False) for c in it.only]  # fmt: skip
            save = when(" && ".join(asked), save)
        page = [
            "more = false;", "seen = 0;",
            f"response = {self.template(ls.call)};",
            f"rows = {self.template(rows)};",
            *when("rows == null", ['stop = "not read";', "info response;"], block("for each source in rows", [
                "seen = seen + 1;", f"key = {key};",
                *when('key == ""', ['stop = "the answer was not understood";'], save),
            ])),
            *when(f"seen >= {ls.size}", ["more = true;"]),
        ]  # fmt: skip
        lines = [
            self.about(), 'status = "error";', 'stop = "";', "more = true;", "added = 0;", "updated = 0;", "failed = 0;",
            f"// {ls.size} records a call. The list says where each call starts",
            f"starts = {{{', '.join(at)}}};",
            *block("for each at in starts", when('more && stop == ""', attempt(page, ('stop = "error";',)))),
            'status = "new: " + added + ", updated: " + updated;',
            *when("failed > 0", ['status = status + ", could not be saved: " + failed;']),
            *when('stop != ""', ['status = status + ", then stopped: " + stop;']),
            *when('stop == "" && more', [f'status = status + ", more than {len(at) * ls.size} records: the rest was not read";']),
            "info status;",
        ]  # fmt: skip
        return {it.function: "\n".join(block(f"void {it.function}()", lines)) + "\n"}

    # ------------------------------------------------------------ fill

    def fill_in(self) -> dict[str, str]:
        it, d = self.it, self.d
        by = next(m for m in it.mapping if m.target == it.match_by)
        others = [m for m in it.mapping if m.target != it.match_by]
        typed = (self.target.fields.get(it.match_by) or FieldInfo("text")).kind == "number"
        match = f"input.{it.match_by}"
        match = ['match = "";', *when(f"{match} != null", [f"match = {match}.toString();"])] if typed else [f'match = ifnull({match}, "").trim();']  # fmt: skip
        call = self.template(d.search_call, key=by.source, match=escaped(d), report="")
        found = search(d, record_spec(it.source_app, it.source_where), call, self.template(d.search_rows), self.template(d.search_id),
                       by.source, "found", "nothing typed in", keep_as="source")  # fmt: skip
        nothing = ("number", "date")
        empty = [f"input.{m.target} = {'null' if (self.target.fields.get(m.target) or FieldInfo()).kind in nothing else 'false' if (self.target.fields.get(m.target) or FieldInfo()).kind == 'boolean' else '""'};"
                 for m in others]  # fmt: skip
        lines = [
            self.about(), 'status = "error";', 'found = "";', *match,
            *attempt(found, ('outcome = "error";',)),
            *when('found != ""', [*(x for m in others for x in self.take(m, f"input.{m.target}")), 'status = "ok";'], [
                "// what an earlier search filled in belongs to somebody else", *empty, "status = outcome;",
                *when('match != ""', [f'alert "{profiles.title(it.source_app)}: " + outcome;']),
            ]),
            "info status;",
        ]  # fmt: skip
        return {it.function: "\n".join(lines) + "\n"}

    def about(self) -> str:
        it = self.it
        what = f", when {it.match_by} is typed in" if it.mode == "fill" else ""
        return f"// {profiles.title(it.source_app)} {it.source_where} -> {profiles.title(it.target_app)} {it.target_where}{what} ({it.id})"  # fmt: skip


def why_not(it: PullItem, org, items: list = ()) -> str | None:
    """Why no code can be written for it."""
    return integrate.in_the_way(check(it, list(items), org))


def generate(it: PullItem, org, items: list = ()) -> dict[str, str]:
    """Function name -> Deluge."""
    items = list(items)
    if reason := why_not(it, org, items):
        raise LookupError(f"no code for {it.id}: {reason}")
    w = _Writer(it, org, items)
    return w.sync() if it.mode == "sync" else w.fill_in()
