"""Finds what uses a field, option, form or report inside one exported Creator app.

The same name can be a field of several forms, so every name in a script is traced to its form:
`input.Status` is the form of the workflow, `rec = Orders[...]` makes `rec.Status` one of Orders,
and `input.Customer.Email` goes through the lookup to Customers. If the form of a name can't be
told, the match is weak. Deluge has no public parser, so all of this is a heuristic.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field

from copilot.apps.creator_app import App, Node, Part, page_code
from copilot.impact.code_refs import Code
from copilot.impact.schema import VALUE_KINDS, Target

_WORD = re.compile(r"[A-Za-z_]\w*")
_CHAIN = re.compile(r"(?:\w+\.)+$")
_FORM_BRACKET = re.compile(r"(insert\s+into\s+)?(\w+)$", re.I)
_VARIABLE = re.compile(
    r"\bfor\s+each\s+(?P<each>\w+)\s+in\s+(?P<of>[\w.]+)"
    r"|(?<![\w.])(?P<var>\w+)\s*=\s*(?P<insert>insert\s+into\s+)?(?P<value>[\w.]+)\s*(?P<end>[\[;])", re.I)  # fmt: skip
_INSERT = re.compile(r"\binsert\s+into\s+(\w+)\s*\[", re.I)
_ON_ROWS = re.compile(r"on (?:user input|add row|delete row) of (\w+)(\.\w+)?")
_FIELD_RULE = re.compile(r"\s*(hide|show|disable|enable|clear)\b|.*\bsort\s+by\b", re.I)
_COMPARES = re.compile(r"\s*(?:[=!<>]=?|:|\bin\b|\.\s*\w+\s*\()\s*\(?\s*(\{[^}]*\}|\"[^\"]*\")")
_TEXT = re.compile(r"\"([^\"]*)\"")
# Pieces of code inside a text: <%=input.Status%> and ${Status}
_TEMPLATE = re.compile(r"(?:<%=?|\$\{)\s*([\w.]+)")

Uses = dict[str, set[int]]  # class of CREATOR_RULES -> positions in the export


@dataclass(frozen=True)
class Place:
    id: str
    label: str
    active: bool = True


@dataclass
class _Scope:
    form: str | None  # the form a workflow belongs to
    row: str | None = None  # the subform whose rows it handles
    types: dict[str, set[str]] = field(default_factory=dict)  # variable -> forms


class Finder:
    def __init__(self, app: App, target: Target, kind: str):
        self.app, self.t, self.kind = app, target, kind
        self.code, self.bare, self.text = app.code, app.code.bare, app.text
        self.values = {v.casefold() for v in target.value_names} if kind in VALUE_KINDS else set()
        own = app.forms[target.module].fields if target.module in app.forms else {}
        self.names = {target.field, *(own[target.field].parts if target.field in own else ())}
        self._literal_at = [p for p, _ in self.code.literals]

    # ------------------------------------------------------------ everything in the app

    def all(self) -> dict[Place, Uses]:
        out: dict[Place, Uses] = {}
        for place, uses in self._everything():
            uses = {k: v for k, v in uses.items() if v}
            if uses:
                out[place] = uses
        return out

    def _everything(self) -> Iterator[tuple[Place, Uses]]:
        yield from self._forms()
        if self.app.root is None:
            return
        for r in self.app.reports:
            yield report_place(r), self.report(r)
        for w in self.app.workflows:
            yield workflow_place(w), self.workflow(w)
        for f in self.app.functions:
            given = re.findall(r"(\w+)\s+(\w+)\s*(?:,|$)", f.inputs)
            types = {name: {form} for form, name in given if form in self.app.forms}
            yield function_place(f), self.script(f.node, _Scope(None, types=types))
        for p in self.app.pages:
            yield page_place(p), self.page(p)
        for p in self.app.permissions:
            yield Place(f"permission:{p.link}", f"permission set '{p.label}'"), self.permission(p)
        for u in self.app.unknown:
            yield Place(f"other:{u.label}", f"'{u.label}'"), self.unknown(u)

    # ------------------------------------------------------------ forms

    def _forms(self) -> Iterator[tuple[Place, Uses]]:
        for form in self.app.forms.values():
            for f in form.fields.values():
                place = Place(f"field:{form.link}.{f.link}", f"field {form.link}.{f.link}")
                uses: Uses = defaultdict(set)
                at = f.node.start if f.node else -1
                me = (form.link, f.link) == (self.t.module, self.t.field)
                if self.kind == "delete_form" and self._inside(form.link):
                    continue
                if self.kind == "delete_form" and f.ref == self.t.module and not f.ref_app:
                    uses["lookup"].add(at)
                elif me:
                    if f.default and f.default.casefold() in self.values:
                        uses["default"].add(at)
                elif self.kind != "delete_report":
                    if self.t.field and f.ref == self.t.module and f.two_way == self.t.field:
                        uses["two_way"].add(at)
                    if f.node:
                        self._in_field(f, form.link, uses)
                yield place, uses

    def _in_field(self, f, form: str, uses: Uses) -> None:
        here = _Scope(form.split(".")[0], form if "." in form else None)
        for pos in self._words(f.node):
            block = self.app.root.at(pos)
            top = next((n for n in block.up() if n in f.node.children), None)
            if next((n for n in block.up() if n.kind == "(" and self._has_type(n)), f.node) is not f.node:  # fmt: skip
                continue  # a column of a subform, which is a field of its own
            if top and re.match(r"displayformat\s*=", top.header):
                cls, scope = "lookup_shows", _Scope(f.ref)
            elif top and top.kind == "[" and re.match(r"values\s*=", top.header):
                if f.ref_app and not re.search(r"\binput\.(\w+\.)*$", self.bare[top.start : pos]):
                    continue  # a field of the other app
                cls, scope = "lookup_filter", here
            elif self._setting(f.node.start, pos) in ("value", "formula"):
                cls, scope = "formula", here
            else:
                continue
            if self._owned(pos, scope) == "yes" and (not self.values or self._compared(pos) == "yes"):  # fmt: skip
                uses[cls].add(pos)

    def _setting(self, start: int, pos: int) -> str:
        """The `name = ...` that a position belongs to. A value can go over several lines."""
        names = re.findall(r"^[ \t]*(\w[\w ]*?)[ \t]*=(?!=)", self.bare[start:pos], re.M)
        return names[-1].casefold() if names else ""

    def _has_type(self, n: Node) -> bool:
        return bool(re.search(r"^\s*type\s*=", self.bare[n.start : n.end], re.M)) and bool(n.header)

    # ------------------------------------------------------------ reports

    def report(self, r: Part) -> Uses:
        uses: Uses = defaultdict(set)
        if self.kind == "delete_report":
            return uses
        if self.kind == "delete_form" and r.form == self.t.module:
            return {"report_of": {r.node.start}}
        for pos in self._words(r.node):
            form = self._related(pos, r)
            if self._is_setting(pos) or self._owned(pos, _Scope(form)) != "yes":
                continue
            block, line = self.app.root.at(pos), self._line(pos)
            headers = [n.header for n in block.up()]
            if (
                self._bracket(block)
                or re.match(r"\s*(condition|criteria)\s*=", line)
                or any(re.match(r"(condition|criteria)\b", h) for h in headers)
            ):
                uses["filter"].add(pos)
            elif any(re.match(r"(group by|sort by|filters)\b", h) for h in headers) or re.match(r"\s*filters\b", line):  # fmt: skip
                uses["sort"].add(pos)
            else:
                uses["column"].add(pos)
        if self.values:
            return {"filter": {p for p in uses["filter"] if self._compared(p) == "yes"}}
        return uses

    def _related(self, pos: int, r: Part) -> str | None:
        """The form whose fields a part of the report shows: it can be the one behind a lookup."""
        for n in self.app.root.at(pos).up():
            if n is r.node:
                break
            own = self.bare[n.start : n.children[0].start if n.children else n.end]
            if m := re.search(r"^\s*related field\s*=\s*([\w.]+)", own, re.M):
                if n.start + m.end() >= pos:
                    return r.form
                first, *rest = m.group(1).split(".")
                back = self.app.forms[first].fields.get(rest[0]) if rest and first in self.app.forms else None  # fmt: skip
                if back and back.ref == r.form:
                    return first  # Visits.Order: the visits that point to this record
                return self.app.walk(r.form, [first, *rest])
        return r.form

    # ------------------------------------------------------------ workflows and scripts

    def workflow(self, w: Part) -> Uses:
        if self.kind == "delete_form" and w.form == self.t.module:
            return {"workflow_of": {w.node.start}}
        uses: Uses = defaultdict(set)
        scripts = [n for n in w.node.walk() if n.kind == "(" and re.match(r"custom deluge script|on \w+", n.header)]  # fmt: skip
        for n in scripts:
            for cls, hits in self.script(n, _Scope(w.form, self._rows_of(n, w))).items():
                uses[cls] |= hits
        if self.kind == "delete_report":
            return uses
        named = False
        for pos in self._words(w.node):
            if any(n.start <= pos < n.end for n in scripts):
                continue
            block, line = self.app.root.at(pos), self._line(pos)
            does = any(re.match(r"actions\b", n.header) for n in block.up())
            if self._is_setting(pos) and not does:  # Status = "Done" is one, if it's an action
                continue
            if self._owned(pos, _Scope(w.form)) != "yes":
                continue
            if re.match(r"\s*(on [a-z ]+ of |start\s*=)", line):
                uses["trigger"].add(pos)
                continue
            if self.values and self._compared(pos) != "yes":
                named = True
                continue
            if re.match(r"(form\s*=|actions\b)", block.header) and block.kind in "([":
                uses["condition"].add(pos)
                continue
            uses["step"].add(pos)
            if re.match(r"\s*(hide|disable)\b", line):
                uses["hides"].add(pos)
        texts = [x for x in self._literals(w.node) if not any(n.start <= x[0] < n.end for n in scripts)]  # fmt: skip
        if self.values:
            seen = uses["step"] or uses["condition"] or uses["code"]
            if named and not seen:
                uses["near"] = {pos for pos, text in texts if text.casefold() in self.values}
            return uses
        for pos, text in texts:  # subject : "Your order ${Order_No}"
            if self._merged_in(text, _Scope(w.form)):
                uses["step"].add(pos)
        return uses

    def _merged_in(self, text: str, scope: _Scope) -> bool:
        """Is the target one of the merge fields in a text?"""
        for m in _TEMPLATE.finditer(text):
            *chain, last = m.group(1).split(".")
            fits = last in self.names if self.t.field else bool(chain)
            if fits and self._is_target(self._form_of(chain, scope) or set()):
                return True
        return False

    def _rows_of(self, n: Node, w: Part) -> str | None:
        for up in n.up():
            if m := _ON_ROWS.match(up.header):
                return self.app.walk(w.form, [m.group(1)])
        return None

    def script(self, n: Node, scope: _Scope) -> Uses:
        """code, code_weak, code_field and adds for one piece of Deluge."""
        self._variables(n, scope)
        uses: Uses = defaultdict(set)
        for pos in self._words(n):
            if how := self._owned(pos, scope, script=True):
                uses["code" if how == "yes" else "code_weak"].add(pos)
        if self.t.module and not self.t.field:
            uses["code"] |= self._form_names(n)
        values = set()
        for pos, text in self._literals(n):
            if self.kind in ("delete_form", "delete_report"):
                name = self.t.module if self.kind == "delete_form" else self.t.report
                if re.search(rf"#\w+:{re.escape(name)}(?!\w)", text) or (
                    self.kind == "delete_form" and self._merged_in(text, scope)
                ):
                    uses["code"].add(pos)
                elif text == name:
                    uses["code_weak"].add(pos)
                continue
            if text.casefold() in self.values:
                values.add(pos)
            if text == self.t.field:
                uses["code_weak"].add(pos)
            if self._merged_in(text, scope):
                uses["code"].add(pos)
        if self.kind == "require_field":
            return {"adds": self._adds_without(n)}
        if self.values:
            return self._by_value(uses, values)
        if uses["code"]:
            uses["code"] |= uses.pop("code_weak", set())  # more lines to read in the same script
        return uses

    def _by_value(self, uses: Uses, values: set[int]) -> Uses:
        compared = {p: self._compared(p) for p in uses["code"]}
        if hits := {p for p, how in compared.items() if how == "yes"}:
            return {"code": hits}
        apart = values if "maybe" in compared.values() or uses["code_weak"] else set()
        if apart:
            return {"code_weak": apart | uses["code_weak"]}
        return {"code_field": uses["code"]}

    def _adds_without(self, n: Node) -> set[int]:
        out = set()
        for m in _INSERT.finditer(self.bare, n.start, n.end):
            if m.group(1) == self.t.module:
                inside = self.app.root.at(m.end())
                filled = re.findall(r"^\s*(\w+)\s*=(?!=)", self.bare[inside.start : inside.end], re.M)  # fmt: skip
                if self.t.field not in filled:
                    out.add(m.start())
        return out

    def _form_names(self, n: Node) -> set[int]:
        name = re.escape(self.t.module)
        rx = rf"(?<![\w.]){name}\s*\[|\binsert\s+into\s+{name}\b|\bin\s+{name}\b|(?<![\w.]){name}\.ID\b"
        return {n.start + m.start() for m in re.finditer(rx, self.bare[n.start : n.end])}

    # ------------------------------------------------------------ the rest

    def page(self, p: Part) -> Uses:
        content = self.text[p.node.start : p.node.end]
        name = self.t.report or self.t.field or self.t.module
        if not _has(content, name):
            return {}
        if self.t.report or not self.t.field:
            return {"page": {p.node.start}}
        near = [self.t.module.split(".")[0], *(r.link for r in self.app.reports if r.form == self.t.module)]  # fmt: skip
        if not any(_has(content, x) for x in near):
            return {} if self.values else {"code_weak": {p.node.start}}
        if self.values and not any(_has(content, v) for v in self.t.value_names):
            return {"code_field": {p.node.start}}
        return {"page": {p.node.start}}

    def permission(self, p: Part) -> Uses:
        hits = set()
        for n in p.node.walk():
            if self.t.report:
                if n.header == "ReportPermissions" and _has(self.text[n.start : n.end], self.t.report):  # fmt: skip
                    hits.add(n.start)
            elif self.t.field:
                if n.header == self.t.field and any(u.header == self.t.module for u in n.up()):
                    hits.add(n.start)
            elif n.header == self.t.module:
                hits.add(n.start)
        return {"permission": hits}

    def unknown(self, u: Part) -> Uses:
        name = self.t.report or self.t.field or self.t.module
        content = self.text[u.node.start : u.node.end]
        if not _has(content, name) or (
            self.values and not any(_has(content, v) for v in self.t.value_names)
        ):
            return {}
        m = re.search(rf"(?<!\w){re.escape(name)}(?!\w)", content)
        return {"other": {u.node.start + m.start()}}

    # ------------------------------------------------------------ whose field is this name?

    def _words(self, n: Node) -> Iterator[int]:
        """Names in the code that could be the target. For a form: every name."""
        rx = re.compile(rf"(?<!\w){re.escape(self.t.field)}(?!\w)") if self.t.field else _WORD
        if self.t.report:
            return iter(())
        return (m.start() for m in rx.finditer(self.bare, n.start, n.end))

    def _owned(self, pos: int, scope: _Scope, script: bool = False) -> str | None:
        """ "yes", "weak" or None: is the name at this position the field, or a field of the form?"""
        found = _CHAIN.search(self.bare, max(0, pos - 200), pos)
        chain = found.group(0)[:-1].split(".") if found else []
        start = pos - len(found.group(0)) if found else pos
        if start and self.bare[start - 1] == ".":
            if self.bare[start - 2] != "]":  # rec.get("a").Status
                return "weak" if self.t.field else None
            bracket = self._ending_at(start - 2)  # Orders[...].Status
            owners = {self.app.walk(bracket[0], chain)} if bracket else set()
            return self._is_target(owners)
        bracket = self._bracket(self.app.root.at(pos))
        if chain:
            owners = self._form_of(chain, scope, bracket[0] if bracket else None)
            if owners is None:
                return "weak" if self.t.field else None
            return self._is_target(owners)
        assigned = re.match(r"\w+(?:\.\w+)*\s*=(?!=)", self.bare[pos : pos + 200])
        if bracket:
            form, insert = bracket
            return self._is_target({form}) if bool(assigned) or not insert else None
        if near := self._after_query(pos):
            return self._is_target({near})
        if not self.t.field or self._is_target({scope.form}) is None:
            return None
        if not script or _FIELD_RULE.match(self._line(pos)):
            return "yes"
        if any(n.header.casefold().endswith("sendmail") for n in self.app.root.at(pos).up()):
            return "yes"
        return None if assigned else "weak"

    def _is_target(self, owners: set[str | None]) -> str | None:
        ok = any(o and (o == self.t.module or not self.t.field and self._inside(o)) for o in owners)
        return "yes" if ok else None

    def _inside(self, form: str) -> bool:
        return form == self.t.module or form.startswith(f"{self.t.module}.")

    def _form_of(self, chain: list[str], scope: _Scope, bracket: str | None = None):
        """The forms that `a.b.c` stands for. None if `a` is unknown."""
        if not chain:
            return {scope.form}
        base, rest = chain[0], chain[1:]
        if base in ("input", "old", "row"):
            form = scope.row if base == "row" else scope.form
            return {self.app.walk(form, rest)} if form else None
        if base in scope.types:
            return {self.app.walk(f, rest) for f in scope.types[base]}
        for form in (bracket, scope.form):
            if form in self.app.forms and base in self.app.forms[form].fields:
                return {self.app.walk(form, chain)}
        if base in self.app.forms:
            return {self.app.walk(base, rest)}
        return None

    def _bracket(self, n: Node) -> tuple[str, bool] | None:
        """(form, is it an insert) if this is inside Orders[...] or insert into Orders [...]"""
        for up in n.up():
            if up.kind == "[":
                m = _FORM_BRACKET.search(up.header)
                return (m.group(2), bool(m.group(1))) if m and m.group(2) in self.app.forms else None  # fmt: skip
            if up.kind == "{":
                return None
        return None

    def _ending_at(self, pos: int) -> tuple[str, bool] | None:
        """The same for a bracket that closes at this position."""
        around = self.app.root.at(pos)
        n = next((c for c in around.children if c.end == pos), None)
        return self._bracket(n) if n else None

    def _after_query(self, pos: int) -> str | None:
        """Orders[...].sum(Total) and Orders[...].ID sort by Status"""
        start = self.bare.rfind(";", 0, pos) + 1
        m = re.search(r"\](?:\.\w+)?\s*(?:sort\s+by\s+(?:\w+\s*(?:asc\w*|desc\w*)?\s*,\s*)*|\(\s*)$", self.bare[start:pos], re.I)  # fmt: skip
        found = self._ending_at(start + m.start()) if m else None
        return found[0] if found else None

    def _variables(self, n: Node, scope: _Scope) -> None:
        for m in _VARIABLE.finditer(self.bare, n.start, n.end):
            name, value = m.group("each") or m.group("var"), m.group("of") or m.group("value")
            if m.group("insert"):
                continue
            if m.group("end") == "[":
                if value not in self.app.forms:
                    continue
                after = self.bare[self.app.root.at(m.end()).end + 1 :][:20]
                if after.lstrip().startswith("."):  # one field or a count, not the records
                    continue
                owners = {value}
            else:
                owners = {value} if value in self.app.forms else self._form_of(value.split("."), scope)  # fmt: skip
            owners = {o for o in owners or () if o}
            if owners:
                scope.types.setdefault(name, set()).update(owners)

    # ------------------------------------------------------------ small helpers

    def _compared(self, pos: int) -> str:
        """Is the field at this position compared with, or set to, the option? "maybe" if the line
        doesn't show what it is compared with."""
        after = pos + len(self.t.field)
        if m := _COMPARES.match(self.text, after):
            return "yes" if self._is_value(m.group(1)) else "no"
        if m := re.search(
            r"(\"[^\"]*\")\s*[=!]=\s*(?:\w+\.)*$", self.text[max(0, pos - 200) : pos]
        ):
            return "yes" if self._is_value(m.group(1)) else "no"
        return "yes" if self._is_value(self._line(pos)) else "maybe"

    def _is_value(self, text: str) -> bool:
        return any(x.strip().casefold() in self.values for x in _TEXT.findall(text))

    def _line(self, pos: int) -> str:
        end = self.text.find("\n", pos)
        return self.text[self.text.rfind("\n", 0, pos) + 1 : end if end != -1 else None]

    def _is_setting(self, pos: int) -> bool:
        """The left side of `name = ...` in a part that isn't a script."""
        start = self.bare.rfind("\n", 0, pos) + 1
        return not self.bare[start:pos].strip() and bool(re.match(r"\w+\s*=(?!=)", self.bare[pos : pos + 200]))  # fmt: skip

    def _literals(self, n: Node) -> list[tuple[int, str]]:
        a, b = bisect_left(self._literal_at, n.start), bisect_left(self._literal_at, n.end)
        return self.code.literals[a:b]

    # ------------------------------------------------------------ who runs what

    def writes(self, w: Part) -> set[tuple[str, str]]:
        """(form, field) pairs that a workflow sets."""
        out = set()
        for n in w.node.walk():
            if n.kind != "(" or not re.match(r"custom deluge script|on \w+", n.header):
                continue
            scope = _Scope(w.form, self._rows_of(n, w))
            self._variables(n, scope)
            for m in re.finditer(r"((?:\w+\.)*)(\w+)\s*=(?!=)", self.bare[n.start : n.end]):
                chain = m.group(1).split(".")[:-1]
                bracket = self._bracket(self.app.root.at(n.start + m.start()))
                if chain:
                    owners = self._form_of(chain, scope) or set()
                else:
                    owners = {bracket[0]} if bracket and bracket[1] else set()
                out |= {(o, m.group(2)) for o in owners if o in self.app.forms and m.group(2) in self.app.forms[o].fields}  # fmt: skip
        return out


def _has(text: str, name: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text))


def scripts(app: App) -> list[tuple[Place, Part]]:
    rows = [(workflow_place(w), w) for w in app.workflows]
    return rows + [(function_place(f), f) for f in app.functions]


def report_place(r: Part) -> Place:
    return Place(f"report:{r.link}", f"report '{r.label}' ({r.form})")


def workflow_place(w: Part) -> Place:
    kind = {"form": "workflow", "functions": "button"}.get(w.kind, w.kind)
    label = f"{kind} '{w.label}'" + (f" ({w.form})" if w.form else "")
    return Place(f"workflow:{w.link}", label, w.active)


def function_place(f: Part) -> Place:
    return Place(f"function:{f.link}", f"function '{f.label}'")


def page_place(p: Part) -> Place:
    return Place(f"page:{p.link}", f"page '{p.label}'")


def calls(app: App, code: str) -> list[str]:
    """The app's own functions that a script calls. `code`: without comments and texts."""
    known = {f.link for f in app.functions}
    names = re.findall(r"\bthisapp\.([\w.]+)\s*\(", code)
    return [n for n in dict.fromkeys(names) if n in known]


def runs(app: App) -> dict[str, set[Place]]:
    """Function -> what calls it."""
    out: dict[str, set[Place]] = defaultdict(set)
    rows = [(place, app.code.bare[p.node.start : p.node.end]) for place, p in scripts(app)]
    rows += [(page_place(p), Code(page_code(app, p), by_line=True).bare) for p in app.pages]
    for place, code in rows:
        for name in calls(app, code):
            out[f"function:{name}"].add(place)
    return out


def runners(called: dict[str, set[Place]], start: str) -> list[str]:
    """What starts a function, directly or through another one."""
    found, queue = {}, [start]
    while queue:
        for p in called.get(queue.pop(), ()):
            if p.id not in found and p.id != start:
                found[p.id] = p
                queue.append(p.id)
    return sorted(p.label + ("" if p.active else " [inactive]") for p in found.values())
