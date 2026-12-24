"""Phase 3: production orgs can be connected for reading, and nothing can write to them."""

import json

import fake_zoho
import human
import pytest
import respx
from fake_builder import FakeOrg
from safety_project import SLUG, TOKEN, make_project
from test_e2e import CHALLENGE, VERIFIER, fake_browser, free_port

from copilot import cli
from copilot.audit.log import AuditLog
from copilot.auth import console, keys, oauth, secrets
from copilot.orgs.registry import OrgProfile, OrgRegistry
from copilot.orgs.write_access import open_write_client, save_write_token
from copilot.projects.workspace import create_project, open_project
from copilot.zoho.write import WriteRefusedError, ZohoWriteClient

PROD = "https://www.zohoapis.com"
ORG_ID = "900001"
GRANTED = " ".join(oauth.LEVEL1_SCOPES)


@pytest.fixture
def console_log(monkeypatch):
    """A person who types the right org id. Returns what they were shown."""
    secrets.save_client(secrets.ClientCredentials("cid", {"us": "sec"}))
    monkeypatch.setattr(oauth, "new_pkce_pair", lambda: (VERIFIER, CHALLENGE))
    human.at_console(monkeypatch, ORG_ID)
    shown = []
    monkeypatch.setattr(console, "read_line", lambda p: shown.append(p) or ORG_ID)
    return shown


def connect(
    monkeypatch, *flags, scope=GRANTED, api=PROD, env="production", slug="client-live", record=None
):
    """Returns (exit code, revoke route, probe route)."""
    token = fake_zoho.token_body(api_domain=api) | ({"scope": scope} if scope else {})
    respx.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token").respond(200, json=token)
    revoke = respx.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/revoke/token").respond(200)
    probe = respx.get(f"{api}/crm/v8/Leads/1")
    status, body = record or (401, {"code": "OAUTH_SCOPE_MISMATCH", "message": "bad scope"})
    probe.respond(status, json=body)
    fake_zoho.mount(respx.mock, api=api)
    monkeypatch.setattr(cli.webbrowser, "open", fake_browser())
    code = cli.main(["connect", "--name", "Client Live", "--slug", slug, "--env", env,
                     "--port", str(free_port()), *flags])  # fmt: skip
    return code, revoke, probe


# ---------------------------------------------------------------- connecting


@respx.mock
def test_production_connects_read_only_after_seeing_org_and_scopes(console_log, monkeypatch):
    code, revoke, _ = connect(monkeypatch, "--read-only")
    assert code == 0 and not revoke.called
    (prompt,) = console_log
    assert "Demo Realty" in prompt and ORG_ID in prompt and "PRODUCTION" in prompt
    for scope in oauth.LEVEL1_SCOPES:
        assert scope in prompt
    org = OrgRegistry().get("client-live")
    assert org.environment == "production" and org.write_scopes == []
    assert secrets.load_read_token("client-live") == "fake-refresh"
    assert secrets.load_sealed_write_token("client-live") is None
    assert cli.main(["snapshot", "client-live", "--out", str(OrgRegistry().path.parent)]) == 0


@pytest.mark.parametrize(
    "flags",
    [
        [],
        ["--allow-writes"],
        ["--read-only", "--allow-writes"],
        ["--read-only", "--allow-test-records", "--test-modules", "Leads"],
        ["--allow-test-records", "--test-modules", "Leads"],
    ],
    ids=["no flag", "writes", "read-only+writes", "read-only+records", "records"],
)
def test_forbidden_flag_combinations(console_log, monkeypatch, capsys, flags):
    human.unlock()
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: pytest.fail("must not open"))
    args = ["connect", "--name", "Client Live", "--env", "production", *flags]
    assert cli.main(args) == 2
    assert "--read-only" in capsys.readouterr().err
    assert OrgRegistry().list() == []


def test_read_only_with_writes_is_refused_for_every_environment(console_log, monkeypatch):
    human.unlock()
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: pytest.fail("must not open"))
    args = ["connect", "--name", "S", "--env", "sandbox", "--read-only", "--allow-writes"]
    assert cli.main(args) == 2


@pytest.mark.parametrize(
    "extra",
    ["ZohoCRM.modules.READ", "ZohoCRM.modules.leads.READ", "ZohoCRM.settings.fields.CREATE",
     "ZohoCRM.settings.ALL", "ZohoBooks.fullaccess.all"],
)  # fmt: skip
@respx.mock
def test_any_scope_beyond_the_expected_ones_is_revoked(console_log, monkeypatch, capsys, extra):
    """ZohoCRM.modules.READ also ends in .READ, but it reads customer records."""
    code, revoke, _ = connect(monkeypatch, "--read-only", scope=f"{GRANTED} {extra}")
    assert code == 2 and revoke.called
    assert extra in capsys.readouterr().err
    assert OrgRegistry().list() == []
    assert console_log == []  # not even asked


@respx.mock
def test_extra_scopes_are_refused_for_a_sandbox_too(console_log, monkeypatch):
    code, revoke, _ = connect(
        monkeypatch, env="sandbox", api="https://sandbox.zohoapis.com", scope=f"{GRANTED} ZohoCRM.modules.READ"
    )  # fmt: skip
    assert code == 2 and revoke.called


@respx.mock
def test_wrong_org_id_saves_nothing(console_log, monkeypatch):
    monkeypatch.setattr(console, "read_line", lambda p: "123")
    code, revoke, _ = connect(monkeypatch, "--read-only")
    assert code == 2 and revoke.called
    assert OrgRegistry().list() == []


@respx.mock
def test_sandbox_token_is_not_accepted_as_production(console_log, monkeypatch):
    code, revoke, _ = connect(monkeypatch, "--read-only", api="https://sandbox.zohoapis.com")
    assert code == 2 and revoke.called


def test_connecting_production_needs_a_person(monkeypatch, capsys):
    secrets.save_client(secrets.ClientCredentials("cid", {"us": "sec"}))
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: pytest.fail("must not open"))

    def nobody():
        raise console.NoConsoleError

    monkeypatch.setattr(console, "require", nobody)
    assert cli.main(["connect", "--name", "C", "--env", "production", "--read-only"]) == 2
    assert "interactive console" in capsys.readouterr().err


# ---------------------------------------------------------------- Zoho does not report scopes


@respx.mock
def test_unreported_scopes_are_checked_with_a_request_that_must_fail(console_log, monkeypatch):
    code, _, probe = connect(monkeypatch, "--read-only", scope=None)
    assert code == 0 and probe.call_count == 1
    assert "did not say which permissions" in console_log[0]
    assert "record access was refused, as it should be" in console_log[0]


@pytest.mark.parametrize("record", [(204, None), (200, {"data": []})])
@respx.mock
def test_if_records_are_readable_the_token_is_revoked(console_log, monkeypatch, capsys, record):
    code, revoke, _ = connect(monkeypatch, "--read-only", scope=None, record=record)
    assert code == 2 and revoke.called
    assert "customer records" in capsys.readouterr().err
    assert OrgRegistry().list() == []


@respx.mock
def test_an_unclear_probe_is_shown_not_hidden(console_log, monkeypatch):
    unclear = (400, {"code": "INVALID_DATA", "message": "invalid id"})
    assert connect(monkeypatch, "--read-only", scope=None, record=unclear)[0] == 0
    assert "could not be confirmed" in console_log[0] and "INVALID_DATA" in console_log[0]


# ---------------------------------------------------------------- separate profiles


@pytest.mark.parametrize("first", ["sandbox", "production"])
@respx.mock
def test_one_name_cannot_be_both_sandbox_and_production(console_log, monkeypatch, capsys, first):
    other = "sandbox" if first == "production" else "production"
    OrgRegistry().upsert(OrgProfile(slug="client-live", name="x", environment=first, dc="us",
                                    accounts_server=fake_zoho.ACCOUNTS, api_domain="https://x", scopes=[]))  # fmt: skip
    api = PROD if other == "production" else "https://sandbox.zohoapis.com"
    flags = ["--read-only"] if other == "production" else []
    code, revoke, _ = connect(monkeypatch, *flags, env=other, api=api)
    assert code == 2 and revoke.called
    assert "--slug" in capsys.readouterr().err
    assert OrgRegistry().get("client-live").environment == first


@pytest.fixture
def two_orgs(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "p"))
    human.connect_org("sbx", fake_zoho.DEV_API, fake_zoho.ACCOUNTS, [], environment="sandbox")
    OrgRegistry().upsert(OrgProfile(slug="live", name="L", environment="production", dc="us",
                                    accounts_server=fake_zoho.ACCOUNTS, api_domain=PROD, scopes=[]))  # fmt: skip


def test_project_can_name_both_orgs(two_orgs, capsys):
    assert (
        cli.main(["project", "new", "Acme", "CRM", "--org", "sbx", "--production-org", "live"]) == 0
    )
    info = open_project("acme/crm").info
    assert (info.org, info.production_org) == ("sbx", "live")
    capsys.readouterr()
    cli.main(["project", "list"])
    out = capsys.readouterr().out
    assert "sbx" in out and "live" in out


def test_existing_project_can_be_linked(two_orgs):
    create_project("Acme", "Old")
    assert cli.main(["project", "link", "acme/old", "--production-org", "live"]) == 0
    info = open_project("acme/old").info
    assert (info.org, info.production_org) == (None, "live")
    assert cli.main(["project", "link", "acme/old", "--org", "sbx"]) == 0
    assert open_project("acme/old").info.production_org == "live"
    assert cli.main(["project", "link", "acme/old"]) == 1  # nothing to do


@pytest.mark.parametrize(
    "flags", [["--org", "live"], ["--production-org", "sbx"], ["--org", "nope"]]
)
def test_orgs_cannot_be_linked_in_the_wrong_role(two_orgs, flags):
    assert cli.main(["project", "new", "Acme", "CRM", *flags]) == 1
    create_project("Acme", "Old")
    assert cli.main(["project", "link", "acme/old", *flags]) == 1
    assert open_project("acme/old").info.org is None


def test_projects_from_before_still_open(two_orgs):
    p = create_project("Acme", "Old", org="sbx")
    path = p.path / "project.json"
    data = json.loads(path.read_text("utf-8"))
    del data["production_org"]
    path.write_text(json.dumps(data), "utf-8")
    assert open_project("acme/old").info.production_org is None


# ---------------------------------------------------------------- nothing writes to production


@pytest.fixture
def production_project(tmp_path, monkeypatch):
    """Worst case: everything else is in place (approved plan, applied change set, write token),
    and only then the org turns out to be production."""
    p = make_project(tmp_path, monkeypatch)
    human.approve(p, 1)
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token").respond(200, json=TOKEN)
        FakeOrg().mount(router)
        assert human.apply(p).status == "applied"
    org = OrgRegistry().get("dev").model_copy(update={"environment": "production"})
    OrgRegistry().upsert(org)
    return p


@pytest.mark.parametrize(
    ("args", "line"),
    [
        (["apply", SLUG], SLUG),
        (["rollback", SLUG], ""),
        (["rollback", SLUG, "--hard"], "DELETE"),
        (["deluge", "push", SLUG, "count_hot"], "count_hot"),
        (["deluge", "test", SLUG, "count_hot"], "count_hot"),
        (["deluge", "loop", SLUG, "count_hot"], "count_hot"),
        (["deluge", "set-url", SLUG, "count_hot"], ""),
    ],
    ids=["apply", "rollback", "rollback-hard", "push", "test", "loop", "set-url"],
)
def test_every_write_command_refuses_production(
    production_project, monkeypatch, capsys, args, line
):
    human.at_console(monkeypatch, line)
    monkeypatch.setattr(keys, "unlock", lambda _p: pytest.fail("must refuse before the passphrase"))
    before = len(AuditLog().entries())
    fake = FakeOrg()
    fake.org_functions["count_hot"] = "fn-1"
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token").respond(200, json=TOKEN)
        fake.mount(router)
        assert cli.main(args) == 2
    assert "production" in capsys.readouterr().err
    assert fake.writes == [] and len(AuditLog().entries()) == before


def test_write_client_and_write_token_refuse_production(production_project):
    org, key = OrgRegistry().get("dev"), human.unlock()
    with pytest.raises(WriteRefusedError):
        ZohoWriteClient(org, None, AuditLog())
    with pytest.raises(WriteRefusedError):
        open_write_client(org, key)
    with pytest.raises(WriteRefusedError):
        save_write_token(org, "token", key)


def test_write_client_refuses_environments_it_does_not_know(production_project):
    org = OrgRegistry().get("dev").model_copy(update={"environment": "staging"})
    with pytest.raises(WriteRefusedError):
        ZohoWriteClient(org, None, AuditLog())
