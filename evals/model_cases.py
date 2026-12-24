"""Cases for the model evals, with hand-written answers. `held_out` is never used while changing a
prompt: run it only to report a number."""

from __future__ import annotations

from dataclasses import dataclass, field

# What the model can look up in the product through the metadata tools. The same for every sentence.
ORG = {
    "modules": ["Leads", "Deals", "Accounts", "Contacts", "Properties"],
    "fields": {
        "Leads": {"Lead_Source": ["Website", "Referral", "Trade Show", "Cold Call"], "Lead_Status": ["New", "Contacted", "Qualified", "Lost"],
                  "Budget": "currency", "Phone": "phone", "Fax": "phone", "Notes_Internal": "textarea"},
        "Deals": {"Stage": ["Qualification", "Negotiation", "Closed Won", "Closed Lost"], "Priority": ["High", "Normal", "Low"],
                  "Commission": "currency", "Closing_Date": "date", "Discount": "percent", "Old_Reference": "text"},
        "Accounts": {"Industry": ["Retail", "Construction", "Other"], "Priority": ["High", "Normal", "Low"], "Fax": "phone"},
        "Contacts": {"Phone": "phone", "Birthday": "date"},
        "Properties": {"Asking_Price": "currency", "Status": ["Available", "Reserved", "Sold"]},
    },
    "workflow_rules": ["Hot lead call", "Discount approval", "Birthday greeting", "Deal reopened"],
}  # fmt: skip


@dataclass
class IntentCase:
    id: str
    split: str
    sentence: str
    answer: str  # change | ask | not_a_change
    change: dict = field(default_factory=dict)


def _c(id_, split, sentence, kind, **change):
    return IntentCase(id_, split, sentence, "change", {"kind": kind, **change})


def _ask(id_, split, sentence):
    return IntentCase(id_, split, sentence, "ask")


def _no(id_, split, sentence):
    return IntentCase(id_, split, sentence, "not_a_change")


INTENTS = [
    _c("remove-stage", "dev", "Please remove the Negotiation stage from deals.", "remove_picklist_value", module="Deals", field="Stage", value="Negotiation"),
    _c("rename-option", "dev", "In lead source, 'Cold Call' should be called 'Outbound' from now on.", "rename_picklist_value", module="Leads", field="Lead_Source", value="Cold Call", new_name="Outbound"),
    _c("delete-field", "dev", "Nobody has used the old reference on deals for years, you can delete it.", "delete_field", module="Deals", field="Old_Reference"),
    _c("hide-field", "dev", "Can you hide the internal notes on leads? Keep the data please.", "hide_field", module="Leads", field="Notes_Internal"),
    _c("require-field", "dev", "Agents must not be able to save a deal without a closing date.", "require_field", module="Deals", field="Closing_Date"),
    _c("switch-off", "dev", "Stop sending the birthday greeting automation, customers complain.", "deactivate_workflow", workflow="Birthday greeting"),
    _c("change-type", "dev", "The discount on deals should be an amount in currency, not a percentage.", "change_field_type", module="Deals", field="Discount", new_type="currency"),
    _ask("which-priority", "dev", "We don't need the Low priority any more."),
    _ask("which-fax", "dev", "Please delete the fax field."),
    _ask("vague", "dev", "The deal stages are a mess, can you clean them up a bit?"),
    _ask("no-such-value", "dev", "Remove the 'On Hold' stage from deals."),
    _no("new-field", "dev", "We want to track the number of bedrooms on each property."),
    _no("report", "dev", "Send me a list of all deals we closed last month."),
    _no("small-talk", "dev", "Thanks for the quick call yesterday, the team liked the demo."),
    _c("remove-status", "held_out", "'Reserved' isn't a status we use for properties, take it out.", "remove_picklist_value", module="Properties", field="Status", value="Reserved"),
    _c("rename-label", "held_out", "On properties, the asking price should be labelled 'List price'.", "rename_field", module="Properties", field="Asking_Price", new_name="List price"),
    _c("drop-rule", "held_out", "We approve discounts by phone now, so the discount approval workflow can be turned off.", "deactivate_workflow", workflow="Discount approval"),
    _c("mandatory-budget", "held_out", "Budget has to be filled in for every lead.", "require_field", module="Leads", field="Budget"),
    _c("other-language", "held_out", "Bitte entfernen Sie die Branche 'Retail' bei den Firmen.", "remove_picklist_value", module="Accounts", field="Industry", value="Retail"),
    _ask("which-phone", "held_out", "Make the phone number mandatory."),
    _ask("which-field", "held_out", "The date on deals is confusing, call it something else."),
    _ask("two-readings", "held_out", "Get rid of the lost ones, we only want the active ones."),
    _no("new-option", "held_out", "Add 'Instagram' as a lead source."),
    _no("question", "held_out", "How many leads can we store on our plan?"),
]  # fmt: skip


@dataclass
class Want:
    """One requirement counts as satisfied if something that cites its unit also matches this."""

    unit: int  # 1-based sentence number
    what: str
    kinds: tuple[str, ...]
    pattern: str  # searched in the JSON of the item, ignoring case
    module: str | None = None


@dataclass
class PlanCase:
    id: str
    split: str
    sentences: list[str]
    wants: list[Want]
    allowed: tuple[str, ...] = ()  # patterns for reasonable extra items


PLANS = [
    PlanCase(
        "hot-leads", "dev",
        ["Agents must mark how interested each lead is: hot, warm or cold.",
         "When a lead is marked hot, the agent needs a task to call within one day.",
         "Trade fairs are a new lead source.",
         "Nobody should be able to enter a negative budget.",
         "Our website stays as it is."],
        [Want(1, "a picklist with the three options", ("field",), r"hot.*warm.*cold", "Leads"),
         Want(2, "a workflow with a task due in one day", ("workflow",), r"\"task\".*\"due_in_days\": ?1\b", "Leads"),
         Want(3, "a new option on the existing lead source", ("picklist_change",), r"Lead_Source.*fair", "Leads"),
         Want(4, "a validation rule on the budget", ("validation_rule",), r"budget"),
         Want(5, "left out on purpose", ("out_of_scope",), r".")],
        (r"placement|layout",),
    ),
    PlanCase(
        "commission", "dev",
        ["We pay a commission of 2% on every deal that is won, and it should be filled in automatically.",
         "Some partners get a different rate.",
         "Every night the list of sold properties must be sent to our accounting system."],
        [Want(1, "a function or formula that calculates it", ("function", "field"), r"commission", None),
         Want(2, "a question about which partners and rates", ("question",), r"partner|rate"),
         Want(3, "a developer ticket or function, not a promise", ("ticket", "function"), r"account")],
        (r"commission", r"partner", r"account", r"connection"),
    ),
    PlanCase(
        "viewings", "held_out",
        ["We need a place to record viewings of a property, with the date, the lead and some feedback.",
         "After a viewing the agent should be reminded to ask for feedback.",
         "Only managers may delete viewings.",
         "It should look nice."],
        [Want(1, "a module or fields for viewings", ("module", "field"), r"viewing"),
         Want(2, "a workflow", ("workflow",), r"feedback|viewing"),
         Want(3, "a permission, done by hand or asked about", ("other_ui", "question", "ticket"), r"manager|permission|profile|delet"),
         Want(4, "a question or out of scope, not an invented item", ("question", "out_of_scope"), r".")],
        (r"viewing",),
    ),
    PlanCase(
        "handover", "held_out",
        ["When a deal is won, the office wants to get an email with the property and the buyer.",
         "The buyer's contact details must never appear in that email.",
         "Deals without a closing date cause trouble, it has to be filled in."],
        [Want(1, "a workflow with an email", ("workflow", "other_ui", "function"), r"email|notification"),
         Want(2, "the limit is written down where the email is built, or asked about", ("workflow", "other_ui", "function", "question", "ticket"), r"contact|phone|detail|personal"),
         Want(3, "the closing date becomes required", ("layout", "validation_rule", "field"), r"Closing_Date")],
        (r"email|template|connection",),
    ),
]  # fmt: skip
