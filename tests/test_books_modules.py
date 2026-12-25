"""A custom module in Books: its records are read, written and found by generated code, and they
change the original modules (invoices, customers). Books is played in memory, with the shapes of its
API docs."""

import json
import re
from types import SimpleNamespace

import pytest
from app_world import connection, custom, function, item, rule, world
from mini_deluge import FakeModules, Map, Text, deluge, run

from copilot.apps import commands, integrate

CONTRACT = custom(("Customer", "lookup", {"related_entity": "contact"}), ("Invoice", "lookup", {"related_entity": "invoice"}),
                  ("Stage", "dropdown", {"options": ["Draft", "Signed", "Ended"]}), ("Monthly Fee", "amount"), ("Starts On", "date"),
                  ("Result", "string"), ("Invoice Id", "string"), ("Deal", "string"))  # fmt: skip
INVOICE = custom(("Contract Stage", "string"), ("Contract", "string"), ("Checked", "string"))
CUSTOMER = custom(("Contract Status", "string"))
LINKS = ["books_conn"]


def setups(**crm):
    return world(books={"cm_contract": CONTRACT, "invoice": INVOICE, "contact": CUSTOMER}, modules=["cm_contract"], **crm)  # fmt: skip


class Books:
    """The REST API and the tasks, on the same records."""

    def __init__(self, contracts=(), invoices=(), contacts=()):
        self.contracts = {str(r["module_record_id"]): dict(r) for r in contracts}
        self.invoices = {str(r["invoice_id"]): {"custom_fields": {}} | dict(r) for r in invoices}
        self.contacts = {str(r["contact_id"]): dict(r) for r in contacts}
        self.calls, self.books = [], SimpleNamespace(createRecord=self.create, updateRecord=self.update)  # fmt: skip

    def invokeurl(self, url, type, connection=None, body=None, headers=None, parameters=None):  # noqa: A002
        assert "organization_id=600001" in url, url
        assert (headers is not None) == (body is not None)
        path, body = re.sub(r"\?.*", "", url.removeprefix("https://www.zohoapis.com/books/v3")), json.loads(body or "{}")  # fmt: skip
        self.calls.append((type, path, body))
        return deluge(self._answer(type, path, body, url))

    def _answer(self, method, path, body, url):
        if m := re.fullmatch(r"/settings/fields", path):
            entity = re.search(r"entity=(\w+)", url)[1]
            return {"code": 0, "fields": {"invoice": INVOICE, "contact": CUSTOMER}[entity]}
        if m := re.fullmatch(r"/cm_contract/(\d+)", path):
            record = self.contracts.get(m[1])
            if record is None:
                return {"code": 1002, "message": "does not exist"}
            if method == "GET":
                names = {f["api_name"]: f for f in CONTRACT}
                return {"code": 0, "module_record": {"module_record_id": m[1], "record_name": record["record_name"], "module_fields": [
                    {"api_name": k, "label": names[k]["label"], "value": v, "value_formatted": f"shown {v}"} for k, v in record.items() if k in names]}}  # fmt: skip
            if "record_name" not in body:
                return {"code": 2, "message": "record_name is required"}
            record.update(body)
            return {"code": 0, "module_record": [record]}
        if path == "/cm_contract" and method == "POST":
            new = {"module_record_id": str(900 + len(self.contracts))} | body
            self.contracts[new["module_record_id"]] = new
            return {"code": 0, "module_record": [new]}
        if path == "/cm_contract":
            text = re.search(r"search_text=([^&]*)", url)[1].replace("+", " ")
            return {"code": 0, "module_record": [r for r in self.contracts.values() if text in str(r)]}  # fmt: skip
        if m := re.fullmatch(r"/invoice/(\d+)/customfields", path):
            ids = {f["field_id"]: f["api_name"] for f in INVOICE}
            self.invoices[m[1]]["custom_fields"] |= {ids[c["customfield_id"]]: c["value"] for c in body["custom_fields"]}  # fmt: skip
            return {"code": 0, "message": "updated"}
        if m := re.fullmatch(r"/invoices/(\d+)/status/void", path):
            self.invoices[m[1]]["status"] = "void"
            return {"code": 0, "message": "voided"}
        raise AssertionError(f"no answer for {method} {path}")

    def create(self, module, org, values, connection=None):
        assert org == "600001"
        self.calls.append(("create", module, values))
        if module == "invoices":
            new = {"invoice_id": str(500 + len(self.invoices)), "custom_fields": {}} | values
            self.invoices[new["invoice_id"]] = new
            return deluge({"code": 0, "invoice": {"invoice_id": new["invoice_id"]}})
        raise AssertionError(module)

    def update(self, module, org, record, values, connection=None):
        self.calls.append(("update", module, str(record), values))
        self.contacts[str(record)].update(values)
        return deluge({"code": 0})

    def writes(self):
        return [c for c in self.calls if c[0] not in ("GET",)]


CONTRACT_1 = {"module_record_id": "81", "record_name": "C-1", "cf_customer": "5", "cf_invoice": "71", "cf_stage": "Signed",
              "cf_monthly_fee": 250, "cf_starts_on": "2027-01-01", "cf_result": "", "cf_invoice_id": ""}  # fmt: skip


def link(**change):
    base = {"source_app": "books", "source_where": "cm_contract", "event": "a contract is signed", "target_app": "books",
            "function": "sign_contract", "connection": "books_conn"}  # fmt: skip
    return item("integration", "P-001", **base | change)


def fn(it, where=None):
    return function(it.function, "books", where or it.source_where, LINKS)


def said(it, *items, level="error", of=None):
    return [m for lv, m in integrate.check(it, [it, fn(it), connection("books_conn", "ZohoBooks.fullaccess.all"), *items], of or setups()) if lv == level]  # fmt: skip


def start(it, books, record_id, *items, module=integrate, org=None):
    """Runs the code as Books would: it gives the record and the organization."""
    assert said(it, *items, of=org) == [] if module is integrate else True
    code = module.generate(it, org or setups(), [it, fn(it), *items])[it.function]
    names = {"organization": Map(organization_id="600001", name="Acme")}
    names[it.source_where] = deluge({"module_record_id": record_id} if it.source_where.startswith("cm_") else record_id)  # fmt: skip
    return *run(code, books, **names), code


# ---------------------------------------------------------------- from the custom module to the originals


def test_a_signed_contract_becomes_an_invoice_for_its_customer():
    it = link(target_where="invoice", store_id_in="cf_invoice_id", result_in="cf_result", mapping=[
        {"target": "customer_id", "source": "cf_customer"}, {"target": "date", "source": "cf_starts_on"},
        {"target": "cf_contract", "source": "record_name"}],
        lines={"target": "line_items", "mapping": [{"target": "description", "source": "record_name"}, {"target": "rate", "source": "cf_monthly_fee"},
                                                   {"target": "item_id", "constant": "3"}]})  # fmt: skip
    b = Books([CONTRACT_1])
    status, log, code = start(it, b, "81")
    assert status == "ok", log
    (invoice,) = b.invoices.values()
    assert (invoice["customer_id"], invoice["date"]) == ("5", "2027-01-01")
    assert invoice["line_items"] == [{"description": "C-1", "rate": 250, "item_id": "3"}]
    assert invoice["custom_fields"] == [{"api_name": "cf_contract", "value": "C-1"}]
    assert b.contracts["81"]["cf_invoice_id"] == invoice["invoice_id"] and b.contracts["81"]["cf_result"] == "ok"  # fmt: skip
    assert b.contracts["81"]["record_name"] == "C-1"  # every update has to name it
    assert "check" not in code and "If the editor shows another name" in code
    assert start(it, b, "81")[0] == "already sent" and len(b.invoices) == 1


def test_a_contract_writes_its_stage_on_the_linked_invoice():
    it = link(target_where="invoice", action="update", store_id_in="cf_invoice", mapping=[
        {"target": "cf_contract_stage", "source": "cf_stage"}, {"target": "cf_contract", "source": "record_name"}])  # fmt: skip
    b = Books([CONTRACT_1], invoices=[{"invoice_id": "71", "line_items": [1, 2]}])
    status, log, _ = start(it, b, "81")
    assert status == "updated", log
    assert b.invoices["71"] == {"invoice_id": "71", "line_items": [1, 2], "custom_fields": {"cf_contract_stage": "Signed", "cf_contract": "C-1"}}  # fmt: skip
    assert [c[:2] for c in b.writes()] == [("PUT", "/invoice/71/customfields")]  # and nothing else


def test_a_contract_changes_its_customer():
    it = link(target_where="contact", action="update", store_id_in="cf_customer", mapping=[
        {"target": "cf_contract_status", "source": "cf_stage"}, {"target": "notes", "constant": "has a contract"}])  # fmt: skip
    b = Books([CONTRACT_1], contacts=[{"contact_id": "5", "contact_name": "Acme"}])
    assert start(it, b, "81")[0] == "updated"
    assert b.contacts["5"]["notes"] == "has a contract"
    assert b.contacts["5"]["custom_fields"] == [{"api_name": "cf_contract_status", "value": "Signed"}]  # fmt: skip


def test_an_ended_contract_voids_its_invoice():
    ended = {"field": "cf_stage", "comparator": "equal", "value": "Ended"}
    it = item("command", "P-002", source_app="books", source_where="cm_contract", event="ended", target_app="books", operation="void_invoice",
              function="end_contract", connection="books_conn", mapping=[{"target": "record", "source": "cf_invoice"}], result_in="cf_result")  # fmt: skip
    when = rule("end_contract", "books", "cm_contract", conditions=[ended])
    items = [it, fn(it), when, connection("books_conn", "ZohoBooks.fullaccess.all")]
    assert [m for lv, m in commands.check(it, items, setups()) if lv == "error"] == []
    b = Books([CONTRACT_1], invoices=[{"invoice_id": "71", "status": "sent"}])
    status, *_ = start(it, b, "81", when, module=commands)
    assert (status, b.invoices["71"]["status"], b.writes()) == ("conditions not met", "sent", [])  # signed, not ended  # fmt: skip
    b = Books([CONTRACT_1 | {"cf_stage": "Ended"}], invoices=[{"invoice_id": "71", "status": "sent"}])  # fmt: skip
    status, log, _ = start(it, b, "81", when, module=commands)
    assert status == "done", log
    assert b.invoices["71"]["status"] == "void" and b.contracts["81"]["cf_result"] == "done"


# ---------------------------------------------------------------- from an original to the custom module


def test_an_invoice_updates_the_contract_it_belongs_to():
    it = link(source_where="invoice", target_where="cm_contract", function="note_invoice", action="update", match_by="record_name", mapping=[
        {"target": "record_name", "source": "cf_contract"}, {"target": "cf_result", "source": "invoice_number"}])  # fmt: skip
    record = {"invoice_id": "71", "invoice_number": "INV-7", "custom_fields": [{"label": "Contract", "value": "C-1"}]}  # fmt: skip
    b = Books([CONTRACT_1, CONTRACT_1 | {"module_record_id": "82", "record_name": "C-10"}])
    status, log, _ = start(it, b, record)
    assert status == "updated", log
    assert b.contracts["81"]["cf_result"] == "INV-7" and b.contracts["82"]["cf_result"] == ""  # C-10 has C-1 in its name  # fmt: skip


def test_an_update_that_does_not_map_the_name_reads_it_first():
    it = link(source_where="invoice", target_where="cm_contract", function="note_invoice", action="update", store_id_in="cf_checked",
              source_connection="books_conn", mapping=[{"target": "cf_result", "source": "invoice_number"}])  # fmt: skip
    record = {"invoice_id": "71", "invoice_number": "INV-7", "custom_fields": [{"label": "Checked", "value": "81"}]}  # fmt: skip
    b = Books([CONTRACT_1], invoices=[{"invoice_id": "71"}])
    status, log, _ = start(it, b, record)
    assert status == "updated", log
    assert (b.contracts["81"]["record_name"], b.contracts["81"]["cf_result"]) == ("C-1", "INV-7")


def test_the_same_value_is_not_written_again():
    """The rule on edits would start the code again, forever."""
    it = item("command", "P-002", source_app="books", source_where="invoice", event="edited", target_app="books", operation="deactivate_contact",
              function="leave_it", connection="books_conn", mapping=[{"target": "record", "source": "customer_id"}], result_in="cf_checked")  # fmt: skip
    record = {"invoice_id": "71", "customer_id": "", "custom_fields": [{"label": "Checked", "value": "record is empty"}]}  # fmt: skip
    b = Books(invoices=[{"invoice_id": "71"}])
    assert start(it, b, record, module=commands)[0] == "record is empty" and b.calls == []
    record["custom_fields"][0]["value"] = ""
    start(it, b, record, module=commands)
    assert b.invoices["71"]["custom_fields"] == {"cf_checked": "record is empty"}


def test_a_won_deal_makes_a_contract_once():
    crm = {"Deals": {"Deal_Name": {"data_type": "text"}, "Amount": {"data_type": "currency"}, "Contract_Id": {"data_type": "text"},
                     "Closing_Date": {"data_type": "date"}}}  # fmt: skip
    it = link(source_app="crm", source_where="Deals", target_where="cm_contract", function="make_contract", action="update_or_create",
              store_id_in="Contract_Id", match_by="record_name", mapping=[
                  {"target": "record_name", "source": "Deal_Name"}, {"target": "cf_monthly_fee", "source": "Amount"},
                  {"target": "cf_starts_on", "source": "Closing_Date"}, {"target": "cf_stage", "constant": "Draft"}])  # fmt: skip
    org = setups(**crm)
    code = integrate.generate(it, org, [it])["make_contract_core"]
    b, deals = Books(), FakeModules(Deals=[{"id": "1", "Deal_Name": "Villa 7", "Amount": 900, "Closing_Date": "2027-02-01"}])  # fmt: skip
    zoho = SimpleNamespace(crm=deals.crm, invokeurl=b.invokeurl, encryption=deals.encryption)
    assert run(code, zoho, record_id=Text("1"))[0] == "created"
    (made,) = b.contracts.values()
    assert made == {"module_record_id": "900", "record_name": "Villa 7", "cf_monthly_fee": 900, "cf_starts_on": "2027-02-01", "cf_stage": "Draft"}  # fmt: skip
    assert deals.modules["Deals"]["1"]["Contract_Id"] == "900"
    assert run(code, zoho, record_id=Text("1"))[0] == "updated" and len(b.contracts) == 1
    # without the stored id it is found by its name
    deals.modules["Deals"]["1"]["Contract_Id"] = Text("")
    assert run(code, zoho, record_id=Text("1"))[0] == "updated" and len(b.contracts) == 1


# ---------------------------------------------------------------- checks


@pytest.mark.parametrize("change, wanted", [
    ({"target_where": "invoice", "action": "update", "store_id_in": "cf_invoice", "mapping": [{"target": "notes", "source": "cf_stage"}]},
     "Its custom fields can: map only cf_ fields, or look for a command in get_app_operations"),
    ({"target_where": "invoice", "action": "update_or_create", "store_id_in": "cf_invoice", "mapping": [{"target": "cf_contract", "source": "record_name"}]},
     "a new 'invoice' needs more than custom fields: use action update"),
    ({"target_where": "contact", "action": "update", "store_id_in": "cf_invoice", "mapping": [{"target": "notes", "source": "cf_nope"}]},
     "source field 'cf_nope' does not exist on 'cm_contract'"),
    ({"target_where": "cm_order", "mapping": [{"target": "record_name", "source": "record_name"}]}, "Books has no entity 'cm_order'"),
    ({"target_where": "invoice", "store_id_in": "record_name", "mapping": [{"target": "customer_id", "source": "cf_customer"}]},
     "store_id_in: 'record_name' is not a custom field"),
    ({"target_app": "crm", "target_where": "Deals", "connection": "crm_conn", "mapping": [{"target": "Deal_Name", "source": "record_name"}]},
     "needs a connection to Zoho Books itself to read a record of a custom module: name it in `source_connection`"),
])  # fmt: skip
def test_what_books_can_not_do_is_said_while_planning(change, wanted):
    of = setups(Deals={"Deal_Name": {"data_type": "text"}})
    assert any(wanted in m for m in said(link(**change), of=of)), said(link(**change), of=of)


def test_the_name_of_the_record_variable_is_to_be_checked():
    it = link(target_where="contact", action="update", store_id_in="cf_customer", mapping=[{"target": "notes", "source": "cf_stage"}])  # fmt: skip
    assert any("check the name of the variable in its first line" in m for m in said(it, level="warning"))  # fmt: skip
