"""End-to-end against a fake Zoho: connect (real callback server) -> snapshot -> MCP tools.

Only the network to Zoho is faked (respx). The CLI, OAuth callback server, keychain
layer, registry, read client and MCP server are the real code.
"""

import asyncio
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlencode, urlsplit

import fake_zoho
import human
import keyring
import pytest
import respx

from copilot import cli
from copilot.auth import console, oauth, secrets
from copilot.mcp_server import server as mcp_mod
from copilot.orgs.registry import OrgProfile, OrgRegistry
from copilot.orgs.write_access import load_write_token

# Fixed RFC 7636 vector so the fake browser can assert the exact challenge it receives
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def fake_browser(accounts_server=fake_zoho.ACCOUNTS, tamper_state=False):
    """Acts like the user approving in the browser: Zoho redirects to our callback."""

    def open_url(url: str) -> bool:
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert q["code_challenge"] == CHALLENGE
        params = {
            "code": "fake-code",
            "state": "evil" if tamper_state else q["state"],
            "location": "us",
            "accounts-server": accounts_server,
        }
        target = f"{q['redirect_uri']}?{urlencode(params)}"

        def hit():
            for _ in range(50):
                try:
                    urllib.request.urlopen(target, timeout=2)  # noqa: S310 (localhost)
                    return
                except urllib.error.HTTPError:
                    return  # server answered (e.g. 400 on rejected callback)
                except OSError:
                    time.sleep(0.1)

        threading.Thread(target=hit, daemon=True).start()
        return True

    return open_url


@pytest.fixture
def setup(monkeypatch):
    secrets.save_client(secrets.ClientCredentials("fake-client-id", {"us": "fake-secret"}))
    monkeypatch.setattr(oauth, "new_pkce_pair", lambda: (VERIFIER, CHALLENGE))
    mcp_mod._clients.clear()


def connect(monkeypatch, browser, env="developer"):
    monkeypatch.setattr(cli.webbrowser, "open", browser)
    return cli.main(["connect", "--name", "Demo Dev Org", "--env", env, "--port", str(free_port())])


@respx.mock
def test_full_flow_connect_snapshot_mcp(setup, monkeypatch, tmp_path, capsys):
    token = respx.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token")
    token.side_effect = lambda req: respx.MockResponse(200, json=fake_zoho.token_body())
    fake_zoho.mount(respx.mock)

    # 1. connect
    assert connect(monkeypatch, fake_browser()) == 0
    sent = parse_qs(token.calls[0].request.content.decode())
    assert sent["code_verifier"] == [VERIFIER]
    assert sent["code"] == ["fake-code"]

    org = OrgRegistry().get("demo-dev-org")
    assert (org.environment, org.dc, org.api_domain) == ("developer", "us", fake_zoho.DEV_API)
    assert org.zoho_org_id == "900001"
    assert keyring.get_password(secrets.SERVICE, "org:demo-dev-org:read") == "fake-refresh"
    registry_text = OrgRegistry().path.read_text()
    assert "fake-refresh" not in registry_text and "fake-secret" not in registry_text

    # 2. snapshot (skips modules that are not api_supported)
    assert cli.main(["snapshot", "demo-dev-org", "--out", str(tmp_path)]) == 0
    snap = json.loads((tmp_path / "demo-dev-org.json").read_text())
    assert set(snap["fields"]) == {"Leads", "Deals", "Properties"}
    assert snap["fields"]["Deals"][1]["lookup_module"] == "Properties"
    snap_text = json.dumps(snap)
    for pii in ("demo-realty.test", "Jane Fake", "555"):
        assert pii not in snap_text

    # 3. MCP tools through the real server object
    def call(name, **args):
        result = asyncio.run(mcp_mod.server.call_tool(name, args))
        assert not result.is_error, result
        if result.structured_content is not None:
            return json.dumps(result.structured_content)
        return " ".join(getattr(c, "text", "") for c in result.content)

    assert "demo-dev-org" in call("list_orgs")
    assert "Budget_Range" in call("get_fields", org="demo-dev-org", module="Leads")
    assert "Lead Information" in call("get_layouts", org="demo-dev-org", module="Leads")
    assert "assign_agent" in call("get_functions", org="demo-dev-org")
    org_info = call("get_org_info", org="demo-dev-org")
    assert "Demo Realty" in org_info and "owner@" not in org_info


@respx.mock
def test_connect_refuses_env_mismatch_and_revokes(setup, monkeypatch, capsys):
    respx.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token").respond(
        200,
        json=fake_zoho.token_body(api_domain="https://www.zohoapis.com"),  # production!
    )
    revoke = respx.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/revoke/token").respond(200)
    assert connect(monkeypatch, fake_browser()) == 2
    assert revoke.called
    assert OrgRegistry().list() == []
    assert "Refusing" in capsys.readouterr().err


PROD_API = "https://www.zohoapis.com"


def _prod_token():
    respx.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token").respond(
        200, json=fake_zoho.token_body(api_domain=PROD_API)
    )
    return respx.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/revoke/token").respond(200)


@respx.mock
def test_own_unpaid_org_connects_as_test_after_typed_id(setup, monkeypatch, capsys):
    revoke = _prod_token()
    fake_zoho.mount(respx.mock, api=PROD_API)
    human.at_console(monkeypatch, "900001")
    assert connect(monkeypatch, fake_browser(), env="test") == 0
    org = OrgRegistry().get("demo-dev-org")
    assert org.environment == "test" and org.edition == "free (enterprise trial)"
    assert not revoke.called


@respx.mock
def test_test_env_refuses_wrong_id(setup, monkeypatch, capsys):
    revoke = _prod_token()
    fake_zoho.mount(respx.mock, api=PROD_API)
    human.at_console(monkeypatch, "123")
    assert connect(monkeypatch, fake_browser(), env="test") == 2
    assert revoke.called and OrgRegistry().list() == []


@respx.mock
def test_test_env_refuses_paid_org(setup, monkeypatch, capsys):
    revoke = _prod_token()
    paid = {
        "org": [
            {
                **fake_zoho.ORG["org"][0],
                "license_details": {"paid": True, "paid_type": "enterprise"},
            }
        ]
    }
    respx.get(f"{PROD_API}/crm/v8/org").respond(200, json=paid)
    human.at_console(monkeypatch)
    monkeypatch.setattr(console, "read_line", lambda prompt: pytest.fail("must not ask"))
    assert connect(monkeypatch, fake_browser(), env="test") == 2
    assert revoke.called and OrgRegistry().list() == []
    assert "PAID license" in capsys.readouterr().err


@respx.mock
def test_connect_rejects_tampered_state(setup, monkeypatch, capsys):
    token = respx.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token").respond(200, json={})
    assert connect(monkeypatch, fake_browser(tamper_state=True)) == 1
    assert not token.called
    assert "state mismatch" in capsys.readouterr().err


@respx.mock
def test_connect_rejects_foreign_accounts_server(setup, monkeypatch, capsys):
    token = respx.post(url__regex=r".*/oauth/v2/token").respond(200, json={})
    assert connect(monkeypatch, fake_browser(accounts_server="https://evil.example")) == 1
    assert not token.called  # the client secret never left the machine
    assert OrgRegistry().list() == []


# ---------------------------------------------------------------- write access is a second consent


def _connect_with_writes(monkeypatch, *flags, tokens):
    """tokens: one token response body per consent. Returns (exit code, requested scopes, revoke)."""
    human.unlock()
    human.at_console(monkeypatch)
    asked, approve = [], fake_browser()

    def browser(url):
        asked.append(parse_qs(urlsplit(url).query)["scope"][0].split(","))
        return approve(url)

    route = respx.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token")
    route.side_effect = [respx.MockResponse(200, json=t) for t in tokens]
    revoke = respx.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/revoke/token").respond(200)
    monkeypatch.setattr(cli.webbrowser, "open", browser)
    code = cli.main(["connect", "--name", "Demo Dev Org", "--env", "developer",
                     "--port", str(free_port()), *flags])  # fmt: skip
    return code, asked, revoke


READ_TOKEN = fake_zoho.token_body() | {"refresh_token": "the-read-token"}
WRITE_TOKEN = fake_zoho.token_body() | {"refresh_token": "the-write-token"}


@respx.mock
def test_allow_writes_asks_twice_and_stores_two_tokens(setup, monkeypatch, isolated):
    fake_zoho.mount(respx.mock)
    code, asked, revoke = _connect_with_writes(
        monkeypatch, "--allow-writes", tokens=[READ_TOKEN, WRITE_TOKEN]
    )
    assert code == 0 and not revoke.called
    assert all(s.endswith(".READ") for s in asked[0])
    assert "ZohoCRM.settings.fields.CREATE" in asked[1]
    assert secrets.load_read_token("demo-dev-org") == "the-read-token"
    assert "the-write-token" not in json.dumps(list(isolated.store.values()))
    org = OrgRegistry().get("demo-dev-org")
    assert org.scopes == asked[0] and org.write_scopes == asked[1]
    assert load_write_token(org, human.unlock()) == "the-write-token"


@respx.mock
def test_allow_writes_needs_a_key_before_anything_is_requested(setup, monkeypatch, capsys):
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: pytest.fail("must not open"))
    assert cli.main(["connect", "--name", "X", "--env", "developer", "--allow-writes"]) == 2
    assert "copilot keys init" in capsys.readouterr().err


@respx.mock
def test_read_connection_is_refused_if_zoho_grants_more_than_read(setup, monkeypatch, capsys):
    fake_zoho.mount(respx.mock)
    wide = READ_TOKEN | {"scope": "ZohoCRM.org.READ ZohoCRM.settings.ALL"}
    code, _, revoke = _connect_with_writes(monkeypatch, tokens=[wide])
    assert code == 2 and revoke.called
    assert "ZohoCRM.settings.ALL" in capsys.readouterr().err
    assert OrgRegistry().list() == []


@respx.mock
def test_second_consent_for_another_org_is_revoked(setup, monkeypatch, capsys):
    fake_zoho.mount(respx.mock)
    other = {"org": [fake_zoho.ORG["org"][0] | {"id": "666"}]}
    route = respx.mock.routes["org"]
    route.side_effect = [
        respx.MockResponse(200, json=fake_zoho.ORG),
        respx.MockResponse(200, json=other),
    ]
    code, _, revoke = _connect_with_writes(
        monkeypatch, "--allow-writes", tokens=[READ_TOKEN, WRITE_TOKEN]
    )
    assert code == 2 and revoke.call_count == 1
    assert "token=the-write-token" in revoke.calls[0].request.content.decode()
    assert OrgRegistry().get("demo-dev-org").write_scopes == []
    assert secrets.load_sealed_write_token("demo-dev-org") is None


@respx.mock
def test_write_consent_is_refused_if_zoho_grants_more_than_asked(setup, monkeypatch, capsys):
    fake_zoho.mount(respx.mock)
    wide = WRITE_TOKEN | {"scope": "ZohoCRM.settings.fields.CREATE ZohoCRM.modules.ALL"}
    code, _, revoke = _connect_with_writes(monkeypatch, "--allow-writes", tokens=[READ_TOKEN, wide])
    assert code == 2 and "token=the-write-token" in revoke.calls[0].request.content.decode()
    assert "ZohoCRM.modules.ALL" in capsys.readouterr().err
    assert OrgRegistry().get("demo-dev-org").write_scopes == []
    assert secrets.load_sealed_write_token("demo-dev-org") is None


@respx.mock
def test_reconnecting_a_legacy_org_revokes_its_old_token(setup, monkeypatch):
    fake_zoho.mount(respx.mock)
    keyring.set_password(secrets.SERVICE, "org:demo-dev-org:refresh", "old-read-write-token")
    OrgRegistry().upsert(OrgProfile(slug="demo-dev-org", name="D", environment="developer", dc="us",
                                    accounts_server=fake_zoho.ACCOUNTS, api_domain=fake_zoho.DEV_API,
                                    scopes=["ZohoCRM.settings.fields.CREATE"]))  # fmt: skip
    code, _, revoke = _connect_with_writes(monkeypatch, tokens=[READ_TOKEN])
    assert code == 0
    assert "token=old-read-write-token" in revoke.calls[0].request.content.decode()
    assert secrets.load_legacy_token("demo-dev-org") is None
    assert OrgRegistry().get("demo-dev-org").write_scopes == []


@respx.mock
def test_read_only_reconnect_keeps_write_access_for_the_same_org_only(setup, monkeypatch, capsys):
    fake_zoho.mount(respx.mock)
    assert (
        _connect_with_writes(monkeypatch, "--allow-writes", tokens=[READ_TOKEN, WRITE_TOKEN])[0]
        == 0
    )
    assert _connect_with_writes(monkeypatch, tokens=[READ_TOKEN])[0] == 0
    org = OrgRegistry().get("demo-dev-org")
    assert load_write_token(org, human.unlock()) == "the-write-token"
    OrgRegistry().upsert(org.model_copy(update={"zoho_org_id": "another"}))
    assert _connect_with_writes(monkeypatch, tokens=[READ_TOKEN])[0] == 2
    assert "different org" in capsys.readouterr().err
