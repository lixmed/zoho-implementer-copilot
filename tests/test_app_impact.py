"""What breaks when something changes in Books, Inventory, People, Desk or any other connected app,
and what a change anywhere means for the integrations of the plan."""

import asyncio
import json

import human
import pytest
from test_any_app import item
from test_apps import connection, suite  # noqa: F401  (a fixture)
from test_integration_lines import connected

from copilot import cli
from copilot.apps import service as linked
from copilot.apps import setup
from copilot.deluge import handoff
from copilot.impact import collect, service
from copilot.impact.render import render_impact_md
from copilot.impact.schema import ChangeIntent, FunctionSource, SourceStatus, Unresolved
from copilot.mcp_server import server as mcp
from copilot.planner import store
from copilot.planner.schema import PlanDraft
from copilot.planner.validate import OrgMetadata
from copilot.projects.requirements import load_units
from copilot.projects.workspace import create_project, open_project

REQS = "- Make the PO number required on invoices.\n- When a deal is won, make the invoice.\n"
PUSH = """string standalone.push_invoice_core(String record_id)
{
	deal = zoho.crm.getRecordById("Deals", record_id.toLong());
	data = Map();
	data.put("customer_id", deal.get("Books_Id"));
	data.put("reference_number", deal.get("Deal_Name"));
	data.put("custom_fields", {{"label":"Deal","value":record_id}});
	zoho.books.createRecord("invoices", "600001", data, "books_conn");
	return "Omar Haddad";
}
"""
CHECK = """number = invoice.get("cf_po_number");
if(invoice.get("cf_state") == "Approved")
{
	info "for Omar Haddad";
}
"""
HIRE = """void hire(String id)
{
	employee = zoho.people.getRecordByID("employee", id.toLong());
	zoho.crm.createRecord("Contacts", {"Last_Name":employee.get("EmailID")}, Map(), "crm_conn");
}
"""


def rows(*fields):
    return [{"link_name": n, "display_name": label, "type": "Text", "mandatory": False} for n, label in fields]  # fmt: skip


def books():
    def custom(fid, label, api, **more):
        return {"field_id": fid, "label": label, "api_name": api, "data_type": "string"} | more

    return connected("books", fields={
        "invoice": [custom("71", "PO Number", "cf_po_number"), custom("72", "Deal", "cf_deal"),
                    custom("73", "State", "cf_state", data_type="dropdown", options=["Draft", "Approved"])],
        "contact": [custom("74", "PO Number", "cf_po_number")], "item": []},
        modules=[{"module_api_name": "cm_listing", "module_name": "Listings", "is_active": True}],
        workflows=[{"workflow_id": "1", "workflow_name": "Big invoices", "entity": "invoice", "is_active": True},
                   {"workflow_id": "2", "workflow_name": "New contact", "entity": "contact", "is_active": True}],
        webhooks=[{"webhook_id": "3", "webhook_name": "Tell the shop", "entity": "invoice", "host": "shop.test"}],
        functions=[FunctionSource(id="books:9", api_name="check_state", category="Books function on invoice", code=CHECK, where="invoice"),
                   FunctionSource(id="books:8", api_name="old_contacts", category="Books function on contact", code='info contact.get("cf_po_number");', where="contact")],
        sources=[SourceStatus(area=a, status="checked", count=3) for a in ("Books custom fields", "Books functions", "Books workflows")])  # fmt: skip


def people():
    forms = {
        "employee": {"name": "Employee", "custom": False, "fields": [
            *rows(("FirstName", "First Name"), ("EmailID", "Email address")),
            {"link_name": "Reporting_To", "display_name": "Reporting To", "type": "Lookup", "mandatory": False, "lookup": "P_Employee.EmployeeID"}]},
        "Asset": {"name": "Asset", "custom": True, "fields": [
            *rows(("Serial", "Serial number"), ("State", "State")),
            {"link_name": "Holder", "display_name": "Holder", "type": "Lookup", "mandatory": False, "lookup": "P_Employee.EmailID"}]},
        "Repair": {"name": "Repair", "custom": True, "fields": [
            {"link_name": "Which", "display_name": "Which asset", "type": "Lookup", "mandatory": False, "lookup": "Asset.Serial"}]},
    }  # fmt: skip
    return connected("people", "1", forms=forms, sources=[SourceStatus(area="People forms", status="checked", count=3)])  # fmt: skip


def stock():
    forms = {m: {"name": m, "custom": False, "fields": rows(("cf_color", "Color")) if m == "item" else []}
             for m in ("salesorder", "contact", "item", "invoice")}  # fmt: skip
    return connected("inventory", forms=forms, sources=[SourceStatus(area="Zoho Inventory fields", status="checked", count=4)])  # fmt: skip


def desk():
    fields = rows(("subject", "Subject"), ("cf_deal_id", "Deal id"), ("priority", "Priority"))
    return connected("desk", "77", forms={"tickets": {"name": "tickets", "custom": False, "fields": fields}},
                     sources=[SourceStatus(area="Zoho Desk fields", status="checked", count=1)])  # fmt: skip


def world(*setups):
    setups = list(setups or (books(), people(), stock(), desk()))
    return linked.ProjectApps(setups=setups, sources=[s for x in setups for s in x.sources], not_checked=[linked.BUILT_IN])  # fmt: skip


def crm(**code):
    functions = [FunctionSource(id=n, api_name=n, category="standalone", code=c) for n, c in code.items()]  # fmt: skip
    return collect.OrgWide(functions=functions, sources=[SourceStatus(area="Deluge functions", status="checked", count=len(code))])  # fmt: skip


@pytest.fixture
def p(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "p"))
    mcp._app_setups.clear()
    out = create_project("Acme", "Links")
    (out.requirements_dir / "r.md").write_text(REQS, "utf-8")
    return out


def run(p, kind, app, module, field=None, apps=None, code=None, **more):
    intent = ChangeIntent(kind=kind, app=app, module=module, field=field, sources=["r:1"], **more)
    wide = crm(push_invoice_core=PUSH) if code is None else crm(**code)
    return service.run(p, intent, org_wide=wide, apps=apps or world())


def found(report) -> dict[tuple[str, str], object]:
    assert not isinstance(report, Unresolved), report
    return {(f.what, f.where): f for f in report.findings}


def save(p, *items, risks=(), sign=False):
    used = {s for i in items for s in i["sources"]}
    left = [{"unit_id": u, "reason": "handled later"} for u in ("r:1", "r:2") if u not in used]
    draft = {"summary": "s", "items": list(items), "out_of_scope": left, "accepted_risks": list(risks)}  # fmt: skip
    units = load_units(p.requirements_dir)
    saved = store.save_plan(p, PlanDraft.model_validate(draft), units, OrgMetadata(available=False))
    if sign:
        human.approve(p, saved.version)
    return saved


def integration(id_="P-001", **change):
    base = {
        "title": "Won deals become invoices", "source_app": "crm", "source_where": "Deals", "event": "the stage becomes Won",
        "target_app": "books", "target_where": "invoice", "function": "push_invoice", "connection": "books_conn", "store_id_in": "Invoice_Id",
        "mapping": [{"target": "customer_id", "source": "Account_Name.Email", "find": {"where": "contact", "by": "email", "if_missing": "create",
                                                                                      "new_fields": [{"target": "contact_name", "source": "Account_Name.name"}]}},
                    {"target": "cf_po_number", "source": "PO_Number"}, {"target": "cf_state", "constant": "Draft"}],
        "lines": {"source": "Items_Sold", "target": "line_items", "mapping": [
            {"target": "item_id", "source": "Product.name", "find": {"where": "item", "by": "name"}}, {"target": "quantity", "source": "Pieces"}]},
    }  # fmt: skip
    out = item("integration", id_, 2, **(base | change))
    return out | {"sources": ["r:2"]}


def helpers(name="push_invoice", link="books_conn", creator=None):
    code = item("function", "P-002", 2, name=name, category="automation", purpose="x", connections=[link])  # fmt: skip
    if creator:
        code = item("app_function", "P-002", 2, app="creator", name=name, where=creator, purpose="x", runs_when="x", connections=[link])  # fmt: skip
    out = [code,
           item("connection", "P-003", 2, service="Zoho Books", connection_name="Books", link_name=link,
                scopes=[{"scope": "ZohoBooks.invoices.CREATE", "reason": "create"}])]  # fmt: skip
    return [i | {"sources": ["r:2"]} for i in out]


INTEGRATION = "integration P-001 'Won deals become invoices' (CRM Deals to Books invoice, code in 'push_invoice', plan v1, not approved)"  # fmt: skip


# ---------------------------------------------------------------- Books


def test_a_new_required_field_finds_the_code_that_leaves_it_empty(p):
    r = run(p, "require_field", "books", "Invoices", "PO Number")
    assert r.target.label == "Zoho Books: invoice.cf_po_number" and r.complete
    f = found(r)["Code that adds records without the field", "CRM function 'push_invoice_core'"]
    assert f.severity == "high" and f.evidence == ['line 8: zoho.books.createRecord("invoices", "…", data, "…");']  # fmt: skip
    # it fills this one: Books takes the label, the id or the API name of a custom field
    for name in ("Deal", "cf_deal", "72"):
        assert found(run(p, "require_field", "books", "invoice", name)) == {}


@pytest.mark.parametrize("filled", ['{"label":"PO Number","value":1}', '{"customfield_id":"71","value":1}', '{"api_name":"cf_po_number","value":1}'])  # fmt: skip
def test_every_way_to_name_a_custom_field_counts(p, filled):
    code = PUSH.replace('{"label":"Deal","value":record_id}', filled)
    assert found(run(p, "require_field", "books", "invoice", "PO Number", code={"push": code})) == {}  # fmt: skip
    f = found(run(p, "delete_field", "books", "invoice", "PO Number", code={"push": code}))
    assert f["Code in another app that uses it", "CRM function 'push'"].severity == "high"


def test_renaming_is_harmless_unless_code_uses_the_label(p):
    f = found(run(p, "rename_field", "books", "invoice", "Deal", new_name="Deal number"))
    assert f["Code that finds the field by its label", "CRM function 'push_invoice_core'"].severity == "high"  # fmt: skip
    code = {"push": PUSH.replace('"label":"Deal"', '"api_name":"cf_deal"')}
    f = found(run(p, "rename_field", "books", "invoice", "Deal", new_name="Deal number", code=code))
    assert f["Code in another app that uses it", "CRM function 'push'"].severity == "low"


@pytest.mark.parametrize(("call", "adds"), [
    ('invokeurl [ url :"https://www.zohoapis.com/books/v3/invoices?organization_id=1" type :POST parameters:data.toString() connection:"b" ];', True),
    ('invokeurl [ url :"https://www.zohoapis.com/books/v3/invoices?organization_id=1" type :GET connection:"b" ];', False),
    ('invokeurl [ url :"https://www.zohoapis.com/books/v3/invoices/55?organization_id=1" type :PUT parameters:data.toString() connection:"b" ];', False),
    ('postUrl("https://www.zohoapis.com/books/v3/invoices?organization_id=1", data);', True),
])  # fmt: skip
def test_calls_by_url_that_make_records(p, call, adds):
    f = found(run(p, "require_field", "books", "invoice", "PO Number", code={"by_url": f"data = Map();\n{call}"}))  # fmt: skip
    assert (("Code that adds records without the field", "CRM function 'by_url'") in f) == adds


def test_functions_inside_books_are_found(p):
    r = run(p, "delete_field", "books", "invoice", "PO Number")
    f = found(r)
    assert f["Function inside the app", "Books function 'check_state' (invoice)"].severity == "high"
    # the same name on contacts is another field
    assert not any("old_contacts" in where for _, where in f)
    # push_invoice_core makes invoices, but this name is not in it
    assert f["Code in another app that uses the module", "CRM function 'push_invoice_core'"].severity == "low"  # fmt: skip


def test_an_option_of_a_books_field(p):
    r = run(p, "remove_picklist_value", "books", "invoice", value="approved")
    assert r.target.label == "Zoho Books: invoice.cf_state = Approved"
    assert found(r)["Function inside the app", "Books function 'check_state' (invoice)"].severity == "high"  # fmt: skip
    other = found(run(p, "remove_picklist_value", "books", "invoice", "State", value="Draft"))
    assert other["Function that uses the field", "Books function 'check_state' (invoice)"].severity == "low"  # fmt: skip


def test_what_the_api_only_names_is_a_list_to_look_at(p):
    r = run(p, "delete_field", "books", "invoice", "PO Number")
    by_hand = {n.area: n.why for n in r.not_checked}
    assert "only their names" in by_hand["Books workflows on invoice: 'Big invoices'"]
    assert "Books webhooks on invoice: 'Tell the shop'" in by_hand
    assert "New contact" not in str(by_hand) and any("Built-in links" in a for a in by_hand)


def test_fields_that_books_comes_with(p):
    r = run(p, "delete_field", "books", "invoice", "Reference Number")
    assert r.target.label == "Zoho Books: invoice.reference_number"
    assert found(r)["Code in another app that uses it", "CRM function 'push_invoice_core'"]
    assert any("comes with" in n for n in r.notes)


def test_a_custom_module(p):
    code = {"list_it": 'zoho.books.createRecord("cm_listing", "600001", {"record_name":"x"}, "books_conn");'}  # fmt: skip
    r = run(p, "delete_form", "books", "Listings", code=code)
    assert r.target.label == "Zoho Books: cm_listing"
    assert found(r)["Code in another app that uses it", "CRM function 'list_it'"].severity == "high"


# ---------------------------------------------------------------- other apps


def test_inventory_uses_the_names_people_know(p):
    code = {"ship": 'zoho.inventory.createRecord("SalesOrders", "12", {"customer_id":"5"}, "inv_conn");\n'
                    'invokeurl [ url :"https://www.zohoapis.com/inventory/v1/items?organization_id=12" type :GET connection:"inv_conn" ];'}  # fmt: skip
    r = run(p, "require_field", "inventory", "Sales Orders", "reference_number", code=code)
    assert r.target.module == "salesorder"
    assert found(r)["Code that adds records without the field", "CRM function 'ship'"].severity == "high"  # fmt: skip
    r = run(p, "delete_field", "inventory", "items", "Color", code=code)
    assert found(r)["Code in another app that uses the module", "CRM function 'ship'"].severity == "low"  # fmt: skip


def test_people_forms_that_point_to_each_other(p):
    f = found(run(p, "delete_form", "people", "Asset", code={}))
    assert f["Lookup in another form", "field Repair.Which"].severity == "high"
    f = found(run(p, "delete_field", "people", "Employee", "Email address", code={}))
    assert f["Lookup that shows the field", "field Asset.Holder"].severity == "high"
    assert not any("Reporting_To" in where for _, where in f)  # shows the employee id


def test_options_that_are_not_read_are_taken_as_written(p):
    code = {"scrap": 'zoho.people.create("Asset", {"State":"Broken"}, "people_conn");'}
    r = run(p, "remove_picklist_value", "people", "Asset", "State", value="Broken", code=code)
    assert found(r)["Code in another app that uses it", "CRM function 'scrap'"].severity == "high"
    assert any("taken as written" in n for n in r.notes)
    r = run(p, "remove_picklist_value", "people", "Asset", value="Broken")
    assert isinstance(r, Unresolved) and "Which field" in r.question_for_client


def test_an_app_that_only_has_a_profile(p):
    code = {"ticket": 'zoho.desk.create("77", "tickets", {"subject":"x"}, "desk_conn");'}
    f = found(run(p, "require_field", "desk", "tickets", "Priority", code=code))
    assert f["Code that adds records without the field", "CRM function 'ticket'"].severity == "high"
    assert found(run(p, "require_field", "desk", "tickets", "Subject", code=code)) == {}


def test_names_that_fit_nothing_are_asked_back(p):
    r = run(p, "delete_field", "books", "invoice", "PO Numbers")
    assert isinstance(r, Unresolved) and "PO Number" in r.question_for_client
    assert "Zoho Books" in run(p, "delete_field", "books", "Tickets", "x").question_for_client
    with pytest.raises(LookupError, match="no profile for the app"):
        run(p, "delete_field", "nonsense", "x", "y")


def test_without_a_connection_nothing_is_called_complete(p):
    r = run(p, "delete_field", "books", "invoices", "cf_deal", apps=world(people()))
    assert not r.complete and any("connect-app books" in (s.detail or "") for s in r.checked)
    assert any("taken as written" in n for n in r.notes)
    r = run(p, "delete_field", "desk", "tickets", "cf_x", apps=world(people()), code={})
    assert not r.complete and r.headline.startswith("No references found in the areas checked.")


def test_no_text_from_code_gets_out(p):
    save(p, integration(), *helpers())
    r = run(p, "delete_field", "books", "invoice", "State")
    text = render_impact_md(r) + r.model_dump_json()
    assert "Haddad" not in text and "check_state" in text


def test_the_input_is_checked():
    base = {"module": "invoice", "field": "x", "sources": ["r:1"]}
    assert ChangeIntent(kind="delete_field", app="crm", **base).app is None
    with pytest.raises(ValueError, match="creator_app"):
        ChangeIntent(kind="delete_field", app="creator", **base)
    with pytest.raises(ValueError, match="one of"):
        ChangeIntent(kind="delete_field", app="books", creator_app="A", **base)
    with pytest.raises(ValueError, match="names of its workflows"):
        ChangeIntent(kind="deactivate_workflow", app="books", workflow="x", sources=["r:1"])
    with pytest.raises(ValueError, match="delete_form needs"):
        ChangeIntent(kind="delete_form", module="Deals", sources=["r:1"])


# ---------------------------------------------------------------- integrations of the plan


def plan_finding(report, what="Integration in the plan"):
    rows = [f for f in report.findings if f.node.startswith("plan:") and f.what == what]
    assert len(rows) == 1, [(f.what, f.where) for f in report.findings]
    return rows[0]


def test_an_integration_that_fills_the_field(p):
    save(p, integration(), *helpers())
    f = plan_finding(run(p, "delete_field", "books", "invoice", "PO Number", code={}))
    assert f.where == INTEGRATION and f.severity == "high" and f.confidence == "exact"
    assert f.evidence == ["fills cf_po_number from PO_Number"]
    # the module of the change matters, not only the name
    assert not any(f.node.startswith("plan:") for f in run(p, "delete_field", "books", "contact", "PO Number", code={}).findings)  # fmt: skip


@pytest.mark.parametrize(("module", "field", "says"), [
    ("contact", "email", "finds the contact by email"), ("contact", "contact_name", "fills contact_name of a new contact from Account_Name.name"),
    ("item", "name", "finds the item by name"), ("invoice", "line_items", "fills line_items from the lines in Items_Sold"),
])  # fmt: skip
def test_looked_up_records_and_lines_count_too(p, module, field, says):
    save(p, integration(), *helpers())
    assert plan_finding(run(p, "delete_field", "books", module, field, code={})).evidence == [says]


def test_required_fields_an_integration_does_not_fill(p):
    save(p, integration(), *helpers())
    what = "Integration that creates records without the field"
    f = plan_finding(run(p, "require_field", "books", "invoice", "Deal", code={}), what)
    assert f.severity == "high" and f.evidence == ["creates an invoice without cf_deal"]
    f = plan_finding(run(p, "require_field", "books", "contact", "PO Number", code={}), what)
    assert f.evidence == ["creates a contact without cf_po_number"]
    # it fills this one, and it never creates items
    for module, name in (("invoice", "PO Number"), ("item", "name")):
        assert found(run(p, "require_field", "books", module, name, code={})) == {}
    save(p, integration(target_where="contact", action="update", match_by="email", lines=None, store_id_in=None,
                        mapping=[{"target": "email", "source": "Email"}]), *helpers())  # fmt: skip
    assert found(run(p, "require_field", "books", "contact", "PO Number", code={})) == {}


def test_an_option_an_integration_writes(p):
    save(p, integration(), *helpers())
    f = plan_finding(run(p, "remove_picklist_value", "books", "invoice", "State", value="Draft", code={}), "Integration that writes the option")  # fmt: skip
    assert f.severity == "high" and f.evidence == ['fills cf_state with "Draft"']
    other = run(p, "remove_picklist_value", "books", "invoice", "State", value="Approved", code={})
    assert not any(f.node.startswith("plan:") for f in other.findings)


def test_deleting_a_module_an_integration_uses(p):
    save(p, integration(target_where="cm_listing", lines=None, mapping=[{"target": "record_name", "source": "Deal_Name"}]), *helpers())  # fmt: skip
    f = plan_finding(run(p, "delete_form", "books", "Listings", code={}))
    assert f.severity == "high" and f.evidence == ["creates records in cm_listing"]


def test_what_was_approved_and_what_is_planned_both_count(p):
    save(p, integration(), *helpers(), sign=True)
    assert "plan v1)" in plan_finding(run(p, "delete_field", "books", "invoice", "PO Number", code={})).where  # fmt: skip
    # a newer draft without it: what was approved may be running
    other = integration("P-009", title="Other", mapping=[{"target": "reference_number", "source": "Deal_Name"}], lines=None)  # fmt: skip
    save(p, other, *helpers())
    assert "plan v1)" in plan_finding(run(p, "delete_field", "books", "invoice", "PO Number", code={})).where  # fmt: skip
    f = plan_finding(run(p, "delete_field", "books", "invoice", "reference_number", code={}))
    assert "'Other'" in f.where and "plan v2, not approved" in f.where


def test_a_change_in_crm_finds_the_integrations(suite, tmp_path):  # noqa: F811
    p = create_project("Acme", "Crm", production_org="live")
    (p.requirements_dir / "r.md").write_text(REQS, "utf-8")
    save(p, integration(mapping=[{"target": "reference_number", "source": "Deal_Name"}, {"target": "notes", "source": "Stage"}],
                        lines=None, store_id_in="Books_Id", event="the stage becomes Negotiation"), *helpers())  # fmt: skip
    from copilot.orgs.session import open_read_client

    org, reader = open_read_client("live")

    def change(kind, field, **more):
        return service.run(p, ChangeIntent(kind=kind, module="Deals", field=field, sources=["r:1"], **more), org, reader)  # fmt: skip

    r = change("delete_field", "Stage")
    assert plan_finding(r).evidence == ["fills notes from Stage"]
    r = change("remove_picklist_value", "Stage", value="Negotiation")
    assert plan_finding(r, "Integration that may start with it").severity == "medium"
    assert plan_finding(r, "Integration that copies the option").severity == "low"


def test_a_change_in_creator_finds_the_integrations(p):
    order = {"Order": {"name": "Order", "fields": [{"link_name": "Total", "display_name": "Total", "type": "decimal", "mandatory": False},
                                                    {"link_name": "Buyer", "display_name": "Buyer", "type": "dropdown", "is_lookup_field": True, "ref_form": "Customer"}]},
             "Customer": {"name": "Customer", "fields": [{"link_name": "Mail", "display_name": "Mail", "type": "email", "mandatory": False}]}}  # fmt: skip
    shop = connected("creator", "acme", apps={"shop": {"name": "Shop", "forms": order, "reports": ["All_Orders", "All_Customers"]}})  # fmt: skip
    save(p, integration(source_app="creator", source_where="shop/Order", lines=None, store_id_in=None,
                        mapping=[{"target": "adjustment", "source": "Total"},
                                 {"target": "customer_id", "source": "Buyer.Mail", "find": {"where": "contact", "by": "email"}}]), *helpers(creator="shop"))  # fmt: skip

    def change(kind, module, field=None):
        intent = ChangeIntent(kind=kind, creator_app="Shop", module=module, field=field, sources=["r:1"])  # fmt: skip
        return service.run(p, intent, org_wide=crm(), apps=world(shop))

    assert plan_finding(change("delete_field", "Order", "Total")).evidence == ["fills adjustment from Total"]  # fmt: skip
    assert plan_finding(change("delete_field", "Customer", "Mail")).evidence == ["fills customer_id from Buyer.Mail"]  # fmt: skip
    assert plan_finding(change("delete_form", "Order")).evidence == ["starts from records of shop/Order"]  # fmt: skip


# ---------------------------------------------------------------- code this project wrote for apps without an API


def test_saved_functions_of_apps_without_an_api_are_read(p):
    fn = item("app_function", "P-004", 2, app="people", name="hire", where="employee", purpose="x", runs_when="an employee is added", connections=["crm_conn"])  # fmt: skip
    save(p, fn | {"sources": ["r:2"]})
    handoff.save_function(p, "hire", HIRE, [])
    apps = linked.load(p)
    assert [f.api_name for f in apps.code_using_crm()] == ["hire"]
    assert any("saved in this project" in s.area and s.count == 1 for s in apps.sources)
    apps.setups = [people()]
    f = found(run(p, "delete_field", "people", "Employee", "Email address", apps=apps, code={}))
    assert f["Function inside the app", "People function 'hire' (employee), as saved in this project"].severity == "high"  # fmt: skip


def test_the_link_map_shows_saved_functions(suite):  # noqa: F811
    p = create_project("Acme", "Saved", production_org="live")
    (p.requirements_dir / "r.md").write_text(REQS, "utf-8")
    fn = item("app_function", "P-004", 2, app="people", name="hire", where="employee", purpose="x", runs_when="an employee is added", connections=["crm_conn"])  # fmt: skip
    save(p, fn | {"sources": ["r:2"]})
    handoff.save_function(p, "hire", HIRE, [])
    from copilot.orgs.session import open_read_client

    links = linked.link_report(p, open_read_client("live")[1]).links
    (x,) = [x for x in links if x.own == "People"]
    assert x.source == "People function 'hire' (employee), as saved in this project"
    assert (x.app, x.target, x.started_by) == ("CRM", "Contacts", ["an employee is added"])


# ---------------------------------------------------------------- commands, tools and plans


@pytest.fixture
def real(suite):  # noqa: F811
    connection("books", "books", "600001")
    p = create_project("Acme", "Real", production_org="live")
    (p.requirements_dir / "r.md").write_text(REQS, "utf-8")
    assert cli.main(["project", "link", p.slug, "--app", "books"]) == 0
    suite.books.fields["invoice"].append({"field_id": "f2", "label": "PO Number", "api_name": "cf_po_number", "data_type": "string"})  # fmt: skip
    return open_project(p.slug)


def test_command_line(real, capsys):
    args = ["impact", real.slug, "--app", "books", "--kind", "require_field", "--module", "Invoices", "--field", "PO Number", "--sources", "r:1"]  # fmt: skip
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "Make Zoho Books: invoice.cf_po_number required" in out and "CRM function 'push_invoice'" in out  # fmt: skip
    assert cli.main(["impact", real.slug]) == 0  # the same again
    assert "cf_po_number" in capsys.readouterr().out


def test_mcp_tool(real):
    change = {"kind": "delete_field", "app": "books", "module": "invoice", "field": "Deal", "sources": ["r:1"]}  # fmt: skip
    out = json.dumps(asyncio.run(mcp.server.call_tool("analyze_impact", {"project": real.slug, "change": change})), default=str)  # fmt: skip
    assert "check_deal" in out and "push_invoice" in out and "Haddad" not in out


def test_a_plan_must_deal_with_it(real):
    intent = ChangeIntent(kind="require_field", app="books", module="invoice", field="PO Number", sources=["r:1"])  # fmt: skip
    high = [f.id for f in service.run(real, intent).high()]
    ask = {"id": "T-001", "title": "t", "description": "d", "acceptance_criteria": ["a"], "estimate_hours": 1, "sources": ["r:1"]}  # fmt: skip
    draft = {"summary": "s", "items": [], "tickets": [ask], "out_of_scope": [{"unit_id": "r:2", "reason": "later"}]}  # fmt: skip
    units = load_units(real.requirements_dir)
    with pytest.raises(store.PlanRejectedError) as e:
        store.save_plan(real, PlanDraft.model_validate(draft), units, OrgMetadata(available=False))
    assert high and {i.ref for i in e.value.issues if i.level == "error"} == set(high)
    ask["addresses"] = high
    assert store.save_plan(real, PlanDraft.model_validate(draft), units, OrgMetadata(available=False))  # fmt: skip


def test_the_setup_of_the_connection_is_enough_for_books(real):
    s = setup.load(*__import__("copilot.apps.connection", fromlist=["open_app"]).open_app("books"))
    assert {f["label"] for f in s.fields["invoice"]} == {"Deal", "PO Number"}
