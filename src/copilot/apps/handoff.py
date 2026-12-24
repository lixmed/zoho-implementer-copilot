"""What to do in another Zoho app, step by step.

Only CRM and Books can be built through an API. The steps here come from the app's profile and are
used twice: a person can follow them (copilot.planner.click_list), and an agent can in the browser
(copilot.browser). Afterwards `copilot verify` reads the fields back.
"""

from __future__ import annotations

from copilot.apps import profiles
from copilot.browser.editor import is_function
from copilot.planner.schema import AppFieldItem, AppFunctionItem


def screen_type(item) -> str:
    """The name of a field's type on the app's screen, where the docs give one."""
    kind = getattr(item, "data_type", "")
    return profiles.get(item.app).build.type_names.get(kind, kind)


def fill(step: str, item) -> str | None:
    """One profile step for one item. None if the step has nothing to say (no options)."""
    options = getattr(item, "options", [])
    if "{options}" in step and not options:
        return None
    app, _, form = item.where.partition("/")
    values = {
        "where": item.where, "app": app, "form": form or item.where,
        "type": screen_type(item), "label": f"**{getattr(item, 'label', '')}**",
        "required": "yes" if getattr(item, "required", False) else "no", "options": ", ".join(options),
        "runs_when": getattr(item, "runs_when", ""),
        "connections": ", ".join(getattr(item, "connections", [])) or "none",
    }  # fmt: skip
    for k, v in values.items():
        step = step.replace("{" + k + "}", v)
    return step


def steps(item: AppFieldItem | AppFunctionItem, code: str | None = None) -> list[str]:
    """`code`: a function's saved code, which decides whether it is a function or a workflow's script."""
    build = profiles.get(item.app).build
    raw = build.field_steps if isinstance(item, AppFieldItem) else build.function_steps
    if (
        code
        and build.script_steps
        and isinstance(item, AppFunctionItem)
        and not is_function(code, item.name)
    ):
        raw = build.script_steps
    return [s for step in raw if (s := fill(step, item))]
