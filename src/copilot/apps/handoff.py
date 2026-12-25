"""What to do in another Zoho app, step by step.

Only CRM and Books can be built through an API. The steps here come from the app's profile and are
used twice: a person can follow them (copilot.planner.click_list), and an agent can in the browser
(copilot.browser). Afterwards `copilot verify` reads the fields back.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from copilot.apps import conditions, profiles
from copilot.apps.sides import name_of
from copilot.browser.editor import is_function
from copilot.planner.schema import (
    AppField,
    AppFieldItem,
    AppFunctionItem,
    AppModuleItem,
    AppWorkflowItem,
)

EVENTS = {"create": "created", "edit": "edited", "create_or_edit": "created or edited", "delete": "deleted"}  # fmt: skip
EVERY = {"hour": "every hour", "day": "Daily", "week": "Weekly", "month": "Monthly"}
_OPTIONAL = (
    "options",
    "conditions",
    "on_fields",
)  # a step that asks for one is left out without it


class Names:
    """What the screen shows for the names that code uses. Known for what the plan makes, the others
    stay as they are."""

    def __init__(self, items: Iterable = ()) -> None:
        self.modules: dict[tuple[str, str], AppModuleItem] = {}
        self.fields: dict[tuple[str, str], dict[str, AppField]] = {}
        for i in items:
            if isinstance(i, AppModuleItem):
                self.modules[i.app, i.where] = i
            mine = i.fields if isinstance(i, AppModuleItem) else [i] if isinstance(i, AppFieldItem) else []  # fmt: skip
            for f in mine:
                self.fields.setdefault((i.app, i.where), {})[name_of(i.app, f)] = f

    def label(self, app: str, where: str) -> str | None:
        made = self.modules.get((app, where))
        return made and (made.plural or made.label)

    def module(self, app: str, where: str) -> str:
        label = self.label(app, where)
        return f"**{label}** (`{where}`)" if label else f"'{where}'"

    def field(self, app: str, where: str, name: str) -> str:
        """'Stage', and 'Employee > People ID' for a field behind a lookup."""
        first, _, rest = name.partition(".")
        f = self.fields.get((app, where), {}).get(first)
        if f is None:
            made = self.modules.get((app, where))
            return made.record_name or name if made and name == "record_name" else name
        return f"{f.label} > {self.field(app, f.lookup_to or '', rest)}" if rest else f.label

    def asked(self, item) -> str:
        """The conditions of a rule, in words."""
        rows = getattr(item, "conditions", [])
        return " and ".join(conditions.words(c, self.field(item.app, item.where, c.field)) for c in rows)  # fmt: skip

    def watched(self, item) -> str:
        return ", ".join(self.field(item.app, item.where, f) for f in getattr(item, "on_fields", []))  # fmt: skip


def screen_type(item, app: str | None = None) -> str:
    """The name of a field's type on the app's screen, where the docs give one."""
    kind = getattr(item, "data_type", "")
    return profiles.get(app or item.app).build.type_names.get(kind, kind)


def fill(step: str, item, names: Names | None = None, **more: str) -> str | None:
    """One profile step for one item. None if the step has nothing to say (no options)."""
    options, names = getattr(item, "options", []), names or Names()
    app, _, form = item.where.partition("/")
    values = {
        "where": item.where, "module": names.module(item.app, item.where), "app": app, "form": form or item.where, "title": f"**{item.title}**",
        "type": screen_type(item), "label": f"**{getattr(item, 'label', None) or item.title}**",
        "plural": f"**{getattr(item, 'plural', None) or ''}**", "record_name": f"**{getattr(item, 'record_name', None) or 'Name'}**",
        "required": "yes" if getattr(item, "required", False) else "no", "options": ", ".join(options),
        "runs_when": getattr(item, "runs_when", ""), "function": getattr(item, "runs", ""),
        "connections": ", ".join(getattr(item, "connections", [])) or "none",
        "conditions": names.asked(item), "on_fields": names.watched(item),
        "every": EVERY.get(getattr(item, "every", None) or "", ""), "at": getattr(item, "at", None) or "a time when nobody works",
        "event": EVENTS.get(getattr(item, "trigger", ""), ""),
    } | more  # fmt: skip
    for k, v in values.items():
        if "{" + k + "}" in step:
            if not v and k in _OPTIONAL:
                return None
            step = step.replace("{" + k + "}", v)
    return step


def steps(
    item, code: str | None = None, names: Names | None = None, started_by: Iterable = ()
) -> list[str]:
    """`code`: the saved code of the function, or of the one a rule starts. It decides whether it is
    a function or a workflow's script. `started_by`: the rules of the plan that run this function."""
    if isinstance(item, AppModuleItem):
        before, after = module_steps(item)
        return [*before, *(field_line(item.app, f) for f in item.fields), *after]
    if isinstance(item, AppWorkflowItem):
        return rule_steps(item, code, names)
    build = profiles.get(item.app).build
    raw = build.field_steps if isinstance(item, AppFieldItem) else build.function_steps
    if (
        code
        and build.script_steps
        and isinstance(item, AppFunctionItem)
        and not is_function(code, item.name)
    ):
        raw = build.script_steps
    if rules := " and ".join(f"**{r.title}** ({r.id})" for r in started_by):
        raw = [
            f"What starts it is a part of its own: {rules}." if "{runs_when}" in s else s
            for s in raw
        ]
    out = [s for step in raw if (s := fill(step, item, names))]
    if isinstance(item, AppFieldItem) and (more := details(item, options=False)):
        out.insert(-1, f"Also: {more}.")
    return out


# ---------------------------------------------------------------- fields, as a table or as text


def details(f: AppField, options: bool = True) -> str:
    """What a field needs besides its label and type."""
    out = [", ".join(f.options)] if f.options and options else []
    if f.lookup_to:
        shows = f", shows {', '.join(f.lookup_shows)}" if f.lookup_shows else ""
        out.append(f"points to {f.lookup_to.rpartition('/')[2]}{shows}")
    if f.related_list:
        out.append(f"the other record lists them as '{f.related_list}'")
    out += [f"formula: {f.formula}"] if f.formula else []
    out += ["no duplicate values"] if f.unique else []
    out += [f"starts as {f.default}"] if f.default else []
    out += [f"in {f.currency}"] if f.currency else []
    out += [f"at most {f.max_length} characters"] if f.max_length else []
    out += [f"help text: {f.help_text}"] if f.help_text else []
    if f.columns:
        out.append(f"columns: {', '.join(f'{c.label} ({_kind(c)})' for c in f.columns)}")
    return "; ".join(out)


def _kind(c: AppField) -> str:
    return c.data_type + (f": {more}" if (more := details(c)) else "")


def field_line(app: str, f: AppField) -> str:
    more = f". {details(f)}" if details(f) else ""
    return f"Field **{f.label}**, name `{name_of(app, f)}`: {screen_type(f, app)}{', mandatory' if f.required else ''}{more}."  # fmt: skip


def field_table(app: str, fields: list[AppField]) -> list[str]:
    def cell(text: str) -> str:
        return text.replace("|", "\\|")

    rows = ["| Exact label | Name | Type | Mandatory | Details |", "|---|---|---|---|---|"]
    return rows + [f"| {cell(f.label)} | `{name_of(app, f)}` | {screen_type(f, app)} | {'yes' if f.required else 'no'} | {cell(details(f))} |"
                   for f in fields]  # fmt: skip


def module_steps(i: AppModuleItem) -> tuple[list[str], list[str]]:
    """The steps before and after the table of its fields."""
    build, title = profiles.get(i.app).build, profiles.title(i.app)
    raw = build.module_steps or [
        f"In {title}, make a form or module called {{label}}. Where its settings have that is not known to this tool. Its name for code has to be `{{where}}`.",
        "Add the fields of the table, in this order: {fields}.", "Save it.",
    ]  # fmt: skip
    at = next((n for n, s in enumerate(raw) if "{fields}" in s), len(raw) - 1)
    names = ", ".join(f.label for f in i.fields) or "it has none"
    done = [fill(s, i, fields=names) for s in raw]
    return [s for s in done[: at + 1] if s], [s for s in done[at + 1 :] if s]


# ---------------------------------------------------------------- what starts a function


def rule_steps(i: AppWorkflowItem, code: str | None, names: Names | None = None) -> list[str]:
    build, title = profiles.get(i.app).build, profiles.title(i.app)
    group = i.trigger if i.trigger in ("field_input", "button", "schedule") else "record"
    raw = build.rule_steps.get(group)
    if raw is None:
        starts = {"record": f"a record of '{i.where}' is {{event}}", "button": "somebody clicks {label}", "schedule": "{every}, from {at}"}.get(group, "{on_fields} is filled in")  # fmt: skip
        raw = [f"In {title}, make what starts the function `{{function}}`: {starts}. Its name: {{title}}. Where the settings have that is not known to this tool.",
               "Only when: {conditions}.", "Leave it switched off until everything it uses is there and tried."]  # fmt: skip
    if i.app != "creator" or group == "schedule" and code is None:
        return [s for step in raw if (s := fill(step, i, names, script=f"`thisapp.{i.runs}();`"))]
    if code is None:
        return [f"The code of `{i.runs}` is not saved yet: write it with the write_deluge prompt.",
                *(s for step in raw if (s := fill(step, i, names, script="the one that calls it", moment="Successful form submission")))]  # fmt: skip
    return [s for x in scripts(i, code) for step in raw
            if (s := fill(step, i, names, event=x.event, moment=x.moment, script=_shown(x.text, i.runs)))]  # fmt: skip


class Script(NamedTuple):
    """What a workflow in Creator runs."""

    event: str  # as on the screen. Empty for buttons and schedules
    moment: str
    text: str
    starts: str  # as an exported app says it: "on add", "button", "daily"

    @property
    def place(self) -> str:
        return ", ".join(x for x in (self.event, self.moment) if x)


def scripts(i: AppWorkflowItem, code: str) -> list[Script]:
    """A rule becomes one workflow, or two: a new record has no old values to compare with."""
    from copilot.apps.creator_file import REPEATS, call, started

    if i.trigger in ("field_input", "button", "schedule"):
        starts = {"field_input": "on add or edit", "button": "button"}.get(i.trigger) or REPEATS.get(i.every, i.every)  # fmt: skip
        return [Script("", "", "\n".join(call(i, code)), starts)]
    events = {"on add": "Created", "on edit": "Edited", "on add or edit": "Created or Edited", "on delete": "Deleted"}  # fmt: skip
    moments = {"on validate": "Validations on form submission", "on success": "Successful form submission"}  # fmt: skip
    return [Script(events[e], moments[m], "\n".join(lines), e) for e, m, lines in started(i, code)]


def _shown(text: str, function: str) -> str:
    lines = text.split("\n")
    return f"`{' '.join(x.strip() for x in lines)}`" if len(lines) < 5 else f"the saved code of `{function}`, below its header"  # fmt: skip
