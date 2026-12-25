"""Whole plans that build inside other Zoho apps: saved, shown, exported."""

import copy

import pytest

from copilot import cli
from copilot.demo.app_plans import LEAVE_BRIEF, LEAVE_DESK
from copilot.planner import service as planner
from copilot.planner import store
from copilot.planner.client_docs import render_change_request, render_signoff
from copilot.projects.requirements import load_units
from copilot.projects.workspace import create_project


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "projects"))
    p = create_project("Acme", "Leaves")
    (p.requirements_dir / "brief.md").write_text(LEAVE_BRIEF, "utf-8")
    return p


def save(p, draft):
    out = planner.save(p, draft, lambda: None)
    assert out["saved"], out["errors"]
    return store.load_plan(p)


def test_the_plan_is_saved_and_can_be_read(project):
    plan = save(project, LEAVE_DESK)
    assert plan.new_apps == ["leave-desk"]
    assert set(plan.delivery.values()) == {"handoff"}
    assert {c.status for c in plan.coverage} == {"covered", "out_of_scope"}
    md = (project.plans_dir / "plan.v1.md").read_text("utf-8")
    for text in (
        "Zoho Creator `leave-desk/Leave_Request`: Employee (lookup → leave-desk/Employee), Leave Type (dropdown)",
        "Zoho People `employee` → Zoho Creator `leave-desk/Employee`: every record, 4 field(s), found by `People_ID`, when every night, code in `sync_employees`",
        "Zoho Creator `leave-desk/Leave_Request`, when the request is approved → Zoho People: `add_leave` with employee, leave_type, from, to",
        "Zoho Creator `leave-desk/Leave_Request`: when a record is created or edited, field Status, if Status is Approved → `book_leave`",
        "Zoho Creator `leave-desk/Employee`: when every day at 02:00 → `sync_employees`",
    ):  # fmt: skip
        assert text in md, text


def test_the_client_reads_what_the_app_does(project):
    plan = save(project, LEAVE_DESK)
    text = render_signoff(plan, load_units(project.requirements_dir), "Acme")
    assert "Zoho apps: Zoho Creator, Zoho People" in text
    assert "leave-desk" not in text and "sync_employees" not in text and "mode" not in text


def test_a_changed_form_is_told_field_by_field(project):
    old = save(project, LEAVE_DESK)
    d = copy.deepcopy(LEAVE_DESK)
    form = next(i for i in d["items"] if i["id"] == "P-003")
    form["fields"] = [f for f in form["fields"] if f["label"] != "Reason"] + [{"label": "Half day", "data_type": "decision box"}]  # fmt: skip
    next(f for f in form["fields"] if f["label"] == "Leave Type")["options"] = ["Annual", "Sick", "Unpaid"]  # fmt: skip
    new = save(project, d)
    text = render_change_request(old, new, load_units(project.requirements_dir), "Acme")
    lines = text.split("## Changed")[1].splitlines()
    assert "  - Leave Type, options: added Unpaid" in lines
    assert "  - fields: added Half day (decision box)" in lines
    assert "  - fields: removed Reason (multi line)" in lines
    assert "False" not in text and "{" not in text


def test_the_steps_for_the_whole_app(project, capsys):
    save(project, LEAVE_DESK)
    assert cli.main(["plan", "export", project.slug, "steps", "live", "signoff", "uat"]) == 0
    steps = (project.exports_dir / "steps-v1.md").read_text("utf-8")
    assert steps.index("Connection to Zoho People (P-001)") < steps.index("Import the Creator app 'Leave Desk'") < steps.index("Try it: Employees come from People")  # fmt: skip
    # nothing is saved yet, so no function is in the file, and the list says what is missing
    assert "write it with the write_deluge prompt" in steps
    assert "The code of `book_leave` is not saved yet" in steps
    live = (project.exports_dir / "live-v1.md").read_text("utf-8")
    assert "Publish the Zoho Creator app 'leave-desk'" in live


def test_the_next_version_after_the_import(project, monkeypatch):
    """The app exists now: what it has is no mistake, and what is new is made in its builder."""
    from app_world import connected, rows

    save(project, LEAVE_DESK)
    forms = {
        "Employee": {"name": "Employee", "fields": rows(("Full_Name", "single line"), ("People_ID", "single line"), ("Mail", "email"), ("Department", "single line"))},
        "Leave_Request": {"name": "Leave Request", "fields": rows(("Employee", "lookup", {"is_lookup_field": True, "ref_form": "Employee"}), ("Leave_Type", "dropdown"), ("From_Date", "date"),
                          ("To_Date", "date"), ("Status", "dropdown", {"choices": ["New", "Approved"]}), ("Leave_ID", "single line"), ("Outcome", "single line"), ("Cancel_Outcome", "single line"))},
        "Check_In": {"name": "Check In", "fields": rows(("Employee", "lookup", {"is_lookup_field": True, "ref_form": "Employee"}), ("Outcome", "single line"))},
    }  # fmt: skip
    setup = connected("creator", "acme", apps={"leave-desk": {"name": "Leave Desk", "forms": forms, "reports": []}})  # fmt: skip
    monkeypatch.setattr(planner, "_apps", lambda *a, **k: [setup])
    d = copy.deepcopy(LEAVE_DESK)
    d["items"].append({"kind": "app_field", "id": "P-020", "title": "Phone", "rationale": "r", "sources": ["brief:2"], "estimate_minutes": 5,
                       "app": "creator", "where": "leave-desk/Employee", "label": "Phone", "data_type": "phone"})  # fmt: skip
    plan = save(project, d)
    assert plan.new_apps == []
    known = [i.message for i in plan.issues if "planned in an earlier version" in i.message]
    assert any("already has a form 'Employee'" in m for m in known)
