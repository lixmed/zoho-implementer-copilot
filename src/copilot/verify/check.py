"""Plan item by plan item: is it in the org, and is it what was approved?

Only what was actually read and compared counts as verified. Anything without an API, and anything
that could not be read, needs a person: it is never marked as done here.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, Field

from copilot.changes.build import _rule_name
from copilot.impact.collect import action_id, rule_actions
from copilot.impact.resolve import norm
from copilot.planner.schema import (
    AppFieldItem,
    AppFunctionItem,
    FieldItem,
    FunctionItem,
    LayoutItem,
    ModuleItem,
    PicklistChangeItem,
    Plan,
    WorkflowItem,
)
from copilot.verify.state import OrgState, sha

Status = Literal[
    "missing", "different", "needs_manual_confirmation", "confirmed_by_hand", "verified_in_org",
    "test_passed",
]  # fmt: skip
# worst first: a requirement is only as done as its least finished part
RANK: tuple[str, ...] = (
    "missing", "different", "needs_manual_confirmation", "confirmed_by_hand", "verified_in_org",
    "test_passed",
)  # fmt: skip


class ItemCheck(BaseModel):
    item_id: str
    title: str
    kind: str
    status: Status
    evidence: list[str] = Field(default_factory=list)
    differences: list[str] = Field(default_factory=list)
    objects: list[str] = Field(default_factory=list)  # the same ids as in the impact graph


class _Unread(Exception):
    """The part of the org this check needs could not be read."""


def planned_modules(plan: Plan) -> set[str]:
    return {
        m for i in plan.items if (m := getattr(i, "module", None) or getattr(i, "api_name", None))
    }


def check_items(
    plan: Plan,
    live: OrgState,
    codes: dict[str, str | None],
    saved: dict[str, str],
    tests: dict[str, dict],
    apps: list | None = None,
    exports: list[tuple[str, str, str]] | None = None,
    test_ids: Callable[[str], list] | None = None,
) -> list[ItemCheck]:
    """`saved`: function name -> the code that was pushed. `tests`: name -> last test run.
    `apps`: the setup of the project's other apps, test accounts first. `test_ids`: the test
    accounts that code names, given when it is a live org that is checked."""
    c = _Checker(plan, live, codes, saved, tests)
    c.apps, c.exports, c.test_ids = apps, exports, test_ids
    return [c.item(i) for i in plan.items]


class _Checker:
    def __init__(self, plan, live, codes, saved, tests):
        self.plan, self.live, self.codes, self.saved, self.tests = plan, live, codes, saved, tests

    def item(self, it) -> ItemCheck:
        out = ItemCheck(item_id=it.id, title=it.title, kind=it.kind, status="verified_in_org")
        delivery = self.plan.delivery.get(it.id)
        if isinstance(it, (AppFieldItem, AppFunctionItem)) and delivery != "decision":
            try:
                self.app_item(it, out)
            except _Unread as exc:
                out.status = "needs_manual_confirmation"
                out.evidence.append(f"could not be checked: {exc}")
            if out.differences and out.status not in ("missing", "needs_manual_confirmation"):
                out.status = "different"
            return out
        if delivery == "decision":
            out.status, out.evidence = "needs_manual_confirmation", ["waiting on a client decision"]
            return out
        if it.kind == "integration":
            fn = next((i for i in self.plan.items if getattr(i, "name", None) == it.function), None)
            out.status = "needs_manual_confirmation"
            out.evidence = [f"its code is in {fn.id} ({it.function}): see that item" if fn else "its function is not in the plan",
                            "what starts it, and the connection, can't be read: try it with one test record"]  # fmt: skip
            return out
        if delivery != "api":
            out.status = "needs_manual_confirmation"
            out.evidence = ["done by hand: Zoho has no API to check this, or it was not planned in a checkable form"]  # fmt: skip
            return out
        handlers = {
            FieldItem: self.field, PicklistChangeItem: self.picklist, ModuleItem: self.module,
            LayoutItem: self.layout, WorkflowItem: self.workflow, FunctionItem: self.function,
        }  # fmt: skip
        try:
            handlers[type(it)](it, out)
        except _Unread as exc:
            out.status = "needs_manual_confirmation"
            out.evidence.append(f"could not be checked: {exc}")
            return out
        if out.differences and out.status not in ("missing", "needs_manual_confirmation"):
            out.status = "different"
        return out

    def left_from_testing(self, code: str, out: ItemCheck) -> bool:
        """Code in a live org that still works with a test account."""
        found = self.test_ids(code) if self.test_ids else []
        out.differences += [f"it still works with the test organization {s.test.account}, {s.test.label()}" for s in found]  # fmt: skip
        return bool(found)

    # ---- other apps

    def app_item(self, it, out: ItemCheck) -> None:
        from copilot.apps import profiles
        from copilot.deluge.orgcode import normalized

        title = profiles.title(it.app)
        mine = [s for s in self.apps or [] if s.connection.app == it.app]
        if self.live.environment == "production":
            mine = [s for s in mine if s.connection.live]
        setup = next(iter(mine), None)
        if setup is None:
            which = "live " if self.live.environment == "production" else ""
            raise _Unread(f"no {which}{title} connected to the project")
        title = setup.connection.label()
        if any(s.status == "failed" for s in setup.sources):
            raise _Unread(f"{title} could not be read completely")
        if isinstance(it, AppFunctionItem):
            if it.app == "creator" and it.name in self.saved:
                wanted = re.sub(r"\s+", "", self.saved[it.name])
                for name, date, text in self.exports or []:
                    if wanted and wanted in text:
                        out.evidence.append(
                            f"the export {name} from {date} contains exactly the saved code"
                        )
                        return
            if it.app != "books":
                raise _Unread(f"{profiles.title(it.app)} has no API to read functions. Confirm it by hand")  # fmt: skip
            f = next((x for x in setup.functions if x.api_name == it.name), None)
            if f is None:
                out.status = "missing"
                out.differences.append(f"{title} has no function '{it.name}'")
                return
            out.evidence.append(f"{title} has the function '{it.name}' ({f.category})")
            if f.code is None:
                raise _Unread("its code could not be read")
            if self.left_from_testing(f.code, out):
                pass
            elif it.name in self.saved and normalized(f.code) != normalized(self.saved[it.name]):
                out.differences.append("the code in Books is not the code saved in this project")
            elif it.name in self.saved:
                out.evidence.append("its code is the code saved in this project")
            out.evidence.append("whether it is attached to a workflow was not checked")
            return
        label = it.label.casefold()
        if it.app == "books":
            rows = setup.fields.get(it.where)
            if rows is None:
                raise _Unread(f"the fields of {it.where} could not be read")
            f = next((x for x in rows if (x.get("label") or "").casefold() == label), None)
            if f and f.get("is_active") is False:
                out.differences.append("the field is switched off")
            kind = f and f.get("data_type")
        else:
            if it.app == "creator":
                app, _, form = it.where.partition("/")
                forms = (setup.apps.get(app) or {}).get("forms") or {}
                rows = (forms.get(form) or {}).get("fields")
            else:
                rows = (setup.forms.get(it.where) or {}).get("fields")
            if rows is None:
                raise _Unread(f"the form '{it.where}' could not be read")
            f = next((x for x in rows if (x.get("display_name") or "").casefold() == label), None)
            kind = f and f.get("type")
        if f is None:
            out.status = "missing"
            out.differences.append(f"{title} has no field '{it.label}' on {it.where}")
            return
        out.evidence.append(f"{title} has the field '{it.label}' on {it.where} ({kind})")
        if it.app == "books" and kind != it.data_type:
            out.differences.append(f"type: planned {it.data_type!r}, in Books {kind!r}")
        mandatory = f.get("is_mandatory", f.get("mandatory"))
        if mandatory is not None and bool(mandatory) != it.required:
            out.differences.append(
                f"mandatory: planned {it.required}, in the app {bool(mandatory)}"
            )

    # ---- helpers

    def need(self, area: str) -> None:
        if self.live.source(area) == "failed":
            raise _Unread(f"{area} could not be read")

    def has_module(self, module: str, out: ItemCheck) -> bool:
        if any(m["api_name"] == module for m in self.live.modules):
            return True
        out.status = "missing"
        out.differences.append(f"module {module} does not exist")
        return False

    def find_field(self, module: str, api: str, out: ItemCheck) -> dict | None:
        if not self.has_module(module, out):
            return None
        self.need(f"fields of {module}")
        f = self.live.field(module, api)
        if not f:
            out.status = "missing"
            out.differences.append(f"field {module}.{api} does not exist")
            return None
        out.objects.append(f"field:{module}.{api}")
        out.evidence.append(f"field {module}.{api} exists (id {f.get('id')}, {f.get('data_type')})")
        return f

    @staticmethod
    def same(out: ItemCheck, what: str, planned, actual) -> None:
        if norm(planned) != norm(actual):
            out.differences.append(f"{what}: planned {planned!r}, in the org {actual!r}")

    def placed(self, module: str, layout: str, section: str, api: str, required: bool, out) -> None:
        self.need(f"layouts of {module}")
        lay = next((x for x in self.live.layouts.get(module, []) if x["name"] == layout), None)
        if not lay:
            out.differences.append(f"layout '{layout}' does not exist in {module}")
            return
        out.objects.append(f"layout:{lay['id']}")
        for sec in lay["sections"]:
            for f in sec["fields"]:
                if f.get("api_name") == api:
                    label = sec.get("display_label") or sec.get("name")
                    self.same(out, f"section of {api} in '{layout}'", section, label)
                    if bool(f.get("required")) != required:
                        out.differences.append(
                            f"{api} in '{layout}': planned required={required}, in the org {bool(f.get('required'))}"
                        )
                    out.evidence.append(f"{api} is in section '{label}' of layout '{layout}'")
                    return
        out.differences.append(f"{api} is not on layout '{layout}'")

    # ---- kinds

    def field(self, it: FieldItem, out: ItemCheck) -> None:
        f = self.find_field(it.module, it.api_name, out)
        if not f:
            return
        self.same(out, "type", it.data_type, f.get("data_type"))
        self.same(out, "label", it.field_label, f.get("field_label"))
        if it.picklist_values:
            used = {norm(v.get("display_value")) for v in f.get("pick_list_values") or [] if v.get("type") != "unused"}  # fmt: skip
            lost = [v for v in it.picklist_values if norm(v) not in used]
            if lost:
                out.differences.append(f"options missing or unused: {', '.join(lost)}")
            else:
                out.evidence.append(f"has the options {', '.join(it.picklist_values)}")
        if it.lookup_module:
            self.same(out, "looks up", it.lookup_module, f.get("lookup_module"))
        for p in it.placement:
            self.placed(it.module, p.layout, p.section, it.api_name, p.required, out)

    def picklist(self, it: PicklistChangeItem, out: ItemCheck) -> None:
        f = self.find_field(it.module, it.field_api_name, out)
        if not f:
            return
        rows = f.get("pick_list_values") or []

        def find(name: str) -> dict | None:
            return next((v for v in rows if norm(name) == norm(v.get("display_value"))), None)

        for v in it.add_values:
            row = find(v)
            if row and row.get("type") != "unused":
                out.evidence.append(f"option '{v}' exists (id {row.get('id')})")
            else:
                out.differences.append(f"option '{v}' is {'unused' if row else 'missing'}")
        for old, new in it.rename_values.items():
            if find(new) and not find(old):
                out.evidence.append(f"option '{old}' is now '{new}'")
            else:
                out.differences.append(f"option '{old}' was not renamed to '{new}'")
        for v in it.retire_values:
            row = find(v) or next((x for x in rows if norm(v) == norm(x.get("actual_value"))), None)
            if not row:
                out.evidence.append(f"option '{v}' no longer exists")
            elif row.get("type") == "unused":
                out.evidence.append(f"option '{v}' is marked unused")
            elif row.get("type") == "used":
                out.differences.append(f"option '{v}' is still in use")
            else:
                raise _Unread(f"Zoho did not say whether the option '{v}' is used")

    def module(self, it: ModuleItem, out: ItemCheck) -> None:
        if self.has_module(it.api_name, out):
            m = next(m for m in self.live.modules if m["api_name"] == it.api_name)
            out.objects.append(f"module:{it.api_name}")
            out.evidence.append(f"module {it.api_name} exists (id {m.get('id')})")
            self.same(out, "singular label", it.singular_label, m.get("singular_label"))
            self.same(out, "plural label", it.plural_label, m.get("plural_label"))

    def layout(self, it: LayoutItem, out: ItemCheck) -> None:
        if not self.has_module(it.module, out):
            return
        for p in it.field_placements:
            out.objects.append(f"field:{it.module}.{p.field}")
            self.placed(it.module, it.layout, p.section, p.field, p.required, out)

    def workflow(self, it: WorkflowItem, out: ItemCheck) -> None:
        self.need("workflow rules")
        name = _rule_name(it.title)
        rule = next((w for w in self.live.workflows if w.get("name") == name), None)
        if not rule:
            if self.live.source("workflow rules") != "checked":
                raise _Unread(f"no rule '{name}' found, but not every workflow rule could be read")
            out.status = "missing"
            out.differences.append(f"workflow rule '{name}' does not exist")
            return
        out.objects.append(f"workflow:{rule['id']}")
        active = bool((rule.get("status") or {}).get("active"))
        out.evidence.append(f"workflow rule '{name}' exists (id {rule['id']}, {'active' if active else 'inactive'})")  # fmt: skip
        if not active and not it.creates_inactive:
            out.differences.append("the rule is switched off")
        self.same(out, "module", it.module, (rule.get("module") or {}).get("api_name"))
        self.same(out, "trigger", it.trigger, (rule.get("execute_when") or {}).get("type"))
        conditions = rule.get("conditions") or [{}]
        if len(conditions) > 1:
            out.differences.append(f"planned 1 condition, in the org {len(conditions)}")
        criteria = (conditions[0].get("criteria_details") or {}).get("criteria")
        live, operators = _leaves(criteria)
        planned = {_leaf(c.field, c.comparator, c.value) for c in it.conditions}
        out.differences += [f"condition missing: {' '.join(x)}" for x in sorted(planned - live)]
        out.differences += [f"condition not in the plan: {' '.join(x)}" for x in sorted(live - planned)]  # fmt: skip
        if len(planned) > 1 and operators != {it.condition_operator}:
            out.differences.append(f"conditions joined with {'/'.join(sorted(operators)) or '?'}, planned {it.condition_operator}")  # fmt: skip
        if planned == live:
            out.evidence.append(f"its {len(planned)} condition(s) match the plan")
        self._actions(it, rule, out)

    def _actions(self, it: WorkflowItem, rule: dict, out: ItemCheck) -> None:
        updates = {str(u["id"]): u for u in self.live.field_updates}
        functions = {str(f["id"]): f["api_name"] for f in self.live.functions}
        live = []
        for a in rule_actions(rule):
            aid, kind = str(action_id(a)), a.get("type")
            if kind == "field_updates":
                u = updates.get(aid)
                if u is None:
                    raise _Unread("a field update of this rule could not be read")
                out.objects.append(f"action:field_updates:{aid}")
                live.append(("field_update", norm((u.get("field") or {}).get("api_name")), _value(u.get("value"))))  # fmt: skip
            elif kind == "functions":
                live.append(("function", norm(functions.get(aid) or a.get("name")), ""))
            elif not a.get("name"):
                raise _Unread(f"Zoho did not give the name of an action ({kind})")
            else:
                live.append((str(kind), norm(a["name"]), ""))
        planned = []
        for a in it.actions:
            if a.field_update:
                planned.append(("field_update", norm(a.field_update.field), _value(a.field_update.value)))  # fmt: skip
            elif a.task:
                planned.append(("tasks", norm(a.task.subject[:50]), ""))
                out.evidence.append("due date and priority of the task were not compared")
            elif a.function:
                planned.append(("function", norm(a.function), ""))
        for x in planned:
            if x in live:
                live.remove(x)
                out.evidence.append(f"runs {' '.join(p for p in x if p)}")
            else:
                out.differences.append(f"action missing: {' '.join(p for p in x if p)}")
        out.differences += [f"action not in the plan: {' '.join(p for p in x if p)}" for x in live]

    def function(self, it: FunctionItem, out: ItemCheck) -> None:
        self.need("Deluge functions")
        f = next((f for f in self.live.functions if f["api_name"] == it.name), None)
        if not f:
            out.status = "missing"
            out.differences.append(f"function {it.name} is not in the org")
            return
        out.objects.append(f"function:{f['id']}")
        out.evidence.append(f"function {it.name} exists (id {f['id']})")
        if self.codes.get(it.name) is None:
            raise _Unread("its code could not be read from the org")
        if self.left_from_testing(self.codes[it.name], out):
            return
        if it.name not in self.saved:
            raise _Unread("there is no saved code in this project to compare it with")
        if f["code_sha"] != sha(self.saved[it.name]):
            out.differences.append("the code in the org is not the code saved in this project")
            return
        out.evidence.append("its code is the code saved in this project")
        run = self.tests.get(it.name)
        if not run or not run["passed_this_code"]:
            out.evidence.append("no passed test run for this code")
        elif run["org"] == self.live.org:
            out.status = "test_passed"
            out.evidence.append(f"{run['passed']} test(s) passed in this org on {run['at'][:10]}")
        else:
            out.evidence.append(
                f"this code passed {run['passed']} test(s) in '{run['org']}', not here"
            )


def _value(raw) -> str:
    return ",".join(sorted(norm(v) for v in raw)) if isinstance(raw, list) else norm(raw)


def _leaf(field: str, comparator: str, value) -> tuple[str, str, str]:
    special = isinstance(value, str) and value.startswith("${")
    return field, norm(comparator), value if special else _value(value)


def _leaves(criteria) -> tuple[set[tuple[str, str, str]], set[str]]:
    if not criteria:
        return set(), set()
    if "group" in criteria:
        found, operators = set(), set()
        if len(criteria["group"]) > 1:
            operators.add(str(criteria.get("group_operator")).lower())
        for c in criteria["group"]:
            a, b = _leaves(c)
            found, operators = found | a, operators | b
        return found, operators
    f = criteria.get("field")
    if not isinstance(f, dict) or not f.get("api_name"):
        raise _Unread("a condition has a format this tool does not know")
    return {_leaf(f["api_name"], str(criteria.get("comparator")), criteria.get("value"))}, set()


def combine(statuses: list[str]) -> str:
    """A requirement is as done as its least finished part."""
    return min(statuses, key=RANK.index)
