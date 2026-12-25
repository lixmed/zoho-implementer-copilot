"""Is a new app, a custom module or a rule in another Zoho app there as planned?"""

import re

import human
import pytest
from test_app_plans import drafted, project  # noqa: F401 (fixtures)
from test_books_build import books, saved  # noqa: F401
from test_multi_app import connect_app, suite  # noqa: F401
from test_without_crm import checked

from copilot import cli
from copilot.apps import setup
from copilot.apps.connection import AppRegistry
from copilot.projects.workspace import open_project


@pytest.fixture
def leave_desk(suite, drafted):  # noqa: F811
    """The plan is approved, Creator's Development is connected, nothing is built yet."""
    c = connect_app("creator", "creator", "acme")
    AppRegistry().upsert(c.model_copy(update={"stage": "development"}))
    assert cli.main(["project", "link", drafted.slug, "--app", "creator"]) == 0
    p = open_project(drafted.slug)
    human.approve(p, 1)
    assert cli.main(["plan", "export", p.slug, "steps"]) == 0
    return p


def file_of(p) -> str:
    return (p.path / "handoff" / "creator" / "leave-desk.ds").read_text("utf-8")


def put_export(p, text: str) -> None:
    setup.ds_dir(p).mkdir(exist_ok=True)
    (setup.ds_dir(p) / "leave-desk.ds").write_text(text, "utf-8")


def test_before_the_import_every_form_is_missing(leave_desk):
    found = checked(leave_desk)
    assert found["P-002"].status == found["P-003"].status == "missing"
    assert "no app with the link name 'leave-desk'" in found["P-003"].differences[0]
    assert found["P-009"].status == "needs_manual_confirmation"  # a rule: Creator tells nothing


def test_after_the_import_the_forms_are_verified(leave_desk, suite):  # noqa: F811
    suite.creator.import_app("leave-desk", file_of(leave_desk))
    found = checked(leave_desk)
    for i in ("P-002", "P-003", "P-013"):
        assert found[i].status == "verified_in_org", found[i].differences
    said = " ".join(found["P-003"].evidence)
    assert "'Leave Type' on leave-desk/Leave_Request (dropdown)" in said
    assert "the list 'To Approve' is there. What it shows was not compared" in said
    assert "put the .ds file into the project's apps folder" in found["P-009"].evidence[-1]


def test_an_export_shows_the_functions_and_what_starts_them(leave_desk, suite):  # noqa: F811
    suite.creator.import_app("leave-desk", file_of(leave_desk))
    put_export(leave_desk, re.sub(r"\(input\.ID\)", "( input.ID )", file_of(leave_desk)))  # Creator reformats  # fmt: skip
    found = checked(leave_desk)
    for i in ("P-005", "P-008", "P-009", "P-011", "P-012", "P-015", "P-016"):
        assert found[i].status == "verified_in_org", (i, found[i].evidence, found[i].differences)
    assert "(on add)" in " ".join(found["P-009"].evidence) and "(on edit)" in " ".join(found["P-009"].evidence)  # fmt: skip
    # the schedule is in the file switched off, and stays so until somebody has tried the app
    assert found["P-006"].status == "needs_manual_confirmation"
    assert "is switched off" in found["P-006"].evidence[-1]
    put_export(leave_desk, file_of(leave_desk).replace("status = inactive", "status = active"))
    assert checked(leave_desk)["P-006"].status == "verified_in_org"


def test_what_somebody_changed_in_creator_is_named(leave_desk, suite):  # noqa: F811
    suite.creator.import_app("leave-desk", file_of(leave_desk))
    form = suite.creator.apps["leave-desk"]["forms"]["Leave_Request"]
    at = {f["link_name"]: f for f in form}
    at["Leave_Type"]["choices"] = [{"key": "choice1", "value": "Annual"}]
    at["To_Date"]["mandatory"] = False
    at["From_Date"]["type"] = 11
    at["Employee"]["ref_form"] = "Check_In"
    at["Leave_ID"]["link_name"] = "Leave_ID1"
    form.remove(at["Outcome"])
    suite.creator.apps["leave-desk"]["reports"].remove("To_Approve")
    found = checked(leave_desk)["P-003"]
    assert found.status == "different"
    assert found.differences == [
        "Employee: points to: planned leave-desk/Employee, in the app leave-desk/Check_In",
        "Leave Type: options missing: Sick",
        "From Date: type: planned 'date', in Creator 'date-time'",
        "To Date: mandatory: planned True, in the app False",
        "Leave ID: link name: planned Leave_ID, in Creator Leave_ID1. Code uses the planned one",
        next(d for d in found.differences if "has no field 'Outcome'" in d),
        "there is no list 'To Approve' (link name To_Approve)",
    ]


def test_a_workflow_that_starts_on_something_else(leave_desk, suite):  # noqa: F811
    suite.creator.import_app("leave-desk", file_of(leave_desk))
    text = file_of(leave_desk)
    at = text.index('as "Check in"')
    put_export(leave_desk, text[:at] + text[at:].replace("record event = on add", "record event = on edit", 1))  # fmt: skip
    found = checked(leave_desk)["P-016"]
    assert found.status == "different" and found.differences == ["starts: planned 'on add', in Creator 'on edit'"]  # fmt: skip


def test_an_older_export_does_not_make_a_rule_missing(leave_desk, suite):  # noqa: F811
    suite.creator.import_app("leave-desk", file_of(leave_desk))
    text = file_of(leave_desk)
    put_export(leave_desk, text.replace("thisapp.check_in(", "thisapp.other(").replace("void check_in(", "void other("))  # fmt: skip
    found = checked(leave_desk)
    assert found["P-016"].status == found["P-015"].status == "needs_manual_confirmation"
    assert "it is missing, or the export is older" in found["P-016"].evidence[-1]


def test_forms_can_be_read_from_an_export_alone(leave_desk, suite):  # noqa: F811
    suite.creator.broken["applications"] = 401  # no API access, but somebody exported the app
    put_export(leave_desk, file_of(leave_desk))
    found = checked(leave_desk)
    assert found["P-003"].status == "verified_in_org", (found["P-003"].evidence, found["P-003"].differences)  # fmt: skip
    assert "the export leave-desk.ds from" in found["P-003"].evidence[0]


def test_commands_and_reads_need_a_try(leave_desk):
    found = checked(leave_desk)
    for i, fn in (("P-004", "sync_employees"), ("P-007", "book_leave")):
        assert found[i].status == "needs_manual_confirmation" and fn in found[i].evidence[0]


# ---------------------------------------------------------------- Books


@pytest.fixture
def built(books):  # noqa: F811
    saved(books.project)
    assert human.apply(books.project).status == "applied"
    return books.project


def test_a_custom_module_with_its_lookups(built, suite):  # noqa: F811
    found = checked(built)
    assert found["P-002"].status == "verified_in_org", found["P-002"].differences
    said = " ".join(found["P-002"].evidence)
    assert "has the field 'Customer' on cm_contract (lookup)" in said
    assert "Customer: what the lookup points to was not said" in said
    assert found["P-003"].status == found["P-004"].status == "verified_in_org"
    del suite.books.fields["cm_contract"][0]
    assert checked(built)["P-002"].status == "different"
    suite.books.modules = [m for m in suite.books.modules if m["module_api_name"] != "cm_contract"]
    assert checked(built)["P-002"].status == "missing"


def test_a_new_rule_waits_for_a_person(built, suite):  # noqa: F811
    found = checked(built)["P-007"]
    assert found.status == "needs_manual_confirmation"
    assert "switched off" in found.evidence[-2] + found.evidence[-1]
    rule = next(w for w in suite.books.workflows if w["workflow_name"] == found.title)
    rule["is_active"] = True
    found = checked(built)["P-007"]
    assert found.status == "needs_manual_confirmation"
    assert "Books' API does not tell" in " ".join(found.evidence)
    rule["rule_type"] = "delete"
    found = checked(built)["P-007"]
    assert "in Books 'delete'" in " ".join(found.differences)
    suite.books.workflows.remove(rule)
    assert checked(built)["P-007"].status == "missing"


def test_code_that_uses_another_name_than_books_chose(built, suite):  # noqa: F811
    field = next(f for f in suite.books.fields["cm_contract"] if f["label"] == "Invoice ID")
    field["api_name"] = "cf_invoice_id_1"
    found = checked(built)["P-002"]
    assert found.status == "different"
    assert "Books calls it cf_invoice_id_1, but the code of sign_contract, end_contract uses cf_invoice_id" in found.differences[0]  # fmt: skip
