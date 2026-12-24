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


def tables_md() -> str:
    """The tables as shown in docs/impact.md."""
    out = ["| Reference | " + " | ".join(k.replace("_", " ") for k in KINDS) + " | Minutes |",
           "|---" * (len(KINDS) + 2) + "|"]  # fmt: skip
    for rule in RULES.values():
        cells = " | ".join(s or "–" for s in rule.severity)
        out.append(f"| {rule.title} | {cells} | {rule.minutes[0]}–{rule.minutes[1]} |")
    out += ["", "| When a workflow rule is deactivated | Severity | Minutes |", "|---|---|---|"]
    for severity, rule in WORKFLOW_RULES.values():
        out.append(f"| {rule.title} | {severity} | {rule.minutes[0]}–{rule.minutes[1]} |")
    return "\n".join(out)
