"""Plan items in the other Zoho apps: is each one there, and is it what was approved?

How much can be read differs. Creator: forms, fields and lists through its metadata API, functions
and workflows only in an exported .ds file. Books: modules, fields, functions and rules through its
API, but not the conditions of a rule or what it runs. The rest: fields, where the profile says how
to read them. What could not be read is never called verified.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from copilot.apps import handoff, profiles
from copilot.apps.creator_app import App, FieldDef, Part, prop
from copilot.apps.creator_file import link_name, locks
from copilot.apps.design import FILE_TYPES
from copilot.apps.setup import CREATOR_TYPES, AppSetup
from copilot.apps.sides import name_of
from copilot.changes.books import RULE_TYPES
from copilot.deluge.orgcode import normalized
from copilot.planner.schema import (
    AppField,
    AppFunctionItem,
    AppModuleItem,
    AppWorkflowItem,
)
from copilot.verify.check import ItemCheck, _Unread

_CREATOR = {*CREATOR_TYPES.values(), "lookup"}
EXPORT_IT = "Export the app and put the .ds file into the project's apps folder, or confirm it by hand"  # fmt: skip


@dataclass
class Export:
    """An exported Creator app in the project's apps folder."""

    file: str
    date: str
    app: App

    @property
    def called(self) -> str:
        return f"the export {self.file} from {self.date}"

    def has(self, code: str) -> bool:
        wanted = bare(code)
        return bool(wanted) and wanted in bare(self.app.text)


def bare(code: str) -> str:
    """Creator reformats code when it saves it."""
    return re.sub(r"\s+", "", code)


@dataclass
class _There:
    """A field as the app describes it. None: it does not say."""

    label: str
    name: str | None = None
    kind: str | None = None
    mandatory: bool | None = None
    options: list[str] | None = None
    points_to: str | None = None
    active: bool = True


@dataclass
class _Form:
    fields: list[_There]
    source: str  # what was read, for people
    lists: list[str] | None = None  # link names. None: they could not be read


@dataclass
class AppChecker:
    setups: list[AppSetup]  # only the live accounts, if it is the live side that is checked
    live: bool
    saved: dict[str, str]  # function -> the code saved in this project
    exports: list[Export] = field(default_factory=list)
    left_from_testing: Callable[[str, ItemCheck], bool] = lambda code, out: False
    by_code: dict[tuple[str, str], list[str]] = field(default_factory=dict)  # what only code fills

    def check(self, it, out: ItemCheck) -> None:
        if isinstance(it, AppFunctionItem):
            self.function(it, out)
        elif isinstance(it, AppWorkflowItem):
            self.rule(it, out)
        elif isinstance(it, AppModuleItem):
            self.module(it, out)
        elif form := self.form(it.app, it.where, out):
            self.field(it.app, it.where, it, form, out, alone=True)

    def setup(self, app: str) -> AppSetup:
        found = next((s for s in self.setups if s.connection.app == app), None)
        if found is None:
            raise _Unread(f"no {'live ' if self.live else ''}{profiles.title(app)} connected to the project")  # fmt: skip
        if any(s.status == "failed" for s in found.sources):
            raise _Unread(f"{found.connection.label()} could not be read completely")
        return found

    # ------------------------------------------------------------ forms and modules

    def form(self, app: str, where: str, out: ItemCheck) -> _Form | None:
        """The form or module with its fields. None: it is not there, which is then said in `out`."""
        if app == "creator":
            return self._creator_form(where, out)
        setup = self.setup(app)
        title = setup.connection.label()
        if app == "books":
            return self._books_form(setup, where, out)
        if where not in setup.forms:
            return self._gone(out, f"{title} has no '{where}'")
        rows = setup.forms[where].get("fields")
        if rows is None:
            raise _Unread(f"the form '{where}' could not be read")
        found = [_There(r.get("display_name") or "", r.get("link_name"), r.get("type"), r.get("mandatory")) for r in rows]  # fmt: skip
        return _Form(found, title)

    @staticmethod
    def _gone(out: ItemCheck, why: str) -> None:
        out.status = "missing"
        out.differences.append(why)

    def _books_form(self, setup: AppSetup, where: str, out: ItemCheck) -> _Form | None:
        title = setup.connection.label()
        module = next((m for m in setup.modules if m.get("module_api_name") == where), None)
        if where.startswith("cm_") and module is None:
            return self._gone(out, f"{title} has no module '{where}'")
        if module and module.get("is_active") is False:
            out.differences.append(f"the module {where} is switched off")
        rows = setup.fields.get(where)
        if rows is None:
            raise _Unread(f"the fields of {where} could not be read")
        found = [_There(r.get("label") or "", r.get("api_name"), r.get("data_type"), r.get("is_mandatory"),
                        r.get("options"), active=r.get("is_active") is not False) for r in rows]  # fmt: skip
        return _Form(found, title)

    def _creator_form(self, where: str, out: ItemCheck) -> _Form | None:
        link, _, name = where.partition("/")
        try:
            setup = self.setup("creator")
            title, app = setup.connection.label(), setup.apps.get(link)
            if app is None:
                return self._gone(out, f"{title} has no app with the link name '{link}'")
            if app.get("forms") is None:
                raise _Unread(f"the forms of '{link}' could not be read")
            if name not in app["forms"]:
                return self._gone(out, f"{title}: the app '{link}' has no form '{name}'")
            rows = app["forms"][name].get("fields")
            if rows is None:
                raise _Unread(f"the form '{where}' could not be read")
            return _Form([_from_api(link, r) for r in rows], title, app.get("reports"))
        except _Unread:
            if (export := next((e for e in self.exports if name in e.app.forms), None)) is None:
                raise
            found = [_from_export(link, f) for f in export.app.forms[name].fields.values()]
            return _Form(found, export.called, [r.link for r in export.app.reports])

    def module(self, it: AppModuleItem, out: ItemCheck) -> None:
        form = self.form(it.app, it.where, out)
        if form is None:
            return
        out.evidence.append(f"{form.source} has '{it.where}'")
        for f in it.fields:
            self.field(it.app, it.where, f, form, out)
        if it.app == "creator":
            self.typed(it, out)
        if it.app != "creator" or not it.reports:
            return
        if form.lists is None:
            raise _Unread(f"the lists of '{it.where.partition('/')[0]}' could not be read")
        there = {x.casefold() for x in form.lists}
        for r in it.reports:
            if link_name(r.label).casefold() in there:
                out.evidence.append(f"the list '{r.label}' is there. What it shows was not compared")  # fmt: skip
            else:
                out.differences.append(f"there is no list '{r.label}' (link name {link_name(r.label)})")  # fmt: skip

    def typed(self, it: AppModuleItem, out: ItemCheck) -> None:
        """Does the form keep people from filling in what isn't theirs? Only an export shows that."""
        form = it.where.partition("/")[2]
        export = next((e for e in self.exports if form in e.app.forms), None)
        for event, lines in locks(it.fields, self.by_code.get((it.app, it.where), [])).items() if export else ():  # fmt: skip
            word, names = lines[0].split()[0], [x.split()[1].rstrip(";") for x in lines]
            there = {n for w in export.app.workflows if w.form == form and event.split()[1] in (prop(export.app, w.node, "record event") or "")
                     for found in re.findall(rf"\b{word}\s+([\w\s,]+);", export.app.text[w.node.start : w.node.end])
                     for n in re.split(r"[\s,]+", found)}  # fmt: skip
            said = {"hide": "a new record asks for", "disable": "people can type into"}[word]
            if left := [n for n in names if n not in there]:
                out.differences.append(f"{said} {', '.join(left)}")
            else:
                out.evidence.append(f"{export.called} has a rule for the form: {word} {', '.join(names)}")  # fmt: skip

    # ------------------------------------------------------------ one field

    def field(self, app: str, where: str, f: AppField, form: _Form, out: ItemCheck, alone: bool = False) -> None:  # fmt: skip
        """`alone`: the field is the whole item, so its name does not have to be repeated."""
        there = next((x for x in form.fields if x.label.casefold() == f.label.casefold()), None)
        if there is None:
            text = f"{form.source} has no field '{f.label}' on {where}"
            if alone:
                return self._gone(out, text)
            return out.differences.append(text)
        out.evidence.append(f"{form.source} has the field '{f.label}' on {where} ({there.kind})")
        of = "" if alone else f"{f.label}: "
        out.differences += [of + d for d in self._differs(app, where, f, there, form)]
        if f.lookup_to and there.points_to is None:
            out.evidence.append(f"{of}what the lookup points to was not said, so it was not compared")  # fmt: skip
        return None

    def _differs(self, app: str, where: str, f: AppField, there: _There, form: _Form) -> list[str]:
        out, title = [], profiles.short(app)
        if not there.active:
            out.append("the field is switched off")
        # the other apps have words of their own for the types
        comparable = app == "books" or (app == "creator" and f.data_type in _CREATOR)
        if comparable and there.kind != f.data_type:
            out.append(f"type: planned {f.data_type!r}, in {title} {there.kind!r}")
        if there.mandatory is not None and bool(there.mandatory) != f.required:
            out.append(f"mandatory: planned {f.required}, in the app {bool(there.mandatory)}")
        if f.options and there.options is not None:
            have = {str(o).casefold() for o in there.options}
            if lost := [o for o in f.options if o.casefold() not in have]:
                out.append(f"options missing: {', '.join(lost)}")
        if f.lookup_to and there.points_to and there.points_to != f.lookup_to:
            out.append(f"points to: planned {f.lookup_to}, in the app {there.points_to}")
        return out + self._renamed(app, where, f, there, form)

    def _renamed(self, app: str, where: str, f: AppField, there: _There, form: _Form) -> list[str]:
        """Code uses the name that the plan expected. An app can have chosen another one."""
        wanted, title = name_of(app, f), profiles.short(app)
        if there.name is None or there.name == wanted:
            return []
        if app == "creator":
            return [f"link name: planned {wanted}, in Creator {there.name}. Code uses the planned one"]  # fmt: skip
        if any(x.name == wanted for x in form.fields):
            return []  # it is the name of another field, so code that uses it can be right
        users = [n for n, code in self.saved.items() if re.search(rf"\b{re.escape(wanted)}\b", code)]  # fmt: skip
        return [f"{title} calls it {there.name}, but the code of {', '.join(users)} uses {wanted}"] if users else []  # fmt: skip

    # ------------------------------------------------------------ code

    def function(self, it: AppFunctionItem, out: ItemCheck) -> None:
        exports = self.exports if it.app == "creator" and it.name in self.saved else []
        if found := next((e for e in exports if e.has(self.saved[it.name])), None):
            out.evidence.append(f"{found.called} contains exactly the saved code")
            return
        if it.app != "books":
            self.setup(it.app)
            hint = EXPORT_IT if it.app == "creator" else "Confirm it by hand"
            raise _Unread(f"{profiles.title(it.app)} has no API to read functions. {hint}")
        setup = self.setup("books")
        title = setup.connection.label()
        f = next((x for x in setup.functions if x.api_name == it.name), None)
        if f is None:
            return self._gone(out, f"{title} has no function '{it.name}'")
        out.evidence.append(f"{title} has the function '{it.name}' ({f.category})")
        if f.code is None:
            raise _Unread("its code could not be read")
        if self.left_from_testing(f.code, out):
            pass
        elif it.name in self.saved and normalized(f.code) != normalized(self.saved[it.name]):
            out.differences.append("the code in Books is not the code saved in this project")
        elif it.name in self.saved:
            out.evidence.append("its code is the code saved in this project")
        out.evidence.append("whether it is attached to a workflow was not checked")
        return None

    # ------------------------------------------------------------ what starts it

    def rule(self, it: AppWorkflowItem, out: ItemCheck) -> None:
        if it.app == "books":
            self._books_rule(it, out)
        elif it.app == "creator":
            self._creator_rule(it, out)
        else:
            raise _Unread(f"{profiles.title(it.app)} has no API to read what starts a function. Confirm it by hand")  # fmt: skip

    def _books_rule(self, it: AppWorkflowItem, out: ItemCheck) -> None:
        setup = self.setup("books")
        title = setup.connection.label()
        if it.trigger not in RULE_TYPES:  # a button or a schedule, which are other lists
            rows = setup.buttons if it.trigger == "button" else setup.schedulers
            names = {str(r.get("button_name") or r.get("scheduler_name") or "").casefold() for r in rows}  # fmt: skip
            wanted = (it.label if it.trigger == "button" else None) or it.title
            if wanted.casefold() in names:
                out.evidence.append(f"{title} has the {it.trigger} '{wanted}'")
            raise _Unread(f"what a {it.trigger} in Books runs is not in its API. Try it once and confirm it by hand")  # fmt: skip
        rule = next((w for w in setup.workflows if w.get("entity") == it.where
                     and str(w.get("workflow_name") or "").strip().casefold() == it.title.strip().casefold()), None)  # fmt: skip
        if rule is None:
            return self._gone(out, f"{title} has no rule '{it.title}' on {it.where}")
        out.evidence.append(f"{title} has the rule '{it.title}' on {it.where} (id {rule.get('workflow_id')})")  # fmt: skip
        planned, real = RULE_TYPES[it.trigger], rule.get("rule_type")
        if real and real != planned:
            out.differences.append(f"starts on: planned {planned!r}, in Books {real!r}")
        rest = [x for x in ("conditions" if it.conditions else "", "fields to watch" if it.on_fields else "") if x]  # fmt: skip
        if rule.get("is_active") is False:
            first = f"add its {' and '.join(rest)}, then " if rest else ""
            raise _Unread(f"it is switched off, as this tool makes it. In Settings > Workflow Rules: {first}Mark as Active")  # fmt: skip
        unseen = " and ".join([*rest, "what it runs"])
        raise _Unread(f"it is switched on, but Books' API does not tell {unseen}. Try it with one test record")  # fmt: skip

    def _creator_rule(self, it: AppWorkflowItem, out: ItemCheck) -> None:
        code = self.saved.get(it.runs)
        if code is None:
            raise _Unread(f"the code of {it.runs} is not saved in this project, so there is nothing to compare with")  # fmt: skip
        form, wanted = it.where.partition("/")[2], handoff.scripts(it, code)
        on = None if it.trigger == "schedule" else form  # an export names no form for these
        for export in self.exports:
            found = [_running(export.app, on, x.text) for x in wanted]
            if not all(found):
                continue
            for x, parts in zip(wanted, found, strict=True):
                self._started(export, x.starts, parts, out)
            return
        here = next((e for e in self.exports if form in e.app.forms), None)
        old = f" {here.called[0].upper()}{here.called[1:]} does not have it: it is missing, or the export is older" if here else ""  # fmt: skip
        raise _Unread(f"Zoho Creator has no API to read workflows.{old}. {EXPORT_IT}".replace("..", "."))  # fmt: skip

    @staticmethod
    def _started(export: Export, event: str, parts: list[Part], out: ItemCheck) -> None:
        """`parts`: the workflows of the export with the planned script."""

        def starts(p: Part) -> str:
            if p.kind == "schedule":
                return prop(export.app, p.node, "frequency") or "a date"
            return prop(export.app, p.node, "record event") or ("button" if p.kind == "functions" else p.kind)  # fmt: skip

        part = next((p for p in parts if starts(p) == event), parts[0])
        out.evidence.append(f"{export.called} has the workflow '{part.label}' ({starts(part)}) with the planned script")  # fmt: skip
        if starts(part) != event:
            out.differences.append(f"starts: planned {event!r}, in Creator {starts(part)!r}")
        elif not part.active:
            raise _Unread(f"the workflow '{part.label}' is switched off. Switch it on when everything was tried")  # fmt: skip


def _running(app: App, form: str | None, script: str) -> list[Part]:
    wanted = bare(script)
    return [p for p in app.workflows if p.form == form and wanted in bare(app.text[p.node.start : p.node.end])]  # fmt: skip


# ---------------------------------------------------------------- a field, from either source


def _from_api(app: str, r: dict) -> _There:
    points = f"{r.get('ref_application') or app}/{r['ref_form']}" if r.get("ref_form") else None
    kind = "lookup" if r.get("is_lookup_field") else r.get("type")
    options = [str(c) for c in r["choices"] if c is not None] if r.get("choices") else None
    return _There(r.get("display_name") or "", r.get("link_name"), kind, r.get("mandatory"), options, points)  # fmt: skip


_PLAN_TYPES = {v: k for k, v in FILE_TYPES.items() if k != "lookup"}


def _from_export(app: str, f: FieldDef) -> _There:
    own_rows = f.type == "grid"
    points = f"{f.ref_app or app}/{f.ref}" if f.ref and not own_rows else None
    money = re.fullmatch(r"[A-Z]{3}", f.type)
    kind = "lookup" if points else "currency" if money else _PLAN_TYPES.get(f.type, f.type)
    return _There(f.label or f.link, f.link, kind, f.mandatory, f.options or None, points)
