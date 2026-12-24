"""A client that doesn't use Zoho CRM, and an app that is connected twice: test account and live."""

import copy

import human
import pytest
from test_multi_app import REQS, connect_app, item, suite  # noqa: F401

from copilot import cli
from copilot.apps import connection as ap
from copilot.apps import service as linked
from copilot.changes import apply as ap_apply
from copilot.deluge import handoff
from copilot.demo.fakeapps import FakeBooks
from copilot.mcp_server import server as mcp
from copilot.planner import service as planner
from copilot.planner import store
from copilot.planner.click_list import render_click_list
from copilot.projects.status import render_status, status
from copilot.projects.workspace import create_project, open_project
from copilot.verify import service as delivery

TAG = 'info invoice.get("cf_order");\n'
SEND = 'm = Map();\nm.put("customer_id", input.Customer);\nr = zoho.books.createRecord("invoices", "600001", m, "books_conn");\ninfo r;\n'
PLAN = {"summary": "s", "items": [
    item("app_field", "P-001", 1, app="books", where="invoice", label="Order", data_type="string"),
    item("app_function", "P-002", 2, app="books", name="tag_order", where="invoice", purpose="tag it",
         runs_when="workflow on new invoice"),
    item("app_field", "P-003", 3, app="creator", where="viewings/Viewing", label="Feedback", data_type="multi line"),
    item("connection", "P-004", 4, service="Zoho Books", connection_name="Books", link_name="books_conn",
         scopes=[{"scope": "ZohoBooks.invoices.CREATE", "reason": "create invoices"}]),
    item("app_function", "P-005", 5, app="creator", name="send_invoice", where="viewings", purpose="send",
         runs_when="on add of a Viewing", connections=["books_conn"]),
]}  # fmt: skip


@pytest.fixture
def project(suite):  # noqa: F811
    connect_app("books", "books", "600001", "test", writable=True)
    c = connect_app("creator", "creator", "acme")
    ap.AppRegistry().upsert(c.model_copy(update={"stage": "development"}))
    p = create_project("Acme", "Orders")
    (p.requirements_dir / "reqs.md").write_text(REQS, "utf-8")
    assert cli.main(["project", "link", p.slug, "--app", "books", "--app", "creator"]) == 0
    return open_project(p.slug)


def approved(p, plan=PLAN):
    out = planner.save(p, plan, lambda: None)
    assert out["saved"], out["errors"]
    for i in plan["items"]:
        if i["kind"] == "app_function":
            handoff.save_function(p, i["name"], TAG if i["app"] == "books" else SEND, [])
    human.approve(p, out["version"])
    return out


def checked(p, live=False):
    mcp._app_setups.clear()
    report, _ = delivery.verify(p, delivery.org_for(p, live), None)
    return {i.item_id: i for i in report.items}


def live_books(suite, p, *, first=False):  # noqa: F811
    """The client's real Books, next to the test organization."""
    suite.other_books["600002"] = FakeBooks("600002")
    connect_app("client-books", "books", "600002")
    assert cli.main(["project", "link", p.slug, "--app", "client-books"]) == 0
    p = open_project(p.slug)
    if first:
        p.info.apps.sort(key=lambda slug: slug != "client-books")
    return p


# ---------------------------------------------------------------- without a CRM org


def test_from_plan_to_check_without_crm(project, suite, capsys, monkeypatch):  # noqa: F811
    out = approved(project)
    assert not any("org metadata" in w["message"] for w in out["warnings"])
    text = render_status(status(project))
    assert f"copilot apply {project.slug}" in text and "--org" not in text

    human.at_console(monkeypatch, project.slug)
    assert cli.main(["apply", project.slug]) == 0
    assert suite.books.writes == ["POST settings/fields", "POST integrations/customfunctions"]
    assert "the connected apps" in capsys.readouterr().out
    assert f"copilot verify {project.slug}" in render_status(status(project))

    assert cli.main(["verify", project.slug]) == 3  # the Creator field is not there yet
    assert "the connected apps" in capsys.readouterr().out
    found = checked(project)
    assert [found[f"P-00{n}"].status for n in range(1, 6)] == [
        "verified_in_org", "verified_in_org", "missing", "needs_manual_confirmation", "needs_manual_confirmation"]  # fmt: skip
    s = status(project)
    assert {i.item_id for i in s.items if i.state == "done"} == {"P-001", "P-002"}
    assert not any("/crm/" in r.url.path for r in suite.seen)


def test_undo_without_crm(project, suite):  # noqa: F811
    approved(project)
    cs = human.apply(project)
    assert cs.status == "applied"
    assert ap_apply.rollback(project, lambda _: True, human.unlock).status == "rolled_back"
    assert suite.books.writes[-1] == "PUT settings/fields/cf_order/status"
    assert next(i for i in status(project).items if i.item_id == "P-001").state == "apply"


def test_signing_for_a_step_without_crm(project, monkeypatch, capsys):
    approved(project)
    checked(project)
    human.at_console(monkeypatch, "P-004")
    assert cli.main(["verify", project.slug, "--confirm", "P-004", "--note", "tried it"]) == 0
    assert checked(project)["P-004"].status == "confirmed_by_hand"
    assert next(i for i in status(project).items if i.item_id == "P-004").state == "done"
    with pytest.raises(LookupError, match="CRM"):  # there is nothing to compare with
        cli.cmd_drift(type("A", (), {"project": project.slug, "live": False}))


def test_work_in_crm_still_needs_its_org(project):
    plan = copy.deepcopy(PLAN)
    plan["items"].append(item("field", "P-006", 1, module="Leads", field_label="Size", api_name="Size", data_type="text"))  # fmt: skip
    approved(project, plan)
    with pytest.raises(ap_apply.ApplyRefusedError, match=r"P-006.*--org"):
        ap_apply.preview(project)
    with pytest.raises(LookupError, match=r"P-006.*--org"):
        delivery.org_for(project, False)
    assert "--org" in render_status(status(project))


def test_a_project_without_anything_connected(suite):  # noqa: F811
    p = create_project("Acme", "Empty")
    (p.requirements_dir / "reqs.md").write_text(REQS, "utf-8")
    approved(p)
    with pytest.raises(ap_apply.ApplyRefusedError, match="no linked org"):
        ap_apply.preview(p)


# ---------------------------------------------------------------- the same app, test and live


def test_the_live_check_looks_at_the_live_account(project, suite):  # noqa: F811
    approved(project)
    human.apply(project)
    p = live_books(suite, project)
    here, there = checked(p), checked(p, live=True)
    assert here["P-001"].status == "verified_in_org" and "books" in " ".join(here["P-001"].evidence)
    assert there["P-001"].status == "missing"  # built in the test organization only
    assert there["P-003"].status == "needs_manual_confirmation"  # Creator: Development only
    assert "live" in " ".join(there["P-003"].evidence)
    suite.other_books["600002"].fields["invoice"].append(
        {"field_id": "f9", "label": "Order", "api_name": "cf_order", "data_type": "string", "is_active": True})  # fmt: skip
    there = checked(p, live=True)["P-001"]
    assert there.status == "verified_in_org" and "client-books" in " ".join(there.evidence)
    assert checked(p)["P-001"].status == "verified_in_org"  # the reports are kept apart


def test_live_without_a_live_account(project, suite):  # noqa: F811
    approved(project)
    with pytest.raises(LookupError, match="live"):
        delivery.org_for(project, True)
    live = delivery.OrgState(org="prod", environment="production")
    out = delivery.check_items(
        store.load_plan(project), live, {}, {}, {}, linked.load(project).setups
    )
    assert out[0].status == "needs_manual_confirmation"
    assert "no live Zoho Books" in " ".join(out[0].evidence)


@pytest.mark.parametrize("first", [True, False])
def test_the_builder_takes_the_test_account(project, suite, first):  # noqa: F811
    p = live_books(suite, project, first=first)
    approved(p)
    assert human.apply(p).status == "applied"
    assert len(suite.books.writes) == 2 and suite.other_books["600002"].writes == []


def test_undo_refuses_another_books_organization(project, suite):  # noqa: F811
    approved(project)
    human.apply(project)
    done = list(suite.books.writes)
    c = ap.AppRegistry().get("books")
    ap.AppRegistry().upsert(c.model_copy(update={"account": "600009"}))
    with pytest.raises(ap_apply.ApplyRefusedError, match="not the same"):
        ap_apply.rollback(project, lambda _: True, human.unlock)
    assert suite.books.writes == done


def test_going_live_without_crm(project, suite, monkeypatch):  # noqa: F811
    plan = {"summary": "s", "items": PLAN["items"][:2]}
    approved(project, plan | {"out_of_scope": [{"unit_id": f"reqs:{n}", "reason": "later"} for n in (3, 4, 5)]})  # fmt: skip
    human.apply(project)
    checked(project)
    text = render_status(status(project))
    assert f"copilot plan export {project.slug} live" in text and "copilot connect-app books" in text  # fmt: skip
    p = live_books(suite, project)
    assert f"copilot verify {p.slug} --live" in render_status(status(p))
    live = suite.other_books["600002"]
    live.fields["invoice"].append({"field_id": "f9", "label": "Order", "api_name": "cf_order", "data_type": "string", "is_active": True})  # fmt: skip
    live.functions["9"] = {"function_name": "tag_order", "entity": "invoice", "language": "deluge", "is_active": True, "script": TAG}  # fmt: skip
    assert {i.status for i in checked(p, live=True).values()} == {"verified_in_org"}
    s = status(p)
    assert s.live_checked and not s.live_checked.problems and "It is live" in render_status(s)


def test_the_lists_do_not_send_people_to_crm(project):
    approved(project)
    plan = store.load_plan(project)
    steps, live = (render_click_list(project, plan, live=x) for x in (False, True))
    assert "copilot apply" in steps.split("## 1.")[0] and "deluge push" not in steps
    assert "sandbox" not in live.split("## 1.")[0] and "live org " not in live
    assert "live accounts" in live.split("## At the end")[1]


# ---------------------------------------------------------------- where a connection is made


def test_a_connection_is_made_where_the_code_runs(project):
    approved(project)
    md = render_click_list(project, store.load_plan(project))
    part = md.split("(P-004)")[1].split("## ")[0]
    assert "Microservices" in part and "Setup > Developer Hub" not in part
    text = (project.path / "handoff" / "connections.md").read_text("utf-8")
    assert "Microservices" in text and "send_invoice" in text


def test_a_connection_used_in_two_apps(project):
    plan = copy.deepcopy(PLAN)
    plan["items"].append(item("function", "P-006", 1, name="push_it", category="automation", purpose="x", connections=["books_conn"]))  # fmt: skip
    approved(project, plan)
    part = render_click_list(project, store.load_plan(project)).split("(P-004)")[1].split("## ")[0]
    assert "Microservices" in part and "Setup > Developer Hub > Connections" in part
