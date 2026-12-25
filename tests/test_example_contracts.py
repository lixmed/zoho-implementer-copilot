"""A custom module in Books that changes the original modules: built through the API of the fake, a
person switches the rules on, and then contracts are signed and ended."""

import human
import pytest
from books_player import PlayedBooks
from test_books_build import books, saved  # noqa: F401 (fixtures)
from test_multi_app import suite  # noqa: F401

STAGE = ("cf_stage",)


@pytest.fixture
def office(books):  # noqa: F811
    saved(books.project)
    cs = human.apply(books.project)
    assert cs.status == "applied", [o.error for o in cs.operations if o.error]
    return PlayedBooks(books)


def switch_on(office):
    office.switch_on("Signed contracts", STAGE, ("cf_stage", "Signed"))
    office.switch_on("Stage of a contract", STAGE)
    office.switch_on("Ended contracts", STAGE, ("cf_stage", "Ended"))


def contract(office, **more):
    acme = office.add("contact", contact_name="Acme")
    service = office.add("item", name="Care plan")
    values = {"record_name": "C-1", "cf_customer": acme, "cf_service": service, "cf_fee": 250, "cf_starts_on": "2027-01-01"}  # fmt: skip
    return acme, office.add("cm_contract", **values | more)


def test_nothing_happens_until_a_person_switches_the_rules_on(office):
    _, c = contract(office, cf_stage="Signed")
    office.edit("cm_contract", c, cf_stage="Ended")
    assert office.ran == [] and "invoice" not in office.records


def test_a_contract_from_draft_to_the_end(office):
    switch_on(office)
    acme, c = contract(office)
    row = office.records["cm_contract"][c]
    assert row["cf_stage"] == "Draft" and "invoice" not in office.records
    assert office.records["contact"][acme]["cf_contract_stage"] == "Draft"

    office.edit("cm_contract", c, cf_stage="Signed")
    ((number, invoice),) = office.records["invoice"].items()
    assert invoice == {"status": "draft", "customer_id": acme, "date": "2027-01-01", "cf_contract_no": "C-1",
                       "line_items": [{"item_id": row["cf_service"], "description": "C-1", "rate": 250, "quantity": 1}]}  # fmt: skip
    assert (row["cf_invoice_id"], row["cf_invoice_result"]) == (number, "ok")
    assert office.records["contact"][acme]["cf_contract_stage"] == "Signed"

    office.edit("cm_contract", c, cf_stage="Ended")
    assert office.records["invoice"][number]["status"] == "void"
    assert office.records["contact"][acme]["cf_contract_stage"] == "Ended"
    assert (row["cf_end_result"], row["cf_customer_result"]) == ("done", "updated")
    assert row["record_name"] == "C-1" and row["cf_fee"] == 250  # nothing else was touched


def test_other_changes_start_nothing(office):
    switch_on(office)
    _, c = contract(office, cf_stage="Signed")
    before = len(office.ran)
    office.edit("cm_contract", c, cf_fee=300)
    assert len(office.ran) == before and len(office.records["invoice"]) == 1


def test_forgotten_conditions_do_no_harm(office):
    """The code checks the conditions itself, and it writes nothing back that is already there. So a
    rule that somebody switches on without them neither does the wrong thing nor runs in circles."""
    for rule in ("Signed contracts", "Stage of a contract", "Ended contracts"):
        office.switch_on(rule)
    _, c = contract(office)
    assert "invoice" not in office.records
    office.edit("cm_contract", c, cf_stage="Signed")
    office.edit("cm_contract", c, cf_fee=300)
    (invoice,) = office.records["invoice"].values()
    assert invoice["status"] == "draft"


def test_a_contract_without_an_invoice_can_end(office):
    switch_on(office)
    _, c = contract(office)
    office.edit("cm_contract", c, cf_stage="Ended")
    assert office.records["cm_contract"][c]["cf_end_result"] == "record is empty"
    assert "invoice" not in office.records
