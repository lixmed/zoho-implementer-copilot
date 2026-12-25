"""Generated code against what Zoho's docs say about the app it runs in."""

import pytest
from mini_deluge import FakeFinance, Record, Text, deluge, run
from test_any_app import item

from copilot.apps import integrate
from copilot.planner.schema import IntegrationItem


class NoOrg:
    apps = ()
    available = False


def link(**change) -> IntegrationItem:
    base = {
        "source_app": "creator", "source_where": "desk/Request", "event": "e", "target_app": "people", "target_where": "Onboarding",
        "function": "send", "connection": "c", "mapping": [{"target": "Name", "source": "Full_Name"}],
    }  # fmt: skip
    return IntegrationItem(**item("integration", "P-001", 1, **base | change))


def code(**change) -> str:
    return "".join(integrate.generate(link(**change), NoOrg()).values())


# ---------------------------------------------------------------- connections in Creator


@pytest.mark.parametrize(
    ("app", "where", "call"),
    [
        ("people", "Onboarding", 'zoho.people.create("Onboarding", values)'),
        ("inventory", "contact", 'zoho.inventory.createRecord("Contacts", "ORGANIZATION_ID", values)'),
        ("crm", "Leads", 'zoho.crm.createRecord("Leads", values, Map())'),
        ("books", "contact", 'zoho.books.createRecord("contacts", "ORGANIZATION_ID", values, "c")'),
        ("desk", "tickets", 'zoho.desk.create("ORGANIZATION_ID", "tickets", values, "c")'),
    ],
)  # fmt: skip
def test_code_in_creator_passes_a_connection_only_where_the_docs_take_one(app, where, call):
    assert call in code(target_app=app, target_where=where)


def test_the_same_call_from_crm_has_its_connection():
    assert 'zoho.people.create("Onboarding", values, "c")' in code(source_app="crm", source_where="Deals")  # fmt: skip


def test_searches_and_updates_in_creator_leave_it_out_too():
    text = code(action="update_or_create", match_by="Name", store_id_in="People_Id")
    assert '"c"' not in text
    text = code(target_app="crm", target_where="Leads", action="update_or_create", match_by="Name", store_id_in="Lead_Id")  # fmt: skip
    assert '"c"' not in text


# ---------------------------------------------------------------- custom fields in Books


INVOICE = {
    "invoice_id": "11", "customer_name": "Acme", "total": 40,
    "custom_fields": [{"customfield_id": "9", "label": "Project Code", "value": "PX-1"}, {"customfield_id": "8", "label": "Empty", "value": ""}],
}  # fmt: skip


def from_books(record, **change):
    it = link(source_app="books", source_where="invoice", target_app="inventory", target_where="contact",
              mapping=[{"target": "contact_name", "source": "customer_name"}, {"target": "notes", "source": "cf_project_code"},
                       {"target": "website", "source": "cf_empty"}], **change)  # fmt: skip
    zoho = FakeFinance({})
    zoho.inventory = zoho
    status, _ = run(integrate.generate(it, NoOrg())["send"], zoho, invoice=deluge(record))
    return status, [dict(c[2]) for c in zoho.did("create")]


def test_books_lists_custom_fields_by_label_and_the_code_finds_them():
    assert from_books(INVOICE) == ("ok", [{"contact_name": "Acme", "notes": "PX-1"}])


@pytest.mark.parametrize("none", ["[]", [], None])
def test_a_record_without_custom_fields_is_sent_as_well(none):
    assert from_books(INVOICE | {"custom_fields": none}) == ("ok", [{"contact_name": "Acme"}])


def test_an_estimate_is_called_quote_in_books_functions():
    assert "quote" in code(source_app="books", source_where="estimate", target_app="desk", target_where="tickets",
                           mapping=[{"target": "subject", "source": "estimate_number"}]).splitlines()[2]  # fmt: skip


def test_creator_records_still_read_like_before():
    seen = []

    class People:
        people = None

        def create(self, form, values):
            seen.append((form, dict(values)))
            return deluge({"result": {"pkId": "5"}})

    zoho = People()
    zoho.people = zoho
    status, _ = run(integrate.generate(link(store_id_in="People_Id"), NoOrg())["send"], zoho,
                    input=(record := Record(Full_Name=Text("Mona"), People_Id=None)))  # fmt: skip
    assert (status, record.People_Id, seen) == ("ok", "5", [("Onboarding", {"Name": "Mona"})])
