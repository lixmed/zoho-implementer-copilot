"""Fields that people must not fill in: what code writes, and what somebody else decides later."""

import copy

import pytest
from test_app_plans import drafted, project, save  # noqa: F401 (fixtures)
from test_creator_file import NOW

from copilot.apps import creator_app, creator_file, handoff, profiles
from copilot.apps.sides import filled_by_code
from copilot.demo.app_plans import CONTRACTS, CONTRACTS_BRIEF, LEAVE_DESK
from copilot.planner import store
from copilot.planner.click_list import render_click_list
from copilot.planner.validate import OrgMetadata


def problems(project, draft, level="errors"):  # noqa: F811
    from copilot.planner.service import check

    return [x["message"] for x in check(project, draft, lambda: None)[level]]


def change(draft, item, **more):
    draft = copy.deepcopy(draft)
    next(i for i in draft["items"] if i["id"] == item).update(more)
    return draft


def status(draft):
    form = next(i for i in draft["items"] if i["id"] == "P-003")
    return next(f for f in form["fields"] if f["label"] == "Status")


# ---------------------------------------------------------------- which fields


def test_ids_and_outcomes_are_filled_by_code(drafted):  # noqa: F811
    found = filled_by_code(store.load_plan(drafted).items)
    assert found["creator", "leave-desk/Leave_Request"] == ["Outcome", "Leave_ID", "Cancel_Outcome"]


def test_an_update_only_reads_the_id(drafted):  # noqa: F811
    plan = store.load_plan(drafted)
    booked = next(i for i in plan.items if i.kind == "command" and i.store_id_in)
    booked.__dict__["action"] = "update"
    assert "Leave_ID" not in filled_by_code([booked]).get((booked.source_app, booked.source_where), [])  # fmt: skip


# ---------------------------------------------------------------- the app file


def test_the_app_file_hides_and_locks_them(drafted):  # noqa: F811
    text = creator_file.of_plan(drafted, store.load_plan(drafted))["leave-desk"].text
    app = creator_app.parse(text)
    rules = {w.label: w for w in app.workflows}
    first, later = rules["Leave Request: hidden at first"], rules["Leave Request: locked"]
    assert (first.link, first.form) == ("Leave_Request_hidden_at_first", "Leave_Request")
    said = {k: text[w.node.start : w.node.end].split() for k, w in rules.items()}
    assert " ".join(said[first.label]) == (
        "type = form form = Leave_Request record event = on add on load { actions { custom deluge script "
        "( hide Status; hide Leave_ID; hide Outcome; hide Cancel_Outcome; ) } }")  # fmt: skip
    assert " ".join(said[later.label]).endswith("( disable Leave_ID; disable Outcome; disable Cancel_Outcome; ) } }")  # fmt: skip
    assert "record event = on edit on load" in " ".join(said[later.label])
    assert not [k for k in rules if k.startswith("Employee:")]  # nothing there is off limits


def test_long_names_are_cut(project):  # noqa: F811
    long = "Book the leave in People as soon as the manager has approved it"
    plan = save(project, change(LEAVE_DESK, "P-009", title=long))
    file = creator_file.write(
        "leave-desk", plan.items, OrgMetadata(available=False), {"book_leave": "info 1;"}, now=NOW
    )
    (rule,) = [w for w in creator_app.parse(file.text).workflows if w.label == long]
    assert rule.link == "Book_the_leave_in_People_as_soon_as_the" and len(rule.link) <= 40


# ---------------------------------------------------------------- the checks of a plan


def test_who_asks_should_not_be_able_to_approve(project):  # noqa: F811
    open_to_all = copy.deepcopy(LEAVE_DESK)
    del status(open_to_all)["later"]
    said = "whoever fills in 'Leave Request' can choose 'Status': Approved straight away, and P-007 is done"
    assert [m for m in problems(project, open_to_all, "warnings") if said in m]
    assert not [m for m in problems(project, LEAVE_DESK, "warnings") if "straight away" in m]


def test_a_field_nobody_can_fill_in_is_not_mandatory(project):  # noqa: F811
    draft = copy.deepcopy(LEAVE_DESK)
    form = next(i for i in draft["items"] if i["id"] == "P-003")
    next(f for f in form["fields"] if f["label"] == "Outcome")["required"] = True
    reason = next(f for f in form["fields"] if f["label"] == "Reason")
    reason |= {"required": True, "later": True}
    said = " / ".join(problems(project, draft))
    assert "'Outcome' is mandatory, but only code fills it" in said
    assert "'Reason' is mandatory, but a new record doesn't ask for it (`later`): give it a default" in said  # fmt: skip


def test_books_can_not_ask_later(project):  # noqa: F811
    (project.requirements_dir / "brief.md").write_text(CONTRACTS_BRIEF, "utf-8")
    draft = copy.deepcopy(CONTRACTS)
    module = next(i for i in draft["items"] if i["kind"] == "app_module")
    module["fields"][0]["later"] = True
    assert [m for m in problems(project, draft, "warnings") if "`later` works for the fields of a form in Creator only" in m]  # fmt: skip


# ---------------------------------------------------------------- by hand


def test_the_steps_in_an_app_that_exists(drafted):  # noqa: F811
    plan = store.load_plan(drafted)
    names, form = handoff.Names(plan.items), next(i for i in plan.items if i.id == "P-003")
    text = "\n".join(handoff.steps(form, names=names))
    assert "Record event: Created. Form event: Load of form. Add New Action > Deluge script: `hide Status; hide Leave_ID; hide Outcome; hide Cancel_Outcome;`" in text  # fmt: skip
    assert "Record event: Edited, and this script: `disable Leave_ID; disable Outcome; disable Cancel_Outcome;`" in text  # fmt: skip
    assert "Permissions" not in text  # an agent in the browser changes none
    employee = next(i for i in plan.items if i.id == "P-002")
    assert "Load of form" not in "\n".join(handoff.steps(employee, names=names))


def test_the_list_says_who_may_use_the_new_app(drafted):  # noqa: F811
    text = render_click_list(drafted, store.load_plan(drafted))
    assert "Whoever only asks must not decide: in their set, More > Field Permissions next to the form makes **Status** in Leave Request Read Only." in text  # fmt: skip
    assert "| Status | `Status` | dropdown | no | New, Approved, Rejected, Cancelled; starts as New; not asked for in a new record |" in text  # fmt: skip
    assert "| Leave ID | `Leave_ID` | single line | no | only code fills it |" in text


def test_a_new_books_module_needs_roles_and_locked_fields(project):  # noqa: F811
    (project.requirements_dir / "brief.md").write_text(CONTRACTS_BRIEF, "utf-8")
    plan = save(project, CONTRACTS)
    text, live = render_click_list(project, plan), render_click_list(project, plan, live=True)
    part = text.split("Say who may use what is new in Zoho Books (")[1].split("\n## ")[0]
    for said in (text, live):
        assert said.count("No role gets a new module by itself.") == 1
        assert "Configure Access. Read Only for every role" in said
    assert "**Contracts** (`cm_contract`)" in part and "Do this after `copilot apply`." in part
    assert "Say who may use what is new" not in live  # there the module's own steps have it


@pytest.mark.parametrize("app", ["bigin", "desk", "recruit", "inventory", "people"])
def test_other_apps_say_nothing_they_do_not_know(app):
    assert profiles.get(app).build.lock_steps == [] and profiles.get(app).build.access_steps == []
