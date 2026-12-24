"""From the test accounts to the client's own: the ids in the code have to change on the way."""

import human
import pytest
from test_multi_app import connect_app, item, project, save, suite  # noqa: F401

from copilot import cli
from copilot.apps import connection as ap
from copilot.apps import golive
from copilot.deluge import handoff, testloop
from copilot.demo.fakeapps import FakeBooks
from copilot.orgs.registry import OrgRegistry
from copilot.planner import store
from copilot.planner.click_list import render_click_list
from copilot.planner.export import export
from copilot.projects.status import render_status, status
from copilot.projects.workspace import open_project
from copilot.verify import service as delivery
from copilot.verify.state import NoCrm

PUSH = """void automation.push_it(String deal_id)
{
	// organization 600001 is the test one
	info "start";
	m = Map();
	m.put("customer_id", "1600001");
	r = zoho.books.createRecord("invoices", "600001", m, "books_conn");
	u = invokeurl
	[
		url : "https://www.zohoapis.com/books/v3/invoices?organization_id=600001"
		type : GET
		connection : "books_conn"
	];
	info r;
}
"""
RENUMBER = 'r = zoho.books.updateRecord("invoices", "600001", "1", Map(), "books_conn");\ninfo r;\n'
SEND = 'm = Map();\nr = zoho.books.createRecord("invoices", "600001", m, "books_conn");\ninfo r;\n'
CONN = item("connection", "P-001", 1, service="Zoho Books", connection_name="Books", link_name="books_conn",
            scopes=[{"scope": "ZohoBooks.invoices.CREATE", "reason": "create invoices"}])  # fmt: skip
PLAN = {"summary": "s", "items": [
    CONN,
    item("function", "P-002", 2, name="push_it", category="automation", purpose="send the deal",
         arguments={"deal_id": "Deals.id"}, connections=["books_conn"]),
    item("app_function", "P-003", 3, app="books", name="renumber", where="invoice", purpose="number it",
         runs_when="workflow on new invoice", connections=["books_conn"]),
    item("app_function", "P-004", 4, app="creator", name="send_invoice", where="viewings", purpose="send",
         runs_when="on add of a Viewing", connections=["books_conn"]),
], "out_of_scope": [{"unit_id": "reqs:5", "reason": "later"}]}  # fmt: skip


@pytest.fixture
def built(project):  # noqa: F811
    c = ap.AppRegistry().get("creator")
    ap.AppRegistry().upsert(c.model_copy(update={"stage": "development"}))
    out = save(project, PLAN)
    assert out["saved"], out["errors"]
    for name, code in (("push_it", PUSH), ("renumber", RENUMBER), ("send_invoice", SEND)):
        handoff.save_function(project, name, code, [])
    human.approve(project, out["version"])
    return project


def add_live_books(suite, p):  # noqa: F811
    suite.other_books["600002"] = FakeBooks("600002")
    connect_app("client-books", "books", "600002")
    assert cli.main(["project", "link", p.slug, "--app", "client-books"]) == 0
    return open_project(p.slug)


def test_the_id_is_replaced_where_it_is_the_whole_id(built, suite):  # noqa: F811
    p = add_live_books(suite, built)
    live = golive.for_live(p, PUSH)
    assert '"invoices", "600002"' in live and "organization_id=600002" in live
    assert '"1600001"' in live and "// organization 600001 is" in live  # another number, a comment
    assert golive.for_live(built, PUSH) == PUSH  # read before the live one was linked
    assert golive.for_live(p, "info 1;") == "info 1;"


def test_an_id_without_quotes(built, suite):  # noqa: F811
    p = add_live_books(suite, built)
    assert golive.for_live(p, "org = 600001;\ninfo org;\n") == "org = 600002;\ninfo org;\n"


def test_the_live_list_has_the_code_for_the_live_accounts(built, suite):  # noqa: F811
    p = add_live_books(suite, built)
    out = export(p, ["live"])
    folder = p.path / "handoff" / "live"
    assert {f.name for f in folder.glob("*.dg")} == {"push_it.dg", "renumber.dg", "send_invoice.dg"}
    text = (folder / "push_it.dg").read_text("utf-8")
    assert '"600002"' in text and '"600001"' not in text and "Function    : push_it" in text
    for name in ("push_it", "renumber", "send_invoice"):
        assert str(folder / f"{name}.dg") in out.text
    publish = out.text.split("Publish the Zoho Creator app")[1].split("## ")[0]
    assert "before" in publish.lower() and "test organization" in publish
    assert '"600001"' in handoff.load_function_code(p, "push_it")  # what is tested stays as it is


def test_without_a_live_account_the_list_warns(built):
    out = export(built, ["live"])
    assert not (built.path / "handoff" / "live").exists()
    assert out.text.count("600001") >= 3 and "copilot connect-app books" in out.text


def test_steps_keep_the_test_ids(built, suite):  # noqa: F811
    p = add_live_books(suite, built)
    assert "handoff\\live" not in (t := render_click_list(p, store.load_plan(p))) and "handoff/live" not in t  # fmt: skip


def test_code_without_ids_needs_nothing(built, suite):  # noqa: F811
    p = add_live_books(suite, built)
    handoff.save_function(p, "push_it", 'void automation.push_it(String deal_id)\n{\n\tinfo "x";\n}\n', [])  # fmt: skip
    export(p, ["live"])
    assert not (p.path / "handoff" / "live" / "push_it.dg").exists()


@pytest.mark.parametrize(("script", "status_", "words"), [
    (RENUMBER.replace("600001", "600002"), "verified_in_org", "its code"),
    (RENUMBER, "different", "test organization"),
    ("info 1;\n", "different", "not the code"),
])  # fmt: skip
def test_the_live_check_expects_the_live_ids(built, suite, script, status_, words):  # noqa: F811
    p = add_live_books(suite, built)
    suite.other_books["600002"].functions["9"] = {"function_name": "renumber", "entity": "invoice", "language": "deluge", "is_active": True, "script": script}  # fmt: skip
    only_apps = NoCrm(slug="_apps_live", environment="production")
    report, _ = delivery.verify(p, only_apps, None)
    found = next(i for i in report.items if i.item_id == "P-003")
    assert found.status == status_ and words in " ".join(found.evidence + found.differences)


def test_status_says_what_a_deployed_sandbox_still_has(built, suite):  # noqa: F811
    p = add_live_books(suite, built)
    from copilot.projects import status as st

    org = OrgRegistry().get("dev")
    OrgRegistry().upsert(org.model_copy(update={"environment": "sandbox"}))
    s = status(p)
    steps = " ".join(f"{x.what} {x.command or ''}" for x in st._deliver(p, s))
    assert "push_it" in steps and "test organization" in steps and "plan export" in steps
    assert "live" in render_status(s)


def test_the_list_says_which_code_to_replace_after_a_deploy(built, suite):  # noqa: F811
    p = add_live_books(suite, built)
    org = OrgRegistry().get("dev")
    OrgRegistry().upsert(org.model_copy(update={"environment": "sandbox"}))
    intro = render_click_list(p, store.load_plan(p), live=True).split("## 1.")[0]
    assert "After the deploy" in intro and "`push_it`" in intro
    assert "send_invoice" not in intro and "renumber" not in intro  # not in the CRM sandbox


# ---------------------------------------------------------------- tests must not surprise the client


@pytest.mark.parametrize(("code", "live"), [
    (PUSH, False),  # the test organization
    (PUSH.replace('"600001"', '"600002"'), True),
    ('r = zoho.books.createRecord("invoices", org_id, Map(), "c");\n', True),  # can't be seen: say so
    ('r = zoho.books.getRecordsByID("invoices", "600002", "1", "c");\n', False),
    ('r = zoho.creator.createRecord("acme", "viewings", "Viewing", Map(), Map(), "c");\n', False),  # Development only
    ('r = zoho.desk.create("9", "tickets", Map(), "c");\n', False),  # not linked
])  # fmt: skip
def test_what_reaches_a_live_account(built, suite, code, live):  # noqa: F811
    p = add_live_books(suite, built)
    assert golive.writes_to_live(p, code) == (["Zoho Books 'client-books' (live)"] if live else [])


def test_the_preview_of_a_test_run_names_the_live_account(built, suite):  # noqa: F811
    p = add_live_books(suite, built)
    org, seen = OrgRegistry().get("dev"), []
    for code in (PUSH, PUSH.replace('"600001"', '"600002"')):
        seen.append(testloop.preview_of(code, code, "", "push_it", [], org, golive.writes_to_live(p, code)))  # fmt: skip
    assert not seen[0].live and "LIVE" not in seen[0].text
    assert seen[1].live and "LIVE" in seen[1].text and "client-books" in seen[1].text


def test_a_live_write_is_asked_about_every_time(monkeypatch):
    asked = []
    monkeypatch.setattr(cli.console, "read_line", lambda prompt: asked.append(prompt) or "push_it")
    monkeypatch.setattr(cli.console, "show", lambda text: None)
    confirm = cli._confirm_test_run("push_it")
    normal = testloop.TestPreview("t", ("line 1: zoho.books.createRecord",))
    live = testloop.TestPreview("t", ("line 1: zoho.books.createRecord",), live=True)
    assert confirm(normal) and confirm(normal) and len(asked) == 1
    assert confirm(live) and confirm(live) and len(asked) == 3
