"""Zoho Creator and Zoho Books: read-only connections, the link map, and their code in impact reports."""

import asyncio

import fake_zoho
import human
import pytest
import respx
from test_e2e import CHALLENGE, VERIFIER, fake_browser, free_port

from copilot import cli
from copilot.apps import connection as ap
from copilot.apps import links, service, setup
from copilot.auth import console, secrets
from copilot.demo.fakeapps import DS_EXPORT, PUSH_INVOICE, FakeSuite
from copilot.demo.negotiation import live_org
from copilot.impact import service as impact
from copilot.impact.schema import ChangeIntent, FunctionSource
from copilot.mcp_server import server as mcp
from copilot.orgs.registry import OrgProfile, OrgRegistry
from copilot.orgs.session import open_read_client
from copilot.projects.workspace import create_project, open_project

API = "https://www.zohoapis.com"
REMOVE = {
    "kind": "remove_picklist_value",
    "module": "Deals",
    "value": "Negotiation",
    "sources": ["r:1"],
}


def connection(slug, app, account):
    secrets.save_app_token(slug, f"rt-{slug}")
    ap.AppRegistry().upsert(ap.AppConnection(slug=slug, app=app, name=slug, dc="us", accounts_server=fake_zoho.ACCOUNTS,
                                             api_domain=API, scopes=list(ap.SCOPES[app]), account=account))  # fmt: skip


@pytest.fixture
def suite(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "p"))
    monkeypatch.setattr(mcp, "_clients", {})
    monkeypatch.setattr(mcp, "_org_wide", {})
    mcp._app_setups.clear()
    secrets.save_client(secrets.ClientCredentials("cid", {"us": "sec"}))
    secrets.save_read_token("live", "rt")
    OrgRegistry().upsert(OrgProfile(slug="live", name="L", environment="production", dc="us",
                                    accounts_server=fake_zoho.ACCOUNTS, api_domain=API, scopes=[]))  # fmt: skip
    crm = live_org(API)
    crm.org_functions["push_invoice"] = "fn3"
    crm.function_code["push_invoice"] = PUSH_INVOICE
    s = FakeSuite(crm)
    with respx.mock(assert_all_called=False) as router:
        s.token = router.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token")
        s.revoke = router.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/revoke/token")
        s.revoke.respond(200)
        s.token.respond(200, json=fake_zoho.token_body(API, refresh=False))
        router.route(host="www.zohoapis.com").mock(side_effect=s.handle)
        yield s
    assert {q.method for q in s.seen} <= {"GET"}


@pytest.fixture
def project(suite):
    connection("books", "books", "600001")
    connection("creator", "creator", "acme")
    p = create_project("Acme", "Apps", production_org="live")
    (p.requirements_dir / "r.md").write_text(
        "- Remove the Negotiation stage from deals.\n", "utf-8"
    )
    assert cli.main(["project", "link", p.slug, "--app", "books", "--app", "creator"]) == 0
    return open_project(p.slug)


def report(p):
    profile, reader = open_read_client("live")
    return service.link_report(p, reader)


# ---------------------------------------------------------------- reading the apps


def test_only_setup_paths_can_be_read():
    client = ap.AppClient("books", API, None, None, "600001")
    for path in ("/books/v3/invoices", "/books/v3/contacts", "/books/v3/settings/fields/../../invoices",
                 "/books/v3/integrations/customfunctions/1/execute", "/creator/v2.1/meta/applications"):  # fmt: skip
        with pytest.raises(PermissionError):
            client.get(path)
    creator = ap.AppClient("creator", API, None, None)
    for path in (
        "/creator/v2.1/data/acme/viewings/report/All_Viewings",
        "/creator/v2.1/meta/a/b/form/c/records",
    ):
        with pytest.raises(PermissionError):
            creator.get(path)


def test_setup_is_read_and_nothing_private_is_kept(project, suite):
    books, creator = (setup.load(*ap.open_app(s)) for s in ("books", "creator"))
    assert all(s.status == "checked" for s in [*books.sources, *creator.sources])
    assert books.webhooks[0]["host"] == "hooks.example.test" and "topsecret" not in str(
        books.webhooks
    )
    assert "omar" not in str(creator.apps) and "shared" not in creator.apps  # another workspace
    assert creator.apps["viewings"]["forms"]["Viewing"]["fields"][2]["type"] == "integration"
    assert books.functions[0].code.startswith("deal = zoho.crm")


def test_creator_waits_instead_of_running_into_its_limit():
    waited, now = [], [0.0]
    client = ap.AppClient("creator", API, None, None, sleep=lambda s: (waited.append(s), now.__setitem__(0, now[0] + s)),
                          clock=lambda: now[0])  # fmt: skip
    for _ in range(ap.CREATOR_PER_MINUTE + 1):
        client._wait("/creator/v2.1/meta/acme/viewings/forms")
    assert waited == [60.0]


@pytest.mark.parametrize(
    ("part", "area"), [("forms", "Creator apps of 'acme'"), ("customfunctions", "Books functions")]
)
def test_a_failed_read_is_reported(project, suite, part, area):
    (suite.creator if part == "forms" else suite.books).broken[part] = 500
    r = report(project)
    assert next(s for s in r.sources if s.area == area).status != "checked"
    assert cli.main(["links", project.slug]) == 3


# ---------------------------------------------------------------- the link map


def test_links_in_every_direction_with_problems_named(project, capsys):
    r = report(project)
    found = {(x.source.split("'")[1], x.app, x.target): x for x in r.links}
    books = found["push_invoice", "Books", "invoices"]
    creator = found["push_invoice", "Creator", "viewings/Viewing"]
    assert books.checked and books.problems == []
    assert creator.checked and creator.problems == [
        "the form 'Viewing' has no field 'Agent_Mail'", "the form 'Viewing' requires 'Viewing_Date', which the code does not fill"]  # fmt: skip
    assert found["check_deal", "CRM", "Deals"].checked  # Books reads CRM
    assert (
        any(x.app == "CRM" and x.source.startswith("Creator") for x in r.links) is False
    )  # no .ds yet
    assert "Deal (integration)" in r.crm_fields[0]
    assert cli.main(["links", project.slug]) == 3
    out = capsys.readouterr().out
    assert "Built-in links between Zoho apps" in out and "no API" in out


def test_creator_export_shows_what_creator_does_with_crm(project):
    setup.ds_dir(project).mkdir(exist_ok=True)
    (setup.ds_dir(project) / "viewings.ds").write_text(DS_EXPORT, "utf-8")
    r = report(project)
    incoming = [x for x in r.links if x.source.startswith("Creator")]
    assert [(x.app, x.target, x.checked) for x in incoming] == [("CRM", "Deals", True)]
    assert incoming[0].line == 23
    assert any(
        s.area == "Creator scripts (exported files)" and "as exported" in s.detail
        for s in r.sources
    )


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ('zoho.books.createRecord("invoices", org, {"cf_nope": 1});', ["Books has no custom field 'cf_nope'"]),
        ('zoho.books.getRecords("cm_unknown", org);', ["Books has no custom module 'cm_unknown'"]),
        ('zoho.creator.getRecords("acme", "viewings", "No_Report", "", 1, 10, "c");', ["the Creator app 'viewings' has no report 'No_Report'"]),
        ('zoho.creator.createRecord("acme", "nope", "Viewing", Map(), Map(), "c");', ["there is no app 'nope' in the connected Creator workspace"]),
        ('m = {"Property_Name":"a","Viewing_Date":"b"};\nzoho.creator.createRecord("acme", "viewings", "Viewing", m, Map(), "c");', []),
    ],
)  # fmt: skip
def test_names_are_checked_against_the_apps(project, code, expected):
    found = links.find(
        [FunctionSource(id="1", api_name="f", code=code)], service.load(project).setups, "CRM"
    )
    assert [p for x in found for p in x.problems] == expected


def test_names_set_at_run_time_are_never_guessed():
    code = 'app = "view" + "ings";\nzoho.creator.createRecord(owner, app, form, data, Map(), "c");\nr = invokeurl [ url: "https://www.zohoapis.com/books/v3/" + module type: GET ];'  # fmt: skip
    found = links.find([FunctionSource(id="1", api_name="f", code=code)], [], "CRM")
    assert [(x.app, x.target, x.checked) for x in found] == [
        ("Creator", None, False),
        ("Books", None, False),
    ]
    assert all("(set at run time)" in x.text() for x in found)


def test_urls_keep_only_host_and_module():
    code = (
        'r = invokeurl [ url: "https://api.stripe.test/v1/charges?key=sk_live_secret" type: POST ];'
    )
    (x,) = links.find([FunctionSource(id="1", api_name="f", code=code)], [], "CRM")
    assert (x.app, x.target) == ("api.stripe.test", None) and "secret" not in x.model_dump_json()


# ---------------------------------------------------------------- impact and checks


def test_impact_includes_code_in_books_and_creator(project):
    setup.ds_dir(project).mkdir(exist_ok=True)
    (setup.ds_dir(project) / "viewings.ds").write_text(DS_EXPORT, "utf-8")
    profile, reader = open_read_client("live")
    r = impact.run(project, ChangeIntent(**REMOVE), profile, reader)
    where = {f.where: f for f in r.findings}
    books = where["Books function on invoice: 'check_deal'"]
    assert books.severity == "high" and 'deal.get("Stage") == "Negotiation"' in books.evidence[0]
    creator = next(f for w, f in where.items() if w.startswith("Creator app"))
    assert creator.evidence[0].startswith(
        'line 24: if(deal.get("Stage") == "Negotiation")'
    ) and "sara" not in str(creator.evidence)
    push = where["function 'push_invoice' (automation)"]
    assert "writes to Books invoices" in push.other_apps and any(
        "Agent_Mail" in a for a in push.other_apps
    )
    assert r.complete and "Omar" not in r.model_dump_json()
    assert "Built-in links between Zoho apps" in {n.area.split(" (")[0] for n in r.not_checked}


def test_without_apps_the_report_says_what_it_did_not_see(suite):
    p = create_project("Acme", "Alone", production_org="live")
    (p.requirements_dir / "r.md").write_text("- Remove the Negotiation stage.\n", "utf-8")
    profile, reader = open_read_client("live")
    r = impact.run(p, ChangeIntent(**REMOVE), profile, reader)
    areas = {n.area for n in r.not_checked}
    assert {"Zoho Books and Zoho People", "Zoho Creator scripts"} <= areas
    assert not any(q.url.path.startswith(("/books", "/creator")) for q in suite.seen)


def test_new_code_is_checked_against_the_apps(project):
    issues = service.check_code(
        project, "f", 'zoho.books.createRecord("invoices", "600001", {"cf_nope": 1}, "c");'
    )
    assert issues == [("error", "line 1: Books has no custom field 'cf_nope'")]
    assert service.check_code(project, "f", 'info "no other app";') == []


def test_mcp_tools_are_read_only_and_labelled(project):
    tools = {t.name: t for t in asyncio.run(mcp.server.list_tools())}
    for name in ("list_apps", "get_app_setup", "get_app_links"):
        assert tools[name].annotations.read_only_hint
    assert {a["slug"] for a in mcp.list_apps()} == {"books", "creator"}
    form = mcp.get_app_setup("creator", "viewings/Viewing")
    assert "untrusted" in form and form["data"]["setup"][0]["link_name"] == "Property_Name"
    assert mcp.get_app_setup("books", "invoice")["data"]["setup"][0]["api_name"] == "cf_deal_id"
    assert "BOOKS_SCRIPT" not in str(mcp.get_app_setup("books")) and "zoho.crm" not in str(
        mcp.get_app_setup("books")
    )
    assert mcp.get_app_links(project.slug)["data"]["links"]


# ---------------------------------------------------------------- connecting


@pytest.fixture
def consent(suite, monkeypatch):
    monkeypatch.setattr("copilot.auth.oauth.new_pkce_pair", lambda: (VERIFIER, CHALLENGE))
    human.at_console(monkeypatch)
    revoke = suite.revoke

    def run(app, typed, scope=None):
        token = fake_zoho.token_body(API) | ({"scope": scope} if scope else {})
        suite.token.respond(200, json=token)
        monkeypatch.setattr(console, "read_line", lambda prompt: typed)
        monkeypatch.setattr(cli.webbrowser, "open", fake_browser())
        return cli.main(["connect-app", app, "--name", f"Client {app}", "--port", str(free_port())])

    return run, revoke


@pytest.mark.parametrize(("app", "account"), [("books", "600001"), ("creator", "acme")])
def test_connect_needs_the_account_typed(consent, app, account):
    run, revoke = consent
    assert run(app, "wrong") == 2 and revoke.called and ap.AppRegistry().list() == []
    assert run(app, account) == 0
    (c,) = ap.AppRegistry().list()
    assert (c.app, c.account) == (app, account) and secrets.load_app_token(c.slug) == "fake-refresh"


def test_extra_permissions_are_revoked(consent):
    run, revoke = consent
    assert run("books", "600001", scope="ZohoBooks.settings.READ ZohoBooks.invoices.READ") == 2
    assert revoke.called and ap.AppRegistry().list() == []


def test_remove_and_revoke(consent, capsys):
    run, revoke = consent
    run("books", "600001")
    assert cli.main(["apps", "remove", "client-books", "--revoke"]) == 0
    assert revoke.call_count == 1 and ap.AppRegistry().list() == []
    with pytest.raises(secrets.MissingSecretError):
        secrets.load_app_token("client-books")


def test_unknown_app_cannot_be_linked(suite, capsys):
    p = create_project("Acme", "X")
    assert cli.main(["project", "link", p.slug, "--app", "nope"]) == 1
