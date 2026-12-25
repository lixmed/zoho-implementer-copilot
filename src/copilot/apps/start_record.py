"""The record that starts a piece of code: how the code reads it, and writes the outcome back.

Integrations and commands share this. What a field is called in code depends on the app the code
runs in: `source.get("Amount")` in CRM and Books, `own.Amount` or `input.Amount` in Creator, a
plain argument anywhere else.
"""

from __future__ import annotations

from copilot.apps import conditions, profiles
from copilot.apps.deluge_text import block, invoke, invoke_json, quoted, when, written
from copilot.apps.sides import (
    CUSTOM_FIELDS_AS_TEXT,
    CUSTOM_MODULE,
    FINANCE,
    HELD,
    RECORD_IN,
    Side,
    account,
    host,
    side,
)
from copilot.planner.schema import AppWorkflowItem, ValueMap

CAN_STORE = ("crm", "creator", "books")  # where generated code can write to the source record
READS_RECORD = ("crm", "creator", *FINANCE)  # the others get single values as arguments
ISO_DATES = ("crm", "desk", *FINANCE)  # they write dates as 2026-12-31
TYPED = ("number", "boolean", "date", "datetime", "lookup", "list")
NOW = {"now": "zoho.currenttime", "today": "zoho.currentdate"}  # constants for dates in Creator
_IDS = {"customer_payment": "payment_id", "vendor_payment": "payment_id"}  # the others: invoice_id
_NEEDS = {"contact": ("contact_name", "contact_type")}  # every update of it has to name them


def starts(function: str, app: str, items: list) -> AppWorkflowItem | None:
    """The rule, button or schedule of the plan that runs this function."""
    return next((i for i in items if isinstance(i, AppWorkflowItem) and (i.app, i.runs) == (app, function)), None)  # fmt: skip


def own_connection(it) -> str | None:
    """The connection to the app the code runs in. Books and Inventory need one for that, too."""
    if it.source_app not in FINANCE:
        return None
    return it.source_connection or (it.connection if it.target_app == it.source_app else None)


class StartRecord:
    def __init__(self, it, org, items: list) -> None:
        self.it, self.org, self.items = it, org, items
        self.app, self.where = it.source_app, it.source_where
        self.source = self.known(self.app, self.where)
        self.row = Side()  # the fields of one line
        self.from_crm = self.app == "crm"
        self.rule = starts(it.function, self.app, items)
        self.link = own_connection(it)
        self.custom_module = self.app == "books" and self.where.startswith(CUSTOM_MODULE)
        # Creator: a function that gets the record's id, or the script of the open form
        self.is_function = self.app == "creator" and self.rule is not None and self.rule.trigger != "field_input"  # fmt: skip
        self.own = "own" if self.is_function else "input"
        self.can_store = self.app in CAN_STORE and (self.app != "books" or bool(self.link))
        self.form = self.where.rpartition("/")[2]

    def known(self, app: str, where: str) -> Side:
        found = side(app, where, self.items, self.org)
        return found if isinstance(found, Side) else Side()

    # ------------------------------------------------------------ reading

    def behind(self, name: str, line: bool) -> str | None:
        """A CRM lookup holds an id and a name. For any other field, the module to read it from."""
        base, _, part = name.partition(".")
        info = (self.row if line else self.source).fields.get(base)
        more = self.from_crm and info and part and part not in HELD.get(info.kind, ())
        return info.to if more else None

    def read(self, name: str, line: bool = False) -> str:
        """How code that runs in the source app reads a field of the record, or of the line."""
        base, _, part = name.partition(".")
        if self.app == "creator":
            return f"{'line' if line else self.own}.{name}"
        if self.app not in READS_RECORD:
            return name  # an argument, set under Edit Params (or its like) in that app
        if self.behind(name, line):
            return f'of_{base.lower()}.get("{part}")'
        box = "line" if line else "source"
        if part and self.app in FINANCE:  # the id is the value, the name is how it is shown
            return f'{box}.get("{base}{"_formatted" if part == "name" else ""}")'
        value = f'{box}.get("{base}")'
        return f'ifnull({value}, Map()).get("{part}")' if part else value

    def kind(self, name: str, line: bool = False) -> str:
        return (self.row if line else self.source).kind(name)

    def filled(self, name: str, line: bool = False) -> str:
        """Creator's editor refuses to compare a number or a date with a text."""
        if self.app == "creator" and self.kind(name, line) in TYPED:
            return f"{self.read(name, line)} != null"
        return f'ifnull({self.read(name, line)}, "") != ""'

    def value(self, m: ValueMap, into: str, form: str | None, line: bool = False) -> str:
        """What to send. `into` is the kind of the target field, `form` how it wants dates."""
        if m.constant in NOW and into in ("date", "datetime") and self.app == "creator":
            return f'{NOW[m.constant]}.toString("{form}")'
        if m.constant is not None:
            if (into == "number" and conditions.NUMBER.fullmatch(m.constant)) or (
                into == "boolean" and m.constant in ("true", "false")
            ):
                return m.constant
            return quoted(written(m.constant, form) if into == "date" else m.constant)
        value, kind = self.read(m.source, line), self.kind(m.source, line)
        if (
            kind not in ("date", "datetime")
            or form is None
            or (into == "datetime" and "HH" not in form)
        ):
            return value
        if self.app in ISO_DATES and form == "yyyy-MM-dd":
            cut = kind == "datetime" and into == "date"  # 2026-12-31T10:00:00+02:00
            return f"{value}.toString().subString(0, 10)" if cut else value
        if self.app in ISO_DATES:  # there it is a text, which has to become a date first
            return f'{value}.toString().subString(0, 10).toDate("yyyy-MM-dd").toString("{form}")'
        return f'{value}.toString("{form}")'

    # ------------------------------------------------------------ writing back

    def back(self, name: str, value: str) -> str:
        return f"own.{name} = {value};" if self.app == "creator" else f'back.put("{name}", {value});'  # fmt: skip

    def write_back(self, lines: list[str]) -> list[str]:
        """Write to the source record, in one call. In CRM this starts none of its own workflows,
        in Books only a value that differs is written: a rule on edits would never end."""
        if not lines or not self.can_store:
            return []
        if self.app == "creator":
            return lines
        if self.from_crm:
            return ["back = Map();", *lines,
                    f'info zoho.crm.updateRecord("{self.where}", record_id.toLong(), back, quiet);']  # fmt: skip
        return ["back = Map();", *lines, "changed = false;",
                *block("for each name in back.keys()", when(
                    'ifnull(source.get(name), "").toString() != ifnull(back.get(name), "").toString()',
                    ["changed = true;", "source.put(name, back.get(name));"])),
                *when("changed", self.save_own("back"))]  # fmt: skip

    def save_own(self, values: str) -> list[str]:
        if self.custom_module:  # its docs want the name of the record in every update
            url = books_url(f'/{self.where}/" + record_id + "', self.org, True)
            return [f'{values}.put("record_name", source.get("record_name"));',
                    f"info {invoke_json(url, 'PUT', self.link, f'{values}.toString()')};"]  # fmt: skip
        needs = [f'body.put("{n}", source.get("{n}"));' for n in _NEEDS.get(self.where, ())]
        return [*custom_fields_body(self.where, values, self.link, self.org, True), *needs,
                *when('missing != ""', ['info "Books has no field " + missing;']),
                f"info {custom_fields_call(self.where, 'record_id', self.link, self.org, True)};"]  # fmt: skip

    # ------------------------------------------------------------ the whole function

    def guard(self) -> str | None:
        """The conditions of the rule that starts it. Books can't be given them through its API."""
        if not self.rule or not self.rule.conditions:
            return None
        asked = [conditions.ask(c, self.read(c.field), self.kind(c.field), self.app == "creator")
                 for c in self.rule.conditions]  # fmt: skip
        return " && ".join(asked)

    def frame(self, about: str, body: list[str], used: list[str], stores: bool, todo: list[str] = (), v8: list[str] = ()) -> dict[str, str]:  # fmt: skip
        """Function name -> Deluge. For CRM a testable core and a thin wrapper (house convention).
        `used`: the fields the code reads. `v8`: read the CRM record with the newer task, and with
        these fields."""
        name = self.it.function
        if self.from_crm:
            return self._crm(name, about, body, list(v8))
        if guard := self.guard():
            body = when(guard, body, ['status = "conditions not met";'])
        if self.app == "creator":
            own = [f"own = {self.form}[ID == {'record_id' if self.is_function else 'input.ID'}];"]
            lines = [about, *todo, 'status = "error";', *(own if self.is_function or stores else []), *body, "info status;"]  # fmt: skip
            code = block(f"void {name}(int record_id)", lines) if self.is_function else lines
            return {name: "\n".join(code) + "\n"}
        top = [about]
        if self.app in FINANCE:
            names = {*used, *(c.field.partition(".")[0] for c in (self.rule.conditions if self.rule else []))}  # fmt: skip
            # what is written back is compared with what is there
            kept = (getattr(self.it, n, None) for n in ("store_id_in", "result_in", "last_sent_in"))
            names |= {n for n in kept if n}
            top += self.finance_record(sorted(names), stores)
        else:
            top.append(f"// Arguments to add (Edit Params): {', '.join(used)}")
        return {name: "\n".join([*top, *todo, 'status = "error";', *body, "info status;"]) + "\n"}

    def _crm(self, name: str, about: str, body: list[str], v8: list[str]) -> dict[str, str]:
        get = [f'source = zoho.crm.getRecordById("{self.where}", record_id.toLong());']
        if v8:
            get = ["// V8 gives the lines the names they have in the CRM setup. It wants to know which fields to read",
                   "query = Map();", f'query.put("fields", "{",".join(v8)}");',
                   f'source = zoho.crm.v8.getRecordById("{self.where}", record_id.toLong(), query);']  # fmt: skip
        core = block(f"string standalone.{name}_core(String record_id)", [
            about, "result = Map();", 'status = "error";', *get, *when("source != null", body),
            'result.put("status", status);', "info result;", "return result.toString();"])  # fmt: skip
        wrapper = block(f"void automation.{name}(String record_id)", [f"info standalone.{name}_core(record_id);"])  # fmt: skip
        return {f"{name}_core": "\n".join(core) + "\n", name: "\n".join(wrapper) + "\n"}

    def finance_record(self, names: list[str], stores: bool) -> list[str]:
        """The record a function in Books or Inventory was started with, in `source`."""
        app, where, title = self.app, self.where, profiles.short(self.app)
        var = RECORD_IN.get(where, where)
        hint = f"// {title} gives the record in this variable. If the editor shows another name, change it in this line"  # fmt: skip
        org = ['org_id = organization.get("organization_id");']
        if self.custom_module:
            url = books_url(f'/{where}/" + record_id + "', self.org, True)
            field = ['source.put(field.get("api_name"), field.get("value"));',
                     'source.put(field.get("api_name") + "_formatted", field.get("value_formatted"));']  # fmt: skip
            return [
                hint, f'record_id = ifnull({var}.get("module_record_id"), "").toString();', *org,
                "// what the variable holds for a custom module is not in Zoho's docs, so the record is read",
                f"response = {invoke(url, 'GET', self.link)};",
                'record = ifnull(response.get("module_record"), Map());',
                "source = Map();", 'source.put("module_record_id", record_id);', 'source.put("record_name", record.get("record_name"));',
                *block('for each field in ifnull(record.get("module_fields"), List())', field),
                *when('record.get("module_fields") == null', ["info response;"]),
            ]  # fmt: skip
        out = [hint, f"source = {var};"]
        if any(n.startswith("cf_") for n in names):
            out += self._custom_fields(names)
        key = _IDS.get(where, f"{where}_id")
        found = f'source.get("{key}")'
        if where in RECORD_IN:  # the docs' sample reads quote_id, the API calls it estimate_id
            found = f'ifnull(source.get("{RECORD_IN[where]}_id"), {found})'
        needs_org = stores or self.it.target_app == app
        return [*out, *([f'record_id = ifnull({found}, "").toString();'] if stores else []), *(org if needs_org else [])]  # fmt: skip

    def _custom_fields(self, names: list[str]) -> list[str]:
        """They come as a list, by label. The rest of the code finds them under their API names."""
        rows = next((s.fields.get(self.where) or [] for s in self.org.apps or [] if s.connection.app == self.app), [])  # fmt: skip
        put = ['name = "cf_" + ifnull(custom_field.get("label"), "").toLowerCase().replaceAll(" ", "_", true);',
               'source.put(name, custom_field.get("value"));',
               'source.put(name + "_formatted", custom_field.get("value_formatted"));']  # fmt: skip
        for f in rows:
            label, api_name = str(f.get("label") or ""), f.get("api_name")
            if api_name in names and api_name != "cf_" + label.lower().replace(" ", "_"):
                put += when(f'custom_field.get("label") == {quoted(label)}', [
                    f'source.put("{api_name}", custom_field.get("value"));',
                    f'source.put("{api_name}_formatted", custom_field.get("value_formatted"));'])  # fmt: skip
        text = ".toString().toJSONList()" if self.where in CUSTOM_FIELDS_AS_TEXT else ""
        return ['custom_fields = source.get("custom_fields");',
                *when('custom_fields != null && custom_fields.toString() != "[]"',
                      block(f"for each custom_field in custom_fields{text}", put))]  # fmt: skip


# ---------------------------------------------------------------- Books: custom fields of a record

# entity -> how its custom fields are written, what the docs call one there, and what identifies it
CUSTOM_FIELD_CALLS = {
    "invoice": ("PUT", "invoice/{id}/customfields", "customfield_id", "field_id"),
    "estimate": ("PUT", "estimate/{id}/customfields", "customfield_id", "field_id"),
    "salesorder": ("PUT", "salesorder/{id}/customfields", "customfield_id", "field_id"),
    "purchaseorder": ("PUT", "purchaseorder/{id}/customfields", "customfield_id", "field_id"),
    "item": ("PUT", "item/{id}/customfields", "customfield_id", "field_id"),
    "creditnote": ("POST", "creditnotes/{id}/customfields", "customfield_id", "field_id"),
    "bill": ("PUT", "bill/{id}/customfields", "custom_field_id", "field_id"),
    "customer_payment": ("PUT", "customerpayment/{id}/customfields", "label", "label"),
    "contact": ("PUT", "contacts/{id}", "label", "label"),  # there is only the update of the contact
}  # fmt: skip


def books_url(path: str, org, own: bool) -> str:
    """The address as Deluge. `path` may hold variables: '/invoice/" + record_id + "/customfields'.
    `own`: the code runs in Books, so it knows its organization."""
    start = f"{host('books', org)}/books/v3{path}{'&' if '?' in path else '?'}organization_id="
    return f'"{start}" + org_id' if own else f'"{start}{account("books", org)}"'


def custom_fields_body(where: str, values: str, connection: str | None, org, own: bool) -> list[str]:  # fmt: skip
    """Turns the map `values` (API name -> value) into `body`, with nothing in it but custom fields.
    What Books doesn't know ends up in `missing`."""
    _, _, key, by = CUSTOM_FIELD_CALLS[where]
    url = books_url(f"/settings/fields?entity={where}&filter_custom_fields=true", org, own)
    return [
        "// Books wants the ids of custom fields, which differ per organization",
        f"answer = {invoke(url, 'GET', connection)};",
        "known = Map();",
        *block('for each field in ifnull(answer.get("fields"), List())', [f'known.put(field.get("api_name"), field.get("{by}"));']),
        "custom = List();", 'missing = "";',
        *block(f"for each name in {values}.keys()", when(
            "known.get(name) != null",
            ["entry = Map();", f'entry.put("{key}", known.get(name));', f'entry.put("value", {values}.get(name));', "custom.add(entry);"],
            ["missing = name;"])),
        "body = Map();", 'body.put("custom_fields", custom);',
    ]  # fmt: skip


def custom_fields_call(where: str, record: str, connection: str | None, org, own: bool) -> str:
    method, path, _, _ = CUSTOM_FIELD_CALLS[where]
    url = books_url("/" + path.replace("{id}", f'" + {record} + "'), org, own)
    return invoke_json(url, method, connection, "body.toString()")
