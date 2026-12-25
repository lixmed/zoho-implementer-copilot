"""A whole Creator app that reads from People and tells People what to do, played from its file: a
night, a request, an approval, a cancelled leave, a check-in."""

from types import SimpleNamespace

import pytest
from creator_player import PlayedApp
from mini_deluge import Date, Moment, deluge
from test_app_plans import drafted, project  # noqa: F401 (fixtures)

from copilot.apps import creator_file
from copilot.planner import store

URL = "https://people.zoho.com/people/api/"


class People:
    """Zoho People in memory: the calls that its docs show, and what they answer."""

    def __init__(self):
        self.staff = [
            {"Zoho_ID": "3000000020481", "FirstName": "Omar", "EmailID": "omar@example.com", "Department": "Sales"},
            {"Zoho_ID": "3000000020482", "FirstName": "Lina", "EmailID": "lina@example.com", "Department": "Office"},
        ]  # fmt: skip
        self.leaves, self.checked_in, self.closed = {}, [], False
        self.people = SimpleNamespace(getRecords=self._records)
        self.currenttime = Moment(2027, 1, 7, 8, 55, 0)

    def _records(self, form, at, count, where):
        assert (form, where) == ("employee", {})
        return deluge(self.staff[at - 1 : at - 1 + count])

    def invokeurl(self, url, type, connection, parameters=None):  # noqa: A002
        assert connection == "people_conn"
        path, _, query = url.removeprefix(URL).partition("?")
        if self.closed:
            return deluge({"response": {"status": 1, "errors": {"code": 7011, "message": "try later"}}})  # fmt: skip
        if (type, path) == ("GET", "leave/getLeaveTypeDetails"):
            kinds = [{"Name": "Annual", "Id": 41}, {"Name": "Sick", "Id": 42}]
            return deluge({"response": {"status": 0, "result": kinds}})
        if (type, path) == ("POST", "forms/json/leave/insertRecord"):
            new = str(3000000248001 + len(self.leaves))
            self.leaves[new] = dict(deluge(parameters["inputData"]).toMap())
            return deluge({"response": {"status": 0, "result": {"pkId": new, "message": "Successfully Added"}}})  # fmt: skip
        if type == "PATCH" and path.startswith("v3/leave-tracker/leaves/"):
            self.leaves[path.split("/")[-1]]["cancelled"] = True
            return deluge({"status": "success"})
        if (type, path) == ("POST", "attendance"):
            self.checked_in.append(query)
            return deluge([{"msg": "done"}])
        raise AssertionError(f"no answer for {type} {path}")


@pytest.fixture
def desk(drafted):  # noqa: F811
    text = creator_file.of_plan(drafted, store.load_plan(drafted))["leave-desk"].text
    app = PlayedApp(text, People())
    app.night()
    assert app.forms["Employee"].rows == []  # the schedule comes switched off
    app.switch_on("Employees every night")
    app.night()
    return app


def omar(app):
    return next(r for r in app.forms["Employee"].rows if r.Full_Name == "Omar")


def ask(app, **more):
    return app.submit("Leave_Request", Employee=omar(app), Leave_Type="Annual", From_Date=Date(2027, 2, 1), To_Date=Date(2027, 2, 3), **more)  # fmt: skip


def test_the_employees_are_there_after_a_night_and_only_once(desk):
    assert [(r.Full_Name, r.People_ID, r.Mail) for r in desk.forms["Employee"].rows] == [
        ("Omar", "3000000020481", "omar@example.com"), ("Lina", "3000000020482", "lina@example.com")]  # fmt: skip
    desk.zoho.staff[1]["Department"] = "Sales"
    desk.zoho.staff.append({"Zoho_ID": "9", "FirstName": "Sami", "EmailID": "s@example.com", "Department": "Office"})  # fmt: skip
    desk.night()
    assert [(r.Full_Name, r.Department) for r in desk.forms["Employee"].rows] == [
        ("Omar", "Sales"), ("Lina", "Sales"), ("Sami", "Office")]  # fmt: skip
    assert desk.ran[-1] == ("sync_employees", "new: 1, updated: 2")


def test_a_request_waits_and_becomes_a_leave_when_it_is_approved(desk):
    r = ask(desk)
    assert r.Status == "New" and desk.rows("To_Approve") == [r]
    assert desk.zoho.leaves == {} and desk.ran[-1] == ("book_leave", "conditions not met")
    desk.edit("Leave_Request", r, Status="Approved")
    assert desk.zoho.leaves == {
        "3000000248001": {"Employee_ID": "3000000020481", "Leavetype": "41", "From": "01-Feb-2027", "To": "03-Feb-2027"}}  # fmt: skip
    assert (r.Leave_ID, r.Outcome) == ("3000000248001", "done")
    assert desk.rows("To_Approve") == []


def test_later_changes_do_not_book_it_again(desk):
    r = ask(desk)
    desk.edit("Leave_Request", r, Status="Approved")
    before = len(desk.ran)
    desk.edit("Leave_Request", r, Reason="a wedding")  # the status is what it was
    assert len(desk.ran) == before
    desk.edit("Leave_Request", r, Status="New")
    desk.edit("Leave_Request", r, Status="Approved")
    assert len(desk.zoho.leaves) == 1 and desk.ran[-1] == ("book_leave", "already done")


def test_when_people_refuses_it_can_be_tried_again(desk):
    r = ask(desk)
    desk.zoho.closed = True
    desk.edit("Leave_Request", r, Status="Approved")
    assert (r.Leave_ID, r.Outcome) == (None, "leave_type: search failed")
    desk.zoho.closed = False
    desk.edit("Leave_Request", r, Status="New")
    desk.edit("Leave_Request", r, Status="Approved")
    assert (r.Leave_ID, r.Outcome) == ("3000000248001", "done")


def test_the_button_is_there_for_booked_leaves_and_cancels_them(desk):
    r = ask(desk)
    assert desk.buttons("All_Leave_Requests", r) == []
    desk.edit("Leave_Request", r, Status="Approved")
    desk.click("All_Leave_Requests", "Cancel leave", r)
    assert desk.zoho.leaves[r.Leave_ID]["cancelled"] and r.Cancel_Outcome == "done"


def test_the_reception_checks_somebody_in_once(desk):
    r = desk.submit("Check_In", Employee=omar(desk))
    assert r.Outcome == "sent"
    (query,) = desk.zoho.checked_in
    assert "emailId=omar%40example.com" in query and "checkIn=07%2F01%2F2027+08%3A55%3A00" in query
    desk.edit("Check_In", r, Employee=omar(desk))
    assert len(desk.zoho.checked_in) == 1


def test_nobody_approves_while_asking_or_types_over_what_the_code_wrote(desk):
    for typed in ({"Status": "Approved"}, {"Leave_ID": "3000000248001"}, {"Outcome": "done"}):
        with pytest.raises(AssertionError, match="does not let anybody"):
            ask(desk, **typed)
    request = ask(desk)
    assert (request.Status, desk.zoho.leaves) == ("New", {})
    with pytest.raises(AssertionError, match="does not let anybody"):
        desk.edit("Leave_Request", request, Leave_ID="3000000248001")
    desk.edit("Leave_Request", request, Status="Approved")
    assert request.Leave_ID in desk.zoho.leaves
