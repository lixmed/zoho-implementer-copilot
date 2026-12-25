"""Phase 7: a pre-sale scope from the client's documents only."""

import copy

import docx
import pytest

from copilot import cli
from copilot.mcp_server import server as mcp
from copilot.planner import scope
from copilot.projects.workspace import create_project

REQS = "- Agents need to see how hot a lead is.\n- Connect our accounting system.\n- Our budget is 5000 EUR.\n- The demo last week was great.\n"
DRAFT = {
    "summary": "Lead temperature and an accounting link.",
    "items": [
        {"id": "S-001", "title": "Lead temperature", "description": "a field", "kind": "setup", "size": "small", "sources": ["reqs:1"]},
        {"id": "S-002", "title": "Accounting link", "description": "sync invoices", "kind": "integration", "size": "medium", "sources": ["reqs:2"]},
    ],
    "assumptions": [{"text": "One sales team.", "affects": ["S-001"]}],
    "exclusions": [{"text": "Cleaning up old data"}],
    "questions": [{"question": "Which accounting system?", "why_it_matters": "Decides the effort", "affects": ["S-002"], "sources": ["reqs:2"]}],
    "not_a_requirement": [{"unit_id": "reqs:3", "reason": "budget, not a feature"}, {"unit_id": "reqs:4", "reason": "greeting"}],
}  # fmt: skip


@pytest.fixture
def project(tmp_path, monkeypatch):
    """No org, no keychain, no token: nothing here may need one."""
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path))
    p = create_project("New", "Client")
    (p.requirements_dir / "reqs.md").write_text(REQS, "utf-8")
    return p


def test_hours_come_from_the_table_and_questions_widen_them(project):
    s, errors = scope.save(project, DRAFT)
    assert errors == []
    assert s.hours == {"S-001": (0.5, 1), "S-002": (10, 45)}
    assert s.total_hours == (12.6, 62.1)


def test_scope_document(project, capsys):
    assert cli.main(["scope", project.slug]) == 1
    assert "presale_scope" in capsys.readouterr().err
    assert mcp.save_scope(project.slug, DRAFT)["saved"]
    assert cli.main(["scope", project.slug]) == 0
    out = capsys.readouterr().out
    for part in (
        "What is included",
        "Assumptions",
        "Not included",
        "Open questions",
        "12.6–62.1 h",
        "Nobody has looked at the CRM yet",
    ):
        assert part in out
    assert "existing connections" in out  # an integration always needs the org
    assert "1 of 2 items" in out and "rice" not in out


def test_price_only_with_a_rate_from_the_human(project, capsys):
    scope.save(project, DRAFT)
    assert cli.main(["scope", project.slug, "--rate", "100", "--currency", "EUR"]) == 0
    assert "1,260 to 6,210 EUR" in capsys.readouterr().out
    offer = docx.Document(project.exports_dir / "scope-v1.docx")  # to turn into an offer
    assert any("1,260 to 6,210 EUR" in p.text for p in offer.paragraphs) and offer.tables
    assert "1,260" not in (scope.scope_dir(project) / "scope.v1.md").read_text("utf-8")
    assert cli.main(["scope", project.slug, "--rate", "0"]) == 1


@pytest.mark.parametrize("text", ["about $4,000", "4000 EUR in total", "EUR 900 per month"])
def test_the_model_cannot_put_in_a_price(project, text):
    bad = {**copy.deepcopy(DRAFT), "summary": f"We do this for {text}."}
    result = mcp.save_scope(project.slug, bad)
    assert not result["saved"] and "price" in " ".join(result["errors"])
    quoting = {**copy.deepcopy(DRAFT), "summary": "The client has 5000 EUR."}  # their own words
    assert mcp.save_scope(project.slug, quoting)["saved"]


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (lambda d: d["not_a_requirement"].pop(), "not addressed: reqs:4"),
        (lambda d: d["items"][0].update(sources=["reqs:99"]), "reqs:99"),
        (lambda d: d["items"][1].update(id="S-001"), "duplicate"),
        (lambda d: d["questions"][0].update(affects=["S-777"]), "S-777"),
        (lambda d: d["items"][0].update(hours=3), "hours"),
        (lambda d: d.update(assumptions=[]), "assumptions"),
    ],
)  # fmt: skip
def test_incomplete_scopes_are_refused(project, change, words):
    bad = copy.deepcopy(DRAFT)
    change(bad)
    result = mcp.save_scope(project.slug, bad)
    assert not result["saved"] and words in " ".join(result["errors"])


def test_changed_documents_are_pointed_out(project, capsys):
    scope.save(project, DRAFT)
    (project.requirements_dir / "more.md").write_text("- One more thing.\n", "utf-8")
    assert cli.main(["scope", project.slug]) == 0
    assert "documents changed" in capsys.readouterr().out
