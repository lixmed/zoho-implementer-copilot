"""Code in an exported Creator app that works with other apps: found one script at a time, wherever
the export keeps it (workflows, functions, pages, and the forms of older exports)."""

import pytest
from test_apps import connection, suite  # noqa: F401

from copilot.apps import creator_app, creator_code, links, service, setup
from copilot.demo.creator_export import SERVICE_DS
from copilot.demo.fakeapps import DS_EXPORT
from copilot.impact import service as impact
from copilot.impact.schema import ChangeIntent, FunctionSource
from copilot.projects.workspace import create_project, link_orgs

MAIL = "\t\t\t\t\t\t\t\t\t\t\tsendmail"
CALL = 'x = zoho.books.getRecords("invoices", "600001", "cf_deal_id=1", "books_conn");'


def scripts(text):
    app = creator_app.parse(text)
    return app, creator_code.scripts(app)


def change(old, new):
    assert SERVICE_DS.count(old) >= 1, old
    return SERVICE_DS.replace(old, new, 1)


@pytest.mark.parametrize(("old", "new", "label", "started"), [
    (MAIL, CALL + "\n" + MAIL, "workflow 'Tell the customer' (Orders)", ["a record of Orders: on edit, on success"]),
    ("part = Parts[ID == row.Part];", CALL, "workflow 'Set total' (Orders)",
     ["a record of Orders: on add or edit, on user input of Items.Quantity"]),
    ('o.Priority = "High";', CALL, "schedule 'Remind' [inactive]", ["a schedule: daily"]),
    ('rec.Status = "Done";', CALL, "function 'tools.closeOrder'",
     ["button 'Close order' (Orders)", "workflow 'Reorder after a visit' (Visits)"]),
    ('openUrl("#Report:Waiting_Orders","same window");', CALL, "button 'Close order' (Orders)", ["a button on Orders"]),
])  # fmt: skip
def test_where_it_is_and_what_starts_it(old, new, label, started):
    app, found = scripts(change(old, new))
    (s,) = found
    assert (s.label, s.started_by) == (label, started)
    lines = app.text.split("\n")
    at = next(n for n, x in enumerate(s.code.split("\n")) if "zoho.books" in x)
    assert "zoho.books" in lines[at]  # line numbers are those of the file
    assert s.active is ("inactive" not in label)


def test_code_in_a_page_is_read():
    page = r"""<%\n// first\nrows = zoho.books.getRecords(\"invoices\", \"600001\", \"\", \"books_conn\");\n%>\n<a href='https://help.example.test'>help</a>"""  # fmt: skip
    _, (s,) = scripts(change(r"<% waiting", page + r"<% waiting"))
    assert s.label == "page 'Dashboard'" and s.started_by == ["somebody opens the page"]
    (x,) = links.find([FunctionSource(id="1", api_name="p", code=s.code, by_line=True)], [], "Creator")  # fmt: skip
    assert (x.app, x.target, x.connection) == ("Books", "invoices", "books_conn")


def test_code_in_the_form_of_an_older_export():
    _, (s,) = scripts(DS_EXPORT)
    assert s.label == "form 'Viewing'" and s.started_by == ["a record of Viewing: on add, success"]
    assert "Planned" not in s.code  # the form's own options are not code


def test_a_text_or_a_comment_is_not_a_call():
    for line in ('info "zoho.books.getRecords(";', "// zoho.books.createRecord(x)", "d = zoho.currentdate.addDay(1);",
                 "x = zoho.loginuserid.length();", "/* invokeurl [ url: x ] */ y = 1;"):  # fmt: skip
        assert scripts(change('o.Priority = "High";', line))[1] == [], line


def test_a_layout_we_do_not_know_is_still_searched():
    text = 'application "New"\n{\n\tsomething new\n\t{\n\t\tzoho.books.createRecord("invoices", org, m, "c");\n\t}\n}\n'  # fmt: skip
    _, (s,) = scripts(text)
    assert "zoho.books" in s.code and s.started_by == []


def test_calls_between_two_creator_apps():
    code = """zoho.creator.createRecord("acme", "service-desk", "Orders", m, Map(), "c");
zoho.creator.createRecord(zoho.adminuser, zoho.appname, "Orders", m, Map(), "c");
zoho.creator.createRecord("acme", "viewings", "Viewing", m, Map(), "c");
zoho.creator.createRecord("acme", which, "Viewing", m, Map(), "c");"""
    f = FunctionSource(id="1", api_name="x", code=code, own_app="Service Desk")
    found = links.find([f], [], "Creator")
    assert [(x.line, x.target) for x in found] == [(3, "viewings/Viewing"), (4, None)]


def test_a_url_in_a_variable_or_a_mail():
    code = """link = "https://www.zohoapis.com/books/v3/invoices?organization_id=1";
r = invokeurl [ url :link type :POST parameters:p connection:"books_conn" ];
sendmail [ from: zoho.adminuserid to: "x@y.test" subject: "s" message: "see https://client.example.test/a" ];"""
    (x,) = links.find([FunctionSource(id="1", api_name="x", code=code)], [], "CRM")
    assert (x.app, x.target, x.adds, x.connection) == ("Books", "invoices", True, "books_conn")
    assert x.does == "creates"


def test_only_a_zoho_app_has_a_place_that_can_be_unknown():
    code = 'a = zoho.books.getRecords(module, org);\nb = invokeurl [ url: "https://x.example.test/a" ];'
    found = links.find([FunctionSource(id="1", api_name="x", code=code)], [], "CRM")
    assert [x.text() for x in found] == [
        "reads from Books (set at run time)",
        "calls x.example.test",
    ]


# ---------------------------------------------------------------- the two gaps this closes


@pytest.fixture
def desk(suite):  # noqa: F811
    connection("books", "books", "600001")
    p = create_project("Acme", "Desk")
    (p.requirements_dir / "r.md").write_text("- The deal id on invoices goes away.\n", "utf-8")
    link_orgs(p, None, None, ["books"])
    return p


def put(p, text):
    setup.ds_dir(p).mkdir(exist_ok=True)
    (setup.ds_dir(p) / "desk.ds").write_text(text, "utf-8")


def test_a_script_that_uses_only_books_is_in_the_link_map(desk):
    put(desk, change(MAIL, CALL + "\n" + MAIL))
    (x,) = [x for x in service.link_report(desk, None).links if x.own == "Creator"]
    assert x.source == "Creator app 'Service Desk', workflow 'Tell the customer' (Orders)"
    assert (x.app, x.target, x.own, x.own_app) == ("Books", "invoices", "Creator", "Service Desk")


@pytest.mark.parametrize("where", ["page", "form"])
def test_impact_in_books_sees_pages_and_older_forms(desk, where):
    if where == "page":
        code = CALL.replace('"', '\\"')
        put(desk, change(r"<% waiting", rf"<% {code} %><% waiting"))
    else:
        put(desk, DS_EXPORT.replace('deal = zoho.crm.getRecordById("Deals", input.Deal_Id);', CALL))
    r = impact.run(desk, ChangeIntent(kind="delete_field", app="books", module="invoice", field="cf_deal_id",
                                      sources=["r:1"]))  # fmt: skip
    found = [f for f in r.findings if where in f.where]
    assert found, [f.where for f in r.findings]
