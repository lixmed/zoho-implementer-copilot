"""`copilot drift`: what changed in the org since it was last verified, and what that touches."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from copilot.impact import service as impact
from copilot.impact.schema import Unresolved
from copilot.orgs.registry import OrgProfile
from copilot.projects.requirements import mask_contacts
from copilot.projects.workspace import Project
from copilot.verify.service import load_baseline
from copilot.verify.state import OrgState, read_state

MAX_DETAILS = 8


class Change(BaseModel):
    object: str
    label: str
    change: Literal["added", "removed", "changed"]
    details: list[str] = Field(default_factory=list)
    plan_items: list[str] = Field(default_factory=list)
    requirements: list[str] = Field(default_factory=list)
    findings: list[str] = Field(default_factory=list)


class DriftReport(BaseModel):
    project: str
    org: str
    since: str
    plan_version: int
    changes: list[Change] = Field(default_factory=list)
    not_compared: list[str] = Field(default_factory=list)
    impact: list[str] = Field(default_factory=list)


def _objects(s: OrgState) -> dict[str, dict[str, tuple[str, dict]]]:
    """area -> object id (as in the impact graph) -> (label, content)."""
    out: dict[str, dict] = {"modules": {f"module:{m['api_name']}": (f"module {m['api_name']}", m) for m in s.modules}}  # fmt: skip
    for module, rows in s.fields.items():
        out[f"fields of {module}"] = {
            f"field:{module}.{f['api_name']}": (f"field {module}.{f['api_name']}", f) for f in rows
        }
    for module, rows in s.layouts.items():
        out[f"layouts of {module}"] = {f"layout:{x['id']}": (f"layout '{x['name']}' ({module})", x) for x in rows}  # fmt: skip

    def named(prefix: str, what: str, rows: list[dict], name: str = "name") -> dict:
        return {f"{prefix}:{r['id']}": (f"{what} '{r.get(name)}'", r) for r in rows}

    out["workflow rules"] = named("workflow", "workflow rule", s.workflows)
    out["field update actions"] = named("action:field_updates", "field update", s.field_updates)
    out["blueprints"] = named("blueprint", "blueprint", s.blueprints)
    out["Deluge functions"] = named("function", "function", s.functions, "api_name")
    return out


def _flat(value, path: str = "") -> dict[str, str]:
    if isinstance(value, dict):
        items = [(f"{path}.{k}" if path else str(k), v) for k, v in value.items()]
    elif isinstance(value, list):
        ids = [x.get("id") or x.get("api_name") if isinstance(x, dict) else None for x in value]
        unique = all(ids) and len(set(map(str, ids))) == len(ids)
        names = [str(x.get("api_name") or x.get("display_value") or x.get("name") or i) if unique else str(n)
                 for n, (x, i) in enumerate(zip(value, ids, strict=True), 1)]  # fmt: skip
        if len(set(names)) != len(names):
            names = [str(i) for i in ids]
        items = [(f"{path}[{n}]", v) for n, v in zip(names, value, strict=True)]
    else:
        return {path: "" if value is None else str(value)}
    return {k: v for p, x in items for k, v in _flat(x, p).items()}


def _short(text: str) -> str:
    text = mask_contacts(" ".join(text.split()))
    return repr(text if len(text) <= 60 else text[:59] + "…")


def _details(old: dict, new: dict) -> list[str]:
    a, b = _flat(old), _flat(new)
    out = []
    for key in sorted(a.keys() | b.keys()):
        before, after = a.get(key, ""), b.get(key, "")
        if before == after:
            continue
        if key == "code_sha":
            out.append("its code changed")
        else:
            out.append(f"{key}: {_short(before)} -> {_short(after)}")
    return out[:MAX_DETAILS] + (
        [f"and {len(out) - MAX_DETAILS} more"] if len(out) > MAX_DETAILS else []
    )


def compare(old: OrgState, new: OrgState) -> tuple[list[Change], list[str]]:
    changes, skipped = [], []
    a, b = _objects(old), _objects(new)
    for area in sorted(a.keys() | b.keys()):
        status = {"checked"} if area == "modules" else {old.source(area), new.source(area)}
        if "failed" in status:
            skipped.append(f"{area}: could not be read {'now' if new.source(area) == 'failed' else 'last time'}")  # fmt: skip
            continue
        before, after = a.get(area, {}), b.get(area, {})
        if "partial" in status:
            skipped.append(f"{area}: not read completely, so only entries read both times are compared")  # fmt: skip
        for key in sorted(before.keys() | after.keys()):
            if key in before and key in after:
                (label, x), (_, y) = before[key], after[key]
                if area == "Deluge functions" and None in (x["code_sha"], y["code_sha"]):
                    x, y = {**x, "code_sha": None}, {**y, "code_sha": None}
                if details := _details(x, y):
                    changes.append(Change(object=key, label=label, change="changed", details=details))  # fmt: skip
            elif "partial" not in status:
                kind, side = ("removed", before) if key in before else ("added", after)
                changes.append(Change(object=key, label=side[key][0], change=kind))
    return changes, skipped


def drift(project: Project, org: OrgProfile, reader) -> DriftReport:
    old, data = load_baseline(project, org.slug)
    if old.zoho_org_id != org.zoho_org_id:
        raise ValueError(f"'{org.slug}' is not the same Zoho org it was when it was verified")
    new, _, wide = read_state(org, reader, set(old.fields) | set(old.layouts))
    changes, skipped = compare(old, new)
    reports = [r for r in impact.latest_reports(project)]
    for c in changes:
        c.plan_items = sorted(data["links"].get(c.object, []))
        c.requirements = sorted({u for i in c.plan_items for u in data["sources"].get(i, [])})
        c.findings = sorted({f.id for r in reports if r.org == org.slug for f in r.findings if f.node == c.object})  # fmt: skip
    return DriftReport(
        project=project.slug, org=org.slug, since=old.taken_at.strftime("%Y-%m-%d %H:%M"),
        plan_version=data["plan_version"], changes=changes, not_compared=skipped,
        impact=_impact_changes(project, org, reader, wide, reports) if changes else [],
    )  # fmt: skip


def _impact_changes(project, org, reader, wide, reports) -> list[str]:
    """Repeat the saved analyses on the org as it is now, without saving, and compare findings."""
    out = []
    for r in reports:
        name = f"impact.v{r.version} ({r.target.label})"
        if r.org != org.slug:
            out.append(f"{name} was made on '{r.org}', so it was not repeated here")
            continue
        now = impact.run(project, r.intent, org, reader, wide, save=False)
        if isinstance(now, Unresolved):
            out.append(f"{name}: {now.why}, so it can't be repeated")
            continue
        before, after = {f.id: f for f in r.findings}, {f.id: f for f in now.findings}
        out += [f"{name}: NEW {after[i].severity} finding {i}: {after[i].what}: {after[i].where}"
                for i in sorted(after.keys() - before.keys())]  # fmt: skip
        out += [f"{name}: {i} is gone: {before[i].what}: {before[i].where}" for i in sorted(before.keys() - after.keys())]  # fmt: skip
        out += [f"{name}: {i} went from {before[i].severity} to {after[i].severity}: {after[i].where}"
                for i in sorted(before.keys() & after.keys()) if before[i].severity != after[i].severity]  # fmt: skip
    return out


def render_drift_md(r: DriftReport) -> str:
    out = [f"# Drift: {r.project} on {r.org}", "", f"Compared with the state verified on {r.since} UTC (plan v{r.plan_version}).", ""]  # fmt: skip
    if not r.changes:
        out.append("No differences found in the areas compared.")
    related = [c for c in r.changes if c.plan_items or c.findings]
    other = [c for c in r.changes if c not in related]
    for title, rows in (("Touches this project", related), ("Other changes", other)):
        if not rows:
            continue
        out += [f"## {title} ({len(rows)})", ""]
        for c in rows:
            out.append(f"- **{_clean(c.label)}** was {c.change}")
            out += [f"  - `{_clean(d)}`" for d in c.details]
            if c.plan_items:
                out.append(f"  - built for {', '.join(c.plan_items)}, requirement(s) {', '.join(c.requirements)}")  # fmt: skip
            if c.findings:
                out.append(f"  - part of impact finding(s) {', '.join(c.findings)}")
        out.append("")
    if r.impact:
        out += ["## Impact analyses", "", *(f"- {_clean(x)}" for x in r.impact), ""]
    if r.not_compared:
        out += ["## Not compared", "", *(f"- {_clean(x)}" for x in r.not_compared), ""]
    out.append(f"To accept this as the new state, check it and run: copilot verify {r.project}")
    return "\n".join(out) + "\n"


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).replace("`", "'")
