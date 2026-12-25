"""Deluge function briefs and handoff files.

handoff/
  functions/<name>.dg          header comment (where/how to place it) + the code
  functions/<name>.tests.json  test cases: input -> expected outcome
  functions/<name>.push.json   result of the last push (status / compiler errors)
  connections.md               every connection: service, link name, scopes with reasons
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from copilot.deluge.checks import DECL_KEYWORD, FieldCatalog
from copilot.planner.schema import (
    AppFunctionItem,
    AppWorkflowItem,
    ConnectionItem,
    FieldItem,
    FunctionItem,
    Plan,
    WorkflowItem,
)
from copilot.planner.store import approved_version, load_plan
from copilot.planner.validate import OrgMetadata
from copilot.projects.workspace import Project

HEADER_START = "/* COPILOT-HANDOFF"
HEADER_END = "COPILOT-HANDOFF-END */"

CONNECTIONS_PATH = "Setup > Developer Hub > Connections > Create Connection"
MENU_PATH = "Setup > Developer Hub > Functions > + Create New Function"
CATEGORY_LABEL = {
    "automation": "Automation",
    "standalone": "Standalone",
    "button": "Button",
    "schedule": "Schedule",
    "related_list": "Related List",
    "validation": "Validation Rule",
}

CONVENTIONS = """\
House conventions (checked by check_deluge):
- Declaration: <returntype> <category>.<name>(<args>) { ... }  e.g. void automation.post_hot_lead(String lead_id)
- Read records with zoho.crm.getRecordById("<Module>", id) and null-check every value you use.
- External APIs only through invokeurl [ ... connection:"<link_name>" ]; never tokens/keys in code.
- No hard-coded record ids or emails (they differ between sandbox and production).
- Log each step with info, and build a result map: {"status": "ok"|"error", "steps": [...], "error": ...}.
  Standalone/button functions return result.toString(); automation functions log it with info.
- Use the exact field api_names from the brief; never guess a field name.
- Automation functions use CORE + WRAPPER so they can be tested without a workflow:
  * <name>_core: string standalone.<name>_core(String record_id) holds ALL the logic and returns
    result.toString() with a "status" key. This is what the test loop executes.
  * <name>: the automation function is a thin wrapper whose body only calls the core with the
    record id and logs the result. Save both with save_deluge (core name = "<name>_core").
"""

CORE_SUFFIX = "_core"


class TestCase(BaseModel):
    """One test. For record-based tests (automation cores), `record` is created first and its id
    replaces "$record_id" anywhere in `input`; `expect_record` is checked by reading it back."""

    name: str
    input: dict = Field(
        description='arguments for the function; use "$record_id" for the test record id'
    )
    expected: dict = Field(
        description="expected keys/values in the returned result map (subset match)"
    )
    module: str | None = Field(default=None, description="module of the test record, e.g. Leads")
    record: dict | None = Field(default=None, description="fake field values for the test record")
    expect_record: dict | None = Field(
        default=None, description="field values expected on the record afterwards"
    )


class FunctionNotInPlanError(LookupError):
    pass


def handoff_dir(project: Project) -> Path:
    path = project.path / "handoff" / "functions"
    path.mkdir(parents=True, exist_ok=True)
    return path


def plan_for_functions(project: Project) -> Plan:
    """The approved plan if there is one, otherwise the latest draft."""
    return load_plan(project, approved_version(project))


def app_place(app: str, where: str, plan: Plan | None = None) -> str:
    """Where a function is made. Menu names are from Zoho's help pages and change over time."""
    from copilot.apps import profiles

    if plan and app == "creator" and where in plan.new_apps:
        return f"in the file of the new app, handoff/creator/{where}.ds"
    step = profiles.get(app).build.function_steps[0]
    return step.replace("{where}", where).replace("{app}", where.split("/")[0])


def find_function(plan: Plan, name: str) -> FunctionItem | AppFunctionItem:
    """A planned function, or the testable `<automation>_core` companion of one."""
    for item in plan.items:
        if isinstance(item, (FunctionItem, AppFunctionItem)) and item.name == name:
            return item
    if name.endswith(CORE_SUFFIX):
        base = find_function(plan, name[: -len(CORE_SUFFIX)])
        if base.category == "automation":
            return base.model_copy(update={
                "name": name, "category": "standalone",
                "purpose": f"core logic of {base.name} (callable by the test loop)",
                "arguments": {"record_id": next(iter(base.arguments.values()), "record id")},
            })  # fmt: skip
    names = [i.name for i in plan.items if isinstance(i, (FunctionItem, AppFunctionItem))]
    raise FunctionNotInPlanError(f"function {name!r} is not in plan v{plan.version} (has: {names})")


def field_catalog(plan: Plan, org: OrgMetadata) -> FieldCatalog:
    fields = {m: set(f) for m, f in org.fields_by_module.items()}
    for item in plan.items:
        if isinstance(item, FieldItem):
            fields.setdefault(item.module, set()).add(item.api_name)
    subforms = {
        m: {name: f["subform_module"] for name, f in rows.items() if f.get("subform_module")}
        for m, rows in org.details.items()
    }
    return FieldCatalog(fields_by_module=fields, available=org.available, subforms=subforms)


def triggers_for(plan: Plan, fn: FunctionItem) -> list[WorkflowItem]:
    return [
        w
        for w in plan.items
        if isinstance(w, WorkflowItem)
        and any(a.type == "function" and fn.name in a.details for a in w.actions)
    ]


def _title(app: str) -> str:
    from copilot.apps import profiles

    return profiles.title(app)


def rules_for(plan: Plan, fn: AppFunctionItem) -> list[tuple[AppWorkflowItem, str]]:
    """What starts it, and when in words."""
    from copilot.planner.click_list import starts_when

    return [(r, starts_when(r)) for r in plan.items
            if isinstance(r, AppWorkflowItem) and (r.app, r.runs) == (fn.app, fn.name)]  # fmt: skip


def _names(plan: Plan, fn: AppFunctionItem, org: OrgMetadata) -> dict | str:
    """The fields it can use, by form or module: what is there, and what the plan adds."""
    from copilot.apps.sides import Side, side

    places = {fn.where}
    if fn.app == "creator":  # a function belongs to the app, so it sees all its forms
        places = {i.where for i in plan.items if getattr(i, "app", "") == "creator" and i.where.startswith(f"{fn.where}/")}  # fmt: skip
        there = [s.apps[fn.where]["forms"] for s in org.apps or [] if s.connection.app == "creator" and fn.where in s.apps]  # fmt: skip
        places |= {f"{fn.where}/{form}" for forms in there for form in forms or {}}
    found = {w: side(fn.app, w, plan.items, org) for w in sorted(places)}
    if not found or all(isinstance(x, str) for x in found.values()):
        return next((x.lstrip("!") for x in found.values() if isinstance(x, str)), f"no {_title(fn.app)} connected")  # fmt: skip
    return {w: sorted(x.names) if isinstance(x, Side) else x.lstrip("!") for w, x in found.items()}


def _built_by(plan: Plan, fn: AppFunctionItem) -> str:
    if fn.app == "books":
        return "the Builder, after approval. Rules that start it are made switched off"
    if fn.where in plan.new_apps:
        return "the app's file, which a person imports into Creator"
    return "hand, or an agent in the browser (no API)"


def next_step(project: Project, plan: Plan, fn: FunctionItem | AppFunctionItem) -> str:
    """After its code was saved."""
    if isinstance(fn, FunctionItem):
        return f"Human pushes it to the dev org with: copilot deluge push {project.slug} {fn.name}"
    if fn.app == "books":
        return f"The Builder creates it once the plan is approved: copilot apply {project.slug}"
    steps = f"copilot plan export {project.slug} steps"
    if fn.where in plan.new_apps:
        return f"When all functions of '{fn.where}' are saved, this writes the app's file and the steps: {steps}"  # fmt: skip
    return f"It is placed by hand ({steps}) or in the browser: copilot build start {project.slug} --app {fn.app}"  # fmt: skip


def app_brief(plan: Plan, fn: AppFunctionItem, org: OrgMetadata) -> dict:
    connections = [
        c.model_dump(include={"service", "link_name", "scopes"})
        for c in plan.items if isinstance(c, ConnectionItem) and c.link_name in fn.connections
    ]  # fmt: skip
    from copilot.apps import drafts

    draft = [i.id for i in plan.items if i.kind in drafts.KINDS and i.function == fn.name]
    return {
        "plan_version": plan.version, "function": fn.model_dump(), "app": fn.app,
        "place": app_place(fn.app, fn.where, plan), "names_in_the_app": _names(plan, fn, org),
        "started_by": [{"id": r.id, "on": r.where, "when": starts} for r, starts in rules_for(plan, fn)],
        "connections": connections,
        **({"first_version": f"draft_integration(project, '{draft[0]}') writes it"} if draft else {}),
        "conventions": (
            f"Write the body of a {_title(fn.app)} function. Look up how it receives its "
            f"input in Zoho's docs first: search_deluge_docs('custom function', '{fn.app}'). Use only the "
            "names listed here, a connection for every call outside, info logs, no ids or emails."
        ),
        "built_by": _built_by(plan, fn),
    }  # fmt: skip


def brief(project: Project, name: str, org: OrgMetadata) -> dict:
    plan = plan_for_functions(project)
    fn = find_function(plan, name)
    if isinstance(fn, AppFunctionItem):
        return app_brief(plan, fn, org)
    catalog = field_catalog(plan, org)
    modules = sorted({r.split(".")[0] for r in fn.uses_fields if "." in r})
    connections = [
        c.model_dump(include={"service", "link_name", "scopes"})
        for c in plan.items
        if isinstance(c, ConnectionItem) and c.link_name in fn.connections
    ]
    return {
        "plan_version": plan.version,
        "function": fn.model_dump(),
        "declaration_keyword": DECL_KEYWORD[fn.category],
        "fields": {m: sorted(catalog.fields_by_module.get(m, set())) for m in modules},
        "connections": connections,
        "triggered_by": [
            w.model_dump(include={"id", "module", "trigger", "criteria"})
            for w in triggers_for(plan, fn)
        ],
        "conventions": CONVENTIONS,
        "docs_hint": "search_deluge_docs(query, app) then read_deluge_doc(url) for exact task syntax",
    }


def render_header(plan: Plan, fn: FunctionItem | AppFunctionItem) -> str:
    if isinstance(fn, AppFunctionItem):
        started = [f"  Started by  : {r.id} '{r.title}': {starts}" for r, starts in rules_for(plan, fn)]  # fmt: skip
        return "\n".join([
            HEADER_START,
            f"  Function    : {fn.name}   (plan {fn.id}, v{plan.version})",
            f"  App         : {_title(fn.app)}, {fn.where}",
            f"  Purpose     : {fn.purpose}",
            f"  Where       : {app_place(fn.app, fn.where, plan)}",
            f"  Runs when   : {fn.runs_when}",
            *started,
            "  Connections : " + (", ".join(fn.connections) or "none"),
            f"  Created by  : {_built_by(plan, fn)}.",
            HEADER_END,
        ])  # fmt: skip
    triggers = triggers_for(plan, fn)
    lines = [
        HEADER_START,
        f"  Function    : {fn.name}   (plan {fn.id}, v{plan.version})",
        f"  Purpose     : {fn.purpose}",
        f"  Where       : {MENU_PATH}",
        f"  Category    : {CATEGORY_LABEL[fn.category]}",
        "  Arguments   : "
        + (", ".join(f"{a} <- {src}" for a, src in fn.arguments.items()) or "none"),
        "  Connections : " + (", ".join(fn.connections) or "none"),
    ]
    if triggers:
        for w in triggers:
            lines.append(
                f"  Trigger     : workflow {w.id} on {w.module} ({w.trigger}) when {w.criteria}"
            )
    else:
        lines.append("  Trigger     : none in the plan")
    lines += [
        "  Attach      : NOT attached automatically. Associate it with the workflow rule",
        "                only after the change is approved (handoff checklist).",
        HEADER_END,
    ]
    return "\n".join(lines)


def strip_header(text: str) -> str:
    start = text.find(HEADER_START)
    end = text.find(HEADER_END)
    if start != -1 and end != -1:
        return (text[:start] + text[end + len(HEADER_END) :]).strip() + "\n"
    return text


def _write_whole(path: Path, text: str) -> None:
    """Readers see the old file or the new one, never a half-written one."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        for attempt in range(50):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:  # Windows: somebody is reading the old file right now
                if attempt == 49:
                    raise
                time.sleep(0.02)
    finally:
        tmp.unlink(missing_ok=True)


def save_function(project: Project, name: str, code: str, tests: list[TestCase]) -> dict:
    plan = plan_for_functions(project)
    fn = find_function(plan, name)
    code = strip_header(code)
    folder = handoff_dir(project)
    dg = folder / f"{name}.dg"
    # The tests first: the test loop starts as soon as the code changes.
    _write_whole(folder / f"{name}.tests.json", json.dumps([t.model_dump() for t in tests], indent=2))  # fmt: skip
    _write_whole(dg, render_header(plan, fn) + "\n" + code)
    write_connections_md(project, plan)
    return {"saved": str(dg), "tests": len(tests)}


def code_sha(code: str) -> str:
    return hashlib.sha256(code.strip().encode()).hexdigest()[:12]


def has_tests(project: Project, name: str) -> bool:
    path = handoff_dir(project) / f"{name}.tests.json"
    return path.exists() and bool(json.loads(path.read_text("utf-8")))


def load_function_code(project: Project, name: str) -> str:
    dg = handoff_dir(project) / f"{name}.dg"
    if not dg.exists():
        raise LookupError(f"no saved code for {name!r}; save it first ({dg})")
    return strip_header(dg.read_text(encoding="utf-8"))


def connection_places(plan: Plan, link: str) -> dict[str, str]:
    """App -> its menu for connections, for every app whose code uses this one."""
    from copilot.apps import profiles

    used = {getattr(f, "app", "crm") for f in plan.items
            if isinstance(f, (FunctionItem, AppFunctionItem)) and link in f.connections}  # fmt: skip
    return {profiles.title(app): CONNECTIONS_PATH if app == "crm" else profiles.get(app).build.connection_path
            for app in sorted(used) or ["crm"]}  # fmt: skip


def write_connections_md(project: Project, plan: Plan) -> Path:
    conns = [c for c in plan.items if isinstance(c, ConnectionItem)]
    users: dict[str, list[str]] = {}
    for f in plan.items:
        if isinstance(f, (FunctionItem, AppFunctionItem)):
            for link in f.connections:
                users.setdefault(link, []).append(f.name)
    out = [f"# Connections: {project.slug} (plan v{plan.version})", ""]
    if not conns:
        out.append("No connections in this plan.")
    for c in conns:
        out += [
            f"## {c.connection_name}",
            "",
            f"- Service: {c.service}",
            f"- Link name: `{c.link_name}` (must match the code exactly)",
            f"- Used by: {', '.join(users.get(c.link_name, [])) or 'nothing yet'}",
            *[
                f"- Create in {app}: {path} (the client's admin authorizes it)"
                for app, path in connection_places(plan, c.link_name).items()
            ],
            "- Minimum scopes:",
            *[f"  - `{s.scope}`: {s.reason}" for s in c.scopes],
            "",
        ]
    path = project.path / "handoff" / "connections.md"
    path.write_text("\n".join(out), encoding="utf-8")
    return path


def record_push(project: Project, name: str, result: dict) -> None:
    result = {**result, "at": datetime.now(UTC).isoformat()}
    (handoff_dir(project) / f"{name}.push.json").write_text(json.dumps(result, indent=2), "utf-8")


def last_push(project: Project, name: str) -> dict | None:
    p = handoff_dir(project) / f"{name}.push.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
