"""Records of another app in a Creator app: read by a schedule, or while somebody fills in a form."""

from types import SimpleNamespace

import pytest
from app_world import connection, function, item, lookup, rows, rule, world
from mini_deluge import Date, FakeModules, FakeRest, Form, Record, deluge, run

from copilot.apps import pulls

STAFF = [
    {"Zoho_ID": "31", "FirstName": "Omar", "EmailID": "omar@example.com", "Dateofjoining": "03-Feb-2025", "Age": "41", "Employeestatus": "Active"},
    {"Zoho_ID": "32", "FirstName": "Lina", "EmailID": "lina@example.com", "Dateofjoining": "", "Age": "", "Employeestatus": "Resigned"},
]  # fmt: skip
MAPPING = [{"target": "People_ID", "source": "Zoho_ID"}, {"target": "Full_Name", "source": "FirstName"},
           {"target": "Mail", "source": "EmailID"}, {"target": "Joined", "source": "Dateofjoining"},
           {"target": "Age", "source": "Age"}, {"target": "Active", "source": "Employeestatus"}]  # fmt: skip


def setups(**more):
    desk = {"Employee": rows(("People_ID", "single line"), ("Full_Name", "single line", {"mandatory": True}), ("Mail", "email"), ("Joined", "date"),
                             ("Age", "number"), ("Active", "single line"), ("Boss", "lookup", lookup("Employee")), ("Skills", "multi select")),
            "Request": rows(("Mail", "email"), ("Full_Name", "single line"), ("Joined", "date"), ("Phone", "phone"))}  # fmt: skip
    staff = {"employee": rows(("FirstName", "Text"), ("EmailID", "Email_ID"), ("Dateofjoining", "Date"), ("Age", "Number"), ("Employeestatus", "Picklist"))}  # fmt: skip
    clients = {"Contacts": {"Full_Name": {"data_type": "text"}, "Email": {"data_type": "email"}, "Date_of_Birth": {"data_type": "date"},
                            "Account_Name": {"data_type": "lookup", "lookup_module": "Accounts"}, "Phone": {"data_type": "phone"}},
               "Accounts": {"Account_Name": {"data_type": "text"}}}  # fmt: skip
    return world(creator={"desk": desk}, people=staff, books={}, **clients)


def pull(**change):
    base = {"mode": "sync", "source_app": "people", "source_where": "employee", "target_app": "creator", "target_where": "desk/Employee",
            "event": "every night", "function": "read_staff", "mapping": MAPPING, "match_by": "People_ID", "max_records": 400}  # fmt: skip
    return item("pull", "P-003", **base | change)


def typed(**change):
    return pull(**{"mode": "fill", "target_where": "desk/Request", "function": "fill_in", "match_by": "Mail", "event": "the mail is typed in",
                   "mapping": [{"target": "Mail", "source": "EmailID"}, {"target": "Full_Name", "source": "FirstName"},
                               {"target": "Joined", "source": "Dateofjoining"}]} | change)  # fmt: skip


def said(it, level="error", links=(), of=None, *items):
    return [m for lv, m in pulls.check(it, [it, function(it.function, links=links), *items], of or setups()) if lv == level]  # fmt: skip


class People:
    """zoho.people.getRecords as its docs show it: from a position on, 200 at most."""

    def __init__(self, staff, broken_at=None):
        self.staff, self.calls, self.broken_at = staff, [], broken_at

    def getRecords(self, form, at, count, where=None):  # noqa: N802
        self.calls.append((form, at, count, dict(where or {})))
        if self.broken_at == at:
            return deluge({"message": "You are not allowed", "code": 7218})
        found = self.staff
        if where:
            found = [r for r in found if r[where["searchField"]].lower() == where["searchText"].lower()]  # fmt: skip
        return deluge(found[at - 1 : at - 1 + count])


def employees(*records):
    return Form(records, required=["Full_Name"], unique=["People_ID"], Joined="date", Age="number", Mail="text", People_ID="text")  # fmt: skip


def sync(form, people, it=None):
    code = pulls.generate(it or pull(), setups())["read_staff"]
    return *run(code, SimpleNamespace(people=people), Employee=form), code


# ---------------------------------------------------------------- every night


def test_employees_become_records_and_are_found_again():
    form, people = employees(), People(STAFF)
    status, _, code = sync(form, people)
    assert status == "new: 2, updated: 0"
    omar, lina = form.rows
    assert (omar.People_ID, omar.Full_Name, omar.Joined, omar.Age) == ("31", "Omar", Date(2025, 2, 3), 41)  # fmt: skip
    assert (lina.Joined, lina.Age) == (None, None)  # an empty value is not a wrong date
    assert people.calls == [("employee", 1, 200, {})]  # fewer than 200: there is no second page
    assert code.startswith("void read_staff()\n{") and "conn" not in code

    changed = [STAFF[0] | {"FirstName": "Omar H."}, STAFF[1]]
    assert sync(form, People(changed))[0] == "new: 0, updated: 2"
    assert [r.Full_Name for r in form.rows] == ["Omar H.", "Lina"]


def test_all_pages_are_read_and_the_rest_is_reported():
    many = [{"Zoho_ID": str(i), "FirstName": f"N{i}", "EmailID": "", "Dateofjoining": "", "Age": "", "Employeestatus": ""} for i in range(1, 451)]  # fmt: skip
    form, people = employees(), People(many)
    assert (
        sync(form, people)[0]
        == "new: 400, updated: 0, more than 400 records: the rest was not read"
    )
    assert [c[1] for c in people.calls] == [1, 201]
    form = employees()
    assert sync(form, People(many), pull(max_records=600))[0] == "new: 450, updated: 0"
    assert len(form.rows) == 450


def test_a_refused_call_is_not_an_empty_list():
    form = employees(Record(ID=1, People_ID="31", Full_Name="Omar"))
    status, log, _ = sync(form, People(STAFF, broken_at=1))
    assert status == "new: 0, updated: 0, then stopped: the answer was not understood"
    assert len(form.rows) == 1


def test_one_bad_record_does_not_stop_the_others():
    form = employees()
    status, *_ = sync(form, People([STAFF[0] | {"FirstName": ""}, STAFF[1]]))
    assert status == "new: 1, updated: 0, could not be saved: 1"
    assert [r.Full_Name for r in form.rows] == ["Lina"]


def test_only_the_records_that_are_wanted():
    only = [{"field": "Employeestatus", "comparator": "equal", "value": "Active"}]
    form = employees()
    assert sync(form, People(STAFF), pull(only=only))[0] == "new: 1, updated: 0"
    assert any("stays in the app as it was" in m for m in said(pull(only=only), "warning"))


def test_crm_contacts_come_by_page_number():
    it = pull(source_app="crm", source_where="Contacts", mapping=[
        {"target": "People_ID", "source": "id"}, {"target": "Full_Name", "source": "Full_Name"},
        {"target": "Active", "source": "Account_Name.name"}, {"target": "Joined", "source": "Date_of_Birth"}])  # fmt: skip
    assert said(it) == []
    seen = []

    def get_records(module, page, count):
        seen.append((module, page, count))
        return deluge([{"id": "9", "Full_Name": "Sara", "Account_Name": {"id": "4", "name": "Acme"}, "Date_of_Birth": "1990-05-01"}])  # fmt: skip

    form = employees()
    code = pulls.generate(it, setups())["read_staff"]
    assert run(code, SimpleNamespace(crm=SimpleNamespace(getRecords=get_records)), Employee=form)[0] == "new: 1, updated: 0"  # fmt: skip
    assert (form.rows[0].Active, form.rows[0].Joined) == ("Acme", Date(1990, 5, 1))
    assert seen == [("Contacts", 1, 200)] and "starts = {1, 2};" in code


def test_books_customers_are_read_through_the_api():
    it = pull(source_app="books", source_where="contact", connection="books_conn", mapping=[
        {"target": "People_ID", "source": "contact_id"}, {"target": "Full_Name", "source": "contact_name"}])  # fmt: skip
    links = [connection("books_conn", "ZohoBooks.contacts.READ")]
    assert said(it, "error", ["books_conn"], None, *links) == []
    assert not any("also needs" in m for m in said(it, "warning", ["books_conn"], None, *links))
    form = employees()
    rest = FakeRest({("GET", "/books/v3/contacts"): {"code": 0, "contacts": [{"contact_id": "5", "contact_name": "Acme"}]}})  # fmt: skip
    assert run(pulls.generate(it, setups(), [it])["read_staff"], rest, Employee=form)[0] == "new: 1, updated: 0"  # fmt: skip
    assert rest.calls[0].query == {"per_page": "200", "page": "1", "organization_id": "600001"}
    # a refusal has no list at all
    no = FakeRest(
        {("GET", "/books/v3/contacts"): {"code": 57, "message": "You are not authorized"}}
    )
    status, log = run(pulls.generate(it, setups(), [it])["read_staff"], no, Employee=form)
    assert status == "new: 0, updated: 0, then stopped: not read" and any("57" in str(x) for x in log)  # fmt: skip


# ---------------------------------------------------------------- while the form is filled in


def test_a_typed_mail_address_fills_in_the_rest():
    code = pulls.generate(typed(), setups())["fill_in"]
    form = Record(Mail=" omar@example.com ", Full_Name="", Joined=None)
    status, log = run(code, SimpleNamespace(people=People(STAFF)), input=form)
    assert (status, form.Full_Name, form.Joined) == ("ok", "Omar", Date(2025, 2, 3))
    assert not code.startswith("void") and not any(isinstance(x, tuple) for x in log)


def test_somebody_unknown_leaves_nothing_of_the_one_before():
    code = pulls.generate(typed(), setups())["fill_in"]
    form = Record(Mail="nobody@example.com", Full_Name="Omar", Joined=Date(2025, 2, 3))
    status, log = run(code, SimpleNamespace(people=People(STAFF)), input=form)
    assert (status, form.Full_Name, form.Joined) == ("no match", "", None)
    assert ("alert", "Zoho People: no match") in log
    status, log = run(code, SimpleNamespace(people=People(STAFF)), input=Record(Mail="", Full_Name="", Joined=None))  # fmt: skip
    assert status == "nothing typed in" and not any(isinstance(x, tuple) for x in log)


def test_crm_is_searched_without_a_connection():
    it = typed(source_app="crm", source_where="Contacts", mapping=[
        {"target": "Mail", "source": "Email"}, {"target": "Phone", "source": "Phone"}])  # fmt: skip
    code = pulls.generate(it, setups())["fill_in"]
    form = Record(Mail="sara@example.com", Phone="")
    crm = FakeModules(Contacts=[{"id": "9", "Email": "sara@example.com", "Phone": "+20100"}])
    assert run(code, crm, input=form)[0] == "ok" and form.Phone == "+20100"


# ---------------------------------------------------------------- checks


@pytest.mark.parametrize("change, wanted", [
    ({"target_app": "books", "target_where": "contact"}, "records can only be read into a Creator app"),
    ({"source_app": "creator", "source_where": "desk/Request"}, "with a lookup field: no copy is needed"),
    ({"source_app": "desk", "source_where": "contacts"}, "how to read all records of Zoho Desk is not known"),
    ({"match_by": "Nope"}, "match_by 'Nope' must be filled from a source field"),
    ({"mapping": [*MAPPING, {"target": "Boss", "source": "FirstName"}]}, "'Boss' is a lookup, which needs the ID of a record in this app"),
    ({"mapping": [*MAPPING, {"target": "Skills", "source": "FirstName"}]}, "'Skills' takes several values"),
    ({"mapping": [*MAPPING, {"target": "ID", "source": "Zoho_ID"}]}, "Creator gives every record its ID"),
    ({"mapping": [*MAPPING, {"target": "Nope", "source": "FirstName"}]}, "target field 'Nope' does not exist on 'desk/Employee'"),
    ({"mapping": [MAPPING[0]]}, "'desk/Employee' requires 'Full_Name', which the mapping does not fill"),
    ({"mapping": [*MAPPING[:2], {"target": "Mail", "source": "Nope"}]}, "source field 'Nope' does not exist on 'employee'"),
    ({"only": [{"field": "Dateofjoining", "comparator": "greater_than", "value": "soon"}]}, "that is not a date like 2026-12-31"),
])  # fmt: skip
def test_a_wrong_read_is_refused(change, wanted):
    assert any(wanted in m for m in said(pull(**change))), said(pull(**change))


def test_good_reads_pass_with_what_to_know():
    assert said(pull()) == [] and said(typed()) == []
    notes = " | ".join(said(pull(max_records=1000), "warning"))
    assert "a record without Full_Name can't be saved" in notes
    assert "Creator allows 5000 to 50000" in notes
    assert "a copy of these fields of 'employee': Zoho_ID, FirstName, EmailID" in notes
    by_mail = said(pull(match_by="Mail"), "warning")
    assert any("records are matched by 'EmailID'. If it changes, a second record is made: 'Zoho_ID' never does" in m for m in by_mail)  # fmt: skip


def test_the_rule_has_to_fit_the_mode():
    from copilot.apps import design

    def of(it, **r):
        return [m for lv, m in design.check(rule(it.function, **r), [it, function(it.function)], setups()) if lv == "error"]  # fmt: skip

    assert of(pull(), where="desk/Employee", trigger="schedule", every="day", at="05:00") == []
    assert of(typed(), trigger="field_input", on_fields=["Mail"]) == []
    assert "is started by schedule, not by edit" in of(pull(), where="desk/Employee")[0]
    assert "fills in the form when 'Mail' is typed, but the rule watches 'Phone'" in of(typed(), trigger="field_input", on_fields=["Phone"])[0]  # fmt: skip
