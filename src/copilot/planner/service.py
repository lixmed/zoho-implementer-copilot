"""Glue used by both the MCP server and the CLI."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable

from pydantic import ValidationError

from copilot.planner import store
from copilot.planner.schema import Issue, PlanDraft
from copilot.planner.validate import OrgMetadata
from copilot.projects.requirements import load_units
from copilot.projects.workspace import Project
from copilot.zoho import metadata
from copilot.zoho.client import ZohoAPIError, ZohoReadClient

log = logging.getLogger(__name__)


def org_metadata(
    client: ZohoReadClient | None,
    project: Project | None = None,
    cached: dict | None = None,
    items: Iterable = (),
) -> OrgMetadata:
    """`items` of the plan: for CRM modules they create records in, the layouts are read too."""
    apps = _apps(project, cached)
    if client is None:
        return OrgMetadata(available=False, apps=apps)
    try:
        modules = [m for m in metadata.list_modules(client) if m.get("api_supported")]
        details = {
            m["api_name"]: {f["api_name"]: f for f in metadata.get_fields(client, m["api_name"])}
            for m in modules
        }
        return OrgMetadata(
            fields_by_module={m: set(f) for m, f in details.items()},
            apps=apps,
            details=details,
            required={m: _on_every_layout(client, m) for m in _filled(items) if m in details},
        )
    except (ZohoAPIError, OSError) as exc:  # network down, scope missing, ...
        log.warning("org metadata unavailable: %s", exc)
        return OrgMetadata(available=False, apps=apps)


def _filled(items: Iterable) -> set[str]:
    """CRM modules in which an integration creates records."""
    out = {i.target_where for i in items if i.kind == "pull" and i.mode == "sync" and i.target_app == "crm"}  # fmt: skip
    for i in items:
        if i.kind == "integration" and i.action != "update":
            finds = [m.find for m in i.mapping if m.find and m.find.if_missing == "create"]
            if i.target_app == "crm":
                out |= {i.target_where, *(f.where for f in finds)}
    return out


def _on_every_layout(client: ZohoReadClient, module: str) -> set[str]:
    """What a layout requires is not in the list of fields. A field that only some layouts require
    is left out: code that names no layout uses the standard one, which can't be told apart here."""
    try:
        layouts = metadata.get_layouts(client, module)
    except (ZohoAPIError, OSError) as exc:
        log.warning("layouts of %s unavailable: %s", module, exc)
        return set()
    needed = [
        {f["api_name"] for s in la["sections"] for f in s["fields"] if f.get("required")}
        for la in layouts
    ]
    return set.intersection(*needed) if needed else set()


def _apps(project: Project | None, cached: dict | None) -> list | None:
    """The setup of the project's Creator, Books and People, or None if it could not be read."""
    if project is None or not project.info.apps:
        return None
    from copilot.apps import service as linked

    try:
        return linked.load(project, cached=cached).setups
    except Exception as exc:  # noqa: BLE001 (any failure means: not checked, which is reported)
        log.warning("app setup unavailable: %s", exc)
        return None


def parse_draft(raw: dict) -> tuple[PlanDraft | None, list[Issue]]:
    try:
        return PlanDraft.model_validate(raw), []
    except ValidationError as exc:
        issues = [
            Issue(
                level="error",
                ref=".".join(str(p) for p in e["loc"]),
                message=e["msg"],
            )
            for e in exc.errors(include_url=False)
        ]
        return None, issues


def _summary(issues, coverage) -> dict:
    counts: dict[str, int] = {}
    for c in coverage:
        counts[c.status] = counts.get(c.status, 0) + 1
    return {
        "errors": [i.model_dump() for i in issues if i.level == "error"],
        "warnings": [i.model_dump() for i in issues if i.level == "warning"],
        "coverage": counts,
    }


def check(project: Project, raw: dict, client_factory: Callable[[], ZohoReadClient | None]) -> dict:
    draft, issues = parse_draft(raw)
    if draft is None:
        return {"ok": False, **_summary(issues, [])}
    units = load_units(project.requirements_dir)
    issues, _, coverage = store.check_draft(
        project, draft, units, org_metadata(client_factory(), project, items=draft.items)
    )
    return {"ok": not any(i.level == "error" for i in issues), **_summary(issues, coverage)}


def save(project: Project, raw: dict, client_factory: Callable[[], ZohoReadClient | None]) -> dict:
    draft, issues = parse_draft(raw)
    if draft is None:
        return {"saved": False, **_summary(issues, [])}
    units = load_units(project.requirements_dir)
    try:
        org = org_metadata(client_factory(), project, items=draft.items)
        plan = store.save_plan(project, draft, units, org)
    except store.PlanRejectedError as exc:
        return {"saved": False, **_summary(exc.issues, [])}
    return {
        "saved": True,
        "version": plan.version,
        "plan_md": str(project.plans_dir / f"plan.v{plan.version}.md"),
        "next_step": "Ask the human to review plan.md and run: "
        f"copilot plan approve {project.slug} --version {plan.version}",
        **_summary(plan.issues, plan.coverage),
    }
