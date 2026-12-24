"""The handoff pack for other Zoho apps: what to add there, step by step.

Only CRM and Books can be built through an API. The steps here come from the app's profile and are
used twice: a person can follow them, and an agent can in the browser (copilot.browser). Afterwards
`copilot verify` reads the fields back.
"""

from __future__ import annotations

from copilot.apps import profiles
from copilot.browser.editor import is_function
from copilot.deluge import handoff
from copilot.planner.schema import AppFieldItem, AppFunctionItem, Plan
from copilot.projects.workspace import Project


def fill(step: str, item) -> str | None:
    """One profile step for one item. None if the step has nothing to say (no options)."""
    options = getattr(item, "options", [])
    if "{options}" in step and not options:
        return None
    app, _, form = item.where.partition("/")
    values = {
        "where": item.where, "app": app, "form": form or item.where,
        "type": getattr(item, "data_type", ""), "label": f"**{getattr(item, 'label', '')}**",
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


def render_app_handoff(project: Project, plan: Plan) -> str:
    out = [f"# Handoff for other Zoho apps: {project.slug} (plan v{plan.version})", "",
           "These apps have no API this tool could use for adding fields or functions. Follow the steps by "
           f"hand, or let an agent do them in the browser: `copilot build start {project.slug} --app <app>`.", ""]  # fmt: skip
    items = [i for i in plan.items if isinstance(i, (AppFieldItem, AppFunctionItem))]
    for app in sorted({i.app for i in items}, key=lambda a: (a == "books", a)):
        mine = [i for i in items if i.app == app]
        out += [f"## {profiles.title(app)}", ""]
        if app == "books":
            out += [
                "Created by `copilot apply` after your approval, in a test organization only:",
                "",
            ]
            out += [f"- {i.id}: {i.title}" for i in mine] + [""]
            continue
        for i in mine:
            what = (
                f'add the field "{i.label}"'
                if isinstance(i, AppFieldItem)
                else f"the function `{i.name}`"
            )
            out += [f"### {i.id}: {what}", ""]
            path = code = None
            if isinstance(i, AppFunctionItem):
                path = handoff.handoff_dir(project) / f"{i.name}.dg"
                code = handoff.load_function_code(project, i.name) if path.exists() else None
            out += [f"{n}. {s}" for n, s in enumerate(steps(i, code), 1)]
            if path:
                out.append(f"\nCode: `{path}`, the part below the header." if path.exists()
                           else "\nCode: **not saved yet** (write it with the write_deluge prompt).")  # fmt: skip
            out += ["", f"Why: {i.rationale} (asked for in {', '.join(i.sources)})", ""]
    if not items:
        out += ["Nothing in this plan is for another Zoho app.", ""]
    out += ["## Afterwards", "", f"`copilot verify {project.slug}` checks the fields in every connected app. "
            "Functions outside CRM and Books are confirmed by you: `copilot verify ... --confirm <item> --note \"...\"`.", ""]  # fmt: skip
    return "\n".join(out)
