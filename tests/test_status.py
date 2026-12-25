"""`copilot status`: where a project stands and what comes next. Only the project's own files are read."""

import json
import shlex
from datetime import UTC, datetime, timedelta

import fake_zoho
import human
import pytest
import respx
from fake_builder import FakeOrg

from copilot import cli
from copilot.auth import secrets
from copilot.changes import apply as ap
from copilot.deluge import handoff, testloop
from copilot.mcp_server import server as mcp
from copilot.orgs.registry import OrgRegistry
from copilot.orgs.session import open_read_client
from copilot.planner import service as planner
from copilot.projects.status import status
from copilot.projects.workspace import create_project, open_project
from copilot.verify import service as delivery
from copilot.zoho.write import BUILDER_WRITE_SCOPES, FUNCTION_WRITE_SCOPES

REQS = """- Agents must flag how hot a lead is.
- Hot leads need a call task within a day.
- Count the hot leads every day.
- Commission must never be negative.
- Maybe we want another stage.
"""
TEST = handoff.TestCase(name="t", input={}, expected={"status": "ok"})
CODE = 'string standalone.count_hot()\n{\n\tinfo "x";\n\treturn "1";\n}\n'


def item(kind, id_, unit, title, **rest):
    return {"kind": kind, "id": id_, "title": title, "rationale": "r", "sources": [f"reqs:{unit}"],
            "estimate_minutes": 10, **rest}  # fmt: skip


def plan(**change) -> dict:
    return {
        "summary": "s",
        "items": [
            item("field", "P-001", 1, "Lead temperature", module="Leads", field_label="Lead Temperature",
                 api_name="Lead_Temperature", data_type="picklist", picklist_values=["Hot", "Cold"]),
            item("workflow", "P-002", 2, "Hot lead call task", module="Leads", trigger="create", criteria="is hot",
                 conditions=[{"field": "Lead_Temperature", "comparator": "equal", "value": "Hot"}],
                 actions=[{"type": "task", "details": "call", "task": {"subject": "Call", "due_in_days": 1}}]),
            item("function", "P-003", 3, "Count hot leads", name="count_hot", category="standalone", purpose="count"),
            item("validation_rule", "P-004", 4, "Commission >= 0", module="Deals", steps_hint="Commission >= 0"),
            item("picklist_change", "P-005", 5, "New stage", module="Leads", field_api_name="Lead_Source", add_values=["Fair"]),
        ],
        "questions": [{"id": "Q-001", "question": "Which stage do you want?", "why_it_matters": "w",
                       "blocks": ["P-005"], "sources": ["reqs:5"]}],
        **change,
    }  # fmt: skip


@pytest.fixture
def org():
    return FakeOrg()


@pytest.fixture
def project(tmp_path, monkeypatch, org):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "projects"))
    secrets.save_client(secrets.ClientCredentials("cid", {"us": "sec"}))
    human.connect_org("dev", fake_zoho.DEV_API, fake_zoho.ACCOUNTS, [*BUILDER_WRITE_SCOPES, *FUNCTION_WRITE_SCOPES])  # fmt: skip
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token").respond(
            200, json=fake_zoho.token_body(refresh=False)
        )
        org.mount(router)
        org.calls = router.calls
        yield create_project("Acme", "Status", org="dev")


@pytest.fixture
def planned(project):
    (project.requirements_dir / "reqs.md").write_text(REQS, "utf-8")
    save(project)
    return project


@pytest.fixture
def approved(planned):
    human.approve(planned, 1)
    return planned


def save(p, draft=None):
    _, reader = open_read_client("dev")
    out = planner.save(p, draft or plan(), lambda: reader)
    assert not out.get("errors"), out
    return out


def states(p) -> dict[str, str]:
    return {i.item_id: i.state for i in status(p).items}


def first(p):
    return status(p).next[0]


def steps(p) -> str:
    rows = status(p).next
    for s in rows:
        if s.command:  # what it says has to exist
            cli.build_parser().parse_args(shlex.split(s.command)[1:])
    return "\n".join(f"{s.what} {s.command or ''}" for s in rows)


def shown(p, capsys) -> str:
    capsys.readouterr()
    assert cli.main(["status", p.slug]) == 0
    return capsys.readouterr().out


# ---------------------------------------------------------------- before the approval


def test_a_new_project_asks_for_the_clients_files(project):
    s = status(project)
    assert s.files == 0 and s.plan is None
    assert str(project.requirements_dir) in s.next[0].what


def test_files_without_a_plan_are_for_the_agent(project):
    (project.requirements_dir / "reqs.md").write_text(REQS, "utf-8")
    s = status(project)
    assert (s.files, s.requirements) == (1, 5)
    assert s.next[0].who == "agent" and "plan_project" in s.next[0].what


def test_a_file_nobody_read_comes_first(project):
    (project.requirements_dir / "reqs.md").write_text(REQS, "utf-8")
    (project.requirements_dir / "whiteboard.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 50)
    s = status(project)
    assert [u.file for u in s.unread] == ["whiteboard.jpg"]
    assert s.next[0].who == "you" and "whiteboard.jpg.txt" in s.next[0].what
    assert "plan_project" in s.next[1].what
    (project.requirements_dir / "whiteboard.jpg.txt").write_text("Move stock to Inventory.", "utf-8")  # fmt: skip
    assert not status(project).unread


def test_a_plan_that_deals_with_the_unread_file_is_enough(project):
    (project.requirements_dir / "reqs.md").write_text(REQS, "utf-8")
    (project.requirements_dir / "voice.opus").write_bytes(b"OggS" + b"0" * 50)
    ask = {"id": "Q-002", "question": "What does the voice message say?", "why_it_matters": "w", "sources": ["voice-opus:1"]}  # fmt: skip
    save(project, plan(questions=[*plan()["questions"], ask]))
    assert status(project).unread and "voice" not in first(project).what


def test_a_plan_waits_for_the_answers_and_the_approval(planned):
    s = status(planned)
    assert s.plan == 1 and s.approved is None and "no plan is approved" in s.not_approved
    assert [q.id for q in s.questions] == ["Q-001"] and s.questions[0].blocks == ["P-005"]
    assert s.next[0].command == f"copilot plan export {planned.slug} signoff"
    assert s.next[1].command == f"copilot plan approve {planned.slug} --version 1"


def test_a_plan_that_can_not_be_approved_says_why(planned):
    md = planned.plans_dir / "plan.v1.md"
    md.write_text(md.read_text("utf-8") + "changed", "utf-8")
    s = status(planned)
    assert "copilot plan render" in " ".join(x.what for x in s.next)
    assert not any("plan approve" in (x.command or "") for x in s.next)


def test_new_client_files_make_the_plan_outdated(approved):
    (approved.requirements_dir / "mail.md").write_text("- Also flag cold deals.\n", "utf-8")
    s = status(approved)
    assert s.new_requirements == ["mail:1"] and s.approved is None
    assert s.next[0].who == "agent" and "mail:1" in s.next[0].what
    assert not any((x.command or "").startswith(("copilot apply", "copilot plan approve")) for x in s.next)  # fmt: skip


def test_a_newer_plan_comes_with_its_change_request(approved):
    save(approved, plan(summary="another"))
    s = status(approved)
    assert (s.plan, s.approved) == (2, 1)
    commands = [x.command for x in s.next]
    assert commands.index(f"copilot plan diff {approved.slug}") < commands.index(f"copilot plan approve {approved.slug} --version 2")  # fmt: skip


# ---------------------------------------------------------------- building


def test_each_item_says_what_it_waits_for(approved):
    assert states(approved) == {
        "P-001": "apply", "P-002": "apply", "P-003": "write_code", "P-004": "by_hand", "P-005": "answer",
    }  # fmt: skip
    text = steps(approved)
    assert f"copilot apply {approved.slug}" in text and "write_deluge" in text
    assert "Q-001" in text and "P-004" in text
    assert text.index("write_deluge") < text.index("copilot apply")


def test_applying_moves_on_to_the_code(approved, org):
    handoff.save_function(approved, "count_hot", CODE, [])
    assert states(approved)["P-003"] == "push"
    assert human.apply(approved).status == "applied"
    s = status(approved)
    assert {i.item_id for i in s.items if i.state == "done"} == {"P-001", "P-002"}
    assert s.next[0].command == f"copilot deluge push {approved.slug} count_hot"


def test_a_rule_that_runs_a_new_function_waits_for_the_push(planned):
    draft = plan()
    draft["items"][1]["actions"] = [{"type": "function", "details": "count", "function": "count_hot"}]  # fmt: skip
    draft["items"][2]["category"] = "automation"
    save(planned, draft)
    human.approve(planned, 2)
    handoff.save_function(planned, "count_hot", CODE, [])
    commands = [x.command or "" for x in status(planned).next]
    push = next(n for n, c in enumerate(commands) if "deluge push" in c)
    assert push < next(n for n, c in enumerate(commands) if "copilot apply" in c)


def test_rolled_back_is_to_do_again(approved):
    cs = human.apply(approved)
    ap.rollback(approved, lambda _: True, human.unlock, cs.id)
    row = next(i for i in status(approved).items if i.item_id == "P-002")
    assert row.state == "apply" and "rolled back" in row.detail


def test_what_failed_is_named(approved, org):
    org.fail_on = "POST /settings/automation/workflow_rules"
    assert human.apply(approved).status == "partial"
    row = next(i for i in status(approved).items if i.item_id == "P-002")
    assert row.state == "apply" and "failed" in row.detail


def test_an_item_that_changed_after_it_was_applied(approved):
    human.apply(approved)
    draft = plan()
    draft["items"][0]["picklist_values"] = ["Hot", "Warm", "Cold"]
    save(approved, draft)
    human.approve(approved, 2)
    row = next(i for i in status(approved).items if i.item_id == "P-001")
    assert row.state == "by_hand" and "changed" in row.detail and "v1" in row.detail
    assert states(approved)["P-002"] == "done"


def push(p, ok=True, **extra):
    code = handoff.load_function_code(p, "count_hot")
    handoff.record_push(p, "count_hot", {"pushed": ok, "org": "dev", "code_sha": handoff.code_sha(code), **extra})  # fmt: skip


def run(p, passed=1, failed=0):
    code = handoff.load_function_code(p, "count_hot")
    r = testloop.TestRun(function="count_hot", org="dev", code_sha=handoff.code_sha(code), auth="oauth",
                         passed=passed, failed=failed)  # fmt: skip
    (handoff.handoff_dir(p) / "count_hot.testrun.json").write_text(r.model_dump_json(), "utf-8")


def test_a_function_goes_from_code_to_tested(approved):
    handoff.save_function(approved, "count_hot", CODE, [TEST])
    push(approved, ok=False, code="INVALID_REQUEST", fallback="paste it")
    assert states(approved)["P-003"] == "by_hand"
    push(approved)
    assert states(approved)["P-003"] == "test"
    run(approved, 0, 1)
    row = next(i for i in status(approved).items if i.item_id == "P-003")
    assert row.state == "test" and "1 failed" in row.detail
    run(approved)
    assert states(approved)["P-003"] == "done"
    handoff.save_function(approved, "count_hot", CODE.replace('"1"', '"2"'), [TEST])  # fmt: skip
    row = next(i for i in status(approved).items if i.item_id == "P-003")
    assert row.state == "push" and "changed" in row.detail


def test_a_function_without_test_cases_does_not_wait_for_a_test(approved):
    handoff.save_function(approved, "count_hot", CODE, [])
    push(approved)
    row = next(i for i in status(approved).items if i.item_id == "P-003")
    assert row.state == "done" and "no test" in row.detail


def test_push_stores_which_code_it_sent(approved, org):
    from copilot.deluge.push import push_function

    handoff.save_function(approved, "count_hot", CODE, [])
    push_function(approved, "count_hot", lambda _: True, human.unlock)
    assert handoff.last_push(approved, "count_hot")["code_sha"] == handoff.code_sha(CODE)


# ---------------------------------------------------------------- checking and going live


def verify(p):
    profile, reader = open_read_client("dev")
    return delivery.verify(p, profile, reader)[0]


@pytest.fixture
def built(approved, org):
    human.apply(approved)
    handoff.save_function(approved, "count_hot", CODE, [])
    org.org_functions["count_hot"], org.function_code["count_hot"] = "fn9", CODE
    push(approved)
    return approved


def test_after_building_comes_the_check(built):
    s = status(built)
    assert s.checked is None
    commands = [x.command for x in s.next]
    assert f"copilot verify {built.slug}" in commands
    verify(built)
    s = status(built)
    assert s.checked and s.checked.version == 1 and not s.checked.outdated
    assert f"copilot verify {built.slug}" not in [x.command for x in s.next]


def test_what_only_a_person_can_check_is_confirmed_by_that_person(built):
    verify(built)
    s = status(built)
    row = next(i for i in s.items if i.item_id == "P-004")
    assert row.state == "by_hand"
    step = next(x for x in s.next if "--confirm" in (x.command or ""))
    assert step.items == ["P-004"] and step.command.startswith(f"copilot verify {built.slug} --confirm P-004 --note")  # fmt: skip


def test_a_difference_is_a_problem_and_comes_first(built, org):
    rule = next(w for w in org.workflows.values() if w["name"] == "Hot lead call task")
    rule["status"] = {"active": False}
    verify(built)
    s = status(built)
    row = next(i for i in s.items if i.item_id == "P-002")
    assert row.state == "problem" and row.detail
    assert "P-002" in s.next[0].what and s.checked.problems == ["P-002"]


def test_a_check_from_before_the_last_change_is_outdated(built):
    verify(built)
    handoff.record_push(built, "count_hot", {"pushed": True, "org": "dev", "code_sha": handoff.code_sha(CODE)})  # fmt: skip
    s = status(built)
    assert s.checked.outdated and f"copilot verify {built.slug}" in [x.command for x in s.next]


def finish(p):
    """Answer the question, build, check and confirm everything."""
    draft = plan(questions=[])
    save(p, draft)
    human.approve(p, 2)
    human.apply(p)
    verify(p)
    delivery.confirm(p, delivery.prepare_confirmation(p, "P-004", "dev", "tried it"), human.unlock())  # fmt: skip
    verify(p)


def test_a_finished_build_goes_to_the_client(built):
    finish(built)
    s = status(built)
    assert {i.state for i in s.items} == {"done"}
    assert s.next[0].command == f"copilot plan export {built.slug} uat"
    assert cli.main(["plan", "export", built.slug, "uat"]) == 0
    assert not any("export acme/status uat" in (x.command or "") for x in status(built).next)


def test_going_live_depends_on_where_it_was_built(built):
    finish(built)
    assert "can't be deployed" in steps(built)  # a developer org
    assert f"copilot plan export {built.slug} live" in steps(built)
    reg = OrgRegistry()
    reg.upsert(reg.get("dev").model_copy(update={"environment": "sandbox"}))
    assert "Deploy Changes to Production" in steps(built) and f"{built.slug} live" not in steps(
        built
    )


def test_live_and_checked_means_done(built, monkeypatch):
    finish(built)
    cli.main(["plan", "export", built.slug, "uat"])
    reg = OrgRegistry()
    reg.upsert(reg.get("dev").model_copy(update={"slug": "live", "environment": "production"}))
    p = open_project(built.slug)
    from copilot.projects.workspace import link_orgs

    link_orgs(p, None, "live")
    report = delivery.latest_report(p, "dev").model_copy(
        update={"org": "live", "environment": "production", "checked_at": datetime.now(UTC) + timedelta(minutes=1)}
    )  # fmt: skip
    delivery._save(p, report)
    s = status(p)
    assert s.live_checked and [x.command for x in s.next] == [f"copilot drift {p.slug} --live"]


# ---------------------------------------------------------------- how it is shown


def test_the_command_shows_it_in_plain_words(approved, capsys):
    out = shown(approved, capsys)
    for part in ("1 file", "5 sentences", "v1", "approved", "Q-001", "Which stage do you want?",
                 "P-001 Lead temperature", "Next", f"copilot apply {approved.slug}"):  # fmt: skip
        assert part in out, part


def test_all_projects_at_a_glance(approved, capsys):
    create_project("Zed", "Empty")
    capsys.readouterr()
    assert cli.main(["status"]) == 0
    rows = capsys.readouterr().out.splitlines()
    assert any(approved.slug in r for r in rows) and any("zed/empty" in r for r in rows)


def test_no_projects_yet(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "none"))
    assert cli.main(["status"]) == 0
    assert "copilot project new" in capsys.readouterr().out


def test_the_agent_can_ask_too_and_nothing_is_called_in_zoho(approved, org):
    before = len(org.calls)
    out = mcp.get_project_status(approved.slug)
    assert out["untrusted"] and out["data"]["plan"] == 1
    json.dumps(out)
    assert len(org.calls) == before


def test_a_project_without_an_org_says_so(project):
    p = create_project("Acme", "Offline")
    (p.requirements_dir / "reqs.md").write_text(REQS, "utf-8")
    planner.save(p, plan(), lambda: None)
    human.approve(p, 1)
    text = steps(p)
    assert f"copilot project link {p.slug} --org" in text
    assert "copilot apply" not in text and "copilot verify" not in text
