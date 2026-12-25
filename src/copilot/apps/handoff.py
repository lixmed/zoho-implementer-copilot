"""What to do in another Zoho app, step by step.

Only CRM and Books can be built through an API. The steps here come from the app's profile and are
used twice: a person can follow them (copilot.planner.click_list), and an agent can in the browser
(copilot.browser). Afterwards `copilot verify` reads the fields back.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from copilot.apps import conditions, profiles
from copilot.apps.sides import filled_by_code, name_of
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
        items = list(items)
        self.by_code = filled_by_code(items)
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
    names = names or Names()
    if isinstance(item, AppModuleItem):
        before, after = module_steps(item, names)
        mine = names.by_code.get((item.app, item.where), [])
        return [*before, *(field_line(item.app, f, name_of(item.app, f) in mine) for f in item.fields), *after]  # fmt: skip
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
    return out + (lock_steps(item, [item], names) if isinstance(item, AppFieldItem) else [])


# ---------------------------------------------------------------- fields, as a table or as text


def details(f: AppField, options: bool = True, by_code: bool = False) -> str:
    """What a field needs besides its label and type. `by_code`: only functions write it."""
    out = [", ".join(f.options)] if f.options and options else []
    if f.lookup_to:
        shows = f", shows {', '.join(f.lookup_shows)}" if f.lookup_shows else ""
        out.append(f"points to {f.lookup_to.rpartition('/')[2]}{shows}")
    if f.related_list:
        out.append(f"the other record lists them as '{f.related_list}'")
    out += [f"formula: {f.formula}"] if f.formula else []
    out += ["no duplicate values"] if f.unique else []
    out += [f"starts as {f.default}"] if f.default else []
    out += ["only code fills it"] if by_code else ["not asked for in a new record"] if f.later else []  # fmt: skip
    out += [f"in {f.currency}"] if f.currency else []
    out += [f"at most {f.max_length} characters"] if f.max_length else []
    out += [f"help text: {f.help_text}"] if f.help_text else []
    if f.columns:
        out.append(f"columns: {', '.join(f'{c.label} ({_kind(c)})' for c in f.columns)}")
    return "; ".join(out)


def _kind(c: AppField) -> str:
    return c.data_type + (f": {more}" if (more := details(c)) else "")


def field_line(app: str, f: AppField, by_code: bool = False) -> str:
    more = f". {said}" if (said := details(f, by_code=by_code)) else ""
    return f"Field **{f.label}**, name `{name_of(app, f)}`: {screen_type(f, app)}{', mandatory' if f.required else ''}{more}."  # fmt: skip


def field_table(app: str, fields: list[AppField], by_code: Iterable[str] = ()) -> list[str]:
    def cell(text: str) -> str:
        return text.replace("|", "\\|")

    rows = ["| Exact label | Name | Type | Mandatory | Details |", "|---|---|---|---|---|"]
    return rows + [f"| {cell(f.label)} | `{name_of(app, f)}` | {screen_type(f, app)} | {'yes' if f.required else 'no'} | {cell(details(f, by_code=name_of(app, f) in by_code))} |"
                   for f in fields]  # fmt: skip


def module_steps(i: AppModuleItem, names: Names | None = None) -> tuple[list[str], list[str]]:
    """The steps before and after the table of its fields."""
    build, title = profiles.get(i.app).build, profiles.title(i.app)
    raw = build.module_steps or [
        f"In {title}, make a form or module called {{label}}. Where its settings have that is not known to this tool. Its name for code has to be `{{where}}`.",
        "Add the fields of the table, in this order: {fields}.", "Save it.",
    ]  # fmt: skip
    at = next((n for n, s in enumerate(raw) if "{fields}" in s), len(raw) - 1)
    labels = ", ".join(f.label for f in i.fields) or "it has none"
    done = [fill(s, i, fields=labels) for s in raw]
    after = [*done[at + 1 :], *lock_steps(i, i.fields, names or Names())]
    return [s for s in done[: at + 1] if s], [s for s in after if s]


def access_steps(i: AppModuleItem, names: Names) -> list[str]:
    return [s for x in profiles.get(i.app).build.access_steps if (s := fill(x, i, names))]


def lock_steps(item, fields: list[AppField], names: Names) -> list[str]:
    """How to keep people from filling in what code or somebody else fills in. `item`: any item of
    the plan in that form or module."""
    mine = names.by_code.get((item.app, item.where), [])
    texts = {x.starts: _inline(x.text) for x in lock_scripts(item.app, fields, mine)}
    more = {"locked": ", ".join(f"**{f.label}**" for f in fields if name_of(item.app, f) in mine),
            "hide": texts.get("on add", ""), "lock": texts.get("on edit", "")}  # fmt: skip
    return [fill(s, item, names, **more) for s in profiles.get(item.app).build.lock_steps
            if all(v for k, v in more.items() if "{" + k + "}" in s)]  # fmt: skip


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


def lock_scripts(app: str, fields: list[AppField], by_code: list[str]) -> list[Script]:
    """Creator: what runs when a form opens."""
    from copilot.apps.creator_file import locks

    if app != "creator":
        return []
    events = {"on add": "Created", "on edit": "Edited"}
    return [Script(events[e], "Load of form", "\n".join(x), e) for e, x in locks(fields, by_code).items()]  # fmt: skip


def _inline(text: str) -> str:
    return f"`{' '.join(x.strip() for x in text.splitlines())}`"


def _shown(text: str, function: str) -> str:
    return _inline(text) if text.count("\n") < 4 else f"the saved code of `{function}`, below its header"  # fmt: skip
