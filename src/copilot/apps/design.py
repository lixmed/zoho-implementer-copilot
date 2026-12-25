"""Checks what a plan adds to other Zoho apps: forms and modules, fields, functions, and the rules
that start them.

What the same plan makes counts as there: a lookup can point to a module that does not exist yet.
Zoho's limits are taken from its docs, and names that Zoho makes itself are only predicted.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

from copilot.apps import conditions, profiles
from copilot.apps.setup import BOOKS_ENTITIES, CREATOR_TYPES
from copilot.apps.sides import (
    CUSTOM_MODULE,
    Side,
    filled_by_code,
    makes_app,
    name_of,
    new_apps,
    new_creator_app,
    planned_module,
    side,
)
from copilot.planner.schema import (
    AppField,
    AppFieldItem,
    AppFunctionItem,
    AppModuleItem,
    AppWorkflowItem,
    CommandItem,
    IntegrationItem,
    PullItem,
)

Found = list[tuple[str, str]]  # ("error" | "warning", message)

BOOKS_TYPES = {"string", "number", "amount", "date", "dropdown", "check_box", "multiline", "email",
               "url", "phone", "percent", "decimal", "lookup", "autonumber", "formula", "image", "attachment"}  # fmt: skip
# Types of the plan -> in an app file. Only what real exports have shown.
FILE_TYPES = {
    "single line": "text", "multi line": "textarea", "email": "email", "number": "number", "decimal": "decimal",
    "currency": "USD", "percent": "percentage", "date": "date", "date-time": "datetime", "dropdown": "picklist",
    "radio": "radiobuttons", "checkbox": "checkboxes", "multi select": "list", "decision box": "checkbox",
    "phone": "phonenumber", "url": "url", "rich text": "richtext", "image": "image", "file upload": "upload file",
    "auto number": "autonumber", "lookup": "picklist", "subform": "grid",
}  # fmt: skip
_WITH_DEFAULT = ("single line", "multi line", "email", "number", "decimal", "percent", "currency", "dropdown", "radio", "decision box")  # fmt: skip
CHOICES = ("dropdown", "radio", "checkbox", "multi select")
BY_API = ("create", "edit", "create_or_edit", "delete")  # rules Books' API can make
# Creator's own fields and words. A field can't be called like one of them.
_TAKEN = {"id", "added_time", "added_user", "modified_time", "modified_user", "row", "input", "old", "zoho", "thisapp", "null"}  # fmt: skip


def app_item_name(i) -> str:
    """What an item makes, for "was it planned before?"."""
    if isinstance(i, AppModuleItem):
        return f"{i.app}:{i.where}"
    if isinstance(i, AppWorkflowItem):
        return f"{i.app}:{i.where}.{i.title}"
    return f"{i.app}:{i.where}.{i.label if isinstance(i, AppFieldItem) else i.name}"


def check(i, items: Iterable, org) -> Found:
    """One app_module, app_field, app_function or app_workflow of a plan."""
    known = profiles.all_profiles()
    if i.app not in known:
        return [("error", f"unknown app '{i.app}' (known: {', '.join(sorted(known))})")]
    items = list(items)
    if isinstance(i, AppModuleItem):
        return _module(i, items, org)
    if isinstance(i, AppFieldItem):
        return field(i.app, i.where, i, items, org) + _place(i, items, org)
    if isinstance(i, AppWorkflowItem):
        return _workflow(i, items, org)
    return _place(i, items, org)


# ---------------------------------------------------------------- fields


def field(app: str, where: str, f: AppField, items: list, org, in_file: bool = False, inside: str = "") -> Found:  # fmt: skip
    """`in_file`: it has to go into an app file. `inside`: the subform it is a column of."""
    checks = {"books": _books_field, "creator": _creator_field}.get(app, _other_field)
    return checks(app, where, f, items, org, in_file, inside) + _who_fills(app, where, f, items, inside)  # fmt: skip


def _who_fills(app: str, where: str, f: AppField, items: list, inside: str) -> Found:
    """A field that people don't fill in can't be one that a record needs to be saved."""
    out: Found = []
    if f.required and not inside and name_of(app, f) in filled_by_code(items).get((app, where), []):
        out.append(("error", f"'{f.label}' is mandatory, but only code fills it, after the record was saved"))  # fmt: skip
    if f.later and (app != "creator" or inside):
        out.append(("warning", f"'{f.label}': `later` works for the fields of a form in Creator only. Everywhere else a new record asks for it"))  # fmt: skip
    elif f.later and f.required and not f.default:
        out.append(("error", f"'{f.label}' is mandatory, but a new record doesn't ask for it (`later`): give it a default"))  # fmt: skip
    return out


def _other_field(app, where, f, items, org, in_file, inside) -> Found:
    if f.data_type.casefold() in ("dropdown", "pick list", "picklist") and not f.options:
        return [("warning", "a dropdown without options")]
    return []


def _books_field(app, where, f, items, org, in_file, inside) -> Found:
    out: Found = []
    if f.data_type not in BOOKS_TYPES:
        out.append(("error", f"Books has no field type {f.data_type!r} (one of: {', '.join(sorted(BOOKS_TYPES))})"))  # fmt: skip
    if f.data_type == "dropdown" and not f.options:
        out.append(("warning", "a dropdown without options"))
    if f.columns:
        out.append(("error", f"'{f.label}': fields in Books have no columns"))
    if f.data_type == "formula" and not f.formula:
        out.append(("error", f"'{f.label}' needs `formula`"))
    elif f.data_type == "formula":
        out.append(("warning", f"'{f.label}': Books also wants to know what the formula gives (a text, a number, a date), and a plan can't say that. "
                    "If Books refuses the field, make it by hand"))  # fmt: skip
    if f.data_type == "lookup" and not f.lookup_to:
        out.append(("error", f"'{f.label}' needs `lookup_to`: contact, item, invoice or a custom module"))  # fmt: skip
    elif f.lookup_to and f.data_type != "lookup":
        out.append(("error", f"'{f.label}' has lookup_to, so its data_type is lookup"))
    elif f.lookup_to and f.lookup_to not in _entities(items, org):
        out.append(("error", f"'{f.label}' points to '{f.lookup_to}', which Books doesn't have"))
    if f.related_list and f.data_type != "lookup":
        out.append(("error", f"'{f.label}': only a lookup gives the other record a related list"))
    if not f.label.isascii():
        out.append(("warning", f"Books makes the API name of '{f.label}' from its label. For this one it can't be predicted: check it after it was created"))  # fmt: skip
    return out


def _creator_field(app, where, f, items, org, in_file, inside) -> Found:
    out: Found = []
    name, called = name_of(app, f), f"'{f.label}'" + (f" in '{inside}'" if inside else "")
    known = {*CREATOR_TYPES.values(), *FILE_TYPES}
    if f.data_type not in known:
        out.append(("error" if in_file else "warning", f"{called}: Creator has no field type '{f.data_type}' this tool knows (it knows {', '.join(sorted(known))})"))  # fmt: skip
    elif in_file and f.data_type not in FILE_TYPES:
        out.append(("error", f"{called}: how a field of type '{f.data_type}' looks in an app file is not known. Make it an app_field item of its own: "
                    "then it is a step after the import"))  # fmt: skip
    if not re.fullmatch(r"[A-Za-z]\w*", name, re.ASCII):
        out.append(("error", f"{called} needs `name`: a link name has only English letters, digits and _, and starts with a letter"))  # fmt: skip
    elif name.casefold() in _TAKEN:
        out.append(("error", f"{called}: Creator uses the name '{name}' itself"))
    if f.data_type == "lookup" or f.lookup_to:
        out += _creator_lookup(where, f, called, items, org, in_file)
    elif f.data_type in CHOICES and not f.options:
        out.append(("warning", "a dropdown without options") if not in_file else ("error", f"{called} needs options"))  # fmt: skip
    if f.data_type == "subform":
        if inside:
            out.append(("error", f"{called}: a subform can't hold another one"))
        elif not f.columns:
            out.append(("error", f"{called} needs `columns`"))
        for c in f.columns:
            out += _creator_field(app, where, c, items, org, in_file, f.label)
        out += _twice(app, f.columns, called)
    elif f.columns:
        out.append(("error", f"{called} has columns, so its data_type is subform"))
    if f.currency and f.data_type != "currency":
        out.append(("error", f"{called} has a currency, so its data_type is currency"))
    if f.default:
        out += _default(f, called, in_file)
    if f.formula and in_file:
        out.append(("error", f"{called}: formulas are not written into an app file. Make it an app_field item of its own"))  # fmt: skip
    return out


def _default(f: AppField, called: str, in_file: bool) -> Found:
    if in_file and f.data_type not in _WITH_DEFAULT:
        return [("error", f"{called}: how a default for the type '{f.data_type}' looks in an app file is not known. Leave it out")]  # fmt: skip
    if f.options and f.default not in f.options:
        return [("error", f"{called}: the default '{f.default}' is not one of its options")]
    if f.data_type in ("number", "decimal", "percent", "currency") and not conditions.NUMBER.fullmatch(f.default):  # fmt: skip
        return [("error", f"{called}: the default '{f.default}' is not a number")]
    if f.data_type == "decision box" and f.default not in ("true", "false"):
        return [("error", f"{called}: the default of a decision box is true or false")]
    return []


def _creator_lookup(where: str, f: AppField, called: str, items: list, org, in_file: bool) -> Found:
    if not f.lookup_to or "/" not in f.lookup_to:
        return [("error", f"{called} needs `lookup_to`, like '{where.partition('/')[0]}/Employee'")]
    if f.lookup_to.partition("/")[0] != where.partition("/")[0]:
        if in_file:
            return [("error", f"{called} points into another app, which an app file can't say. Make it an app_field item of its own")]  # fmt: skip
        return []
    other = side("creator", f.lookup_to, items, org, follow=False)
    if not isinstance(other, Side):
        return [("error" if other.startswith("!") else "warning", f"{called}: {other.lstrip('!')}")]
    return [("error", f"{called} shows '{n}', which '{f.lookup_to}' doesn't have") for n in f.lookup_shows if n not in other.names]  # fmt: skip


def _twice(app: str, fields: list[AppField], where: str) -> Found:
    names = Counter(name_of(app, f).casefold() for f in fields)
    return [("error", f"{where}: two fields would be called '{n}'") for n, c in names.items() if c > 1]  # fmt: skip


def _entities(items: list, org) -> set[str]:
    """What a lookup in Books can point to."""
    out = set(BOOKS_ENTITIES.values()) | {i.where for i in items if isinstance(i, AppModuleItem) and i.app == "books"}  # fmt: skip
    for s in org.apps or []:
        if s.connection.app == "books":
            out |= {m.get("module_api_name") for m in s.modules}
    return out


# ---------------------------------------------------------------- forms and modules


def _module(i: AppModuleItem, items: list, org) -> Found:
    title = profiles.title(i.app)
    out: Found = []
    same = [x.id for x in items if isinstance(x, AppModuleItem) and (x.app, x.where) == (i.app, i.where) and x.id != i.id]  # fmt: skip
    if same:
        out.append(("error", f"{same[0]} makes '{i.where}' as well"))
    connected = [s for s in org.apps or [] if s.connection.app == i.app]
    if not connected:
        out.append(("warning", f"no {title} connected, so '{i.where}' was not checked"))
    if i.app == "books":
        out += _books_module(i, connected)
    elif i.app == "creator":
        out += _creator_form(i, items, org, connected)
    elif any(i.where in s.forms for s in connected):
        out.append(("error", f"{title} already has a form '{i.where}'"))
    if i.app != "creator" and (i.reports or i.app_label):
        out.append(("warning", "reports and app_label are only for Creator"))
    in_file = i.app == "creator" and i.where.partition("/")[0] in new_apps(items, org)
    for f in i.fields:
        out += [(lv, m) for lv, m in field(i.app, i.where, f, items, org, in_file)]
    if not i.fields:
        out.append(("warning", f"'{i.label}' has no fields"))
    return out + _twice(i.app, i.fields, f"'{i.label}'")


def _books_module(i: AppModuleItem, connected: list) -> Found:
    out: Found = []
    named = CUSTOM_MODULE + re.sub(r"\W+", "_", i.label.strip().lower()).strip("_")
    if i.where != named and i.label.isascii():
        out.append(("error", f"Books makes the name from the label: `where` has to be '{named}'"))
    if len(i.label) > 25 or len(i.plural or "") > 30:
        out.append(("error", "Books allows 25 characters for the name of a module and 30 for its plural"))  # fmt: skip
    if not i.plural or not i.record_name:
        out.append(("error", "a custom module needs `plural` and `record_name`"))
    if any(m.get("module_api_name") == i.where for s in connected for m in s.modules):
        out.append(("error", f"Books already has a module '{i.where}'"))
    out.append(("warning", "custom modules need Books Premium or higher (10 modules, 25 in Ultimate)"))  # fmt: skip
    return out


def _creator_form(i: AppModuleItem, items: list, org, connected: list) -> Found:
    app, _, form = i.where.partition("/")
    if not form:
        return [("error", f"`where` has to name the form too: '{app}/<form link name>'")]
    out: Found = []
    if form.casefold() in _TAKEN:
        out.append(("error", f"Creator uses the name '{form}' itself"))
    if not new_creator_app(app, org):
        entry = next(s.apps[app] for s in connected if app in s.apps)
        if form in (entry["forms"] or {}):
            out.append(("error", f"the Creator app '{app}' already has a form '{form}'"))
    elif app not in new_apps(items, org):
        said = f"the app '{app}' is new: say in `app_label` of one of its forms what it is called"
        out.append(("error", said) if connected else ("warning", f"if {said}"))  # fmt: skip
    if i.app_label and not i.time_zone and new_creator_app(app, org):
        out.append(("warning", "say in `time_zone` where the client works, like Africa/Cairo: times and schedules of the new app follow it"))  # fmt: skip
    here = side("creator", i.where, items, org)
    names = here.fields if isinstance(here, Side) else {}
    for r in i.reports:
        for c in r.columns:
            if c.partition(".")[0] not in names:
                out.append(("error", f"the list '{r.label}' shows '{c}', which '{i.label}' doesn't have"))  # fmt: skip
        out += asked(r.conditions, here, f"the list '{r.label}'")
        out += [("error", f"the list '{r.label}': a date can't be compared in a list of the app file") for c in r.conditions
                if isinstance(here, Side) and here.kind(c.field) == "date" and c.comparator not in ("empty", "not_empty")]  # fmt: skip
    return out


def asked(asks: list, here: Side | str, whose: str) -> Found:
    """Conditions on fields of one form or module."""
    out: Found = []
    for c in asks if isinstance(here, Side) else []:
        info = here.fields.get(c.field.partition(".")[0])
        if info is None:
            if here.complete or c.field.startswith("cf_"):
                out.append(("error", f"{whose} asks for '{c.field}', which does not exist there"))
        else:
            out += [(lv, f"{whose}: {m}") for lv, m in conditions.problems(c, here.kind(c.field), info.options)]  # fmt: skip
    return out


# ---------------------------------------------------------------- the place of a field or function


def _place(i: AppFieldItem | AppFunctionItem, items: list, org) -> Found:
    """Does the place exist, and is the field or function new there?"""
    if planned_module(i.app, i.where, items):
        made = planned_module(i.app, i.where, items)
        if isinstance(i, AppFieldItem) and any(name_of(i.app, f) == name_of(i.app, i) for f in made.fields):  # fmt: skip
            return [("error", f"{made.id} gives '{i.where}' a field '{i.label}' already")]
        return []
    if i.app == "creator" and isinstance(i, AppFunctionItem) and new_creator_app(i.where, org) and makes_app(i.where, items):  # fmt: skip
        return []
    mine = [s for s in org.apps or [] if s.connection.app == i.app]
    if not mine:
        return [("warning", f"no {profiles.title(i.app)} connected, so '{i.where}' was not checked")]  # fmt: skip
    label = i.label.strip().casefold() if isinstance(i, AppFieldItem) else None
    if i.app == "books":
        if i.where not in _entities(items, org):
            return [("error", f"Books has no entity '{i.where}' this tool knows")]
        labels = {str(f.get("label") or "").casefold() for s in mine for f in s.fields.get(i.where, [])}  # fmt: skip
        if label in labels:
            return [("error", f"Books already has a field '{i.label}' on {i.where}")]
        if label is None and any(f.api_name == i.name for s in mine for f in s.functions):
            return [("error", f"Books already has a function '{i.name}'")]
        return []
    if i.app == "creator":
        app, _, form = i.where.partition("/")
        entry = next((s.apps[app] for s in mine if app in s.apps), None)
        if entry is None:
            return [("error", f"the connected Creator workspace has no app '{app}'")]
        if label is None:
            return []
        forms, what, twice = entry["forms"] or {}, f"the Creator app '{app}' has no form '{form}'", f"the form '{form}'"  # fmt: skip
    else:
        form, name = i.where, profiles.short(i.app)
        forms = next((s.forms for s in mine if form in s.forms), {})
        what, twice = f"{name} has no form '{form}'", f"the {name} form '{form}'"
    if form not in forms:
        return [("error", what)]
    names = {(f.get("display_name") or "").strip().casefold() for f in forms[form]["fields"] or []}
    return [("error", f"{twice} already has a field '{i.label}'")] if label in names else []


# ---------------------------------------------------------------- what starts a function


def _workflow(i: AppWorkflowItem, items: list, org) -> Found:
    out: Found = []
    title, here = profiles.title(i.app), side(i.app, i.where, items, org)
    if isinstance(here, str):
        out.append(("error" if here.startswith("!") else "warning", here.lstrip("!")))
    fn = next((x for x in items if isinstance(x, AppFunctionItem) and (x.app, x.name) == (i.app, i.runs)), None)  # fmt: skip
    there = any(f.api_name == i.runs for s in org.apps or [] if s.connection.app == i.app for f in s.functions)  # fmt: skip
    if fn is None and not there:
        out.append(("error", f"the plan has no function '{i.runs}' in {title} for it to start"))
    elif fn is not None and i.app == "books" and fn.where != i.where:
        out.append(("error", f"in Books a function belongs to one module: '{i.runs}' is on '{fn.where}', the rule on '{i.where}'"))  # fmt: skip
    out += _trigger(i, title) + asked(i.conditions, here, "the rule")
    for name in i.on_fields:
        if isinstance(here, Side) and name not in here.names and (here.complete or name.startswith("cf_")):  # fmt: skip
            out.append(("error", f"on_fields: '{name}' does not exist on '{i.where}'"))
    for x in items:
        if isinstance(x, (IntegrationItem, CommandItem, PullItem)) and x.function == i.runs:
            out += _fits(i, x)
            out += _decided_at_once(i, x, items) if isinstance(x, CommandItem) else []
    return out


def _decided_at_once(i: AppWorkflowItem, x: CommandItem, items: list) -> Found:
    """Whoever fills in a new record could approve it as well."""
    made = planned_module(i.app, i.where, items)
    if i.app != "creator" or not made or i.trigger not in ("create", "create_or_edit"):
        return []
    fields = {name_of(i.app, f): f for f in made.fields}
    chosen = [(f, c.value) for c in i.conditions if (f := fields.get(c.field)) and c.comparator == "equal"
              and f.data_type in CHOICES and not f.later and f.default != c.value]  # fmt: skip
    return [("warning", f"whoever fills in '{made.label}' can choose '{f.label}': {value} straight away, and {x.id} is done. "
             f"If somebody else decides that, set `later` on '{f.label}'") for f, value in chosen]  # fmt: skip


def _trigger(i: AppWorkflowItem, title: str) -> Found:
    out: Found = []
    if i.app == "books" and i.trigger == "field_input":
        out.append(("error", "nothing can run in Books while somebody fills in a form"))
    if i.trigger == "field_input" and len(i.on_fields) != 1:
        out.append(("error", "field_input needs the one field in on_fields"))
    if i.on_fields and i.trigger not in ("field_input", "edit", "create_or_edit"):
        out.append(("error", f"on_fields means nothing for the trigger '{i.trigger}'"))
    if i.trigger == "schedule" and not i.every:
        out.append(("error", "a schedule needs `every`"))
    if i.trigger == "schedule" and i.app in ("books", "creator"):
        if i.every == "hour":
            out.append(("error", f"{title} can't start something every hour: its schedules run daily, weekly or monthly"))  # fmt: skip
        more = "custom schedules need a paid plan" if i.app == "creator" else "20 schedules at most"
        out.append(("warning", f"{title}: {more}"))
    if i.trigger == "button" and not i.label:
        out.append(("error", "a button needs `label`, its text"))
    if i.trigger in ("schedule", "field_input") and i.conditions:
        out.append(("error", f"conditions ask about one record, and the trigger '{i.trigger}' has none"))  # fmt: skip
    if i.app not in ("books", "creator") and i.trigger in ("field_input", "button"):
        out.append(("warning", f"whether {title} has the trigger '{i.trigger}' was not checked"))
    if i.app == "books" and i.trigger in BY_API and (i.conditions or i.on_fields):
        what = " and ".join([*(["its conditions"] if i.conditions else []), *(["the fields it watches"] if i.on_fields else [])])  # fmt: skip
        more = "the function's code checks the conditions, and " if i.conditions else ""
        out.append(("warning", f"Books' docs don't say how its API takes {what}: {more}the rule is created switched off, so that a person can add them"))  # fmt: skip
    return out


def _fits(rule: AppWorkflowItem, x) -> Found:
    """Does it start the code at the right place and time?"""
    if isinstance(x, PullItem):
        wants = "field_input" if x.mode == "fill" else "schedule"
        if rule.trigger != wants and not (x.mode == "sync" and rule.trigger == "button"):
            return [("error", f"{x.id} reads data ({x.mode}), so '{x.function}' is started by {wants}, not by {rule.trigger}")]  # fmt: skip
        typed = next((m.target for m in x.mapping if m.target == x.match_by), None)
        if x.mode == "fill" and rule.on_fields and typed and rule.on_fields != [typed]:
            return [("error", f"{x.id} fills in the form when '{typed}' is typed, but the rule watches '{rule.on_fields[0]}'")]  # fmt: skip
        return []
    if rule.trigger in ("schedule", "field_input"):
        return [("error", f"{x.id} works with one saved record, which the trigger '{rule.trigger}' doesn't give")]  # fmt: skip
    if rule.where != x.source_where:
        return [("error", f"it is on '{rule.where}', but {x.id} starts from '{x.source_where}'")]
    if rule.trigger == "delete" and any(getattr(x, n, None) for n in ("store_id_in", "result_in", "last_sent_in")):  # fmt: skip
        return [("error", f"{x.id} writes back to the record, which is gone when the rule runs on delete")]  # fmt: skip
    return []
