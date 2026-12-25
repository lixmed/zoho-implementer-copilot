"""Writes the Deluge of an integration from its field mapping.

The agent may improve it; it goes through the same checks, approval and build as any other function.

Created records are written once: the new record's id is stored in a field of the source record,
and the function does nothing when that field is filled. Updates find their record by that stored
id, or by one field that must match exactly.

Nothing is written while something is unclear: a customer or item that was not found, several that
match, a search that failed, an order without lines. The outcome says which, and can be kept in a
field of the source record, so that somebody sees it.
"""

from __future__ import annotations

import re
from datetime import date

from copilot.apps import profiles
from copilot.apps.sides import (
    CUSTOM_FIELDS_AS_TEXT,
    FINANCE,
    HELD,
    RECORD_IN,
    ROLES,
    Side,
    account,
    module_name,
    record_spec,
    side,
    spec,
)
from copilot.planner.schema import FieldMap, IntegrationItem, ValueMap

CAN_STORE = ("crm", "creator")  # where generated code can write the new id back to the source
READS_RECORD = ("crm", "creator", *FINANCE)  # the others get single values as arguments
ISO_DATES = ("crm", "desk", *FINANCE)  # they write dates as 2026-12-31
_TYPED = ("number", "boolean", "date", "datetime", "lookup", "list")
_MAX_ROWS = 200  # what one call returns


def _text(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def _in(lines: list[str]) -> list[str]:
    return [f"\t{x}" for x in lines]


def _block(head: str, lines: list[str]) -> list[str]:
    return [head, "{", *_in(lines), "}"]


def _if(condition: str, then: list[str], otherwise: list[str] | None = None) -> list[str]:
    out = _block(f"if({condition})", then)
    return out + _block("else", otherwise) if otherwise else out


def _steps(steps: list[list[str]]) -> list[str]:
    """One after the other, until one of them sets `stop`."""
    first, *rest = [s for s in steps if s]
    return [*first, *(x for s in rest for x in _if('stop == ""', s))]


def _try(lines: list[str], failed: tuple[str, ...] = ()) -> list[str]:
    return [*_block("try", lines), *_block("catch (e)", ["info e;", *failed])]


def _written(day: str, form: str | None) -> str:
    """A fixed date of the plan (2026-12-31) the way the target app wants it."""
    if form != "dd-MMM-yyyy":
        return day
    try:
        return date.fromisoformat(day).strftime("%d-%b-%Y")
    except ValueError:
        return day


class _Writer:
    def __init__(self, it: IntegrationItem, org):
        def known(app: str, where: str) -> Side:
            found = side(app, where, (), org)
            return found if isinstance(found, Side) else Side()

        self.it, self.org, self.d = it, org, spec(it.target_app)
        self.account = account(it.target_app, org)
        self.source, self.target = (
            known(it.source_app, it.source_where),
            known(it.target_app, it.target_where),
        )
        self.from_crm = it.source_app == "crm"
        self.row, self.entry = Side(), Side()  # the fields of one line, on both ends
        if (ln := it.lines) is not None:
            own = self.source.fields.get(ln.source or "")
            if ln.related_list:
                self.row = known("crm", ln.source)
            elif own and own.lines:
                self.row = own.lines
            into = self.target.fields.get(ln.target)
            self.entry = (into and into.lines) or Side()
        # Lines of CRM records have other names in the old tasks than in the setup we check against
        self.reads_v8 = bool(self.from_crm and ln and ln.source and not ln.related_list)
        self.writes_v8 = bool(it.target_app == "crm" and ln)
        self.careful = bool(ln or any(m.find for m in it.mapping) or self.related(line=False))
        self.store = it.store_id_in if it.source_app in CAN_STORE else None

    # ------------------------------------------------------------ reading the source

    def sources(self, line: bool) -> list[str]:
        """The source fields that are read from the record, or from each of its lines."""
        rows = self.it.lines.mapping if self.it.lines else []
        one = bool(self.it.lines and self.it.lines.source is None)  # it is filled from the record
        maps = ([] if one else rows) if line else [*self.it.mapping, *(rows if one else [])]
        maps = [*maps, *(n for m in maps if m.find for n in m.find.new_fields)]
        return [m.source for m in maps if m.source]

    def behind(self, name: str, line: bool) -> str | None:
        """A CRM lookup holds an id and a name. For any other field, the module to read it from."""
        base, _, part = name.partition(".")
        info = (self.row if line else self.source).fields.get(base)
        more = self.from_crm and info and part and part not in HELD.get(info.kind, ())
        return info.to if more else None

    def related(self, line: bool) -> list[str]:
        """Reads the records behind lookups, where a mapping wants more than their id and name."""
        box, out = "line" if line else "source", []
        wanted = {n.partition(".")[0]: m for n in self.sources(line) if (m := self.behind(n, line))}
        for base, module in sorted(wanted.items()):
            var, linked = f"of_{base.lower()}", f'ifnull({box}.get("{base}"), Map()).get("id")'
            out += [f"{var} = Map();", *_if(f"{linked} != null", [
                f'{var} = ifnull(zoho.crm.getRecordById("{module}", {linked}.toLong()), Map());',
                *_if(f'{var}.get("id") == null', [f'stop = "{base}: not read";']),
            ])]  # fmt: skip
        return out

    def read(self, name: str, line: bool = False) -> str:
        """How code that runs in the source app reads a field of the record, or of the line."""
        base, _, part = name.partition(".")
        app = self.it.source_app
        if app == "creator":
            return f"{'line' if line else 'input'}.{name}"
        if app not in READS_RECORD:
            return name  # an argument, set under Edit Params (or its like) in that app
        if self.behind(name, line):
            return f'of_{base.lower()}.get("{part}")'
        value = f'{"line" if line else "source"}.get("{base}")'
        return f'ifnull({value}, Map()).get("{part}")' if part else value

    def kind(self, name: str, line: bool) -> str:
        return (self.row if line else self.source).kind(name)

    def filled(self, name: str, line: bool) -> str:
        """Creator's editor refuses to compare a number or a date with a text."""
        if self.it.source_app == "creator" and self.kind(name, line) in _TYPED:
            return f"{self.read(name, line)} != null"
        return f'ifnull({self.read(name, line)}, "") != ""'

    def value(self, m: ValueMap, into: str, line: bool) -> str:
        """What to send. `into` is the kind of the target field."""
        form = self.d.date_format
        if m.constant is not None:
            if (into == "number" and re.fullmatch(r"-?\d+(\.\d+)?", m.constant)) or (
                into == "boolean" and m.constant in ("true", "false")
            ):
                return m.constant
            return _text(_written(m.constant, form) if into == "date" else m.constant)
        value, kind = self.read(m.source, line), self.kind(m.source, line)
        if kind not in ("date", "datetime") or into == "datetime" or form is None:
            return value
        if self.it.source_app in ISO_DATES and form == "yyyy-MM-dd":
            cut = kind == "datetime" and into == "date"  # 2026-12-31T10:00:00+02:00
            return f"{value}.toString().subString(0, 10)" if cut else value
        return f'{value}.toString("{form}")'

    # ------------------------------------------------------------ writing the target

    def fill(self, template: str, where: str, **more: str) -> str:
        app, _, form = where.partition("/")
        parts = {"org": self.account, "where": module_name(self.it.target_app, where), "singular": where, "app": app,
                 "form": form, "connection": self.it.connection, "RECRUIT": where.upper().removesuffix("S"),
                 "values": "values", "record": "target_id", "report": self.it.target_report or "", **more}  # fmt: skip
        if self.it.source_app in self.d.no_connection_in:
            template = template.replace(', "{connection}"', "")
        for k, v in parts.items():
            template = template.replace("{" + k + "}", v)
        return template

    def create_call(self, where: str, values: str) -> str:
        if self.it.target_app != "crm":
            return self.fill(self.d.create_call, where, values=values)
        options = (
            "Map()" if self.it.action == "create" else "quiet"
        )  # a new record starts workflows
        if self.writes_v8:
            return (
                f'zoho.crm.v8.createRecord("{where}", {values}, {options}, "{self.it.connection}")'
            )
        return self.fill(self.d.create_call.replace("quiet", options), where, values=values)

    def puts(self, mapping: list, target: Side, into: str, line: bool = False) -> list[str]:
        """Fills the map `into`. Empty source fields are left out: an update erases nothing with
        them, and Zoho refuses an empty text where it wants a date or a number."""
        app, out, custom = self.it.target_app, [], []
        for m in mapping:
            found, kind = isinstance(m, FieldMap) and m.find, target.kind(m.target)
            value = _found(m) if found else self.value(m, kind, line)
            if self.writes_v8 and kind in ("lookup", "owner"):
                value = f'{{"id": {value}}}'  # the older task takes the id alone
            if not m.target.startswith("cf_") or app == "creator":
                put = [f'{into}.put("{m.target}", {value});']
            elif app == "desk":
                put, custom = [f'custom.put("{m.target}", {value});'], ["custom = Map();"]
            else:
                custom = ["custom = List();"]
                put = ["custom_field = Map();", f'custom_field.put("api_name", "{m.target}");',
                       f'custom_field.put("value", {value});', "custom.add(custom_field);"]  # fmt: skip
            always = found or m.constant is not None
            out += put if always else _if(self.filled(m.source, line), put)
        if custom:
            key = "cf" if app == "desk" else "custom_fields"
            out = [*custom, *out, *_if("custom.size() > 0", [f'{into}.put("{key}", custom);'])]
        return out

    # ------------------------------------------------------------ finding records

    def match(self, m: ValueMap, line: bool) -> list[str]:
        """The text to search for."""
        if m.constant is not None:
            return [f"match = {_text(m.constant)};"]
        value = self.read(m.source, line)
        if self.it.source_app == "creator" and self.kind(m.source, line) in _TYPED:
            return ['match = "";', *_if(self.filled(m.source, line), [f"match = {value}.toString();"])]  # fmt: skip
        return [f'match = ifnull({value}, "").toString().trim();']

    def search(self, where: str, by: str, into: str, unusable: str, report: str | None, role: str | None = None) -> list[str]:  # fmt: skip
        """Sets `into` to the id of the one record that has the text in `match`, or `outcome` to
        why there is none."""
        d, doc = self.d, record_spec(self.it.target_app, where)
        hidden = bool(doc and by in doc.search_by_id)
        safe = "match" + "".join(f'.replaceAll("{c}", "\\\\{c}", true)' for c in d.search_escapes)
        call = self.fill(d.search_call, where, key=by, match=safe, report=report or "")
        hit_id = f'hit.get("{self.fill(d.search_id, where)}")'
        same = [] if hidden else [f'ifnull(hit.get("{by}"), "").toString().trim().toLowerCase() == match.toLowerCase()']  # fmt: skip
        # one company can be a customer and a vendor
        same += [f'ifnull(hit.get("contact_type"), "customer") == "{role}"'] if role else []
        keep = [f"matches.add({hit_id}.toString());"]
        keep = _if(" && ".join(same), keep) if same else keep
        rows = [
            f"response = {call};",
            f"rows = {self.fill(d.search_rows, where)};",
            *(_if(d.search_none, ["rows = List();"]) if d.search_none else []),
            "matches = List();",
            "// a failed search is not the same as no match: then nothing may be created",
            *_if("rows == null", ['outcome = "search failed";'], [
                "seen = 0;",
                *([f"// the answer does not repeat {by}, so exactly one record has to come back"] if hidden else []),
                *_block("for each hit in rows", [
                    "seen = seen + 1;",
                    *_if(f"{hit_id} == null", ['outcome = "search failed";'], keep),
                ]),
                "// a full page may hide more matches",
                *_if(f"seen >= {d.search_limit}", ['outcome = "search failed";']),
            ]),
            *_if('outcome == "no match" && matches.size() > 1', ['outcome = "several matches";']),
            *_if('outcome == "no match" && matches.size() == 1', [f"{into} = matches.get(0);"]),
            *_if('outcome == "search failed"', ["info response;"]),
        ]  # fmt: skip
        refused = [f"match.contains({_text(c)})" for c in d.search_refuses]
        return ['outcome = "no match";',
                *_if(" || ".join(['match == ""', *refused]), [f'outcome = "{unusable}";'], rows)]  # fmt: skip

    def find(self, m: FieldMap, line: bool) -> list[str]:
        """The id a target field needs, for example the customer of an invoice."""
        f, var = m.find, _found(m)
        role = ROLES.get(m.target) if (self.it.target_app in FINANCE and f.where == "contact") else None  # fmt: skip
        out = [f"// {m.target}: the {f.where} with this {f.by}", f'{var} = "";', *self.match(m, line),
               *self.search(f.where, f.by, var, "value not usable", f.report, role)]  # fmt: skip
        if f.if_missing == "create":
            other = side(self.it.target_app, f.where, (), self.org)
            new = other if isinstance(other, Side) else Side()
            new_id = self.fill(self.d.new_id, f.where)
            made = ["new_record = Map();", f'new_record.put("{f.by}", match);', *self.puts(f.new_fields, new, "new_record", line)]  # fmt: skip
            if role == "vendor" and "contact_type" not in {n.target for n in f.new_fields}:
                made.append('new_record.put("contact_type", "vendor");')
            out += _if(f'{var} == "" && outcome == "no match"', [
                *made,
                f"response = {self.create_call(f.where, 'new_record')};",
                f"new_id = {new_id};",
                *_if("new_id != null", [f"{var} = new_id.toString();"], ['outcome = "could not be created";', "info response;"]),
            ])  # fmt: skip
        # which one is missing goes to the record only: what a function returns can end up in logs
        about = _if('match != ""', ['about = " (" + match + ")";']) if self.it.result_in else []
        return [*out, *_if(f'{var} == ""', [f'stop = "{m.target}: " + outcome;', *about])]

    # ------------------------------------------------------------ lines

    def lines(self) -> list[str]:
        ln = self.it.lines
        one = ln.source is None  # a single line, filled from the record itself
        entry = _steps([
            self.related(line=True),
            *[self.find(m, not one) for m in ln.mapping if m.find],
            ["entry = Map();", *self.puts(ln.mapping, self.entry, "entry", not one), "lines.add(entry);"],
        ])  # fmt: skip
        put = f'values.put("{ln.target}", lines);'
        if one:
            return ["lines = List();", *entry, put]
        if self.it.source_app == "creator":
            rows, get = f"input.{ln.source}", []
        elif ln.related_list:
            rows = "source_lines"
            call = f'zoho.crm.getRelatedRecords("{ln.source}", "{self.it.source_where}", record_id.toLong())'  # fmt: skip
            get = [f"source_lines = ifnull({call}, List());"]
            entry = _if('line.get("id") == null', ['stop = "lines not read";', "info source_lines;"], entry)  # fmt: skip
        else:
            rows, get = "source_lines", [f"source_lines = ifnull({self.read(ln.source)}, List());"]
        out = ["lines = List();", *get, *_block(f"for each line in {rows}", _if('stop == ""', entry))]  # fmt: skip
        if ln.related_list:
            out += _if(f"source_lines.size() >= {_MAX_ROWS}", ['stop = "too many lines, not all were read";'])  # fmt: skip
        return [*out, *_if('stop == "" && lines.size() == 0', ['stop = "no lines";']), put]

    # ------------------------------------------------------------ sending

    def back(self, name: str, value: str) -> str:
        return f'back.put("{name}", {value});' if self.from_crm else f"input.{name} = {value};"

    def write_back(self, lines: list[str]) -> list[str]:
        """Write to the source record, in one call. Starts none of its own workflows (CRM)."""
        if not lines or self.it.source_app not in CAN_STORE:
            return []
        if not self.from_crm:
            return lines
        return ["back = Map();", *lines,
                f'info zoho.crm.updateRecord("{self.it.source_where}", record_id.toLong(), back, quiet);']  # fmt: skip

    def create(self) -> list[str]:
        out = [f"response = {self.create_call(self.it.target_where, 'values')};", "info response;"]
        if self.d.new_id is None:
            return _try([*out, 'status = "ok";'])
        out.append(f"new_id = {self.fill(self.d.new_id, self.it.target_where)};")
        return _try([*out, *_if("new_id != null", ["target_id = new_id.toString();", 'status = "ok";'])])  # fmt: skip

    def update(self) -> list[str]:
        """Statements that find the record, write it, and say in `status` what happened."""
        it, d = self.it, self.d
        linked = f'ifnull({self.read(it.store_id_in)}, "").toString()' if it.store_id_in else '""'
        find = [f"target_id = {linked};", 'outcome = "no match";']
        if it.match_by:
            by = next(m for m in it.mapping if m.target == it.match_by and m.source)
            find += _if('target_id == ""', [*self.match(by, False), *self.search(
                it.target_where, it.match_by, "target_id", "match value not usable", it.target_report)])  # fmt: skip
        write = [
            *([f'values.put("{d.update_id_key}", target_id);'] if d.update_id_key else []),
            f"response = {self.fill(d.update_call, it.target_where)};",
            *_if(d.updated, ['status = "updated";'], ['info "update failed: " + response.toString();']),
        ]  # fmt: skip
        act = _if('target_id != ""', write)
        if it.action == "update_or_create":
            act += _block('else if(outcome == "no match")', [
                f"response = {self.create_call(it.target_where, 'values')};",
                f"new_id = {self.fill(d.new_id, it.target_where)};",
                *_if("new_id != null", ["target_id = new_id.toString();", 'status = "created";'],
                     ['info "create failed: " + response.toString();']),
            ])  # fmt: skip
        act += _block("else", ["status = outcome;"])
        # The mark is saved before sending: the other app may answer before this function has ended.
        mark = self.write_back([self.back(it.last_sent_in, "fingerprint")] if it.last_sent_in else [])  # fmt: skip
        return _try([*find, *mark, *act])

    def after(self) -> list[str]:
        it = self.it
        done = 'status == "ok"' if it.action == "create" else 'status == "updated" || status == "created"'  # fmt: skip
        failed = 'status != "updated" && status != "created"'
        out = _if(done, [self.back(it.store_id_in, "target_id")]) if self.store else []
        if it.last_sent_in:
            out += _if(failed, [self.back(it.last_sent_in, '""')])
        if it.result_in:
            out.append(self.back(it.result_in, "status + about" if self.careful else "status"))
        if it.action == "create" and self.store and not it.result_in and self.from_crm:
            return _if(done, self.write_back([self.back(it.store_id_in, "target_id")]))
        return self.write_back(out)

    def body(self) -> list[str]:
        it = self.it
        # Records that must exist come first and the ones that may be created last, so that
        # nothing is created for an order that can't be sent.
        steps = [self.related(line=False)]
        steps += [self.find(m, False) for m in it.mapping if m.find and m.find.if_missing == "stop"]
        steps += [self.lines()] if it.lines else []
        steps += [self.find(m, False) for m in it.mapping if m.find and m.find.if_missing == "create"]  # fmt: skip
        prepare = _steps([*steps, self.puts(it.mapping, self.target, "values")])
        send = self.create() if it.action == "create" else self.update()
        if self.careful:
            about = ['about = "";'] if it.result_in else []
            prepare = ["// `stop` says why nothing may be sent", 'stop = "";', *about, "values = Map();", *_try(prepare, ('stop = "error";',))]  # fmt: skip
            send = _if('stop == ""', send, ["status = stop;"])
        else:
            prepare = ["values = Map();", *prepare]
        core = [*send, *self.after(), "info status;"]
        if it.last_sent_in:
            same = f'fingerprint == ifnull({self.read(it.last_sent_in)}, "")' + (' && stop == ""' if self.careful else "")  # fmt: skip
            core = ["fingerprint = zoho.encryption.md5(values.toString());",
                    *_if(same, ['status = "nothing changed";'], core)]  # fmt: skip
        out = [*prepare, *core]
        if it.action == "create" and self.store:
            out = _if(f'ifnull({self.read(self.store)}, "") != ""',
                      ['status = "already sent";', 'info "already sent, nothing to do";'], out)  # fmt: skip
        if self.from_crm or (it.target_app == "crm" and it.action != "create"):
            out = ["// what this function writes starts no CRM workflows", "quiet = Map();", 'quiet.put("trigger", List());', *out]  # fmt: skip
        return out if it.action != "create" else ['target_id = "";', *out]

    # ------------------------------------------------------------ the whole function

    def used(self) -> list[str]:
        """The fields of the source record that the code reads."""
        names = {n.partition(".")[0] for n in self.sources(line=False)}
        return sorted((names | {self.it.store_id_in, self.it.last_sent_in}) - {None})


def _found(m: ValueMap) -> str:
    return f"found_{m.target.lower()}"


def books_record(app: str, where: str, names: list[str], org) -> list[str]:
    """The record a function in Books or Inventory was started with, in `source`. Its map lists the
    custom fields by label, so they are put under the names the rest of the code uses."""
    var = RECORD_IN.get(where, where)
    out = [f"// {profiles.short(app)} gives the record in this variable. If the editor shows another name, change it in this line",
           f"source = {var};"]  # fmt: skip
    if not any(n.startswith("cf_") for n in names):
        return out
    rows = next((s.fields.get(where) or [] for s in org.apps or [] if s.connection.app == app), [])
    put = ['name = "cf_" + ifnull(custom_field.get("label"), "").toLowerCase().replaceAll(" ", "_", true);',
           'source.put(name, custom_field.get("value"));']  # fmt: skip
    for f in rows:
        label, api_name = str(f.get("label") or ""), f.get("api_name")
        if api_name in names and api_name != "cf_" + label.lower().replace(" ", "_"):
            put += _if(f'custom_field.get("label") == {_text(label)}',
                       [f'source.put("{api_name}", custom_field.get("value"));'])  # fmt: skip
    text = ".toString().toJSONList()" if where in CUSTOM_FIELDS_AS_TEXT else ""
    return [*out, 'custom_fields = source.get("custom_fields");',
            *_if('custom_fields != null && custom_fields.toString() != "[]"',
                 _block(f"for each custom_field in custom_fields{text}", put))]  # fmt: skip


def generate(it: IntegrationItem, org) -> dict[str, str]:
    """Function name -> Deluge. For CRM a testable core and a thin wrapper (house convention)."""
    from copilot.apps.integrate import why_not

    if reason := why_not(it, org):
        raise LookupError(f"no code for {it.id}: {reason}")
    w = _Writer(it, org)
    body = w.body()
    about = f"// {profiles.title(it.source_app)} {it.source_where} -> {profiles.title(it.target_app)} {it.target_where} ({it.id})"
    if it.source_app == "crm":
        get = [f'source = zoho.crm.getRecordById("{it.source_where}", record_id.toLong());']
        if w.reads_v8:
            names = sorted({*w.used(), it.lines.source} - {"id"})
            get = ["// V8 gives the lines the names they have in the CRM setup. It wants to know which fields to read",
                   "query = Map();", f'query.put("fields", "{",".join(names)}");',
                   f'source = zoho.crm.v8.getRecordById("{it.source_where}", record_id.toLong(), query);']  # fmt: skip
        core = [
            f"string standalone.{it.function}_core(String record_id)", "{",
            *_in([about, "result = Map();", 'status = "error";', *get, *_if("source != null", body),
                  'result.put("status", status);', "info result;", "return result.toString();"]),
            "}",
        ]  # fmt: skip
        wrapper = [f"void automation.{it.function}(String record_id)", "{",
                   f"\tinfo standalone.{it.function}_core(record_id);", "}"]  # fmt: skip
        return {
            f"{it.function}_core": "\n".join(core) + "\n",
            it.function: "\n".join(wrapper) + "\n",
        }
    top = [about]
    if it.source_app not in READS_RECORD:
        used = [n for n in w.used() if it.action != "create" or n != it.store_id_in]
        top.append(f"// Arguments to add (Edit Params): {', '.join(used)}")
    if it.source_app in FINANCE:
        top += books_record(it.source_app, it.source_where, w.used(), org)
    if it.store_id_in and not w.store:
        todo = "skip when it is filled, and store the new id in it"
        if it.action != "create":
            todo = "store the record's id in it"
        top.append(f"// TODO for {it.store_id_in}: {todo}")
    return {it.function: "\n".join([*top, 'status = "error";', *body, "info status;"]) + "\n"}
