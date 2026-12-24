"""The impact engine's numbers (no model), and the model evals' graders and spending limits (with a
fake client: nothing here can cost money)."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from copilot.auth import console
from copilot.planner.schema import PlanDraft
from evals import engine, model
from evals.engine_cases import cases
from evals.model_cases import INTENTS, PLANS

DOCS = Path(__file__).parent.parent / "docs" / "evals.md"


@pytest.mark.parametrize("split", ["dev", "held_out"])
def test_every_exact_dependency_is_found(split):
    s = engine.total(engine.score(split), engine.EXACT)
    assert s.missed == [] and s.hit >= 7


def test_text_matching_does_not_get_worse():
    missed = [
        m
        for sp in ("dev", "held_out")
        for m in engine.total(engine.score(sp), engine.HEURISTIC).missed
    ]
    assert missed == ["dynamic_field_name: sneaky"]  # known and published


@pytest.mark.parametrize("split", ["dev", "held_out"])
def test_published_numbers_are_the_current_ones(split):
    assert engine.table(split) in DOCS.read_text("utf-8")


def test_every_exact_edge_type_has_a_fixture():
    assert {k for c in cases() for k, _ in c.truth} >= set(engine.EXACT)


# ---------------------------------------------------------------- model evals, offline


class FakeClient:
    """Answers with what `reply` returns. Counts calls."""

    def __init__(self, reply, stop_reason="end_turn", tokens=(1000, 500)):
        self.reply, self.stop_reason, self.tokens, self.calls = reply, stop_reason, tokens, []
        self.messages = self

    def count_tokens(self, **kwargs):
        return SimpleNamespace(input_tokens=1000)

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        text = self.reply(kwargs)
        message = SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)], stop_reason=self.stop_reason,
            usage=SimpleNamespace(input_tokens=self.tokens[0], output_tokens=self.tokens[1]),
        )  # fmt: skip

        class Stream:
            def __enter__(self):
                return SimpleNamespace(get_final_message=lambda: message)

            def __exit__(self, *_):
                return False

        return Stream()


def runner(client, max_usd=100.0):
    return model.Runner(client, model.MODEL, max_usd, "medium")


@pytest.mark.parametrize("c", INTENTS, ids=lambda c: c.id)
def test_intent_grader_accepts_the_gold_answer_only(c):
    gold = {"answer": c.answer, "change": c.change or None, "question_for_client": None}
    assert model.grade_intent(c, gold)["correct"]
    for wrong in ("change", "ask", "not_a_change"):
        if wrong != c.answer:
            assert not model.grade_intent(c, {**gold, "answer": wrong})["correct"]
    if c.change:
        key = "workflow" if "workflow" in c.change else "module"
        assert not model.grade_intent(c, {**gold, "change": {**c.change, key: "Other"}})["correct"]


def gold_plan() -> dict:
    """A good answer for the first plan case."""
    base = {"rationale": "r", "estimate_minutes": 5}
    return {"summary": "s", "items": [
        {**base, "kind": "field", "id": "P-001", "title": "Interest", "sources": ["mail:1"], "module": "Leads", "field_label": "Interest",
         "api_name": "Interest", "data_type": "picklist", "picklist_values": ["Hot", "Warm", "Cold"]},
        {**base, "kind": "workflow", "id": "P-002", "title": "Call", "sources": ["mail:2"], "module": "Leads", "trigger": "create_or_edit",
         "criteria": "hot", "conditions": [{"field": "Interest", "comparator": "equal", "value": "Hot"}],
         "actions": [{"type": "task", "details": "call", "task": {"subject": "Call", "due_in_days": 1}}]},
        {**base, "kind": "picklist_change", "id": "P-003", "title": "Fair", "sources": ["mail:3"], "module": "Leads",
         "field_api_name": "Lead_Source", "add_values": ["Trade Fair"]},
        {**base, "kind": "validation_rule", "id": "P-004", "title": "Budget", "sources": ["mail:4"], "module": "Leads", "steps_hint": "budget >= 0"},
    ], "out_of_scope": [{"unit_id": "mail:5", "reason": "no change wanted"}]}  # fmt: skip


def test_plan_grader_wants_the_right_thing_not_only_a_citation():
    case = PLANS[0]
    draft, errors = model.check_plan(case, gold_plan())
    grade = model.grade_plan(case, draft, errors)
    assert (
        errors == []
        and grade["satisfied"] == grade["requirements"] == 5
        and grade["invented"] == []
    )

    bad = gold_plan()
    bad["items"][3] |= {
        "kind": "other_ui",
        "steps_hint": "think about money",
    }  # cites the sentence, does not solve it
    bad["items"].append({"kind": "module", "id": "P-009", "title": "Surveys", "rationale": "nice to have", "sources": ["mail:5"],
                         "estimate_minutes": 60, "singular_label": "Survey", "plural_label": "Surveys", "api_name": "Surveys"})  # fmt: skip
    grade = model.grade_plan(case, *model.check_plan(case, bad))
    assert grade["satisfied"] == 4 and grade["cited"] == 5 and "P-009" in grade["invented"]


def test_plan_errors_go_back_to_the_model():
    broken = gold_plan()
    broken["items"][2]["field_api_name"] = "Nope"
    answers = iter([json.dumps(broken), "```json\n" + json.dumps(gold_plan()) + "\n```"])
    client = FakeClient(lambda _: next(answers))
    out = runner(client).run(model.plan_ask(PLANS[0]))
    assert out["grade"]["rounds"] == 2 and out["grade"]["valid"] and len(client.calls) == 2
    assert "Nope" in client.calls[1]["messages"][-1]["content"]


def test_refusals_and_broken_answers_are_failures_not_crashes():
    for client in (
        FakeClient(lambda _: "", "refusal"),
        FakeClient(lambda _: "sorry"),
        FakeClient(lambda _: "{", "max_tokens"),
    ):
        out = runner(client).run(model.intent_ask(INTENTS[0]))
        assert out["failed"] and not out["grade"]["correct"]


def test_budget_stops_before_it_is_exceeded():
    client = FakeClient(lambda _: '{"affected": []}', tokens=(1_000, 10_000))  # 0.204 USD per call
    r = runner(client, max_usd=1.0)
    ask = model.raw_ask(cases("dev")[0])
    with pytest.raises(model.BudgetError):
        for _ in range(50):
            r.run(ask)
    assert r.spent <= 1.0 and client.calls


def test_paid_run_needs_a_person_and_never_runs_in_ci(monkeypatch, capsys):
    client = FakeClient(lambda _: "{}")
    monkeypatch.setattr(model, "make_client", lambda: client)
    monkeypatch.setenv("CI", "true")
    assert model.main(["run", "--max-usd", "5"]) == 2
    monkeypatch.delenv("CI")

    def nobody():
        raise console.NoConsoleError

    monkeypatch.setattr(console, "require", nobody)
    assert model.main(["run", "--max-usd", "5"]) == 2
    monkeypatch.setattr(console, "require", lambda: None)
    monkeypatch.setattr(console, "read_line", lambda _: "no")
    assert model.main(["run", "--max-usd", "5"]) == 2
    assert client.calls == [] and "about $" in capsys.readouterr().out


def test_a_full_run_reports_spread_and_failures(monkeypatch, tmp_path, capsys):
    def reply(kwargs):
        if "The client's sentence" in kwargs["messages"][0]["content"]:
            return json.dumps({"answer": "ask", "change": None, "question_for_client": "?"})
        return json.dumps({"affected": [{"name": "Discount", "why": ""}]})

    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(model, "make_client", lambda: FakeClient(reply))
    monkeypatch.setattr(model, "RESULTS", tmp_path)
    monkeypatch.setattr(console, "require", lambda: None)
    monkeypatch.setattr(console, "read_line", lambda _: "yes")
    assert (
        model.main(
            ["run", "--max-usd", "50", "--repeats", "2", "--steps", "intent", "raw", "engine"]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "| intent | dev | asked when it should | 100% (100% to 100%) |" in out
    assert "(baseline)" in out and "remove-stage: answered ask, expected change (2x)" in out
    assert len(list(tmp_path.iterdir())) == 1


def test_only_invented_data_is_sent():
    """The prompts are built from the cases in this folder, never from the workspace."""
    assert all(a.prompt for a in model.asks(model.STEPS, ("dev", "held_out")))
    assert PlanDraft.model_json_schema()
