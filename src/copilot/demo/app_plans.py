"""Two invented plans that build inside other Zoho apps. The demo and the tests use them.

LEAVE_DESK: a new Creator app that reads employees from People and books leaves there.
CONTRACTS: a custom module in Books, with lookups to customers and rules that change invoices.
"""

from __future__ import annotations


def _item(kind: str, id_: str, title: str, source: str, minutes: int = 15, **rest) -> dict:
    return {"kind": kind, "id": id_, "title": title, "rationale": rest.pop("why", "The client asked for it"),
            "sources": [f"brief:{n}" for n in source.split()], "estimate_minutes": minutes, **rest}  # fmt: skip


def _field(label: str, data_type: str, **more) -> dict:
    return {"label": label, "data_type": data_type, **more}


def _map(**pairs: str) -> list[dict]:
    """target="Field", or target="=fixed text"."""
    return [{"target": t.rstrip("_"), "constant": s[1:]} if s.startswith("=") else {"target": t.rstrip("_"), "source": s}
            for t, s in pairs.items()]  # fmt: skip


LEAVE_BRIEF = """\
- We want our own small app for leave requests, because not everybody has a People login.
- The app should know our employees. They are in Zoho People, and nobody wants to type them twice.
- Somebody picks an employee, a leave type and the dates. The manager approves or rejects it.
- When it is approved, the leave has to be in Zoho People, without anybody typing it there.
- If a leave is cancelled, a button in the app should cancel it in People too.
- The reception checks colleagues in from the same app.
"""

_EMPLOYEE, _REQUEST, _CHECK_IN = (
    "leave-desk/Employee",
    "leave-desk/Leave_Request",
    "leave-desk/Check_In",
)
_APPROVED = {"field": "Status", "comparator": "equal", "value": "Approved"}

LEAVE_DESK = {
    "summary": "A small Creator app, Leave Desk. It reads the employees from Zoho People every night. An approved "
    "request becomes a leave in People, and a button cancels it there. The reception checks colleagues in from the same app.",
    "items": [
        _item("connection", "P-001", "Connection to Zoho People", "6", why="The app reads from People and writes to it",
              service="Zoho People", connection_name="People", link_name="people_conn",
              scopes=[{"scope": "ZOHOPEOPLE.forms.READ", "reason": "read the employees"},
                      {"scope": "ZOHOPEOPLE.forms.CREATE", "reason": "add a leave"},
                      {"scope": "ZOHOPEOPLE.leave.READ", "reason": "the ids of the leave types"},
                      {"scope": "ZOHOPEOPLE.leave.UPDATE", "reason": "cancel a leave"},
                      {"scope": "ZOHOPEOPLE.attendance.ALL", "reason": "check colleagues in"}]),
        _item("app_module", "P-002", "Employees in the app", "2 3", why="Requests and check-ins need somebody to belong to",
              app="creator", where=_EMPLOYEE, label="Employee", plural="Employees",
              app_label="Leave Desk", time_zone="Africa/Cairo", acceptance_test="After the first night every active employee is in the list",
              fields=[_field("Full Name", "single line", required=True), _field("People ID", "single line", unique=True, max_length=50),
                      _field("Mail", "email"), _field("Department", "single line")]),
        _item("app_module", "P-003", "Leave requests", "4 5", why="One place to ask for a leave and to decide",
              app="creator", where=_REQUEST, label="Leave Request", plural="Leave Requests",
              fields=[_field("Employee", "lookup", lookup_to=_EMPLOYEE, lookup_shows=["Full_Name", "Department"], required=True),
                      _field("Leave Type", "dropdown", options=["Annual", "Sick"], required=True),
                      _field("From Date", "date", required=True), _field("To Date", "date", required=True), _field("Reason", "multi line"),
                      _field("Status", "dropdown", options=["New", "Approved", "Rejected", "Cancelled"], default="New", later=True),
                      _field("Leave ID", "single line"), _field("Outcome", "single line"), _field("Cancel Outcome", "single line")],
              reports=[{"label": "To Approve", "columns": ["Employee", "Leave_Type", "From_Date", "To_Date"],
                        "conditions": [{"field": "Status", "comparator": "equal", "value": "New"}]}],
              acceptance_test="A request for Omar shows up under To Approve"),
        _item("pull", "P-004", "Employees come from People", "2 3", why="Nobody types them twice, and changes arrive every night",
              mode="sync", source_app="people", source_where="employee",
              target_app="creator", target_where=_EMPLOYEE, event="every night", function="sync_employees", connection="people_conn",
              match_by="People_ID", mapping=_map(People_ID="Zoho_ID", Full_Name="FirstName", Mail="EmailID", Department="Department")),
        _item("app_function", "P-005", "Reads the employees", "2 3", why="The code for P-004",
              app="creator", where="leave-desk", name="sync_employees",
              purpose="read the employees from People", runs_when="every night", connections=["people_conn"]),
        _item("app_workflow", "P-006", "Employees every night", "2 3", why="Starts P-004",
              app="creator", where=_EMPLOYEE, trigger="schedule", every="day", at="02:00",
              runs="sync_employees"),
        _item("command", "P-007", "An approved request becomes a leave", "6", why="People stays the place where leaves count",
              source_app="creator", source_where=_REQUEST,
              event="the request is approved", target_app="people", operation="add_leave", function="book_leave", connection="people_conn",
              store_id_in="Leave_ID", result_in="Outcome",
              mapping=_map(employee="Employee.People_ID", leave_type="Leave_Type", from_="From_Date", to="To_Date"),
              acceptance_test="An approved request is in People, once"),
        _item("app_function", "P-008", "Books the leave", "6", why="The code for P-007",
              app="creator", where="leave-desk", name="book_leave",
              purpose="add the leave in People", runs_when="a request is approved", connections=["people_conn"]),
        _item("app_workflow", "P-009", "Book approved leaves", "6", why="Starts P-007",
              app="creator", where=_REQUEST, trigger="create_or_edit",
              on_fields=["Status"], conditions=[_APPROVED], runs="book_leave"),
        _item("command", "P-010", "A leave can be cancelled", "7", why="One click instead of a visit to People",
              source_app="creator", source_where=_REQUEST, event="the button is clicked",
              target_app="people", operation="cancel_leave", function="cancel_leave", connection="people_conn", result_in="Cancel_Outcome",
              mapping=_map(leave="Leave_ID")),
        _item("app_function", "P-011", "Cancels the leave", "7", why="The code for P-010",
              app="creator", where="leave-desk", name="cancel_leave",
              purpose="cancel the leave in People", runs_when="the button is clicked", connections=["people_conn"]),
        _item("app_workflow", "P-012", "Cancel in People", "7", why="Starts P-010",
              app="creator", where=_REQUEST, trigger="button", label="Cancel leave",
              conditions=[{"field": "Leave_ID", "comparator": "not_empty"}], runs="cancel_leave"),
        _item("app_module", "P-013", "Check-ins", "8", why="The reception works in one app",
              app="creator", where=_CHECK_IN, label="Check In", plural="Check Ins",
              fields=[_field("Employee", "lookup", lookup_to=_EMPLOYEE, required=True), _field("Outcome", "single line")]),
        _item("command", "P-014", "Reception checks somebody in", "8", why="Attendance is in People without a login there",
              source_app="creator", source_where=_CHECK_IN, event="the form is sent",
              target_app="people", operation="check_in", function="check_in", connection="people_conn", result_in="Outcome",
              mapping=_map(email="Employee.Mail", time="=now")),
        _item("app_function", "P-015", "Checks somebody in", "8", why="The code for P-014",
              app="creator", where="leave-desk", name="check_in",
              purpose="check the employee in", runs_when="a check-in is saved", connections=["people_conn"]),
        _item("app_workflow", "P-016", "Check in", "8", why="Starts P-014",
              app="creator", where=_CHECK_IN, trigger="create", runs="check_in"),
    ],
    "questions": [],
    "out_of_scope": [{"unit_id": "brief:1", "reason": "the reason for the app, nothing to build", "nothing_asked": True}],
}  # fmt: skip


# ---------------------------------------------------------------- a custom module in Books

CONTRACTS_BRIEF = """\
- We keep our service contracts in a spreadsheet, and we want them in Zoho Books next to the invoices.
- A contract belongs to a customer, and opening the customer should show their contracts.
- When a contract is signed, its first invoice should be there as a draft with the customer, the start date and the fee.
- The invoice should show which contract it belongs to.
- The customer should show how their contract stands.
- When a contract ends early, its invoice should become void.
"""

_CONTRACT = "cm_contract"


def _contract_rule(id_: str, title: str, source: str, runs: str, *stage: str) -> dict:
    return _item("app_workflow", id_, title, source, why=f"Starts {runs}", app="books", where=_CONTRACT, trigger="create_or_edit", on_fields=["cf_stage"], runs=runs,
                 conditions=[{"field": "cf_stage", "comparator": "equal", "value": s} for s in stage])  # fmt: skip


def _contract_function(id_: str, title: str, source: str, name: str, purpose: str) -> dict:
    return _item("app_function", id_, title, source, why=f"The code that can {purpose}", app="books", where=_CONTRACT, name=name, purpose=purpose,
                 runs_when="the stage of a contract changes", connections=["books_conn"])  # fmt: skip


CONTRACTS = {
    "summary": "Contracts become a module of their own in Zoho Books, linked to customers and services. A signed contract makes its first "
    "invoice as a draft, the customer shows the stage of the contract, and a contract that ends voids its invoice.",
    "items": [
        _item("connection", "P-001", "Books talks to itself", "3", why="Functions in Books need it to change other records",
              service="Zoho Books", connection_name="Books", link_name="books_conn",
              scopes=[{"scope": "ZohoBooks.custommodules.ALL", "reason": "read and update contracts"},
                      {"scope": "ZohoBooks.invoices.CREATE", "reason": "make and void invoices"},
                      {"scope": "ZohoBooks.contacts.UPDATE", "reason": "show the stage on the customer"}]),
        _item("app_module", "P-002", "Contracts", "1 2", why="Contracts next to the invoices, in the app that the office already uses",
              app="books", where=_CONTRACT, label="Contract", plural="Contracts", record_name="Contract No.",
              fields=[_field("Customer", "lookup", lookup_to="contact", related_list="Contracts", required=True),
                      _field("Stage", "dropdown", options=["Draft", "Signed", "Ended"], default="Draft", required=True),
                      _field("Service", "lookup", lookup_to="item", required=True),
                      _field("Fee", "amount", required=True), _field("Starts On", "date"), _field("Invoice ID", "string"),
                      _field("Invoice Result", "string"), _field("Customer Result", "string"), _field("End Result", "string")],
              acceptance_test="A contract made for Acme is listed when you open Acme"),
        _item("app_field", "P-003", "Contract on the invoice", "4", why="Whoever sees the invoice finds the contract",
              app="books", where="invoice", label="Contract No", data_type="string",
              acceptance_test="The invoice shows the number of its contract"),
        _item("app_field", "P-004", "Contract stage on the customer", "5", why="Everybody sees how things stand without looking for the contract",
              app="books", where="contact", label="Contract Stage", data_type="string",
              acceptance_test="Open a customer: the stage of the contract is there"),
        _item("integration", "P-005", "A signed contract makes an invoice", "3 4", why="No invoice is forgotten or typed twice",
              source_app="books", source_where=_CONTRACT, event="a contract is signed",
              target_app="books", target_where="invoice", function="sign_contract", connection="books_conn", store_id_in="cf_invoice_id",
              result_in="cf_invoice_result", mapping=_map(customer_id="cf_customer", date="cf_starts_on", cf_contract_no="record_name"),
              lines={"target": "line_items", "mapping": _map(item_id="cf_service", description="record_name", rate="cf_fee", quantity="=1")},
              acceptance_test="Signing a contract makes one draft invoice, with its number on it"),
        _contract_function("P-006", "Makes the invoice", "3", "sign_contract", "make the first invoice of a contract"),
        _contract_rule("P-007", "Signed contracts", "3", "sign_contract", "Signed"),
        _item("integration", "P-008", "The customer shows the stage", "5", why="It is always the stage of today",
              source_app="books", source_where=_CONTRACT, event="the stage changes",
              target_app="books", target_where="contact", action="update", function="show_stage", connection="books_conn", store_id_in="cf_customer",
              result_in="cf_customer_result", mapping=_map(cf_contract_stage="cf_stage"), acceptance_test="The customer shows Signed after signing"),
        _contract_function("P-009", "Writes the stage on the customer", "5", "show_stage", "show the stage of a contract on its customer"),
        _contract_rule("P-010", "Stage of a contract", "5", "show_stage"),
        _item("command", "P-011", "An ended contract voids its invoice", "6", why="Nobody asks for money that is not owed",
              source_app="books", source_where=_CONTRACT, event="a contract ends",
              target_app="books", operation="void_invoice", function="end_contract", connection="books_conn", result_in="cf_end_result",
              mapping=_map(record="cf_invoice_id"), acceptance_test="Ending a contract voids its invoice, and only that one"),
        _contract_function("P-012", "Voids the invoice", "6", "end_contract", "void the invoice of a contract that ended"),
        _contract_rule("P-013", "Ended contracts", "6", "end_contract", "Ended"),
    ],
    "questions": [],
    "out_of_scope": [],
}  # fmt: skip
