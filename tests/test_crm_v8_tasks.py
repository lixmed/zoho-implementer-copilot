"""Zoho's newer tasks are written zoho.crm.v8.updateRecord(...). Code that uses them has to be
seen by everything that reads Deluge, first of all by the list of what a test run would do."""

import pytest

from copilot.apps import links
from copilot.deluge import orgcode
from copilot.deluge.checks import FieldCatalog, check_deluge
from copilot.impact.code_refs import Code
from copilot.impact.resolve import ModuleNames
from copilot.impact.schema import FunctionSource, Target
from copilot.planner.schema import FunctionItem

CATALOG = FieldCatalog({"Deals": {"Stage"}, "Tasks": {"Subject"}, "Products": {"Product_Name"}})
CODE = """string standalone.close_deal(String record_id)
{
\tresult = Map();
\tquery = Map();
\tquery.put("fields", "Stage");
\tdeal = zoho.crm.v8.getRecordById("Deals", record_id, query);
\tif(deal != null)
\t{
\t\tinfo zoho.crm.v8.updateRecord("Dealz", record_id, Map(), Map(), "crm_conn");
\t\tinfo zoho.crm.v2_1.createRecord("Tasks", Map(), Map(), "crm_conn");
\t}
\tresult.put("status", "ok");
\treturn result.toString();
}
"""


def check(code):
    fn = FunctionItem(id="P-001", title="Close a deal", rationale="r", sources=["k:1"], estimate_minutes=30,
                      name="close_deal", category="standalone", purpose="p", arguments={"record_id": "Deals.Deal Id"})  # fmt: skip
    return " | ".join(f"{i.level}: {i.message}" for i in check_deluge(code, fn, CATALOG))


def test_a_test_run_lists_what_v8_tasks_change():
    said = " | ".join(orgcode.side_effects(CODE))
    assert "updateRecord" in said and "createRecord" in said
    assert "getRecordById" not in said  # reading changes nothing


def test_the_modules_and_connections_of_v8_tasks_are_checked():
    assert "error: module 'Dealz' does not exist" in check(CODE)
    assert "uses connection 'crm_conn' not declared" in check(CODE)


def test_a_value_read_with_v8_needs_a_null_check():
    assert "never null-checked" in check(CODE.replace("if(deal != null)", "if(true)"))


def test_links_and_impact_see_v8_tasks():
    found = links.find([FunctionSource(id="1", api_name="x", code=CODE)], [], "Creator")
    assert [(x.app, x.action, x.target) for x in found] == [
        ("CRM", "reads from", "Deals"), ("CRM", "writes to", "Dealz"), ("CRM", "writes to", "Tasks")]  # fmt: skip
    names = ModuleNames([{"id": "1", "api_name": "Tasks"}])
    target = Target(node="n", label="Tasks", module="Tasks")
    assert Code(CODE).refs(target, names, set()).creates_records


@pytest.mark.parametrize("version", ["", "v8."])
def test_a_related_list_is_not_taken_for_a_module(version):
    """The first name is the related list, the second one the module."""
    call = f'zoho.crm.{version}getRelatedRecords("Contact_Roles", "Deals", record_id);'
    code = CODE.replace("query = Map();", f"roles = {call}").replace("Dealz", "Deals")
    assert "Contact_Roles" not in check(code)
    assert "error: module 'Dealss' does not exist" in check(code.replace('"Deals", record_id)', '"Dealss", record_id)'))  # fmt: skip


def test_the_fields_of_a_subform_are_known_too():
    """Lines are read from the record they belong to, but their fields are in a module of their own."""
    fields = {"Quotes": {"Quoted_Items"}, "Quoted_Items": {"Quantity"}}
    code = CODE.replace("Dealz", "Quotes").replace('"Deals"', '"Quotes"').replace('"Tasks"', '"Quotes"').replace(
        "if(deal", 'x = deal.get("Quoted_Items").get("Quantity");\n\tif(deal')  # fmt: skip
    fn = FunctionItem(id="P-001", title="Close a deal", rationale="r", sources=["k:1"], estimate_minutes=30,
                      name="close_deal", category="standalone", purpose="p", arguments={"record_id": "Deals.Deal Id"})  # fmt: skip

    def said(catalog):
        return " | ".join(i.message for i in check_deluge(code, fn, catalog))

    assert "'Quantity' is not a field of Quotes" in said(FieldCatalog(fields))
    assert "is not a field" not in said(FieldCatalog(fields, subforms={"Quotes": {"Quoted_Items": "Quoted_Items"}}))  # fmt: skip
