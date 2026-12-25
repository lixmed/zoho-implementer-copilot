"""Commands to another app: a leave in People, a voided invoice in Books. What the code does is
tried in memory, with the answers that Zoho's docs show."""

import pytest
from app_world import connection, function, item, lookup, rows, rule, world
from mini_deluge import Date, FakeRest, Form, Moment, Record, deluge, run

from copilot.apps import commands, profiles

OK_LEAVE = {"response": {"result": {"pkId": "3000000248001", "message": "Successfully Added"}, "status": 0}}  # fmt: skip
TYPES = {"response": {"status": 0, "result": [{"Name": "Annual", "Id": 3000000030001}, {"Name": "Sick", "Id": 3000000030002}]}}  # fmt: skip
ADD, KINDS = "/leave/insertRecord", "/leave/getLeaveTypeDetails"


def setups():
    desk = {
        "Request": rows(
            ("Employee", "lookup", lookup("Employee")), ("Leave_Type", "dropdown"), ("From_Date", "date"), ("To_Date", "date"),
            ("Status", "dropdown", {"choices": ["New", "Approved"]}), ("Leave_ID", "single line"), ("Outcome", "single line"),
            ("Checked_In", "date-time"), ("Days", "number"), ("Mail", "email")),
        "Employee": rows(("Full_Name", "single line"), ("People_ID", "single line"), ("Mail", "email")),
    }  # fmt: skip
    return world(creator={"desk": desk}, books={}, people={"employee": []})


def leave(**change):
    base = {
        "source_app": "creator", "source_where": "desk/Request", "event": "the request is approved", "target_app": "people",
        "operation": "add_leave", "function": "book_leave", "connection": "people_conn", "store_id_in": "Leave_ID", "result_in": "Outcome",
        "mapping": [{"target": "employee", "source": "Employee.People_ID"}, {"target": "leave_type", "source": "Leave_Type"},
                    {"target": "from", "source": "From_Date"}, {"target": "to", "source": "To_Date"}],
    }  # fmt: skip
    return item("command", "P-005", **base | change)


def said(it, *items, level="error", of=None):
    base = [it, function(it.function, links=["people_conn"]), connection()]
    return [m for lv, m in commands.check(it, [*base, *items], of or setups()) if lv == level]


def request(**fields):
    base = {"ID": 7, "Employee": Record(People_ID="3000000020481", Full_Name="Omar"), "Leave_Type": "Annual", "Status": "Approved",
            "From_Date": Date(2027, 1, 7), "To_Date": Date(2027, 1, 8), "Leave_ID": "", "Outcome": "", "Mail": "omar@example.com",
            "Checked_In": Moment(2027, 1, 7, 9, 5, 0)}  # fmt: skip
    return Record(**{k: deluge(v) for k, v in (base | fields).items()})


def do(it, record, answers, *items, **zoho):
    """Runs the code of a command for one record of the form."""
    items = [it, function(it.function, links=["people_conn"]), connection(), *items]
    code = commands.generate(it, setups(), items)[it.function]
    rest = FakeRest(answers, **zoho)
    status, log = run(code, rest, Request=Form([record]), input=record, record_id=record.ID)
    return status, rest, log, code


# ---------------------------------------------------------------- a leave in People


def test_an_approved_request_becomes_a_leave():
    r = request()
    status, rest, _, code = do(leave(), r, {("GET", KINDS): TYPES, ("POST", ADD): OK_LEAVE}, rule("book_leave"))  # fmt: skip
    assert status == "done"
    call = rest.did(ADD)[0]
    assert deluge(call.parameters["inputData"]).toMap() == {
        "Employee_ID": "3000000020481", "Leavetype": "3000000030001", "From": "07-Jan-2027", "To": "08-Jan-2027"}  # fmt: skip
    assert call.url.startswith("https://people.zoho.com/") and call.connection == "people_conn"
    assert rest.did(KINDS)[0].query == {"userId": "3000000020481"}
    assert (r.Leave_ID, r.Outcome) == ("3000000248001", "done")
    assert code.startswith("void book_leave(int record_id)\n{")  # a workflow starts it with the id
    assert "own = Request[ID == record_id];" in code and "input." not in code


def test_running_it_twice_adds_one_leave():
    r = request()
    answers = {("GET", KINDS): TYPES, ("POST", ADD): OK_LEAVE}
    do(leave(), r, answers, rule("book_leave"))
    status, rest, _, _ = do(leave(), r, answers, rule("book_leave"))
    assert (status, rest.calls) == ("already done", [])


@pytest.mark.parametrize("change, wanted", [
    ({"From_Date": None}, "from is empty"),
    ({"Employee": Record(People_ID="")}, "employee is empty"),
    ({"Leave_Type": "Sabbatical"}, "leave_type: no match"),
    ({"Leave_Type": ""}, "leave_type: is empty"),
])  # fmt: skip
def test_nothing_is_sent_while_something_is_missing(change, wanted):
    r = request(**change)
    status, rest, _, _ = do(leave(), r, {("GET", KINDS): TYPES, ("POST", ADD): OK_LEAVE}, rule("book_leave"))  # fmt: skip
    assert (status, r.Outcome, rest.did(ADD)) == (wanted, wanted, [])


def test_a_refusal_is_kept_and_can_be_tried_again():
    r = request()
    no = {"response": {"message": "Error occurred", "status": 1, "errors": {"code": 7052, "message": {"From": "invalid"}}}}  # fmt: skip
    status, _, log, _ = do(leave(), r, {("GET", KINDS): TYPES, ("POST", ADD): no}, rule("book_leave"))  # fmt: skip
    assert (status, r.Outcome, r.Leave_ID) == ("refused", "refused", "")
    assert any("7052" in str(x) for x in log)
    status, *_ = do(leave(), r, {("GET", KINDS): TYPES, ("POST", ADD): OK_LEAVE}, rule("book_leave"))  # fmt: skip
    assert status == "done"


def test_the_code_checks_the_conditions_of_its_rule():
    only = {"field": "Status", "comparator": "equal", "value": "Approved"}
    r = request(Status="New")
    status, rest, _, _ = do(leave(), r, {}, rule("book_leave", conditions=[only]))
    assert (status, rest.calls, r.Outcome) == ("conditions not met", [], "")


def test_without_a_rule_in_the_plan_it_is_a_script_of_the_form():
    r = request()
    status, _, _, code = do(leave(), r, {("GET", KINDS): TYPES, ("POST", ADD): OK_LEAVE})
    assert status == "done" and r.Leave_ID == "3000000248001"
    assert not code.startswith("void") and "input.From_Date" in code
    assert "own = Request[ID == input.ID];" in code and "own.Leave_ID = target_id;" in code


def test_a_leave_can_be_cancelled_by_its_id():
    gone = {"data": {"id": 3000000248001}, "message": "Record(s) cancelled successfully.", "status": "success"}  # fmt: skip
    it = leave(operation="cancel_leave", function="cancel", store_id_in=None, mapping=[{"target": "leave", "source": "Leave_ID"}])  # fmt: skip
    status, rest, _, _ = do(it, request(Leave_ID="3000000248001"), {("PATCH", "/leave-tracker/leaves/3000000248001"): gone})  # fmt: skip
    assert (status, len(rest.calls), rest.calls[0].body) == ("done", 1, None)
    # the plan itself fills that field with an id of People, so there is nothing to warn about
    assert not [
        m
        for m in said(it, leave().model_copy(update={"id": "P-006"}), level="warning")
        if "must hold it" in m
    ]
    assert [m for m in said(it, level="warning") if "'leave' is the id that add_leave gave: 'Leave_ID' must hold it" in m]  # fmt: skip


def test_checking_in_says_only_that_it_was_sent():
    it = leave(operation="check_in", function="check_in", store_id_in=None,
               mapping=[{"target": "email", "source": "Mail"}, {"target": "time", "constant": "now"}])  # fmt: skip
    now = Moment(2027, 1, 7, 9, 5, 30)
    r = request()
    status, rest, _, _ = do(it, r, {("POST", "/people/api/attendance"): {}}, currenttime=now)
    assert (status, r.Outcome) == ("sent", "sent")
    assert rest.calls[0].query == {"dateFormat": "dd/MM/yyyy HH:mm:ss", "emailId": "omar@example.com", "checkIn": "07/01/2027 09:05:30"}  # fmt: skip
    status, rest, _, _ = do(it, r, {}, currenttime=now)
    assert (status, rest.calls) == ("already done", [])
    from_field = it.model_copy(update={"mapping": [it.mapping[0], it.mapping[1].model_copy(update={"constant": None, "source": "Checked_In"})]})  # fmt: skip
    _, rest, _, _ = do(from_field, request(), {("POST", "/people/api/attendance"): {}})
    assert rest.calls[0].query["checkIn"] == "07/01/2027 09:05:00"


# ---------------------------------------------------------------- Books


def test_a_record_in_creator_voids_an_invoice():
    it = leave(operation="void_invoice", target_app="books", function="void_it", connection="books_conn", store_id_in=None,
               mapping=[{"target": "record", "source": "Leave_ID"}])  # fmt: skip
    items = [it, function("void_it", links=["books_conn"]), connection("books_conn", "ZohoBooks.invoices.CREATE")]  # fmt: skip
    code = commands.generate(it, setups(), items)["void_it"]
    r = request(Leave_ID="46000000012845")
    rest = FakeRest({("POST", "/books/v3/invoices/46000000012845/status/void"): {"code": 0, "message": "voided"}})  # fmt: skip
    status, _ = run(code, rest, Request=Form([r]), input=r)
    assert (status, rest.calls[0].query) == ("done", {"organization_id": "600001"})


# ---------------------------------------------------------------- what the checks say


@pytest.mark.parametrize("change, wanted", [
    ({"operation": "approve_leave"}, "this tool knows no operation 'approve_leave' in Zoho People (it knows add_leave, cancel_leave, check_in, check_out)"),
    ({"target_app": "desk"}, "it knows none for that app"),
    ({"mapping": [{"target": "employee", "source": "Employee.People_ID"}]}, "'add_leave' needs 'from': first day"),
    ({"store_id_in": None}, "running it twice would do it twice: name a text field in `store_id_in`"),
    ({"operation": "check_in", "mapping": []}, "'check_in' gives no id, so store_id_in can't be used: use result_in"),
    ({"operation": "check_in", "mapping": [], "store_id_in": None, "result_in": None}, "name a text field in `result_in`"),
    ({"connection": None}, "code in Zoho Creator needs a connection to Zoho People"),
    ({"store_id_in": "Nope"}, "store_id_in: 'Nope' does not exist on 'desk/Request'"),
])  # fmt: skip
def test_a_wrong_command_is_refused(change, wanted):
    assert any(wanted in m for m in said(leave(**change))), said(leave(**change))


def test_values_are_compared_with_what_the_operation_takes():
    def with_(**m):
        base = {"employee": "Employee.People_ID", "leave_type": "Leave_Type", "from": "From_Date", "to": "To_Date"} | m  # fmt: skip
        return leave(mapping=[{"target": k, "source": v} for k, v in base.items()])

    assert said(with_()) == []
    assert "'Employee' is an id in Zoho Creator, but 'employee' is the record id of the employee, which People calls Zoho_ID" in said(with_(employee="Employee"))[0]  # fmt: skip
    assert said(with_(**{"from": "Days"})) == ["'Days' is a number, but 'from' needs a date"]
    assert said(with_(reason="Mail")) == ["'add_leave' takes no 'reason' (it takes employee, leave_type, from, to)"]  # fmt: skip
    assert said(with_(to="Nope")) == ["source field 'Nope' does not exist on 'desk/Request'"]
    warned = said(with_(), level="warning")
    assert any("may start an approval" in m for m in warned) and any("expects whole days" in m for m in warned)  # fmt: skip


def test_the_connection_needs_the_permissions_of_the_call():
    it = leave()
    out = commands.check(it, [it, function("book_leave", links=["people_conn"]), connection("people_conn", "ZOHOPEOPLE.forms.READ")], setups())  # fmt: skip
    assert ("warning", "connection 'people_conn' also needs ZOHOPEOPLE.forms.CREATE, ZOHOPEOPLE.leave.READ") in out  # fmt: skip


def test_no_operation_deletes_and_each_names_its_page():
    for app, p in profiles.built_in().items():
        for name, op in p.operations.items():
            assert op.docs.startswith("https://www.zoho.com/") and op.scope, (app, name)
            assert not any(w in f"{name} {op.path}" for w in ("delete", "email", "remind", "approve", "invite")), name  # fmt: skip
