"""Runs an impact analysis for a project and keeps the reports. Used by the CLI and the MCP server.

Reads from Zoho with the read-only token, and writes only into the project's `impact/` folder.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from copilot.impact import collect, resolve
from copilot.impact.engine import analyze
from copilot.impact.render import render_impact_md
from copilot.impact.rules import NOT_CHECKED
from copilot.impact.schema import (
    VALUE_KINDS,
    ChangeIntent,
    ImpactReport,
    NotChecked,
    Snapshot,
    SourceStatus,
    Target,
    Unresolved,
)
from copilot.orgs.registry import OrgProfile
from copilot.privacy.untrusted import suspicious
from copilot.projects.requirements import load_units
from copilot.projects.workspace import Project
from copilot.zoho import metadata
from copilot.zoho.client import ZohoReadClient

NOTHING_FOUND = "No references found in the areas checked."


def org_for(project: Project) -> str:
    """The live org if the project has one: that is where the dependencies are."""
    slug = project.info.production_org or project.info.org
    if not slug:
        raise LookupError(f"project {project.slug} has no linked org (copilot project link)")
    return slug


def run(
    project: Project,
    intent: ChangeIntent,
    org: OrgProfile | None = None,  # only needed for a change in CRM
    reader: ZohoReadClient | None = None,
    org_wide: collect.OrgWide | None = None,
    save: bool = True,
    apps=None,  # copilot.apps.service.ProjectApps, loaded here if not given
) -> ImpactReport | Unresolved:
    from copilot.apps import service as linked

    units = {u.id for u in load_units(project.requirements_dir)}
    if unknown := [s for s in intent.sources if s not in units]:
        raise ValueError(f"not a requirement unit id: {', '.join(unknown)}")
    if intent.creator_app:
        from copilot.impact import creator

        report = creator.run(project, intent, reader, org_wide, apps)
        return _save(project, report) if save and isinstance(report, ImpactReport) else report
    if intent.app:
        from copilot.impact import app as other

        report = other.run(project, intent, reader, org_wide, apps)
        return _save(project, report) if save and isinstance(report, ImpactReport) else report
    if org is None or reader is None:
        raise ValueError("a change in CRM needs the linked org")
    modules = metadata.list_modules(reader)
    wide = org_wide
    sources = [SourceStatus(area="modules", status="checked", count=len(modules))]
    fields, layouts = [], []
    try:
        if intent.kind == "deactivate_workflow":
            wide = wide or collect.collect_org(reader, modules)
            target = _workflow(intent, reader, modules)
            if target.workflow_id not in {str(w["id"]) for w in wide.workflows}:
                raise ValueError(f"the {target.label} could not be read, so it can't be analyzed")
        else:
            module = resolve.module_of(intent, modules)
            fields = metadata.get_fields(reader, module)
            target, row = resolve.field_target(
                intent, module, fields, lambda f: _options(reader, module, f)
            )
            if "picklist" in str(row.get("data_type")):
                row["pick_list_values"] = _options(reader, module, row)
            sources.append(SourceStatus(area=f"fields of {module}", status="checked", count=len(fields)))  # fmt: skip
            layouts, status = collect.layouts(reader, module)
            sources.append(status)
            wide = wide or collect.collect_org(reader, modules)
    except resolve.UnresolvedError as exc:
        return exc.unresolved.model_copy(update={"sources": list(intent.sources)})

    apps = apps or linked.load(project)
    snapshot = Snapshot(
        org=org.slug, environment=org.environment, taken_at=wide.taken_at, modules=modules,
        fields=fields, layouts=layouts, workflows=wide.workflows, field_updates=wide.field_updates,
        blueprints=wide.blueprints, functions=wide.functions, other_apps=apps.code_using_crm(),
        sources=[*sources, *wide.sources, *linked.relevant(apps.sources)],
    )  # fmt: skip
    _, rules, _ = analyze(snapshot, target, intent)
    snapshot.usage, usage_status = collect.usage(reader, rules)
    findings, _, checked = analyze(snapshot, target, intent)
    checked.append(usage_status)
    connected = linked.describe(apps, wide)
    for f in findings:
        f.other_apps = connected.get(f.node, [])
    findings = _with_plan(project, reader, intent, target, findings)
    complete = all(s.status == "checked" for s in checked)
    report = ImpactReport(
        project=project.slug,
        org=org.slug,
        environment=org.environment,
        snapshot_taken_at=snapshot.taken_at,
        snapshot_sha256=snapshot_hash(snapshot),
        intent=intent,
        target=target,
        complete=complete,
        headline=headline(findings, complete),
        findings=findings,
        notes=_notes(intent, target, snapshot, findings),
        checked=checked,
        not_checked=[*_not_checked(checked), *apps.not_checked],
        estimate_minutes=(
            sum(f.estimate_minutes[0] for f in findings),
            sum(f.estimate_minutes[1] for f in findings),
        ),
    )
    return _save(project, report) if save else report


def _with_plan(project, reader, intent: ChangeIntent, t: Target, findings: list) -> list:
    """Together with the integrations of the plan that use the field."""
    if intent.kind == "deactivate_workflow":
        return findings
    from copilot.impact import elsewhere, plan_refs

    lookups: dict[str, dict] = {}

    def points_to(where: str, name: str) -> str | None:
        module = where.split(".")[-1]
        if module not in lookups:
            try:
                lookups[module] = {f["api_name"]: f.get("lookup_module") for f in metadata.get_fields(reader, module)}  # fmt: skip
            except collect.ERRORS:
                lookups[module] = {}
        return lookups[module].get(name)

    def same(where: str) -> bool:
        return t.module in (where, where.split(".")[-1])  # the lines of a quote are a module

    more = plan_refs.findings(project, t, intent.kind, "crm", same, points_to)
    return sorted([*findings, *more], key=lambda f: (elsewhere.RANK[f.severity], f.what, f.where, f.id))  # fmt: skip


def snapshot_hash(s: Snapshot) -> str:
    """Identifies what was looked at, without keeping it. Usage counts change daily: left out."""
    return hashlib.sha256(s.model_dump_json(exclude={"taken_at", "usage"}).encode()).hexdigest()


def _workflow(intent, reader, modules) -> Target:
    rules = metadata.all_workflow_rules(reader)
    return resolve.workflow_target(intent, rules, resolve.ModuleNames(modules))


def _options(reader, module: str, f: dict) -> list[dict]:
    """Zoho's docs contradict each other on whether the fields list includes the options."""
    if f.get("pick_list_values"):
        return f["pick_list_values"]
    return metadata.get_picklist_values(reader, module, str(f["id"]))


def headline(findings, complete: bool) -> str:
    if not findings:
        return NOTHING_FOUND if complete else NOTHING_FOUND + " Not every area could be read."
    count = {s: sum(f.severity == s for f in findings) for s in ("high", "medium", "low")}
    return (f"{len(findings)} reference(s) found: {count['high']} high, {count['medium']} medium, "
            f"{count['low']} low.")  # fmt: skip


def _notes(intent: ChangeIntent, target: Target, s: Snapshot, findings) -> list[str]:
    notes = []
    if intent.kind == "remove_picklist_value":
        notes.append("Records that have this value now were not counted. Ask the client what they should change to.")  # fmt: skip
    if intent.kind == "rename_picklist_value":
        row = next(f for f in s.fields if f["api_name"] == target.field)
        taken = {resolve.norm(v.get("display_value")) for v in row.get("pick_list_values") or []}
        if resolve.norm(intent.new_name) in taken:
            notes.append(f'{target.field} already has an option called "{intent.new_name}".')
        notes.append("Whether Zoho updates automation by itself after a rename was not tested. Check it in a sandbox.")  # fmt: skip
    if intent.kind == "delete_field":
        notes.append("Deleting a field deletes its data in every record. This tool can't see whether there is any.")  # fmt: skip
    if intent.kind == "change_field_type":
        notes.append("Zoho's API can't change the type of a field. Plan a new field and moving the data.")  # fmt: skip
    if intent.kind == "require_field":
        notes.append("Existing records without a value were not counted.")
    if intent.kind in VALUE_KINDS and any(f.confidence == "heuristic" for f in findings):
        notes.append(
            "Deluge code can build values at run time. Matches in code are never complete."
        )
    if any(suspicious(" ".join([f.where, *f.evidence])) for f in findings):
        notes.append(
            "Some names in the org read like instructions to an AI. Look at them yourself."
        )
    return notes


def _not_checked(checked: list[SourceStatus]) -> list[NotChecked]:
    failed = [NotChecked(area=s.area, why=s.detail or s.status) for s in checked if s.status != "checked"]  # fmt: skip
    return failed + [NotChecked(area=a, why=w) for a, w in NOT_CHECKED]


# ---------------------------------------------------------------- saved reports


def impact_dir(project: Project) -> Path:
    return project.path / "impact"


def _versions(project: Project) -> list[int]:
    names = [p.name for p in impact_dir(project).glob("impact.v*.json")]
    return sorted(int(m.group(1)) for n in names if (m := re.fullmatch(r"impact\.v(\d+)\.json", n)))


def _save(project: Project, report: ImpactReport) -> ImpactReport:
    impact_dir(project).mkdir(exist_ok=True)
    versions = _versions(project)
    report.version = versions[-1] + 1 if versions else 1
    path = impact_dir(project) / f"impact.v{report.version}.json"
    path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    path.with_suffix(".md").write_text(render_impact_md(report), encoding="utf-8")
    return report


def latest_reports(project: Project) -> list[ImpactReport]:
    """The newest report for each change, oldest change first."""
    newest: dict[tuple, ImpactReport] = {}
    for v in _versions(project):
        text = (impact_dir(project) / f"impact.v{v}.json").read_text("utf-8")
        report = ImpactReport.model_validate_json(text)
        newest[report.change_key] = report
    return sorted(newest.values(), key=lambda r: r.version)
