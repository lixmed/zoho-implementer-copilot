"""A new Creator app as a file that Creator can import: forms, lookups, lists, functions, workflows.

Creator has an import for .ds files, but Zoho doesn't document how they are written. The layout here
follows exports that people have published. Only what was seen there is written. Everything else is
named in `later`, and is a step by hand after the import. No file of this module has been imported
into a real account yet, so the click list also says how to build the same forms by hand.
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from copilot.apps import conditions, creator_app
from copilot.apps.deluge_text import block, indent, quoted
from copilot.apps.design import FILE_TYPES
from copilot.apps.sides import Side, filled_by_code, name_of, side
from copilot.browser.editor import is_function
from copilot.planner.schema import (
    AppField,
    AppFieldItem,
    AppFunctionItem,
    AppModuleItem,
    AppWorkflowItem,
    Plan,
    PullItem,
)
from copilot.planner.validate import OrgMetadata
from copilot.projects.workspace import Project

EVENTS = {"create": "on add", "edit": "on edit", "create_or_edit": "on add or edit"}
REPEATS = {"day": "daily", "week": "weekly"}  # how the others are written was not seen
LOCKS = {"on add": "hidden at first", "on edit": "locked"}  # names of the workflows that do that
_DAYS = "alloweddays = 0,1,2,3,4,5,6"
_MORE = {
    "datetime": ['timedisplayoptions = "hh:mm:ss"', _DAYS], "date": [_DAYS], "upload file": ["file count = 10"],
    "autonumber": ["start index = 1"], "list": ["height = 60px"], "textarea": ["height = 100px"],
}  # fmt: skip


@dataclass
class AppFile:
    link: str
    name: str
    text: str = ""
    inside: list[str] = field(default_factory=list)  # ids of the items it makes
    later: dict[str, str] = field(default_factory=dict)  # item id -> why it is a step by hand
    notes: list[str] = field(default_factory=list)


def _bracket(head: str, lines: list[str]) -> list[str]:
    return [head, "(", *indent(lines), ")"]


class _File:
    def __init__(self, link: str, items: list, org, code: dict[str, str]) -> None:
        self.link, self.items, self.org, self.code = link, items, org, code
        self.forms = [i for i in items if isinstance(i, AppModuleItem) and i.app == "creator" and i.where.startswith(f"{link}/")]  # fmt: skip
        named = next((i for i in self.forms if i.app_label), None)
        self.out = AppFile(link, named.app_label if named else link.replace("-", " ").title())
        self.zone = next((i.time_zone for i in self.forms if i.time_zone), None)
        self.rules = [i for i in items if isinstance(i, AppWorkflowItem) and i.app == "creator" and i.where.partition("/")[0] == link]  # fmt: skip
        self.functions = [i for i in items if isinstance(i, AppFunctionItem) and i.app == "creator" and i.where == link]  # fmt: skip
        by_code = filled_by_code(items)
        self.locks = {(i.where, event): (i, lines) for i in self.forms
                      for event, lines in locks(i.fields, by_code.get(("creator", i.where), [])).items()}  # fmt: skip
        named = {i.id: link_name(i.title) or i.id.replace("-", "_") for i in self.rules}
        named |= {k: link_name(f"{i.label} {LOCKS[k[1]]}") for k, (i, _) in self.locks.items()}
        self.links = _unique(
            {k: name[:40].rstrip("_") for k, name in named.items()}
        )  # the longest seen has 42

    def side(self, form: str) -> Side:
        found = side("creator", f"{self.link}/{form}", self.items, self.org)
        return found if isinstance(found, Side) else Side()

    # ------------------------------------------------------------ forms

    def form(self, i: AppModuleItem) -> list[str]:
        link = i.where.partition("/")[2]
        plain = ["type = section", "row = 1", "column = 0", "width = medium"]
        lines = [
            f"displayname = {quoted(i.label)}",
            f"success message = {quoted(i.label + ' Added Successfully')}",
            "field alignment = left",
            *_bracket("Section", plain),
            *(x for f in i.fields for x in self.field(f)),
            *block("actions", [
                *block("on add", [*_button("submit", "submit", "Submit"), *_button("reset", "reset", "Reset")]),
                *block("on edit", [*_button("update", "submit", "Update"), *_button("cancel", "cancel", "Cancel")]),
            ]),
        ]  # fmt: skip
        return block(f"form {link}", lines)

    def field(self, f: AppField, column: bool = False) -> list[str]:
        name, kind = name_of("creator", f), FILE_TYPES[f.data_type]
        if f.data_type == "currency":
            kind = f.currency or kind
        out = [f"type = {kind}"]
        if f.label != name:
            out.append(f"displayname = {quoted(f.label)}")
        if f.data_type == "lookup":
            out += [f"values = {f.lookup_to.partition('/')[2]}.ID", f"displayformat = [{self.shown(f)}]", "sortorder = ascending"]  # fmt: skip
        elif f.options:
            out.append(f"values = {{{','.join(quoted(o) for o in f.options)}}}")
        if f.max_length and kind in ("text", "textarea", "email"):
            out.append(f"maxchar = {f.max_length}")
        out += _MORE.get(kind, [])
        if f.default:
            bare = f.data_type in ("number", "decimal", "currency", "percent", "decision box")
            value = f.default if bare else quoted(f.default)
            out.append(f"initial value = {value}{'%' if f.data_type == 'percent' else ''}")
        for c in f.columns:
            out += self.field(c, column=True)
        if not column:
            out += ["row = 1", "column = 1", "width = medium"]
        head = "".join(["must have " if f.required else "", "unique " if f.unique else "", name])
        return _bracket(head, out)

    def shown(self, f: AppField) -> str:
        """What a lookup displays: the fields the plan names, or the first text of that form."""
        there = self.side(f.lookup_to.partition("/")[2])
        names = f.lookup_shows or [next((n for n, x in there.fields.items() if x.kind == "text"), "ID")]  # fmt: skip
        return ' + " - " + '.join(names)

    # ------------------------------------------------------------ lists

    def reports(self, i: AppModuleItem) -> list[str]:
        link, here = i.where.partition("/")[2], self.side(i.where.partition("/")[2])
        labels = {name_of("creator", f): f.label for f in i.fields}
        every = [name_of("creator", f) for f in i.fields if f.data_type != "subform"]
        plural = i.plural or f"{i.label}s"
        buttons = [w for w in self.rules if w.trigger == "button" and w.where == i.where and w.id in self.out.inside]  # fmt: skip

        def rows(columns: list[str]) -> list[str]:
            out = [c + (f" as {quoted(labels[c])}" if labels.get(c, c) != c else "") for c in columns]  # fmt: skip
            for w in buttons:
                more = [f"workflow = {self.links[w.id]}"]
                if w.conditions:
                    asked = [conditions.criteria(c, here.kind(c.field)) for c in w.conditions]
                    more.append(f"condition = ({' && '.join(asked)})")
                out += _bracket(f"custom action {quoted(w.label or w.title)}", more)
            return out

        def one(head: str, title: str, columns: list[str], criteria: str = "") -> list[str]:
            where = f"show all rows from {link}" + (f" [{criteria}]" if criteria else "")
            return block(head, [f"displayName = {quoted(title)}", *_bracket(where, rows(columns))])

        out = one(f"default list {link_name(f'All {plural}')}", f"All {plural}", every)
        for r in i.reports:
            asked = [conditions.criteria(c, here.kind(c.field)) for c in r.conditions]
            out += one(
                f"list {link_name(r.label)}", r.label, r.columns or every, " && ".join(asked)
            )
        return out

    # ------------------------------------------------------------ what starts a function

    def why_later(self, i: AppWorkflowItem) -> str | None:
        if i.runs not in self.code:
            return f"the code of '{i.runs}' is not saved yet"
        if i.trigger == "schedule" and i.every not in REPEATS:
            return f"how a schedule for every {i.every} looks in an app file is not known"
        if i.trigger == "schedule" and not self.zone:
            return "without a time zone in the plan nobody knows when it would run"
        return None

    def workflows(self, today: date) -> dict[str, list[str]]:
        """Group -> its workflows, as they stand in a file."""
        out: dict[str, list[str]] = {"form": [], "schedule": [], "functions": []}
        for key, (i, lines) in self.locks.items():
            out["form"] += block(f"{self.links[key]} as {quoted(lock_title(i, key[1]))}", [
                "type = form", f"form = {i.where.partition('/')[2]}", f"record event = {key[1]}", *block("on load", _script(lines))])  # fmt: skip
        for i in (i for i in self.rules if i.id in self.out.inside):
            head, form = f"{self.links[i.id]} as {quoted(i.title)}", i.where.partition("/")[2]
            code = self.code[i.runs]
            if i.trigger == "schedule":
                start = f"{today + timedelta(days=1):%Y-%m-%d} {i.at or '01:00'}:00"
                out["schedule"] += block(head, [
                    "type = schedule", "status = inactive", f'start = "{start}"', f"frequency = {REPEATS[i.every]}",
                    f'time zone = "{self.zone}"', *block("on start", _script(call(i, code)))])  # fmt: skip
            elif i.trigger == "button":
                click = block("actions", _bracket("on click", call(i, code)))
                out["functions"] += block(head, [
                    "type = functions", f"form = {form}", "execution type = for each record", *block("on start", click)])  # fmt: skip
            else:
                for n, (event, step, lines) in enumerate(started(i, code)):
                    more = head if not n else f"{self.links[i.id]}_{n + 1} as {quoted(f'{i.title} ({n + 1})')}"  # fmt: skip
                    out["form"] += block(more, ["type = form", f"form = {form}", f"record event = {event}",
                                                *block(step, _script(lines))])  # fmt: skip
        return out

    # ------------------------------------------------------------ the whole file

    def write(self, now: datetime, version: int | None) -> AppFile:
        out = self.out
        for i in self.rules:
            if reason := self.why_later(i):
                out.later[i.id] = reason
            else:
                out.inside.append(i.id)
        for i in self.functions:
            if i.name in self.code:
                out.inside.append(i.id)
            else:
                out.later[i.id] = "its code is not saved yet"
        out.inside += [i.id for i in self.forms]
        for i in self.items:
            if isinstance(i, AppFieldItem) and i.app == "creator" and i.where.partition("/")[0] == self.link:  # fmt: skip
                out.later[i.id] = "fields of their own are added after the import"

        app = ['date format = "dd-MMM-yyyy"']
        app += [f'time zone = "{self.zone}"'] if self.zone else []
        app.append('time format = "24-hr"')
        for i in self.forms:
            app += block(f"section {i.where.partition('/')[2]}s", [*self.form(i), *self.reports(i)])
        own = [i for i in self.functions if i.id in out.inside and is_function(self.code[i.name], i.name)]  # fmt: skip
        if own:
            app += block("functions", block("Deluge", [x for i in own for x in self.code[i.name].rstrip("\n").split("\n")]))  # fmt: skip
        groups = {k: v for k, v in self.workflows(now.date()).items() if v}
        if groups:
            app += block("workflow", [x for k, v in groups.items() for x in block(k, v)])

        plan = f"\n * Plan         : v{version}" if version else ""
        head = f"/*\n * Author       : zoho-implementer-copilot\n * Generated on : {now:%d-%b-%Y %H:%M:%S}\n * Version      : 1.0{plan}\n */"  # fmt: skip
        out.text = head + "\n" + "\n".join(block(f"application {quoted(out.name)}", app)) + "\n"
        self.notes()
        return out

    def notes(self) -> None:
        out = self.out
        if any(f.help_text or any(c.help_text for c in f.columns) for i in self.forms for f in i.fields):  # fmt: skip
            out.notes.append("The help texts of the fields are not in the file: add them in the form builder.")  # fmt: skip
        money = {f.currency or "USD" for i in self.forms for f in (*i.fields, *(c for f in i.fields for c in f.columns))
                 if f.data_type == "currency"}  # fmt: skip
        if money - {"USD", "INR"}:
            out.notes.append(f"Check the currency fields after the import: {', '.join(sorted(money))}. Only USD and INR were seen in app files.")  # fmt: skip
        if any(i.trigger == "schedule" for i in self.rules if i.id in out.inside):
            out.notes.append("The schedules in the file are switched off. Switch them on when everything was tried.")  # fmt: skip
        pulled = [i for i in self.items if isinstance(i, PullItem) and i.target_where.startswith(f"{self.link}/") and i.mode == "sync"]  # fmt: skip
        if pulled:
            out.notes.append(f"Run {', '.join(sorted({f'`{i.function}`' for i in pulled}))} once before anybody works with the app: the lists it reads are empty at first.")  # fmt: skip


def _button(name: str, kind: str, label: str) -> list[str]:
    return _bracket(name, [f"type = {kind}", f"displayname = {quoted(label)}"])


def _script(lines: list[str]) -> list[str]:
    return block("actions", _bracket("custom deluge script", lines))


def link_name(text: str) -> str:
    """A link name, as Creator makes one from a label."""
    word = re.sub(r"\W+", "_", text, flags=re.ASCII).strip("_")
    return f"L_{word}" if word[:1].isdigit() else word


def _unique(names: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, name in names.items():
        n = sum(re.fullmatch(rf"{re.escape(name)}(_\d+)?", x) is not None for x in out.values())
        out[key] = f"{name}_{n + 1}" if n else name
    return out


# ---------------------------------------------------------------- what stands in a workflow


def locks(fields: list[AppField], by_code: list[str]) -> dict[str, list[str]]:
    """Record event -> what runs when the form opens. A new record doesn't ask for what code or
    somebody else fills in later, and nobody types over what code has written."""
    # https://www.zoho.com/deluge/help/client-functions/hide-show.html and enable-disable.html: both
    # work in "Load of form", and an auto number can't be named in them
    named = {name_of("creator", f): f for f in fields if f.data_type != "auto number"}
    hidden = [n for n, f in named.items() if f.later or n in by_code]
    out = {"on add": [f"hide {n};" for n in hidden], "on edit": [f"disable {n};" for n in hidden if n in by_code]}  # fmt: skip
    return {event: lines for event, lines in out.items() if lines}


def lock_title(i: AppModuleItem, event: str) -> str:
    return f"{i.label}: {LOCKS[event]}"


def call(i: AppWorkflowItem, code: str) -> list[str]:
    """The script of the workflow: a call of the function, or the saved code itself."""
    if not is_function(code, i.runs):
        return code.rstrip("\n").split("\n")
    takes_record = re.match(rf"\s*\w+\s+(?:\w+\.)?{re.escape(i.runs)}\s*\(\s*\w", code)
    return [f"thisapp.{i.runs}({'input.ID' if takes_record else ''});"]


def started(i: AppWorkflowItem, code: str) -> list[tuple[str, str, list[str]]]:
    """(record event, form event, script) of the workflows on a form that do what the rule says."""
    lines = call(i, code)
    if i.trigger == "field_input":
        return [("on add or edit", f"on user input of {i.on_fields[0]}", lines)]
    if i.trigger == "delete":  # afterwards the record can't be read any more
        return [("on delete", "on validate", lines)]
    if not i.on_fields:
        return [(EVENTS[i.trigger], "on success", lines)]
    changed = " || ".join(f"input.{f} != old.{f}" for f in i.on_fields)
    edited = ("on edit", "on success", block(f"if({changed})", lines))
    # a new record has no old values to compare with
    return [("on add", "on success", lines), edited] if i.trigger == "create_or_edit" else [edited]


# ---------------------------------------------------------------- of a project


def folder(project: Project) -> Path:
    return project.path / "handoff" / "creator"


def of_plan(project: Project, plan: Plan, live: bool = False) -> dict[str, AppFile]:
    """The files of the new Creator apps in a plan, with the code that is saved for them. `live`: with
    the code for the client's own accounts."""
    from copilot.apps import golive
    from copilot.deluge import handoff

    out = {}
    for link in plan.new_apps:
        code = {}
        for i in plan.items:
            if isinstance(i, AppFunctionItem) and i.app == "creator" and i.where == link:
                with contextlib.suppress(LookupError):
                    saved = handoff.load_function_code(project, i.name)
                    code[i.name] = golive.for_live(project, saved) if live else saved
        # its forms come from the plan alone, so nothing has to be asked in Zoho
        out[link] = write(link, plan.items, OrgMetadata(available=False), code, plan.version)
    return out


def save(project: Project, plan: Plan, live: bool = False) -> list[Path]:
    from copilot.apps import golive

    where, out = golive.live_dir(project) if live else folder(project), []
    for link, app in of_plan(project, plan, live).items():
        where.mkdir(parents=True, exist_ok=True)
        out.append(where / f"{link}.ds")
        out[-1].write_text(app.text, "utf-8")
    return out


# ---------------------------------------------------------------- writing it, and reading it back


def write(link: str, items: list, org, code: dict[str, str], version: int | None = None,
          now: datetime | None = None) -> AppFile:  # fmt: skip
    """`code`: function name -> its saved code. What has none is left out, together with its rule."""
    out = _File(link, list(items), org, code).write(now or datetime.now(UTC), version)
    if problems := misread(out, items, code):
        raise ValueError(f"the file for '{link}' does not read back as planned: {'; '.join(problems)}")  # fmt: skip
    return out


def misread(out: AppFile, items: list, code: dict[str, str]) -> list[str]:
    """Reads the file the way this tool reads any export, and compares it with the plan."""
    app = creator_app.parse(out.text)
    found = [*app.problems, *(f"unknown part {p.label}" for p in app.unknown)]
    functions, workflows = {f.link for f in app.functions}, {w.label for w in app.workflows}
    by_code = filled_by_code(items)
    for i in (i for i in items if i.id in out.inside):
        if isinstance(i, AppModuleItem):
            form = app.forms.get(i.where.partition("/")[2])
            missing = [f.label for f in i.fields if form is None or name_of("creator", f) not in form.fields]  # fmt: skip
            found += [f"{i.label}: {', '.join(missing)}"] if missing else []
            mine = locks(i.fields, by_code.get(("creator", i.where), []))
            found += [f"no workflow '{t}'" for t in (lock_title(i, e) for e in mine) if t not in workflows]  # fmt: skip
        elif isinstance(i, AppWorkflowItem):
            found += [] if i.title in workflows else [f"no workflow '{i.title}'"]
        elif is_function(code[i.name], i.name) and i.name not in functions:
            found.append(f"no function '{i.name}'")
    return found
