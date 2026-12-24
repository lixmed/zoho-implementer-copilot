"""Building across Zoho apps: People (read), Books (build, test orgs only), Creator and People
(handoff pack), all in one approved plan."""

import json

import fake_zoho
import human
import pytest
import respx

from copilot import cli
from copilot.apps import connection as ap
from copilot.apps import links, service, setup
from copilot.apps.handoff import render_app_handoff
from copilot.apps.write import BooksWriter, save_write_token
from copilot.audit.log import AuditLog
from copilot.auth import keys, secrets
from copilot.changes import apply as ap_apply
from copilot.deluge import handoff, push
from copilot.deluge.checks import check_function
from copilot.demo.fakeapps import FakeSuite
from copilot.demo.fakezoho import FakeOrg
from copilot.impact.schema import FunctionSource
from copilot.mcp_server import server as mcp
from copilot.orgs.session import open_read_client
from copilot.planner import service as planner
from copilot.planner import store
from copilot.projects.workspace import create_project, open_project
from copilot.verify import service as delivery
from copilot.zoho.write import BUILDER_WRITE_SCOPES, WriteRefusedError

API = fake_zoho.DEV_API
REQS = """- Each invoice must show the deal it came from.
- Check the deal before an invoice goes out.
- Viewings need a feedback field.
- New hires need a start date on onboarding.
- Remind the agent after a viewing.
"""
BOOKS_CODE = 'deal = zoho.crm.getRecordById("Deals", invoice.get("cf_deal").toLong(), "crm_conn");\ninfo deal;\n'


def item(kind, id_, unit, **rest):
    return {"kind": kind, "id": id_, "title": rest.pop("title", id_), "rationale": "r", "sources": [f"reqs:{unit}"],
            "estimate_minutes": 10, **rest}  # fmt: skip


PLAN = {"summary": "s", "items": [
    item("app_field", "P-001", 1, app="books", where="invoice", label="Source Deal", data_type="string"),
    item("app_function", "P-002", 2, app="books", name="verify_deal", where="invoice", purpose="check the deal",
         runs_when="workflow on new invoice", connections=["crm_conn"]),
    item("app_field", "P-003", 3, app="creator", where="viewings/Viewing", label="Feedback", data_type="multi line"),
    item("app_field", "P-004", 4, app="people", where="Onboarding", label="Start Date", data_type="Date", required=True),
    item("app_function", "P-005", 5, app="creator", name="remind_agent", where="viewings", purpose="remind",
         runs_when="on add of a Viewing"),
]}  # fmt: skip


def connect_app(slug, app, account, environment="production", writable=False):
    secrets.save_app_token(slug, "rt")
    c = ap.AppConnection(slug=slug, app=app, name=slug, dc="us", accounts_server=fake_zoho.ACCOUNTS,
                         api_domain="https://people.zoho.com" if app == "people" else API,
                         scopes=list(ap.SCOPES[app]), account=account, environment=environment,
                         write_scopes=list(ap.WRITE_SCOPES["books"]) if writable else [])  # fmt: skip
    if writable:
        save_write_token(c, "write-rt", human.unlock())
    ap.AppRegistry().upsert(c)
    return c


@pytest.fixture
def suite(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "p"))
    mcp._app_setups.clear()
    secrets.save_client(secrets.ClientCredentials("cid", {"us": "sec"}))
    human.connect_org("dev", API, fake_zoho.ACCOUNTS, BUILDER_WRITE_SCOPES)
    s = FakeSuite(FakeOrg(API))
    with respx.mock(assert_all_called=False) as router:
        s.token = router.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/token")
        s.token.respond(200, json=fake_zoho.token_body(API, refresh=False))
        s.revoke = router.post(f"{fake_zoho.ACCOUNTS}/oauth/v2/revoke/token")
        s.revoke.respond(200)
        router.route(host__regex=r"^(developer\.zohoapis\.com|people\.zoho\.com)$").mock(
            side_effect=s.handle
        )
        yield s


@pytest.fixture
def project(suite):
    connect_app("books", "books", "600001", "test", writable=True)
    connect_app("creator", "creator", "acme")
    connect_app("people", "people", "people")
    p = create_project("Acme", "Multi", org="dev")
    (p.requirements_dir / "reqs.md").write_text(REQS, "utf-8")
    assert (
        cli.main(
            ["project", "link", p.slug, "--app", "books", "--app", "creator", "--app", "people"]
        )
        == 0
    )
    return open_project(p.slug)


def save(p, plan=PLAN):
    _, reader = open_read_client("dev")
    return planner.save(p, plan, lambda: reader)


def approved(p):
    result = save(p)
    assert result["saved"], result["errors"]
    handoff.save_function(p, "verify_deal", BOOKS_CODE, [])
    human.approve(p, result["version"])
    return result


# ---------------------------------------------------------------- People


def test_people_forms_are_read_without_employee_names(project):
    people = setup.load(*ap.open_app("people"))
    fields = people.forms["employee"]["fields"]
    assert [f["link_name"] for f in fields] == ["FirstName", "EmailID", "Reporting_To", "Employer"]
    assert (
        fields[2]["lookup"] == "P_Employee.EmployeeID" and fields[3]["section"] == "WorkExperience"
    )
    assert "Omar" not in str(people.forms) and "759415000000240001" not in str(people.forms)


def test_people_links_are_checked(project):
    code = 'm = Map();\nm.put("Deal_Name", "x");\nm.put("Nope", 1);\nzoho.people.create("Onboarding", m);\nzoho.people.getRecords("Missing");'
    found = links.find(
        [FunctionSource(id="1", api_name="f", code=code)], service.load(project).setups, "CRM"
    )
    assert [p for x in found for p in x.problems] == [
        "the People form 'Onboarding' has no field 'Nope'",
        "People has no form 'Missing'",
    ]


def test_people_has_its_own_host_and_answer_format():
    assert ap.people_host("https://accounts.zoho.eu") == "https://people.zoho.eu"
    client = ap.AppClient("people", "https://people.zoho.com", None, None)
    with pytest.raises(PermissionError):
        client.get("/people/api/forms/employee/records")


def test_people_errors_are_reported(project, suite):
    suite.people.broken["components"] = 200
    people = setup.load(*ap.open_app("people"))
    assert people.sources[0].status == "partial" and "7011" in people.sources[0].detail


# ---------------------------------------------------------------- planning across apps


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"where": "nowhere"}, "Books has no entity 'nowhere'"),
        ({"label": "deal ", "where": "invoice"}, None),
        ({"data_type": "text"}, "Books has no field type 'text'"),
    ],
)  # fmt: skip
def test_books_items_are_checked(project, suite, change, words):
    suite.books.fields["invoice"].append(
        {"field_id": "f9", "label": "Deal", "api_name": "cf_deal", "data_type": "string"}
    )
    plan = json.loads(json.dumps(PLAN))
    plan["items"][0] |= change
    errors = " ".join(e["message"] for e in save(project, plan)["errors"])
    assert (words or "already has a field") in errors


@pytest.mark.parametrize(
    ("index", "change", "words"),
    [
        (2, {"where": "viewings/Nope"}, "the Creator app 'viewings' has no form 'Nope'"),
        (2, {"where": "nope/Viewing"}, "the connected Creator workspace has no app 'nope'"),
        (2, {"label": "Property"}, "already has a field 'Property'"),
        (3, {"where": "Nope"}, "People has no form 'Nope'"),
        (3, {"label": "deal"}, "already has a field 'deal'"),
    ],
)  # fmt: skip
def test_creator_and_people_items_are_checked(project, index, change, words):
    plan = json.loads(json.dumps(PLAN))
    plan["items"][index] |= change
    assert words in " ".join(e["message"] for e in save(project, plan)["errors"])


def test_without_the_app_connected_it_is_a_warning(suite):
    p = create_project("Acme", "Bare", org="dev")
    (p.requirements_dir / "reqs.md").write_text(REQS, "utf-8")
    result = save(p)
    assert result["saved"] and any(
        "no Zoho Creator connected" in w["message"] for w in result["warnings"]
    )


def test_delivery_follows_the_api(project):
    plan = store.load_plan(project, save(project)["version"])
    assert plan.delivery == {
        "P-001": "api",
        "P-002": "api",
        "P-003": "handoff",
        "P-004": "handoff",
        "P-005": "handoff",
    }
    md = (project.plans_dir / f"plan.v{plan.version}.md").read_text("utf-8")
    assert "Zoho Creator `viewings/Viewing`: Feedback" in md


# ---------------------------------------------------------------- building


def test_apply_builds_in_books_and_leaves_the_rest_to_the_handoff(project, suite):
    approved(project)
    cs = ap_apply.preview(project)
    assert [o.kind for o in cs.operations] == ["books_field", "books_function"]
    assert {h.item_id for h in cs.handoff} == {"P-003", "P-004", "P-005"}
    cs = human.apply(project)
    assert cs.status == "applied" and suite.books.writes == [
        "POST settings/fields",
        "POST integrations/customfunctions",
    ]
    made = next(f for f in suite.books.functions.values() if f["function_name"] == "verify_deal")
    assert made["executed"] is False and made["script"].startswith("deal = zoho.crm")
    assert [e["org"] for e in AuditLog().entries()[:2]] == ["books:books", "books:books"]
    assert ap_apply.preview(project).operations == []  # already there now


def test_verify_checks_fields_in_every_app(project, suite):
    approved(project)
    human.apply(project)
    _, reader = open_read_client("dev")
    report, _ = delivery.verify(project, open_read_client("dev")[0], reader)
    status = {i.item_id: i.status for i in report.items}
    assert status == {"P-001": "verified_in_org", "P-002": "verified_in_org", "P-003": "missing",
                      "P-004": "missing", "P-005": "needs_manual_confirmation"}  # fmt: skip
    suite.creator.apps["viewings"]["forms"]["Viewing"].append(
        {"link_name": "Feedback", "display_name": "Feedback", "type": 2}
    )
    suite.people.forms["Onboarding"]["fields"].append({"comptype": "Date", "ismandatory": False, "displayname": "Start Date", "labelname": "Start_Date"})  # fmt: skip
    mcp._app_setups.clear()
    report, _ = delivery.verify(project, open_read_client("dev")[0], reader)
    found = {i.item_id: i for i in report.items}
    assert found["P-003"].status == "verified_in_org"
    assert found["P-004"].status == "different" and "mandatory" in found["P-004"].differences[0]


def test_rollback_switches_books_fields_off_or_deletes_them(project, suite):
    approved(project)
    human.apply(project)
    ap_apply.rollback(project, lambda _: True, human.unlock)
    assert suite.books.writes[-1] == "PUT settings/fields/cf_source_deal/status"
    assert (
        next(f for f in suite.books.fields["invoice"] if f["label"] == "Source Deal")["is_active"]
        is False
    )
    assert any(f["function_name"] == "verify_deal" for f in suite.books.functions.values())


def test_hard_rollback_deletes_in_books(project, suite):
    approved(project)
    human.apply(project)
    ap_apply.rollback(project, lambda _: True, human.unlock, hard=True)
    assert suite.books.writes[-2:] == [
        "DELETE integrations/customfunctions/5001",
        "DELETE settings/fields/5000",
    ]


@pytest.mark.parametrize("why", ["production", "no write token"])
def test_books_is_only_written_when_it_is_a_test_org_with_write_access(
    project, suite, why, monkeypatch
):
    approved(project)
    c = ap.AppRegistry().get("books")
    if why == "production":
        ap.AppRegistry().upsert(c.model_copy(update={"environment": "production"}))
    else:
        secrets.delete_app_token("books")
        secrets.save_app_token("books", "rt")
    monkeypatch.setattr(keys, "unlock", lambda _: pytest.fail("must refuse before the passphrase"))
    with pytest.raises(ap_apply.ApplyRefusedError):
        ap_apply.apply(project, lambda _: True, lambda _: False, human.unlock)
    assert suite.books.writes == []


def test_writer_refuses_everything_but_its_list(project):
    c = ap.AppRegistry().get("books")
    w = BooksWriter(c, None, None, AuditLog())
    for method, path in (
        ("POST", "/books/v3/invoices"),
        ("DELETE", "/books/v3/contacts/1"),
        ("PUT", "/books/v3/settings/fields/1"),
    ):
        with pytest.raises(WriteRefusedError):
            w._call(method, path, "x", "x")
    with pytest.raises(WriteRefusedError):
        BooksWriter(c.model_copy(update={"environment": "production"}), None, None, AuditLog())
    with pytest.raises(WriteRefusedError):
        BooksWriter(ap.AppRegistry().get("creator"), None, None, AuditLog())


def test_app_functions_are_not_pushed_to_crm(project):
    approved(project)
    with pytest.raises(push.PushRefusedError, match="copilot apply"):
        push.push_function(project, "verify_deal", lambda _: True, human.unlock)


def test_app_function_checks(project):
    fn = next(
        i for i in store.load_plan(project, save(project)["version"]).items if i.id == "P-002"
    )
    assert check_function(BOOKS_CODE, fn, None) == []
    bad = 'r = invokeurl [ url: "https://x.test" type: GET headers: {"Authorization": "Bearer abcdefghijklmnop"} ];'
    assert {i.message for i in check_function(bad, fn, None) if i.level == "error"} >= {
        "invokeurl without a connection"
    }


def test_handoff_pack_for_creator_and_people(project, capsys):
    approved(project)
    plan = store.load_plan(project, store.approved_version(project))
    md = render_app_handoff(project, plan)
    assert (
        "## Zoho Creator" in md
        and "## Zoho People" in md
        and "Give it exactly this label: **Start Date**" in md
    )
    assert "Mandatory: yes" in md and "remind_agent" in md and "not saved yet" in md
    assert cli.main(["plan", "export", project.slug, "apps"]) == 0


def test_mcp_brief_and_setup_for_other_apps(project):
    approved(project)
    brief = mcp.get_function_brief(project.slug, "verify_deal")["data"]
    assert brief["app"] == "books" and "cf_deal_id" in brief["names_in_the_app"]["custom_fields"]
    assert mcp.get_app_setup("people", "Onboarding")["data"]["setup"][0]["link_name"] == "Deal_Name"
    out = mcp.save_deluge(project.slug, "remind_agent", 'info "reminder";', [])
    assert out["saved"] and "remind_agent.dg" in out["saved"]


# ---------------------------------------------------------------- connecting with write access


@pytest.fixture
def consent(suite, monkeypatch):
    from test_e2e import CHALLENGE, VERIFIER, fake_browser, free_port

    monkeypatch.setattr("copilot.auth.oauth.new_pkce_pair", lambda: (VERIFIER, CHALLENGE))
    human.unlock()
    human.at_console(monkeypatch, "600001")

    def run(*flags, tokens=1):
        bodies = [fake_zoho.token_body(API) | {"refresh_token": f"rt{n}"} for n in range(tokens)]
        suite.token.side_effect = [respx.MockResponse(200, json=b) for b in bodies]
        monkeypatch.setattr(cli.webbrowser, "open", fake_browser())
        return cli.main(
            ["connect-app", "books", "--name", "Test Books", "--port", str(free_port()), *flags]
        )

    return run


def test_books_write_access_needs_a_test_org(consent, capsys):
    assert consent("--allow-writes") == 2
    assert "only with --test" in capsys.readouterr().err
    assert consent("--test", "--allow-writes", tokens=2) == 0
    c = ap.AppRegistry().get("test-books")
    assert c.environment == "test" and set(c.write_scopes) == set(ap.WRITE_SCOPES["books"])
    assert secrets.load_app_token("test-books") == "rt0"
    assert "rt1" not in str(secrets.load_sealed_app_write_token("test-books"))


def test_creator_and_people_cannot_get_write_access(consent, capsys):
    assert cli.main(["connect-app", "creator", "--name", "C", "--test", "--allow-writes"]) == 2
    assert cli.main(["connect-app", "people", "--name", "P", "--allow-writes"]) == 2
