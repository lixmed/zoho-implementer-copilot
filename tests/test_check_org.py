"""`copilot check-org`: finds formats that differ from the docs, and shows nothing private."""

import fake_zoho
import pytest
import respx

from copilot import cli
from copilot.auth import secrets
from copilot.demo.negotiation import live_org
from copilot.orgs.registry import OrgProfile, OrgRegistry

PROD = "https://www.zohoapis.com"


@pytest.fixture
def org():
    secrets.save_client(secrets.ClientCredentials("cid", {"us": "sec"}))
    secrets.save_read_token("live", "rt")
    OrgRegistry().upsert(OrgProfile(slug="live", name="Secret Client Ltd", environment="production", dc="us",
                                    accounts_server=fake_zoho.ACCOUNTS, api_domain=PROD, scopes=[]))  # fmt: skip
    org = live_org(PROD)
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token").respond(200, json=fake_zoho.token_body(PROD, refresh=False))  # fmt: skip
        router.route(url__startswith=f"{PROD}/crm/v8").mock(side_effect=org.handle)
        yield org
    assert org.writes == []


def test_all_documented_formats_are_ok_and_nothing_private_is_shown(org, capsys):
    assert cli.main(["check-org", "live"]) == 0
    out = capsys.readouterr().out
    assert out.count("[ok]") == 11
    for private in (
        "Secret Client",
        "Negotiation",
        "Discount approval",
        "commission",
        "Deal process",
        "Sara",
        "Stage",
    ):
        assert private not in out


def test_other_formats_are_pointed_out(org, capsys):
    org.function_code["calculate_commission"] = '{"code": "x"}'
    del org.blueprints["bp1"]["states"]
    org.broken["/settings/automation/field_updates"] = "OAUTH_SCOPE_MISMATCH"
    assert cli.main(["check-org", "live"]) == 3
    out = capsys.readouterr().out
    assert "[different] function source code" in out and "looks like JSON" in out
    assert "[different] blueprint states" in out
    assert "[failed] field update actions" in out and "Connect the org again" in out


def test_an_empty_org_is_not_an_error(org, capsys):
    org.workflows, org.blueprints, org.org_functions = {}, {}, {}
    assert cli.main(["check-org", "live"]) == 0
    assert out_count(capsys) >= 6


def out_count(capsys) -> int:
    return capsys.readouterr().out.count("[nothing to check]")
