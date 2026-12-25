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

from copilot.apps import profiles
from copilot.apps.deluge_text import attempt, block, quoted, steps, when
from copilot.apps.sides import FINANCE, ROLES, Side, account, host, module_name, record_spec, spec
from copilot.apps.start_record import (
    CUSTOM_FIELD_CALLS,
    TYPED,
    StartRecord,
    custom_fields_body,
    custom_fields_call,
)
from copilot.planner.schema import FieldMap, IntegrationItem, ValueMap

_MAX_ROWS = 200  # what one call returns


def only_custom_fields(it: IntegrationItem) -> bool:
    """Invoices, orders and the like can't be updated without all their lines. Their custom fields
    can, through a call of their own."""
    d = spec(it.target_app, it.target_where)
    return bool(d and it.target_where in d.no_update and it.target_where in CUSTOM_FIELD_CALLS
                and it.target_app == "books" and all(m.target.startswith("cf_") for m in it.mapping))  # fmt: skip


class _Writer(StartRecord):
    def __init__(self, it: IntegrationItem, org, items: list):
        super().__init__(it, org, items)
        self.d = spec(it.target_app, it.target_where)
        self.account = account(it.target_app, org)
        self.inside = it.source_app == it.target_app == "books"  # it knows its organization
        self.only_custom = only_custom_fields(it) and it.action != "create"
        self.target = self.known(it.target_app, it.target_where)
        self.entry = Side()  # the fields of one line of the target
        if (ln := it.lines) is not None:
            own = self.source.fields.get(ln.source or "")
            if ln.related_list:
                self.row = self.known("crm", ln.source)
            elif own and own.lines:
                self.row = own.lines
            into = self.target.fields.get(ln.target)
            self.entry = (into and into.lines) or Side()
        # Lines of CRM records have other names in the old tasks than in the setup we check against
        self.reads_v8 = bool(self.from_crm and ln and ln.source and not ln.related_list)
        self.writes_v8 = bool(it.target_app == "crm" and ln)
        self.careful = bool(ln or any(m.find for m in it.mapping) or self.related(line=False))
        self.store = it.store_id_in if self.can_store else None

    # ------------------------------------------------------------ reading the source

    def sources(self, line: bool) -> list[str]:
        """The source fields that are read from the record, or from each of its lines."""
        rows = self.it.lines.mapping if self.it.lines else []
        one = bool(self.it.lines and self.it.lines.source is None)  # it is filled from the record
        maps = ([] if one else rows) if line else [*self.it.mapping, *(rows if one else [])]
        maps = [*maps, *(n for m in maps if m.find for n in m.find.new_fields)]
        return [m.source for m in maps if m.source]

    def related(self, line: bool) -> list[str]:
        """Reads the records behind lookups, where a mapping wants more than their id and name."""
        box, out = "line" if line else "source", []
        wanted = {n.partition(".")[0]: m for n in self.sources(line) if (m := self.behind(n, line))}
        for base, module in sorted(wanted.items()):
            var, linked = f"of_{base.lower()}", f'ifnull({box}.get("{base}"), Map()).get("id")'
            out += [f"{var} = Map();", *when(f"{linked} != null", [
                f'{var} = ifnull(zoho.crm.getRecordById("{module}", {linked}.toLong()), Map());',
                *when(f'{var}.get("id") == null', [f'stop = "{base}: not read";']),
            ])]  # fmt: skip
        return out

    # ------------------------------------------------------------ writing the target

    def fill(self, template: str, where: str, **more: str) -> str:
        if self.it.source_app in self.d.no_connection_in:
            template = template.replace(', "{connection}"', "")
        return fill(template, self.it, self.org, self.account, self.inside, where, **more)

    def create_call(self, where: str, values: str) -> str:
        if self.it.target_app != "crm":
            d = spec(self.it.target_app, where)
            return self.fill(d.create_call, where, values=values)
        options = (
            "Map()" if self.it.action == "create" else "quiet"
        )  # a new record starts workflows
        if self.writes_v8:  # its docs take the connection in Creator, too
            link = f', "{self.it.connection}"' if self.it.connection else ""
            return f'zoho.crm.v8.createRecord("{where}", {values}, {options}{link})'
        return self.fill(self.d.create_call.replace("quiet", options), where, values=values)

    def take_id(self, where: str) -> list[str]:
        """Sets new_id from the answer to a new record."""
        d = spec(self.it.target_app, where)
        if d.new_id_in is None:
            return [f"new_id = {self.fill(d.new_id, where)};"]
        return [
            "new_id = null;", f'made = response.get("{d.new_id_in}");',
            *block("for each one in ifnull(made, List())", [f'new_id = ifnull(new_id, one.get("{d.search_id}"));']),
            "// its docs show a list here. If it is the record itself, this finds the id",
            *when(f"new_id == null && {d.updated} && made != null", [f'new_id = made.get("{d.search_id}");']),
        ]  # fmt: skip

    def puts(self, mapping: list, target: Side, into: str, line: bool = False, flat: bool = False) -> list[str]:  # fmt: skip
        """Fills the map `into`. Empty source fields are left out: an update erases nothing with
        them, and Zoho refuses an empty text where it wants a date or a number. `flat`: custom
        fields go in like the others."""
        app, out, custom = self.it.target_app, [], []
        for m in mapping:
            found, kind = isinstance(m, FieldMap) and m.find, target.kind(m.target)
            value = _found(m) if found else self.value(m, kind, self.d.date_format, line)
            if self.writes_v8 and kind in ("lookup", "owner"):
                value = f'{{"id": {value}}}'  # the older task takes the id alone
            if not m.target.startswith("cf_") or app == "creator" or flat:
                put = [f'{into}.put("{m.target}", {value});']
            elif app == "desk":
                put, custom = [f'custom.put("{m.target}", {value});'], ["custom = Map();"]
            else:
                custom = ["custom = List();"]
                put = ["custom_field = Map();", f'custom_field.put("api_name", "{m.target}");',
                       f'custom_field.put("value", {value});', "custom.add(custom_field);"]  # fmt: skip
            always = found or m.constant is not None
            out += put if always else when(self.filled(m.source, line), put)
        if custom:
            key = "cf" if app == "desk" else "custom_fields"
            out = [*custom, *out, *when("custom.size() > 0", [f'{into}.put("{key}", custom);'])]
        return out

    # ------------------------------------------------------------ finding records

    def match(self, m: ValueMap, line: bool) -> list[str]:
        """The text to search for."""
        if m.constant is not None:
            return [f"match = {quoted(m.constant)};"]
        value = self.read(m.source, line)
        if self.it.source_app == "creator" and self.kind(m.source, line) in TYPED:
            return ['match = "";', *when(self.filled(m.source, line), [f"match = {value}.toString();"])]  # fmt: skip
        return [f'match = ifnull({value}, "").toString().trim();']

    def search(self, where: str, by: str, into: str, unusable: str, report: str | None, role: str | None = None) -> list[str]:  # fmt: skip
        d = spec(self.it.target_app, where)
        call = self.fill(d.search_call, where, key=by, match=escaped(d), report=report or "")
        rows, hit = self.fill(d.search_rows, where), self.fill(d.search_id, where)
        return search(d, record_spec(self.it.target_app, where), call, rows, hit, by, into, unusable, role)  # fmt: skip

    def find(self, m: FieldMap, line: bool) -> list[str]:
        """The id a target field needs, for example the customer of an invoice."""
        f, var = m.find, _found(m)
        role = ROLES.get(m.target) if (self.it.target_app in FINANCE and f.where == "contact") else None  # fmt: skip
        out = [f"// {m.target}: the {f.where} with this {f.by}", f'{var} = "";', *self.match(m, line),
               *self.search(f.where, f.by, var, "value not usable", f.report, role)]  # fmt: skip
        if f.if_missing == "create":
            new = self.known(self.it.target_app, f.where)
            flat = spec(self.it.target_app, f.where).new_id_in is not None
            made = ["new_record = Map();", f'new_record.put("{f.by}", match);', *self.puts(f.new_fields, new, "new_record", line, flat)]  # fmt: skip
            if role == "vendor" and "contact_type" not in {n.target for n in f.new_fields}:
                made.append('new_record.put("contact_type", "vendor");')
            out += when(f'{var} == "" && outcome == "no match"', [
                *made,
                f"response = {self.create_call(f.where, 'new_record')};",
                *self.take_id(f.where),
                *when("new_id != null", [f"{var} = new_id.toString();"], ['outcome = "could not be created";', "info response;"]),
            ])  # fmt: skip
        # which one is missing goes to the record only: what a function returns can end up in logs
        about = when('match != ""', ['about = " (" + match + ")";']) if self.it.result_in else []
        return [*out, *when(f'{var} == ""', [f'stop = "{m.target}: " + outcome;', *about])]

    # ------------------------------------------------------------ lines

    def lines(self) -> list[str]:
        ln = self.it.lines
        one = ln.source is None  # a single line, filled from the record itself
        entry = steps([
            self.related(line=True),
            *[self.find(m, not one) for m in ln.mapping if m.find],
            ["entry = Map();", *self.puts(ln.mapping, self.entry, "entry", not one), "lines.add(entry);"],
        ])  # fmt: skip
        put = f'values.put("{ln.target}", lines);'
        if one:
            return ["lines = List();", *entry, put]
        if self.it.source_app == "creator":
            rows, get = f"{self.own}.{ln.source}", []
        elif ln.related_list:
            rows = "source_lines"
            call = f'zoho.crm.getRelatedRecords("{ln.source}", "{self.it.source_where}", record_id.toLong())'  # fmt: skip
            get = [f"source_lines = ifnull({call}, List());"]
            entry = when('line.get("id") == null', ['stop = "lines not read";', "info source_lines;"], entry)  # fmt: skip
        else:
            rows, get = "source_lines", [f"source_lines = ifnull({self.read(ln.source)}, List());"]
        out = ["lines = List();", *get, *block(f"for each line in {rows}", when('stop == ""', entry))]  # fmt: skip
        if ln.related_list:
            out += when(f"source_lines.size() >= {_MAX_ROWS}", ['stop = "too many lines, not all were read";'])  # fmt: skip
        return [*out, *when('stop == "" && lines.size() == 0', ['stop = "no lines";']), put]

    # ------------------------------------------------------------ sending

    def create(self) -> list[str]:
        out = [f"response = {self.create_call(self.it.target_where, 'values')};", "info response;"]
        if self.d.new_id is None and self.d.new_id_in is None:
            return attempt([*out, 'status = "ok";'])
        out += self.take_id(self.it.target_where)
        return attempt([*out, *when("new_id != null", ["target_id = new_id.toString();", 'status = "ok";'])])  # fmt: skip

    def write(self) -> list[str]:
        """Updates the record in target_id."""
        it, d = self.it, self.d
        done = when(d.updated, ['status = "updated";'], ['info "update failed: " + response.toString();'])  # fmt: skip
        if self.only_custom:
            call = custom_fields_call(it.target_where, "target_id", it.connection, self.org, self.inside)  # fmt: skip
            return [*custom_fields_body(it.target_where, "values", it.connection, self.org, self.inside),
                    *when('missing != ""', ['status = "Books has no field " + missing;'], [f"response = {call};", *done])]  # fmt: skip
        out = [f'values.put("{d.update_id_key}", target_id);'] if d.update_id_key else []
        if d.update_needs and d.update_needs not in {m.target for m in it.mapping}:
            out += self._kept(d.update_needs)
        return [*out, f"response = {self.fill(d.update_call, it.target_where)};", *done]

    def _kept(self, name: str) -> list[str]:
        """A field that every update has to name, although the mapping doesn't change it."""
        call = self.fill(self.d.update_call, self.it.target_where).replace("type: PUT", "type: GET")
        read = "\n".join(x for x in call.split("\n") if not x.strip().startswith(("body:", "headers:")))  # fmt: skip
        return [f"// its docs want {name} in every update, so it is read first", f"response = {read};",
                f'record = ifnull(response.get("{self.d.new_id_in}"), Map());', f'values.put("{name}", record.get("{name}"));',
                *block('for each field in ifnull(record.get("module_fields"), List())',
                       when(f'field.get("api_name") == "{name}"', [f'values.put("{name}", field.get("value"));']))]  # fmt: skip

    def update(self) -> list[str]:
        """Statements that find the record, write it, and say in `status` what happened."""
        it = self.it
        linked = f'ifnull({self.read(it.store_id_in)}, "").toString()' if it.store_id_in else '""'
        find = [f"target_id = {linked};", 'outcome = "no match";']
        if it.match_by:
            by = next(m for m in it.mapping if m.target == it.match_by and m.source)
            find += when('target_id == ""', [*self.match(by, False), *self.search(
                it.target_where, it.match_by, "target_id", "match value not usable", it.target_report)])  # fmt: skip
        act = when('target_id != ""', self.write())
        if it.action == "update_or_create":
            act += block('else if(outcome == "no match")', [
                f"response = {self.create_call(it.target_where, 'values')};",
                *self.take_id(it.target_where),
                *when("new_id != null", ["target_id = new_id.toString();", 'status = "created";'],
                      ['info "create failed: " + response.toString();']),
            ])  # fmt: skip
        act += block("else", ["status = outcome;"])
        # The mark is saved before sending: the other app may answer before this function has ended.
        mark = self.write_back([self.back(it.last_sent_in, "fingerprint")] if it.last_sent_in else [])  # fmt: skip
        return attempt([*find, *mark, *act])

    def after(self) -> list[str]:
        it = self.it
        done = 'status == "ok"' if it.action == "create" else 'status == "updated" || status == "created"'  # fmt: skip
        failed = 'status != "updated" && status != "created"'
        out = when(done, [self.back(it.store_id_in, "target_id")]) if self.store else []
        if it.last_sent_in:
            out += when(failed, [self.back(it.last_sent_in, '""')])
        if it.result_in:
            out.append(self.back(it.result_in, "status + about" if self.careful else "status"))
        if it.action == "create" and self.store and not it.result_in and self.app != "creator":
            return when(done, self.write_back([self.back(it.store_id_in, "target_id")]))
        return self.write_back(out)

    def body(self) -> list[str]:
        it = self.it
        # Records that must exist come first and the ones that may be created last, so that
        # nothing is created for an order that can't be sent.
        parts = [self.related(line=False)]
        parts += [self.find(m, False) for m in it.mapping if m.find and m.find.if_missing == "stop"]
        parts += [self.lines()] if it.lines else []
        parts += [self.find(m, False) for m in it.mapping if m.find and m.find.if_missing == "create"]  # fmt: skip
        flat = self.d.new_id_in is not None or self.only_custom
        prepare = steps([*parts, self.puts(it.mapping, self.target, "values", flat=flat)])
        send = self.create() if it.action == "create" else self.update()
        if self.careful:
            about = ['about = "";'] if it.result_in else []
            prepare = ["// `stop` says why nothing may be sent", 'stop = "";', *about, "values = Map();", *attempt(prepare, ('stop = "error";',))]  # fmt: skip
            send = when('stop == ""', send, ["status = stop;"])
        else:
            prepare = ["values = Map();", *prepare]
        core = [*send, *self.after(), "info status;"]
        if it.last_sent_in:
            same = f'fingerprint == ifnull({self.read(it.last_sent_in)}, "")' + (' && stop == ""' if self.careful else "")  # fmt: skip
            core = ["fingerprint = zoho.encryption.md5(values.toString());",
                    *when(same, ['status = "nothing changed";'], core)]  # fmt: skip
        out = [*prepare, *core]
        if it.action == "create" and self.store:
            out = when(f'ifnull({self.read(self.store)}, "") != ""',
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


# ---------------------------------------------------------------- shared with other generators


def fill(template: str, it, org, account_id: str, inside: bool, where: str, **more: str) -> str:
    """One call from its template in the profile. `inside`: code in Books that calls Books takes the
    organization it runs in."""
    if inside:
        template = template.replace('"{org}"', "org_id").replace('{org}"', '" + org_id')
    app, _, form = where.partition("/")
    parts = {"api": host(it.target_app, org), "org": account_id, "where": module_name(it.target_app, where), "singular": where,
             "app": app, "form": form, "connection": it.connection or "", "RECRUIT": where.upper().removesuffix("S"),
             "values": "values", "record": "target_id", "report": getattr(it, "target_report", None) or "", **more}  # fmt: skip
    for k, v in parts.items():
        template = template.replace("{" + k + "}", v)
    return template


def escaped(d: profiles.DelugeSpec) -> str:
    return "match" + "".join(f'.replaceAll("{c}", "\\\\{c}", true)' for c in d.search_escapes)


def search(d: profiles.DelugeSpec, doc, call: str, rows_in: str, key: str, by: str, into: str, unusable: str,
           role: str | None = None, keep_as: str | None = None) -> list[str]:  # fmt: skip
    """Sets `into` to the id of the one record that has the text in `match`, or `outcome` to why
    there is none. `keep_as`: a variable that gets the record itself."""
    hidden = bool(doc and by in doc.search_by_id)
    hit_id = f'hit.get("{key}")'
    same = [] if hidden else [f'ifnull(hit.get("{by}"), "").toString().trim().toLowerCase() == match.toLowerCase()']  # fmt: skip
    # one company can be a customer and a vendor
    same += [f'ifnull(hit.get("contact_type"), "customer") == "{role}"'] if role else []
    keep = [f"matches.add({hit_id}.toString());", *([f"{keep_as} = hit;"] if keep_as else [])]
    keep = when(" && ".join(same), keep) if same else keep
    rows = [
        f"response = {call};",
        f"rows = {rows_in};",
        *(when(d.search_none, ["rows = List();"]) if d.search_none else []),
        "matches = List();",
        "// a failed search is not the same as no match: then nothing may be created",
        *when("rows == null", ['outcome = "search failed";'], [
            "seen = 0;",
            *([f"// the answer does not repeat {by}, so exactly one record has to come back"] if hidden else []),
            *block("for each hit in rows", [
                "seen = seen + 1;",
                *when(f"{hit_id} == null", ['outcome = "search failed";'], keep),
            ]),
            "// a full page may hide more matches",
            *when(f"seen >= {d.search_limit}", ['outcome = "search failed";']),
        ]),
        *when('outcome == "no match" && matches.size() > 1', ['outcome = "several matches";']),
        *when('outcome == "no match" && matches.size() == 1', [f"{into} = matches.get(0);"]),
        *when('outcome == "search failed"', ["info response;"]),
    ]  # fmt: skip
    refused = [f"match.contains({quoted(c)})" for c in d.search_refuses]
    return ['outcome = "no match";',
            *when(" || ".join(['match == ""', *refused]), [f'outcome = "{unusable}";'], rows)]  # fmt: skip


def generate(it: IntegrationItem, org, items: list = ()) -> dict[str, str]:
    """Function name -> Deluge. `items`: the plan, which says what starts the function."""
    from copilot.apps.integrate import why_not

    items = list(items)
    if reason := why_not(it, org, items):
        raise LookupError(f"no code for {it.id}: {reason}")
    w = _Writer(it, org, items)
    about = f"// {profiles.title(it.source_app)} {it.source_where} -> {profiles.title(it.target_app)} {it.target_where} ({it.id})"
    stores = bool(w.can_store and (it.store_id_in or it.last_sent_in or it.result_in))
    todo = []
    if it.store_id_in and not w.store:
        do = "skip when it is filled, and store the new id in it"
        todo = [f"// TODO for {it.store_id_in}: {do if it.action == 'create' else "store the record's id in it"}"]  # fmt: skip
    used = [n for n in w.used() if w.can_store or it.action != "create" or n != it.store_id_in]
    v8 = sorted({*w.used(), it.lines.source} - {"id"}) if w.reads_v8 else []
    return w.frame(about, w.body(), used, stores, todo, v8)
