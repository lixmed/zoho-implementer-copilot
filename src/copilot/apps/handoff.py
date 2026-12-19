"""The handoff pack for Zoho Creator and People: what to add by hand, step by step.

Neither has an API for adding fields or functions. Everything here is written so that someone who
did not plan it can do it, and so that `copilot verify` can check the fields afterwards.
"""

from __future__ import annotations

from copilot.deluge import handoff
from copilot.planner.schema import AppFieldItem, AppFunctionItem, Plan
from copilot.projects.workspace import Project

STEPS = {
    "creator": "Open the app '{app}' in Zoho Creator, edit the form '{form}', and add a field of type {type}.",
    "people": "In Zoho People open Settings > Customization > Forms > '{form}', and add a field of type {type}.",
}  # menu names from Zoho's help pages; they change between versions


def render_app_handoff(project: Project, plan: Plan) -> str:
    out = [f"# Handoff for other Zoho apps: {project.slug} (plan v{plan.version})", "",
           "Creator and People have no API for adding fields or functions, so these steps are done by hand.", ""]  # fmt: skip
    items = [i for i in plan.items if isinstance(i, (AppFieldItem, AppFunctionItem))]
    for app in ("creator", "people", "books"):
        mine = [i for i in items if i.app == app]
        if not mine:
            continue
        out += [f"## Zoho {app.capitalize()}", ""]
        if app == "books":
            out += [
                "Created by `copilot apply` after your approval, in a test organization only:",
                "",
            ]
            out += [f"- {i.id}: {i.title}" for i in mine] + [""]
            continue
        for i in mine:
            if isinstance(i, AppFieldItem):
                form = i.where.split("/", 1)[-1]
                out += [f"### {i.id}: add the field \"{i.label}\"", "",
                        "1. " + STEPS[app].format(app=i.where.split("/")[0], form=form, type=i.data_type),
                        f"2. Use exactly this label: **{i.label}**. The tool finds the field by it.",
                        f"3. Mandatory: {'yes' if i.required else 'no'}."]  # fmt: skip
                if i.options:
                    out.append(f"4. Options, in this order: {', '.join(i.options)}.")
                out += ["", f"Why: {i.rationale} (asked for in {', '.join(i.sources)})", ""]
            else:
                path = handoff.handoff_dir(project) / f"{i.name}.dg"
                code = f"`{path}` (copy the code below the header)" if path.exists() else "**not saved yet** (write it with the write_deluge prompt)"  # fmt: skip
                out += [f"### {i.id}: the function `{i.name}`", "",
                        f"1. {handoff.APP_PLACES[app].format(where=i.where)}",
                        f"2. Code: {code}",
                        f"3. Make it run: {i.runs_when}.",
                        "4. Connections it needs: " + (", ".join(i.connections) or "none"), "",
                        f"Why: {i.rationale} (asked for in {', '.join(i.sources)})", ""]  # fmt: skip
    if not items:
        out += ["Nothing in this plan is for another Zoho app.", ""]
    out += ["## Afterwards", "", f"`copilot verify {project.slug}` checks the fields in Creator, Books and People. "
            "Functions there are confirmed by you: `copilot verify ... --confirm <item> --note \"...\"`.", ""]  # fmt: skip
    return "\n".join(out)
