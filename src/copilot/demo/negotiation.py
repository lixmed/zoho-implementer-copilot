"""A fake live org where several things depend on the deal stage "Negotiation". Invented data.

Used by `copilot demo` and the tests. The commission function is the hidden one: nothing in its
name, in the workflow rules or in the blueprint says that it cares about this stage.
"""

from __future__ import annotations

from copilot.demo.fakezoho import FakeOrg

STAGES = ("Qualification", "Negotiation", "Closed Won", "Closed Lost")

COMMISSION = """void automation.calculate_commission(String deal_id)
{
	// Negotiation bonus agreed with Sara, call her on +1 555 010 7777
	deal = zoho.crm.getRecordById("Deals", deal_id.toLong());
	rate = 0.02;
	if(deal.get("Stage") == "Negotiation")
	{
		rate = 0.03;
		info "Extra rate approved by Omar Haddad, account 4150868000000225013";
	}
	update = Map();
	update.put("Commission",ifnull(deal.get("Amount"),0) * rate);
	zoho.crm.updateRecord("Deals", deal_id.toLong(), update);
}
"""
LEAD_SCORE = """void automation.score_lead(String lead_id)
{
	lead = zoho.crm.getRecordById("Leads", lead_id.toLong());
	info lead.get("Lead_Source");
}
"""


def add_stage(org: FakeOrg) -> None:
    """Deals.Stage with its options, on the layout."""
    options = [
        {"id": f"st{n}", "display_value": s, "actual_value": s} for n, s in enumerate(STAGES, 1)
    ]
    org.fields["Deals"]["Stage"] = {
        "id": "f12", "api_name": "Stage", "field_label": "Stage", "data_type": "picklist"}  # fmt: skip
    org.picklists["f12"] = options
    org.layouts["Deals"][0]["sections"][0]["fields"].append(
        {"id": "f12", "api_name": "Stage", "required": True}
    )


def live_org(api_domain: str) -> FakeOrg:
    org = FakeOrg(api_domain)
    add_stage(org)
    stage = {"api_name": "Stage", "id": "f12"}
    org.org_functions = {"calculate_commission": "fn1", "score_lead": "fn2"}
    org.function_code = {"calculate_commission": COMMISSION, "score_lead": LEAD_SCORE}
    org.actions = {
        "fu1": {"kind": "field_updates", "name": "Back to negotiation", "module": {"api_name": "Deals", "id": "m2"},
                "field": stage, "type": "static", "value": "Negotiation", "associated": True},
        "fu2": {"kind": "field_updates", "name": "Set website source", "module": {"api_name": "Leads", "id": "m1"},
                "field": {"api_name": "Lead_Source", "id": "f2"}, "type": "static", "value": "Website", "associated": True},
    }  # fmt: skip
    org.workflows = {
        "wf1": _rule("wf1", "Discount approval", "Deals", "edit", stage, "Negotiation",
                     [{"type": "tasks", "id": "t1", "name": "Approve the discount"}]),
        "wf2": _rule("wf2", "Deal reopened", "Deals", "edit", stage, "Closed Lost",
                     [{"type": "field_updates", "id": "fu1", "name": "Back to negotiation"}]),
        "wf3": _rule("wf3", "Commission", "Deals", "create_or_edit", {"api_name": "Deal_Name", "id": "f10"}, "${NOTEMPTY}",
                     [{"type": "functions", "id": "fn1", "name": "calculate_commission"}]),
        "wf4": _rule("wf4", "Website lead", "Leads", "create", {"api_name": "Lead_Source", "id": "f2"}, "Website",
                     [{"type": "functions", "id": "fn2", "name": "score_lead"}]),
    }  # fmt: skip
    org.usage = {
        "wf1": {"workflow_rules": [{"id": "wf1", "trigger_count": 41, "conditions": [], "reset_time": None}]},
        "wf2": {"id": "wf2", "trigger_count": "-", "reset_time": None, "conditions": [  # the other documented shape
            {"instant_actions": {"actions": [{"type": "field_updates", "id": "fu1", "success_count": 6, "failure_count": 1}]}}]},
        "wf3": {"workflow_rules": [{"id": "wf3", "trigger_count": 230, "conditions": [], "reset_time": None}]},
    }  # fmt: skip
    org.blueprints["bp1"] = {
        "id": "bp1", "name": "Deal process", "status": "Active", "continuous": False,
        "module": {"api_name": "Potentials", "id": "m2"},  # what Zoho's own samples call Deals here
        "field": {**stage, "field_label": "Stage"},
        "connections": [{"from_state": {"name": "Qualification"}, "to_state": {"name": "Negotiation"},
                         "transitions": {"name": "Send offer"}}],
        "states": [{"name": s, "pick_list_value": {"id": f"st{n}", "actual_value": s}} for n, s in enumerate(STAGES, 1)],
        "transitions": [{"name": "Send offer", "criteria": None, "actions": [],
                         "during_inputs": [{"type": "field", "field": {"api_name": "Property", "id": "f11"}}]}],
    }  # fmt: skip
    return org


def _rule(rid, name, module, trigger, field, value, actions) -> dict:
    module_ref = {"api_name": module, "id": "m2" if module == "Deals" else "m1"}
    return {
        "id": rid, "name": name, "module": module_ref, "status": {"active": True},
        "execute_when": {"type": trigger, "details": {"trigger_module": module_ref, "repeat": False}},
        "conditions": [{
            "id": f"{rid}-c1", "sequence_number": 1,
            "criteria_details": {"relational_criteria": None, "criteria": {
                "comparator": "equal", "field": field, "type": "value", "value": value}},
            "instant_actions": {"actions": actions}, "scheduled_actions": [],
        }],
    }  # fmt: skip
