import os

import keyring

from copilot import cli


def test_demo_runs_offline_and_restores_environment(tmp_path, capsys, isolated):
    before_home = os.environ.get("COPILOT_HOME")
    assert cli.main(["demo", "--out", str(tmp_path / "demo")]) == 0
    out = capsys.readouterr().out
    assert "validation catches a made-up field" in out and "Leads.Lead_Score" in out
    assert "applied 6 operations" in out and "soft rollback" in out
    assert "Acme Realty: change request" in out and "From plan v1 to v2" in out
    assert "verified in the org" in out and "copilot drift" in out
    assert (
        "Books function on invoice: 'check_deal'" in out and "writes to Books or Creator: 0" in out
    )
    assert "calculate_commission" in out and "Writes to the live org: 0" in out
    assert "plan v3 refused: 4 high-severity" in out and "saved plan v3" in out
    assert (
        "A new Creator app that reads from People" in out
        and "7 verified in the org, 1 needs" in out
    )
    assert "A custom module in Books" in out and "applied 18 operations" in out
    assert "Switched on: 0" in out  # no rule in Books runs before a person switches it on
    assert list((tmp_path / "demo").rglob("leave-desk.ds"))
    project = tmp_path / "demo" / "projects" / "acme-realty" / "onboarding"
    for rel in ["plans/plan.v1.md", "plans/plan.v2.md", "exports/signoff-v1.md", "exports/uat-v1.md",
                "exports/change-request-v1-to-v2.md", "handoff/functions/post_hot_lead.dg",
                "handoff/connections.md", "impact/impact.v1.md", "plans/plan.v3.md"]:  # fmt: skip
        assert (project / rel).exists(), rel
    assert any((project / "changesets").iterdir())
    # the demo used its own in-memory keychain and folders, then put everything back
    assert keyring.get_keyring() is isolated
    assert isolated.store == {}
    assert os.environ.get("COPILOT_HOME") == before_home


def test_doctor_and_version(capsys):
    assert cli.main(["doctor"]) == 1  # nothing configured in the isolated test env
    out = capsys.readouterr().out
    assert "zoho api client" in out and "copilot demo" in out
    try:
        cli.main(["--version"])
    except SystemExit as exc:
        assert exc.code == 0
    assert "copilot 0." in capsys.readouterr().out
