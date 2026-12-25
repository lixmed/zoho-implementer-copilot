"""Whole plans that build inside other Zoho apps: saved, shown, exported."""

import copy
import re

import human
import pytest

from copilot import cli
from copilot.apps import creator_app, overview
from copilot.apps.connection import AppConnection, AppRegistry
from copilot.auth import secrets
from copilot.browser import session
from copilot.deluge import handoff
from copilot.demo.app_plans import LEAVE_BRIEF, LEAVE_DESK
from copilot.mcp_server import server as mcp
from copilot.planner import service as planner
from copilot.planner import store
from copilot.planner.client_docs import (
    render_change_request,
    render_signoff,
    render_uat_script,
    untested,
)
from copilot.projects.requirements import load_units
from copilot.projects.workspace import create_project, open_project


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
    assert not [i.message for i in plan.issues if "also needs" in i.message]
    md = (project.plans_dir / "plan.v1.md").read_text("utf-8")
    for text in (
        "Zoho Creator `leave-desk/Leave_Request`: Employee (lookup → leave-desk/Employee), Leave Type (dropdown)",
        "Zoho People `employee` → Zoho Creator `leave-desk/Employee`: every record, 4 field(s), found by `People_ID`, when every night, code in `sync_employees`",
        "Zoho Creator `leave-desk/Leave_Request`, when the request is approved → Zoho People: `add_leave` with employee, leave_type, from, to",
        "Zoho Creator `leave-desk/Leave_Request`: when a record is created or edited, field Status, if Status is Approved → `book_leave`",
        "Zoho Creator `leave-desk/Employee`: when every day at 02:00 → `sync_employees`",
    ):  # fmt: skip
        assert text in md, text


def test_the_client_reads_each_thing_once(project):
    """The function and the rule behind a command are how it is done, not something more to get."""
    plan, units = save(project, LEAVE_DESK), load_units(project.requirements_dir)
    signed, tested = render_signoff(plan, units, "Acme"), render_uat_script(plan, units, "Acme")
    for text in (signed, tested):
        assert "(P-007)" in text or "| P-007 |" in text
        assert "P-008" not in text and "P-009" not in text and "P-006" not in text
    assert "An approved request becomes a leave** (P-007): People stays the place where leaves count" in signed  # fmt: skip
    assert "An approved request is in People, once" in tested
    assert not {"P-008", "P-009"} & set(untested(plan)) and "P-010" in untested(plan)


def test_a_function_of_its_own_is_named_with_its_rule_inside(project):
    draft = copy.deepcopy(LEAVE_DESK)
    draft["items"] = [
        i for i in draft["items"] if i["id"] != "P-014"
    ]  # nothing says what check_in does
    text = render_signoff(save(project, draft), load_units(project.requirements_dir), "Acme")
    assert "(P-015)" in text and "(P-016)" not in text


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


# ---------------------------------------------------------------- what the agent gets


@pytest.fixture
def drafted(project):
    """The plan, with the code of every function as draft_integration writes it."""
    mcp._app_setups.clear()
    save(project, LEAVE_DESK)
    code = {}
    for item_id in ("P-004", "P-007", "P-010", "P-014"):
        code |= mcp.draft_integration(project.slug, item_id)["data"]["code"]
    assert sorted(code) == ["book_leave", "cancel_leave", "check_in", "sync_employees"]
    for name, text in code.items():
        assert mcp.check_deluge(project.slug, name, text)["errors"] == [], name
        out = mcp.save_deluge(project.slug, name, text, [])
        assert out.get("saved"), out
    assert "copilot plan export acme/leaves steps" in out["next_step"]
    return project


def test_the_agent_can_ask_what_an_app_can_be_told():
    people = mcp.get_app_operations("people")
    assert {"add_leave", "cancel_leave", "check_in", "check_out"} <= set(people["commands"])
    leave = people["commands"]["add_leave"]
    assert leave["mapping"]["employee"] == {"needs": "the record id of the employee, which People calls Zoho_ID", "required": True}  # fmt: skip
    assert leave["twice_does_no_harm"] is False and "approver" in leave["may_tell_people"] and leave["docs_leave_open"]  # fmt: skip
    assert "void_invoice" in mcp.get_app_operations("books")["commands"]
    assert mcp.get_app_operations("desk")["commands"] == {}
    with pytest.raises(LookupError):
        mcp.get_app_operations("nope")


def test_a_brief_knows_what_the_plan_makes(project):
    save(project, LEAVE_DESK)
    brief = mcp.get_function_brief(project.slug, "book_leave")["data"]
    assert "Leave_Type" in brief["names_in_the_app"]["leave-desk/Leave_Request"]
    assert "People_ID" in brief["names_in_the_app"]["leave-desk/Employee"]
    assert brief["started_by"] == [{"id": "P-009", "on": "leave-desk/Leave_Request",
                                    "when": "a record is created or edited, field Status, if Status is Approved"}]  # fmt: skip
    assert "draft_integration(project, 'P-007')" in brief["first_version"]
    assert "leave-desk.ds" in brief["place"] and "imports into Creator" in brief["built_by"]


def test_the_saved_code_says_where_it_goes(drafted):
    text = (drafted.path / "handoff" / "functions" / "book_leave.dg").read_text("utf-8")
    assert "Started by  : P-009 'Book approved leaves'" in text and "handoff/creator/leave-desk.ds" in text  # fmt: skip


def test_with_the_code_the_whole_app_is_one_file(drafted):
    assert cli.main(["plan", "export", drafted.slug, "steps"]) == 0
    text = (drafted.path / "handoff" / "creator" / "leave-desk.ds").read_text("utf-8")
    app = creator_app.parse(text)
    assert set(app.forms) == {"Employee", "Leave_Request", "Check_In"}
    for name in ("sync_employees", "book_leave", "cancel_leave", "check_in"):
        assert f"void {name}(" in text
    steps = (drafted.exports_dir / "steps-v1.md").read_text("utf-8")
    assert len(re.findall(r"^## \d+\. ", steps, re.M)) == 6  # connection, import, and four things to try  # fmt: skip
    assert "The connections have to be there first: `people_conn`." in steps


def test_the_overview_shows_what_is_planned(drafted, monkeypatch):
    rows, version = overview.planned(drafted)
    assert version == 1 and [r.id for r in rows] == ["P-004", "P-007", "P-010", "P-014"]
    said = {r.id: f"{r.source_app} {r.source} {r.does} {r.target_app} {r.target}" for r in rows}
    assert said["P-004"] == "People employee is copied into Creator leave-desk/Employee"
    assert said["P-007"] == "Creator leave-desk/Leave_Request tells People to add a leave for an employee"  # fmt: skip
    assert said["P-014"] == "Creator leave-desk/Check_In tells People to check an employee in"


# ---------------------------------------------------------------- an agent in the browser


@pytest.fixture
def session_running(drafted):
    secrets.save_app_token("creator", "rt")
    c = AppConnection(slug="creator", app="creator", name="creator", dc="us", accounts_server="https://accounts.zoho.com",
                      api_domain="https://www.zohoapis.com", scopes=[], account="acme", stage="development")  # fmt: skip
    AppRegistry().upsert(c)
    assert cli.main(["project", "link", drafted.slug, "--app", "creator"]) == 0
    p = open_project(drafted.slug)
    human.approve(p, 1)
    session.start(p, session.prepare(p, "creator"), human.unlock())
    return p


def test_the_agent_builds_forms_first_and_rules_last(session_running):
    out = mcp.get_build_session(session_running.slug, "creator")
    kinds = [i["kind"] for i in out["items"]]
    assert kinds == ["app_module"] * 3 + ["app_function"] * 4 + ["app_workflow"] * 4
    form = " ".join(out["items"][1]["steps"])
    assert "Field **Leave Type**, name `Leave_Type`: dropdown, mandatory. Annual, Sick." in form
    assert any("The app 'leave-desk' is new" in r and "leave-desk.ds" in r for r in out["rules"])
    assert (session_running.path / "handoff" / "creator" / "leave-desk.ds").exists()


def test_a_rule_comes_with_its_scripts(session_running):
    out = mcp.get_build_session(session_running.slug, "creator")
    rule = next(i for i in out["items"] if i["item_id"] == "P-009")
    assert [x["workflow"] for x in rule["scripts"]] == ["Created, Successful form submission", "Edited, Successful form submission"]  # fmt: skip
    new, edited = (x["code"] for x in rule["scripts"])
    assert new == "thisapp.book_leave(input.ID);"
    assert edited.startswith("if(input.Status != old.Status)") and new in edited
    assert all("CodeMirror" in x["place_script"] for x in rule["scripts"])


def test_both_scripts_of_a_rule_have_to_read_back(session_running):
    p = session_running
    rule = next(i for i in mcp.get_build_session(p.slug, "creator")["items"] if i["item_id"] == "P-009")  # fmt: skip
    prints = [session.fingerprint(x["code"]) for x in rule["scripts"]]

    def done(**kw):
        return mcp.record_build_step(p.slug, "creator", "P-009", "done", "saved both", **kw)

    with pytest.raises(ValueError, match="with a comma"):
        done()
    assert done(saved_fingerprint=" ".join(prints[0]))["recorded"] is False  # the second is missing
    assert done(saved_fingerprint=f"{' '.join(prints[1])}, {' '.join(prints[0])}")["recorded"] is True  # fmt: skip
    # a form has no code to read back
    assert mcp.record_build_step(p.slug, "creator", "P-002", "done", "four fields")["recorded"] is True  # fmt: skip


def test_other_code_ends_the_session_for_its_rules_too(session_running):
    p = session_running
    handoff.save_function(p, "book_leave", 'info "something else";\n', [])
    with pytest.raises(session.NoSessionError, match="code of book_leave changed"):
        session.instructions(p, "creator")
