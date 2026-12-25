"""How severe a reference is, what to do about it, and how long that may take.

Plain tables, so anyone can look up why a finding got its severity. docs/impact.md shows the same
tables, and a test keeps the two in step. The minutes are rough estimates by the author, not
measurements.
"""

from __future__ import annotations

from typing import NamedTuple

H, M, L, _ = "high", "medium", "low", None

KINDS = (
    "hide_field", "delete_field", "rename_field", "change_field_type", "require_field",
    "rename_picklist_value", "remove_picklist_value",
)  # fmt: skip


class Rule(NamedTuple):
    title: str
    severity: tuple  # one per KINDS; None = not a finding for that change
    why: str
    action: str
    minutes: tuple[int, int]


RULES: dict[str, Rule] = {
    #                                         hide del name type req renV remV
    "trigger": Rule("Workflow trigger", (M, H, L, H, _, M, H),
        "the rule starts when this changes", "Choose a new trigger for the rule, or retire it.", (10, 20)),
    "condition": Rule("Workflow condition", (M, H, L, H, _, M, H),
        "the rule decides whether to run by comparing with this", "Update the condition, or retire the rule.", (10, 20)),
    "sets": Rule("Field update action", (M, H, L, H, _, M, H),
        "automation writes this", "Change what the action writes, or remove the action from its rules.", (5, 15)),
    "sets_empty": Rule("Field update action that clears the field", (_, _, _, _, H, _, _),
        "automation empties a field that is about to be required", "Make the action write a value, or remove it.", (5, 15)),
    "state": Rule("Blueprint state", (_, _, _, _, _, M, H),
        "a step of a blueprint stands for this value", "Redesign the blueprint around the change. Only possible by hand in Zoho.", (20, 60)),
    "controls": Rule("Blueprint built on the field", (H, H, L, H, _, _, _),
        "the whole blueprint runs on this field", "Rebuild the blueprint on another field, or retire it. By hand in Zoho.", (60, 180)),
    "bp_condition": Rule("Blueprint condition", (M, H, L, H, _, M, H),
        "a blueprint or transition compares with this", "Update the condition. By hand in Zoho.", (10, 20)),
    "bp_input": Rule("Blueprint transition input", (M, H, L, H, L, _, _),
        "people must fill this in during a transition", "Change what the transition asks for. By hand in Zoho.", (10, 20)),
    "formula": Rule("Formula field", (L, H, L, H, _, _, _),
        "a formula calculates with this", "Rewrite the formula.", (10, 30)),
    "code": Rule("Deluge function", (M, H, L, H, _, M, H),
        "the code uses this by name", "Change and test the function.", (30, 90)),
    "code_weak": Rule("Deluge function (weak match)", (L, L, L, L, _, L, M),
        "the code contains the name, but it may mean something else", "Read the lines shown and decide whether they are about this.", (10, 30)),
    "code_field": Rule("Deluge function that uses the field", (_, _, _, _, _, L, L),
        "the code uses the field but this value was not found in it. It could build the value at run time", "Read the function and check which values it expects.", (10, 20)),
    "creates": Rule("Deluge function that creates records without the field", (_, _, _, _, H, _, _),
        "records created without a required field may be rejected", "Make the function fill the field.", (30, 60)),
    "creates_with": Rule("Deluge function that creates records", (_, _, _, _, L, _, _),
        "it mentions the field, but maybe not on every path", "Check that the field is always filled.", (10, 20)),
    "text": Rule("Merge field in a workflow action", (M, M, M, L, _, _, _),
        "the name of an action contains this as a merge field", "Check the action's text.", (5, 10)),
    "layout": Rule("Layout", (L, L, L, L, L, L, L),
        "people see it on this layout", "Part of making the change itself.", (5, 10)),
}  # fmt: skip

# For deactivate_workflow, which has no row of its own above.
WORKFLOW_RULES: dict[str, tuple[str, Rule]] = {
    "stops": (M, Rule("Action that stops", (), "the rule runs this action",
        "Decide whether something else must do this.", (10, 20))),
    "stops_only": (H, Rule("Function that nothing else starts", (), "no other rule or blueprint that was read runs this function",
        "Decide whether something else must run it.", (15, 45))),
    "downstream": (M, Rule("Automation that reacts to what the rule writes", (), "it uses a field this rule sets",
        "Check whether it still works when the field is no longer set.", (10, 30))),
}  # fmt: skip

# ---------------------------------------------------------------- changes in a Creator app

CREATOR_KINDS = (*KINDS, "delete_form", "delete_report")
CREATOR_RULES: dict[str, Rule] = {
    #                                         hide del name type req renV remV form report
    "lookup": Rule("Lookup or subform in another form", (_, _, _, _, _, _, _, H, _),
        "another form gets its records from this one", "Decide what the other form should point to, and move its data first.", (30, 90)),
    "lookup_shows": Rule("Lookup that shows the field", (L, H, _, M, _, _, _, H, _),
        "people pick records in another form by what this field says", "Choose another display field for the lookup.", (5, 15)),
    "lookup_filter": Rule("Lookup that filters by the field", (M, H, L, H, _, M, H, H, _),
        "the lookup decides with this which records people can pick", "Change the condition of the lookup.", (5, 15)),
    "two_way": Rule("Two-way lookup", (_, H, _, H, _, _, _, _, _),
        "the other form shows its related records through this field", "Remove or rebuild the related field on the other form first.", (15, 45)),
    "formula": Rule("Formula field", (L, H, L, H, _, M, H, H, _),
        "a formula calculates with this", "Rewrite the formula.", (10, 30)),
    "default": Rule("Default value of the field", (_, _, _, _, _, M, H, _, _),
        "new records start with this option", "Choose another default.", (2, 5)),
    "report_of": Rule("Report on the form", (_, _, _, _, _, _, _, H, _),
        "the report lists the records of this form", "Agree which reports may go, or rebuild them on another form.", (15, 45)),
    "filter": Rule("Report condition", (M, H, L, H, _, M, H, H, _),
        "the report decides with this which records or buttons it shows", "Change the condition of the report.", (10, 20)),
    "column": Rule("Report column", (L, M, L, L, _, _, _, M, _),
        "people see it in this report", "Take the column out, or show something else.", (5, 10)),
    "sort": Rule("Report grouping, sorting or filter", (L, M, L, M, _, _, _, M, _),
        "the report is arranged by this", "Choose another field to group, sort or filter by.", (5, 10)),
    "workflow_of": Rule("Workflow of the form", (_, _, _, _, _, _, _, M, _),
        "it belongs to the form, so what it does stops", "Check whether something else must do this.", (10, 30)),
    "trigger": Rule("Workflow trigger", (M, H, L, H, _, _, _, H, _),
        "the workflow starts with this", "Choose a new trigger for the workflow, or retire it.", (10, 20)),
    "condition": Rule("Workflow condition", (M, H, L, H, _, M, H, H, _),
        "the workflow decides whether to run by comparing with this", "Update the condition, or retire the workflow.", (10, 20)),
    "step": Rule("Workflow step that uses the field", (M, H, L, H, _, M, H, H, _),
        "a field rule, mail or approval uses this", "Change the step.", (5, 15)),
    "hides": Rule("Field rule that hides or locks the field", (_, _, _, _, H, _, _, _, _),
        "people can't fill in what is about to be required", "Show and unlock the field, or fill it in a script.", (5, 15)),
    "near": Rule("Option next to the field", (_, _, _, _, _, L, M, _, _),
        "the field and the option are both in it, but this tool can't tell how they belong together", "Open it and check whether it uses the option.", (5, 15)),
    "code": Rule("Script", (M, H, L, H, _, M, H, H, H),
        "the script uses this by name", "Change and test the script.", (30, 90)),
    "code_weak": Rule("Script (weak match)", (L, L, L, L, _, L, M, L, M),
        "the script contains the name, but it may mean something else", "Read the lines shown and decide whether they are about this.", (10, 30)),
    "code_field": Rule("Script that uses the field", (_, _, _, _, _, L, L, _, _),
        "the script uses the field but this option was not found with it. It could build the text at run time", "Read the script and check which options it expects.", (10, 20)),
    "adds": Rule("Script that adds records without the field", (_, _, _, _, H, _, _, _, _),
        "whether Creator rejects the record or leaves the field empty was not tested", "Make the script fill the field.", (15, 45)),
    "page": Rule("Page", (M, M, L, M, _, L, M, M, M),
        "the content of the page has the name in it", "Open the page and check what it shows.", (15, 45)),
    "outside": Rule("Code that uses it through the API", (M, H, L, H, _, M, H, H, H),
        "the code reads or writes it through Creator's API", "Change and test that code together with the app.", (30, 90)),
    "outside_weak": Rule("Code that uses the form through the API", (L, L, L, L, _, L, L, _, L),
        "it works with the form, but this name was not found in it", "Read it and check what it expects.", (10, 20)),
    "outside_adds": Rule("Code that adds records through the API without the field", (_, _, _, _, H, _, _, _, _),
        "records without a required field may be rejected", "Make the code fill the field.", (30, 60)),
    "permission": Rule("Permission set", (L, L, L, L, _, _, _, L, L),
        "it says who can see this", "Part of making the change itself.", (2, 5)),
    "other": Rule("Part of the export this tool doesn't know", (L, M, L, M, L, L, M, M, M),
        "the name is in it, but what it does was not read", "Look at it in Creator.", (10, 30)),
}  # fmt: skip
CREATOR_WORKFLOW_RULES: dict[str, tuple[str, Rule]] = {
    "button": (M, Rule("Button in a report", (), "the report has a button that starts this workflow",
        "Take the button out of the report, or let it start something else.", (5, 10))),
    "runs": (M, Rule("Function it runs", (), "the workflow calls this function",
        "Decide whether something else must run it.", (10, 30))),
    "downstream": (M, Rule("Reads what the workflow writes", (), "it uses a field this workflow sets",
        "Check whether it still works when the field is no longer set.", (10, 30))),
}  # fmt: skip
CREATOR_NOT_CHECKED = (
    ("Records", "this tool has no permission to read records, so it can't count the ones affected"),
    ("Changes made after the export", "scripts, workflows and pages have no API, so only the exported file was read"),
    ("Texts of mails and templates", "merge fields are read, names in ordinary sentences are not"),
    ("Field layout on web, phone and tablet, and translations", "not read by this tool"),
    ("Published forms and reports, and pages of other websites that show them", "can't be seen in the export"),
    ("Zoho Flow, Zoho Analytics and other services that use the app", "outside Zoho Creator"),
)  # fmt: skip

# ---------------------------------------------------------------- changes in any other app

APP_KINDS = (*KINDS, "delete_form")
APP_RULES: dict[str, Rule] = {
    #                                         hide del name type req renV remV form
    "own_code": Rule("Function inside the app", (M, H, L, H, _, M, H, H),
        "the code uses this by name", "Change and test the function.", (30, 90)),
    "own_field": Rule("Function that uses the field", (_, _, _, _, _, L, L, _),
        "the function uses the field but this option was not found in it. It could build the text at run time", "Read the function and check which options it expects.", (10, 20)),
    "outside": Rule("Code in another app that uses it", (M, H, L, H, _, M, H, H),
        "the code reads or writes it through the app's API", "Change and test that code together with the app.", (30, 90)),
    "outside_weak": Rule("Code in another app that uses the module", (L, L, L, L, _, L, L, _),
        "it works with the module, but this name was not found in it", "Read it and check what it expects.", (10, 20)),
    "label": Rule("Code that finds the field by its label", (_, _, H, _, _, _, _, _),
        "the code uses the name that people see, which is about to change", "Make the code use the field's id or API name first.", (15, 45)),
    "adds": Rule("Code that adds records without the field", (_, _, _, _, H, _, _, _),
        "records without a required field may be rejected", "Make the code fill the field.", (30, 60)),
    "lookup": Rule("Lookup in another form", (_, _, _, _, _, _, _, H),
        "another form gets its records from this one", "Decide what the other form should point to, and move its data first.", (30, 90)),
    "lookup_shows": Rule("Lookup that shows the field", (L, H, _, M, _, _, _, _),
        "people pick records in another form by what this field says", "Choose another field for the lookup.", (5, 15)),
}  # fmt: skip
APP_NOT_CHECKED = (
    ("Records", "this tool has no permission to read records, so it can't count the ones affected"),
    ("Layouts, reports, templates, validation rules and approvals of the app", "not read by this tool"),
    ("Zoho Flow, Zoho Analytics and other services that use the app", "can't be seen from here"),
)  # fmt: skip

# ---------------------------------------------------------------- integrations of the plan, for a change in any app

PLAN_RULES: dict[str, Rule] = {
    #                                         hide del name type req renV remV form report
    "uses": Rule("Integration in the plan", (M, H, L, H, _, _, _, H, H),
        "the integration reads it, fills it, or finds records with it", "Change the mapping in the plan. The code is generated from it again.", (15, 45)),
    "adds": Rule("Integration that creates records without the field", (_, _, _, _, H, _, _, _, _),
        "records without a required field may be rejected", "Add the field to the integration's mapping.", (10, 30)),
    "writes": Rule("Integration that writes the option", (_, _, _, _, _, M, H, _, _),
        "it puts exactly this option into the field", "Choose another option in the integration's mapping.", (5, 15)),
    "passes": Rule("Integration that copies the option", (_, _, _, _, _, M, L, _, _),
        "the other app gets the option as text, and may not know a new one", "Check that the other app accepts the new option.", (5, 15)),
    "starts": Rule("Integration that may start with it", (L, M, L, M, _, M, M, _, _),
        "what starts the integration mentions this", "Check the condition that starts the integration.", (10, 20)),
    "compares": Rule("Rule in the plan", (M, H, L, H, _, M, H, H, _),
        "it decides when code starts, what a list shows, or which records are read", "Change the rule in the plan, and in the app if it is built already.", (10, 20)),
    "points": Rule("Lookup in the plan", (L, H, L, M, _, _, _, H, _),
        "a planned lookup points to the form, or shows the field", "Let the lookup point to another form, or show another field.", (10, 20)),
}  # fmt: skip

INACTIVE = "inactive or not attached to anything active: nothing runs it now, but it would break if switched on again"
INACTIVE_MINUTES = (5, 10)

# Never read by this tool, so listed in every report.
NOT_CHECKED = (
    ("Records", "this tool has no permission to read records, so it can't count the ones affected"),
    ("Validation rules", "no public API"),
    ("Custom buttons and links", "no public API (a button's Deluge function is checked)"),
    ("Reports and dashboards", "not read by this tool"),
    ("Custom views and filters", "not read by this tool"),
    (
        "Contents of email, webhook, task, create-record and other actions",
        "only their names are read",
    ),
    ("Email, inventory and mail merge templates", "not read by this tool"),
    ("Approval processes", "not read by this tool"),
    ("Assignment, scoring, layout and other rules", "not read by this tool"),
    ("Connected workflows", "not read by this tool"),
    ("Sales pipelines and forecasts", "not read by this tool"),
    ("Webforms and imports", "not read by this tool"),
    ("Client scripts and widgets", "not read by this tool"),
    ("Formulas and roll-up fields in other modules", "only the changed module's fields are read"),
    ("Zoho Flow", "outside Zoho CRM"),
    ("Zoho Analytics, Desk and other Zoho apps", "outside Zoho CRM"),
    ("External integrations that use the API", "can't be seen from inside Zoho CRM"),
)


def severity_for(cls: str, kind: str) -> str | None:
    return RULES[cls].severity[KINDS.index(kind)]


def creator_severity(cls: str, kind: str) -> str | None:
    return CREATOR_RULES[cls].severity[CREATOR_KINDS.index(kind)]


def app_severity(cls: str, kind: str) -> str | None:
    return APP_RULES[cls].severity[APP_KINDS.index(kind)]


def plan_severity(cls: str, kind: str) -> str | None:
    return PLAN_RULES[cls].severity[CREATOR_KINDS.index(kind)]


def tables_md() -> str:
    """The tables for CRM as shown in docs/impact.md."""
    return _tables(KINDS, RULES, "When a workflow rule is deactivated", WORKFLOW_RULES)


def creator_tables_md() -> str:
    return _tables(CREATOR_KINDS, CREATOR_RULES, "When a workflow is deactivated", CREATOR_WORKFLOW_RULES)  # fmt: skip


def app_tables_md() -> str:
    return _tables(APP_KINDS, APP_RULES)


def plan_tables_md() -> str:
    return _tables(CREATOR_KINDS, PLAN_RULES)


def _tables(kinds, rules, title: str = "", workflow_rules=None) -> str:
    out = ["| Reference | " + " | ".join(k.replace("_", " ") for k in kinds) + " | Minutes |",
           "|---" * (len(kinds) + 2) + "|"]  # fmt: skip
    for rule in rules.values():
        cells = " | ".join(s or "–" for s in rule.severity)
        out.append(f"| {rule.title} | {cells} | {rule.minutes[0]}–{rule.minutes[1]} |")
    if not workflow_rules:
        return "\n".join(out)
    out += ["", f"| {title} | Severity | Minutes |", "|---|---|---|"]
    for severity, rule in workflow_rules.values():
        out.append(f"| {rule.title} | {severity} | {rule.minutes[0]}–{rule.minutes[1]} |")
    return "\n".join(out)
