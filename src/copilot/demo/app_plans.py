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
        _item("connection", "P-001", "Connection to Zoho People", "6", service="Zoho People", connection_name="People", link_name="people_conn",
              scopes=[{"scope": "ZOHOPEOPLE.forms.READ", "reason": "read the employees"},
                      {"scope": "ZOHOPEOPLE.leave.READ", "reason": "the ids of the leave types"},
                      {"scope": "ZOHOPEOPLE.leave.UPDATE", "reason": "cancel a leave"},
                      {"scope": "ZOHOPEOPLE.attendance.ALL", "reason": "check colleagues in"}]),
        _item("app_module", "P-002", "Employees in the app", "2 3", app="creator", where=_EMPLOYEE, label="Employee", plural="Employees",
              app_label="Leave Desk", time_zone="Africa/Cairo", acceptance_test="After the first night every active employee is in the list",
              fields=[_field("Full Name", "single line", required=True), _field("People ID", "single line", unique=True, max_length=50),
                      _field("Mail", "email"), _field("Department", "single line")]),
        _item("app_module", "P-003", "Leave requests", "4 5", app="creator", where=_REQUEST, label="Leave Request", plural="Leave Requests",
              fields=[_field("Employee", "lookup", lookup_to=_EMPLOYEE, lookup_shows=["Full_Name", "Department"], required=True),
                      _field("Leave Type", "dropdown", options=["Annual", "Sick"], required=True),
                      _field("From Date", "date", required=True), _field("To Date", "date", required=True), _field("Reason", "multi line"),
                      _field("Status", "dropdown", options=["New", "Approved", "Rejected", "Cancelled"], default="New"),
                      _field("Leave ID", "single line"), _field("Outcome", "single line"), _field("Cancel Outcome", "single line")],
              reports=[{"label": "To Approve", "columns": ["Employee", "Leave_Type", "From_Date", "To_Date"],
                        "conditions": [{"field": "Status", "comparator": "equal", "value": "New"}]}],
              acceptance_test="A request for Omar shows up under To Approve"),
        _item("pull", "P-004", "Employees come from People", "2 3", mode="sync", source_app="people", source_where="employee",
              target_app="creator", target_where=_EMPLOYEE, event="every night", function="sync_employees", connection="people_conn",
              match_by="People_ID", mapping=_map(People_ID="Zoho_ID", Full_Name="FirstName", Mail="EmailID", Department="Department")),
        _item("app_function", "P-005", "Reads the employees", "2 3", app="creator", where="leave-desk", name="sync_employees",
              purpose="read the employees from People", runs_when="every night", connections=["people_conn"]),
        _item("app_workflow", "P-006", "Employees every night", "2 3", app="creator", where=_EMPLOYEE, trigger="schedule", every="day", at="02:00",
              runs="sync_employees"),
        _item("command", "P-007", "An approved request becomes a leave", "6", source_app="creator", source_where=_REQUEST,
              event="the request is approved", target_app="people", operation="add_leave", function="book_leave", connection="people_conn",
              store_id_in="Leave_ID", result_in="Outcome",
              mapping=_map(employee="Employee.People_ID", leave_type="Leave_Type", from_="From_Date", to="To_Date"),
              acceptance_test="An approved request is in People, once"),
        _item("app_function", "P-008", "Books the leave", "6", app="creator", where="leave-desk", name="book_leave",
              purpose="add the leave in People", runs_when="a request is approved", connections=["people_conn"]),
        _item("app_workflow", "P-009", "Book approved leaves", "6", app="creator", where=_REQUEST, trigger="create_or_edit",
              on_fields=["Status"], conditions=[_APPROVED], runs="book_leave"),
        _item("command", "P-010", "A leave can be cancelled", "7", source_app="creator", source_where=_REQUEST, event="the button is clicked",
              target_app="people", operation="cancel_leave", function="cancel_leave", connection="people_conn", result_in="Cancel_Outcome",
              mapping=_map(leave="Leave_ID")),
        _item("app_function", "P-011", "Cancels the leave", "7", app="creator", where="leave-desk", name="cancel_leave",
              purpose="cancel the leave in People", runs_when="the button is clicked", connections=["people_conn"]),
        _item("app_workflow", "P-012", "Cancel in People", "7", app="creator", where=_REQUEST, trigger="button", label="Cancel leave",
              conditions=[{"field": "Leave_ID", "comparator": "not_empty"}], runs="cancel_leave"),
        _item("app_module", "P-013", "Check-ins", "8", app="creator", where=_CHECK_IN, label="Check In", plural="Check Ins",
              fields=[_field("Employee", "lookup", lookup_to=_EMPLOYEE, required=True), _field("Outcome", "single line")]),
        _item("command", "P-014", "Reception checks somebody in", "8", source_app="creator", source_where=_CHECK_IN, event="the form is sent",
              target_app="people", operation="check_in", function="check_in", connection="people_conn", result_in="Outcome",
              mapping=_map(email="Employee.Mail", time="=now")),
        _item("app_function", "P-015", "Checks somebody in", "8", app="creator", where="leave-desk", name="check_in",
              purpose="check the employee in", runs_when="a check-in is saved", connections=["people_conn"]),
        _item("app_workflow", "P-016", "Check in", "8", app="creator", where=_CHECK_IN, trigger="create", runs="check_in"),
    ],
    "questions": [],
    "out_of_scope": [{"unit_id": "brief:1", "reason": "the reason for the app, nothing to build", "nothing_asked": True}],
}  # fmt: skip
