"""`copilot verify`: proof of delivery, per requirement. Read-only towards Zoho.

Handoff items stay "needs manual confirmation" until the human confirms them with their
passphrase. A confirmation is a signature over the item as it was planned, so it stops counting if
the item changes, and nothing else can create one.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from copilot.apps import golive
from copilot.apps.connection import AppConnection, AppRegistry
from copilot.auth import keys
from copilot.auth.keys import UnlockedKey
from copilot.changes.apply import list_changesets
from copilot.changes.build import needs_crm
from copilot.deluge import handoff
from copilot.deluge.testloop import TestRun, code_sha
from copilot.impact.schema import SourceStatus
from copilot.orgs.registry import NO_CRM, NO_CRM_LIVE, OrgProfile, OrgRegistry
from copilot.planner import store
from copilot.planner.schema import Plan
from copilot.planner.validate import APP_ITEMS
from copilot.projects.requirements import load_units
from copilot.projects.workspace import Project
from copilot.verify.apps import Export
from copilot.verify.check import ItemCheck, check_items, combine, planned_modules
from copilot.verify.state import NoCrm, OrgState, read_state

LABEL = {
    "missing": "missing",
    "different": "different",
    "needs_manual_confirmation": "needs manual confirmation",
    "confirmed_by_hand": "confirmed by hand",
    "verified_in_org": "verified in the org",
    "test_passed": "test passed",
    "open_question": "open question",
    "out_of_scope": "out of scope",
    "ticket_only": "needs manual confirmation",
}


class Confirmation(BaseModel):
    item_id: str
    item_sha256: str  # of the plan item as it was confirmed
    org: str
    confirmed_by: str
    confirmed_at: datetime
    note: str
    signature: str | None = None

    def payload(self, project_slug: str) -> bytes:
        data = self.model_dump(mode="json", exclude={"signature"})
        return json.dumps({"purpose": "zoho-implementer-copilot/confirmation/v1",
                           "project": project_slug, **data}, sort_keys=True).encode("utf-8")  # fmt: skip


class Requirement(BaseModel):
    unit_id: str
    text: str
    status: str
    items: list[str] = Field(default_factory=list)
    note: str | None = None


class VerifyReport(BaseModel):
    project: str
    version: int = 0
    plan_version: int
    org: str
    environment: str
    checked_at: datetime
    complete: bool
    requirements: list[Requirement]
    items: list[ItemCheck]
    notes: list[str] = Field(default_factory=list)
    sources: list[SourceStatus] = Field(default_factory=list)
    apps: list[str] = Field(default_factory=list)  # the accounts of other apps it was compared with

    @property
    def ok(self) -> bool:
        """Nothing missing or different. Says nothing about what is still to be confirmed."""
        return self.complete and not any(i.status in ("missing", "different") for i in self.items)


def org_for(project: Project, live: bool) -> OrgProfile | NoCrm:
    """What to compare with: the CRM org or, if the plan builds nothing there, the other apps."""
    slug = project.target(live)
    if slug not in (None, NO_CRM, NO_CRM_LIVE):
        return OrgRegistry().get(slug)
    crm = needs_crm(signed_plan(project))
    if crm or slug is None:
        why = f"{', '.join(crm)}: built in CRM, but the project" if crm else "the project"
        raise LookupError(f"{why} has no {'production' if live else 'linked'} org (copilot project link "
                          f"{project.slug} {'--production-org' if live else '--org'} <org>)")  # fmt: skip
    if live and not live_apps(project):
        raise LookupError("no live account is linked, only test accounts. Connect the client's own, read-only: "
                          "copilot connect-app <app> --name <name>, then copilot project link")  # fmt: skip
    return NoCrm(slug=slug, environment="production" if live else "test")


def live_apps(project: Project) -> list[AppConnection]:
    registry = AppRegistry()
    return [c for slug in project.info.apps if (c := registry.get(slug)).live]


def signed_plan(project: Project) -> Plan:
    version = store.last_signed_version(project)
    if version is None:
        raise store.NotApprovedError("there is no approved plan to verify against")
    return store.load_plan(project, version)


# ---------------------------------------------------------------- confirmations by the human


def _dir(project: Project) -> Path:
    return project.path / "verify"


def _confirmations_path(project: Project) -> Path:
    return _dir(project) / "confirmations.json"


def _item_sha(item) -> str:
    return hashlib.sha256(
        json.dumps(item.model_dump(mode="json"), sort_keys=True).encode()
    ).hexdigest()


def _load_confirmations(project: Project) -> list[Confirmation]:
    path = _confirmations_path(project)
    if not path.exists():
        return []
    return [Confirmation.model_validate(c) for c in json.loads(path.read_text("utf-8"))]


def prepare_confirmation(project: Project, item_id: str, org: str, note: str) -> Confirmation:
    """Only for items the tool can't check itself in the latest report."""
    plan = signed_plan(project)
    item = next((i for i in plan.items if i.id == item_id), None)
    if item is None:
        raise LookupError(f"plan v{plan.version} has no item {item_id}")
    if not note.strip():
        raise ValueError('say what you checked: --note "..."')
    last = latest_report(project, org)
    check = next((i for i in last.items if i.item_id == item_id), None) if last else None
    if check is None or last.plan_version != plan.version:
        raise ValueError(f"run copilot verify {project.slug} first")
    if check.status not in ("needs_manual_confirmation", "confirmed_by_hand"):
        raise ValueError(f"{item_id} is '{LABEL[check.status]}'. Only items that can't be checked "
                         "automatically can be confirmed by hand")  # fmt: skip
    if plan.delivery.get(item_id) == "decision":
        raise ValueError(f"{item_id} still waits on a client decision")
    return Confirmation(item_id=item_id, item_sha256=_item_sha(item), org=org,
                        confirmed_by=getpass.getuser(), confirmed_at=datetime.now(UTC), note=note)  # fmt: skip


def confirm(project: Project, prepared: Confirmation, key: UnlockedKey) -> Confirmation:
    signed = prepared.model_copy(update={"signature": key.sign(prepared.payload(project.slug))})
    rows = [c for c in _load_confirmations(project) if (c.item_id, c.org) != (signed.item_id, signed.org)]  # fmt: skip
    _dir(project).mkdir(exist_ok=True)
    _confirmations_path(project).write_text(
        json.dumps([c.model_dump(mode="json") for c in [*rows, signed]], indent=2), "utf-8"
    )
    return signed


def apply_confirmations(
    project: Project, plan: Plan, org: str, checks: list[ItemCheck]
) -> list[str]:
    public, notes = keys.public_key(), []
    items = {i.id: i for i in plan.items}
    by_id = {c.item_id: c for c in checks}
    for c in _load_confirmations(project):
        check = by_id.get(c.item_id)
        if c.org != org or check is None or check.status != "needs_manual_confirmation":
            continue
        if plan.delivery.get(c.item_id) == "decision":
            continue
        if not (
            public and c.signature and keys.verify(public, c.payload(project.slug), c.signature)
        ):
            notes.append(f"the confirmation of {c.item_id} has no valid signature from your key, so it does not count")  # fmt: skip
        elif c.item_sha256 != _item_sha(items[c.item_id]):
            notes.append(
                f"{c.item_id} changed in the plan after it was confirmed. Confirm it again"
            )
        else:
            check.status = "confirmed_by_hand"
            check.evidence.append(f"confirmed by {c.confirmed_by} on {c.confirmed_at:%Y-%m-%d}: {c.note}")  # fmt: skip
    return notes


def last_confirmation(project: Project, org: str, items: set[str]) -> datetime | None:
    rows = [c for c in _load_confirmations(project) if c.org == org and c.item_id in items]
    return max((c.confirmed_at for c in rows), default=None)


# ---------------------------------------------------------------- verify


def _function_files(project: Project, plan: Plan, live: bool) -> tuple[dict[str, str], dict[str, dict]]:  # fmt: skip
    """The saved code, with the ids of the live accounts if it is compared with them, and its tests."""
    saved, tests = {}, {}
    for item in plan.items:
        if item.kind not in ("function", "app_function"):
            continue
        try:
            saved[item.name] = handoff.load_function_code(project, item.name)
        except LookupError:
            continue
        path = handoff.handoff_dir(project) / f"{item.name}.testrun.json"
        if path.exists():
            run = TestRun.model_validate_json(path.read_text("utf-8"))
            same = run.all_passed and run.code_sha == code_sha(saved[item.name])
            tests[item.name] = {"org": run.org, "passed": run.passed, "at": run.at.isoformat(), "passed_this_code": same}  # fmt: skip
    if live:
        saved = {name: golive.for_live(project, code) for name, code in saved.items()}
    return saved, tests


def _from_changesets(project: Project, org: OrgProfile | NoCrm, checks: list[ItemCheck]) -> None:
    """Which operation created it, and whether it was rolled back since."""
    by_id = {c.item_id: c for c in checks}
    here = {org.slug} if org.environment == "production" else {org.slug, NO_CRM}
    for cs in list_changesets(project):
        if cs.org not in here:
            continue
        for op in cs.operations:
            if op.item_id in by_id and op.status in ("applied", "rolled_back"):
                made = f", id {op.created_id}" if op.created_id else ""
                by_id[op.item_id].evidence.append(f"{op.status.replace('_', ' ')} in {cs.id}: {op.summary}{made}")  # fmt: skip


def verify(project: Project, org: OrgProfile | NoCrm, reader, http=None) -> tuple[VerifyReport, bool | None]:  # fmt: skip
    """(report, whether this state is the new baseline for `drift`, None without a CRM org)."""
    plan = signed_plan(project)
    if isinstance(org, NoCrm):
        state, codes = OrgState(org=org.slug, environment=org.environment), {}
    else:
        state, codes, _ = read_state(org, reader, planned_modules(plan) | _impact_modules(project))
    live = org.environment == "production"
    saved, tests = _function_files(project, plan, live)
    apps = None
    if project.info.apps and any(isinstance(i, APP_ITEMS) for i in plan.items):
        from copilot.apps import service as linked

        apps = linked.load(project, http).setups
    checks = check_items(plan, state, codes, saved, tests, apps, _exports(project),
                         (lambda code: golive.swaps(project, code)) if live else None)  # fmt: skip
    _from_browser(project, plan, checks)
    notes = apply_confirmations(project, plan, org.slug, checks)
    _from_changesets(project, org, checks)
    newest = store.versions(project)[-1]
    if newest != plan.version:
        notes.append(f"plan v{newest} exists but is not approved. This compares with the approved v{plan.version}")  # fmt: skip
    units = {u.id: u for u in load_units(project.requirements_dir)}
    if new := sorted(units.keys() - {c.unit_id for c in plan.coverage}):
        notes.append(f"not in the approved plan yet: {', '.join(new)}")
    report = VerifyReport(
        project=project.slug, plan_version=plan.version, org=org.slug, environment=org.environment,
        checked_at=state.taken_at, complete=all(s.status == "checked" for s in state.sources),
        requirements=_requirements(plan, units, checks), items=checks, notes=notes, sources=state.sources,
        apps=_compared(plan, apps or [], live),
    )  # fmt: skip
    _save(project, report)
    if isinstance(org, NoCrm):
        return report, None
    baseline = not any(s.status == "failed" for s in state.sources)
    if baseline or not state_path(project, org.slug).exists():
        links = {}
        for c in checks:
            for obj in c.objects:
                links.setdefault(obj, []).append(c.item_id)
        sources = {i.id: list(i.sources) for i in plan.items}
        data = {"state": state.model_dump(mode="json"), "links": links, "sources": sources,
                "plan_version": plan.version}  # fmt: skip
        state_path(project, org.slug).write_text(json.dumps(data, indent=1), "utf-8")
        baseline = True
    return report, baseline


def _compared(plan: Plan, setups: list, live: bool) -> list[str]:
    """The account that was read for each app in the plan."""
    out = {}
    for s in setups:
        if s.connection.live or not live:
            out.setdefault(s.connection.app, s.connection.label())
    return [out[a] for a in sorted({getattr(i, "app", None) for i in plan.items} & out.keys())]


def _exports(project: Project) -> list[Export]:
    """The exported Creator apps in the project, the newest first."""
    from copilot.apps.creator_app import parse
    from copilot.apps.setup import ds_files

    out = []
    for path in sorted(ds_files(project), key=lambda p: p.stat().st_mtime, reverse=True):
        date = datetime.fromtimestamp(path.stat().st_mtime, UTC).strftime("%Y-%m-%d")
        out.append(Export(path.name, date, parse(path.read_text("utf-8-sig", errors="replace"))))
    return out


def _from_browser(project: Project, plan: Plan, checks: list[ItemCheck]) -> None:
    """What the agent said it did. It never changes a status."""
    from copilot.browser.session import log

    by_id = {c.item_id: c for c in checks}
    for x in log(project):
        if x["item_id"] in by_id and x["plan_version"] == plan.version:
            code = ", the code read back unchanged" if x.get("code_matched") else ""
            by_id[x["item_id"]].evidence.append(f"agent's report of {x['at'][:10]} from the browser: {x['status']}{code}: {x['seen']}")  # fmt: skip


def _impact_modules(project: Project) -> set[str]:
    from copilot.impact.service import latest_reports

    return {r.target.module for r in latest_reports(project) if r.target.module and not r.target.creator_app}  # fmt: skip


def _requirements(plan: Plan, units: dict, checks: list[ItemCheck]) -> list[Requirement]:
    by_id = {c.item_id: c for c in checks}
    tickets = {t.id for t in plan.tickets}
    out = []
    for c in plan.coverage:
        text = units[c.unit_id].text if c.unit_id in units else "(no longer in the requirements)"
        refs = [r for r in c.refs if r in by_id]
        statuses = [by_id[r].status for r in refs]
        note = c.note
        if c.status in ("out_of_scope", "needs_clarification"):
            status = "out_of_scope" if c.status == "out_of_scope" else "open_question"
        else:
            if any(r in tickets for r in c.refs):  # custom work is never checked by this tool
                statuses.append("needs_manual_confirmation")
                note = "includes a developer ticket"
            status = combine(statuses)
        out.append(Requirement(unit_id=c.unit_id, text=text, status=status, items=refs, note=note))
    return out


# ---------------------------------------------------------------- files


def state_path(project: Project, org: str) -> Path:
    return _dir(project) / f"state.{org}.json"


def load_baseline(project: Project, org: str) -> tuple[OrgState, dict]:
    path = state_path(project, org)
    if not path.exists():
        raise LookupError(f"nothing to compare with yet. Run: copilot verify {project.slug}")
    data = json.loads(path.read_text("utf-8"))
    return OrgState.model_validate(data["state"]), data


def _reports(project: Project) -> list[VerifyReport]:
    paths = {int(m.group(1)): p for p in _dir(project).glob("verify.v*.json")
             if (m := re.fullmatch(r"verify\.v(\d+)\.json", p.name))}  # fmt: skip
    return [VerifyReport.model_validate_json(paths[n].read_text("utf-8")) for n in sorted(paths)]


def latest_report(project: Project, org: str) -> VerifyReport | None:
    return next((r for r in reversed(_reports(project)) if r.org == org), None)


def _save(project: Project, report: VerifyReport) -> None:
    from copilot.verify.render import render_verify_md

    _dir(project).mkdir(exist_ok=True)
    old = _reports(project)
    report.version = old[-1].version + 1 if old else 1
    path = _dir(project) / f"verify.v{report.version}.json"
    path.write_text(report.model_dump_json(indent=2), "utf-8")
    path.with_suffix(".md").write_text(render_verify_md(report), "utf-8")
