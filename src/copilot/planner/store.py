"""Plan versions, approvals and change-request diffs.

Approval is deliberately NOT exposed as an MCP tool. An approval is an Ed25519 signature over the
project, the plan file's hash, the requirements' hash, the approver and the time, made with a key
that only the human's passphrase unlocks (copilot.auth.keys). An approval that was written by
hand, or whose plan or requirements changed since, does not count.
"""

from __future__ import annotations

import getpass
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from copilot.apps.design import app_item_name
from copilot.apps.sides import new_apps
from copilot.auth import keys
from copilot.auth.keys import UnlockedKey
from copilot.impact.render import describe
from copilot.impact.service import latest_reports
from copilot.planner.schema import ImpactRef, Plan, PlanDraft
from copilot.planner.validate import (
    APP_ITEMS,
    OrgMetadata,
    expand_ranges,
    impact_issues,
    reports_in_scope,
    validate,
)
from copilot.projects.requirements import Unit, load_units, requirements_hash
from copilot.projects.workspace import Project


class PlanRejectedError(ValueError):
    def __init__(self, issues):
        self.issues = issues
        errors = [i for i in issues if i.level == "error"]
        super().__init__(f"plan has {len(errors)} error(s); nothing saved")


def _plan_path(project: Project, version: int) -> Path:
    return project.plans_dir / f"plan.v{version}.json"


def versions(project: Project) -> list[int]:
    nums = []
    for p in project.plans_dir.glob("plan.v*.json"):
        try:
            nums.append(int(p.stem.split(".v")[1]))
        except (IndexError, ValueError):
            continue
    return sorted(nums)


def load_plan(project: Project, version: int | None = None) -> Plan:
    all_versions = versions(project)
    if not all_versions:
        raise LookupError(f"project {project.slug} has no plans yet")
    v = version or all_versions[-1]
    path = _plan_path(project, v)
    if not path.exists():
        raise LookupError(f"plan v{v} not found (have: {all_versions})")
    return Plan.model_validate_json(path.read_text(encoding="utf-8"))


def _expanded(draft: PlanDraft, units: list[Unit]) -> PlanDraft:
    return draft.model_copy(update={"out_of_scope": expand_ranges(draft.out_of_scope, units)})


def check_draft(project: Project, draft: PlanDraft, units: list[Unit], org: OrgMetadata):
    draft = _expanded(draft, units)
    return validate(draft, units, org, latest_reports(project), _planned_before(project))


def _planned_before(project: Project) -> frozenset[tuple[str, str]]:
    found = set()
    for v in versions(project):
        for i in load_plan(project, v).items:
            if i.kind == "field":
                found.add((i.id, f"{i.module}.{i.api_name}"))
            elif i.kind == "module":
                found.add((i.id, i.api_name))
            elif isinstance(i, APP_ITEMS):
                found.add((i.id, app_item_name(i)))
    return frozenset(found)


def save_plan(project: Project, draft: PlanDraft, units: list[Unit], org: OrgMetadata) -> Plan:
    reports = latest_reports(project)
    draft = _expanded(draft, units)
    issues, delivery, coverage = validate(draft, units, org, reports, _planned_before(project))
    if any(i.level == "error" for i in issues):
        raise PlanRejectedError(issues)
    existing = versions(project)
    plan = Plan(
        **draft.model_dump(),
        project=project.slug,
        version=(existing[-1] + 1) if existing else 1,
        based_on_version=existing[-1] if existing else None,
        org=project.info.org,
        requirements_sha256=requirements_hash(units),
        delivery=delivery,
        new_apps=new_apps(draft.items, org),
        coverage=coverage,
        issues=issues,
        impact=[
            ImpactRef(
                version=r.version, change=describe(r), headline=r.headline, complete=r.complete
            )
            for r in reports_in_scope(draft, units, reports)
        ],
    )
    _plan_path(project, plan.version).write_text(plan.model_dump_json(indent=2), encoding="utf-8")
    render_plan(project, plan.version)
    return plan


# ---------------- approvals ----------------


class NotApprovedError(ValueError):
    pass


class Approval(BaseModel):
    version: int
    approved_at: datetime
    approver: str
    sha256: str  # of plan.vN.json
    requirements_sha256: str | None = None
    note: str | None = None
    signature: str | None = None  # Ed25519, base64; None on approvals made before signing existed

    def payload(self, project_slug: str) -> bytes:
        """The exact bytes that are signed."""
        return json.dumps({
            "purpose": "zoho-implementer-copilot/plan-approval/v1", "project": project_slug,
            "version": self.version, "plan_sha256": self.sha256,
            "requirements_sha256": self.requirements_sha256, "approver": self.approver,
            "approved_at": self.approved_at.isoformat(), "note": self.note,
        }, sort_keys=True).encode("utf-8")  # fmt: skip


class ApprovalLog(BaseModel):
    approvals: list[Approval] = Field(default_factory=list)


@dataclass(frozen=True)
class ApprovedPlan:
    """An approved plan, parsed from the same bytes whose hash was signed."""

    plan: Plan
    approval: Approval
    public_key: bytes

    def confirm_signed_by(self, key: UnlockedKey) -> None:
        """Before a write: the approval must verify against the key the human just unlocked, not
        only against the stored public key, which other software on this machine could replace."""
        if key.public_key != self.public_key:
            raise NotApprovedError(
                "the approval was not signed with your key; approve the plan again"
            )


def _approvals_path(project: Project) -> Path:
    return project.plans_dir / "approvals.json"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_approvals(project: Project) -> ApprovalLog:
    p = _approvals_path(project)
    return ApprovalLog.model_validate_json(p.read_text("utf-8")) if p.exists() else ApprovalLog()


def _how_to_approve(project: Project, version: int) -> str:
    return f"Review it, then run in your own terminal: copilot plan approve {project.slug} --version {version}"


def _check(
    project: Project, a: Approval, public_key: bytes, check_requirements: bool
) -> ApprovedPlan | str:
    """The approved plan, or why this approval does not count."""
    v = a.version
    if not a.signature:
        return (f"plan v{v} was approved before approvals were signed, so it no longer counts. "
                + _how_to_approve(project, v))  # fmt: skip
    if not keys.verify(public_key, a.payload(project.slug), a.signature):
        return f"the approval of plan v{v} has no valid signature from your key. {_how_to_approve(project, v)}"
    path = _plan_path(project, v)
    data = path.read_bytes() if path.exists() else b""
    if _sha(data) != a.sha256:
        return f"plan v{v} changed after it was approved. {_how_to_approve(project, v)}"
    plan = Plan.model_validate_json(data)
    if plan.org != project.info.org:
        return (f"plan v{v} was approved for org {plan.org!r}, but the project is now linked to "
                f"{project.info.org!r}. Save a new plan version for that org")  # fmt: skip
    if check_requirements:
        current = requirements_hash(load_units(project.requirements_dir))
        if current != a.requirements_sha256:
            return (f"the client's requirements changed after plan v{v} was approved. Update the "
                    f"plan if needed. {_how_to_approve(project, v)}")  # fmt: skip
    return ApprovedPlan(plan=plan, approval=a, public_key=public_key)


def _latest(project: Project, check_requirements: bool) -> ApprovedPlan | str:
    existing = versions(project)
    if not existing:
        return "there is no plan yet"
    try:
        approvals = load_approvals(project).approvals
    except ValueError:
        return f"approvals.json is damaged. {_how_to_approve(project, existing[-1])}"
    if not approvals:
        return f"no plan is approved. {_how_to_approve(project, existing[-1])}"
    public_key = keys.public_key()
    if public_key is None:
        return f"there is no approval key yet (copilot keys init). {_how_to_approve(project, existing[-1])}"
    reason = ""
    for a in reversed(approvals):
        result = _check(project, a, public_key, check_requirements)
        if isinstance(result, ApprovedPlan):
            return result
        reason = reason or result  # explain the newest one
    return reason


def require_approved_plan(project: Project) -> ApprovedPlan:
    result = _latest(project, check_requirements=True)
    if isinstance(result, str):
        raise NotApprovedError(result)
    return result


def approved_version(project: Project) -> int | None:
    """Latest version with a valid signature, unchanged plan and unchanged requirements."""
    result = _latest(project, check_requirements=True)
    return None if isinstance(result, str) else result.plan.version


def last_signed_version(project: Project) -> int | None:
    """Like approved_version, but a new client email does not count against it. Only for choosing
    what a change request is compared with; never for deciding whether something may be applied."""
    result = _latest(project, check_requirements=False)
    return None if isinstance(result, str) else result.plan.version


def render_plan(project: Project, version: int) -> Path:
    """(Re)write plan.vN.md from plan.vN.json."""
    path = project.plans_dir / f"plan.v{version}.md"
    path.write_text(_rendered(project, version)[0], encoding="utf-8")
    return path


def _rendered(project: Project, version: int) -> tuple[str, Plan, str, list[Unit]]:
    from copilot.planner.render import render_plan_md  # local import avoids a cycle

    data = _plan_path(project, version).read_bytes()
    plan, units = Plan.model_validate_json(data), load_units(project.requirements_dir)
    return render_plan_md(plan, units, _sha(data)), plan, _sha(data), units


def prepare_approval(project: Project, version: int, note: str | None = None) -> Approval:
    """Everything that can be checked before asking for the passphrase. Returns the unsigned
    approval; `approve` signs exactly this, so later file changes cannot slip in."""
    load_plan(project, version)  # friendly error if it does not exist
    expected_md, plan, plan_sha, units = _rendered(project, version)
    blocking = [i for i in plan.issues if i.level == "error"]
    if blocking:
        raise PlanRejectedError(blocking)
    if plan.requirements_sha256 != requirements_hash(units):
        raise NotApprovedError(
            f"the requirements changed since plan v{version} was saved, so it may not "
            "match what the client asks for now. Save a new plan version first"
        )
    # an impact analysis may have been made after the plan was saved
    late = [i for i in impact_issues(plan, units, latest_reports(project)) if i.level == "error"]
    if late:
        raise PlanRejectedError(late)
    md = project.plans_dir / f"plan.v{version}.md"
    if not md.exists() or md.read_text(encoding="utf-8") != expected_md:
        raise NotApprovedError(
            f"{md.name} does not match {_plan_path(project, version).name}, so what you read may "
            "not be what would be applied (one of the files, or the requirements text, changed). "
            f"Rebuild it and read it again: copilot plan render {project.slug} --version {version}"
        )
    return Approval(
        version=version,
        approved_at=datetime.now(UTC),
        approver=getpass.getuser(),
        sha256=plan_sha,
        requirements_sha256=requirements_hash(units),
        note=note,
    )


def approve(project: Project, prepared: Approval, key: UnlockedKey) -> Approval:
    record = prepared.model_copy(update={"signature": key.sign(prepared.payload(project.slug))})
    try:
        log = load_approvals(project)
    except ValueError:
        log = ApprovalLog()  # a damaged log holds nothing we could trust
    log.approvals.append(record)
    _approvals_path(project).write_text(log.model_dump_json(indent=2), encoding="utf-8")
    return record


# ---------------- change-request diff ----------------


class ItemChange(BaseModel):
    id: str
    title: str
    fields: dict[str, tuple[object, object]]  # name -> (old, new)
    estimate_delta_minutes: int


class PlanDiff(BaseModel):
    old_version: int
    new_version: int
    added: list[dict] = Field(default_factory=list)
    removed: list[dict] = Field(default_factory=list)
    changed: list[ItemChange] = Field(default_factory=list)
    questions_added: list[str] = Field(default_factory=list)
    questions_resolved: list[str] = Field(default_factory=list)
    tickets_added: list[str] = Field(default_factory=list)
    tickets_removed: list[str] = Field(default_factory=list)
    estimate_delta_minutes: int = 0
    estimate_delta_ticket_hours: float = 0.0


_IGNORED = {"sources"}  # citing more sentences is not a change to what gets built
# what an item says besides what gets built: with only these changed, Zoho stays as it is
ONLY_WORDS = ("rationale", "sources", "depends_on", "estimate_minutes", "acceptance_test", "addresses")  # fmt: skip


def diff_plans(old: Plan, new: Plan) -> PlanDiff:
    old_items = {i.id: i.model_dump(mode="json") for i in old.items}
    new_items = {i.id: i.model_dump(mode="json") for i in new.items}
    d = PlanDiff(old_version=old.version, new_version=new.version)

    for iid in new_items.keys() - old_items.keys():
        it = new_items[iid]
        d.added.append({"id": iid, "kind": it["kind"], "title": it["title"],
                        "estimate_minutes": it["estimate_minutes"]})  # fmt: skip
        d.estimate_delta_minutes += it["estimate_minutes"]
    for iid in old_items.keys() - new_items.keys():
        it = old_items[iid]
        d.removed.append({"id": iid, "kind": it["kind"], "title": it["title"],
                          "estimate_minutes": it["estimate_minutes"]})  # fmt: skip
        d.estimate_delta_minutes -= it["estimate_minutes"]
    for iid in sorted(old_items.keys() & new_items.keys()):
        a, b = old_items[iid], new_items[iid]
        changed = {
            k: (a.get(k), b.get(k))
            for k in sorted(a.keys() | b.keys())
            if k not in _IGNORED and a.get(k) != b.get(k)
        }
        if changed:
            delta = b["estimate_minutes"] - a["estimate_minutes"]
            d.changed.append(ItemChange(id=iid, title=b["title"], fields=changed,
                                        estimate_delta_minutes=delta))  # fmt: skip
            d.estimate_delta_minutes += delta
    d.added.sort(key=lambda x: x["id"])
    d.removed.sort(key=lambda x: x["id"])

    oq, nq = {q.id for q in old.questions}, {q.id for q in new.questions}
    d.questions_added, d.questions_resolved = sorted(nq - oq), sorted(oq - nq)
    ot = {t.id: t.estimate_hours for t in old.tickets}
    nt = {t.id: t.estimate_hours for t in new.tickets}
    d.tickets_added, d.tickets_removed = (
        sorted(nt.keys() - ot.keys()),
        sorted(ot.keys() - nt.keys()),
    )
    d.estimate_delta_ticket_hours = sum(nt.values()) - sum(ot.values())
    return d


def plan_json(plan: Plan) -> str:
    return json.dumps(plan.model_dump(mode="json"), indent=2)
