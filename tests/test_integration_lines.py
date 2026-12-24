"""Integrations with real records: a customer that has to be found first, items, and order lines."""

import copy

import pytest
from mini_deluge import Date, FakeFinance, FakeModules, Number, Record, Text, deluge, run
from test_any_app import item

from copilot.apps import integrate, profiles
from copilot.apps.connection import AppConnection
from copilot.apps.setup import AppSetup
from copilot.planner.render import _item_detail
from copilot.planner.schema import ConnectionItem, IntegrationItem
from copilot.planner.validate import OrgMetadata

# name: type, "!" = mandatory, "lookup:<module>", "subform:<module>"
CRM = {
    "Quotes": {"Subject": "text!", "Account_Name": "lookup:Accounts", "Owner": "ownerlookup", "Valid_Till": "date", "Closed_At": "datetime",
               "Quoted_Items": "subform:Quoted_Items", "Tags_List": "multiselectpicklist", "Contract": "fileupload",
               "Invoice_Id": "text", "Invoice_Result": "text", "Books_Customer_Id": "text"},
    "Quoted_Items": {"Product_Name": "lookup:Products", "Quantity": "double", "List_Price": "currency", "Description": "textarea"},
    "Deals": {"Deal_Name": "text!", "Stage": "picklist!", "Account_Name": "lookup:Accounts", "Amount": "currency", "Closing_Date": "date",
              "Invoice_Id": "text"},
    "Accounts": {"Account_Name": "text!", "Phone": "phone", "Employees": "integer", "Parent_Account": "lookup:Accounts"},
    "Products": {"Product_Name": "text!", "Product_Code": "text", "Unit_Price": "currency"},
    "Sales_Orders": {"Subject": "text!", "Account_Name": "lookup:Accounts", "Due_Date": "date", "Ordered_Items": "subform:Ordered_Items!"},
    "Ordered_Items": {"Product_Name": "lookup:Products!", "Quantity": "double", "List_Price": "currency"},
}  # fmt: skip
ORDER = [("Order_No", "single line"), ("Customer", "dropdown", {"is_lookup_field": True, "ref_form": "Customer"}), ("Order_Date", "date"),
         ("Total", "decimal"), ("Invoice", "single line"), ("Result", "single line"),
         ("Products", "subform", {"fields": [("Item", "dropdown", {"is_lookup_field": True, "ref_form": "Item"}), ("Qty", "number"), ("Price", "currency"), ("Due", "date")]})]  # fmt: skip


def crm_details():
    out = {}
    for module, fields in CRM.items():
        out[module] = {}
        for name, text in fields.items():
            kind, _, to = text.rstrip("!").partition(":")
            more = (
                {"lookup_module": to} if kind == "lookup" else {"subform_module": to} if to else {}
            )
            out[module][name] = {"api_name": name, "data_type": kind, "system_mandatory": text.endswith("!")} | more  # fmt: skip
    out["Deals"]["Stage"]["pick_list_values"] = [{"display_value": "Won", "actual_value": "Won"}]
    return out


def creator_rows(fields):
    out = []
    for name, kind, *more in fields:
        row = {"link_name": name, "display_name": name, "type": kind, "mandatory": name == "Order_No"} | (more[0] if more else {})  # fmt: skip
        if "fields" in row:
            row["fields"] = creator_rows(row["fields"])
        out.append(row)
    return out


def connected(app, account="12", **parts):
    c = AppConnection(slug=app, app=app, name=app, dc="us", accounts_server="https://a.test", api_domain="https://b.test",
                      scopes=[], account=account)  # fmt: skip
    return AppSetup(c, **parts)


@pytest.fixture
def org():
    details = crm_details()
    forms = {"Order": {"name": "Order", "fields": creator_rows(ORDER)},
             "Customer": {"name": "Customer", "fields": creator_rows([("Name", "single line"), ("Email", "email")])},
             "Item": {"name": "Item", "fields": creator_rows([("Title", "single line"), ("SKU", "single line")])}}  # fmt: skip
    stock = {m: {"name": m, "custom": False, "fields": []} for m in ("salesorder", "contact", "item", "invoice")}  # fmt: skip
    people = {"employee": {"name": "Employee", "custom": False, "fields": [
        {"link_name": "EmailID", "type": "Email_ID", "mandatory": False}, {"link_name": "Reporting_To", "type": "Lookup", "mandatory": False}]}}  # fmt: skip
    return OrgMetadata(
        fields_by_module={m: set(f) for m, f in details.items()},
        details=details,
        apps=[connected("books", fields={k: [] for k in ("invoice", "contact", "item", "salesorder", "purchaseorder")}), connected("inventory", forms=stock),
              connected("creator", "acme", apps={"orders": {"name": "Orders", "forms": forms, "reports": ["All_Orders", "All_Customers", "All_Items"]}}),
              connected("people", "1", forms=people)],
    )  # fmt: skip


CUSTOMER = {"target": "customer_id", "source": "Account_Name.name", "find": {"where": "contact", "by": "contact_name"}}  # fmt: skip
QUOTE = {
    "source_app": "crm", "source_where": "Quotes", "event": "the quote is accepted", "target_app": "books", "target_where": "invoice",
    "function": "invoice_quote", "connection": "books_conn", "store_id_in": "Invoice_Id", "result_in": "Invoice_Result",
    "mapping": [CUSTOMER, {"target": "date", "source": "Valid_Till"}, {"target": "reference_number", "source": "Subject"}],
    "lines": {"source": "Quoted_Items", "target": "line_items", "mapping": [
        {"target": "item_id", "source": "Product_Name.name", "find": {"where": "item", "by": "name"}},
        {"target": "quantity", "source": "Quantity"}, {"target": "rate", "source": "List_Price"}]},
}  # fmt: skip


def quote_line(product, quantity, price, product_id="55"):
    return {"Product_Name": {"name": product, "id": product_id}, "Quantity": quantity, "List_Price": price}  # fmt: skip


def world(**quote):
    base = {"id": "1", "Subject": "Offer 12", "Account_Name": {"name": "Acme, Inc. (Cairo)", "id": "9"}, "Valid_Till": "2026-12-31",
            "Quoted_Items": [quote_line("Desk", 2, 100.5), quote_line("Chair", 4, 20)]}  # fmt: skip
    z = FakeModules(Quotes=[base | quote], Accounts=[], Products=[], Sales_Orders=[])
    z.books = FakeFinance(
        {"contacts": ("contact_name", "email", "zcrm_account_id"), "items": ("name",)},
        contacts=[{"contact_id": "31", "contact_name": "Acme, Inc. (Cairo)", "zcrm_account_id": "9"},
                  {"contact_id": "32", "contact_name": "Acme, Inc. (Cairo) Old", "zcrm_account_id": "8"}],
        items=[{"item_id": "41", "name": "Desk"}, {"item_id": "42", "name": "Chair"}, {"item_id": "43", "name": "Desk lamp"}],
    )  # fmt: skip
    return z


def link(**change) -> IntegrationItem:
    return IntegrationItem(**item("integration", "P-001", 1, **copy.deepcopy(QUOTE | change)))


def problems(org, level="error", items=(), **change) -> str:
    it = link(**change)
    skip = "holds the code", "is not in this plan"  # this file is about the data
    found = [m for lv, m in integrate.check(it, [it, *items], org) if lv == level]
    return " | ".join(m for m in found if not any(s in m or "to hold the code" in m for s in skip))


def send(org, zoho, **change):
    assert problems(org, **change) == ""
    it = link(**change)
    code = integrate.generate(it, org)
    if it.source_app == "crm":
        return run(code[f"{it.function}_core"], zoho, record_id=Text("1"))[0]
    raise AssertionError("use run()")


# ---------------------------------------------------------------- a quote becomes an invoice


def test_a_quote_becomes_an_invoice_with_its_customer_and_lines(org):
    z = world()
    assert send(org, z) == "ok"
    (invoice,) = z.books.records["invoices"]
    assert (
        invoice["customer_id"] == "31"
    )  # not "Acme, Inc. (Cairo) Old", which the search finds too
    assert invoice["date"] == "2026-12-31" and invoice["reference_number"] == "Offer 12"
    assert invoice["line_items"] == [{"item_id": "41", "quantity": 2, "rate": 100.5}, {"item_id": "42", "quantity": 4, "rate": 20}]  # fmt: skip
    quote = z.modules["Quotes"]["1"]
    assert quote["Invoice_Id"] == invoice["invoice_id"] and quote["Invoice_Result"] == "ok"

    z.books.calls.clear()
    assert send(org, z) == "already sent" and z.books.calls == []


@pytest.mark.parametrize(
    ("change", "books", "status"),
    [
        ({"Account_Name": {"name": "Nobody", "id": "9"}}, None, "customer_id: no match"),
        ({"Account_Name": None}, None, "customer_id: value not usable"),
        ({}, {"contacts": [{"contact_id": "1", "contact_name": "Acme, Inc. (Cairo)"}] * 2}, "customer_id: several matches"),
        ({"Quoted_Items": [quote_line("Desk", 1, 1), quote_line("Sofa", 1, 1), quote_line("Chair", 1, 1)]}, None, "item_id: no match"),
        ({"Quoted_Items": []}, None, "no lines"),
        ({"Quoted_Items": None}, None, "no lines"),
    ],
)  # fmt: skip
def test_nothing_is_sent_while_something_is_missing(org, change, books, status):
    z = world(**change)
    z.books.records |= deluge(books or {})
    assert send(org, z) == status
    assert not z.books.did("create")
    assert z.modules["Quotes"]["1"]["Invoice_Result"].startswith(
        status
    )  # the user of the CRM sees why
    assert not z.modules["Quotes"]["1"].get("Invoice_Id")  # so the next run tries again


def test_the_record_says_which_item_is_missing(org):
    """A quote can have thirty lines. What a test run prints stays without the client's data."""
    z = world(Quoted_Items=[quote_line("Desk", 1, 1), quote_line("Sofa", 1, 1)])
    assert send(org, z) == "item_id: no match"
    assert z.modules["Quotes"]["1"]["Invoice_Result"] == "item_id: no match (Sofa)"


def test_a_vendor_with_the_same_name_is_not_the_customer(org):
    z = world()
    same = {"contact_name": "Acme, Inc. (Cairo)"}
    z.books.records["contacts"] = deluge([same | {"contact_id": "1", "contact_type": "vendor"}, same | {"contact_id": "2", "contact_type": "customer"}])  # fmt: skip
    assert send(org, z) == "ok"
    assert z.books.records["invoices"][0]["customer_id"] == "2"


def test_a_missing_vendor_is_created_as_a_vendor(org):
    """Books makes a customer of every contact that doesn't say what it is."""
    vendor = {"target": "vendor_id", "source": "Account_Name.name", "find": {"where": "contact", "by": "contact_name", "if_missing": "create"}}  # fmt: skip
    z = world(Account_Name={"name": "Wood & Co", "id": "9"})
    assert send(org, z, target_where="purchaseorder", mapping=[vendor]) == "ok"
    assert z.books.records["contacts"][-1]["contact_type"] == "vendor"


BY_CODE = {
    "target_app": "inventory", "target_where": "salesorder",
    "mapping": [{"target": "customer_id", "source": "Account_Name.Phone", "find": {"where": "contact", "by": "phone"}}],
    "lines": {"source": "Quoted_Items", "mapping": [
        {"target": "item_id", "source": "Product_Name.Product_Code", "find": {"where": "item", "by": "sku"}}, {"target": "quantity", "source": "Quantity"}]},
}  # fmt: skip


def test_other_fields_of_a_looked_up_record_are_read_from_that_record(org):
    """The quote holds only the name and id of its account and products, not the phone or the SKU."""
    z = world(Quoted_Items=[quote_line("Desk", 2, 9, "55"), quote_line("Desk", 1, 9, "56")])
    z.modules["Accounts"] = {"9": deluge({"id": "9", "Account_Name": "Acme", "Phone": "+20 100"})}
    z.modules["Products"] = {n: deluge({"id": n, "Product_Code": code}) for n, code in (("55", "D-1"), ("56", "D-2"))}  # fmt: skip
    z.inventory = FakeFinance({"contacts": ("phone",), "items": ("sku",)}, contacts=[{"contact_id": "6", "phone": "+20 100"}],
                              items=[{"item_id": "8", "sku": "D-1"}, {"item_id": "9", "sku": "D-2"}])  # fmt: skip
    assert send(org, z, **BY_CODE) == "ok"
    (made,) = z.inventory.records["salesorders"]
    assert made["customer_id"] == "6" and [x["item_id"] for x in made["line_items"]] == ["8", "9"]

    z.modules["Quotes"]["1"]["Invoice_Id"] = None
    z.modules["Accounts"] = {}  # deleted, or the user of the connection may not see it
    assert send(org, z, **BY_CODE) == "Account_Name: not read"
    assert len(z.inventory.records["salesorders"]) == 1


def test_the_search_stops_at_the_first_missing_item(org):
    z = world(Quoted_Items=[quote_line("Sofa", 1, 1)] + [quote_line("Desk", 1, 1)] * 20)
    send(org, z)
    assert len(z.books.did("search", "items")) == 1


def test_a_failed_search_creates_nothing(org):
    z = world()
    z.books.fail = "search", "contacts"
    new = CUSTOMER["find"] | {"if_missing": "create"}
    assert send(org, z, mapping=[CUSTOMER | {"find": new}]) == "customer_id: search failed"
    assert not z.books.did("create")


def test_no_customer_is_created_for_an_order_that_cant_be_sent(org):
    z = world(Account_Name={"name": "New Co", "id": "9"}, Quoted_Items=[quote_line("Sofa", 1, 1)])
    new = CUSTOMER["find"] | {"if_missing": "create"}
    assert send(org, z, mapping=[CUSTOMER | {"find": new}]) == "item_id: no match"
    assert not z.books.did("create")


def test_a_refused_invoice_is_not_a_success(org):
    z = world()
    z.books.fail = "create"
    assert send(org, z) == "error"
    assert z.modules["Quotes"]["1"]["Invoice_Result"] == "error"


def test_a_missing_customer_can_be_created_once(org):
    new = {"where": "contact", "by": "contact_name", "if_missing": "create",
           "new_fields": [{"target": "notes", "source": "Subject"}, {"target": "contact_type", "constant": "customer"}]}  # fmt: skip
    change = {"mapping": [CUSTOMER | {"find": new}]}
    z = world(Account_Name={"name": "New Co", "id": "9"})
    assert send(org, z, **change) == "ok"
    created = z.books.records["contacts"][-1]
    assert (created["contact_name"], created["notes"], created["contact_type"]) == ("New Co", "Offer 12", "customer")  # fmt: skip
    assert z.books.records["invoices"][0]["customer_id"] == created["contact_id"]
    z.modules["Quotes"]["1"]["Invoice_Id"] = None
    send(org, z, **change)
    assert len(z.books.did("create", "contacts")) == 1


def test_the_id_from_the_built_in_sync_finds_the_customer(org):
    """Books keeps the CRM id of synced customers. Its search takes that id but the answer doesn't show it."""
    by_id = {"target": "customer_id", "source": "Account_Name.id", "find": {"where": "contact", "by": "zcrm_account_id"}}  # fmt: skip
    z = world()
    assert send(org, z, mapping=[by_id]) == "ok"
    assert z.books.records["invoices"][0]["customer_id"] == "31"


def test_a_deal_becomes_an_invoice_with_one_line(org):
    """No products on the deal: one line, from the deal itself."""
    deal = {"id": "1", "Deal_Name": "Villa 4", "Account_Name": {"name": "Acme, Inc. (Cairo)", "id": "9"}, "Amount": 5000}  # fmt: skip
    z = world()
    z.modules["Deals"] = {"1": deluge(deal)}
    fee = {"mapping": [{"target": "item_id", "constant": "Desk", "find": {"where": "item", "by": "name"}},
                       {"target": "quantity", "constant": "1"}, {"target": "rate", "source": "Amount"}]}  # fmt: skip
    assert send(org, z, source_where="Deals", mapping=[CUSTOMER], lines=fee, result_in=None) == "ok"
    assert z.books.records["invoices"][0]["line_items"] == [{"item_id": "41", "quantity": 1, "rate": 5000}]  # fmt: skip


def test_the_products_of_a_deal(org):
    """They are a related list, which has no quantity."""
    z = world()
    z.modules["Deals"] = {"1": deluge({"id": "1", "Deal_Name": "Villa 4", "Account_Name": {"name": "Acme, Inc. (Cairo)", "id": "9"}})}  # fmt: skip
    z.lists["Products", "Deals", "1"] = deluge([{"id": "5", "Product_Name": "Chair", "Unit_Price": 20}])  # fmt: skip
    products = {"source": "Products", "related_list": True, "mapping": [
        {"target": "item_id", "source": "Product_Name", "find": {"where": "item", "by": "name"}},
        {"target": "quantity", "constant": "1"}, {"target": "rate", "source": "Unit_Price"}]}  # fmt: skip
    assert send(org, z, source_where="Deals", mapping=[CUSTOMER], lines=products, result_in=None) == "ok"  # fmt: skip
    assert z.books.records["invoices"][0]["line_items"] == [{"item_id": "42", "quantity": 1, "rate": 20}]  # fmt: skip


# ---------------------------------------------------------------- other directions


def order(**change):
    line = Record(Item=Record(Title=Text("Desk"), SKU=Text("D-1")), Qty=Number(3), Price=Number(50), Due=Date(2027, 1, 5))  # fmt: skip
    base = {"Order_No": Text("A-7"), "Customer": Record(Name=Text("Omar"), Email=Text("omar@example.com")), "Order_Date": Date(2026, 12, 24),
            "Total": Number(150), "Invoice": None, "Result": None, "Products": [line]}  # fmt: skip
    return Record(**base | change)


FROM_CREATOR = {
    "source_app": "creator", "source_where": "orders/Order", "target_app": "inventory", "target_where": "salesorder", "function": "send_order",
    "store_id_in": "Invoice", "result_in": "Result",
    "mapping": [{"target": "customer_id", "source": "Customer.Email", "find": {"where": "contact", "by": "email"}},
                {"target": "salesorder_number", "source": "Order_No"}, {"target": "date", "source": "Order_Date"}],
    "lines": {"source": "Products", "mapping": [
        {"target": "item_id", "source": "Item.SKU", "find": {"where": "item", "by": "sku"}}, {"target": "quantity", "source": "Qty"},
        {"target": "rate", "source": "Price"}]},
}  # fmt: skip


def test_an_order_form_in_creator_becomes_a_sales_order_in_inventory(org):
    assert problems(org, **FROM_CREATOR) == ""
    z = world()
    z.inventory = FakeFinance({"contacts": ("email",), "items": ("sku",)}, contacts=[{"contact_id": "6", "email": "Omar@example.com"}],
                              items=[{"item_id": "8", "sku": "D-1"}, {"item_id": "9", "sku": "D-10"}])  # fmt: skip
    code = integrate.generate(link(**FROM_CREATOR), org)["send_order"]
    form = order()
    assert run(code, z, input=form)[0] == "ok"
    (made,) = z.inventory.records["salesorders"]
    assert made["date"] == "2026-12-24" and made["customer_id"] == "6" and made["salesorder_number"] == "A-7"  # fmt: skip
    assert made["line_items"] == [{"item_id": "8", "quantity": 3, "rate": 50}]
    assert form.Invoice == made["salesorder_id"] and form.Result == "ok"
    assert 'zoho.inventory.createRecord("SalesOrders", "12"' in code  # the name in its Deluge docs
    empty = order(Order_Date=None, Products=[])
    assert run(code, z, input=empty)[0] == "no lines"


def test_a_quote_becomes_a_sales_order_in_the_same_crm(org):
    """Lines go in under the names of the CRM setup, so the V8 task is used."""
    z = world()
    change = {
        "target_app": "crm", "target_where": "Sales_Orders", "mapping": [{"target": "Subject", "source": "Subject"}, {"target": "Account_Name", "source": "Account_Name.id"}],
        "lines": {"source": "Quoted_Items", "target": "Ordered_Items", "mapping": [
            {"target": "Product_Name", "source": "Product_Name.id"}, {"target": "Quantity", "source": "Quantity"}, {"target": "List_Price", "source": "List_Price"}]},
    }  # fmt: skip
    assert send(org, z, **change) == "ok"
    (made,) = z.modules["Sales_Orders"].values()
    # the API docs for V8 want a lookup as a map
    assert made["Account_Name"] == {"id": "9"}
    assert made["Ordered_Items"][0] == {"Product_Name": {"id": "55"}, "Quantity": 2, "List_Price": 100.5}  # fmt: skip
    assert "zoho.crm.v8.createRecord(" in integrate.generate(link(**change), org)["invoice_quote_core"]  # fmt: skip


def test_a_creator_order_makes_a_deal_for_the_right_account(org):
    change = {"source_app": "creator", "source_where": "orders/Order", "target_app": "crm", "target_where": "Deals", "lines": None, "store_id_in": "Invoice",
              "result_in": "Result", "mapping": [
        {"target": "Deal_Name", "source": "Order_No"}, {"target": "Stage", "constant": "Won"}, {"target": "Closing_Date", "source": "Order_Date"},
        {"target": "Account_Name", "source": "Customer.Name", "find": {"where": "Accounts", "by": "Account_Name"}}]}  # fmt: skip
    assert problems(org, **change) == ""
    z = FakeModules(Accounts=[{"id": "9", "Account_Name": "Omar, Sons (EG)"}, {"id": "8", "Account_Name": "Omar"}], Deals=[])  # fmt: skip
    code = integrate.generate(link(**change), org)["invoice_quote"]
    form = order(Customer=Record(Name=Text("omar, Sons (EG)")))
    assert run(code, z, input=form)[0] == "ok"
    (made,) = z.modules["Deals"].values()
    assert made["Account_Name"] == "9" and made["Closing_Date"] == "2026-12-24"


def test_a_crm_date_reaches_creator_in_its_format(org):
    change = {"target_app": "creator", "target_where": "orders/Order", "lines": None, "mapping": [
        {"target": "Order_No", "source": "Subject"}, {"target": "Order_Date", "source": "Valid_Till"}, {"target": "Total", "constant": "5"},
        {"target": "Customer", "source": "Account_Name.name", "find": {"where": "orders/Customer", "by": "Name", "report": "All_Customers"}}]}  # fmt: skip
    text = integrate.generate(link(**change), org)["invoice_quote_core"]
    assert problems(org, **change) == ""
    assert 'toString("dd-MMM-yyyy")' in text and 'values.put("Total", 5);' in text
    assert (
        'zoho.creator.getRecords("acme", "orders", "All_Customers", "Name == \\"" + match + "\\""'
        in text
    )
    assert "dd-MMM-yyyy" in problems(org, "warning", **change)  # the app can have another format


def test_the_update_of_a_record_can_look_up_ids_too(org):
    """Not only new records: a deal that moves to another account."""
    change = {"source_app": "creator", "source_where": "orders/Order", "target_app": "crm", "target_where": "Deals", "lines": None, "action": "update",
              "store_id_in": "Invoice", "result_in": "Result", "mapping": [
        {"target": "Account_Name", "source": "Customer.Name", "find": {"where": "Accounts", "by": "Account_Name"}}]}  # fmt: skip
    assert problems(org, **change) == ""  # Deal_Name and Stage are mandatory, but the deal has them
    code = integrate.generate(link(**change), org)["invoice_quote"]
    z = FakeModules(Accounts=[{"id": "9", "Account_Name": "Omar"}], Deals=[{"id": "4", "Deal_Name": "x", "Account_Name": "1"}])  # fmt: skip
    assert run(code, z, input=order(Invoice=Text("4")))[0] == "updated"
    assert z.modules["Deals"]["4"]["Account_Name"] == "9"
    assert run(code, z, input=order(Invoice=Text("4"), Customer=Record(Name=Text("Nobody"))))[0] == "Account_Name: no match"  # fmt: skip
    assert len(z.did("update")) == 1


def test_every_app_that_can_be_searched_is_searched_the_documented_way(org):
    calls = {
        "books": 'zoho.books.getRecords("contacts", "12", "contact_name=" + encodeUrl(match), "books_conn")',
        "inventory": 'zoho.inventory.getRecords("Contacts", "12", {"contact_name": match}, "books_conn")',
    }  # fmt: skip
    for app, call in calls.items():
        assert call in integrate.generate(link(target_app=app), org)["invoice_quote_core"]
    boss = {"target_app": "people", "target_where": "employee", "lines": None, "mapping": [
        {"target": "Reporting_To", "source": "Subject", "find": {"where": "employee", "by": "EmailID"}}]}  # fmt: skip
    assert problems(org, **boss) == ""
    people = integrate.generate(link(**boss), org)["invoice_quote_core"]
    assert '{"searchField": "EmailID", "searchOperator": "Is", "searchText": match}' in people and '"Zoho_ID"' in people  # fmt: skip


# ---------------------------------------------------------------- the checks on a plan


def mapped(*pairs, lines=QUOTE["lines"]):
    return {"mapping": [CUSTOMER, *[{"target": t, "source": s} for t, s in pairs]], "lines": lines}


def line(**change):
    return {"lines": QUOTE["lines"] | change}


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"lines": None}, "'invoice' requires 'line_items'"),
        ({"mapping": [{"target": "notes", "source": "Subject"}]}, "'invoice' requires 'customer_id'"),
        ({"mapping": [{"target": "customer_id", "source": "Account_Name.id"}]}, "'Account_Name.id' is an id in Zoho CRM, but 'customer_id' needs one of Zoho Books: add `find`"),
        (mapped(("notes", "Account_Name")), "'Account_Name' is a lookup: use 'Account_Name.name' or 'Account_Name.id'"),
        (mapped(("notes", "Subject.name")), "'Subject' is not a lookup, so it has no '.name'"),
        (mapped(("notes", "Account_Name.Fax")), "'Accounts' has no field 'Fax'"),
        (mapped(("notes", "Owner.phone")), "'Owner' has no '.phone' (it has .email, .id, .name)"),
        (mapped(("notes", "Account_Name.Parent_Account")), "'Account_Name.Parent_Account' is a lookup itself"),
        (mapped(("notes", "Quoted_Items")), "'Quoted_Items' holds lines: use `lines`"),
        (mapped(("notes", "Contract")), "'Contract' is a file"),
        (mapped(("line_items", "Subject")), "'line_items' holds lines: use `lines`"),
        (mapped(("contact_persons", "Subject")), "'contact_persons' is a list or a group of fields"),
        (line(source="Subject"), "'Subject' has no lines"),
        (line(source="Nope"), "'Nope' does not exist on 'Quotes'"),
        (line(target="notes"), "'notes' has no lines"),
        (line(mapping=[{"target": "quantity", "source": "Qty"}]), "line field 'Qty' does not exist on 'Quoted_Items'"),
        (line(mapping=[{"target": "quantity", "constant": "one"}]), "'one' is not a number"),
        ({"action": "update_or_create", "target_app": "crm", "target_where": "Sales_Orders"}, "lines can only be sent with a new record"),
        ({"mapping": [CUSTOMER | {"find": {"where": "contact", "by": "phone_number"}}]}, "Zoho Books can't be searched by 'phone_number' (its docs name: "),
        ({"mapping": [CUSTOMER | {"find": {"where": "nothing", "by": "x"}}]}, "Books has no entity 'nothing'"),
        ({"mapping": [CUSTOMER | {"find": {"where": "contact", "by": "email", "if_missing": "create"}}]}, "a new 'contact' requires 'contact_name'"),
        ({"target_app": "desk", "target_where": "tickets"}, "'line_items'"),
        ({"source_app": "people", "source_where": "employee"}, "lines can't be read from Zoho People in generated code"),
    ],
)  # fmt: skip
def test_a_mapping_that_would_fail_is_refused(org, change, words):
    org.apps.append(connected("desk", forms={"tickets": {"name": "Tickets", "fields": []}}))
    assert words in problems(org, **change)


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (mapped(("notez", "Subject")), "'notez' is not in Zoho's docs for a new 'invoice'"),
        (mapped(("notes", "Tags_List")), "'Tags_List' holds several values"),
        ({"mapping": [{"target": "customer_id", "source": "Books_Customer_Id"}]}, "'customer_id' needs an id of Zoho Books: 'Books_Customer_Id' must hold it, or add `find`"),
        (line(mapping=[{"target": "name", "source": "Description"}]), "Zoho's docs ask for 'item_id' in every line"),
        (mapped(("send", "Subject")), "mails"),
        (line(source="Products", related_list=True), "the related list 'Products' was not checked"),
    ],
)  # fmt: skip
def test_what_may_go_wrong_is_said(org, change, words):
    assert words in problems(org, "warning", **change)


def test_a_new_crm_record_needs_what_its_setup_and_layout_require(org):
    change = {"source_app": "creator", "source_where": "orders/Order", "target_app": "crm", "target_where": "Deals", "lines": None, "store_id_in": "Invoice",
              "result_in": None, "mapping": [{"target": "Deal_Name", "source": "Order_No"}, {"target": "Stage", "constant": "Won"}]}  # fmt: skip
    assert problems(org, **change) == ""
    org.required = {"Deals": {"Amount"}}  # by the layout, not by Zoho
    assert "'Deals' requires 'Amount'" in problems(org, **change)
    change["mapping"] = [
        {"target": "Amount", "source": "Total"},
        {"target": "Stage", "constant": "Wonn"},
    ]
    assert "'Deals' requires 'Deal_Name'" in problems(org, **change)
    assert "'Wonn' is not an option of 'Stage'" in problems(org, "warning", **change)


def test_the_connection_must_allow_what_the_code_does(org):
    def conn(*scopes):
        return ConnectionItem(**item("connection", "P-009", 1, service="Zoho Books", connection_name="b", link_name="books_conn",
                                     scopes=[{"scope": s, "reason": "r"} for s in scopes]))  # fmt: skip

    said = problems(org, "warning", items=[conn("ZohoBooks.invoices.CREATE")])
    assert "books_conn" in said and "ZohoBooks.contacts.READ" in said and "ZohoBooks.settings.READ" in said  # fmt: skip
    enough = conn("ZohoBooks.invoices.ALL", "ZohoBooks.contacts.READ", "ZohoBooks.settings.READ")
    assert "books_conn" not in problems(org, "warning", items=[enough])


def test_the_approver_reads_what_is_searched_and_created(org):
    new = CUSTOMER | {"find": CUSTOMER["find"] | {"if_missing": "create"}}
    said = _item_detail(link(mapping=[new]))
    assert "contact" in said and "contact_name" in said and "created if missing" in said
    assert "3 field(s) per line of `Quoted_Items`" in said


def test_the_documented_records_are_complete_enough_to_use():
    for app in ("books", "inventory"):
        for where, spec in profiles.get(app).records.items():
            known = set(spec.names())
            assert set(spec.required) <= known, (app, where)
            assert spec.scope.startswith(f"Zoho{app.capitalize()}."), (app, where)


def test_what_the_docs_leave_open_about_a_search_is_said(org):
    boss = {"target_app": "people", "target_where": "employee", "lines": None, "mapping": [
        {"target": "EmailID", "source": "Subject"}]}  # fmt: skip
    assert "what a search without a match answers" not in problems(org, "warning", **boss)
    boss["mapping"].append({"target": "Reporting_To", "source": "Subject", "find": {"where": "employee", "by": "EmailID"}})  # fmt: skip
    assert "what a search without a match answers" in problems(org, "warning", **boss)
