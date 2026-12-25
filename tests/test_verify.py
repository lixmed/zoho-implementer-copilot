"""Phase 6: proof of delivery (`copilot verify`) and `copilot drift`. Both only read."""

import json

import fake_zoho
import human
import pytest
import respx
from fake_builder import FakeOrg
from test_builder import PLAN, REQS

from copilot import cli
from copilot.apps.setup import ds_dir
from copilot.auth import keys, secrets
from copilot.deluge import handoff, testloop
from copilot.demo.creator_export import SERVICE_DS
from copilot.demo.negotiation import live_org
from copilot.impact import service as impact
from copilot.impact.schema import ChangeIntent
from copilot.orgs.registry import OrgRegistry
from copilot.orgs.session import open_read_client
from copilot.planner import store
from copilot.planner.schema import PlanDraft
from copilot.planner.service import org_metadata
from copilot.projects.requirements import load_units
from copilot.projects.workspace import create_project
from copilot.verify import service
from copilot.verify.drift import drift
from copilot.zoho.write import BUILDER_WRITE_SCOPES

CODE = 'string standalone.count_hot()\n{\n\tinfo "x";\n\treturn "1";\n}\n'
FULL = {**PLAN, "items": [
    *PLAN["items"],
    {"kind": "function", "id": "P-006", "title": "Count hot leads", "rationale": "r", "sources": ["reqs:6"],
     "estimate_minutes": 10, "name": "count_hot", "category": "standalone", "purpose": "count"},
    {"kind": "picklist_change", "id": "P-007", "title": "No referrals", "rationale": "r", "sources": ["reqs:7"],
     "estimate_minutes": 5, "module": "Leads", "field_api_name": "Lead_Source", "retire_values": ["Website"]},
], "tickets": [{"id": "T-001", "title": "t", "description": "d", "acceptance_criteria": ["a"], "estimate_hours": 1, "sources": ["reqs:2"]}],
    "questions": [{"id": "Q-001", "question": "q", "why_it_matters": "w", "sources": ["reqs:8"]}]}  # fmt: skip


@pytest.fixture
def org():
    return FakeOrg()


@pytest.fixture
def project(tmp_path, monkeypatch, org):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "projects"))
    secrets.save_client(secrets.ClientCredentials("cid", {"us": "sec"}))
    human.connect_org("dev", fake_zoho.DEV_API, fake_zoho.ACCOUNTS, BUILDER_WRITE_SCOPES)
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token").respond(
            200, json=fake_zoho.token_body(refresh=False)
        )
        org.mount(router)
        p = create_project("Acme", "Verify", org="dev")
        (p.requirements_dir / "reqs.md").write_text(
            REQS + "- Count hot leads.\n- Website is no source any more.\n- Something unclear.\n", "utf-8")  # fmt: skip
        _, reader = open_read_client("dev")
        store.save_plan(
            p, PlanDraft.model_validate(FULL), load_units(p.requirements_dir), org_metadata(reader)
        )
        human.approve(p, 1)
        yield p


@pytest.fixture
def delivered(project, org):
    """Applied, and the function pushed."""
    assert human.apply(project).status == "applied"
    handoff.save_function(project, "count_hot", CODE, [])
    org.org_functions["count_hot"] = "fn9"
    org.function_code["count_hot"] = CODE.replace("\n", "\r\n")  # Zoho may change line endings
    org.writes.clear()
    yield project
    assert org.writes == [], "verify and drift must not write"


def verify(p):
    profile, reader = open_read_client("dev")
    return service.verify(p, profile, reader)[0]


def statuses(report) -> dict[str, str]:
    return {i.item_id: i.status for i in report.items}


def item(report, item_id):
    return next(i for i in report.items if i.item_id == item_id)


def rule(org, name="Hot lead call task"):
    return next(w for w in org.workflows.values() if w["name"] == name)


# ---------------------------------------------------------------- verify


def test_before_apply_things_are_missing(project):
    s = statuses(verify(project))
    assert s["P-001"] == s["P-003"] == s["P-006"] == "missing"
    assert s["P-002"] == s["P-004"] == "different" and s["P-005"] == "needs_manual_confirmation"


def test_after_apply_each_item_is_verified_with_evidence(delivered):
    r = verify(delivered)
    assert statuses(r) == {
        "P-001": "verified_in_org", "P-002": "verified_in_org", "P-003": "verified_in_org", "P-004": "verified_in_org",
        "P-005": "needs_manual_confirmation", "P-006": "verified_in_org", "P-007": "verified_in_org",
    }  # fmt: skip
    assert r.ok and r.complete
    assert any("applied in cs-" in e for e in item(r, "P-001").evidence)
    assert any("marked unused" in e for e in item(r, "P-007").evidence)
    by_unit = {x.unit_id: x.status for x in r.requirements}
    assert by_unit["reqs:1"] == "verified_in_org"
    assert by_unit["reqs:2"] == "needs_manual_confirmation"  # its ticket is custom work
    assert by_unit["reqs:8"] == "open_question"
    md = (delivered.path / "verify" / "verify.v1.md").read_text("utf-8")
    assert (
        "Agents must flag how hot" in md and "verified in the org" in md and "--confirm P-005" in md
    )


@pytest.mark.parametrize(
    ("break_it", "item_id", "expected", "words"),
    [
        (lambda o: o.fields["Leads"]["Lead_Temperature"].update(data_type="text"), "P-001", "different", "type"),
        (lambda o: o.fields["Leads"].pop("Lead_Temperature"), "P-001", "missing", "does not exist"),
        (lambda o: o.unused.setdefault(o.fields["Leads"]["Lead_Temperature"]["id"], set()).update(
            p["id"] for p in o.picklists[o.fields["Leads"]["Lead_Temperature"]["id"]][:1]), "P-001", "different", "Hot"),
        (lambda o: rule(o).update(status={"active": False}), "P-003", "different", "switched off"),
        (lambda o: rule(o)["conditions"][0]["criteria_details"]["criteria"]["group"][0].update(value="Cold"), "P-003", "different", "condition not in the plan"),
        (lambda o: rule(o)["conditions"][0]["instant_actions"]["actions"].pop(), "P-003", "different", "action missing"),
        (lambda o: next(a for a in o.actions.values() if a["kind"] == "field_updates").update(value="Website"), "P-003", "different", "action"),
        (lambda o: rule(o).update(execute_when={"type": "create"}), "P-003", "different", "trigger"),
        (lambda o: o.layouts["Deals"][0]["sections"][0]["fields"][-1].update(required=False), "P-004", "different", "required"),
        (lambda o: o.function_code.update(count_hot=CODE.replace('"1"', '"2"')), "P-006", "different", "not the code"),
        (lambda o: o.org_functions.pop("count_hot"), "P-006", "missing", "not in the org"),
        (lambda o: o.unused.clear(), "P-007", "different", "still in use"),
    ],
)  # fmt: skip
def test_every_difference_is_noticed(delivered, org, break_it, item_id, expected, words):
    break_it(org)
    r = verify(delivered)
    found = item(r, item_id)
    assert found.status == expected and words in " ".join(found.differences)
    assert not r.ok


def test_what_cannot_be_read_is_never_verified_or_missing(delivered, org):
    org.broken = {
        "/settings/automation/workflow_rules": "INTERNAL_ERROR",
        "/settings/functions/fn9/code": "INTERNAL_ERROR",
    }
    r = verify(delivered)
    assert statuses(r)["P-003"] == statuses(r)["P-006"] == "needs_manual_confirmation"
    assert not r.complete and not r.ok


def test_tests_count_only_for_this_code_and_this_org(delivered):
    def record(**kw):
        run = testloop.TestRun(
            **{
                "function": "count_hot",
                "org": "dev",
                "code_sha": testloop.code_sha(CODE),
                "auth": "oauth",
                "passed": 2,
                **kw,
            }
        )
        (handoff.handoff_dir(delivered) / "count_hot.testrun.json").write_text(
            run.model_dump_json(), "utf-8"
        )
        return item(verify(delivered), "P-006").status

    assert record() == "test_passed"
    assert record(code_sha="other") == "verified_in_org"
    assert record(org="elsewhere") == "verified_in_org"
    assert record(failed=1) == "verified_in_org"


def test_rolled_back_work_is_not_verified(delivered, org):
    from copilot.changes import apply as ap

    ap.rollback(delivered, lambda _: True, human.unlock)
    org.writes.clear()
    r = verify(delivered)
    assert statuses(r)["P-001"] == "different" and statuses(r)["P-003"] == "different"
    assert any("rolled back" in e for e in item(r, "P-001").evidence)


def test_needs_an_approved_plan(project):
    (project.plans_dir / "approvals.json").unlink()
    with pytest.raises(store.NotApprovedError):
        verify(project)


# ---------------------------------------------------------------- confirming handoff items


def confirm(monkeypatch, project, item_id="P-005", typed=None, note="looked at it in Setup", **kw):
    human.at_console(monkeypatch, typed or item_id, **kw)
    return cli.main(["verify", project.slug, "--confirm", item_id, "--note", note])


def test_handoff_items_are_done_only_when_the_human_says_so(delivered, monkeypatch, capsys):
    assert confirm(monkeypatch, delivered) == 1  # no report yet
    verify(delivered)
    assert confirm(monkeypatch, delivered, typed="yes") == 2
    assert confirm(monkeypatch, delivered, secret="wrong passphrase") == 2
    assert confirm(monkeypatch, delivered, note=" ") == 1
    assert statuses(verify(delivered))["P-005"] == "needs_manual_confirmation"
    assert confirm(monkeypatch, delivered) == 0
    r = verify(delivered)
    assert statuses(r)["P-005"] == "confirmed_by_hand"
    assert any("looked at it in Setup" in e for e in item(r, "P-005").evidence)


def test_automatic_results_cannot_be_overruled(delivered, org, monkeypatch, capsys):
    rule(org)["status"] = {"active": False}
    verify(delivered)
    assert confirm(monkeypatch, delivered, "P-003") == 1
    assert "can be confirmed by hand" in capsys.readouterr().err


def test_forged_or_outdated_confirmations_do_not_count(delivered, monkeypatch):
    verify(delivered)
    confirm(monkeypatch, delivered)
    path = delivered.path / "verify" / "confirmations.json"
    good = json.loads(path.read_text("utf-8"))
    path.write_text(json.dumps([{**good[0], "note": "edited"}]), "utf-8")
    r = verify(delivered)
    assert (
        statuses(r)["P-005"] == "needs_manual_confirmation" and "no valid signature" in r.notes[0]
    )
    path.write_text(json.dumps([{**good[0], "item_id": "P-002"}]), "utf-8")
    verify(delivered)

    path.write_text(json.dumps(good), "utf-8")
    plan = json.loads(json.dumps(FULL))
    plan["items"][4]["steps_hint"] = "something else now"
    store.save_plan(delivered, PlanDraft.model_validate(plan | {"items": plan["items"][4:]} | {"out_of_scope": [
        {"unit_id": f"reqs:{n}", "reason": "done"} for n in (1, 3, 4)]}), load_units(delivered.requirements_dir), store.OrgMetadata(available=False))  # fmt: skip
    human.approve(delivered, 2)
    r = verify(delivered)
    assert (
        statuses(r)["P-005"] == "needs_manual_confirmation" and "changed in the plan" in r.notes[0]
    )


# ---------------------------------------------------------------- drift


def drifted(p):
    profile, reader = open_read_client("dev")
    return drift(p, profile, reader)


def test_no_drift_right_after_verify(delivered, capsys):
    verify(delivered)
    r = drifted(delivered)
    assert r.changes == [] and r.not_compared == []
    assert cli.main(["drift", delivered.slug]) == 0
    assert "No differences found in the areas compared." in capsys.readouterr().out


def test_drift_shows_what_changed_and_which_requirement_it_hits(delivered, org, capsys):
    verify(delivered)
    rule(org)["conditions"][0]["criteria_details"]["criteria"]["group"][0]["value"] = (
        "sara@client.test"
    )
    org.function_code["count_hot"] = CODE.replace('"1"', '"secret-code"')
    org.fields["Leads"]["Extra"] = {
        "id": "x1",
        "api_name": "Extra",
        "field_label": "Extra",
        "data_type": "text",
    }
    changes = {c.label: c for c in drifted(delivered).changes}
    hot = changes["workflow rule 'Hot lead call task'"]
    assert (
        hot.change == "changed" and hot.plan_items == ["P-003"] and hot.requirements == ["reqs:3"]
    )
    assert "'Hot' -> '[email]'" in hot.details[0]
    assert changes["function 'count_hot'"].details == ["its code changed"]
    assert (
        changes["field Leads.Extra"].change == "added"
        and changes["field Leads.Extra"].requirements == []
    )
    assert cli.main(["drift", delivered.slug]) == 3
    out = capsys.readouterr().out
    assert "Touches this project (2)" in out and "Other changes (1)" in out
    stored = "".join(p.read_text("utf-8") for p in (delivered.path / "verify").iterdir())
    assert 'return "1"' not in stored and "secret-code" not in stored


def test_drift_says_what_it_could_not_compare(delivered, org, capsys):
    verify(delivered)
    org.broken["/settings/blueprints"] = "INTERNAL_ERROR"
    r = drifted(delivered)
    assert r.changes == [] and "blueprints" in r.not_compared[0]
    assert cli.main(["drift", delivered.slug]) == 3
    # a failed verify does not become the baseline either
    profile, reader = open_read_client("dev")
    assert service.verify(delivered, profile, reader)[1] is False


def test_drift_needs_a_verified_state(delivered, capsys):
    assert cli.main(["drift", delivered.slug]) == 1
    assert "copilot verify" in capsys.readouterr().err


def test_drift_repeats_impact_analyses(tmp_path, monkeypatch):
    """Somebody adds a rule on the stage after the analysis was made."""
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "projects"))
    secrets.save_client(secrets.ClientCredentials("cid", {"us": "sec"}))
    human.connect_org("dev", fake_zoho.DEV_API, fake_zoho.ACCOUNTS, [])
    org = live_org(fake_zoho.DEV_API)
    p = create_project("Acme", "Drift", org="dev")
    (p.requirements_dir / "r.md").write_text("- Remove the Negotiation stage.\n", "utf-8")
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token").respond(
            200, json=fake_zoho.token_body(refresh=False)
        )
        router.route(url__startswith=f"{fake_zoho.DEV_API}/crm/v8").mock(side_effect=org.handle)
        profile, reader = open_read_client("dev")
        intent = ChangeIntent(
            kind="remove_picklist_value", module="Deals", value="Negotiation", sources=["r:1"]
        )
        report = impact.run(p, intent, profile, reader)
        plan = {"summary": "s", "questions": [{"id": "Q-001", "question": "q", "why_it_matters": "w", "sources": ["r:1"],
                                               "addresses": [f.id for f in report.high()]}]}  # fmt: skip
        store.save_plan(
            p, PlanDraft.model_validate(plan), load_units(p.requirements_dir), org_metadata(reader)
        )
        human.approve(p, 1)
        service.verify(p, profile, reader)
        org.workflows["wf9"] = {
            **json.loads(json.dumps(org.workflows["wf1"])),
            "id": "wf9",
            "name": "New rule",
        }
        org.workflows["wf1"]["status"] = {"active": False}
        r = drift(p, profile, open_read_client("dev")[1])
    text = "\n".join(r.impact)
    assert "NEW high finding" in text and "New rule" in text and "went from high to low" in text
    old_rule = next(c for c in r.changes if "Discount approval" in c.label)
    assert len(old_rule.findings) == 1
    assert (
        len(impact.latest_reports(p)) == 1 and not (p.path / "impact" / "impact.v2.json").exists()
    )


def test_a_creator_form_is_not_taken_for_a_crm_module(delivered, org):
    """A form of a Creator app can be called Contacts too."""
    org.modules["Contacts"] = {"api_name": "Contacts", "id": "m3", "api_supported": True}
    org.fields["Contacts"], org.layouts["Contacts"] = {}, []
    areas = {s.area for s in verify(delivered).sources}
    ds_dir(delivered).mkdir(exist_ok=True)
    (ds_dir(delivered) / "desk.ds").write_text(SERVICE_DS.replace("Customers", "Contacts"), "utf-8")
    change = ChangeIntent(kind="delete_form", creator_app="Service Desk", module="Contacts", sources=["reqs:1"])  # fmt: skip
    assert impact.run(delivered, change).findings
    assert {s.area for s in verify(delivered).sources} == areas
    rule(org)["status"] = {"active": False}
    assert any("Service Desk" in x and "not repeated" in x for x in drifted(delivered).impact)


def test_drift_refuses_another_org_under_the_same_name(delivered, capsys):
    verify(delivered)
    OrgRegistry().upsert(OrgRegistry().get("dev").model_copy(update={"zoho_org_id": "666"}))
    assert cli.main(["drift", delivered.slug]) == 1
    assert "not the same Zoho org" in capsys.readouterr().err


def test_live_needs_a_production_org_and_is_allowed_to_read_it(delivered, monkeypatch, capsys):
    assert cli.main(["verify", delivered.slug, "--live"]) == 1
    prod = (
        OrgRegistry()
        .get("dev")
        .model_copy(update={"slug": "live", "environment": "production", "write_scopes": []})
    )
    OrgRegistry().upsert(prod)
    secrets.save_read_token("live", "rt")
    assert cli.main(["project", "link", delivered.slug, "--production-org", "live"]) == 0
    monkeypatch.setattr(keys, "unlock", lambda _: pytest.fail("reading needs no passphrase"))
    assert cli.main(["verify", delivered.slug, "--live"]) == 0
    assert "**live** (production)" in capsys.readouterr().out
