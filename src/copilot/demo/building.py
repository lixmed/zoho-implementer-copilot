"""Two steps of the demo that build inside other Zoho apps. Their plans are in app_plans.py."""

from __future__ import annotations

from collections import Counter

import httpx

from copilot.apps import drafts
from copilot.apps import service as linked
from copilot.apps.connection import SCOPES, WRITE_SCOPES, AppConnection, AppRegistry
from copilot.apps.setup import ds_dir
from copilot.apps.write import save_write_token
from copilot.auth import secrets
from copilot.changes import apply as ap
from copilot.deluge import handoff
from copilot.demo.app_plans import CONTRACTS, CONTRACTS_BRIEF, LEAVE_BRIEF, LEAVE_DESK
from copilot.demo.fakeapps import FakeSuite
from copilot.demo.fakezoho import ACCOUNTS
from copilot.demo.negotiation import live_org
from copilot.planner import service, store
from copilot.planner.export import export
from copilot.planner.validate import OrgMetadata
from copilot.projects.workspace import Project, create_project, link_orgs, open_project
from copilot.verify import service as delivery

API = "https://www.zohoapis.com"


def _suite() -> tuple[FakeSuite, httpx.Client]:
    suite = FakeSuite(live_org(API))
    return suite, httpx.Client(transport=suite.transport())


def _connect(p: Project, slug: str, app: str, account: str, key=None, **more) -> Project:
    c = AppConnection(slug=slug, app=app, name=slug, dc="us", accounts_server=ACCOUNTS, api_domain=API, account=account,
                      scopes=list(SCOPES[app]), write_scopes=list(WRITE_SCOPES[app]) if key else [], **more)  # fmt: skip
    secrets.save_app_token(slug, "demo-read")
    if key:
        save_write_token(c, "demo-write", key)
    AppRegistry().upsert(c)
    link_orgs(p, None, None, [slug])
    return open_project(p.slug)


def _planned(name: str, brief: str, draft: dict) -> Project:
    p = create_project("Acme Realty", name)
    (p.requirements_dir / "brief.md").write_text(brief, encoding="utf-8")
    for line in brief.splitlines():
        print(f"  {line}")
    saved = service.save(p, draft, lambda: None)
    print(f"[ok] plan v{saved['version']}, {len(draft['items'])} items: {draft['summary']}")
    return p


def _write_code(p: Project, http) -> None:
    """What the agent does with draft_integration, check_deluge and save_deluge."""
    plan = store.load_plan(p)
    org = OrgMetadata(available=False, apps=linked.load(p, http).setups if p.info.apps else None)
    names = []
    for i in (i for i in plan.items if i.kind in drafts.KINDS):
        for name, code in drafts.generate(i, org, plan.items).items():
            handoff.save_function(p, name, code, [])
            names.append(f"{name} ({len(code.splitlines())} lines)")
    print(f"[ok] Deluge generated from the plan: {', '.join(names)}")


def _verified(p: Project, http) -> dict:
    report, _ = delivery.verify(p, delivery.org_for(p, False), None, http)
    return {i.item_id: i for i in report.items}


def _count(found: dict, ids: list[str]) -> str:
    return ", ".join(f"{n} {delivery.LABEL[s]}" for s, n in Counter(found[i].status for i in ids).items())  # fmt: skip


def leave_desk(key) -> None:
    suite, http = _suite()
    p = _planned("Leave desk", LEAVE_BRIEF, LEAVE_DESK)
    _write_code(p, http)
    store.approve(p, store.prepare_approval(p, 1, note="demo"), key)
    done = export(p, ["steps"])
    file = next(f for f in done.files if f.suffix == ".ds")
    text = file.read_text("utf-8")
    print(f"[ok] the app as a file to import into Creator: {file.name}, {len(text.splitlines())} lines")  # fmt: skip
    print("     three linked forms, a list to approve, a button, a nightly job (switched off), and the code")  # fmt: skip
    print(f"     what is left to click is in {next(f for f in done.files if f.suffix == '.md').name}")  # fmt: skip

    p = _connect(p, "acme-creator-dev", "creator", "acme", stage="development")
    items = store.load_plan(p).items
    forms = [i.id for i in items if i.kind == "app_module"]
    inside = [i.id for i in items if i.kind in ("app_function", "app_workflow")]
    print(f"  copilot verify, before the import: forms: {_count(_verified(p, http), forms)}")
    suite.creator.import_app("leave-desk", text)
    print(f"  after it: forms: {_count(_verified(p, http), forms)}; functions and rules: {_count(_verified(p, http), inside)}")  # fmt: skip
    ds_dir(p).mkdir(exist_ok=True)
    (ds_dir(p) / "leave-desk.ds").write_text(text, encoding="utf-8")
    print(f"  with an export of the app: functions and rules: {_count(_verified(p, http), inside)}")
    print("[!] this fake reads the file with the tool's own reader. A real Creator has not imported one yet")  # fmt: skip


def contracts(key) -> None:
    suite, http = _suite()
    books = suite.books
    p = _planned("Contracts", CONTRACTS_BRIEF, CONTRACTS)
    p = _connect(p, "acme-books-test", "books", "600001", key, environment="test")
    _write_code(p, http)
    store.approve(p, store.prepare_approval(p, 1, note="demo"), key)
    kinds = Counter(o.kind.removeprefix("books_") for o in ap.preview(p, http=http).operations)
    print(f"[ok] preview: {', '.join(f'{n} {k}{"s" if n > 1 else ""}' for k, n in kinds.items())}, in that order")  # fmt: skip
    cs = ap.apply(p, confirm=lambda _: True, offer_rollback=lambda _: False, unlock=lambda: key, http=http)  # fmt: skip
    print(f"[ok] applied {sum(o.status == 'applied' for o in cs.operations)} operations")
    rules = [w for w in books.workflows if w["entity"] == "cm_contract"]
    print(f"     rules: {', '.join(w['workflow_name'] for w in rules)}. Switched on: {sum(w['is_active'] for w in rules)}")  # fmt: skip
    print("     Books' API can't be told their conditions, so a person adds them and switches the rules on")  # fmt: skip
    found = _verified(p, http)
    print(f"  copilot verify: {_count(found, [i.id for i in store.load_plan(p).items if i.kind.startswith('app_')])}")  # fmt: skip
    ap.rollback(p, lambda _: True, lambda: key, http=http)
    left = [m["module_name"] for m in books.modules if m["module_api_name"] == "cm_contract"]
    print(f"[ok] soft rollback: the added fields are switched off. The module and its records stay: {', '.join(left)}")  # fmt: skip
