"""Commands to another Zoho app: add a leave in People, void an invoice in Books.

What an app can be told is data in its profile (`operations`), taken from Zoho's API docs. This
module checks a command of a plan and writes the code for it. The tool itself never calls one.

A command that must not run twice keeps its outcome in a field of the record it starts from, and
does nothing when that field is filled.
"""

from __future__ import annotations

import re

from copilot.apps import integrate, profiles
from copilot.apps.codegen import search
from copilot.apps.deluge_text import attempt, block, invoke, quoted, when
from copilot.apps.sides import FINANCE, FieldInfo, Side, account, an, host
from copilot.apps.start_record import NOW, StartRecord
from copilot.planner.schema import CommandItem, PullItem, ValueMap

Found = list[tuple[str, str]]


def operations(app: str) -> dict[str, profiles.OperationSpec]:
    p = profiles.all_profiles().get(app)
    return p.operations if p else {}


def _once(it: CommandItem, op: profiles.OperationSpec) -> str | None:
    """The field that says whether it was done already."""
    return it.store_id_in or (None if op.repeatable else it.result_in)


# ---------------------------------------------------------------- checks


def check(it: CommandItem, items: list, org) -> Found:
    known = profiles.all_profiles()
    for app in (it.source_app, it.target_app):
        if app != "crm" and app not in known:
            return [("error", f"unknown app '{app}' (known: crm, {', '.join(sorted(known))})")]
    ops = operations(it.target_app)
    if it.operation not in ops:
        title = profiles.title(it.target_app)
        can = f"it knows {', '.join(sorted(ops))}" if ops else "it knows none for that app"
        return [("error", f"this tool knows no operation '{it.operation}' in {title} ({can})")]
    return _Check(it, items, org, ops[it.operation]).run()


class _Check(integrate._Check):
    def __init__(self, it: CommandItem, items: list, org, op: profiles.OperationSpec):
        super().__init__(it, items, org)
        self.op = op

    def run(self) -> Found:
        it, op = self.it, self.op
        self.function()
        self.source = self.side(it.source_app, it.source_where, "the source fields were not checked")  # fmt: skip
        fields = {n: FieldInfo("lookup" if a.kind == "id" and not a.find else a.kind, required=a.required, options=set(a.options))
                  for n, a in op.arguments.items()}  # fmt: skip
        target = Side(fields)
        seen: set[str] = set()
        for m in it.mapping:
            if m.target in seen:
                self.error(f"'{m.target}' is filled twice")
            seen.add(m.target)
            if m.target not in fields:
                self.error(f"'{it.operation}' takes no '{m.target}' (it takes {', '.join(fields)})")
            elif m.source is None or self.can_read(m.source, self.source, it.source_where):
                self._argument(m, target.fields[m.target])
        for name in sorted(target.required - seen):
            self.error(f"'{it.operation}' needs '{name}': {op.arguments[name].means or name}")
        self.stored()
        self._twice()
        self.out += integrate.missing_scopes(it, {op.scope, *(a.find.scope for a in op.arguments.values() if a.find and a.find.scope)}, self.items)  # fmt: skip
        if own := integrate.own_scopes(it):
            self.out += integrate.missing_scopes(it, own, self.items, integrate.own_connection(it))
        if it.source_app == "books":
            self.out += integrate.notes_for_books(it, self.items)
        for note in (op.sends, *op.unverified):
            if note:
                self.warning(note)
        return self.out

    def _argument(self, m: ValueMap, info: FieldInfo) -> None:
        spec = self.op.arguments[m.target]
        if m.constant is not None:
            if m.constant in NOW and info.kind in ("date", "datetime"):
                if self.it.source_app != "creator":
                    self.error(f"'{m.constant}' works only for commands that start in Creator")
            elif info.kind == "datetime":
                self.error(f"'{m.target}' takes a field, or the constant now")
            else:
                self.constant(m, info)
            return
        have = self.source.kind(m.source) if self.source else ""
        if info.kind == "datetime" and self.it.source_app != "creator":
            self.error(f"'{m.target}' needs a date with time, which generated code can only write from Creator")  # fmt: skip
        elif info.kind in ("date", "datetime") and have and have not in ("date", "datetime"):
            self.error(f"'{m.source}' is {integrate._A.get(have, have)}, but '{m.target}' needs a date")  # fmt: skip
        elif info.kind == "datetime" and have == "date":
            self.warning(f"'{m.source}' has no time, so '{m.target}' will be midnight")
        elif spec.kind == "id" and spec.find is None:
            self._id(m, spec)
        elif spec.kind != "id":
            self.fits(m.source, self.source, m.target, info)

    def _id(self, m: ValueMap, spec: profiles.ArgumentSpec) -> None:
        """An id has to be one of the target app."""
        it = self.it
        base = self.source.fields.get(m.source.partition(".")[0]) if self.source else None
        wants = spec.means or f"the id of {an(spec.of)} in {self.to_title}"
        if self.is_id(m.source, self.source):
            if it.source_app != it.target_app:
                self.error(f"'{m.source}' is an id in {self.from_title}, but '{m.target}' is {wants}. Keep that id in a text field and map it")  # fmt: skip
            elif base and base.to and base.to != spec.of and not m.source.endswith("_id"):
                self.error(f"'{m.source}' is a record of '{base.to}', but '{m.target}' is {wants}")
        elif not _holds_id(m.source, it, self.source, self.items):
            self.warning(f"'{m.target}' is {wants}: '{m.source}' must hold it")

    def _twice(self) -> None:
        it, op = self.it, self.op
        if it.store_id_in and not op.new_id:
            self.error(f"'{it.operation}' gives no id, so store_id_in can't be used: use result_in")
        elif not op.repeatable and not it.store_id_in and (op.new_id or not it.result_in):
            field = "store_id_in" if op.new_id else "result_in"
            self.error(f"running it twice would do it twice: name a text field in `{field}`. Once that is filled, nothing is done, "
                       "so what happens again and again needs a form of its own, with one record each time")  # fmt: skip


def _holds_id(name: str, it: CommandItem, source: Side | None, items: list) -> bool:
    """Does the plan itself fill this field with an id of the target app?"""
    base, _, part = name.partition(".")
    info = source.fields.get(base) if source else None
    where, field = it.source_where, base
    if part and info and info.to:  # Employee.People_ID: a field of the form behind the lookup
        where, field = f"{it.source_where.rpartition('/')[0]}/{info.to}".lstrip("/"), part
    for x in items:
        if isinstance(x, PullItem) and (x.source_app, x.target_app, x.target_where) == (it.target_app, it.source_app, where):  # fmt: skip
            lists = profiles.all_profiles()[x.source_app].lists if x.source_app != "crm" else None
            ids = {"id", lists.id if lists else "id", f"{x.source_where}_id"}
            if any(m.target == field and m.source in ids for m in x.mapping):
                return True
        if isinstance(x, CommandItem) and (x.source_app, x.target_app, x.source_where, x.store_id_in) == (it.source_app, it.target_app, where, field):  # fmt: skip
            return True
    return False


# ---------------------------------------------------------------- code


class _Writer(StartRecord):
    def __init__(self, it: CommandItem, org, items: list, op: profiles.OperationSpec):
        super().__init__(it, org, items)
        self.op = op
        self.inside = it.source_app == it.target_app == "books"
        self.given = {m.target: m for m in it.mapping}
        paths = op.path + "".join(a.find.path for a in op.arguments.values() if a.find)
        self.in_paths = set(re.findall(r"\{(\w+)\}", paths))

    def url(self, path: str) -> str:
        """As Deluge: the values of arguments stand between the pieces of text."""
        text = re.sub(r"\{(\w+)\}", lambda m: f'" + encodeUrl({m[1]}) + "', host(self.it.target_app, self.org) + path)  # fmt: skip
        out = f'"{text}"'
        if self.it.target_app in FINANCE:
            sign = "&" if "?" in path else "?"
            org = 'organization_id=" + org_id' if self.inside else f'organization_id={account(self.it.target_app, self.org)}"'  # fmt: skip
            out = out[:-1] + sign + org
        return out.removesuffix(' + ""')

    def arguments(self) -> list[str]:
        """Fills `values`, or says in `stop` what is missing."""
        out: list[str] = []
        # looking up an id costs a call, so that comes after everything that can be missing
        for name, a in sorted(self.op.arguments.items(), key=lambda x: x[1].find is not None):
            m = self.given.get(name)
            if m is None:
                continue
            if a.find:
                out += self.look_up(name, a, m)
                continue
            value = self.value(m, a.kind, self.op.formats.get(a.kind))
            put = [f'values.put("{a.send_as}", {value});'] if a.send_as else []
            if name in self.in_paths:
                put = [f"{name} = {value}.toString();", *put]
                out.append(f'{name} = "";')
            empty = [f'stop = "{name} is empty";'] if a.required else None
            out += put if m.constant is not None else when(self.filled(m.source), put, empty)
        return out

    def look_up(self, name: str, a: profiles.ArgumentSpec, m: ValueMap) -> list[str]:
        f, var = a.find, f"found_{name}"
        # enough of a search spec for the shared search: every answer here is one whole list
        d = profiles.DelugeSpec(service="x", container_at=0, create={}, create_call="", search_refuses="", search_limit=1000)  # fmt: skip
        match = quoted(m.constant) if m.constant is not None else f'ifnull({self.read(m.source)}, "").toString().trim()'  # fmt: skip
        found = search(d, None, invoke(self.url(f.path), "GET", self.it.connection), f.rows, f.id, f.by, var, "is empty")  # fmt: skip
        return [f"// {name}: {profiles.title(self.it.target_app)} wants the id of the {a.of or name}", f'{var} = "";',
                *when('stop == ""', [f"match = {match};", *found,
                      *when(f'{var} == ""', [f'stop = "{name}: " + outcome;'], [f'values.put("{a.send_as}", {var});'])])]  # fmt: skip

    def call(self) -> list[str]:
        op, link = self.op, self.it.connection
        url, more = self.url(op.path), {}
        out = [f'values.put("{k}", {_plain(v)});' for k, v in op.fixed.items()]
        if op.wrap:
            out += ["parameters = Map();", f'parameters.put("{op.wrap}", values.toString());']
            more = {"parameters": "parameters"}
        elif op.send == "form":
            more = {"parameters": "values"}
        elif op.send == "json":
            more = {"body": "values.toString()", "headers": '{"content-type": "application/json"}'}
        elif op.send == "query":
            out += ['query = "";', *block("for each name in values.keys()", [
                'query = query + "&" + name + "=" + encodeUrl(values.get(name).toString());'])]  # fmt: skip
            url += ' + "?" + query.subString(1, query.length())'
        if op.limit:
            out.append(f"// Zoho allows {op.limit}")
        out.append(f"response = {invoke(url, op.method, link, **more)};")
        if not op.ok:
            return [*out, "info response;", "// the docs show no answer for this call, so this only says that it was sent", 'status = "sent";']  # fmt: skip
        done = ['status = "done";']
        if op.new_id:
            done.append(f"target_id = {op.new_id}.toString();")
        return [*out, *when(op.ok, done, ['status = "refused";', "info response;"])]

    def body(self) -> list[str]:
        it, op = self.it, self.op
        send = when('stop == ""', attempt(self.call()), ["status = stop;"])
        after = when('status == "done"', [self.back(it.store_id_in, "target_id")]) if it.store_id_in else []  # fmt: skip
        if it.result_in:
            after.append(self.back(it.result_in, "status"))
        out = [*(['target_id = "";'] if op.new_id else []), "// `stop` says why nothing may be sent", 'stop = "";', "values = Map();",
               *attempt(self.arguments(), ('stop = "error";',)), *send, *self.write_back(after)]  # fmt: skip
        if once := _once(it, op):
            done = f'ifnull({self.read(once)}, "") != ""' if it.store_id_in else self._done(once)
            out = when(done, ['status = "already done";'], out)
        if self.from_crm:
            out = ["// what this function writes starts no CRM workflows", "quiet = Map();", 'quiet.put("trigger", List());', *out]  # fmt: skip
        return out

    def _done(self, field: str) -> str:
        said = f'ifnull({self.read(field)}, "")'
        return f'{said} == "done" || {said} == "sent"'

    def used(self) -> list[str]:
        names = {m.source.partition(".")[0] for m in self.it.mapping if m.source}
        return sorted((names | {_once(self.it, self.op)}) - {None})


def _plain(value: str | bool | int) -> str:
    return quoted(value) if isinstance(value, str) else str(value).lower()


def why_not(it: CommandItem, org, items: list = ()) -> str | None:
    """Why no code can be written for it."""
    return integrate.in_the_way(check(it, list(items), org))


def generate(it: CommandItem, org, items: list = ()) -> dict[str, str]:
    items = list(items)
    if reason := why_not(it, org, items):
        raise LookupError(f"no code for {it.id}: {reason}")
    op = operations(it.target_app)[it.operation]
    w = _Writer(it, org, items, op)
    about = f"// {profiles.title(it.source_app)} {it.source_where} -> {profiles.title(it.target_app)}: {op.does} ({it.id})"  # fmt: skip
    return w.frame(about, w.body(), w.used(), bool(it.store_id_in or it.result_in))
