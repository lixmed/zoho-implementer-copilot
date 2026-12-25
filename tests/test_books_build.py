"""Building inside Books: a custom module, its lookups, and rules on it, through the API of a test
organization. Everything is played by the fake."""

import copy

import human
import pytest
from test_multi_app import connect_app, project, suite  # noqa: F401 (fixtures)

from copilot import cli
from copilot.apps import commands, integrate
from copilot.apps import connection as ap
from copilot.apps import service as linked
from copilot.apps.write import BooksWriter
from copilot.audit.log import AuditLog
from copilot.changes import apply as ap_apply
from copilot.deluge import handoff
from copilot.demo.app_plans import CONTRACTS, CONTRACTS_BRIEF
from copilot.planner import service as planner
from copilot.planner import store
from copilot.planner.schema import CommandItem, IntegrationItem
from copilot.planner.validate import OrgMetadata
from copilot.projects.workspace import create_project, open_project
from copilot.zoho.write import WriteRefusedError


@pytest.fixture
def books(suite, monkeypatch):  # noqa: F811
    connect_app("books", "books", "600001", "test", writable=True)
    p = create_project("Acme", "Contracts")
    (p.requirements_dir / "brief.md").write_text(CONTRACTS_BRIEF, "utf-8")
    assert cli.main(["project", "link", p.slug, "--app", "books"]) == 0
    suite.books.project = open_project(p.slug)
    return suite.books


def saved(p, draft=CONTRACTS):
    out = planner.save(p, draft, lambda: None)
    assert out["saved"], out["errors"]
    plan = store.load_plan(p)
    org = OrgMetadata(available=False, apps=linked.load(p).setups)
    for i in plan.items:
        if isinstance(i, (IntegrationItem, CommandItem)):
            module = commands if isinstance(i, CommandItem) else integrate
            handoff.save_function(
                p, i.function, module.generate(i, org, plan.items)[i.function], []
            )
    human.approve(p, plan.version)
    return plan


def test_the_whole_module_is_built_in_order(books):
    p = books.project
    saved(p)
    cs = ap_apply.preview(p)
    assert cs.errors == []
    kinds = [o.kind for o in cs.operations]
    assert kinds == ["books_module", *["books_field"] * 11, *["books_function"] * 3, *["books_workflow"] * 3]  # fmt: skip
    cs = human.apply(p)
    assert cs.status == "applied", [o.error for o in cs.operations if o.error]
    (module,) = [m for m in books.modules if m["module_api_name"] == "cm_contract"]
    assert (module["module_name"], module["plural_name"], module["record_name"]) == ("Contract", "Contracts", "Contract No.")  # fmt: skip
    fields = {f["label"]: f for f in books.fields["cm_contract"]}
    assert fields["Customer"]["related_entity"] == "contact" and fields["Customer"]["related_list_name"] == "Contracts"  # fmt: skip
    assert fields["Service"]["related_entity"] == "item"
    assert fields["Stage"]["default_value"] == "Draft" and [v["name"] for v in fields["Stage"]["values"]] == ["Draft", "Signed", "Ended"]  # fmt: skip
    assert fields["Fee"]["is_mandatory"] is True and fields["Starts On"]["is_mandatory"] is False
    assert books.fields["contact"][-1]["label"] == "Contract Stage"
    assert ap_apply.preview(p).operations == []  # everything is there now


def test_rules_are_switched_off_right_after_they_are_made(books):
    saved(books.project)
    human.apply(books.project)
    rules = {w["workflow_name"]: w for w in books.workflows if w["entity"] == "cm_contract"}
    assert set(rules) == {"Signed contracts", "Stage of a contract", "Ended contracts"}
    assert not any(w["is_active"] for w in rules.values())
    rule = rules["Signed contracts"]
    fn = next(k for k, f in books.functions.items() if f["function_name"] == "sign_contract")
    assert rule["rule_type"] == "add_edit"
    assert rule["instant_actions"] == [{"action_id": fn, "action_type": "customfunction", "entity": "cm_contract"}]  # fmt: skip
    made = [w for w in books.writes if "workflows" in w]
    assert [w.split("/")[-1] for w in made] == ["workflows", "inactive"] * 3  # each one before the next is made  # fmt: skip


def test_a_rule_that_stays_on_stops_the_run(books):
    saved(books.project)
    books.refuse.append("inactive")
    cs = human.apply(books.project)
    assert cs.status == "partial"
    rule = next(o for o in cs.operations if o.kind == "books_workflow")
    assert rule.status == "applied" and rule.created_id and "SWITCHED ON" in rule.error
    assert [o.status for o in cs.operations if o.kind == "books_workflow"][1:] == ["not_run"] * 2
    assert len([w for w in books.writes if w.endswith("/inactive")]) == 2  # it was tried twice


def test_another_name_than_planned_stops_the_run(books):
    saved(books.project)
    books.suffix = "_1"
    cs = human.apply(books.project)
    assert cs.status == "partial" and [o.status for o in cs.operations[:2]] == [
        "applied",
        "not_run",
    ]
    assert "Books calls it 'cm_contract_1', the plan 'cm_contract'" in cs.operations[0].error
    ap_apply.rollback(books.project, lambda _: True, human.unlock, hard=True)
    assert books.writes[-1] == "DELETE settings/modules/cm_contract_1"


def test_another_field_name_than_planned_stops_the_run(books):
    saved(books.project)
    books.rename["Fee"] = "cf_fee_1"
    cs = human.apply(books.project)
    failed = next(o for o in cs.operations if o.error)
    assert "Books calls it 'cf_fee_1', the plan 'cf_fee'" in failed.error and cs.status == "partial"


def test_a_soft_rollback_keeps_the_records(books):
    saved(books.project)
    human.apply(books.project)
    for w in books.workflows:
        w["is_active"] = True  # somebody switched them on
    seen = []
    cs = ap_apply.rollback(books.project, lambda text: seen.append(text) or True, human.unlock)
    assert "leave module 'Contracts' and its records" in seen[0]
    assert "switch off rule 'Signed contracts'" in seen[0]
    assert not any(w["is_active"] for w in books.workflows if w["entity"] == "cm_contract")
    assert any(m["module_api_name"] == "cm_contract" for m in books.modules)
    module = next(o for o in cs.operations if o.kind == "books_module")
    assert module.status == "manual" and "no way to switch a module off" in module.error
    assert cs.status == "rolled_back_partial"


def test_applying_again_after_a_rollback_switches_the_fields_on(books):
    p = books.project
    saved(p)
    human.apply(p)
    ap_apply.rollback(p, lambda _: True, human.unlock)
    cs = ap_apply.preview(p)
    assert {o.kind for o in cs.operations} == {"books_field"} and len(cs.operations) == 11
    assert "switch field cm_contract.Fee on again" in " ".join(o.summary for o in cs.operations)
    human.apply(p)
    assert all(f["is_active"] for f in books.fields["cm_contract"])
    seen = []  # these fields were not made by this change set, so not even --hard deletes them
    ap_apply.rollback(p, lambda text: seen.append(text) or True, human.unlock, hard=True)
    assert "DELETE" not in seen[0] and len(books.fields["cm_contract"]) == 9
    assert not any(f["is_active"] for f in books.fields["cm_contract"])


def test_an_answer_without_an_id(books):
    """Zoho's file calls the answer only an "object". The rule may not stay on because of that."""
    saved(books.project)
    books.silent = True
    cs = human.apply(books.project)
    assert cs.status == "applied"
    rules = [w for w in books.workflows if w["entity"] == "cm_contract"]
    assert len(rules) == 3 and not any(w["is_active"] for w in rules)
    ids = {o.created_id for o in cs.operations if o.kind == "books_workflow"}
    assert ids == {w["workflow_id"] for w in rules}


def test_a_hard_rollback_says_that_records_go_too(books):
    saved(books.project)
    human.apply(books.project)
    seen = []
    cs = ap_apply.rollback(books.project, lambda text: seen.append(text) or True, human.unlock, hard=True)  # fmt: skip
    assert "DELETE module 'Contracts' (cm_contract) and ALL its records" in seen[0]
    assert cs.status == "rolled_back"
    assert not any(m["module_api_name"] == "cm_contract" for m in books.modules)
    assert not any(w["entity"] == "cm_contract" for w in books.workflows)
    assert not any(f["entity"] == "cm_contract" for f in books.functions.values())


def test_what_is_there_already_is_not_made_twice(books):
    """The module was made by hand with a part of its fields."""
    plan = saved(books.project)
    books.modules.append({"module_api_name": "cm_contract", "module_name": "Contract", "is_active": True})  # fmt: skip
    books.fields["cm_contract"] = [{"field_id": "9", "label": "customer ", "api_name": "cf_customer", "data_type": "lookup", "is_active": True}]  # fmt: skip
    books.functions["701"] = {"function_name": "sign_contract", "entity": "cm_contract", "language": "deluge", "is_active": True, "script": "info 1;"}  # fmt: skip
    books.workflows.append({"workflow_id": "801", "workflow_name": "Ended contracts", "entity": "cm_contract", "rule_type": "add_edit", "is_active": True})  # fmt: skip
    cs = ap_apply.preview(books.project)
    assert not any(o.kind == "books_module" for o in cs.operations)
    assert not any(".Customer (" in o.summary for o in cs.operations)
    assert len([o for o in cs.operations if o.kind == "books_field"]) == 10
    rule = next(o for o in cs.operations if o.kind == "books_workflow")
    assert rule.request["body"]["instant_actions"][0]["action_id"] == "701"
    told = {s.reason for s in cs.skipped}
    assert "Books already has the module cm_contract" in told
    assert "Books already has a rule 'Ended contracts' on cm_contract" in told
    assert plan.delivery["P-002"] == "api"
    assert not [i.message for i in plan.issues if "also needs" in i.message]


def test_a_rule_waits_for_its_function(books):
    saved(books.project)
    (books.project.path / "handoff" / "functions" / "sign_contract.dg").unlink()
    errors = ap_apply.preview(books.project).errors
    assert errors == ["P-006: no saved code for sign_contract: save it first (save_deluge)"]


def test_the_writer_never_switches_a_rule_on_or_runs_one():
    c = connect_app("books", "books", "600001", "test", writable=True)
    w = BooksWriter(c, None, None, AuditLog())
    for method, path in (
        ("POST", "/books/v3/settings/workflows/1/active"), ("POST", "/books/v3/settings/workflows/1/trigger"),
        ("PUT", "/books/v3/settings/workflows/1"), ("DELETE", "/books/v3/settings/modules/invoices"),
        ("POST", "/books/v3/cm_contract"), ("DELETE", "/books/v3/cm_contract/1"),
    ):  # fmt: skip
        with pytest.raises(WriteRefusedError):
            w._call(method, path, "x", "x")
    assert "books" in ap.WRITE_SCOPES


def test_a_project_without_crm_can_build_it(books):
    assert books.project.info.org is None
    saved(books.project)
    assert human.apply(books.project).org == "_apps"


def test_a_lookup_to_another_new_module_waits_for_it(books):
    d = copy.deepcopy(CONTRACTS)
    d["items"].insert(2, {**copy.deepcopy(d["items"][1]), "id": "P-020", "title": "Visits", "where": "cm_visit", "label": "Visit", "plural": "Visits",
                          "record_name": "Visit No.", "fields": [{"label": "Contract", "data_type": "lookup", "lookup_to": "cm_contract"}]})  # fmt: skip
    d["items"][1]["fields"].append({"label": "Last Visit", "data_type": "lookup", "lookup_to": "cm_visit"})  # fmt: skip
    saved(books.project, d)
    cs = human.apply(books.project)
    assert cs.status == "applied"
    assert [o.kind for o in cs.operations[:3]] == ["books_module", "books_module", "books_field"]
