"""A connected (fake) test org with a saved, not yet approved plan. Used by the safety tests."""

import human
import keyring
from file_keyring import FileKeyring

from copilot.auth import secrets
from copilot.deluge import handoff
from copilot.demo.fakezoho import ACCOUNTS, API_DOMAIN
from copilot.planner import store
from copilot.planner.validate import OrgMetadata
from copilot.projects.requirements import load_units
from copilot.projects.workspace import create_project
from copilot.zoho.write import BUILDER_WRITE_SCOPES, FUNCTION_WRITE_SCOPES

SLUG = "acme/gates"
TOKEN = {"access_token": "a", "api_domain": API_DOMAIN, "expires_in": 3600}
REQS = "- Agents must flag how hot a lead is.\n- Count the hot leads every day.\n"
COUNT = 'string standalone.count_hot()\n{\n\tresult = Map();\n\tinfo "x";\n\tresult.put("status","ok");\n\treturn result.toString();\n}\n'
PLAN = {
    "summary": "Lead temperature and a counter.",
    "items": [
        {"kind": "field", "id": "P-001", "title": "Lead temperature", "rationale": "r", "sources": ["reqs:1"],
         "estimate_minutes": 10, "module": "Leads", "field_label": "Lead Temperature", "api_name": "Lead_Temperature",
         "data_type": "picklist", "picklist_values": ["Hot", "Cold"]},
        {"kind": "workflow", "id": "P-002", "title": "Website rule", "rationale": "r", "sources": ["reqs:1"],
         "estimate_minutes": 5, "module": "Leads", "trigger": "create", "criteria": "source is Website",
         "conditions": [{"field": "Lead_Source", "comparator": "equal", "value": "Website"}],
         "actions": [{"type": "task", "details": "call", "task": {"subject": "Call", "due_in_days": 1}}]},
        {"kind": "function", "id": "P-003", "title": "Count hot leads", "rationale": "r", "sources": ["reqs:2"],
         "estimate_minutes": 10, "name": "count_hot", "category": "standalone", "purpose": "count"},
    ],
}  # fmt: skip


def make_project(tmp_path, monkeypatch):
    """A connected test org and a saved, NOT yet approved plan, in a keychain file."""
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "projects"))
    monkeypatch.setenv("TEST_KEYRING_FILE", str(tmp_path / "keyring.json"))
    keyring.set_keyring(FileKeyring())
    secrets.save_client(secrets.ClientCredentials("cid", {"us": "sec"}))
    human.connect_org("dev", API_DOMAIN, ACCOUNTS, [*FUNCTION_WRITE_SCOPES, *BUILDER_WRITE_SCOPES])
    p = create_project("Acme", "Gates", org="dev")
    (p.requirements_dir / "reqs.md").write_text(REQS, encoding="utf-8")
    units = load_units(p.requirements_dir)
    store.save_plan(p, store.PlanDraft.model_validate(PLAN), units, OrgMetadata(available=False))
    handoff.save_function(
        p, "count_hot", COUNT, [handoff.TestCase(name="c", input={}, expected={"status": "ok"})]
    )
    return p
