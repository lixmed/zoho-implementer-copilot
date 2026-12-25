"""Checks of new forms, modules, fields and rules in other Zoho apps, before anything is built."""

import pytest
from app_world import custom, function, item, lookup, rows, rule, world

from copilot.apps import design
from copilot.planner import schema


def form(name="Request", id_="P-001", app="leave-desk", **change):
    base = {"app": "creator", "where": f"{app}/{name}", "label": name.replace("_", " "), "app_label": "Leave Desk",
            "fields": [{"label": "Reason", "data_type": "multi line"}]}  # fmt: skip
    return item("app_module", id_, **base | change)


def field(label, data_type, **more):
    return {"label": label, "data_type": data_type, **more}


EMPLOYEE = form("Employee", "P-002", fields=[field("Full Name", "single line", required=True), field("People ID", "single line", unique=True)])  # fmt: skip
STATUS = field("Status", "dropdown", options=["New", "Approved"])


def test_without_a_connected_creator_an_app_may_be_new_or_not():
    out = design.check(form(app_label=None), [form(app_label=None)], world())
    assert not [m for lv, m in out if lv == "error"]
    assert any("if the app 'leave-desk' is new: say in `app_label`" in m for _, m in out)


def said(it, *items, level="error", org=None):
    return [m for lv, m in design.check(it, [it, *items], org or world(creator={}, books={})) if lv == level]  # fmt: skip


# ---------------------------------------------------------------- Creator


def test_a_new_app_with_two_forms_and_a_lookup():
    asks = form(fields=[STATUS, field("Employee", "lookup", lookup_to="leave-desk/Employee", lookup_shows=["Full_Name"]),
                        field("Days", "subform", columns=[field("Day", "date"), field("Hours", "number")])],
                reports=[{"label": "Open Requests", "columns": ["Employee.Full_Name", "Status"],
                          "conditions": [{"field": "Status", "comparator": "equal", "value": "New"}]}])  # fmt: skip
    assert said(asks, EMPLOYEE) == said(EMPLOYEE, asks) == []
    nameless = form(app_label=None)
    assert said(nameless, EMPLOYEE) == [] and "say in `app_label` of one of its forms" in said(nameless)[0]  # fmt: skip


@pytest.mark.parametrize("change, wanted", [
    ({"where": "leave-desk"}, "`where` has to name the form too: 'leave-desk/<form link name>'"),
    ({"where": "leave-desk/Input"}, "Creator uses the name 'Input' itself"),
    ({"fields": [field("Signed", "signature")]}, "how a field of type 'signature' looks in an app file is not known. Make it an app_field item"),
    ({"fields": [field("X", "colour")]}, "Creator has no field type 'colour' this tool knows"),
    ({"fields": [field("الاسم", "single line")]}, "'الاسم' needs `name`: a link name has only English letters"),
    ({"fields": [field("Row", "number")]}, "Creator uses the name 'Row' itself"),
    ({"fields": [field("Full Name", "single line"), field("Full_name", "email")]}, "two fields would be called 'full_name'"),
    ({"fields": [field("Kind", "dropdown")]}, "'Kind' needs options"),
    ({"fields": [field("Who", "lookup")]}, "'Who' needs `lookup_to`, like 'leave-desk/Employee'"),
    ({"fields": [field("Who", "lookup", lookup_to="leave-desk/Nobody")]}, "the plan makes no form 'Nobody' in the new app 'leave-desk'"),
    ({"fields": [field("Who", "lookup", lookup_to="leave-desk/Employee", lookup_shows=["Salary"])]}, "'Who' shows 'Salary', which 'leave-desk/Employee' doesn't have"),
    ({"fields": [field("Who", "lookup", lookup_to="other-app/Employee")]}, "points into another app, which an app file can't say"),
    ({"fields": [field("Days", "subform")]}, "'Days' needs `columns`"),
    ({"fields": [field("Total", "number", formula="1 + 1")]}, "formulas are not written into an app file"),
    ({"fields": [STATUS], "reports": [{"label": "L", "columns": ["Nope"]}]}, "the list 'L' shows 'Nope', which 'Request' doesn't have"),
    ({"fields": [STATUS], "reports": [{"label": "L", "conditions": [{"field": "Status", "comparator": "equal", "value": "Lost"}]}]},
     "the list 'L': 'Status' is 'Lost': the options are Approved, New"),
])  # fmt: skip
def test_a_form_that_can_not_be_made_is_refused(change, wanted):
    assert any(wanted in m for m in said(form(**change), EMPLOYEE)), said(form(**change), EMPLOYEE)


def test_a_form_in_an_app_that_exists():
    org = world(creator={"desk": {"Employee": rows(("Full_Name", "single line"))}})
    new = form(app="desk", app_label=None, fields=[field("Who", "lookup", lookup_to="desk/Employee"), field("Scan", "file upload")])  # fmt: skip
    assert said(new, org=org) == []  # built by hand there, so any type goes
    assert said(form("Employee", app="desk"), org=org) == ["the Creator app 'desk' already has a form 'Employee'"]  # fmt: skip


def test_fields_and_functions_can_go_into_what_the_plan_makes():
    new = form()
    scan = item("app_field", "P-003", app="creator", where="leave-desk/Request", label="Scan", data_type="file upload")  # fmt: skip
    assert said(scan, new) == [] and said(function("book", where="leave-desk"), new) == []
    twice = scan.model_copy(update={"label": "Reason"})
    assert said(twice, new) == ["P-001 gives 'leave-desk/Request' a field 'Reason' already"]
    assert said(scan) == ["the connected Creator workspace has no app 'leave-desk'"]


# ---------------------------------------------------------------- Books


def module(**change):
    base = {"app": "books", "where": "cm_contract", "label": "Contract", "plural": "Contracts", "record_name": "Contract No.",
            "fields": [field("Customer", "lookup", lookup_to="contact", related_list="Contracts"), field("Fee", "amount")]}  # fmt: skip
    return item("app_module", "P-001", **base | change)


def test_a_custom_module_in_books():
    assert said(module()) == []
    assert any("Books Premium" in m for m in said(module(), level="warning"))
    later = item("app_field", "P-003", app="books", where="invoice", label="Contract", data_type="lookup", lookup_to="cm_contract")  # fmt: skip
    assert said(later, module()) == []
    assert said(later) == ["'Contract' points to 'cm_contract', which Books doesn't have"]


@pytest.mark.parametrize("change, wanted", [
    ({"where": "contract"}, "Books makes the name from the label: `where` has to be 'cm_contract'"),
    ({"label": "Yearly Maintenance Contract", "where": "cm_yearly_maintenance_contract"}, "Books allows 25 characters"),
    ({"plural": None}, "a custom module needs `plural` and `record_name`"),
    ({"fields": [field("Customer", "lookup")]}, "'Customer' needs `lookup_to`"),
    ({"fields": [field("Customer", "lookup", lookup_to="staff")]}, "'Customer' points to 'staff', which Books doesn't have"),
    ({"fields": [field("Fee", "money")]}, "Books has no field type 'money'"),
    ({"fields": [field("Total", "formula")]}, "'Total' needs `formula`"),
    ({"fields": [field("Fee", "amount", related_list="X")]}, "only a lookup gives the other record a related list"),
])  # fmt: skip
def test_a_module_that_books_would_refuse(change, wanted):
    assert any(wanted in m for m in said(module(**change))), said(module(**change))


def test_a_module_that_is_there_already():
    org = world(books={"cm_contract": custom(("Fee", "amount"))}, modules=["cm_contract"])
    assert "Books already has a module 'cm_contract'" in said(module(), org=org)


# ---------------------------------------------------------------- rules


@pytest.mark.parametrize("change, wanted", [
    ({"runs": "nope"}, "the plan has no function 'nope' in Zoho Creator for it to start"),
    ({"trigger": "schedule"}, "a schedule needs `every`"),
    ({"trigger": "button"}, "a button needs `label`"),
    ({"trigger": "field_input"}, "field_input needs the one field in on_fields"),
    ({"trigger": "create", "on_fields": ["Reason"]}, "on_fields means nothing for the trigger 'create'"),
    ({"on_fields": ["Nope"]}, "on_fields: 'Nope' does not exist on 'leave-desk/Request'"),
    ({"conditions": [{"field": "Nope", "comparator": "empty"}]}, "the rule asks for 'Nope', which does not exist there"),
    ({"where": "leave-desk/Nope"}, "the plan makes no form 'Nope' in the new app 'leave-desk'"),
])  # fmt: skip
def test_a_rule_that_can_not_work(change, wanted):
    it = rule(**{"runs": "book", "where": "leave-desk/Request"} | change)
    out = said(it, form(), function("book", where="leave-desk"))
    assert any(wanted in m for m in out), out


def test_a_rule_in_books_and_what_its_api_can_not_say():
    check = function("check_contract", "books", "cm_contract")
    ended = [{"field": "cf_fee", "comparator": "greater_than", "value": "100"}]
    it = rule("check_contract", "books", "cm_contract", trigger="edit", conditions=ended, on_fields=["cf_fee"])  # fmt: skip
    assert said(it, module(), check) == []
    assert any("don't say how its API takes its conditions and the fields it watches: the function's code checks the conditions" in m
               for m in said(it, module(), check, level="warning"))  # fmt: skip
    other = rule("check_contract", "books", "invoice")
    assert said(other, module(), check) == ["in Books a function belongs to one module: 'check_contract' is on 'cm_contract', the rule on 'invoice'"]  # fmt: skip
    typed = rule(
        "check_contract", "books", "cm_contract", trigger="field_input", on_fields=["cf_fee"]
    )
    assert "nothing can run in Books while somebody fills in a form" in said(typed, module(), check)


def test_a_rule_that_does_not_fit_the_code_it_starts():
    from test_commands import leave

    it = leave(source_where="leave-desk/Request")
    base = [it, form(), function("book_leave", where="leave-desk")]
    assert "works with one saved record, which the trigger 'schedule' doesn't give" in said(rule("book_leave", where="leave-desk/Request", trigger="schedule", every="day"), *base)[0]  # fmt: skip
    assert "writes back to the record, which is gone when the rule runs on delete" in said(rule("book_leave", where="leave-desk/Request", trigger="delete"), *base)[0]  # fmt: skip
    elsewhere = rule("book_leave", where="leave-desk/Employee")
    assert said(elsewhere, *base, EMPLOYEE) == ["it is on 'leave-desk/Employee', but P-005 starts from 'leave-desk/Request'"]  # fmt: skip


def test_the_plan_says_how_each_of_them_is_made():
    from copilot.planner.validate import delivery_for

    made = {"module": module(), "form": form(), "rule in books": rule("x", "books", "invoice"), "schedule in books": rule("x", "books", "invoice", trigger="schedule", every="day"),
            "rule in creator": rule("x")}  # fmt: skip
    assert {k: delivery_for(v) for k, v in made.items()} == {
        "module": "api", "form": "handoff", "rule in books": "api", "schedule in books": "handoff", "rule in creator": "handoff"}  # fmt: skip
    assert isinstance(made["form"], schema.AppModuleItem) and lookup("X")["ref_form"] == "X"
