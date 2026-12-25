"""What a change set builds in Zoho Books: custom modules, fields, functions and workflow rules.

Only in test organizations. Books names modules and fields itself, and code and rules rely on these
names, so a run stops when Books chooses another one than the plan expects. Its API makes a rule
switched on, so the next call switches it off, and a rule that stays on stops the run too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from copilot.apps.sides import name_of
from copilot.apps.write import BooksWriter, created_id
from copilot.planner.schema import (
    AppField,
    AppFieldItem,
    AppFunctionItem,
    AppModuleItem,
    AppWorkflowItem,
)
from copilot.zoho.write import ZohoWriteResult

if TYPE_CHECKING:
    from copilot.changes.build import Operation, _Builder

KINDS = ("books_module", "books_field", "books_function", "books_workflow")
RULE_TYPES = {"create": "add", "edit": "edit", "create_or_edit": "add_edit", "delete": "delete"}
BY_HAND = {"books_module": "Books has no way to switch a module off. Delete it there if nobody needs it: its records go too"}  # fmt: skip
_OK = ZohoWriteResult(status="success")


def _same(a: object, b: str) -> bool:
    return str(a or "").strip().casefold() == b.strip().casefold()


# ---------------------------------------------------------------- from the plan to operations


def build(b: _Builder, items: list, apps: list | None, code_of) -> None:
    """After everything in CRM. Modules first, because lookups can point to any of them. What is
    there already is skipped, by name."""
    mine = [i for i in items if getattr(i, "app", None) == "books"]
    setups = [s for s in apps or [] if s.connection.app == "books"]
    if not setups:
        for it in mine:
            b.error(it.id, "no Zoho Books connected to this project (copilot project link --app ...)")  # fmt: skip
        return
    made = _Books(b, setups[0], code_of)
    for cls, work in ((AppModuleItem, made.module), (AppModuleItem, made.fields_of), (AppFieldItem, made.own_field),
                      (AppFunctionItem, made.function), (AppWorkflowItem, made.rule)):  # fmt: skip
        for it in mine:
            if isinstance(it, cls):
                work(it)


class _Books:
    def __init__(self, b: _Builder, setup, code_of) -> None:
        self.b, self.s, self.code_of = b, setup, code_of
        self.functions = {f.api_name: str(f.id).removeprefix("books:") for f in setup.functions}

    def add(self, it, kind: str, entity: str, what: str, **request) -> str:
        c = self.s.connection
        request = {"app": c.slug, "account": c.account, "entity": entity} | request
        return self.b.add(it.id, kind, f"books:{entity}", f"Books ({c.name}): {what}", request)

    def module(self, it: AppModuleItem) -> None:
        if any(m.get("module_api_name") == it.where for m in self.s.modules):
            return self.b.skip(it.id, f"Books already has the module {it.where}")
        body = {"module_name": it.label, "plural_name": it.plural, "record_name": it.record_name}
        if it.description:
            body["description"] = it.description[:150]
        self.add(it, "books_module", it.where, f"create module {it.plural} ({it.where})", body=body)

    def fields_of(self, it: AppModuleItem) -> None:
        for f in it.fields:
            self.field(it, it.where, f)

    def own_field(self, it: AppFieldItem) -> None:
        self.field(it, it.where, it)

    def field(self, it, entity: str, f: AppField) -> None:
        old = next((x for x in self.s.fields.get(entity, []) if _same(x.get("label"), f.label)), None)  # fmt: skip
        if old and old.get("is_active") is False and old.get("api_name"):  # after a rollback
            self.add(it, "books_field", entity, f"switch field {entity}.{f.label} on again", switch_on=old["api_name"], label=f.label)  # fmt: skip
            return
        if old:
            return self.b.skip(it.id, f"Books already has a field '{f.label}' on {entity}")
        points = f" to {f.lookup_to}" if f.lookup_to else ""
        self.add(it, "books_field", entity, f"create field {entity}.{f.label} ({f.data_type}{points})",
                 body=field_body(f, entity), expects=name_of("books", f) if f.label.isascii() or f.name else None)  # fmt: skip

    def function(self, it: AppFunctionItem) -> None:
        if it.name in self.functions:
            return self.b.skip(it.id, f"Books already has a function '{it.name}'")
        code = self.code_of(it.name)
        if code is None:
            return self.b.error(it.id, f"no saved code for {it.name}: save it first (save_deluge)")
        body = {"function_name": it.name, "entity": it.where, "language": "deluge", "script": code,
                "description": it.purpose[:100], "is_execute": False}  # never run it on saving  # fmt: skip
        op = self.add(it, "books_function", it.where, f"create function {it.name} on {it.where} (not attached)", body=body)  # fmt: skip
        self.functions[it.name] = f"$op:{op}"

    def rule(self, it: AppWorkflowItem) -> None:
        if any(_same(w.get("workflow_name"), it.title) and w.get("entity") == it.where for w in self.s.workflows):  # fmt: skip
            return self.b.skip(it.id, f"Books already has a rule '{it.title}' on {it.where}")
        fn = self.functions.get(it.runs)
        if fn is None:
            return None  # why there is no function was said there
        body = {"workflow_name": it.title, "rule_type": RULE_TYPES[it.trigger], "entity": it.where, "description": it.rationale[:250],
                "instant_actions": [{"action_id": fn, "action_type": "customfunction", "entity": it.where}]}  # fmt: skip
        rest = ", its conditions and fields are added by hand" if it.conditions or it.on_fields else ""  # fmt: skip
        self.add(it, "books_workflow", it.where, f"create rule '{it.title}' that runs {it.runs}, and switch it off at once{rest}", body=body)  # fmt: skip
        return None


def field_body(f: AppField, entity: str) -> dict:
    body = {"label": f.label, "data_type": f.data_type, "entity": entity, "show_on_pdf": False, "is_mandatory": f.required}  # fmt: skip
    if f.options:
        body["values"] = [{"name": o, "order": n, "is_active": True} for n, o in enumerate(f.options, 1)]  # fmt: skip
    more = {"related_entity": f.lookup_to, "related_list_name": f.related_list, "default_value": f.default,
            "value_length": f.max_length, "formula": f.formula, "is_unique": f.unique, "help_text": f.help_text}  # fmt: skip
    return body | {k: v for k, v in more.items() if v}


# ---------------------------------------------------------------- doing it


def _made(new_id: str | None, stop: str | None = None) -> ZohoWriteResult:
    """`stop`: it was made, but the run may not go on."""
    if not new_id:
        return ZohoWriteResult(status="error", code="NO_ID", message="created, but Zoho's answer has no id: check it in Books")  # fmt: skip
    return ZohoWriteResult(status="success", details={"id": new_id}, stop=stop)


def _other_name(name: str | None, wanted: str | None) -> str | None:
    if name and wanted and name != wanted:
        return f"it was made, but Books calls it '{name}', the plan '{wanted}'. Code and rules use the name, so the run stopped. Roll back, or change the plan"  # fmt: skip
    return None


def run(w: BooksWriter, op: Operation, req: dict, find_rule) -> ZohoWriteResult:
    """`find_rule(name, entity)`: the id of a rule, for an answer without one."""
    if op.kind == "books_field" and "switch_on" in req:
        op.undo |= {"api_name": req["switch_on"], "was_there": True}
        return w.set_field_active(req["switch_on"], req["entity"], True)
    make = {"books_module": w.create_module, "books_field": w.create_field, "books_function": w.create_function,
            "books_workflow": w.create_workflow}[op.kind]  # fmt: skip
    res = make(req["body"])
    if not res.ok:
        return res
    new_id, name = created_id(res, op.kind.removeprefix("books_"))
    op.undo |= {"api_name": name, "entity": req["entity"], "app": req["app"]}
    if op.kind == "books_module":
        return _made(new_id, _other_name(name, req["entity"]))
    if op.kind == "books_field":
        return _made(new_id, _other_name(name, req.get("expects")))
    if op.kind == "books_workflow":
        return _switched_off(w, new_id or find_rule(req["body"]["workflow_name"], req["entity"]))
    return _made(new_id)


def _switched_off(w: BooksWriter, rule_id: str | None) -> ZohoWriteResult:
    now = "The rule is SWITCHED ON: switch it off now, in Settings > Workflow Rules, or roll back"
    if not rule_id:
        return ZohoWriteResult(status="error", code="NO_ID", message=f"created, but Books' answer has no id. {now}")  # fmt: skip
    for _ in range(2):
        off = w.switch_workflow_off(rule_id)
        if off.ok:
            return _made(rule_id)
    return _made(rule_id, f"it was made, but Books did not switch it off ({off.get('message')}). {now}")  # fmt: skip


# ---------------------------------------------------------------- undoing it


def describe(op: Operation, hard: bool) -> str:
    req, body = op.request, op.request.get("body", {})
    if op.kind == "books_module":
        name = f"module '{body['plural_name']}'"
        return (f"DELETE {name} ({op.undo.get('api_name') or req['entity']}) and ALL its records" if hard
                else f"leave {name} and its records (Books has no way to switch it off)")  # fmt: skip
    if op.kind == "books_field":
        name = f"field Books {req['entity']}.{body.get('label') or req.get('label')}"
        if hard and not op.undo.get("was_there"):
            return f"DELETE {name} and ALL its data"
        return f"switch off {name} (data kept)"
    if op.kind == "books_workflow":
        return f"{'DELETE' if hard else 'switch off'} rule '{body['workflow_name']}'"
    name = f"Books function '{body['function_name']}'"
    return f"DELETE {name}" if hard else f"leave {name} (nothing starts it any more)"


def undo(w: BooksWriter, op: Operation, hard: bool) -> ZohoWriteResult | None:
    """None: by hand."""
    entity, name = op.request["entity"], op.undo.get("api_name")
    if op.kind == "books_module":
        return w.delete_module(name or op.created_id) if hard else None
    if op.kind == "books_field":
        if hard and not op.undo.get("was_there"):
            return w.delete_field(op.created_id, entity)
        return w.set_field_active(name, entity, False) if name else None
    if op.kind == "books_workflow":
        return w.delete_workflow(op.created_id) if hard else w.switch_workflow_off(op.created_id)
    return w.delete_function(op.created_id) if hard else _OK
