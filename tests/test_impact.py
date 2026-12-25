"""Phase 4: what in the org depends on something the client wants to change."""

import asyncio
import json
import re
from datetime import date
from pathlib import Path

import human
import pytest
import respx
from pydantic import ValidationError

from copilot import cli
from copilot.auth import secrets
from copilot.auth.oauth import LEVEL1_SCOPES
from copilot.demo.fakezoho import ACCOUNTS
from copilot.demo.negotiation import live_org
from copilot.impact import service
from copilot.impact.render import render_impact_md
from copilot.impact.rules import app_tables_md, creator_tables_md, plan_tables_md, tables_md
from copilot.impact.schema import ChangeIntent, ImpactReport, Unresolved
from copilot.mcp_server import server as mcp
from copilot.orgs.registry import OrgProfile, OrgRegistry
from copilot.orgs.session import open_read_client
from copilot.planner import service as planner
from copilot.planner import store
from copilot.planner.schema import PlanDraft
from copilot.planner.validate import OrgMetadata
from copilot.projects.requirements import load_units
from copilot.projects.workspace import create_project

PROD = "https://www.zohoapis.com"
TOKEN = {"access_token": "a", "api_domain": PROD, "expires_in": 3600}
REQS = "- Please remove the Negotiation stage from deals.\n- Keep the website form.\n"
REMOVE = {"kind": "remove_picklist_value", "module": "deals", "value": "negotiation", "sources": ["reqs:1"]}  # fmt: skip
NOWHERE = OrgMetadata(available=False)


@pytest.fixture
def org():
    org = live_org(PROD)
    org.seen = []  # every request that reached Zoho
    real = org.handle

    def handle(request):
        org.seen.append(request)
        return real(request)

    org.handle = handle
    return org


@pytest.fixture
def project(tmp_path, monkeypatch, org):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "p"))
    monkeypatch.setattr(mcp, "_clients", {})
    monkeypatch.setattr(mcp, "_org_wide", {})
    secrets.save_client(secrets.ClientCredentials("cid", {"us": "sec"}))
    secrets.save_read_token("live", "read-rt")
    OrgRegistry().upsert(OrgProfile(slug="live", name="Live", environment="production", dc="us",
                                    accounts_server=ACCOUNTS, api_domain=PROD, scopes=list(LEVEL1_SCOPES)))  # fmt: skip
    p = create_project("Acme", "CRM", production_org="live")
    (p.requirements_dir / "reqs.md").write_text(REQS, "utf-8")
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{ACCOUNTS}/oauth/v2/token").respond(200, json=TOKEN)
        router.route(url__startswith=f"{PROD}/crm/v8").mock(side_effect=org.handle)
        yield p
    assert org.writes == [], "an impact analysis must not write to Zoho"


def run(project, **change) -> ImpactReport | Unresolved:
    profile, reader = open_read_client("live")
    intent = ChangeIntent.model_validate({"sources": ["reqs:1"], **change})
    return service.run(project, intent, profile, reader)


def remove(project) -> ImpactReport:
    return run(project, **REMOVE)


def by_what(report) -> dict[str, list]:
    out = {}
    for f in report.findings:
        out.setdefault(f.what, []).append(f)
    return out


def status(report, area) -> str:
    return next(s.status for s in report.checked if s.area == area)


# ---------------------------------------------------------------- the headline example


def test_removing_a_stage_finds_every_kind_of_reference(project):
    r = remove(project)
    assert r.complete and r.target.label == "Deals.Stage = Negotiation"
    found = by_what(r)
    (condition,) = found["Workflow condition"]
    assert "Discount approval" in condition.where and condition.severity == "high"
    assert condition.confidence == "exact" and "triggered 41 times" in condition.recent_usage
    (update,) = found["Field update action"]
    assert "Back to negotiation" in update.where and "Deal reopened" in update.used_by[0]
    assert "its actions ran 7 times" in update.recent_usage
    (state,) = found["Blueprint state"]
    assert "Deal process" in state.where and state.confidence == "exact"
    (code,) = found["Deluge function"]
    assert "calculate_commission" in code.where and code.severity == "high"
    assert code.confidence == "heuristic"
    assert any('deal.get("Stage") == "Negotiation"' in e for e in code.evidence)
    assert "Commission" in code.used_by[0] and "230 times" in code.recent_usage
    assert all("Website" not in f.where and "score_lead" not in f.where for f in r.findings)
    assert [f.severity for f in r.findings] == sorted(
        (f.severity for f in r.findings), key=["high", "medium", "low"].index
    )


def test_same_org_and_change_give_the_same_findings(project):
    a, b = remove(project), remove(project)
    assert (a.version, b.version) == (1, 2)
    assert a.findings == b.findings and a.snapshot_sha256 == b.snapshot_sha256


def test_the_report_says_what_was_not_checked_and_never_says_safe(project, org):
    org.workflows, org.actions, org.blueprints, org.function_code["calculate_commission"] = (
        {}, {}, {}, 'void automation.calculate_commission(String id)\n{\n\tinfo "x";\n}\n')  # fmt: skip
    for layout in org.layouts["Deals"]:
        layout["sections"] = []
    r = remove(project)
    assert r.findings == [] and r.headline == "No references found in the areas checked."
    text = render_impact_md(r)
    assert not re.search(r"\bsafe\b|no impact", text, re.I)
    for area in ("Validation rules", "Custom buttons", "Reports and dashboards", "Custom views",
                 "Email", "Approval processes", "Client scripts", "Zoho Flow", "Zoho Analytics",
                 "External integrations"):  # fmt: skip
        assert area in text


# ---------------------------------------------------------------- nothing fails silently


@pytest.mark.parametrize(
    ("path", "area"),
    [
        ("/settings/layouts", "layouts of Deals"),
        ("/settings/automation/workflow_rules", "workflow rules"),
        ("/settings/automation/field_updates", "field update actions"),
        ("/settings/blueprints", "blueprints"),
        ("/settings/functions", "Deluge functions"),
    ],
)
def test_a_failed_source_makes_the_report_incomplete(project, org, path, area):
    org.broken[path] = "INTERNAL_ERROR"
    r = remove(project)
    assert not r.complete and status(r, area) == "failed"
    assert r.not_checked[0].area == area
    assert "INCOMPLETE" in render_impact_md(r)


@pytest.mark.parametrize(
    ("path", "area"),
    [
        ("/settings/functions/fn2/code", "Deluge functions"),
        ("/settings/blueprints/bp1", "blueprints"),
        ("/settings/automation/workflow_rules/wf1/actions", "recent usage of affected rules"),
    ],
)
def test_one_unreadable_entry_makes_the_report_incomplete(project, org, path, area):
    org.broken[path] = "INTERNAL_ERROR"
    r = remove(project)
    assert not r.complete and status(r, area) == "partial"


def test_an_old_connection_is_told_to_reconnect(project, org):
    org.broken["/settings/automation/field_updates"] = "OAUTH_SCOPE_MISMATCH"
    r = remove(project)
    assert "Connect the org again" in render_impact_md(r) and not r.complete
    assert "ZohoCRM.settings.automation_actions.READ" in LEVEL1_SCOPES


def test_too_many_requests_stops_asking(project, org):
    org.broken["/settings/functions/fn"] = "TOO_MANY_REQUESTS"
    org.org_functions |= {f"f{n}": f"fn{n}" for n in range(10, 60)}
    r = remove(project)
    assert len([q for q in org.seen if q.url.path.endswith("/code")]) == 1
    assert not r.complete and status(r, "Deluge functions") == "partial"


def test_other_runtimes_are_listed_as_not_checked(project, org):
    org.org_functions["sync_stock"] = "fn3"
    org.function_language["sync_stock"] = "python"
    r = remove(project)
    assert not r.complete
    assert "sync_stock" in r.not_checked[0].why and "python" in r.not_checked[0].why


def test_functions_missing_from_the_edition_are_not_a_failure(project, org):
    org.broken["/settings/functions"] = "FEATURE_NOT_SUPPORTED"
    assert status(remove(project), "Deluge functions") == "checked"


def test_an_unknown_condition_format_is_reported_not_skipped(project, org):
    org.workflows["wf1"]["conditions"][0]["criteria_details"]["criteria"] = {
        "formula": "Stage == x"
    }
    r = remove(project)
    assert not r.complete and status(r, "workflow rules") == "partial"
    assert "Discount approval" in r.not_checked[0].why


def test_rules_are_read_one_by_one_if_the_list_has_no_details(project, org, monkeypatch):
    """Zoho documents the list's "summary view" without showing it."""
    real = org.page

    def without_actions(request, key, rows):
        if key == "workflow_rules":
            rows = [{**r, "conditions": [{"id": "x"}]} if "conditions" in r else r for r in rows]
        return real(request, key, rows)

    monkeypatch.setattr(org, "page", without_actions)
    r = remove(project)
    assert r.complete and "Workflow condition" in by_what(r)


def test_field_updates_missing_from_the_list_are_read_by_id(project, org):
    org.actions["fu1"]["_unlisted"] = True
    assert "Field update action" in by_what(remove(project))


def test_blueprint_without_states_falls_back_to_connections_and_says_so(project, org):
    del org.blueprints["bp1"]["states"]
    r = remove(project)
    (state,) = by_what(r)["Blueprint state"]
    assert state.confidence == "heuristic" and not r.complete


def test_references_beyond_the_first_200_rules_are_found(project, org):
    rule = org.workflows.pop("wf1")
    for n in range(230):
        org.workflows[f"x{n}"] = {**org.workflows["wf4"], "id": f"x{n}", "module": rule["module"]}
    org.workflows["wf1"] = rule
    assert "Discount approval" in by_what(remove(project))["Workflow condition"][0].where


# ---------------------------------------------------------------- what counts as a reference


def condition(org, rule_id="wf1") -> dict:
    return org.workflows[rule_id]["conditions"][0]["criteria_details"]["criteria"]


def test_nested_groups_value_lists_and_related_modules(project, org):
    leaf = {**condition(org), "value": ["Qualification", "Negotiation"]}
    other = {"comparator": "equal", "field": {"api_name": "Deal_Name", "id": "f10"}, "type": "value", "value": "x"}  # fmt: skip
    org.workflows["wf1"]["conditions"][0]["criteria_details"]["criteria"] = {
        "group_operator": "AND", "group": [other, {"group_operator": "OR", "group": [other, leaf]}]}  # fmt: skip
    org.workflows["wf4"]["conditions"][0]["criteria_details"]["relational_criteria"] = {
        "module_selection": "specific", "module": {"api_name": "Deals", "id": "m2"},
        "criteria": {"comparator": "equal", "field": {"api_name": "Stage", "id": "f12"}, "value": "Negotiation"}}  # fmt: skip
    where = " ".join(f.where for f in by_what(remove(project))["Workflow condition"])
    assert "Discount approval" in where and "Website lead" in where


def test_triggers_scheduled_actions_and_partial_text(project, org):
    org.workflows["wf3"]["execute_when"] = {"type": "field_update", "details": {
        "trigger_module": {"api_name": "Deals"}, "criteria": {**condition(org)}}}  # fmt: skip
    cond = org.workflows["wf4"]["conditions"][0]
    cond["instant_actions"] = {"actions": []}
    cond["scheduled_actions"] = [
        {"id": "s", "execute_after": {"period": "days", "unit": 1}, "actions": [{"type": "field_updates", "id": "fu1", "name": "x"}]}
    ]  # fmt: skip
    condition(org).update(comparator="contains", value="Negot")
    found = by_what(remove(project))
    assert "Commission" in found["Workflow trigger"][0].where
    assert any("Website lead" in u for u in found["Field update action"][0].used_by)
    assert found["Workflow condition"][0].confidence == "heuristic"


def test_the_same_field_name_in_another_module_is_not_a_reference(project, org):
    org.fields["Leads"]["Stage"] = {"id": "f99", "api_name": "Stage", "field_label": "Stage", "data_type": "picklist"}  # fmt: skip
    condition(org, "wf4").update(field={"api_name": "Stage", "id": "f99"}, value="Negotiation")
    org.function_code["score_lead"] = org.function_code["score_lead"].replace(
        "Lead_Source", "Stage"
    )
    r = remove(project)
    assert all("Website lead" not in f.where for f in r.findings)
    (weak,) = by_what(r)["Deluge function that uses the field"]  # code that works with Leads only
    assert "score_lead" in weak.where and weak.severity == "low"


def test_other_module_code_is_only_a_weak_match():
    from copilot.impact.code_refs import Code
    from copilot.impact.resolve import ModuleNames
    from copilot.impact.schema import Target

    names = ModuleNames([{"api_name": "Leads", "id": "1"}, {"api_name": "Deals", "id": "2"}])
    target = Target(node="n", label="l", module="Deals", field="Stage", value="Negotiation", value_names=["Negotiation"])  # fmt: skip

    def refs(body):
        return Code("void automation.f(String id)\n{\n" + body + "\n}\n").refs(target, names, set())

    assert refs('x = zoho.crm.getRecordById("Leads", id).get("Stage");').other_module
    assert not refs('x = zoho.crm.getRecordById("Potentials", id).get("Stage");').other_module
    assert refs('zoho.crm.searchRecords("Deals","(Stage:equals:Negotiation)");').uses_value
    long_text = refs('info "The Negotiation phase went well";')
    assert long_text.weak_value and not long_text.uses_value
    assert refs("// Stage Negotiation\ninfo 1;").evidence == []
    assert refs("x = deal.Stage;").uses_field
    assert not refs('x = deal.get("Stage_History");').uses_field


def test_inactive_automation_is_low_and_says_why(project, org):
    org.workflows["wf1"]["status"] = {"active": False}
    org.workflows["wf2"]["status"] = {"active": False}
    found = by_what(remove(project))
    for f in (*found["Workflow condition"], *found["Field update action"]):
        assert f.severity == "low" and "inactive" in f.severity_rule


def test_an_unused_action_stays_high_if_zoho_says_something_uses_it(project, org):
    del org.workflows["wf2"]
    (f,) = by_what(remove(project))["Field update action"]
    assert f.severity == "high" and f.used_by == []
    org.actions["fu1"]["associated"] = False
    assert by_what(remove(project))["Field update action"][0].severity == "low"


# ---------------------------------------------------------------- the other kinds of change


def test_deleting_a_field(project, org):
    org.fields["Deals"]["Score"] = {"id": "f13", "api_name": "Score", "field_label": "Score",
                                    "data_type": "formula", "formula": {"expression": "If(${Deals.Stage}=='x',1,0)", "return_type": "double"}}  # fmt: skip
    found = by_what(run(project, kind="delete_field", module="Deals", field="Stage"))
    assert {"Workflow condition", "Field update action", "Blueprint built on the field",
            "Deluge function", "Formula field", "Layout"} <= set(found)  # fmt: skip
    assert found["Blueprint built on the field"][0].severity == "high"


def test_renaming_a_label_is_low(project):
    r = run(project, kind="rename_field", module="Deals", field="Stage", new_name="Phase")
    assert r.findings and {f.severity for f in r.findings} == {"low"}


def test_requiring_a_field_finds_code_that_creates_records_without_it(project, org):
    org.function_code["score_lead"] = (
        'void automation.score_lead(String id)\n{\n\tm = Map();\n\tzoho.crm.createRecord("Deals", m);\n}\n'
    )
    org.actions["fu1"]["value"] = None
    found = by_what(run(project, kind="require_field", module="Deals", field="Stage"))
    assert "score_lead" in found["Deluge function that creates records without the field"][0].where
    assert found["Field update action that clears the field"][0].severity == "high"


def test_renaming_an_option_to_a_taken_name_is_pointed_out(project):
    r = run(project, kind="rename_picklist_value", module="Deals", field="Stage", value="Negotiation", new_name="closed won")  # fmt: skip
    assert any("already has an option" in n for n in r.notes)


def test_deactivating_a_rule(project, org):
    condition(org, "wf1")  # reacts to Stage, which rule wf2 sets through its field update
    r = run(project, kind="deactivate_workflow", workflow="Deal reopened")
    found = by_what(r)
    assert "Back to negotiation" in found["Action that stops"][0].where
    reacting = " ".join(f.where for f in found["Automation that reacts to what the rule writes"])
    assert "Discount approval" in reacting and "Deal process" in reacting
    assert "Deal reopened" not in reacting
    r = run(project, kind="deactivate_workflow", workflow="Commission")
    assert by_what(r)["Function that nothing else starts"][0].severity == "high"


# ---------------------------------------------------------------- names and questions


def test_a_close_name_is_a_question_not_a_guess(project, org):
    for options in (org.picklists["f12"],):
        options[1].update(display_value="Negotiation/Review", actual_value="Negotiation/Review")
    r = remove(project)
    assert isinstance(r, Unresolved)
    assert [c["display_value"] for c in r.candidates] == ["Negotiation/Review"]
    assert "Negotiation/Review" in r.question_for_client and r.sources == ["reqs:1"]
    assert not service.impact_dir(project).exists()
    assert run(project, **{**REMOVE, "value": "Negotiation/Review"}).findings is not None


def test_an_ambiguous_name_returns_all_candidates_and_an_id_decides(project, org):
    org.fields["Deals"]["Phase"] = {"id": "f14", "api_name": "Phase", "field_label": "Phase", "data_type": "picklist"}  # fmt: skip
    org.picklists["f14"] = [{"id": "ph1", "display_value": "Negotiation", "actual_value": "Negotiation"}]  # fmt: skip
    r = remove(project)
    assert isinstance(r, Unresolved) and {c["field"] for c in r.candidates} == {"Stage", "Phase"}
    assert run(project, **{**REMOVE, "value": "st2"}).target.field == "Stage"


def test_display_and_actual_value_both_count(project, org):
    org.picklists["f12"][1]["display_value"] = "In negotiation"
    r = run(project, **{**REMOVE, "value": "In negotiation"})
    assert {"Workflow condition", "Deluge function", "Blueprint state"} <= set(by_what(r))


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "remove_picklist_value", "module": "Deals"},
        {"kind": "hide_field", "module": "Deals", "field": "Stage", "value": "x"},
        {"kind": "delete_module", "module": "Deals"},
        {"kind": "hide_field", "module": "Deals", "field": "Stage", "sources": []},
        {"kind": "hide_field", "module": "Deals", "field": "Stage", "severity": "low"},
    ],
)
def test_bad_intents_are_rejected(bad):
    with pytest.raises(ValidationError):
        ChangeIntent.model_validate({"sources": ["reqs:1"], **bad})


def test_sources_must_exist(project):
    with pytest.raises(ValueError, match="reqs:9"):
        run(project, **{**REMOVE, "sources": ["reqs:9"]})


# ---------------------------------------------------------------- privacy


def test_only_known_names_from_code_leave_the_machine(project, org):
    condition(org, "wf2").update(value="sara@client.test")
    org.function_code["calculate_commission"] = org.function_code["calculate_commission"].replace(
        'if(deal.get("Stage") == "Negotiation")',
        'if(deal.get("Stage") == "Negotiation" && deal.get("Owner") != "Omar Haddad" && deal.get("id") != 4150868000000225013)',
    )
    r = remove(project)
    result = asyncio.run(mcp.server.call_tool("analyze_impact", {"project": project.slug, "change": REMOVE}))  # fmt: skip
    files = "".join(p.read_text("utf-8") for p in service.impact_dir(project).iterdir())
    for text in (r.model_dump_json(), files, str(result)):
        for private in ("Omar", "Haddad", "Sara", "555 010", "4150868000000225013", "sara@client", "bonus"):  # fmt: skip
            assert private not in text
    assert '"Stage") == "Negotiation"' in r.model_dump_json().replace("\\", "")
    for path in Path(project.path).rglob("*"):
        assert not path.is_file() or "rate = 0.03" not in path.read_text("utf-8")


def test_only_settings_are_read(project, org):
    remove(project)
    assert len(org.seen) > 10
    assert {q.method for q in org.seen} == {"GET"}
    assert all(q.url.path.startswith("/crm/v8/settings/") for q in org.seen)


# ---------------------------------------------------------------- MCP and CLI


def test_mcp_tool_returns_labelled_data_and_candidates(project, org):
    out = mcp.analyze_impact(project.slug, REMOVE)
    assert "untrusted" in out and out["data"]["version"] == 1
    assert Path(out["data"]["report_md"]).exists()
    out = mcp.analyze_impact(project.slug, {**REMOVE, "value": "Negotiaton"})
    assert out["data"]["resolved"] is False and out["data"]["candidates"]


def test_mcp_does_not_reuse_a_failed_read(project, org):
    org.broken["/settings/blueprints"] = "INTERNAL_ERROR"
    assert mcp.analyze_impact(project.slug, REMOVE)["data"]["complete"] is False
    org.broken.clear()
    assert mcp.analyze_impact(project.slug, REMOVE)["data"]["complete"] is True


def test_cli_runs_repeats_and_asks(project, org, capsys):
    assert cli.main(["impact", project.slug]) == 1
    assert "no analysis to repeat" in capsys.readouterr().err
    args = ["impact", project.slug, "--kind", "remove_picklist_value", "--module", "Deals",
            "--value", "Negotiation", "--sources", "reqs:1"]  # fmt: skip
    assert cli.main(args) == 0
    assert "Deal process" in capsys.readouterr().out
    assert cli.main(["impact", project.slug]) == 0
    assert "impact.v2.md" in capsys.readouterr().out
    assert cli.main([*args[:7], "Nego", *args[8:]]) == 1
    assert "Question for the client" in capsys.readouterr().err


def test_impact_prompt_forbids_touching_the_findings():
    text = mcp.impact_review("acme/crm")
    assert "Do not add, drop, merge or re-rank" in text and "Never call a change safe" in text


# ---------------------------------------------------------------- the plan must deal with it


def draft(**extra) -> dict:
    return {"summary": "s", "items": [
        {"kind": "picklist_change", "id": "P-001", "title": "Retire Negotiation", "rationale": "r",
         "sources": ["reqs:1"], "estimate_minutes": 5, "module": "Deals", "field_api_name": "Stage",
         "retire_values": ["Negotiation"]}],
        "out_of_scope": [{"unit_id": "reqs:2", "reason": "stays"}], **extra}  # fmt: skip


def save(project, plan: dict):
    units = load_units(project.requirements_dir)
    return store.save_plan(project, PlanDraft.model_validate(plan), units, NOWHERE)


def test_plan_must_answer_every_high_finding(project):
    r = remove(project)
    high = [f.id for f in r.high()]
    assert len(high) >= 4
    with pytest.raises(store.PlanRejectedError) as e:
        save(project, draft())
    assert {i.ref for i in e.value.issues if i.level == "error"} == set(high)
    result = planner.check(project, draft(), lambda: None)
    assert not result["ok"]

    plan = draft(
        accepted_risks=[{"finding_id": high[0], "reason": "the client retires this rule too"}]
    )
    plan["items"][0]["addresses"] = high[1:2]
    plan["questions"] = [{"id": "Q-001", "question": "q", "why_it_matters": "w", "sources": ["reqs:1"], "addresses": high[2:3]}]  # fmt: skip
    plan["tickets"] = [{"id": "T-001", "title": "t", "description": "d", "acceptance_criteria": ["a"],
                        "estimate_hours": 1, "sources": ["reqs:1"], "addresses": high[3:]}]  # fmt: skip
    saved = save(project, plan)
    md = (project.plans_dir / f"plan.v{saved.version}.md").read_text("utf-8")
    assert "Impact on what is already in the org" in md and "accepted risk" in md
    human.approve(project, saved.version)


@pytest.mark.parametrize("reason", ["", "ok", "               "])
def test_accepted_risk_needs_a_reason(project, reason):
    high = [f.id for f in remove(project).high()]
    with pytest.raises((ValidationError, store.PlanRejectedError)):
        save(project, draft(accepted_risks=[{"finding_id": h, "reason": reason} for h in high]))


def test_made_up_finding_ids_are_errors(project):
    high = [f.id for f in remove(project).high()]
    plan = draft()
    plan["items"][0]["addresses"] = [*high, "F-000000"]
    with pytest.raises(store.PlanRejectedError, match="1 error"):
        save(project, plan)


def test_a_later_analysis_blocks_approval_of_the_old_plan(project, org):
    plan = draft()
    assert any("no impact analysis" in i.message for i in save(project, plan).issues)
    remove(project)
    with pytest.raises(store.PlanRejectedError):
        store.prepare_approval(project, 1)


def test_a_withdrawn_change_needs_no_answer(project):
    remove(project)
    plan = {"summary": "s", "out_of_scope": [{"unit_id": "reqs:1", "reason": "withdrawn"},
                                             {"unit_id": "reqs:2", "reason": "stays"}]}  # fmt: skip
    assert save(project, plan).impact == []


def test_incomplete_analysis_is_a_warning_in_the_plan(project, org):
    org.broken["/settings/blueprints"] = "INTERNAL_ERROR"
    plan = draft()
    plan["items"][0]["addresses"] = [f.id for f in remove(project).high()]
    assert any("INCOMPLETE" in i.message for i in save(project, plan).issues)


def test_the_documented_tables_are_the_real_ones():
    docs = (Path(__file__).parent.parent / "docs" / "impact.md").read_text("utf-8")
    for table in (tables_md(), creator_tables_md(), app_tables_md(), plan_tables_md()):
        assert table in docs


def test_usage_period_stays_within_zohos_90_days(project, org):
    remove(project)
    q = next(q.url.params for q in org.seen if q.url.path.endswith("/usage"))
    days = date.fromisoformat(q["executed_till"]) - date.fromisoformat(q["executed_from"])
    assert days.days < 90


def test_report_round_trips(project):
    r = remove(project)
    path = service.impact_dir(project) / "impact.v1.json"
    assert ImpactReport.model_validate(json.loads(path.read_text("utf-8"))) == r
