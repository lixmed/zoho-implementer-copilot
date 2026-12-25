"""Runs the small part of Deluge that `integrate.generate` writes, against fake apps in memory.

Not a Deluge interpreter: it turns the generated lines into Python and fails on anything else. It
shows what the logic does (which calls, in which order, how often), not how Zoho behaves.
"""

import datetime
import hashlib
import re
from types import SimpleNamespace
from urllib.parse import parse_qsl, quote_plus

_LETTERS = (("yyyy", "%Y"), ("MMM", "%b"), ("MM", "%m"), ("dd", "%d"))


def _written(day: datetime.date, form: str) -> "Text":
    for letters, code in _LETTERS:
        form = form.replace(letters, code)
    return Text(day.strftime(form))


class Text(str):
    def toString(self, form=None):  # noqa: N802
        """With a format: a text that holds a date, which CRM and Books accept and Creator doesn't."""
        return self if form is None else _written(datetime.date.fromisoformat(self[:10]), form)

    def trim(self):
        return Text(self.strip())

    def replaceAll(self, old, new, literal=False):  # noqa: N802
        assert literal is True, "without `true` the search text is a regular expression"
        return Text(self.replace(old, new))

    def toLong(self):  # noqa: N802
        return Text(int(self))

    def toLowerCase(self):  # noqa: N802
        return Text(self.lower())

    def contains(self, other):
        return other in self

    def get(self, key):  # going through a map gives its keys: reading from one gives nothing
        return None


class Map(dict):
    def __iter__(self):
        return (Text(k) for k in super().__iter__())

    def put(self, k, v):
        self[k] = v

    def toString(self):  # noqa: N802
        return Text(repr(dict(self)))


class Date(datetime.date):
    """A date field in Creator: a value of its own, not a text."""

    def toString(self, form="dd-MMM-yyyy"):  # noqa: N802
        return _written(self, form)


class Number(int):
    """A number field in Creator, whose editor refuses to compare numbers with texts."""

    def _same_type(self, other):
        assert not isinstance(other, str), "a number is compared with a text"

    def __eq__(self, other):
        self._same_type(other)
        return int(self) == other

    def __ne__(self, other):
        self._same_type(other)
        return int(self) != other

    __hash__ = int.__hash__

    def toString(self):  # noqa: N802
        return Text(int(self))


class Record(SimpleNamespace):
    """A record in Creator code: input.Field, line.Field, input.Lookup.Field."""


class List(list):
    def add(self, v):
        self.append(v)

    def get(self, i):
        return self[i]

    def size(self):
        return len(self)

    def toString(self):  # noqa: N802
        return Text(repr(list(self)))


RESERVED = {"row", "input", "zoho", "thisapp"}


def deluge(value):
    """Python data as Deluge would hold it."""
    if isinstance(value, dict):
        return Map({k: deluge(v) for k, v in value.items()})
    if isinstance(value, list):
        return List(deluge(v) for v in value)
    return Text(value) if type(value) is str else value


def ifnull(value, other):
    return other if value is None else value


def _expression(text: str) -> str:
    out = []
    for part in re.split(r'("(?:[^"\\]|\\.)*")', text):
        if part.startswith('"'):
            out.append(f"Text({part})")
            continue
        for word, new in (("null", "None"), ("true", "True"), ("false", "False")):
            part = re.sub(rf"\b{word}\b", new, part)
        part = part.replace("{", "Map({").replace("}", "})")
        out.append(part.replace("&&", " and ").replace("||", " or "))
    return "".join(out)


def to_python(lines: list[str]) -> str:
    out, depth = ["def run():"], 1
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        pad = "    " * depth
        if line == "{":
            depth += 1
            out.append("    " * depth + "pass")
        elif line == "}":
            depth -= 1
        elif m := re.fullmatch(r"(else if|if)\s*\((.*)\)", line):
            out.append(f"{pad}{'elif' if m[1] == 'else if' else 'if'} {_expression(m[2])}:")
        elif line in ("else", "try"):
            out.append(f"{pad}{line}:")
        elif re.fullmatch(r"catch \(e\)", line):
            out.append(f"{pad}except Exception as e:")
        elif m := re.fullmatch(r"for each (\w+) in ([\w.()]+)", line):
            assert m[1] not in RESERVED, f"Creator reserves the word {m[1]!r}"
            out.append(f"{pad}for {m[1]} in {m[2]}:")
        elif m := re.fullmatch(r"info (.*);", line):
            out.append(f"{pad}log.append({_expression(m[1])})")
        elif line.endswith(";"):
            out.append(pad + _expression(line[:-1]))
        else:
            raise AssertionError(f"not understood: {line}")
    assert depth == 1
    return "\n".join([*out, "    return status"])


def run(code: str, zoho, **names) -> tuple[str, list]:
    """(status, log). `names`: what the app gives the code, such as input or record_id."""
    lines = code.splitlines()
    if lines[0].startswith("string standalone."):
        lines = [x for x in lines[2:-1] if not x.strip().startswith("return")]
    log = []
    scope = {"Text": Text, "Map": Map, "List": List, "ifnull": ifnull, "log": log, "zoho": zoho,
             "encodeUrl": lambda t: Text(quote_plus(t))} | names  # fmt: skip
    exec(to_python(lines), scope)  # noqa: S102  (code generated by this repo, in a test)
    return str(scope["run"]()), log


class FakeModules:
    """zoho.crm with modules in memory. Workflows run only if the call allows them, as the docs
    say: the options map lists what may run, and without it workflows don't."""

    def __init__(self, **modules):
        self.modules = {k: {str(r["id"]): deluge(r) for r in rows} for k, rows in modules.items()}
        self.calls, self.fail, self.on_write = [], None, None
        self.crm = SimpleNamespace(getRecordById=self.get, searchRecords=self.search,
                                   updateRecord=self.update, createRecord=self.create,
                                   getRelatedRecords=self.related,
                                   v8=SimpleNamespace(getRecordById=self.get_v8, createRecord=self.create))  # fmt: skip
        self.lists = {}  # (related list, module, record id) -> rows
        self.encryption = SimpleNamespace(
            md5=lambda t: Text(hashlib.md5(t.encode(), usedforsecurity=False).hexdigest())
        )

    def get(self, module, record_id, *_):
        return self.modules[module].get(str(record_id))

    def get_v8(self, module, record_id, query, *_):
        """Its docs call the list of fields mandatory, so only those come back."""
        found = self.modules[module].get(str(record_id))
        wanted = {"id", *query["fields"].split(",")}
        return found and Map({k: v for k, v in found.items() if k in wanted})

    def related(self, name, module, record_id, *_):
        return List(self.lists.get((name, module, str(record_id)), []))

    def search(self, module, criteria, *_):
        self.calls.append(("search", module, str(criteria)))
        bare = re.sub(r"\\[(),\\]", "", criteria[1:-1])  # escaped the way the API docs ask for
        if self.fail == "search" or re.search(r"[(),]", bare):
            return Map(code=Text("INVALID_QUERY"), status=Text("error"))
        name, _op, value = re.sub(r"\\([(),\\])", r"\1", criteria[1:-1]).split(":", 2)
        return List(r for r in self.modules[module].values() if str(r.get(name)).lower() == value.lower())  # fmt: skip

    def update(self, module, record_id, values, options=None, connection=None):
        self.calls.append(("update", module, str(record_id), dict(values)))
        row = self.modules[module].get(str(record_id))
        if row is None or self.fail == "update":
            return Map(code=Text("INVALID_DATA"), status=Text("error"))
        row.update(values)
        self._after(module, str(record_id), options)
        return Map(id=Text(record_id))

    def create(self, module, values, options=None, connection=None):
        new = str(900 + sum(len(m) for m in self.modules.values()))
        self.calls.append(("create", module, new, dict(values)))
        self.modules[module][new] = Map(values, id=Text(new))
        self._after(module, new, options)
        return Map(id=Text(new))

    def _after(self, module, record_id, options):
        if self.on_write:
            self.on_write(module, record_id, options)

    def did(self, kind, module=None):
        return [c for c in self.calls if c[0] == kind and module in (None, c[1])]


class FakeFinance:
    """Books or Inventory in memory, the way their docs describe them: a search finds parts of a
    text, search words the docs don't name are ignored, and a record without its required fields
    is refused."""

    REQUIRED = {"contacts": ["contact_name"], "items": ["name"], "invoices": ["customer_id", "line_items"],
                "salesorders": ["customer_id"], "purchaseorders": ["vendor_id", "line_items"]}  # fmt: skip
    HIDDEN = ("zcrm_account_id",)  # can be searched by, but isn't in the answer

    def __init__(self, search_by, **records):
        self.search_by = search_by
        self.records = {name: [] for name in self.REQUIRED}
        self.records |= {k: deluge(rows) for k, rows in records.items()}
        self.calls, self.fail = [], None  # "search", "create" or ("search", "contacts")

    def getRecords(self, module, org, query=None, connection=None):  # noqa: N802
        name, rows = module.lower(), self.records[module.lower()]
        self.calls.append(("search", name, dict(parse_qsl(query)) if isinstance(query, str) else dict(query or {})))  # fmt: skip
        if self.fail in ("search", ("search", name)):
            return Map(code=57, message=Text("You are not authorized to perform this operation"))
        for key, value in self.calls[-1][2].items():
            if key in self.search_by.get(name, ()):
                rows = [r for r in rows if value.lower() in str(r.get(key, "")).lower()]
        return Map({"code": 0, name: List(Map({k: v for k, v in r.items() if k not in self.HIDDEN}) for r in rows)})  # fmt: skip

    def createRecord(self, module, org, values, connection=None):  # noqa: N802
        name = module.lower()
        self.calls.append(("create", name, values))
        missing = [k for k in self.REQUIRED[name] if not values.get(k)]
        if missing or self.fail == "create":
            return Map(code=4, message=Text(f"missing {missing}"))
        one = name.removesuffix("s")
        new = Map(values) | {f"{one}_id": Text(700 + sum(len(r) for r in self.records.values()))}
        self.records[name].append(new)
        return Map({"code": 0, one: Map(new)})

    def did(self, kind, module=None):
        return [c for c in self.calls if c[0] == kind and module in (None, c[1])]
