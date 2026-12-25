"""A planned Creator app as a file to import. It is read back here the way any export is read, and
its scripts are run in memory. Nobody has imported such a file into a real account yet."""

import re
from datetime import UTC, datetime

import pytest
from app_world import item, rows, world

from copilot.apps import commands, creator_app, creator_file, design, pulls, sides
from copilot.demo.app_plans import LEAVE_DESK

NOW = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
PEOPLE = {"employee": rows(("EmployeeID", "Text"), ("FirstName", "Text"), ("LastName", "Text"), ("EmailID", "Email"), ("Department", "Lookup"))}  # fmt: skip


def org(**more):
    return world(creator={}, people=PEOPLE, **more)


def plan(*change, without=()):
    """The items of the Leave Desk plan. `change`: (id, {field: value})."""
    raw = [i | dict(change).get(i["id"], {}) for i in LEAVE_DESK["items"] if i["id"] not in without]
    return [item(i["kind"], i["id"], **{k: v for k, v in i.items() if k not in ("kind", "id")}) for i in raw]  # fmt: skip


def code(items):
    out = {}
    for i in items:
        if i.kind in ("command", "pull"):
            out |= {"command": commands, "pull": pulls}[i.kind].generate(i, org(), items)
    return out


def written(items=None, scripts=None, of=None):
    items = items or plan()
    return creator_file.write("leave-desk", items, of or org(), code(items) if scripts is None else scripts, 3, NOW)  # fmt: skip


def errors(items):
    out = []
    for i in items:
        if i.kind in ("app_module", "app_function", "app_workflow", "app_field"):
            out += [f"{i.id}: {m}" for lv, m in design.check(i, items, org()) if lv == "error"]
        elif i.kind in ("command", "pull"):
            out += [f"{i.id}: {m}" for lv, m in {"command": commands, "pull": pulls}[i.kind].check(i, items, org()) if lv == "error"]  # fmt: skip
    return out


def test_the_example_is_a_good_plan():
    assert errors(plan()) == []


def test_the_file_holds_the_whole_app():
    out = written()
    app = creator_app.parse(out.text)
    assert (app.name, app.problems, app.unknown) == ("Leave Desk", [], [])
    assert app.exported == NOW
    assert list(app.forms) == ["Employee", "Leave_Request", "Check_In"]
    request = app.forms["Leave_Request"]
    assert request.label == "Leave Request"
    who = request.fields["Employee"]
    assert (who.type, who.ref, who.mandatory, who.ref_app) == ("picklist", "Employee", True, None)
    kind = request.fields["Leave_Type"]
    assert (kind.label, kind.options, kind.mandatory) == ("Leave Type", ["Annual", "Sick"], True)
    assert request.fields["Status"].default == "New"
    assert {f.link for f in app.functions} == {"sync_employees", "book_leave", "cancel_leave", "check_in"}  # fmt: skip
    assert [(w.label, w.kind, w.form, w.active) for w in app.workflows] == [
        *((f"{label}: {what}", "form", label.replace(" ", "_"), True) for label in ("Leave Request", "Check In") for what in ("hidden at first", "locked")),
        ("Book approved leaves", "form", "Leave_Request", True), ("Book approved leaves (2)", "form", "Leave_Request", True),
        ("Check in", "form", "Check_In", True), ("Employees every night", "schedule", None, False),
        ("Cancel in People", "functions", "Leave_Request", True)]  # fmt: skip
    assert [(r.label, r.form) for r in app.reports] == [("All Employees", "Employee"), ("All Leave Requests", "Leave_Request"), ("To Approve", "Leave_Request"), ("All Check Ins", "Check_In")]  # fmt: skip
    assert out.later == {} and len(out.inside) == 3 + 4 + 4


def test_it_is_laid_out_like_a_real_export():
    text = written().text
    assert text.startswith("/*\n * Author ") and " * Generated on : 25-Dec-2026 10:00:00\n" in text
    flat = re.sub(r"\s+", " ", text)
    for piece in (
        'application "Leave Desk" { date format = "dd-MMM-yyyy" time zone = "Africa/Cairo" time format = "24-hr" section Employees { form Employee {',
        'unique People_ID ( type = text displayname = "People ID" maxchar = 50 row = 1 column = 1 width = medium )',
        'must have Employee ( type = picklist values = Employee.ID displayformat = [Full_Name + " - " + Department] sortorder = ascending',
        "must have From_Date ( type = date displayname = \"From Date\" alloweddays = 0,1,2,3,4,5,6 row = 1",
        'Status ( type = picklist values = {"New","Approved","Rejected","Cancelled"} initial value = "New" row = 1',
        'on add { submit ( type = submit displayname = "Submit" ) reset ( type = reset displayname = "Reset" ) }',
        'list To_Approve { displayName = "To Approve" show all rows from Leave_Request [Status == "New"] ( Employee Leave_Type as "Leave Type"',
        'custom action "Cancel leave" ( workflow = Cancel_in_People condition = (Leave_ID is not null) )',
        'type = schedule status = inactive start = "2026-12-26 02:00:00" frequency = daily time zone = "Africa/Cairo" on start { actions { custom deluge script ( thisapp.sync_employees(); ) } }',
        "record event = on add on success { actions { custom deluge script ( thisapp.book_leave(input.ID); ) } }",
        "record event = on edit on success { actions { custom deluge script ( if(input.Status != old.Status) { thisapp.book_leave(input.ID); } ) } }",
        "type = functions form = Leave_Request execution type = for each record on start { actions { on click ( thisapp.cancel_leave(input.ID); ) } }",
    ):  # fmt: skip
        assert piece in flat, piece


def test_the_code_in_the_file_is_the_saved_code():
    scripts = code(plan())
    app = creator_app.parse(written().text)
    for f in app.functions:
        body = app.text[f.node.start : f.node.end]
        saved = scripts[f.link]
        assert re.sub(r"\s", "", body) == re.sub(r"\s", "", saved[saved.index("{") + 1 : saved.rindex("}")])  # fmt: skip


def test_what_can_not_be_written_is_said():
    scripts = code(plan())
    del scripts["cancel_leave"]
    more = item("app_field", "P-020", app="creator", where="leave-desk/Leave_Request", label="Signed", data_type="signature")  # fmt: skip
    out = written([*plan(("P-006", {"every": "month"})), more], scripts)
    assert out.later == {
        "P-006": "how a schedule for every month looks in an app file is not known",
        "P-011": "its code is not saved yet", "P-012": "the code of 'cancel_leave' is not saved yet",
        "P-020": "fields of their own are added after the import"}  # fmt: skip
    app = creator_app.parse(out.text)
    assert "cancel" not in out.text.lower().replace('"cancelled"', "").replace("cancel outcome", "").replace("cancel_outcome", "").replace('displayname = "cancel"', "").replace("type = cancel", "").replace("cancel\n", "")  # fmt: skip
    assert len(app.workflows) == 3 + 4  # and what the forms hide or lock


def test_a_time_zone_is_needed_for_schedules():
    out = written(plan(("P-002", {"time_zone": None})))
    assert "time zone" not in out.text and "time zone" in out.later["P-006"]


def test_every_type_that_a_file_can_hold():
    fields = [{"label": f"F {n}", "data_type": t} for n, t in enumerate(design.FILE_TYPES) if t not in ("lookup", "subform")]  # fmt: skip
    for f in fields:
        if f["data_type"] in design.CHOICES:
            f["options"] = ["A", "B"]
    grid = {"label": "Days", "data_type": "subform", "columns": [*fields, {"label": "Who", "data_type": "lookup", "lookup_to": "leave-desk/Employee"}]}  # fmt: skip
    items = plan(("P-003", {"fields": [*fields, grid], "reports": []}), without=[f"P-{n:03}" for n in range(4, 17)])  # fmt: skip
    assert errors(items) == []
    form = creator_app.parse(written(items, {}).text).forms["Leave_Request"]
    assert [f.type for f in form.fields.values()] == [t for k, t in design.FILE_TYPES.items() if k not in ("lookup", "subform")] + ["grid"]  # fmt: skip
    columns = creator_app.parse(written(items, {}).text).forms["Leave_Request.Days"].fields
    assert len(columns) == len(fields) + 1 and columns["Who"].ref == "Employee"


def test_money_help_and_defaults():
    fields = [{"label": "Fee", "data_type": "currency", "currency": "EGP", "default": "10", "help_text": "per day"},
              {"label": "Paid", "data_type": "decision box", "default": "true"}, {"label": "Share", "data_type": "percent", "default": "5"}]  # fmt: skip
    items = plan(("P-003", {"fields": fields, "reports": []}), without=[f"P-{n:03}" for n in range(4, 17)])  # fmt: skip
    out = written(items, {})
    flat = re.sub(r"\s+", " ", out.text)
    assert "Fee ( type = EGP initial value = 10 " in flat and "initial value = true" in flat and "initial value = 5%" in flat  # fmt: skip
    assert any("EGP" in n for n in out.notes) and any("help texts" in n for n in out.notes)


def test_names_are_made_unique():
    same = [("P-012", {"title": "Leave"}), ("P-016", {"title": "Leave"})]
    app = creator_app.parse(written(plan(*same)).text)
    links = [w.link for w in app.workflows]
    assert len(set(links)) == len(links) and {"Leave", "Leave_2"} <= set(links)


def test_an_arabic_app():
    name = [
        ("P-002", {"app_label": "مكتب الإجازات", "label": "موظف", "plural": "الموظفون"}),
        ("P-012", {"title": "إلغاء"}),
    ]
    app = creator_app.parse(written(plan(*name)).text)
    assert app.name == "مكتب الإجازات" and app.forms["Employee"].label == "موظف"
    assert "P_012" in {w.link for w in app.workflows}


def test_only_new_apps_come_as_a_file():
    items = plan()
    assert sides.new_apps(items, org()) == ["leave-desk"]
    there = world(creator={"leave-desk": {"Employee": []}}, people=PEOPLE)
    assert sides.new_apps(items, there) == []


def test_a_file_that_does_not_read_back_is_refused(monkeypatch):
    monkeypatch.setattr(creator_file._File, "field", lambda self, f, column=False: [])
    with pytest.raises(ValueError, match="does not read back as planned"):
        written()
