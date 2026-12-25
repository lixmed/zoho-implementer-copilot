"""`copilot overview`: how a client's Zoho apps work together, on one page."""

import docx
import pytest
from test_apps import connection, suite  # noqa: F401
from test_multi_app import item

from copilot import cli
from copilot.apps import connection as ap
from copilot.apps import links, overview, service, setup
from copilot.deluge import handoff
from copilot.demo.creator_export import SERVICE_DS
from copilot.demo.negotiation import _rule
from copilot.impact.schema import FunctionSource
from copilot.mcp_server import server as mcp
from copilot.orgs.session import open_read_client
from copilot.planner import service as planner
from copilot.projects.workspace import create_project, open_project

SCRIPT = """insert into Visits
											["""
TO_BOOKS = """m = Map();
											m.put("customer_id", input.Customer);
											r = zoho.books.createRecord("invoices", "600001", m, "books_conn");
											insert into Visits
											["""
PLAN = {"summary": "s", "items": [
    item("connection", "P-001", 1, service="Zoho Books", connection_name="Books", link_name="books_conn",
         scopes=[{"scope": "ZohoBooks.contacts.CREATE", "reason": "create customers"}]),
    item("function", "P-002", 1, name="send_customer", category="automation", purpose="send it",
         arguments={"deal_id": "Deals.id"}, connections=["books_conn"]),
    item("integration", "P-003", 1, title="Customers to Books", source_app="crm", source_where="Deals", event="the deal is won",
         target_app="books", target_where="contact", function="send_customer", connection="books_conn",
         mapping=[{"source": "Deal_Name", "target": "contact_name"}]),
]}  # fmt: skip


@pytest.fixture
def project(suite):  # noqa: F811
    stage = {"api_name": "Stage", "id": "f12"}
    suite.crm.workflows["wf5"] = _rule("wf5", "Deal won", "Deals", "edit", stage, "Closed Won",
                                       [{"type": "functions", "id": "fn3", "name": "push_invoice"}])  # fmt: skip
    connection("books", "books", "600001")
    connection("creator", "creator", "acme")
    connection("people", "people", "people")
    ap.AppRegistry().upsert(ap.AppRegistry().get("people").model_copy(update={"api_domain": "https://www.zohoapis.com"}))  # fmt: skip
    p = create_project("Acme", "Apps", production_org="live")
    (p.requirements_dir / "reqs.md").write_text("- Customers must show up in Books when a deal is won.\n", "utf-8")  # fmt: skip
    assert cli.main(["project", "link", p.slug, "--app", "books", "--app", "creator", "--app", "people"]) == 0  # fmt: skip
    setup.ds_dir(p).mkdir(exist_ok=True)
    assert SERVICE_DS.count(SCRIPT) == 1
    (setup.ds_dir(p) / "desk.ds").write_text(SERVICE_DS.replace(SCRIPT, TO_BOOKS), "utf-8")
    return open_project(p.slug)


def made(p):
    return overview.load(p, open_read_client("live")[1])


def found(o):
    return {(x.source, x.app, x.target): x for x in o.report.links}


# ---------------------------------------------------------------- what starts what


def test_a_link_says_what_starts_it(project):
    by = found(made(project))
    push = by["CRM function 'push_invoice'", "Books", "invoices"]
    assert push.started_by == ["workflow rule 'Deal won' (Deals, on edit, condition on Stage)"]
    assert push.own == "CRM" and push.connection == "books_conn" and push.adds
    check = by["Books function 'check_deal'", "CRM", "Deals"]
    assert "invoice" in check.started_by[0] and "which" in check.started_by[0]


def test_creator_scripts_are_named_one_by_one(project):
    by = found(made(project))
    link = by["Creator app 'Service Desk', workflow 'Tell the customer' (Orders)", "Books", "invoices"]  # fmt: skip
    assert (
        link.started_by == ["a record of Orders: on edit, on success"]
        and link.connection == "books_conn"
    )
    text = (setup.ds_dir(project) / "desk.ds").read_text("utf-8").splitlines()
    assert "zoho.books.createRecord" in text[link.line - 1]


def test_scripts_of_one_file_do_not_share_their_variables(project):
    """Two scripts may both call their map `m`. The keys of one are not those of the other."""
    path = setup.ds_dir(project) / "desk.ds"
    old = 'o.Priority = "High";'
    text = path.read_text("utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, 'm = Map();\nm.put("cf_nope", 1);\n' + old), "utf-8")
    link = found(made(project))["Creator app 'Service Desk', workflow 'Tell the customer' (Orders)", "Books", "invoices"]  # fmt: skip
    assert link.problems == []


def test_a_function_that_other_code_calls(project, suite):  # noqa: F811
    crm = suite.crm
    crm.org_functions["helper"] = "fn9"
    crm.function_code["helper"] = 'void standalone.helper(String x)\n{\n\tzoho.books.getRecords("contacts", "600001");\n}\n'  # fmt: skip
    crm.function_code["push_invoice"] += "\n// end\n"
    crm.function_code["score_lead"] = 'void automation.score_lead(String x)\n{\n\tstandalone.helper(x);\n}\n'  # fmt: skip
    link = found(made(project))["CRM function 'helper'", "Books", "contacts"]
    assert "function 'score_lead'" in link.started_by


@pytest.mark.parametrize(("code", "expected"), [
    ('zoho.books.createRecord("invoices", "600001", m, "books_conn");', "books_conn"),
    ('zoho.books.getRecords("invoices", "600001");', None),
    ('zoho.creator.getRecords("acme", "viewings", "all_viewings");', None),
    ('zoho.creator.createRecord("acme", "viewings", "Viewing", m, Map(), "creator_conn");', "creator_conn"),
    ('r = invokeurl [ url: "https://api.x.test/v1/a" type: POST connection: "x_conn" ];', "x_conn"),
])  # fmt: skip
def test_the_connection_of_a_call(code, expected):
    (x,) = links.find([FunctionSource(id="1", api_name="f", code=code)], [], "CRM")
    assert x.connection == expected


# ---------------------------------------------------------------- the page


def test_the_page(project, capsys, monkeypatch):
    assert cli.main(["overview", project.slug]) == 3  # push_invoice has a wrong name in it
    shown = capsys.readouterr().out
    md = (project.path / "apps" / "overview.md").read_text("utf-8")
    assert "```mermaid" in md and "```mermaid" not in shown
    row = next(x for x in md.splitlines() if "push_invoice" in x and "Books invoices" in x)
    assert "creates" in row and "Deal won" in row and "books_conn" in row
    assert "has no field 'Agent_Mail'" in md
    for words in ("Zoho CRM", "Zoho Books", "Zoho Creator", "Zoho People", "Service Desk",
                  "Onboarding", "hooks.example.test", "Discount approval", "Deal process"):  # fmt: skip
        assert words in md, words
    assert "Orders" in md and "Customers" in md  # the export says what looks up what
    for secret in ("topsecret", "Omar", "sara@", "759415", "getRecordById"):
        assert secret not in md, secret
    text = "\n".join(p.text for p in docx.Document(str(project.exports_dir / "overview.docx")).paragraphs)  # fmt: skip
    assert "flowchart" not in text and "How the Zoho apps work together" in text


def test_planned_integrations_are_shown_with_their_state(project):
    out = planner.save(project, PLAN, lambda: open_read_client("live")[1])
    assert out["saved"], out["errors"]
    md = overview.render(made(project))
    row = next(x for x in md.splitlines() if x.startswith("| P-003"))
    assert "CRM Deals" in row and "Books contact" in row and "the deal is won" in row
    assert "not approved" in md and "-.->" in md  # planned: a dotted line
    handoff.save_function(project, "send_customer", 'void automation.send_customer(String deal_id)\n{\n\tinfo "x";\n}\n', [])  # fmt: skip
    data = mcp.get_app_links(project.slug)["data"]
    assert data["planned"][0]["id"] == "P-003" and data["planned"][0]["state"]


def test_without_a_crm_org(suite):  # noqa: F811
    connection("books", "books", "600001")
    p = create_project("Acme", "No CRM")
    assert cli.main(["project", "link", p.slug, "--app", "books"]) == 0
    p = open_project(p.slug)
    o = overview.load(p, None)
    assert "Zoho CRM" in {n.area for n in o.report.not_checked}
    assert "Books function 'check_deal'" in {x.source for x in o.report.links}
    assert mcp.get_app_links(p.slug)["data"]["links"]
    assert cli.main(["overview", p.slug]) == 0
    assert not any("/crm/" in q.url.path for q in suite.seen)


def test_nothing_connected(suite, capsys):  # noqa: F811
    p = create_project("Acme", "Empty")
    assert cli.main(["overview", p.slug]) == 1
    assert "connect" in capsys.readouterr().err


def test_what_could_not_be_read_is_said(project, suite, capsys):  # noqa: F811
    suite.books.broken["customfunctions"] = 500
    assert cli.main(["overview", project.slug]) == 3
    md = (project.path / "apps" / "overview.md").read_text("utf-8")
    assert "Books functions" in md.split("## What this can't show")[1]


def test_links_is_the_same_command(project, capsys):
    assert cli.main(["links", project.slug]) == 3
    assert "Built-in links between Zoho apps" in capsys.readouterr().out


def test_names_from_the_apps_cannot_break_the_page(project, suite):  # noqa: F811
    suite.books.workflows[0]["workflow_name"] = 'a | b\n## "Heading" <script>'
    suite.creator.apps["viewings"]["name"] = 'x"] --> y["z'
    md = overview.render(made(project))
    assert '\n## "Heading"' not in md and "a \\| b" in md
    picture = md.split("```mermaid")[1].split("```")[0]
    assert '"] --> y["' not in picture


def test_the_picture_and_the_demo_agree(project):
    o = made(project)
    picture = overview.picture(o)
    assert picture.count("crm[") == 1 and "books[" in picture and "-->" in picture
    assert service.link_report(project, open_read_client("live")[1]).problems == o.report.problems
