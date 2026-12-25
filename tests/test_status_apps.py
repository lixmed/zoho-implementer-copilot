"""What comes next, when a plan builds a Creator app or a module inside Books."""

import human
from test_app_plans import drafted, project  # noqa: F401 (fixtures)
from test_books_build import books, saved  # noqa: F401
from test_multi_app import suite  # noqa: F401
from test_verify_apps import file_of, leave_desk  # noqa: F401
from test_without_crm import checked

from copilot.changes import apply as ap_apply
from copilot.projects.status import status


def rows(p):
    return {i.item_id: i for i in status(p).items}


def told(p) -> str:
    return "\n".join(s.what for s in status(p).next)


def test_a_new_creator_app_is_imported_in_one_step(leave_desk, suite):  # noqa: F811
    text = told(leave_desk)
    assert "Create in Zoho: " in text
    step = next(s for s in status(leave_desk).next if "Import the new Creator app 'leave-desk'" in s.what)  # fmt: skip
    assert len(step.items) == 11 and step.command == "copilot plan export acme/leaves steps"
    assert "Do by hand in Zoho Creator" not in text
    assert "Try with one test record each" in text and "P-004" in text and "P-014" in text
    # afterwards the forms are seen, and what Creator doesn't tell is confirmed by a person
    suite.creator.import_app("leave-desk", file_of(leave_desk))
    checked(leave_desk)
    assert rows(leave_desk)["P-003"].state == "done"
    text = told(leave_desk)
    assert "Import the new Creator app" not in text
    assert "What the tool can't check, you sign for" in text


def test_a_rule_in_books_still_needs_a_person(books):  # noqa: F811
    p = books.project
    saved(p)
    assert rows(p)["P-007"].state == "apply" and rows(p)["P-007"].function == "sign_contract"
    human.apply(p)
    rule = rows(p)["P-007"]
    assert rule.state == "by_hand"
    assert "Made switched off: add its conditions, then Mark as Active" in rule.detail
    assert rows(p)["P-002"].state == "done"
    checked(p)
    rule = rows(p)["P-007"]
    assert rule.state == "by_hand" and rule.to_confirm


def test_a_run_that_stopped_says_what_is_wrong(books):  # noqa: F811
    p = books.project
    saved(p)
    books.refuse = ["inactive"]  # Books makes the rule, and does not switch it off
    assert human.apply(p).status == "partial"
    rule = rows(p)["P-007"]
    assert rule.state == "problem" and "SWITCHED ON" in rule.detail
    assert status(p).next[0].items == ["P-007"]
    assert rows(p)["P-010"].detail == "not reached, because an earlier step failed"
    # somebody switched it off by hand. The next check sees that
    next(w for w in books.workflows if w["workflow_name"] == rule.title)["is_active"] = False
    checked(p)
    assert rows(p)["P-007"].state == "by_hand" and rows(p)["P-007"].to_confirm


def test_a_soft_rollback_says_what_stays(books):  # noqa: F811
    p = books.project
    saved(p)
    human.apply(p)
    ap_apply.rollback(p, lambda _: True, human.unlock)
    module = rows(p)["P-002"]
    assert module.state == "apply" and "rolled back" in module.detail
    assert "Books has no way to switch a module off" in module.detail
