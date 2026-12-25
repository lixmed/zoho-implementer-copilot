"""What the project's plan has that uses the thing that changes, in whichever app it is: integrations,
commands to another app, reads from one, rules, and lookups of new forms.

A mapping says exactly which fields an integration reads, fills, searches by and keeps ids in, on
both sides. So this is known, not matched as text.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace

from copilot.apps import commands, conditions, profiles
from copilot.apps.sides import FINANCE, HELD, an
from copilot.impact.creator_refs import Place
from copilot.impact.elsewhere import finding
from copilot.impact.rules import PLAN_RULES, plan_severity
from copilot.impact.schema import VALUE_KINDS, Finding, Target
from copilot.planner.schema import (
    AppFieldItem,
    AppModuleItem,
    AppWorkflowItem,
    CommandItem,
    Condition,
    FieldMap,
    IntegrationItem,
    PullItem,
)
from copilot.projects.workspace import Project

_HELD = {part for parts in HELD.values() for part in parts}
_UNKNOWN = "?"  # the module behind a lookup, when it could not be read


@dataclass(frozen=True)
class _Use:
    app: str
    where: str  # as in the plan. The lines of a record: "Quotes.Quoted_Items"
    field: str | None  # None: the module or form itself
    says: str
    value: str | None = None  # the option it writes
    passes: bool = False  # it copies the content, so also a new option
    report: str | None = None
    cls: str = "uses"  # or "compares", "points"


def _one(app: str, where: str) -> str:
    return where.replace("_", " ") if app in FINANCE else f"{where} record"


class _Integration:
    """What one integration uses."""

    word = "integration"

    def __init__(self, it, points_to: Callable[[str, str], str | None]):
        self.it, self.points_to = it, points_to
        self.start, self.end = (it.source_app, it.source_where), (it.target_app, it.target_where)
        self.begins = self.start  # what starts it is about this form or module

    @property
    def between(self) -> str:
        title, it = profiles.short, self.it
        return f"{title(it.source_app)} {it.source_where} to {title(it.target_app)} {it.target_where}, code in '{it.function}'"  # fmt: skip

    def uses(self) -> Iterator[_Use]:
        it, start, end = self.it, self.start, self.end
        does = {"create": "creates", "update": "updates"}.get(it.action, "creates and updates")
        yield _Use(*start, None, f"starts from records of {it.source_where}")
        yield _Use(*end, None, f"{does} records in {it.target_where}")
        for m in it.mapping:
            yield from self._mapped(m, start, end)
        if it.lines:
            ln = it.lines
            says = f"fills {ln.target} from " + (f"the lines in {ln.source}" if ln.source else "the record itself")  # fmt: skip
            yield _Use(*end, ln.target, says)
            if ln.source:
                yield _Use(*start, ln.source, says)
            lines = (start[0], f"{start[1]}.{ln.source}") if ln.source else start
            for m in ln.mapping:
                yield from self._mapped(m, lines, (end[0], f"{end[1]}.{ln.target}"))
        for name, says in ((it.store_id_in, "keeps the id of the new record in"), (it.result_in, "writes the outcome into"),
                           (it.last_sent_in, "keeps what was sent in")):  # fmt: skip
            if name:
                yield _Use(*start, name, f"{says} {name}")
        if it.match_by:
            yield _Use(*end, it.match_by, f"finds the {_one(*end)} by {it.match_by}")
        if it.target_report:
            says = f"finds and updates records through the report {it.target_report}"
            yield _Use(*end, None, says, report=it.target_report)

    def _mapped(self, m: FieldMap, a: tuple[str, str], b: tuple[str, str]) -> Iterator[_Use]:
        yield from self._filled(m.target, m.source, m.constant, "", a, b)
        if m.find:
            there = (b[0], m.find.where)
            yield _Use(*there, m.find.by, f"finds the {_one(*there)} by {m.find.by}")
            yield _Use(*there, None, f"finds {an(_one(*there))}")
            if m.find.report:
                yield _Use(*there, None, f"searches the report {m.find.report}", report=m.find.report)  # fmt: skip
            for n in m.find.new_fields:
                of = f" of a new {_one(*there)}"
                yield from self._filled(n.target, n.source, n.constant, of, a, there)

    def _filled(self, target: str, source: str | None, constant, of: str, a, b) -> Iterator[_Use]:
        if source is None:
            yield _Use(*b, target, f'fills {target}{of} with "{constant}"', value=str(constant))
            return
        says = f"fills {target}{of} from {source}"
        yield _Use(*b, target, says)
        yield from self._read(source, says, a)

    def _read(self, source: str, says: str, a: tuple[str, str]) -> Iterator[_Use]:
        """A source field, and the field behind it if it goes through a lookup."""
        name, _, part = source.partition(".")
        yield _Use(*a, name, says, passes=not part)
        if part and not (a[0] == "crm" and part in _HELD):
            behind = self.points_to(a[1], name) or _UNKNOWN
            yield _Use(a[0], behind, part, says, passes=True)

    def creates(self) -> Iterator[tuple[str, str, set[str], str]]:
        """(app, module, fields it fills, what it does) for every kind of record it makes."""
        it, app = self.it, self.it.target_app
        lines = it.lines.mapping if it.lines else []
        if it.action != "update":
            filled = {m.target for m in it.mapping} | ({it.lines.target} if it.lines else set())
            yield app, it.target_where, filled, f"creates {an(_one(*self.end))}"
            if it.lines:
                yield app, f"{it.target_where}.{it.lines.target}", {m.target for m in lines}, "creates lines"  # fmt: skip
        for f in (m.find for m in (*it.mapping, *lines) if m.find):
            if f.if_missing == "create":
                filled = {f.by, *(n.target for n in f.new_fields)}
                yield app, f.where, filled, f"creates {an(_one(app, f.where))}"


class _Command(_Integration):
    word = "command"

    def __init__(self, it: CommandItem, points_to):
        self.it, self.points_to = it, points_to
        self.start = self.begins = (it.source_app, it.source_where)
        self.op = commands.operations(it.target_app).get(it.operation)
        self.does = f"tells {profiles.short(it.target_app)} to {self.op.does.split('. ')[0] if self.op else it.operation}"  # fmt: skip

    @property
    def between(self) -> str:
        it = self.it
        return f"{profiles.short(it.source_app)} {it.source_where} {self.does}, code in '{it.function}'"  # fmt: skip

    def uses(self) -> Iterator[_Use]:
        it = self.it
        yield _Use(*self.start, None, f"starts from records of {it.source_where}")
        if self.op and self.op.on:
            yield _Use(it.target_app, self.op.on, None, self.does)
        for m in it.mapping:
            if m.source:
                yield from self._read(m.source, f"passes {m.source} on as '{m.target}'", self.start)
        for name, says in ((it.store_id_in, "keeps the id of what was made in"), (it.result_in, "writes the outcome into")):  # fmt: skip
            if name:
                yield _Use(*self.start, name, f"{says} {name}")

    def creates(self) -> Iterator[tuple[str, str, set[str], str]]:
        return iter(())


class _Pull(_Integration):
    word = "read"

    def __init__(self, it: PullItem, points_to):
        super().__init__(it, points_to)
        self.begins = self.end  # somebody types into this form, or a schedule fills it

    def uses(self) -> Iterator[_Use]:
        it = self.it
        yield _Use(*self.start, None, f"reads records of {it.source_where}")
        yield _Use(*self.end, None, "keeps a copy here" if it.mode == "sync" else "fills in the form")  # fmt: skip
        for m in it.mapping:
            yield from self._filled(m.target, m.source, m.constant, "", self.start, self.end)
        yield _Use(*self.end, it.match_by, f"finds the record by {it.match_by}")
        yield from _compared(it.source_app, it.source_where, it.only, "reads only records with")

    def creates(self) -> Iterator[tuple[str, str, set[str], str]]:
        if self.it.mode == "sync":
            yield *self.end, {m.target for m in self.it.mapping}, f"creates {an(_one(*self.end))}"


class _Rule:
    """What starts a function in another app."""

    word, begins = "rule", None

    def __init__(self, it: AppWorkflowItem, points_to):
        self.it = it

    @property
    def between(self) -> str:
        return f"{profiles.short(self.it.app)} {self.it.where}, starts '{self.it.runs}'"

    def uses(self) -> Iterator[_Use]:
        it = self.it
        if it.trigger != "schedule":
            yield _Use(it.app, it.where, None, "starts on it", cls="compares")
        for name in it.on_fields:
            yield _Use(it.app, it.where, name, f"starts when {name} changes", cls="compares")
        yield from _compared(it.app, it.where, it.conditions, "starts only if")

    def creates(self) -> Iterator[tuple[str, str, set[str], str]]:
        return iter(())


class _Fields(_Rule):
    """A new form, module or field: where its lookups point to, and what its lists compare."""

    @property
    def word(self) -> str:
        return "new field" if isinstance(self.it, AppFieldItem) else "new form" if self.it.app == "creator" else "new module"  # fmt: skip

    @property
    def between(self) -> str:
        return f"{profiles.short(self.it.app)} {self.it.where}"

    def uses(self) -> Iterator[_Use]:
        it = self.it
        for f in [it] if isinstance(it, AppFieldItem) else it.fields:
            if f.lookup_to:
                yield _Use(it.app, f.lookup_to, None, f"its field '{f.label}' points here", cls="points")  # fmt: skip
                for name in f.lookup_shows:
                    yield _Use(it.app, f.lookup_to, name, f"its field '{f.label}' shows {name}", cls="points")  # fmt: skip
        for r in getattr(it, "reports", []):
            yield from _compared(it.app, it.where, r.conditions, f"the list '{r.label}' shows only records with")  # fmt: skip


def _compared(app: str, where: str, asked: list[Condition], says: str) -> Iterator[_Use]:
    for c in asked:
        name, _, part = c.field.partition(".")  # of Employee.Mail only the lookup is here
        text = f"{says} {conditions.words(c, c.field)}"
        yield _Use(app, where, name, text, value=None if part else c.value, cls="compares")


_READERS = {
    IntegrationItem: _Integration, CommandItem: _Command, PullItem: _Pull, AppWorkflowItem: _Rule,
    AppModuleItem: _Fields, AppFieldItem: _Fields,
}  # fmt: skip


def planned(project: Project) -> list[tuple[object, str]]:
    """The items of the approved plan, which may be running, and of the newest one, that use
    something in an app."""
    from copilot.planner import store

    have = store.versions(project)
    if not have:
        return []
    signed = store.last_signed_version(project)
    out = []
    for v in dict.fromkeys(x for x in (signed, have[-1]) if x):
        state = f"plan v{v}" + ("" if v == signed else ", not approved")
        out += [(i, state) for i in store.load_plan(project, v).items if type(i) in _READERS]
    return out


def findings(
    project: Project, t: Target, kind: str, app: str, same: Callable[[str], bool],
    points_to: Callable[[str, str], str | None] = lambda where, name: None,
) -> list[Finding]:  # fmt: skip
    """`same`: does a module name of the plan mean the changed one? `points_to`: the module behind a
    lookup field, or None."""
    out: dict[str, Finding] = {}
    for it, state in planned(project):
        reader = _READERS[type(it)](it, points_to)
        for cls, uses in _classes(reader, t, kind, app, same).items():
            severity = plan_severity(cls, kind)
            if not severity:
                continue
            label = f"{reader.word} {it.id} '{it.title}' ({reader.between}, {state})"
            sure = cls != "starts" and any(u.where != _UNKNOWN for u in uses)
            says = list(dict.fromkeys(u.says + ("" if u.where != _UNKNOWN else " (which module that is was not read)") for u in uses))  # fmt: skip
            f = finding("", t, kind, Place(f"plan:{it.id}", label), cls, severity, PLAN_RULES[cls], says, sure)  # fmt: skip
            out.setdefault(f.id, f)  # the approved plan comes first
    return list(out.values())


def _classes(
    r: _Integration | _Rule, t: Target, kind: str, app: str, same
) -> dict[str, list[_Use]]:
    out: dict[str, list[_Use]] = defaultdict(list)
    values = {v.casefold() for v in t.value_names}
    if kind == "require_field":
        for of, where, filled, says in r.creates():
            if of == app and same(where) and t.field not in filled:
                out["adds"].append(_Use(of, where, t.field, f"{says} without {t.field}"))
        return out
    for u in r.uses():
        if u.app != app or not (same(u.where) or (u.where == _UNKNOWN and t.field)):
            continue
        if kind == "delete_report":
            if u.report and u.report == t.report:
                out["uses"].append(u)
        elif kind == "delete_form":
            if u.field is None and u.report is None:
                out[u.cls].append(u)
        elif u.field is None or u.field != t.field:
            continue
        elif kind not in VALUE_KINDS:
            out[u.cls].append(u)
        elif u.value is not None and u.value.casefold() in values:
            out["writes" if u.cls == "uses" else u.cls].append(u)
        elif u.passes:
            out["passes"].append(u)
    if t.field and r.begins and app == r.begins[0] and same(r.begins[1]):
        names = t.value_names if kind in VALUE_KINDS else [t.field_label or "", t.field]
        event = r.it.event
        if any(n and re.search(rf"(?<!\w){re.escape(n)}(?!\w)", event, re.I) for n in names):
            use = _Use(*r.begins, t.field, f'it starts when "{event}"')
            out["starts"].append(replace(use))
    return out
