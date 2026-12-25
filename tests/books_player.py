"""Plays what was built in Books: the scripts, fields and rules that the fake organization got
through the API, on records in memory. Shapes follow Zoho's API docs.

Whether a change through the API starts a rule again is not in the docs. Here it does, because that
is the case where a rule could run in circles.
"""

import json
import re
from types import SimpleNamespace

from mini_deluge import Map, deluge, run

LISTS = {"invoice": "invoices", "contact": "contacts", "item": "items"}


class PlayedBooks:
    def __init__(self, books, org: str = "600001"):
        self.built, self.org = books, org
        self.records: dict[str, dict[str, dict]] = {}  # module -> id -> values
        self.details: dict[str, dict] = {}  # what a person adds to a rule by hand
        self.ran: list[tuple] = []  # (function, what it said)
        self.ids = iter(range(7001, 8000))
        self.books = SimpleNamespace(createRecord=self._create, updateRecord=self._update)

    # ---------------------------------------------------------------- what people do in it

    def add(self, module: str, **values) -> str:
        new = str(next(self.ids))
        for f in self._fields(module):
            if f.get("is_mandatory"):
                assert values.get(f["api_name"], f.get("default_value")) not in (None, ""), f"{f['label']} is mandatory"  # fmt: skip
        empty = {f["api_name"]: f.get("default_value") or "" for f in self._fields(module)}
        self.records.setdefault(module, {})[new] = empty | values
        self._happened(module, new, {}, "add")
        return new

    def edit(self, module: str, record: str, **values) -> None:
        now = self.records[module][record]
        old = dict(now)
        now |= values
        self._happened(module, record, old, "edit")

    def switch_on(self, rule: str, fields: tuple[str, ...] = (), when: tuple[str, str] | None = None) -> None:  # fmt: skip
        """What the click list tells a person: watched fields and a condition, then Mark as Active."""
        next(w for w in self.built.workflows if w["workflow_name"] == rule)["is_active"] = True
        self.details[rule] = {"fields": fields, "when": when}

    # ---------------------------------------------------------------- rules and functions

    def _fields(self, module: str) -> list[dict]:
        return [f for f in self.built.fields.get(module, []) if f["is_active"]]

    def _happened(self, module: str, record: str, old: dict, event: str) -> None:
        assert len(self.ran) < 30, "the rules start each other for ever"
        for w in [w for w in self.built.workflows if w["entity"] == module and w["is_active"]]:
            more, now = self.details.get(w["workflow_name"], {}), self.records[module][record]
            if event not in w["rule_type"].split("_"):
                continue
            if event == "edit" and more.get("fields") and all(old[f] == now[f] for f in more["fields"]):  # fmt: skip
                continue
            if more.get("when") and now[more["when"][0]] != more["when"][1]:
                continue
            for action in w.get("instant_actions", []):
                self._run(action["action_id"], module, record)

    def _run(self, function: str, module: str, record: str) -> None:
        f = self.built.functions[function]
        given = {"organization": Map(organization_id=self.org), module: Map(module_record_id=deluge(record))}  # fmt: skip
        self.ran.append((f["function_name"], "started"))
        at = len(self.ran) - 1
        said, _ = run(f["script"], self, **given)
        self.ran[at] = (f["function_name"], said)

    # ---------------------------------------------------------------- the API and the tasks

    def invokeurl(self, url, type, connection, body=None, headers=None):  # noqa: A002
        path, _, query = url.split("/books/v3/", 1)[1].partition("?")
        assert (query, connection) == (f"organization_id={self.org}", "books_conn")
        if m := re.fullmatch(r"(cm_\w+)/(\d+)", path):
            row, names = self.records[m[1]][m[2]], {f["api_name"]: f["label"] for f in self._fields(m[1])}  # fmt: skip
            if type == "GET":
                fields = [{"api_name": k, "label": names[k], "value": v, "value_formatted": str(v)} for k, v in row.items() if k in names]  # fmt: skip
                return deluge({"code": 0, "module_record": {"module_record_id": m[2], "record_name": row["record_name"], "module_fields": fields}})  # fmt: skip
            values = json.loads(body)
            assert type == "PUT" and "record_name" in values
            assert set(values) <= {"record_name", *names}, f"no such field: {values}"
            self.edit(m[1], m[2], **values)
            return deluge({"code": 0, "module_record": [{"module_record_id": m[2]} | row]})
        if (m := re.fullmatch(r"invoices/(\d+)/status/void", path)) and type == "POST":
            if m[1] not in self.records.get("invoice", {}):
                return deluge({"code": 1002, "message": "Resource does not exist"})
            self.records["invoice"][m[1]]["status"] = "void"
            return deluge({"code": 0, "message": "voided"})
        raise AssertionError(f"no answer for {type} {path}")

    def _own(self, module: str, values: dict) -> dict:
        """Values with their custom fields next to the others. A name that is not there is refused."""
        there = {f["api_name"] for f in self._fields(module)}
        custom = {c["api_name"]: c["value"] for c in values.get("custom_fields", [])}
        assert set(custom) <= there, f"{module} has no {set(custom) - there}"
        return {k: v for k, v in values.items() if k != "custom_fields"} | custom

    def _create(self, module, org, values, connection):
        assert (module, org, connection) == ("invoices", self.org, "books_conn")
        if values.get("customer_id") not in self.records["contact"]:
            return deluge({"code": 1002, "message": "no such customer"})
        assert all(line["item_id"] in self.records["item"] for line in values["line_items"])
        new = str(next(self.ids))
        self.records.setdefault("invoice", {})[new] = {"status": "draft"} | self._own("invoice", values)  # fmt: skip
        return deluge({"code": 0, "invoice": {"invoice_id": new}})

    def _update(self, module, org, record, values, connection):
        one = next(k for k, v in LISTS.items() if v == module)
        assert (org, connection) == (self.org, "books_conn")
        self.records[one][str(record)] |= self._own(one, values)
        return deluge({"code": 0, "message": "updated"})
