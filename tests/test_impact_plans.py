"""What a change breaks in the parts of a plan that are not integrations: commands, reads, rules,
lists and lookups."""

import pytest
from test_app_plans import drafted, project  # noqa: F401 (fixtures)
from test_books_build import books, saved  # noqa: F401
from test_multi_app import connect_app, suite  # noqa: F401
from test_verify_apps import file_of, leave_desk  # noqa: F401

from copilot import cli
from copilot.impact import service
from copilot.impact.schema import ChangeIntent
from copilot.projects.workspace import open_project


@pytest.fixture
def running(leave_desk, suite):  # noqa: F811
    """The new app is there, and People is connected."""
    suite.creator.import_app("leave-desk", file_of(leave_desk))
    connect_app("people", "people", "people")
    assert cli.main(["project", "link", leave_desk.slug, "--app", "people"]) == 0
    return open_project(leave_desk.slug)


def in_plan(p, kind, module, field=None, unit="brief:1", **more) -> dict:
    where = {"creator_app": "Leave Desk"} if "app" not in more else {}
    r = service.run(p, ChangeIntent(kind=kind, module=module, field=field, sources=[unit], **where, **more))  # fmt: skip
    return {(f.node.removeprefix("plan:"), f.what): f for f in r.findings if f.node.startswith("plan:")}  # fmt: skip


def test_a_field_that_a_command_a_read_and_a_lookup_use(running):
    found = in_plan(running, "delete_field", "Employee", "People_ID")
    assert set(found) == {("P-004", "Integration in the plan"), ("P-007", "Integration in the plan")}  # fmt: skip
    read = found["P-004", "Integration in the plan"]
    assert read.where.startswith("read P-004 'Employees come from People' (People employee to Creator leave-desk/Employee, code in 'sync_employees'")  # fmt: skip
    assert "finds the record by People_ID" in read.evidence and read.severity == "high"
    command = found["P-007", "Integration in the plan"]
    assert command.where.startswith("command P-007 ") and "tells People to add a leave for an employee" in command.where  # fmt: skip
    assert command.evidence == ["passes Employee.People_ID on as 'employee'"]
    shown = in_plan(running, "delete_field", "Employee", "Department")
    assert shown["P-003", "Lookup in the plan"].evidence == ["its field 'Employee' shows Department"]  # fmt: skip


def test_what_a_rule_and_a_list_compare_with(running):
    found = in_plan(running, "delete_field", "Leave_Request", "Status")
    rule, shown = found["P-009", "Rule in the plan"], found["P-003", "Rule in the plan"]
    assert rule.evidence == ["starts when Status changes", "starts only if Status is Approved"]
    assert "starts 'book_leave'" in rule.where and rule.severity == "high"
    assert shown.evidence == ["the list 'To Approve' shows only records with Status is New"]
    # the option counts only where it is asked for
    found = in_plan(running, "remove_picklist_value", "Leave_Request", "Status", value="Approved")
    assert ("P-009", "Rule in the plan") in found and ("P-003", "Rule in the plan") not in found


def test_a_form_that_others_point_to(running):
    found = in_plan(running, "delete_form", "Employee")
    assert found["P-003", "Lookup in the plan"].evidence == ["its field 'Employee' points here"]
    assert ("P-013", "Lookup in the plan") in found
    assert found["P-004", "Integration in the plan"].evidence == ["keeps a copy here"]
    found = in_plan(running, "delete_form", "Leave_Request")
    assert ("P-007", "Integration in the plan") in found and ("P-009", "Rule in the plan") in found


def test_a_change_in_people_finds_what_reads_from_it(running):
    found = in_plan(running, "delete_field", "employee", "Email address", app="people")
    assert found["P-004", "Integration in the plan"].evidence == ["fills Mail from EmailID"]  # fmt: skip


def test_a_required_field_that_a_read_does_not_fill(running, suite):  # noqa: F811
    form = suite.creator.apps["leave-desk"]["forms"]["Employee"]
    form.append({"link_name": "Phone", "display_name": "Phone", "type": 27, "mandatory": False})
    found = in_plan(running, "require_field", "Employee", "Phone")
    assert found["P-004", "Integration that creates records without the field"].severity == "high"


def test_a_change_in_books_finds_the_rules_and_commands(books):  # noqa: F811
    p = books.project
    saved(p)
    books.modules.append({"module_api_name": "cm_contract", "module_name": "Contract", "is_active": True})  # fmt: skip
    books.fields["cm_contract"] = [{"field_id": "f8", "label": "Stage", "api_name": "cf_stage", "data_type": "dropdown", "is_active": True}]  # fmt: skip
    found = in_plan(p, "delete_field", "cm_contract", "Stage", app="books")
    assert {k for k, what in found if what == "Rule in the plan"} == {"P-007", "P-010", "P-013"}
    found = in_plan(p, "delete_form", "contact", app="books")
    assert found["P-002", "Lookup in the plan"].evidence == ["its field 'Customer' points here"]
