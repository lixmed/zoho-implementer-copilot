"""`copilot plan export <project> steps` and `live`: what a person does by hand, in an order that works."""

import copy
import re
from typing import get_args

import docx
import pytest

from copilot import cli
from copilot.deluge import handoff
from copilot.demo.app_plans import CONTRACTS, CONTRACTS_BRIEF
from copilot.planner import service as planner
from copilot.planner import store
from copilot.planner.click_list import render_click_list
from copilot.planner.schema import PlanItem
from copilot.projects.workspace import create_project


def item(kind, id_, title, **rest):
    return {"kind": kind, "id": id_, "title": title, "rationale": "because", "sources": ["r:1"],
            "estimate_minutes": 5, **rest}  # fmt: skip


HOT = {"field": "Lead_Temperature", "comparator": "equal", "value": "Hot"}
ITEMS = [
    item("integration", "P-001", "Won deals become invoices", source_app="crm", source_where="Deals", event="the deal is won",
         target_app="books", target_where="invoice", function="push_invoice", connection="books_conn", store_id_in="Invoice_ID",
         mapping=[{"target": "customer_id", "source": "Books_ID"}, {"target": "notes", "constant": "from CRM"}],
         lines={"mapping": [{"target": "rate", "source": "Amount"}]}, depends_on=["P-010"]),
    item("workflow", "P-002", "Call hot leads", module="Leads", trigger="create_or_edit", criteria="it is hot", conditions=[HOT],
         actions=[{"type": "task", "details": "call", "task": {"subject": "Call the lead", "due_in_days": 1}},
                  {"type": "field_update", "details": "mark", "field_update": {"field": "Lead_Status", "value": "Contacted"}},
                  {"type": "function", "details": "runs post_lead", "function": "post_lead"}],
         acceptance_test="A hot lead gets a task"),
    item("function", "P-003", "Post the lead", name="post_lead", category="automation", purpose="post it",
         arguments={"lead_id": "Leads.id"}, connections=["books_conn"]),
    item("connection", "P-004", "Books connection", service="Zoho Books", connection_name="Books", link_name="books_conn",
         scopes=[{"scope": "ZohoBooks.invoices.CREATE", "reason": "create invoices"}]),
    item("field", "P-005", "Temperature", module="Leads", field_label="Lead Temperature", api_name="Lead_Temperature",
         data_type="picklist", picklist_values=["Hot", "Cold"],
         placement=[{"layout": "Standard", "section": "Lead Information", "required": True}]),
    item("picklist_change", "P-006", "Sources", module="Leads", field_api_name="Lead_Source", add_values=["Fair"],
         rename_values={"Web": "Website"}, retire_values=["Fax"]),
    item("layout", "P-007", "Layout for brokers", module="Leads", layout="Brokers", create_new=True, changes=["hide Fax"]),
    item("module", "P-008", "Viewings", singular_label="Viewing", plural_label="Viewings", api_name="Viewings"),
    item("validation_rule", "P-009", "Commission >= 0", module="Deals", steps_hint="Commission may not be negative"),
    item("function", "P-010", "Create the invoice", name="push_invoice", category="button", purpose="x", connections=["books_conn"]),
    item("custom_button", "P-011", "Invoice button", module="Deals", steps_hint="Button 'Invoice' runs push_invoice"),
    item("blueprint", "P-012", "Sales process", module="Deals", steps_hint="Offer needs an amount"),
    item("related_list", "P-013", "Open invoices", module="Accounts", steps_hint="Shows open invoices"),
    item("other_ui", "P-014", "Tab order", steps_hint="Setup > Tabs: Leads first"),
    item("app_field", "P-015", "Deal on invoices", app="books", where="invoice", label="Deal", data_type="string"),
    item("app_field", "P-016", "Feedback", app="creator", where="shop/Order", label="Feedback", data_type="Multi Line"),
    item("app_function", "P-017", "Remind", app="people", where="Leave", name="remind", purpose="x", runs_when="leave is added"),
    item("field", "P-018", "Colour", module="Leads", field_label="Colour", api_name="Colour", data_type="text", sources=["r:2"]),
    item("workflow", "P-019", "Mail the owner", module="Deals", trigger="field_update", criteria="the stage is Closed Won",
         actions=[{"type": "email_notification", "details": "mail the owner of the deal"}]),
    item("app_module", "P-020", "Contracts", app="books", where="cm_contract", label="Contract", plural="Contracts", record_name="Contract No.",
         fields=[{"label": "Customer", "data_type": "lookup", "lookup_to": "contact", "related_list": "Contracts"}, {"label": "Fee", "data_type": "amount", "required": True}]),
    item("app_function", "P-021", "Bill the contract", app="books", where="cm_contract", name="bill_contract", purpose="x", runs_when="it is signed"),
    item("app_workflow", "P-022", "Signed contracts", app="books", where="cm_contract", trigger="edit", on_fields=["cf_fee"],
         conditions=[{"field": "cf_fee", "comparator": "greater_than", "value": "0"}], runs="bill_contract"),
    item("app_module", "P-023", "Requests", app="creator", where="leave-desk/Request", label="Request", app_label="Leave Desk", time_zone="Africa/Cairo",
         fields=[{"label": "Mail", "data_type": "email"}, {"label": "Outcome", "data_type": "single line"}, {"label": "Name", "data_type": "single line"}]),
    item("app_function", "P-024", "Check in", app="creator", where="leave-desk", name="check_in", purpose="x", runs_when="saved", connections=["people_conn"]),
    item("app_workflow", "P-025", "On saving", app="creator", where="leave-desk/Request", trigger="create", runs="check_in"),
    item("command", "P-026", "Reception checks in", source_app="creator", source_where="leave-desk/Request", event="a request is saved", target_app="people",
         operation="check_in", function="check_in", connection="people_conn", result_in="Outcome",
         mapping=[{"target": "email", "source": "Mail"}, {"target": "time", "constant": "now"}]),
    item("pull", "P-027", "The name fills in", mode="fill", source_app="people", source_where="employee", target_app="creator",
         target_where="leave-desk/Request", event="the mail is typed", function="fill_name", connection="people_conn", match_by="Mail",
         mapping=[{"target": "Mail", "source": "EmailID"}, {"target": "Name", "source": "FirstName"}]),
    item("app_function", "P-028", "Fill the name", app="creator", where="leave-desk", name="fill_name", purpose="x", runs_when="the mail is typed", connections=["people_conn"]),
    item("app_workflow", "P-029", "Mail typed", app="creator", where="leave-desk/Request", trigger="field_input", on_fields=["Mail"], runs="fill_name"),
    item("connection", "P-030", "People", service="Zoho People", connection_name="People", link_name="people_conn",
         scopes=[{"scope": "ZOHOPEOPLE.attendance.ALL", "reason": "check in"}, {"scope": "ZOHOPEOPLE.forms.READ", "reason": "read names"}]),
    item("app_module", "P-031", "Visitors", app="people", where="Visitor", label="Visitor", fields=[{"label": "Badge", "data_type": "Text"}]),
    item("app_workflow", "P-032", "Leave added", app="people", where="Leave", trigger="create", runs="remind"),
]  # fmt: skip
PLAN = {
    "summary": "s",
    "items": ITEMS,
    "questions": [{"id": "Q-001", "question": "Which colour?", "why_it_matters": "w", "blocks": ["P-018"], "sources": ["r:2"]}],
}  # fmt: skip


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "projects"))
    p = create_project("Acme", "Clicks")
    (p.requirements_dir / "r.md").write_text("- All of it.\n- A colour, maybe.\n", "utf-8")
    save(p, PLAN)
    return p


def save(p, draft):
    out = planner.save(p, draft, lambda: None)
    assert not out.get("errors"), out


def shown(p, live=False) -> str:
    return render_click_list(p, store.load_plan(p), live)


def parts(md: str) -> dict[str, str]:
    """Item id -> its part of the list, in the order of the list."""
    out = {}
    for s in re.split(r"^## ", md, flags=re.M)[1:]:
        if m := re.match(r"\d+\. .*\((P-[\d, P-]+)\)\n", s):
            out |= dict.fromkeys(m[1].split(", "), s)
    return out


def test_steps_are_what_no_api_can_do(project):
    md = shown(project)
    assert set(parts(md)) == {"P-001", "P-004", "P-007", "P-009", "P-011", "P-012", "P-013", "P-014", "P-016", "P-017", "P-019", "P-020",
                              *(f"P-0{n}" for n in range(22, 33))}  # fmt: skip
    waiting = md.split("## Not yet")[1]
    assert "Colour (P-018)" in waiting and "Which colour?" in waiting
    assert f"copilot verify {project.slug}" in md and "--confirm" in md


def test_live_is_everything(project):
    md = shown(project, live=True)
    assert set(parts(md)) == {i["id"] for i in ITEMS} - {"P-018"}
    assert f"copilot verify {project.slug} --live" in md
    kinds = {get_args(t.model_fields["kind"].annotation) for t in get_args(get_args(PlanItem)[0])}
    assert {k for ks in kinds for k in ks} == {i["kind"] for i in ITEMS}, "a kind nobody tests here"


def test_every_item_says_where_to_click(project):
    for id_, text in parts(shown(project, live=True)).items():
        if id_ not in (
            "P-001",
            "P-026",
            "P-027",
            "P-031",
            "P-032",
        ):  # only tried, or not known for that app
            assert re.search(r"(Setup|Settings|Microservices) > |in the Creator builder", text), id_
        assert "\n1. " in text and "- [ ] Done" in text and "because" in text, id_


def test_the_order_works(project):
    order = list(parts(shown(project, live=True)))
    before = [("P-004", "P-003"), ("P-003", "P-002"), ("P-005", "P-002"), ("P-010", "P-011"), ("P-010", "P-001"),
              ("P-008", "P-007"), ("P-015", "P-001")]  # fmt: skip
    assert all(order.index(a) < order.index(b) for a, b in before), order


def test_the_plan_can_ask_for_another_order(project):
    d = copy.deepcopy(PLAN)
    next(i for i in d["items"] if i["id"] == "P-005")["depends_on"] = [
        "P-007"
    ]  # a field after a layout
    next(i for i in d["items"] if i["id"] == "P-007")["depends_on"] = ["P-008"]
    save(project, d)
    order = list(parts(shown(project, live=True)))
    assert order.index("P-008") < order.index("P-007") < order.index("P-005") < order.index("P-002")
    next(i for i in d["items"] if i["id"] == "P-007")["depends_on"] = [
        "P-005"
    ]  # each waits for the other
    save(project, d)
    assert {"P-005", "P-007"} <= set(parts(shown(project, live=True)))


def test_fields_and_values(project):
    p = parts(shown(project, live=True))
    field = p["P-005"]
    assert "Setup > Customization > Modules and Fields > Leads > Standard" in field
    for text in ("Pick List", "| Lead Temperature |", "Standard: Lead Information, required", "Hot, Cold", "Mark as required", "`Lead_Temperature`"):  # fmt: skip
        assert text in field, text
    values = p["P-006"]
    assert "Add: Fair" in values and "Web to Website" in values and "Fax" in values
    assert "Replace Values" in values
    assert "**Viewing**" in p["P-008"] and "**Viewings**" in p["P-008"]


def test_rules_functions_and_connections(project):
    handoff.save_function(project, "post_lead", "void automation.post_lead(String lead_id)\n{\n}\n", [])  # fmt: skip
    handoff.save_function(project, "post_lead_core", "string standalone.post_lead_core(String record_id)\n{\n\treturn \"\";\n}\n", [])  # fmt: skip
    p = parts(shown(project, live=True))
    rule = p["P-002"]
    assert "**Create or Edit**" in rule and "Lead Temperature equal Hot" in rule
    assert "Call the lead" in rule and "`Lead_Status` = Contacted" in rule and "`post_lead`" in rule
    assert "off until" in rule  # it runs a function
    mail = parts(shown(project))["P-019"]
    assert "the stage is Closed Won" in mail and "email notification: mail the owner" in mail
    code = p["P-003"]
    assert code.index("post_lead_core.dg") < code.index("post_lead.dg") and "lead_id" in code
    assert "not saved yet" in p["P-010"]
    link = p["P-004"]
    assert "`books_conn`" in link and "`ZohoBooks.invoices.CREATE`: create invoices" in link


def test_what_zoho_says_about_validation_rules(project):
    rule = parts(shown(project))["P-009"]
    assert "Deals > Validation Rules" in rule and "Commission may not be negative" in rule
    assert "custom field" in rule and "import" in rule


def test_an_integration_ends_with_a_try(project):
    text = parts(shown(project))["P-001"]
    assert "the deal is won" in text and "`push_invoice`" in text and "`books_conn`" in text
    assert "Books_ID | customer_id" in text and '"from CRM" | notes' in text and "Amount | rate, each line" in text  # fmt: skip


def test_a_new_creator_app_is_one_import(project):
    code = "void check_in(int record_id)\n{\n\tinfo record_id;\n}\n"
    handoff.save_function(project, "check_in", code, [])
    p = parts(shown(project))
    text = p["P-023"]
    assert (
        p["P-024"] == p["P-025"] == text != p["P-029"]
    )  # its code is saved, that of fill_name isn't
    assert "Import the Creator app 'Leave Desk'" in text and "Import from file: Import" in text
    assert "leave-desk.ds" in text and "has to be `leave-desk`" in text and "`people_conn`" in text
    assert "| Mail | `Mail` | email | no |" in text and "lists: All Requests" in text
    assert "| P-025 | On saving | a record is created | `check_in` |" in text
    assert "not documented" in text and "by hand" in text  # nobody has tried it for real
    assert "copilot build start" not in text
    order = list(p)
    assert order.index("P-030") < order.index("P-023") < order.index("P-029") < order.index("P-027")


def test_what_starts_a_function_by_hand(project):
    handoff.save_function(project, "fill_name", 'match = input.Mail;\ninfo match;\ninfo "a";\ninfo "b";\ninfo "c";\n', [])  # fmt: skip
    text = parts(shown(project))["P-023"]
    assert "| P-029 | Mail typed | somebody fills in the form, field Mail | `fill_name` |" in text
    p = parts(shown(project, live=True))
    rule = p["P-022"]
    assert "Settings > Workflow Rules" in rule and "Fields it watches: Fee" in rule and "Fee is more than 0" in rule and "**Contracts** (`cm_contract`)" in rule  # fmt: skip
    assert "Functions > `bill_contract`" in rule
    other = p["P-032"]
    assert "a record of 'Leave' is created" in other and "`remind`" in other and "not known to this tool" in other  # fmt: skip


def test_a_module_of_books(project):
    text = parts(shown(project, live=True))["P-020"]
    assert "Settings > Overview (under Custom Modules) > Create Module" in text
    assert "**Contract**" in text and "**Contracts**" in text and "**Contract No.**" in text and "`cm_contract`" in text  # fmt: skip
    assert "| Customer | `cf_customer` | lookup | no | points to contact; the other record lists them as 'Contracts' |" in text  # fmt: skip
    assert text.index("| Fee |") < text.index("Settings > Roles")


def test_rules_that_apply_makes_are_switched_on_by_a_person(project):
    p = parts(shown(project))
    text = p["P-022"]
    assert (
        "Complete the rules in Zoho Books and switch them on" in text
        and "Settings > Workflow Rules" in text
    )
    assert "**Signed contracts**, on **Contracts** (`cm_contract`): Fields it watches: Fee. Criteria: Fee is more than 0. Save, then Mark as Active." in text  # fmt: skip
    # the code is not one that this tool generated, so nobody knows whether it checks the criteria
    assert "Do this after `copilot apply`" in text and "The code checks" not in text


def test_a_rule_is_made_once_and_switched_on_before_somebody_tries_it(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "p"))
    p = create_project("Acme", "Contracts")
    (p.requirements_dir / "brief.md").write_text(CONTRACTS_BRIEF, "utf-8")
    assert planner.save(p, CONTRACTS, lambda: None)["saved"]
    here = parts(shown(p))
    rules, tried = here["P-007"], here["P-005"]
    assert rules == here["P-010"] == here["P-013"] and list(here).index("P-013") < list(here).index("P-005")  # fmt: skip
    assert "The code checks the criteria too" in rules
    assert "**Signed contracts** starts `sign_contract` when a contract is signed" in tried
    assert "| Contract No. | Contract No |" in tried and "| Service | item_id, each line |" in tried
    assert "Nothing more may change" in here["P-008"]
    live = parts(shown(p, live=True))
    assert "What starts it is a part of its own: **Signed contracts** (P-007)" in live["P-006"] and "New Workflow Rule" not in live["P-006"]  # fmt: skip
    assert "Switch on the rule **Signed contracts** now" in live["P-005"]
    assert "one by one" not in shown(p, live=True)  # they are switched on where they are tried


def test_commands_and_reads_end_with_a_try(project):
    p = parts(shown(project))
    text = p["P-026"]
    assert "**On saving** starts `check_in` when a request is saved" in text and '| time | "now" |' in text and "**Outcome**" in text  # fmt: skip
    assert "second time" not in text  # it runs when a record is made, so there is no second time
    fill = p["P-027"]
    assert "type a value of an existing record into **Mail**" in fill and "| EmailID | Mail, which tells the records apart |" in fill  # fmt: skip


def test_the_app_file_is_written_with_the_list(project, capsys):
    handoff.save_function(project, "check_in", "void check_in(int record_id)\n{\n\tinfo record_id;\n}\n", [])  # fmt: skip
    assert cli.main(["plan", "export", project.slug, "steps"]) == 0
    file = project.path / "handoff" / "creator" / "leave-desk.ds"
    assert str(file) in capsys.readouterr().out.replace("\n", "") and "thisapp.check_in(input.ID);" in file.read_text("utf-8")  # fmt: skip


def test_creator_goes_live_by_publishing(project):
    text = parts(shown(project, live=True))["P-016"]
    assert "Publish" in text and "Development" in text
    assert "copilot build start" in parts(shown(project))["P-016"]


def test_the_command_writes_word_files(project, capsys):
    assert cli.main(["plan", "export", project.slug, "steps", "live", "--lang", "ar"]) == 0
    assert "English" in capsys.readouterr().out  # like Zoho's menus
    d = docx.Document(project.exports_dir / "live-v1.docx")
    assert any(p.text.startswith("☐ Done") for p in d.paragraphs)
    fields = next(t for t in d.tables if t.rows[0].cells[-1].text == "API name")
    assert (
        fields.columns[0].width.cm > 1.3 and fields.columns[-1].width.cm > 3.4
    )  # no word is broken
    assert (project.exports_dir / "steps-v1.md").exists()


def test_nothing_to_do_by_hand(project):
    save(project, PLAN | {"items": [i for i in ITEMS if i["id"] in ("P-005", "P-018")]})
    assert "Nothing in this plan has to be done by hand." in shown(project)
