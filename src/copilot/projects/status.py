"""Where a project stands and what comes next (`copilot status`).

Only the project's own files are read. Zoho isn't called and nothing is changed, so this can't know
what is in the org right now: it uses the last `copilot verify`, and says when that is older than the
last change made from here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from copilot.apps import drafts, golive, profiles
from copilot.apps.connection import AppRegistry
from copilot.changes.apply import list_changesets
from copilot.deluge import handoff
from copilot.deluge.testloop import TestRun
from copilot.orgs.registry import NO_CRM, OrgProfile, OrgRegistry, shown
from copilot.planner import store
from copilot.planner.click_list import SANDBOX
from copilot.planner.schema import Plan
from copilot.projects.requirements import (
    FileUnits,
    load_units,
    read_files,
    requirements_hash,
)
from copilot.projects.workspace import Project
from copilot.verify import service as delivery
from copilot.verify.check import ItemCheck

_IN_FILE = ("app_module", "app_function", "app_workflow")  # what the file of a new app makes
State = Literal["problem", "write_code", "apply", "push", "test", "by_hand", "answer", "done"]
STATE_LABEL: dict[str, str] = {
    "problem": "not as approved",
    "write_code": "code to write",
    "apply": "to apply",
    "push": "code to push",
    "test": "code to test",
    "by_hand": "by hand",
    "answer": "waits for the client",
    "done": "done",
}


class Unread(BaseModel):
    file: str
    why: str
    in_plan: bool  # the newest plan asks about it, or leaves it out with a reason


class OpenQuestion(BaseModel):
    id: str
    question: str
    blocks: list[str] = Field(default_factory=list)


class ItemState(BaseModel):
    item_id: str
    title: str
    kind: str
    app: str
    state: State
    detail: str = ""
    function: str | None = None  # a function's name, or the function a rule runs
    to_confirm: bool = False  # the last check could not see it: a person has to sign for it
    new_app: str | None = None  # the Creator app that comes as a file, if this is a part of it


class Checked(BaseModel):
    version: int
    at: datetime
    outdated: bool  # something was built, confirmed or approved since
    problems: list[str] = Field(default_factory=list)


class Step(BaseModel):
    who: Literal["you", "agent", "client"]
    what: str
    command: str | None = None
    items: list[str] = Field(default_factory=list)


class Account(BaseModel):
    """Another Zoho app that is linked to the project."""

    app: str
    label: str
    live: bool


class ProjectStatus(BaseModel):
    project: str
    org: str | None
    environment: str | None
    live_org: str | None
    accounts: list[Account]
    files: int
    requirements: int
    unread: list[Unread]
    new_requirements: list[str] = Field(default_factory=list)  # not in the newest plan yet
    gone_requirements: list[str] = Field(default_factory=list)
    plan: int | None = None
    approved: int | None = None
    not_approved: str = ""
    questions: list[OpenQuestion] = Field(default_factory=list)
    items_of: int | None = None  # the plan version `items` belongs to
    items: list[ItemState] = Field(default_factory=list)
    checked: Checked | None = None
    live_checked: Checked | None = None
    next: list[Step] = Field(default_factory=list)


def status(project: Project) -> ProjectStatus:
    files = read_files(project.requirements_dir)
    org = _org(project.info.org)
    versions = store.versions(project)
    newest = store.load_plan(project) if versions else None
    s = ProjectStatus(
        project=project.slug, org=project.info.org, environment=org and org.environment,
        live_org=project.info.production_org, accounts=_accounts(project), files=len(files),
        requirements=sum(not u.unread for f in files for u in f.units), unread=_unread(files, newest),
    )  # fmt: skip
    if newest:
        ids = [u.id for f in files for u in f.units]
        known = {c.unit_id for c in newest.coverage}
        s.new_requirements = [i for i in ids if i not in known]
        s.gone_requirements = sorted(known - set(ids))
        s.plan = newest.version
        s.questions = [OpenQuestion(id=q.id, question=q.question, blocks=q.blocks) for q in newest.questions]  # fmt: skip
        try:
            s.approved = store.require_approved_plan(project).plan.version
        except store.NotApprovedError as exc:
            s.not_approved = str(exc)
        signed = store.last_signed_version(project)
        plan = store.load_plan(project, signed) if signed else newest
        s.items_of = plan.version
        s.items, s.checked = _items(project, plan)
        s.live_checked = _live(project, plan)
    s.next = _next(project, s, newest)
    return s


def _accounts(project: Project) -> list[Account]:
    out, registry = [], AppRegistry()
    for slug in project.info.apps:
        try:
            c = registry.get(slug)
        except LookupError:
            continue  # removed from this machine
        out.append(Account(app=c.app, label=c.label(), live=c.live))
    return sorted(out, key=lambda a: a.live)  # where things are built comes first


def _org(slug: str | None) -> OrgProfile | None:
    try:
        return OrgRegistry().get(slug) if slug else None
    except LookupError:
        return None  # removed from this machine


def _unread(files: list[FileUnits], plan: Plan | None) -> list[Unread]:
    known = {c.unit_id for c in plan.coverage} if plan else set()
    return [
        Unread(file=f.path, why=u.text.strip("[]"), in_plan=u.id in known)
        for f in files
        for u in f.units
        if u.unread
    ]


# ---------------------------------------------------------------- what was built


class _Event(BaseModel):
    """The last thing done from here for one item."""

    state: State
    detail: str
    at: datetime
    plan_version: int | None = None


def _day(at: datetime) -> str:
    return f"{at.astimezone():%Y-%m-%d}"


def _applied(project: Project) -> dict[str, _Event]:
    out: dict[str, _Event] = {}
    for cs in list_changesets(project):
        if cs.org not in (project.info.org, NO_CRM) or cs.status == "preview":
            continue
        at, ops = cs.changed_at or cs.created_at, {}
        for op in cs.operations:
            ops.setdefault(op.item_id, []).append(op)
        for item_id, mine in ops.items():
            got = {o.status for o in mine}
            if stopped := next((o for o in mine if o.status == "applied" and o.error), None):
                event = ("problem", stopped.error)  # it is there, but not as planned
            elif got == {"applied"}:
                event = ("done", f"applied on {_day(at)}")
            elif got & {"rolled_back", "manual"}:
                left = next((f". {o.error}" for o in mine if o.status == "manual"), "")
                event = ("apply", f"rolled back on {_day(at)}{left}")
            elif failed := next((o for o in mine if o.status == "failed"), None):
                event = ("apply", f"failed on {_day(at)}: {failed.error}")
            else:
                event = ("apply", "not reached, because an earlier step failed")
            out[item_id] = _Event(state=event[0], detail=event[1], at=at, plan_version=cs.plan_version)  # fmt: skip
        for skipped in cs.skipped:
            if skipped.item_id not in ops and skipped.item_id not in out:
                out[skipped.item_id] = _Event(state="done", detail=skipped.reason, at=at)
    return out


def _function(project: Project, item, applied: _Event | None) -> _Event | None:
    """A function: from no code at all to tested. None: nothing happened yet, its code is ready."""
    never = datetime.min.replace(tzinfo=UTC)
    try:
        code = handoff.load_function_code(project, item.name)
    except LookupError:
        return _Event(state="write_code", detail="", at=never)
    if item.kind == "app_function":
        return applied if item.app == "books" else None
    push = handoff.last_push(project, item.name)
    if push is None or push.get("org") != project.info.org:
        return _Event(state="push", detail="", at=never)
    at, sha = datetime.fromisoformat(push["at"]), handoff.code_sha(code)
    if not push.get("pushed"):
        if push.get("fallback"):
            return _Event(state="by_hand", detail="Zoho takes no code through the API here: paste it", at=at)  # fmt: skip
        why = f"{push.get('code') or ''} {push.get('message') or ''}".strip()
        return _Event(state="push", detail=f"the last push failed: {why}", at=at)
    if push.get("code_sha", sha) != sha:
        return _Event(state="push", detail=f"the code changed since the push on {_day(at)}", at=at)
    folder = handoff.handoff_dir(project)
    if not handoff.has_tests(project, item.name):
        return _Event(state="done", detail=f"pushed on {_day(at)}, no test cases", at=at)
    path = folder / f"{item.name}.testrun.json"
    run = TestRun.model_validate_json(path.read_text("utf-8")) if path.exists() else None
    if run is None or run.code_sha != sha or run.org != project.info.org:
        return _Event(state="test", detail=f"pushed on {_day(at)}", at=at)
    if run.all_passed:
        return _Event(state="done", detail=f"pushed, {run.passed} test(s) passed", at=max(at, run.at))  # fmt: skip
    why = run.setup_problem or f"{run.failed} failed, {run.passed} passed"
    return _Event(state="test", detail=why, at=max(at, run.at))


def _switched_off(rule, event: _Event) -> _Event:
    """Rules in Books are made switched off, and its API can't be told their conditions."""
    rest = "add its conditions, then " if rule.conditions or rule.on_fields else ""
    todo = f"{event.detail}. Made switched off: {rest}Mark as Active in Settings > Workflow Rules"
    return event.model_copy(update={"state": "by_hand", "detail": todo})


def _in_browser(project: Project, plan: Plan) -> dict[str, _Event]:
    from copilot.browser.session import log

    out = {}
    for x in log(project):
        if x["plan_version"] == plan.version:
            at = datetime.fromisoformat(x["at"])
            said = "built in the browser" if x["status"] == "done" else "blocked in the browser"
            out[x["item_id"]] = _Event(state="by_hand", detail=f"{said} on {_day(at)}: {x['seen']}", at=at)  # fmt: skip
    return out


def _changed(project: Project, item, event: _Event) -> bool:
    """Is what was applied something else than what this version of the plan says?"""
    try:
        old = store.load_plan(project, event.plan_version)
    except LookupError:
        return False
    before = next((i for i in old.items if i.id == item.id), None)
    return before is not None and _built(before) != _built(item)


def _built(item) -> dict:
    return item.model_dump(mode="json", exclude=set(store.ONLY_WORDS))


def _items(project: Project, plan: Plan) -> tuple[list[ItemState], Checked | None]:
    applied, browser = _applied(project), _in_browser(project, plan)
    waiting = {i: q.id for q in plan.questions for i in q.blocks}
    confirmed, confirmed_at = _confirmed(project, plan)
    target = project.target()
    report = delivery.latest_report(project, target) if target else None
    if report and report.plan_version != plan.version:
        report = None
    seen = {c.item_id: c for c in report.items} if report else {}
    out, last = [], confirmed_at
    for i in plan.items:
        row = ItemState(item_id=i.id, title=i.title, kind=i.kind, app=_app_of(i), state="by_hand", function=_runs(i))  # fmt: skip
        if i.kind in _IN_FILE and i.app == "creator":
            row.new_app = next((x for x in plan.new_apps if x == i.where.partition("/")[0]), None)
        out.append(row)
        event = browser.get(i.id)
        if plan.delivery.get(i.id) == "api" or i.kind == "app_function":
            row.state = "by_hand" if plan.delivery.get(i.id) != "api" else "apply"
            event = applied.get(i.id) or event
            if i.kind in ("function", "app_function"):
                event = _function(project, i, applied.get(i.id)) or browser.get(i.id)
            if (event and event.state == "done" and event.plan_version not in (None, plan.version)
                    and i.kind != "picklist_change" and _changed(project, i, event)):  # fmt: skip
                was = f"applied as in plan v{event.plan_version}, and changed in the plan since. Apply leaves what exists as it is"
                event = event.model_copy(update={"state": "by_hand", "detail": was})
            elif i.kind == "app_workflow" and event and event.state == "done":
                event = _switched_off(i, event)
        if event:
            row.state, row.detail = event.state, event.detail
            last = max(last, event.at) if last else event.at
        if plan.delivery.get(i.id) == "decision":
            row.state, row.detail = "answer", waiting.get(i.id, "")
        elif i.id in confirmed:
            row.state, row.detail = "done", confirmed[i.id]
        elif (c := seen.get(i.id)) and not (event and event.at > report.checked_at):
            _from_report(row, c, report.checked_at)
    if report is None:
        return out, None
    checked = Checked(
        version=report.version, at=report.checked_at, outdated=bool(last and last > report.checked_at),
        problems=[r.item_id for r in out if r.state == "problem"],
    )  # fmt: skip
    return out, checked


def _app_of(item) -> str:
    """Where it is built. What reads from another app runs where the records arrive."""
    other = item.target_app if item.kind == "pull" else getattr(item, "source_app", None)
    return getattr(item, "app", None) or other or "crm"


def _runs(item) -> str | None:
    if item.kind in ("function", "app_function"):
        return item.name
    if item.kind == "app_workflow":
        return item.runs
    return next((a.function for a in getattr(item, "actions", []) if a.function), None)


def _from_report(row: ItemState, c: ItemCheck, at: datetime) -> None:
    """What `verify` read from the org counts more than what was sent there."""
    if row.state == "problem":  # from the run before this check, which looked again
        row.state, row.detail = "done", f"in the org as planned on {_day(at)}"
    if c.status in ("verified_in_org", "test_passed"):
        if row.state in ("apply", "push", "by_hand"):
            row.state, row.detail = "done", f"in the org as planned on {_day(at)}"
    elif c.status == "missing":
        if row.state in ("done", "test"):
            row.state, row.detail = "problem", "; ".join(c.differences) or "it is missing"
        elif row.state == "by_hand":
            row.detail = row.detail or "not there yet"
    elif c.status == "different":
        if row.state in ("done", "test", "by_hand"):
            row.state, row.detail = "problem", "; ".join(c.differences) or "it is different"
    elif row.state in ("done", "by_hand"):
        row.to_confirm = True
        row.detail = row.detail if row.state == "by_hand" else "; ".join(c.evidence)
        row.state = "by_hand"


def _confirmed(project: Project, plan: Plan) -> tuple[dict[str, str], datetime | None]:
    """Items a person signed for, and when they last did."""
    if not (org := project.target()):
        return {}, None
    checks = [ItemCheck(item_id=i.id, title=i.title, kind=i.kind, status="needs_manual_confirmation") for i in plan.items]  # fmt: skip
    delivery.apply_confirmations(project, plan, org, checks)
    done = {c.item_id: c.evidence[-1] for c in checks if c.status == "confirmed_by_hand"}
    return done, delivery.last_confirmation(project, org, set(done))


def _live(project: Project, plan: Plan) -> Checked | None:
    slug = project.target(live=True)
    report = delivery.latest_report(project, slug) if slug else None
    if report is None or report.plan_version != plan.version:
        return None
    problems = [i.item_id for i in report.items if i.status in ("missing", "different")]
    return Checked(version=report.version, at=report.checked_at, outdated=False, problems=problems)


# ---------------------------------------------------------------- what comes next


def _next(project: Project, s: ProjectStatus, newest: Plan | None) -> list[Step]:
    if not s.files:
        return [Step(who="you", what=f"Put everything the client sent into {project.requirements_dir}",
                     command=f"copilot project ingest {s.project}")]  # fmt: skip
    steps = _before_approval(project, s, newest)
    current = s.approved is not None and s.approved == s.plan
    if s.approved is not None:
        steps += _build(s, project.target())
    finished = current and not steps and not any(i.state == "answer" for i in s.items)
    if s.questions and not any(x.who == "client" for x in steps):
        rows = [f"{q.id} {q.question}" + (f" ({_list(q.blocks)} depends on it)" if q.blocks else "") for q in s.questions]  # fmt: skip
        steps.append(Step(who="client", what=f"Still to be answered by the client: {'; '.join(rows)}"))  # fmt: skip
    return steps + (_deliver(project, s) if finished else [])


def _before_approval(project: Project, s: ProjectStatus, newest: Plan | None) -> list[Step]:
    slug, steps = s.project, []
    if files := list(dict.fromkeys(u.file for u in s.unread if not u.in_plan)):
        steps.append(Step(who="you", what=f"Nobody has read {_list(files)}. Type the content into {_list([f'{f}.txt' for f in files])}, "
                          "or let the plan ask the client about it"))  # fmt: skip
    if newest is None:
        return [*steps, Step(who="agent", what=f"Write the plan: use the plan_project prompt for {slug}")]  # fmt: skip
    if newest.requirements_sha256 != requirements_hash(load_units(project.requirements_dir)):
        what = [f"new: {_list(s.new_requirements)}"] if s.new_requirements else []
        what += [f"gone: {_list(s.gone_requirements)}"] if s.gone_requirements else []
        return [*steps, Step(who="agent", what=f"The client's files changed since plan v{newest.version} "
                             f"({'; '.join(what) or 'some sentences are worded differently'}). Update the plan: use the "
                             f"plan_project prompt for {slug}")]  # fmt: skip
    if s.approved == newest.version:
        return steps
    try:
        store.prepare_approval(project, newest.version)
    except store.PlanRejectedError as exc:
        why = "; ".join(
            f"{i.ref or ''} {i.message}".strip() for i in exc.issues if i.level == "error"
        )
        return [*steps, Step(who="agent", what=f"Plan v{newest.version} can't be approved like this, make a new version: {why}")]  # fmt: skip
    except store.NotApprovedError as exc:
        return [*steps, Step(who="you", what=str(exc))]
    signed = store.last_signed_version(project)
    if signed and signed != newest.version:
        steps.append(Step(who="you", what=f"See what changes from plan v{signed} to v{newest.version}", command=f"copilot plan diff {slug}"))  # fmt: skip
    elif s.questions:
        steps.append(Step(who="client", what=f"Send the client the sign-off document, with {_count(len(s.questions), 'open question')}",
                          command=f"copilot plan export {slug} signoff"))  # fmt: skip
    return [*steps, Step(who="you", what=f"Read {project.plans_dir / f'plan.v{newest.version}.md'} and approve it",
                         command=f"copilot plan approve {slug} --version {newest.version}")]  # fmt: skip


def _build(s: ProjectStatus, target: str | None) -> list[Step]:
    """What is left between the approval and a clean check, in an order that works."""
    slug, steps = s.project, []

    def rows(*states: str) -> list[ItemState]:
        return [i for i in s.items if i.state in states]

    def step(who, what: str, items: list[ItemState], command: str | None = None) -> None:
        steps.append(Step(who=who, what=what, items=[i.item_id for i in items], command=command))

    for i in rows("problem"):
        step("you", f"{_named([i])} is not in the org as approved: {i.detail}. Correct it in Zoho, or change the plan", [i])  # fmt: skip
    if todo := rows("write_code"):
        step("agent", f"Write the code of {_named(todo)}: use the write_deluge prompt for {slug}", todo)  # fmt: skip
    hand = rows("by_hand")
    connections = [i for i in hand if i.kind == "connection"]
    if connections:  # code that uses one can't be saved or tried before it is there
        step("you", f"Create in Zoho: {_named(connections)}. The scopes are in handoff/connections.md", connections)  # fmt: skip

    building = rows("apply", "push", "test")
    connected = {a.app for a in s.accounts if not a.live}
    unlinked = [i for i in building if (i.app not in connected if i.app != "crm" else not s.org)]
    if crm := [i for i in unlinked if i.app == "crm"]:
        step("you", "Link the sandbox or developer org to build in", crm, f"copilot project link {slug} --org <org>")  # fmt: skip
    for app in dict.fromkeys(i.app for i in unlinked if i.app != "crm"):
        step("you", f"Connect a {profiles.title(app)} test organization to build in, and link it to the project. "
             f"Without one, build it by hand: copilot plan export {slug} live has every step",
             [i for i in unlinked if i.app == app], f"copilot connect-app {app} --test --allow-writes --name <name>")  # fmt: skip
    if building and not unlinked:
        attached = {i.function for i in rows("apply") if i.kind == "workflow"}
        pushes = sorted(rows("push"), key=lambda i: i.function not in attached)
        early = [i for i in pushes if i.function in attached]  # a rule can only run what exists
        for i in early:
            step("you", f"Push {_named([i])}", [i], f"copilot deluge push {slug} {i.function}")
        if todo := rows("apply"):
            step("you", f"Apply {_named(todo)} to {shown(target)}. You see every change before it is made", todo, f"copilot apply {slug}")  # fmt: skip
        for i in pushes[len(early) :]:
            step("you", f"Push {_named([i])}", [i], f"copilot deluge push {slug} {i.function}")
        for i in rows("test"):
            step("you", f"Test {_named([i])}", [i], f"copilot deluge test {slug} {i.function}")

    links = [i for i in hand if i.kind in drafts.KINDS]
    there = {i.new_app for i in s.items if i.kind == "app_module" and i.state in ("done", "problem")}  # fmt: skip
    files = {i.item_id: i.new_app for i in hand if i.new_app and i.new_app not in there}
    for link in dict.fromkeys(files.values()):
        step("you", f"Import the new Creator app '{link}' from its file, which makes {_named([i for i in hand if files.get(i.item_id) == link])}. The list says how",
             [i for i in hand if files.get(i.item_id) == link], f"copilot plan export {slug} steps")  # fmt: skip
    for app in dict.fromkeys(i.app for i in hand):
        mine = [i for i in hand if i.app == app and i not in links and i not in connections and i.item_id not in files]  # fmt: skip
        if mine:
            step("you", f"Do by hand in {profiles.title(app)}: {_named(mine)}. The list says where to click",
                 mine, f"copilot plan export {slug} steps")  # fmt: skip
    if links:
        step("you", f"Try with one test record each: {_named(links)}", links)
    if target is None or (unlinked and not s.org):
        return steps
    if s.checked is None or s.checked.outdated:
        again = ", because something changed since the last check" if s.checked else ""
        what = "the org" if s.org else shown(target)
        step("you", f"Compare {what} with the approved plan{again}", [], f"copilot verify {slug}")
    elif todo := [i for i in hand if i.to_confirm]:
        step("you", f"What the tool can't check, you sign for when it is done and tried: {_named(todo)}", todo,
             f'copilot verify {slug} --confirm {todo[0].item_id} --note "what you checked"')  # fmt: skip
    return steps


def _deliver(project: Project, s: ProjectStatus) -> list[Step]:
    slug, steps = s.project, []
    if s.live_checked and not s.live_checked.problems:
        again = "drift" if s.live_org else "verify"
        return [Step(who="you", what="It is live and checked. Later you can see what somebody changed there",
                     command=f"copilot {again} {slug} --live")]  # fmt: skip
    if s.live_checked:
        bad = [i for i in s.items if i.item_id in s.live_checked.problems]
        steps.append(Step(who="you", what=f"The live org is not as approved: {_named(bad)}", items=s.live_checked.problems))  # fmt: skip
    elif not any(project.exports_dir.glob(f"uat-v{s.approved}*.md")):  # in any language
        steps.append(Step(who="client", what="It is built and checked. Let the client try it, with the test script",
                          command=f"copilot plan export {slug} uat"))  # fmt: skip
    # apps where it was built in a test account: the live one still has nothing of it
    built_in = {i.app for i in s.items} - {"crm"}
    moves = [a for a in sorted(built_in) if profiles.get(a).build.has_development or any(x.app == a and not x.live for x in s.accounts)]  # fmt: skip
    live = f"copilot plan export {slug} live"
    if s.live_checked:
        pass
    elif s.environment == "sandbox":
        steps.append(Step(who="you", what=f"When the client agrees, deploy it. {SANDBOX}"))
        names = golive.functions(project, store.load_plan(project, s.approved))
        if mine := [i for i in s.items if i.kind == "function" and i.function in names]:
            steps.append(Step(who="you", what=f"Then replace the code of {_list([i.function for i in mine])} in the live org: "
                              "a deploy takes it along as it is, with the id of your test organization", items=[i.item_id for i in mine],
                              command=live))  # fmt: skip
        if moves:
            steps.append(Step(who="you", what=f"The sandbox does not take {_titles(moves)} along. Do that part step by step", command=live))  # fmt: skip
    elif s.org:
        steps.append(Step(who="you", what="When the client agrees, do the same in the live org, step by step. "
                          f"A {s.environment} org can't be deployed", command=live))  # fmt: skip
    elif moves:
        steps.append(Step(who="you", what=f"When the client agrees, do the same in the live {_titles(moves)}, step by step", command=live))  # fmt: skip
    if s.org and not s.live_org:
        steps.append(Step(who="you", what="To check the live org afterwards, connect it (read-only) and link it",
                          command=f"copilot project link {slug} --production-org <org>"))  # fmt: skip
    missing = [a for a in moves if not any(x.app == a and x.live for x in s.accounts)]
    for app in missing:
        steps.append(Step(who="you", what=f"To check the live {profiles.title(app)} afterwards, connect it (read-only) and link it",
                          command=f"copilot connect-app {app} --name <name>"))  # fmt: skip
    if s.live_org or (not s.org and any(a.live for a in s.accounts)):
        steps.append(Step(who="you", what=f"Compare the live {'org' if s.live_org else 'accounts'} with the plan",
                          command=f"copilot verify {slug} --live"))  # fmt: skip
    return steps


# ---------------------------------------------------------------- how it is shown


def _list(names: list[str], most: int = 8) -> str:
    more = f" and {len(names) - most} more" if len(names) > most else ""
    return ", ".join(names[:most]) + more


def _titles(apps: list[str]) -> str:
    return " and ".join(profiles.title(a) for a in apps)


def _count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _named(items: list[ItemState]) -> str:
    return _list([f"{i.item_id} {i.title}" for i in items])


WHO = {"agent": "Ask the AI agent: ", "client": "", "you": ""}


def render_status(s: ProjectStatus) -> str:
    out = [s.project, ""]

    def line(label: str, text: str) -> None:
        out.append(f"{label:15}{text}")

    line("Client files", f"{_count(s.files, 'file')}, {_count(s.requirements, 'sentence')}")
    for u in s.unread:
        out.append(f"  {u.why[0].lower()}{u.why[1:]}" + (" (the plan deals with it)" if u.in_plan else ""))  # fmt: skip
    if s.plan is None:
        line("Plan", "none yet")
    elif s.approved == s.plan:
        line("Plan", f"v{s.plan}, approved")
    elif s.approved:
        line("Plan", f"v{s.plan}, not approved. v{s.approved} is approved and still counts")
    elif s.new_requirements or s.gone_requirements:
        line("Plan", f"v{s.plan}, from before the client's files changed")
    else:
        line("Plan", f"v{s.plan}, not approved")
    line("CRM org", f"{s.org or 'none linked'}" + (f" ({s.environment})" if s.environment else "")
         + (f", live: {s.live_org}" if s.live_org else ""))  # fmt: skip
    if s.accounts:
        line("Other apps", ", ".join(a.label for a in s.accounts))
    if s.questions:
        line("Open questions", str(len(s.questions)))
        out += [f"  {q.id} {q.question}" for q in s.questions]
    if s.items:
        line("Items", f"{sum(i.state == 'done' for i in s.items)} of {len(s.items)} done (plan v{s.items_of})")  # fmt: skip
        for state, label in STATE_LABEL.items():
            for i in s.items:
                if i.state == state:
                    out.append(f"  {label:22}{i.item_id} {i.title}" + (f" ({i.detail})" if i.detail else ""))  # fmt: skip
    for label, c in (("Checked", s.checked), ("Live org", s.live_checked)):
        if c:
            line(label, f"{_day(c.at)}, report v{c.version}" + (", older than the last change" if c.outdated else "")
                 + (f", not as approved: {_list(c.problems)}" if c.problems else ""))  # fmt: skip
    out += ["", "Next"]
    for n, x in enumerate(s.next, 1):
        out.append(f"{n}. {WHO[x.who]}{x.what}")
        if x.command:
            out.append(f"     {x.command}")
    return "\n".join(out)
