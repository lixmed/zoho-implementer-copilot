"""What breaks in a Creator app with several linked forms when one thing in it changes."""

import asyncio
import json
import os

import httpx
import pytest
from test_apps import connection, suite  # noqa: F401  (a fixture)

from copilot import cli
from copilot.apps import creator_app, setup
from copilot.demo.creator_export import SERVICE_DS
from copilot.demo.fakeapps import FakeCreator
from copilot.impact import service
from copilot.impact.render import render_impact_md
from copilot.impact.schema import ChangeIntent, Unresolved
from copilot.mcp_server import server as mcp
from copilot.planner import store
from copilot.planner.schema import PlanDraft
from copilot.planner.validate import OrgMetadata
from copilot.projects.requirements import load_units
from copilot.projects.workspace import create_project, open_project

APP = "Service Desk"


@pytest.fixture
def exported(tmp_path, monkeypatch):
    """A project with the exported app and nothing else: no CRM org, no connection."""
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "p"))
    mcp._app_setups.clear()
    p = create_project("Acme", "Desk")
    (p.requirements_dir / "r.md").write_text("- Remove the status field from orders.\n", "utf-8")
    put(p, SERVICE_DS)
    return p


def put(p, text, name="service-desk.ds"):
    setup.ds_dir(p).mkdir(exist_ok=True)
    path = setup.ds_dir(p) / name
    path.write_bytes(text.encode())
    return path


def run(p, kind, module=None, field=None, **more):
    intent = ChangeIntent(kind=kind, creator_app=APP, module=module, field=field, sources=["r:1"], **more)  # fmt: skip
    return service.run(p, intent)


def found(report) -> dict[tuple[str, str], object]:
    assert not isinstance(report, Unresolved), report
    return {(f.what, f.where): f for f in report.findings}


def wheres(report, severity=None) -> set[str]:
    return {f.where for f in report.findings if severity in (None, f.severity)}


# ---------------------------------------------------------------- reading an export


def test_the_export_is_read_as_linked_forms():
    app = creator_app.parse(SERVICE_DS)
    assert app.name == "Service Desk" and app.problems == []
    assert set(app.forms) == {"Customers", "Parts", "Orders", "Orders.Items", "Visits", "Settings"}
    orders = app.forms["Orders"].fields
    assert orders["Customer"].ref == "Customers" and orders["Customer"].mandatory
    assert orders["Visits"].ref == "Visits" and orders["Visits"].two_way == "Order"
    assert orders["Items"].ref == "Orders.Items"
    assert app.forms["Orders.Items"].fields["Part"].ref == "Parts"
    assert orders["Status"].options == ["New", "Waiting", "Done"]
    assert app.forms["Customers"].fields["Email"].mandatory
    assert {r.link: r.form for r in app.reports} == {
        "All_Orders": "Orders", "Waiting_Orders": "Orders", "Visit_Board": "Visits", "Customers_Report": "Customers"}  # fmt: skip
    assert {w.link: (w.kind, w.form, w.active) for w in app.workflows} == {
        "Set_Total": ("form", "Orders", True), "Tell_Customer": ("form", "Orders", True),
        "Form_Rules": ("form", "Orders", True), "Reorder": ("form", "Visits", True),
        "Remind": ("schedule", None, False), "Before_Visit": ("schedule", "Visits", True),
        "Close_Order": ("functions", "Orders", True)}  # fmt: skip
    assert {f.link for f in app.functions} == {"tools.closeOrder", "countVisits"}
    assert [p.link for p in app.pages] == ["Dashboard"]


@pytest.mark.parametrize("change", [lambda s: s.replace("\n", "\r\n"), lambda s: "\ufeff" + s])
def test_line_endings_and_byte_marks_do_not_matter(exported, change):
    before = [f.model_dump() for f in run(exported, "delete_field", "Orders", "Status").findings]
    put(exported, change(SERVICE_DS))
    after = [f.model_dump() for f in run(exported, "delete_field", "Orders", "Status").findings]
    assert before == after and len(before) > 5


# ---------------------------------------------------------------- fields across forms


def test_deleting_a_field_is_followed_through_forms_reports_workflows_and_scripts(exported):
    r = run(exported, "delete_field", "Orders", "Status")
    assert r.target.label == "Service Desk: Orders.Status" and r.complete
    f = found(r)
    assert f["Report condition", "report 'Waiting Orders' (Orders)"].severity == "high"
    assert f["Report condition", "report 'All Orders' (Orders)"].severity == "high"
    assert f["Report column", "report 'All Orders' (Orders)"].severity == "medium"
    assert f["Report grouping, sorting or filter", "report 'All Orders' (Orders)"]
    assert f["Script", "workflow 'Tell the customer' (Orders)"].severity == "high"
    assert f["Script", "function 'tools.closeOrder'"].severity == "high"
    # Visits has a workflow that writes the status of a new order
    assert f["Script", "workflow 'Reorder after a visit' (Visits)"].severity == "high"
    assert f["Script", "schedule 'Remind' [inactive]"].severity == "low"
    assert f["Page", "page 'Dashboard'"].confidence == "heuristic"


def test_the_same_name_on_another_form_is_not_a_reference(exported):
    orders = run(exported, "delete_field", "Orders", "Status")
    assert not any("Visit Board" in w or "Before a visit" in w or "countVisits" in w for w in wheres(orders))  # fmt: skip
    visits = run(exported, "delete_field", "Visits", "Status")
    assert {"report 'Visit Board' (Visits)", "schedule 'Before a visit' (Visits)", "function 'countVisits'",
            "workflow 'Tell the customer' (Orders)"} <= wheres(visits)  # fmt: skip
    assert not any("Orders'" in w or "closeOrder" in w for w in wheres(visits))


def test_a_field_reached_through_a_lookup_is_found(exported):
    r = run(exported, "delete_field", "Customers", "Email")
    assert {"report 'Customers' (Customers)", "workflow 'Tell the customer' (Orders)",
            "schedule 'Before a visit' (Visits)"} <= wheres(r)  # fmt: skip
    tier = found(run(exported, "delete_field", "Customers", "Tier"))
    lookup = tier["Lookup that shows the field", "field Orders.Customer"]
    assert (lookup.severity, lookup.confidence) == ("high", "exact")
    assert ("Report column", "report 'All Orders' (Orders)") in tier
    assert ("Report condition", "report 'Waiting Orders' (Orders)") in tier


def test_formulas_and_two_way_lookups(exported):
    assert found(run(exported, "delete_field", "Orders", "Subtotal"))["Formula field", "field Orders.Total"].severity == "high"  # fmt: skip
    assert found(run(exported, "delete_field", "Visits", "Order"))["Two-way lookup", "field Orders.Visits"].severity == "high"  # fmt: skip


def test_a_column_of_a_subform(exported):
    for module, field in (("Orders", "Items.Quantity"), ("Orders", "Quantity"), ("Orders.Items", "Quantity")):  # fmt: skip
        f = found(run(exported, "delete_field", module, field))
        assert f["Workflow trigger", "workflow 'Set total' (Orders)"].severity == "high"
        assert "row.Quantity" in f["Script", "workflow 'Set total' (Orders)"].evidence[0]
    price = run(exported, "delete_field", "Parts", "Price")
    assert "workflow 'Set total' (Orders)" in wheres(price, "high")


def test_who_runs_a_function_is_shown(exported):
    f = found(run(exported, "delete_field", "Orders", "Status"))["Script", "function 'tools.closeOrder'"]  # fmt: skip
    assert f.used_by == ["button 'Close order' (Orders)", "workflow 'Reorder after a visit' (Visits)"]  # fmt: skip


def test_requiring_a_field_finds_scripts_in_other_forms_that_leave_it_empty(exported):
    f = found(run(exported, "require_field", "Orders", "Priority"))
    assert f["Script that adds records without the field", "workflow 'Reorder after a visit' (Visits)"].severity == "high"  # fmt: skip
    assert f["Field rule that hides or locks the field", "workflow 'Form rules' (Orders)"].severity == "high"  # fmt: skip
    assert "Script that adds records without the field" not in {
        w for w, _ in found(run(exported, "require_field", "Orders", "Status"))
    }


# Ways to use a field that published exports have and a first version of the finder missed.
@pytest.mark.parametrize(
    ("line", "form", "field"),
    [
        ("x = Orders[ID == order_id].Discount;", "Orders", "Discount"),
        ("x = Orders[ID == order_id].Customer.Tier;", "Customers", "Tier"),
        ("x = Orders[ID != 0].sum(Subtotal);", "Orders", "Subtotal"),
        ("x = (Orders[ID != 0].ID sort by Discount).getAll();", "Orders", "Discount"),
        ("x = Orders[ID != 0] sort by Discount;", "Orders", "Discount"),
        ("insert into Customers\n[\nFull_Name.first_name=order_id\n];", "Customers", "Full_Name"),
        ("} void tools.plan(Visits visit)\n{\nvisit.Visit_Date = zoho.currentdate;", "Visits", "Visit_Date"),
        ("for each o in Orders[ID != 0]\n{\nfor each r in o.Items\n{\ninfo r.Unit_Price;\n}\n}", "Orders", "Items.Unit_Price"),
    ],
)  # fmt: skip
def test_ways_to_use_a_field_in_a_script(exported, line, form, field):
    put(exported, SERVICE_DS.replace("rec = Orders[ID == order_id];", line))
    f = found(run(exported, "delete_field", form, field))
    hit = [x for (what, where), x in f.items() if what == "Script" and where.startswith("function 'tools.")]  # fmt: skip
    assert len(hit) == 1 and hit[0].severity == "high", f.keys()


@pytest.mark.parametrize(
    ("related", "form", "field"),
    [("Customer", "Customers", "Email"), ("Visits.Order", "Visits", "Visit_Date"), ("Visits.Order", "Visits", "Order")],
)  # fmt: skip
def test_related_records_shown_in_a_report(exported, related, form, field):
    """Records behind a lookup, or records of another form that point here."""
    block = f"quickview\n(\nlayout\n(\ndatablock1\n(\nrelated field = {related}\nfields\n(\n{field} as \"X\"\n)\n)\n)\n)\nfilters\n"  # fmt: skip
    put(exported, SERVICE_DS.replace("filters\n", block, 1))
    f = found(run(exported, "delete_field", form, field))
    assert ("Report column", "report 'All Orders' (Orders)") in f


def test_workflows_with_the_same_name_can_be_told_apart(exported):
    put(exported, SERVICE_DS.replace('as "Form rules"', 'as "Set total"'))
    r = run(exported, "delete_field", "Orders", "Discount")
    assert "workflow 'Set total / Form_Rules' (Orders)" in wheres(r)


def test_every_finding_says_where_it_saw_it(exported):
    changes = [("delete_form", "Orders", None), ("delete_form", "Customers", None), ("delete_field", "Orders", "Status"),
               ("delete_field", "Visits", "Order"), ("hide_field", "Customers", "Tier")]  # fmt: skip
    for kind, form, field in changes:
        for f in run(exported, kind, form, field).findings:
            assert all(len(e.split(": ", 1)[-1]) > 3 for e in f.evidence) and f.evidence, f


def changed(p, old, new):
    assert old in SERVICE_DS
    put(p, SERVICE_DS.replace(old, new, 1))


def test_a_lookup_that_offers_only_some_records(exported):
    """Published exports have `values = Orders[Status == "Paid"].ID`."""
    changed(exported, "values  = Orders.ID", 'values  = Orders[Status == "Waiting" && Customer.Tier is not null && Priority == input.Status].ID')  # fmt: skip
    this = ("Lookup that filters by the field", "field Visits.Order")
    for form, field in (("Orders", "Status"), ("Customers", "Tier"), ("Visits", "Status")):
        assert found(run(exported, "delete_field", form, field))[this].severity == "high"
    assert this in found(run(exported, "remove_picklist_value", "Orders", "Status", value="Waiting"))  # fmt: skip
    assert this not in found(run(exported, "remove_picklist_value", "Orders", "Status", value="Done"))  # fmt: skip
    assert this in found(run(exported, "delete_form", "Customers"))
    assert ("Lookup or subform in another form", "field Visits.Order") in found(run(exported, "delete_form", "Orders"))  # fmt: skip


def test_a_formula_that_compares_with_an_option(exported):
    changed(
        exported,
        "Ifnull(input.Subtotal,0) -",
        'if(input.Status == "Waiting",0,\n\t\tinput.Priority) -',
    )
    this = ("Formula field", "field Orders.Total")
    assert found(run(exported, "remove_picklist_value", "Orders", "Status", value="Waiting"))[this].severity == "high"  # fmt: skip
    assert this not in found(run(exported, "remove_picklist_value", "Orders", "Status", value="Done"))  # fmt: skip
    assert this in found(run(exported, "delete_field", "Orders", "Priority"))  # on the second line


def test_merge_fields_in_a_mail_that_is_not_a_script(exported):
    text = SERVICE_DS.replace('subject : "Reminder"', 'subject : "Visit on ${Visit_Date}"\nmessage : "Dear ${first_name}, about ${Order.Customer.Full_Name}"')  # fmt: skip
    name = "Contact\n(\ntype = name\nfirst_name\n(\ntype = first_name\n)\n)\nVisit_Date\n\t\t\t("
    put(exported, text.replace("Visit_Date\n\t\t\t(", name, 1))
    mail = ("Workflow step that uses the field", "schedule 'Before a visit' (Visits)")
    for form, field in (("Visits", "Visit_Date"), ("Visits", "Contact"), ("Customers", "Full_Name")):  # fmt: skip
        f = found(run(exported, "delete_field", form, field))
        assert mail in f and "Dear" not in str(f[mail].evidence), (form, field)
    assert mail in found(run(exported, "delete_form", "Customers"))


def test_a_step_that_sets_an_option(exported):
    changed(exported, "hide Discount,Priority;", 'hide Discount,Priority;\nset_values\n(\nStatus = "Waiting"\n)')  # fmt: skip
    this = ("Workflow step that uses the field", "workflow 'Form rules' (Orders)")
    assert found(run(exported, "delete_field", "Orders", "Status"))[this].severity == "high"
    assert found(run(exported, "remove_picklist_value", "Orders", "Status", value="Waiting"))[this].severity == "high"  # fmt: skip
    assert this not in found(run(exported, "remove_picklist_value", "Orders", "Status", value="Done"))  # fmt: skip


def test_an_option_that_is_only_near_the_field_is_still_shown(exported):
    """A layout nobody has seen yet must not hide a reference."""
    flow = 'Flow as "Order flow"\n{\ntype = blueprint\nform = Orders\nfield = Status\nstages = {"New","Waiting"}\n}\n'  # fmt: skip
    changed(exported, "\t\tschedule\n\t\t{\n", "\t\tblueprint\n\t\t{\n" + flow + "\t\t}\n\t\tschedule\n\t\t{\n")  # fmt: skip
    this = ("Option next to the field", "blueprint 'Order flow' (Orders)")
    assert found(run(exported, "remove_picklist_value", "Orders", "Status", value="Waiting"))[this].severity == "medium"  # fmt: skip
    assert this not in found(run(exported, "remove_picklist_value", "Orders", "Status", value="Done"))  # fmt: skip


def test_switching_off_a_button_shows_the_report_that_has_it(exported):
    r = service.run(exported, ChangeIntent(kind="deactivate_workflow", creator_app=APP, workflow="Close order", sources=["r:1"]))  # fmt: skip
    assert ("Button in a report", "report 'All Orders' (Orders)") in found(r)


def test_only_the_script_that_calls_the_api_is_shown(exported):
    call = 'r = zoho.creator.getRecords("acme","service-desk","All_Orders","",1,10,"c");\nx = r.get("Items");\n'  # fmt: skip
    changed(exported, "newOrder = insert", call + "newOrder = insert")
    f = found(run(exported, "delete_field", "Orders", "Items"))
    (hit,) = [x for (what, _), x in f.items() if what == "Code that uses it through the API"]
    assert "Reorder after a visit" in hit.where and len(hit.evidence) == 1, hit
    assert hit.evidence[0].endswith('x = r.get("Items");')


# ---------------------------------------------------------------- options


def test_removing_an_option(exported):
    r = run(exported, "remove_picklist_value", "Orders", "Status", value="waiting")
    f = found(r)
    assert f["Report condition", "report 'Waiting Orders' (Orders)"].severity == "high"
    assert f["Script", "workflow 'Tell the customer' (Orders)"].severity == "high"
    assert f["Script", "schedule 'Remind' [inactive]"].severity == "low"
    assert f["Script that uses the field", "function 'tools.closeOrder'"].severity == "low"
    assert not any("Visit" in w and "Reorder" not in w for w in wheres(r))
    assert ("Report condition", "report 'All Orders' (Orders)") not in f  # it compares with "Done"


def test_an_option_that_two_fields_have_is_asked_back(exported):
    r = run(exported, "remove_picklist_value", "Customers", value="Platinum")
    assert isinstance(r, Unresolved) and "Platinum" in r.question_for_client


# ---------------------------------------------------------------- forms, reports, workflows


def test_deleting_a_form_shows_every_form_that_depends_on_it(exported):
    f = found(run(exported, "delete_form", "Customers"))
    assert f["Lookup or subform in another form", "field Orders.Customer"].severity == "high"
    assert f["Report on the form", "report 'Customers' (Customers)"].severity == "high"
    assert ("Script", "workflow 'Tell the customer' (Orders)") in f  # input.Customer.Email
    orders = found(run(exported, "delete_form", "Orders"))
    assert orders["Workflow of the form", "workflow 'Set total' (Orders)"].severity == "medium"
    assert orders["Script", "workflow 'Reorder after a visit' (Visits)"].severity == "high"
    assert orders["Lookup or subform in another form", "field Visits.Order"].severity == "high"


def test_deleting_a_report_finds_what_opens_it(exported):
    r = service.run(exported, ChangeIntent(kind="delete_report", creator_app=APP, report="Waiting Orders", sources=["r:1"]))  # fmt: skip
    f = found(r)
    assert f["Script", "button 'Close order' (Orders)"].severity == "high"
    assert ("Page", "page 'Dashboard'") in f


def test_switching_off_a_workflow_shows_what_it_ran_and_what_reads_its_values(exported):
    r = service.run(exported, ChangeIntent(kind="deactivate_workflow", creator_app=APP, workflow="Reorder after a visit", sources=["r:1"]))  # fmt: skip
    f = found(r)
    assert ("Function it runs", "function 'tools.closeOrder'") in f
    assert ("Reads what the workflow writes", "report 'Waiting Orders' (Orders)") in f


# ---------------------------------------------------------------- honesty and privacy


def test_without_an_export_nothing_is_called_complete(suite, project_with_connection):  # noqa: F811
    r = service.run(project_with_connection, ChangeIntent(
        kind="delete_field", creator_app="viewings", module="Viewing", field="Property_Name", sources=["r:1"]))  # fmt: skip
    assert not r.complete and "Not every area could be read" in r.headline
    missing = next(s for s in r.checked if s.status != "checked")
    assert "Export" in missing.detail and ".ds" in missing.detail


@pytest.fixture
def project_with_connection(suite):  # noqa: F811
    connection("creator", "creator", "acme")
    p = create_project("Acme", "Linked")
    (p.requirements_dir / "r.md").write_text("- Change the viewing form.\n", "utf-8")
    assert cli.main(["project", "link", p.slug, "--app", "creator"]) == 0
    return open_project(p.slug)


def test_an_export_older_than_the_app_is_noticed(suite, project_with_connection):  # noqa: F811
    ds = 'application "Viewings"\n{\n forms\n {\n  form Viewing\n  {\n   Property_Name\n   (\n    type = text\n   )\n   actions\n   {\n   }\n  }\n }\n}\n'  # fmt: skip
    put(project_with_connection, ds, "viewings.ds")
    r = service.run(project_with_connection, ChangeIntent(
        kind="delete_field", creator_app="viewings", module="Viewing", field="Property", sources=["r:1"]))  # fmt: skip
    assert not r.complete
    assert any("Viewing_Date" in (s.detail or "") and "Export the app again" in s.detail for s in r.checked)  # fmt: skip


def test_lookups_are_found_from_the_connection_alone(suite, project_with_connection):  # noqa: F811
    fake: FakeCreator = suite.creator
    fake.apps["viewings"]["forms"]["Feedback"] = [
        {"link_name": "About", "display_name": "About", "type": 12, "is_lookup_field": True, "ref_form": "Viewing", "ref_application": "viewings", "mandatory": False}]  # fmt: skip
    fake.apps["other"] = {"name": "Other", "reports": [], "forms": {"Log": [
        {"link_name": "Seen", "display_name": "Seen", "type": 12, "is_lookup_field": True, "ref_form": "Viewing", "ref_application": "viewings", "mandatory": False}]}}  # fmt: skip
    r = service.run(project_with_connection, ChangeIntent(kind="delete_form", creator_app="Viewings", module="Viewing", sources=["r:1"]))  # fmt: skip
    assert {"field Feedback.About", "field Log.Seen in the app 'Other'"} <= wheres(r, "high")


def test_a_broken_export_is_reported(exported):
    put(exported, SERVICE_DS[: SERVICE_DS.index("workflow\n\t\t{")])
    r = run(exported, "delete_field", "Orders", "Status")
    assert not r.complete and any("brackets" in (s.detail or "") for s in r.checked)


def test_the_newest_export_of_an_app_counts(exported):
    old = put(exported, SERVICE_DS.replace("Status == \"Waiting\"", "Status == \"New\""), "a-old.ds")  # fmt: skip
    os.utime(old, (1_700_000_000, 1_700_000_000))
    r = run(exported, "remove_picklist_value", "Orders", "Status", value="Waiting")
    assert "report 'Waiting Orders' (Orders)" in wheres(r)
    assert any("a-old.ds" in n for n in r.notes)


def test_a_comment_over_several_lines_is_not_a_reference(exported):
    comment = "/*\n old: input.Support_Mail = 1;\n*/\n"
    put(exported, SERVICE_DS.replace("newOrder = insert", comment + "newOrder = insert"))
    assert run(exported, "delete_field", "Settings", "Support_Mail").findings == []


def test_names_that_fit_nothing_are_asked_back(exported):
    r = run(exported, "delete_field", "Orders", "State")
    assert isinstance(r, Unresolved) and "Status" in str(r.candidates)
    r = service.run(exported, ChangeIntent(kind="delete_form", creator_app="Helpdesk", module="Orders", sources=["r:1"]))  # fmt: skip
    assert isinstance(r, Unresolved) and "Service Desk" in str(r.candidates)
    with pytest.raises(LookupError, match="copilot connect-app creator"):
        empty = create_project("Acme", "Empty")
        (empty.requirements_dir / "r.md").write_text("- Remove a form.\n", "utf-8")
        service.run(empty, ChangeIntent(kind="delete_form", creator_app="X", module="Y", sources=["r:1"]))  # fmt: skip


def test_text_in_scripts_and_pages_stays_on_the_machine(exported):
    for r in (run(exported, "delete_field", "Orders", "Status"), run(exported, "delete_field", "Customers", "Email"),
              run(exported, "delete_form", "Orders")):  # fmt: skip
        text = r.model_dump_json() + render_impact_md(r)
        assert "Haddad" not in text and "client.test" not in text and 'waiting"' not in text


def test_the_input_is_checked():
    with pytest.raises(ValueError, match="creator_app"):
        ChangeIntent(kind="delete_form", module="Orders", sources=["r:1"])
    with pytest.raises(ValueError, match="does not use: field"):
        ChangeIntent(kind="delete_form", creator_app="A", module="Orders", field="x", sources=["r:1"])  # fmt: skip


# ---------------------------------------------------------------- code in other apps


def test_a_crm_function_that_fills_the_form_is_found(suite, project_with_connection):  # noqa: F811
    connection("books", "books", "600001")
    p = create_project("Acme", "Both", production_org="live")
    (p.requirements_dir / "r.md").write_text("- Change the viewing form.\n", "utf-8")
    assert cli.main(["project", "link", p.slug, "--app", "books", "--app", "creator"]) == 0
    p = open_project(p.slug)
    change = {"creator_app": "viewings", "module": "Viewing", "sources": ["r:1"]}
    f = found(service.run(p, ChangeIntent(kind="delete_field", field="Property_Name", **change)))
    assert f["Code that uses it through the API", "CRM function 'push_invoice'"].severity == "high"
    f = found(service.run(p, ChangeIntent(kind="delete_form", **change)))
    assert f["Code that uses it through the API", "CRM function 'push_invoice'"].severity == "high"
    f = found(service.run(p, ChangeIntent(kind="require_field", field="Deal", **change)))
    assert f["Code that adds records through the API without the field", "CRM function 'push_invoice'"]  # fmt: skip


def test_an_unreadable_crm_is_not_hidden(suite, exported):  # noqa: F811
    exported.info.production_org = "live"
    suite.crm.handle = lambda q: httpx.Response(500, json={"code": "INTERNAL_ERROR"})
    r = run(exported, "delete_field", "Orders", "Status")
    assert not r.complete and any(s.area == "CRM functions" and s.status == "failed" for s in r.checked)  # fmt: skip


# ---------------------------------------------------------------- commands, tools and plans


def test_command_line(exported, capsys):
    args = ["impact", exported.slug, "--kind", "delete_form", "--creator-app", APP, "--module", "Customers", "--sources", "r:1"]  # fmt: skip
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "Delete the form Service Desk: Customers" in out and "field Orders.Customer" in out
    assert cli.main(["impact", exported.slug]) == 0  # again, without an org
    assert "Delete the form" in capsys.readouterr().out


def test_mcp_tool(exported):
    change = {"kind": "delete_field", "creator_app": APP, "module": "Orders", "field": "Status", "sources": ["r:1"]}  # fmt: skip
    out = asyncio.run(mcp.server.call_tool("analyze_impact", {"project": exported.slug, "change": change}))  # fmt: skip
    text = json.dumps(out, default=str)
    assert "Waiting Orders" in text and "Haddad" not in text


def test_a_plan_must_deal_with_the_high_findings(exported):
    def save(risks):
        ticket = {"id": "T-001", "title": "t", "description": "d", "acceptance_criteria": ["a"],
                  "estimate_hours": 1, "sources": ["r:1"]}  # fmt: skip
        plan = PlanDraft.model_validate({"summary": "s", "items": [], "tickets": [ticket], "accepted_risks": risks})  # fmt: skip
        units = load_units(exported.requirements_dir)
        return store.save_plan(exported, plan, units, OrgMetadata(available=False))

    high = [f.id for f in run(exported, "delete_form", "Customers").high()]
    with pytest.raises(store.PlanRejectedError) as e:
        save([])
    assert {i.ref for i in e.value.issues if i.level == "error"} == set(high) and high
    assert save([{"finding_id": h, "reason": "the client replaces this form"} for h in high]).version == 1  # fmt: skip
