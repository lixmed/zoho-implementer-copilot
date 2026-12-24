"""Fake orgs with known dependencies. `truth` is written by hand, from what the org would really do,
not from what the engine finds. References the engine is expected to miss are in it too.

truth: (edge type, name of the thing that refers to the target). Layouts are in `truth` like any
other reference. `dev` cases were used while building the engine. `held_out` cases were written
afterwards; see docs/evals.md for what the first run on them showed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from evals.orgs import Org, deals

REMOVE = {
    "kind": "remove_picklist_value",
    "module": "Deals",
    "field": "Stage",
    "value": "Negotiation",
}
DELETE = {"kind": "delete_field", "module": "Deals", "field": "Stage"}


@dataclass
class Case:
    id: str
    split: str  # dev | held_out
    about: str
    change: dict
    org: Org
    truth: set[tuple[str, str]]


_BUILDERS: list[tuple[str, Callable]] = []


def case(split: str):
    def add(fn):
        _BUILDERS.append((split, fn))
        return fn

    return add


def cases(split: str | None = None) -> list[Case]:
    out = []
    for s, fn in _BUILDERS:
        if split in (None, s):
            change, org, truth = fn()
            out.append(Case(fn.__name__, s, (fn.__doc__ or "").strip(), change, org, set(truth)))
    return out


# ================================================================ dev


@case("dev")
def one_of_each():
    """A condition, a field update, a blueprint, a function and a layout."""
    o = deals()
    o.place("Deals", "Stage")
    o.rule("Discount", "Deals", o.cond("Deals", "Stage", "Negotiation"))
    o.rule(
        "Reopen",
        "Deals",
        o.cond("Deals", "Stage", "Closed Lost"),
        [o.update("Back", "Deals", "Stage", "Negotiation")],
    )
    o.blueprint("Process", "Deals", "Stage", ("Qualification", "Negotiation", "Closed Won"))
    o.function(
        "commission",
        'deal = zoho.crm.getRecordById("Deals", id);\nif(deal.get("Stage") == "Negotiation")\n{\n\tinfo 1;\n}',
    )
    return (
        REMOVE,
        o,
        {
            ("condition", "Discount"),
            ("sets", "Back"),
            ("state", "Process"),
            ("code", "commission"),
            ("layout", "Deals layout"),
        },
    )


@case("dev")
def same_label_in_two_modules():
    """Leads has a Stage with a Negotiation option too. Only Deals changes."""
    o = deals()
    o.field("Leads", "Stage", type_="picklist", values=("New", "Negotiation"))
    o.rule("Deal rule", "Deals", o.cond("Deals", "Stage", "Negotiation"))
    o.rule(
        "Lead rule",
        "Leads",
        o.cond("Leads", "Stage", "Negotiation"),
        [o.update("Lead set", "Leads", "Stage", "Negotiation")],
    )
    o.function(
        "lead_fn",
        'lead = zoho.crm.getRecordById("Leads", id);\nif(lead.get("Stage") == "Negotiation")\n{\n\tinfo 1;\n}',
    )
    return REMOVE, o, {("condition", "Deal rule")}


@case("dev")
def field_used_only_in_a_formula():
    """Nothing refers to the field except a formula."""
    o = Org()
    o.field("Deals", "Discount", type_="percent")
    o.field(
        "Deals",
        "Net",
        type_="formula",
        formula={
            "expression": "${Deals.Amount} * (1 - ${Deals.Discount})",
            "return_type": "currency",
        },
    )
    o.field("Deals", "Discount_Reason")
    return (
        {"kind": "delete_field", "module": "Deals", "field": "Discount"},
        o,
        {("formula", "Deals.Net")},
    )


@case("dev")
def inactive_automation():
    """An inactive rule and an inactive blueprint still refer to the value."""
    o = deals()
    o.rule("Old rule", "Deals", o.cond("Deals", "Stage", "Negotiation"), active=False)
    o.blueprint("Old process", "Deals", "Stage", ("Negotiation",), status="Inactive")
    return REMOVE, o, {("condition", "Old rule"), ("state", "Old process")}


@case("dev")
def dynamic_field_name():
    """The code builds the field name at run time. No text search can find this."""
    o = deals()
    o.function(
        "sneaky",
        'deal = zoho.crm.getRecordById("Deals", id);\nkey = "St" + "age";\nif(deal.get(key) == "Nego" + "tiation")\n{\n\tinfo 1;\n}',
    )
    return REMOVE, o, {("code", "sneaky")}


@case("dev")
def criteria_texts_in_code():
    """The value inside a search criteria and inside a COQL query."""
    o = deals()
    o.function(
        "search",
        'x = zoho.crm.searchRecords("Deals","((Stage:equals:Negotiation)and(Amount:greater_than:10))");',
    )
    o.function("coql", "q = \"select id from Deals where Stage = 'Negotiation'\";\ninfo q;")
    o.function(
        "list",
        'deal = zoho.crm.getRecordById("Deals", id);\nopen = {"Qualification","Negotiation"};\nif(open.contains(deal.get("Stage")))\n{\n\tinfo 1;\n}',
    )
    return REMOVE, o, {("code", "search"), ("code", "coql"), ("code", "list")}


@case("dev")
def same_word_other_meaning():
    """ "Negotiation" in an email subject, in a comment, and as an option of another field."""
    o = deals()
    o.field("Deals", "Phase", type_="picklist", values=("Start", "Negotiation"))
    o.rule("Phase rule", "Deals", o.cond("Deals", "Phase", "Negotiation"))
    o.function(
        "mail",
        'sendmail\n[\n\tfrom: zoho.adminuserid\n\tto: "a@b.test"\n\tsubject: "Negotiation tips"\n\tmessage: "x"\n];',
    )
    o.function("comment", "// Stage used to be Negotiation here\ninfo 1;")
    return REMOVE, o, set()


@case("dev")
def blueprint_inputs_and_conditions():
    """A field that a transition asks for, checks, and depends on."""
    o = deals()
    o.field("Deals", "Discount", type_="percent")
    o.blueprint(
        "Asks",
        "Deals",
        "Stage",
        transitions=[
            {"name": "T", "during_inputs": [{"type": "field", "field": o.ref("Deals", "Discount")}]}
        ],
    )
    o.blueprint(
        "Checks",
        "Deals",
        "Stage",
        transitions=[{"name": "T", "criteria": o.cond("Deals", "Discount", "10", "greater_than")}],
    )
    o.blueprint("Entry", "Deals", "Stage", criteria=o.cond("Deals", "Discount", "5"))
    return (
        {"kind": "delete_field", "module": "Deals", "field": "Discount"},
        o,
        {("bp_input", "Asks"), ("bp_condition", "Checks"), ("bp_condition", "Entry")},
    )


@case("dev")
def triggers():
    """Field update trigger, date trigger and section trigger."""
    o = deals()
    o.field("Deals", "Closing", type_="date")
    o.place("Deals", "Closing")
    any_value = {
        "comparator": "${ANYVALUE}",
        "field": o.ref("Deals", "Closing"),
        "value": "${ANYVALUE}",
    }
    o.rule(
        "On change",
        "Deals",
        trigger="field_update",
        details={"criteria": {"group_operator": "AND", "group": [any_value]}},
    )
    o.rule(
        "Before date",
        "Deals",
        trigger="date_or_datetime",
        details={"field": o.ref("Deals", "Closing"), "unit": -1, "period": "weeks"},
    )
    o.rule("Section", "Deals", trigger="section_update", details={"section_ids": ["sec1"]})
    return (
        {"kind": "delete_field", "module": "Deals", "field": "Closing"},
        o,
        {
            ("trigger", "On change"),
            ("trigger", "Before date"),
            ("trigger", "Section"),
            ("layout", "Deals layout"),
        },
    )


@case("dev")
def related_module_condition():
    """A rule on Cases whose condition looks at the related deal."""
    o = deals()
    rel = {
        "relational_criteria": {
            "module_selection": "specific",
            "module": {"api_name": "Deals", "id": "m2"},
            "criteria": o.cond("Deals", "Stage", ["Negotiation", "Closed Won"]),
        }
    }
    o.rule("Case rule", "Cases", None, details2=rel)
    return REMOVE, o, {("condition", "Case rule")}


@case("dev")
def required_field_and_creating_code():
    """Code that creates deals, with and without the field, and an action that empties it."""
    o = deals()
    o.function("creates", 'm = Map();\nm.put("Deal_Name","x");\nzoho.crm.createRecord("Deals", m);')
    o.function(
        "creates_full",
        'm = Map();\nm.put("Stage","Qualification");\nzoho.crm.createRecord("Deals", m);',
    )
    o.function("creates_lead", 'zoho.crm.createRecord("Leads", Map());')
    o.rule("Clear", "Deals", None, [o.update("Empty it", "Deals", "Stage", None)])
    return (
        {"kind": "require_field", "module": "Deals", "field": "Stage"},
        o,
        {("creates", "creates"), ("creates", "creates_full"), ("sets", "Empty it")},
    )


@case("dev")
def deactivated_rule():
    """What stops, and what reacted to the field the rule sets."""
    o = deals()
    stop = o.update("Set lost", "Deals", "Stage", "Closed Lost")
    o.rule(
        "Target",
        "Deals",
        o.cond("Deals", "Deal_Name", "x"),
        [stop, o.function("only_here", "info 1;"), {"type": "tasks", "id": "t1", "name": "Call"}],
    )
    o.rule("Reacts", "Deals", o.cond("Deals", "Stage", "Closed Lost"))
    o.rule("Other", "Leads", o.cond("Leads", "Lead_Source", "Website"))
    return (
        {"kind": "deactivate_workflow", "workflow": "Target"},
        o,
        {
            ("stops", "Set lost"),
            ("stops", "only_here"),
            ("stops", "Call"),
            ("downstream", "Reacts"),
        },
    )


@case("dev")
def merge_field_in_an_action():
    """The task's name shows the field to people."""
    o = deals()
    o.rule(
        "Task",
        "Deals",
        o.cond("Deals", "Deal_Name", "x"),
        [{"type": "tasks", "id": "t1", "name": "Check ${Deals.Stage}"}],
    )
    return DELETE, o, {("text", "Task")}


@case("dev")
def blueprint_on_the_deleted_field():
    """The whole blueprint runs on the field."""
    o = deals()
    o.blueprint("Process", "Deals", "Stage", ("Negotiation",))
    return DELETE, o, {("controls", "Process")}


# ================================================================ held out


@case("held_out")
def lower_case_compare():
    """Code often lowers the case before comparing."""
    o = deals()
    o.function(
        "lower",
        'deal = zoho.crm.getRecordById("Deals", id);\nif(deal.get("Stage").toLowerCase() == "negotiation")\n{\n\tinfo 1;\n}',
    )
    return REMOVE, o, {("code", "lower")}


@case("held_out")
def api_call_from_code():
    """The code calls Zoho's own REST API instead of the built-in task."""
    o = deals()
    o.function(
        "rest",
        'r = invokeurl\n[\n\turl: "https://www.zohoapis.com/crm/v8/Deals/search?criteria=(Stage:equals:Negotiation)"\n\ttype: GET\n\tconnection: "crm"\n];',
    )
    o.function(
        "body",
        'p = \'{"data":[{"Stage":"Negotiation"}]}\';\nr = invokeurl\n[\n\turl: "https://www.zohoapis.com/crm/v8/Deals"\n\ttype: POST\n\tparameters: p\n\tconnection: "crm"\n];',
    )
    return REMOVE, o, {("code", "rest"), ("code", "body")}


@case("held_out")
def value_passed_as_an_argument():
    """The workflow passes the stage as an argument, so the code never names the field."""
    o = deals()
    fn = o.function("by_argument", 'if(stage == "Negotiation")\n{\n\tinfo 1;\n}', "String stage")
    o.rule("Calls it", "Deals", o.cond("Deals", "Deal_Name", "x"), [fn])
    return REMOVE, o, {("code", "by_argument")}


@case("held_out")
def value_from_an_org_variable():
    """The stage name is stored in an org variable, outside the code."""
    o = deals()
    o.function(
        "variable",
        'deal = zoho.crm.getRecordById("Deals", id);\nif(deal.get("Stage") == zoho.crm.getOrgVariable("review_stage"))\n{\n\tinfo 1;\n}',
    )
    return REMOVE, o, {("code", "variable")}


@case("held_out")
def display_name_differs():
    """Shown as "Offer sent", stored as "Proposal". Automation uses the stored value, people say the other."""
    o = deals("Qualification", ("Offer sent", "Proposal"), "Closed Won")
    o.rule("Stored", "Deals", o.cond("Deals", "Stage", "Proposal"))
    o.rule("Shown", "Deals", o.cond("Deals", "Stage", "Offer sent"))
    o.function(
        "stored_fn",
        'deal = zoho.crm.getRecordById("Deals", id);\nif(deal.get("Stage") == "Proposal")\n{\n\tinfo 1;\n}',
    )
    return (
        {**REMOVE, "value": "offer sent"},
        o,
        {("condition", "Stored"), ("condition", "Shown"), ("code", "stored_fn")},
    )


@case("held_out")
def arabic_value():
    """Not every org is in English."""
    o = deals("تأهيل", "تفاوض", "مغلق")
    o.rule("قاعدة الخصم", "Deals", o.cond("Deals", "Stage", "تفاوض"))
    o.function(
        "arabic",
        'deal = zoho.crm.getRecordById("Deals", id);\nif(deal.get("Stage") == "تفاوض")\n{\n\tinfo 1;\n}',
    )
    return {**REMOVE, "value": "تفاوض"}, o, {("condition", "قاعدة الخصم"), ("code", "arabic")}


@case("held_out")
def not_equal_and_is_empty():
    """Negative conditions refer to the value too. "Is not empty" does not."""
    o = deals()
    o.rule("Not", "Deals", o.cond("Deals", "Stage", "Negotiation", "not_equal"))
    o.rule("Filled", "Deals", o.cond("Deals", "Stage", "${NOTEMPTY}"))
    return REMOVE, o, {("condition", "Not")}


@case("held_out")
def similar_names():
    """Deleting Stage must not drag in Stage_History, Old_Stage or Last_Stage_Change."""
    o = deals()
    for api in ("Stage_History", "Old_Stage", "Last_Stage_Change"):
        o.field("Deals", api)
    o.field(
        "Deals",
        "Summary",
        type_="formula",
        formula={
            "expression": "Concat(${Deals.Stage_History},${Deals.Old_Stage})",
            "return_type": "string",
        },
    )
    o.rule("History rule", "Deals", o.cond("Deals", "Stage_History", "x"))
    o.function(
        "history",
        'deal = zoho.crm.getRecordById("Deals", id);\ninfo deal.get("Stage_History") + deal.get("Old_Stage");',
    )
    o.function("real", 'deal = zoho.crm.getRecordById("Deals", id);\ninfo deal.get("Stage");')
    return DELETE, o, {("code", "real")}


@case("held_out")
def formula_by_label():
    """Formulas show labels with spaces, here "Deal Discount" for Discount_c."""
    o = Org()
    o.field("Deals", "Discount_c", "Deal Discount", "percent")
    o.field(
        "Deals",
        "Net",
        type_="formula",
        formula={"expression": "Amount*(1-${Deals.Deal Discount})", "return_type": "currency"},
    )
    return (
        {"kind": "delete_field", "module": "Deals", "field": "Deal Discount"},
        o,
        {("formula", "Deals.Net")},
    )


@case("held_out")
def escalation_and_scheduled_actions():
    """A field update run by a blueprint's escalation, and one run by a scheduled action."""
    o = deals()
    a, b = (
        o.update("Escalate", "Deals", "Stage", "Negotiation"),
        o.update("Later", "Deals", "Stage", "Negotiation"),
    )
    o.blueprint("Esc", "Deals", "Stage", ("Qualification",))
    bp = next(iter(o.blueprints.values()))
    bp["states"][0]["state_escalation"] = {
        "trigger_details": [
            {
                "actions": [
                    {
                        "type": "field_updates",
                        "id": "x",
                        "details": {"id": a["id"], "name": "Escalate"},
                    }
                ]
            }
        ]
    }
    o.rule(
        "Sched",
        "Deals",
        o.cond("Deals", "Deal_Name", "x"),
        scheduled_actions=[{"id": "s", "actions": [b]}],
    )
    return REMOVE, o, {("sets", "Escalate"), ("sets", "Later")}


@case("held_out")
def multi_select_update():
    """A field update that writes several options at once."""
    o = Org()
    o.field("Leads", "Interests", type_="multiselectpicklist", values=("Villa", "Flat", "Office"))
    o.rule(
        "Tag",
        "Leads",
        o.cond("Leads", "Interests", "Flat", "contains"),
        [o.update("Set both", "Leads", "Interests", ["Villa", "Office"])],
    )
    return (
        {"kind": "remove_picklist_value", "module": "Leads", "value": "Villa"},
        o,
        {("sets", "Set both")},
    )


@case("held_out")
def helper_function():
    """A wrapper calls a helper; only the helper names the value."""
    o = deals()
    o.function(
        "helper",
        'deal = zoho.crm.getRecordById("Deals", id);\nreturn deal.get("Stage") == "Negotiation";',
    )
    o.function("wrapper", "x = automation.helper(id);\ninfo x;")
    return REMOVE, o, {("code", "helper")}


@case("held_out")
def two_modules_in_one_function():
    """Reads a lead's Stage and writes a deal's amount. Deals.Stage is not used."""
    o = deals()
    o.field("Leads", "Stage", type_="picklist", values=("New", "Negotiation"))
    o.function(
        "mixed",
        'lead = zoho.crm.getRecordById("Leads", id);\nif(lead.get("Stage") == "Negotiation")\n{\n\tzoho.crm.updateRecord("Deals", id, {"Amount":1});\n}',
    )
    return REMOVE, o, set()
