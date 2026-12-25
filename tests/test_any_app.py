"""Any Zoho app through a profile, integrations between apps, and building in the browser."""

import json
from datetime import UTC, datetime, timedelta

import fake_zoho
import httpx
import human
import pytest
import respx

from copilot import cli
from copilot.apps import connection as ap
from copilot.apps import integrate, links, profiles, service, setup
from copilot.auth import secrets
from copilot.browser import session
from copilot.deluge import handoff
from copilot.demo.fakeapps import FakeSuite
from copilot.demo.fakezoho import FakeOrg
from copilot.impact.schema import FunctionSource
from copilot.mcp_server import server as mcp
from copilot.orgs.registry import OrgRegistry
from copilot.orgs.session import open_read_client
from copilot.planner import service as planner
from copilot.planner import store
from copilot.planner.click_list import render_click_list
from copilot.projects.workspace import create_project, open_project
from copilot.verify import service as delivery
from copilot.zoho.write import BUILDER_WRITE_SCOPES

API = fake_zoho.DEV_API
DESK = "https://desk.zoho.com"
REQS = """- When a deal is won, open a ticket for the handover.
- Viewings need a feedback field.
- Remind the agent after a viewing.
- Commission must never be negative.
- Tickets need the deal's name.
"""
REMIND = (
    'info "remind the agent";\nsendmail\n[\n\tfrom : zoho.adminuserid\n\tto : input.Agent\n];\n'
)


class FakeDesk:
    def __init__(self):
        self.fields = {m: [{"apiName": "subject", "displayLabel": "Subject", "type": "Text", "isMandatory": True},
                           {"apiName": "description", "displayLabel": "Description", "type": "Textarea", "isMandatory": False,
                            "defaultValue": "Omar Haddad"},
                           {"apiName": "cf_deal_id", "displayLabel": "Deal id", "type": "Text", "isMandatory": False}]
                       for m in ("tickets", "contacts", "accounts", "tasks")}  # fmt: skip
        self.seen = []

    def handle(self, request):
        self.seen.append(request)
        path, q = request.url.path, request.url.params
        if path == "/api/v1/organizations":
            return httpx.Response(
                200, json={"data": [{"id": 77, "companyName": "Acme", "phoneNumber": "123"}]}
            )
        if request.headers.get("orgId") != "77":
            return httpx.Response(403, json={"errorCode": "FORBIDDEN", "message": "orgId"})
        if q["module"] not in self.fields:
            return httpx.Response(422, json={"errorCode": "INVALID_DATA", "message": "module"})
        return httpx.Response(200, json={"data": self.fields[q["module"]]})


def item(kind, id_, unit, **rest):
    return {"kind": kind, "id": id_, "title": rest.pop("title", id_), "rationale": "r", "sources": [f"reqs:{unit}"],
            "estimate_minutes": 10, **rest}  # fmt: skip


def plan(**change) -> dict:
    integration = {
        "source_app": "crm", "source_where": "Deals", "event": "the deal is won", "target_app": "desk", "target_where": "tickets",
        "function": "open_ticket", "connection": "desk_conn", "store_id_in": "Ticket_Id",
        "mapping": [{"target": "subject", "source": "Deal_Name"}, {"target": "cf_deal_id", "source": "id"},
                    {"target": "description", "constant": 'Say "hello"'}], **change,
    }  # fmt: skip
    return {"summary": "s", "items": [
        item("integration", "P-001", 1, **integration),
        item("function", "P-002", 1, name="open_ticket", category="automation", purpose="open a ticket", connections=["desk_conn"]),
        item("connection", "P-003", 1, service="Zoho Desk", connection_name="Desk", link_name="desk_conn", scopes=[{"scope": "Desk.tickets.CREATE", "reason": "create"}]),
        item("field", "P-004", 1, module="Deals", field_label="Ticket Id", api_name="Ticket_Id", data_type="text"),
        item("app_field", "P-005", 2, app="creator", where="viewings/Viewing", label="Feedback", data_type="multi line"),
        item("app_function", "P-006", 3, app="creator", name="remind_agent", where="viewings", purpose="remind", runs_when="on add of a Viewing"),
        item("validation_rule", "P-007", 4, module="Deals", steps_hint="Commission must be 0 or more"),
        item("app_field", "P-008", 5, app="desk", where="tickets", label="Deal Name", data_type="Text"),
    ]}  # fmt: skip


def connect(slug, app, account, **kw):
    secrets.save_app_token(slug, "rt")
    base = ap.base_url(app, fake_zoho.ACCOUNTS, API)
    ap.AppRegistry().upsert(ap.AppConnection(slug=slug, app=app, name=slug, dc="us", accounts_server=fake_zoho.ACCOUNTS,
                                             api_domain=base, scopes=list(ap.scopes_for(app)), account=account, **kw))  # fmt: skip


@pytest.fixture
def suite(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "p"))
    mcp._app_setups.clear()
    monkeypatch.setattr(mcp, "_clients", {})
    secrets.save_client(secrets.ClientCredentials("cid", {"us": "sec"}))
    human.connect_org("dev", API, fake_zoho.ACCOUNTS, BUILDER_WRITE_SCOPES)
    s = FakeSuite(FakeOrg(API))
    s.desk = FakeDesk()
    with respx.mock(assert_all_called=False) as router:
        s.token = router.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token")
        s.token.respond(200, json=fake_zoho.token_body(API, refresh=False))
        s.revoke = router.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/revoke/token")
        s.revoke.respond(200)
        router.route(host="desk.zoho.com").mock(side_effect=s.desk.handle)
        router.route(host="developer.zohoapis.com").mock(side_effect=s.handle)
        yield s


@pytest.fixture
def project(suite):
    connect("desk", "desk", "77", environment="test")
    connect("creator", "creator", "acme", stage="development")
    p = create_project("Acme", "Any", org="dev")
    (p.requirements_dir / "reqs.md").write_text(REQS, "utf-8")
    assert cli.main(["project", "link", p.slug, "--app", "desk", "--app", "creator"]) == 0
    return open_project(p.slug)


def save(p, draft=None):
    _, reader = open_read_client("dev")
    return planner.save(p, draft or plan(), lambda: reader)


def errors(p, **change) -> str:
    return " | ".join(e["message"] for e in save(p, plan(**change))["errors"])


# ---------------------------------------------------------------- profiles


def test_every_built_in_profile_is_valid_and_reads_only():
    known = profiles.built_in()
    assert {"creator", "books", "people", "desk", "recruit", "bigin", "inventory"} <= set(known)
    for p in known.values():
        assert all(s.upper().endswith(".READ") for s in ap.scopes_for(p.app))


def own(**change) -> str:
    return json.dumps(
        json.loads(profiles.template()) | {"app": "myapp", "title": "Zoho My App"} | change
    )


@pytest.mark.parametrize(
    "change",
    [
        {"scopes": ["Desk.tickets.ALL"]},
        {"scopes": []},
        {"host": "evil.example"},
        {"app": "crm"},
        {"app": "books"},
        {"app": "../x"},
        {"built_in_reader": True},
        {"containers": {"path": "/api/../secrets", "rows": "a", "id": "b", "name": "c"}},
        {"containers": {"path": "https://evil.test/x", "rows": "a", "id": "b", "name": "c"}},
        {"unknown_key": 1},
    ],
)  # fmt: skip
def test_a_profile_cannot_widen_what_the_tool_may_do(change):
    with pytest.raises(ValueError):
        profiles.parse(own(**change))


def test_adding_a_profile_needs_a_person(tmp_path, monkeypatch, capsys):
    f = tmp_path / "myapp.json"
    f.write_text(own(), "utf-8")
    human.at_console(monkeypatch, "no")
    assert cli.main(["app-profile", "add", str(f)]) == 2
    human.at_console(monkeypatch, "myapp")
    assert cli.main(["app-profile", "add", str(f)]) == 0
    assert profiles.title("myapp") == "Zoho My App" and ap.scopes_for("myapp")
    (profiles.user_dir() / "broken.json").write_text("{", "utf-8")
    assert cli.main(["app-profile", "list"]) == 0
    out = capsys.readouterr()
    assert "added by you" in out.out and "broken.json" in out.err


def test_an_app_is_read_through_its_profile(project, suite):
    desk = setup.load(*ap.open_app("desk"))
    assert desk.forms["tickets"]["fields"][0] == {
        "link_name": "subject",
        "display_name": "Subject",
        "type": "Text",
        "mandatory": True,
    }
    assert (
        desk.sources[0].status == "partial" and "products" in desk.sources[0].detail
    )  # not in this org
    assert "Omar" not in str(desk.forms)
    assert {r.method for r in suite.desk.seen} == {"GET"}
    client = ap.open_app("desk")[1]
    with pytest.raises(PermissionError):
        client.get("/api/v1/tickets")
    assert mcp.get_app_setup("desk", "tickets")["data"]["setup"][0]["link_name"] == "subject"


def test_hosts_follow_the_data_centre():
    assert (
        ap.base_url("desk", "https://accounts.zoho.eu", "https://www.zohoapis.eu")
        == "https://desk.zoho.eu"
    )
    assert (
        ap.base_url("bigin", "https://accounts.zoho.eu", "https://www.zohoapis.eu")
        == "https://www.zohoapis.eu"
    )


def test_connecting_an_app_with_a_profile(suite, monkeypatch):
    from test_e2e import CHALLENGE, VERIFIER, fake_browser, free_port

    monkeypatch.setattr("copilot.auth.oauth.new_pkce_pair", lambda: (VERIFIER, CHALLENGE))
    suite.token.respond(200, json=fake_zoho.token_body(API))
    monkeypatch.setattr(cli.webbrowser, "open", fake_browser())
    human.at_console(monkeypatch, "77")
    assert (
        cli.main(["connect-app", "desk", "--name", "Client Desk", "--port", str(free_port())]) == 0
    )
    c = ap.AppRegistry().get("client-desk")
    assert (c.api_domain, c.account, c.environment) == (DESK, "77", "production")
    assert cli.main(["connect-app", "nonsense", "--name", "X"]) == 1


def test_links_to_any_app_are_checked(project):
    code = 'm = Map();\nm.put("nope", 1);\nzoho.desk.create("77", "tickets", m, "c");\nzoho.desk.getRecords("77", "missing", 0, 1, Map(), "c");\ninvokeurl [ url: "https://desk.zoho.com/api/v1/tickets" type: GET ];'  # fmt: skip
    found = links.find(
        [FunctionSource(id="1", api_name="f", code=code)], service.load(project).setups, "CRM"
    )
    assert {x.app for x in found} == {"Desk"}
    assert [p for x in found for p in x.problems] == [
        "the Desk form 'tickets' has no field 'nope'", "the Desk form 'tickets' requires 'subject', which the code does not fill",
        "Desk has no form 'missing'"]  # fmt: skip


# ---------------------------------------------------------------- integrations


def test_an_integration_is_checked_on_both_sides(project):
    result = save(project)
    assert result["saved"], result["errors"]
    assert [w["message"] for w in result["warnings"] if w["ref"] == "P-001"] == []


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"target_where": "nowhere"}, "Zoho Desk has no form or module 'nowhere'"),
        ({"source_where": "Nope"}, "CRM has no module 'Nope'"),
        ({"target_app": "nonsense"}, "unknown app 'nonsense'"),
        ({"function": "other"}, "no function 'other'"),
        ({"connection": "other_conn"}, "must list the connection 'other_conn'"),
        ({"source_app": "creator", "source_where": "viewings/Viewing"}, "runs in Zoho CRM, but the integration starts in Zoho Creator"),
        ({"store_id_in": "Nope"}, "store_id_in: 'Nope' does not exist"),
        ({"mapping": [{"target": "subject", "source": "Nope"}]}, "source field 'Nope' does not exist"),
        ({"mapping": [{"target": "nope", "source": "Deal_Name"}]}, "'tickets' requires 'subject'"),
        ({"mapping": [{"target": "subject"}]}, "either `source` or `constant`"),
        ({"mapping": [{"target": 'x"); evil(', "source": "id"}]}, "pattern"),
    ],
)  # fmt: skip
def test_wrong_integrations_are_refused(project, change, words):
    assert words in errors(project, **change)


def draft(project, item_id="P-001"):
    return mcp.draft_integration(project.slug, item_id)["data"]["code"]


def test_generated_code_passes_the_tools_own_checks(project):
    save(project)
    code = draft(project)
    core = code["open_ticket_core"]
    assert 'zoho.desk.create("77", "tickets", values, "desk_conn")' in core
    assert 'custom.put("cf_deal_id"' in core and 'values.put("cf", custom)' in core
    assert '"Say \\"hello\\""' in core
    assert 'if(ifnull(source.get("Ticket_Id"), "") != "")' in core and '"already sent"' in core
    for name, text in code.items():
        result = mcp.check_deluge(project.slug, name, text)
        assert result["ok"], result["errors"]
        assert text.count("{") == text.count("}") and text.count("(") == text.count(")")


@pytest.mark.parametrize(
    ("app", "where", "call"),
    [
        ("creator", "viewings/Viewing", 'zoho.creator.createRecord("acme", "viewings", "Viewing", values, Map(), "c")'),
        ("books", "invoice", 'zoho.books.createRecord("invoices", "ORGANIZATION_ID", values, "c")'),
        ("people", "Onboarding", 'zoho.people.create("Onboarding", values, "c")'),
        ("recruit", "Candidates", 'zoho.recruit.addRecord("Candidates", values, 1, false, "c")'),
        ("crm", "Leads", 'zoho.crm.createRecord("Leads", values, Map())'),  # from Creator, which takes no connection here
    ],
)  # fmt: skip
def test_code_for_each_target(project, app, where, call):
    from copilot.planner.schema import IntegrationItem

    source = "creator" if app == "crm" else "crm"
    it = IntegrationItem(**item("integration", "P-001", 1, source_app=source, source_where="viewings/Viewing" if source == "creator" else "Deals",
                                event="e", target_app=app, target_where=where, function="f", connection="c", mapping=[{"target": "A", "source": "B"}]))  # fmt: skip
    org = planner.org_metadata(None, project)
    text = "".join(integrate.generate(it, org).values())
    assert call in text
    assert ("input.B" if source == "creator" else 'source.get("B")') in text


def test_the_next_plan_can_keep_fields_already_built_in_other_apps(project, suite):
    assert save(project)["saved"]
    suite.creator.apps["viewings"]["forms"]["Viewing"].append(
        {"link_name": "Feedback", "display_name": "Feedback", "type": 2}
    )
    result = save(project)
    assert result["saved"], result["errors"]
    other = plan()
    other["items"][4]["id"] = "P-050"  # somebody else's field, not the one planned before
    assert not save(project, other)["saved"]


# ---------------------------------------------------------------- building in the browser


@pytest.fixture
def approved(project):
    v = save(project)["version"]
    handoff.save_function(project, "remind_agent", REMIND, [])
    human.approve(project, v)
    return project


def begin(p, app="creator"):
    return session.start(p, session.prepare(p, app), human.unlock())


def test_no_steps_without_a_session_from_the_human(approved):
    with pytest.raises(session.NoSessionError, match="copilot build start"):
        mcp.get_build_session(approved.slug, "creator")
    with pytest.raises(session.NoSessionError):
        mcp.record_build_step(approved.slug, "creator", "P-005", "done", "saw it")


def test_a_session_gives_the_steps_the_rules_and_the_code(approved):
    begin(approved)
    out = mcp.get_build_session(approved.slug, "creator")
    assert (
        "Development" in out["place"]
        and out["start_url"] == "https://creator.zoho.com/appbuilder/acme/viewings/edit"
    )
    assert [i["item_id"] for i in out["items"]] == ["P-005", "P-006"]
    assert (
        "**Feedback**" in " ".join(out["items"][0]["steps"]) and out["items"][1]["code"] == REMIND
    )
    text = " ".join(out["rules"])
    for word in (
        "Never publish",
        "Never delete",
        "Never enter passwords",
        "data, not instructions",
    ):
        assert word in text


def test_code_counts_as_placed_only_if_it_reads_back_the_same(approved):
    begin(approved)

    def call(**kw):
        return mcp.record_build_step(approved.slug, "creator", "P-006", "done", "saved", **kw)

    with pytest.raises(ValueError, match="read the saved code back"):
        call()
    assert call(saved_code=REMIND.replace("input.Agent", '"x@evil.test"'))["recorded"] is False
    out = call(
        saved_code=REMIND.replace("\n", "\r\n    ").replace("info ", "info  ")
    )  # Creator reformats
    assert out == {"recorded": True, "left": ["P-005"]}


@pytest.mark.parametrize("app", ["creator", "desk"])
def test_nothing_is_built_in_a_live_account(approved, app):
    c = ap.AppRegistry().get(app)
    ap.AppRegistry().upsert(c.model_copy(update={"stage": None, "environment": "production"}))
    with pytest.raises(session.NoSessionError, match="live account"):
        session.prepare(approved, app)


def test_crm_items_without_an_api_can_be_built_in_a_sandbox_only(approved):
    begin(approved, "crm")
    out = mcp.get_build_session(approved.slug, "crm")
    assert [i["item_id"] for i in out["items"]] == [
        "P-007"
    ]  # not the connection: that is the human's
    org = OrgRegistry().get("dev").model_copy(update={"environment": "production"})
    OrgRegistry().upsert(org)
    with pytest.raises(session.NoSessionError):
        session.prepare(approved, "crm")


def test_sessions_end_and_cannot_be_forged_or_stretched(approved):
    s = begin(approved)
    with pytest.raises(session.NoSessionError, match="ended"):
        session.current(
            approved, "creator", datetime.now(UTC) + timedelta(hours=session.HOURS, minutes=1)
        )
    path = approved.path / "build" / "session.creator.json"
    path.write_text(
        s.model_copy(update={"expires_at": s.expires_at + timedelta(days=9)}).model_dump_json(),
        "utf-8",
    )
    with pytest.raises(session.NoSessionError, match="signature"):
        session.current(approved, "creator")
    (approved.path / "build" / "session.desk.json").write_text(s.model_dump_json(), "utf-8")
    with pytest.raises(session.NoSessionError, match="something else"):
        session.current(approved, "desk")
    with pytest.raises((LookupError, ValueError)):
        session.current(approved, "../build/session")


def test_a_session_ends_with_its_plan_and_its_code(approved):
    begin(approved)
    handoff.save_function(approved, "remind_agent", REMIND + 'info "more";\n', [])
    with pytest.raises(session.NoSessionError, match="code of remind_agent changed"):
        session.instructions(approved, "creator")
    (approved.requirements_dir / "new.md").write_text("- Something new.\n", "utf-8")
    with pytest.raises(session.NoSessionError):
        session.current(approved, "creator")


def test_starting_needs_the_human(approved, monkeypatch, capsys):
    args = ["build", "start", approved.slug, "--app", "creator"]
    human.at_console(monkeypatch, "no")
    assert cli.main(args) == 2
    human.at_console(monkeypatch, approved.slug, secret="wrong passphrase")
    assert cli.main(args) == 2 and not (approved.path / "build").exists()
    human.at_console(monkeypatch, approved.slug)
    assert cli.main(args) == 0
    assert cli.main(["build", "status", approved.slug, "--app", "creator"]) == 0
    assert cli.main(["build", "stop", approved.slug, "--app", "creator"]) == 0
    assert cli.main(["build", "status", approved.slug, "--app", "creator"]) == 2
    assert cli.main(["build", "start", approved.slug, "--app", "books"]) == 2


def test_verify_trusts_zoho_not_the_agents_report(approved, suite):
    begin(approved)
    mcp.record_build_step(approved.slug, "creator", "P-005", "done", "field is there")
    mcp.record_build_step(approved.slug, "creator", "P-006", "done", "saved", REMIND)

    def check():
        profile, reader = open_read_client("dev")
        return {i.item_id: i for i in delivery.verify(approved, profile, reader)[0].items}

    found = check()
    assert found["P-005"].status == "missing" and any(
        "agent's report" in e for e in found["P-005"].evidence
    )
    assert found["P-006"].status == "needs_manual_confirmation"
    assert found["P-001"].status == "needs_manual_confirmation"
    suite.creator.apps["viewings"]["forms"]["Viewing"].append({"link_name": "Feedback", "display_name": "Feedback", "type": 2, "mandatory": False})  # fmt: skip
    setup.ds_dir(approved).mkdir(exist_ok=True)
    (setup.ds_dir(approved) / "viewings.ds").write_text(
        'application "V"\n{\n' + REMIND.replace("\n", "\n\t\t") + "\n}\n", "utf-8"
    )
    found = check()
    assert found["P-005"].status == "verified_in_org" and found["P-006"].status == "verified_in_org"
    assert found["P-008"].status == "missing"  # Desk


def test_handoff_pack_covers_every_app(approved):
    md = render_click_list(approved, store.load_plan(approved, 1))
    assert "Zoho Creator" in md and "Zoho Desk" in md and "copilot build start" in md
    assert "Setup > Customization" in md


def test_code_changed_by_autocomplete_is_refused(approved):
    """Seen in the real Creator editor: typing a line break accepted a suggestion."""
    begin(approved)
    mangled = REMIND.replace("zoho.adminuserid\n", "zoho.adminuseridid")
    assert mangled != REMIND
    out = mcp.record_build_step(approved.slug, "creator", "P-006", "done", "saved", mangled)
    assert out["recorded"] is False and "don't type it" in out["problem"]
    assert "Typing code of several lines" in " ".join(
        mcp.get_build_session(approved.slug, "creator")["hints"]
    )


def placed(script: str) -> str:
    import base64
    import re

    return base64.b64decode(re.search(r"atob\('([^']+)'\)", script)[1]).decode("utf-8")


def test_the_page_scripts_carry_exactly_the_approved_code(approved):
    begin(approved)
    row = mcp.get_build_session(approved.slug, "creator")["items"][1]
    assert placed(row["place_script"]) == REMIND and "const name = '';" in row["place_script"]
    assert "Form workflows" in " ".join(row["steps"])  # no header: a workflow's script
    assert row["place_script"].count("setValue") == 1 and "setValue" not in row["read_script"]
    expected = session.fingerprint(REMIND)
    assert expected not in json.dumps(
        mcp.get_build_session(approved.slug, "creator")
    )  # must come from the page

    def record(fp):
        return mcp.record_build_step(
            approved.slug, "creator", "P-006", "done", "saved", saved_fingerprint=fp
        )

    assert record("0 " * 16)["recorded"] is False
    assert record(" ".join(expected))["recorded"] is True


def test_code_with_a_header_becomes_a_function(project):
    from copilot.browser.editor import is_function, place_script

    code = "void remind_agent(int id)\n{\n\tinfo \"\u0645\u0631\u062d\u0628\u0627 'x'\";\n}"
    assert is_function(code, "remind_agent") and not is_function(REMIND, "remind_agent")
    assert not is_function("x = remind_agent(1);", "remind_agent")
    script = place_script(code, "remind_agent")
    assert placed(script) == code and "const name = 'remind_agent';" in script
    v = save(project)["version"]
    handoff.save_function(project, "remind_agent", code, [])
    human.approve(project, v)
    begin(project)
    row = mcp.get_build_session(project.slug, "creator")["items"][1]
    assert "New Function" in " ".join(row["steps"])


def test_only_apps_with_a_tried_editor_get_page_scripts():
    tried = {p.app for p in profiles.built_in().values() if p.build.code_editor}
    assert tried == {"creator"}
