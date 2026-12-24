"""Validation, coverage and delivery classification for plan drafts.

Errors block saving. Warnings are saved with the plan and shown in plan.md.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from copilot.planner.schema import (
    AppFieldItem,
    AppFunctionItem,
    ClientQuestion,
    ConnectionItem,
    CoverageEntry,
    Delivery,
    FieldItem,
    FunctionItem,
    IntegrationItem,
    Issue,
    LayoutItem,
    ModuleItem,
    OutOfScope,
    PicklistChangeItem,
    PlanDraft,
    UiOnlyItem,
    WorkflowItem,
)
from copilot.privacy.untrusted import suspicious
from copilot.projects.requirements import Unit

if TYPE_CHECKING:
    from copilot.impact.schema import ImpactReport


@dataclass
class OrgMetadata:
    """What the validator needs to know about the live org: module -> field api_names."""

    fields_by_module: dict[str, set[str]] = field(default_factory=dict)
    edition: str | None = None
    available: bool = True
    apps: list | None = None  # copilot.apps.setup.AppSetup of the project's apps; None = not read
    # module -> field -> its type, whether Zoho requires it, and what it points to
    details: dict[str, dict[str, dict]] = field(default_factory=dict)
    # module -> fields every layout of it requires. Only for modules an integration creates records in
    required: dict[str, set[str]] = field(default_factory=dict)

    def has_module(self, module: str) -> bool:
        return module in self.fields_by_module

    def has_field(self, module: str, field_api: str) -> bool:
        return field_api in self.fields_by_module.get(module, set())


def expand_ranges(entries: list[OutOfScope], units: list[Unit]) -> list[OutOfScope]:
    """'chat:12-57' as one entry per unit. A file nobody has read is never covered by a range: it
    has to be named."""
    out = []
    for e in entries:
        m = re.fullmatch(r"(.+):(\d+)-(\d+)", e.unit_id)
        inside = [
            u.id for u in units
            if m and u.doc == m[1] and not u.unread and int(m[2]) <= int(u.id.rsplit(":", 1)[1]) <= int(m[3])
        ]  # fmt: skip
        out += [e.model_copy(update={"unit_id": i}) for i in inside] or [e]
    return out


def unread_error(unit_id: str, instead: str) -> str:
    return (f"{unit_id} is a file that has not been read, so nothing can be built from it. "
            f"Ask about it in a question, or list it in {instead} with a reason")  # fmt: skip


def delivery_for(item) -> Delivery:
    """Phase 0 coverage table, encoded. See docs/zoho-api-coverage.md section 9."""
    if isinstance(item, (ConnectionItem, UiOnlyItem, IntegrationItem)):
        return "handoff"
    if isinstance(item, (AppFieldItem, AppFunctionItem)):
        return "api" if item.app == "books" else "handoff"
    if isinstance(item, LayoutItem):
        # new layouts have no API; edits need structured placements to be applied by the Builder
        return "api" if (not item.create_new and item.field_placements) else "handoff"
    if isinstance(item, WorkflowItem):
        # needs structured conditions, and only field-update/task actions have verified formats
        # (function attachment, email templates and webhooks stay handoff steps)
        return "api" if item.api_ready() else "handoff"
    return "api"  # field, picklist_change, module, function (code deploy)


def compute_coverage(draft: PlanDraft, units: list[Unit]) -> list[CoverageEntry]:
    by_unit_work: dict[str, list[str]] = defaultdict(list)
    by_unit_questions: dict[str, list[str]] = defaultdict(list)
    for item in draft.items:
        for s in item.sources:
            by_unit_work[s].append(item.id)
    for t in draft.tickets:
        for s in t.sources:
            by_unit_work[s].append(t.id)
    for q in draft.questions:
        for s in q.sources:
            by_unit_questions[s].append(q.id)
    oos = {o.unit_id: o for o in draft.out_of_scope}

    out = []
    for u in units:
        work, questions = by_unit_work.get(u.id, []), by_unit_questions.get(u.id, [])
        if work:
            note = f"open question: {', '.join(questions)}" if questions else None
            out.append(
                CoverageEntry(unit_id=u.id, status="covered", refs=work + questions, note=note)
            )
        elif questions:
            out.append(CoverageEntry(unit_id=u.id, status="needs_clarification", refs=questions))
        elif u.id in oos:
            o = oos[u.id]
            out.append(CoverageEntry(unit_id=u.id, status="out_of_scope", note=o.reason,
                                     nothing_asked=o.nothing_asked))  # fmt: skip
        else:
            out.append(CoverageEntry(unit_id=u.id, status="not_addressed"))
    return out


def _split_ref(ref: str) -> tuple[str, str] | None:
    parts = ref.split(".")
    return (parts[0], parts[1]) if len(parts) == 2 and all(parts) else None


BOOKS_TYPES = {"string", "number", "amount", "date", "dropdown", "check_box", "multiline", "email",
               "url", "phone", "percent", "decimal", "lookup", "autonumber", "formula", "image", "attachment"}  # fmt: skip


def _in_crm(item) -> bool:
    """Does it name anything in CRM that could be compared with an org?"""
    if isinstance(item, IntegrationItem):
        return "crm" in (item.source_app, item.target_app)
    return not isinstance(item, (AppFieldItem, AppFunctionItem, ConnectionItem))


def app_item_name(i) -> str:
    return f"{i.app}:{i.where}.{i.label if isinstance(i, AppFieldItem) else i.name}"


def check_app_item(i, apps: list | None) -> list[tuple[str, str]]:
    """Does the place exist in the connected app, and is the field new there?"""
    from copilot.apps import profiles
    from copilot.apps.setup import BOOKS_ENTITIES

    if i.app not in profiles.all_profiles():
        return [
            (
                "error",
                f"unknown app '{i.app}' (known: {', '.join(sorted(profiles.all_profiles()))})",
            )
        ]
    name, out = profiles.short(i.app), []
    if isinstance(i, AppFieldItem) and i.app == "books" and i.data_type not in BOOKS_TYPES:
        out.append(
            (
                "error",
                f"Books has no field type {i.data_type!r} (one of: {', '.join(sorted(BOOKS_TYPES))})",
            )
        )
    if isinstance(i, AppFieldItem) and i.data_type in ("dropdown",) and not i.options:
        out.append(("warning", "a dropdown without options"))
    mine = [s for s in apps or [] if s.connection.app == i.app]
    if not mine:
        return out + [
            ("warning", f"no {profiles.title(i.app)} connected, so '{i.where}' was not checked")
        ]
    if i.app == "books":
        entities = set(BOOKS_ENTITIES.values()) | {
            m.get("module_api_name") for s in mine for m in s.modules
        }
        if i.where not in entities:
            out.append(("error", f"Books has no entity '{i.where}' this tool knows"))
        elif isinstance(i, AppFieldItem):
            labels = {
                f.get("label", "").casefold() for s in mine for f in s.fields.get(i.where, [])
            }
            if i.label.strip().casefold() in labels:
                out.append(("error", f"Books already has a field '{i.label}' on {i.where}"))
        if isinstance(i, AppFunctionItem) and any(
            f.api_name == i.name for s in mine for f in s.functions
        ):
            out.append(("error", f"Books already has a function '{i.name}'"))
        return out
    if i.app == "creator":
        app, _, form = i.where.partition("/")
        entry = next((s.apps[app] for s in mine if app in s.apps), None)
        if entry is None:
            return out + [("error", f"the connected Creator workspace has no app '{app}'")]
        if isinstance(i, AppFieldItem):
            forms = entry["forms"] or {}
            if form not in forms:
                return out + [("error", f"the Creator app '{app}' has no form '{form}'")]
            names = {
                (f.get("display_name") or "").strip().casefold()
                for f in forms[form]["fields"] or []
            }
            if i.label.strip().casefold() in names:
                out.append(("error", f"the form '{form}' already has a field '{i.label}'"))
        return out
    entry = next((s.forms[i.where] for s in mine if i.where in s.forms), None)
    if entry is None:
        return out + [("error", f"{name} has no form '{i.where}'")]
    if isinstance(i, AppFieldItem):
        names = {(f.get("display_name") or "").strip().casefold() for f in entry["fields"] or []}
        if i.label.strip().casefold() in names:
            out.append(("error", f"the {name} form '{i.where}' already has a field '{i.label}'"))
    return out


def reports_in_scope(
    draft: PlanDraft, units: list[Unit], reports: Iterable[ImpactReport]
) -> list[ImpactReport]:
    """Leave out changes the client no longer wants (every sentence asking for them is out of
    scope or gone)."""
    wanted = {u.id for u in units} - {o.unit_id for o in draft.out_of_scope}
    return [r for r in reports if wanted & set(r.intent.sources)]


def impact_issues(draft: PlanDraft, units: list[Unit], reports: list[ImpactReport]) -> list[Issue]:
    """Every high-severity finding needs an answer in the plan. Checked by code, not by the model."""
    issues = []

    def add(level: str, ref: str | None, message: str) -> None:
        issues.append(Issue(level=level, ref=ref, message=message))

    known = {f.id for r in reports for f in r.findings}
    answered = {a.finding_id for a in draft.accepted_risks}
    for obj in (*draft.items, *draft.questions, *draft.tickets):
        answered |= set(obj.addresses)
        for fid in obj.addresses:
            if fid not in known:
                add(
                    "error",
                    obj.id,
                    f"addresses {fid!r}, which is not in the latest impact analysis",
                )
    for a in draft.accepted_risks:
        if a.finding_id not in known:
            add(
                "error",
                a.finding_id,
                "accepted risk for a finding that is not in the latest impact analysis",
            )
        if not a.reason.strip():
            add("error", a.finding_id, "accepted risk without a reason")
    for r in reports_in_scope(draft, units, reports):
        for f in r.high():
            if f.id not in answered:
                add(
                    "error",
                    f.id,
                    f"high-severity impact not handled: {f.what}: {f.where}. List it in "
                    "`addresses` of an item, question or ticket, or in accepted_risks with a reason",
                )
        if not r.complete:
            add(
                "warning",
                None,
                f"impact analysis v{r.version} ({r.target.label}) is INCOMPLETE: "
                "some areas could not be read, so there may be more references",
            )
    analyzed = {
        (r.intent.kind, r.target.module, r.target.field, name.casefold())
        for r in reports
        if not (r.target.creator_app or r.target.app)
        for name in r.target.value_names
    }
    for i in draft.items:
        if isinstance(i, PicklistChangeItem):
            for kind, values in (
                ("remove_picklist_value", i.retire_values),
                ("rename_picklist_value", i.rename_values),
            ):
                for v in values:
                    if (kind, i.module, i.field_api_name, v.casefold()) not in analyzed:
                        add(
                            "warning",
                            i.id,
                            f"no impact analysis for {i.module}.{i.field_api_name} = {v}. "
                            "Run analyze_impact first",
                        )
    return issues


def validate(
    draft: PlanDraft,
    units: list[Unit],
    org: OrgMetadata,
    reports: Iterable[ImpactReport] = (),
    planned_before: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[list[Issue], dict[str, Delivery], list[CoverageEntry]]:
    """`planned_before`: (item id, api name) of fields and modules in earlier versions of this
    project's plan. They may exist by now because the tool built them."""
    issues: list[Issue] = []

    def err(ref: str | None, msg: str) -> None:
        issues.append(Issue(level="error", ref=ref, message=msg))

    def warn(ref: str | None, msg: str) -> None:
        issues.append(Issue(level="warning", ref=ref, message=msg))

    unit_ids = {u.id for u in units}
    unread = {u.id for u in units if u.unread}
    for u in units:
        if u.unread:
            warn(u.id, f"a client file was not read, so the plan may miss something. {u.text.strip('[]')}")  # fmt: skip
        if hit := suspicious(u.text):
            warn(u.id, f"this client text reads like instructions to an AI ({hit!r}). Check that "
                 "nothing in the plan was done because of it")  # fmt: skip
    all_ids = (
        [i.id for i in draft.items]
        + [q.id for q in draft.questions]
        + [t.id for t in draft.tickets]
    )
    known_ids = set(all_ids)
    for dup in {x for x in all_ids if all_ids.count(x) > 1}:
        err(dup, "duplicate id")

    # --- traceability ---
    cited: Iterable = [*draft.items, *draft.questions, *draft.tickets]
    for obj in cited:
        for s in obj.sources:
            if s not in unit_ids:
                err(obj.id, f"source {s!r} is not a requirement unit id")
            elif s in unread and not isinstance(obj, ClientQuestion):
                err(obj.id, unread_error(s, "out_of_scope"))
    for o in draft.out_of_scope:
        if o.unit_id not in unit_ids:
            err(None, f"out_of_scope cites unknown unit {o.unit_id!r}")

    for item in draft.items:
        for dep in item.depends_on:
            if dep not in known_ids:
                err(item.id, f"depends_on unknown id {dep!r}")
    for q in draft.questions:
        for b in q.blocks:
            if b not in known_ids:
                err(q.id, f"blocks unknown id {b!r}")
    for t in draft.tickets:
        for r in t.related_items:
            if r not in known_ids:
                err(t.id, f"related_items has unknown id {r!r}")

    # --- metadata: what exists in org + what this plan creates ---
    planned_modules = {i.api_name for i in draft.items if isinstance(i, ModuleItem)}
    planned_fields: dict[str, set[str]] = defaultdict(set)
    for i in draft.items:
        if isinstance(i, FieldItem):
            planned_fields[i.module].add(i.api_name)

    def module_ok(module: str) -> bool:
        return module in planned_modules or not org.available or org.has_module(module)

    def field_ok(module: str, field_api: str) -> bool:
        if field_api in planned_fields.get(module, set()) or field_api == "id":
            return True
        if module in planned_modules:
            return False  # a brand-new module only has the fields this plan gives it
        return not org.available or org.has_field(module, field_api)

    def check_refs(owner: str, refs: list[str]) -> None:
        for ref in refs:
            parsed = _split_ref(ref)
            if not parsed:
                err(owner, f"field reference {ref!r} must look like 'Module.Field_Api_Name'")
            elif not module_ok(parsed[0]):
                err(owner, f"module {parsed[0]!r} does not exist in the org or this plan")
            elif not field_ok(*parsed):
                err(owner, f"field {ref!r} does not exist in the org or this plan")

    if not org.available and any(_in_crm(i) for i in draft.items):
        warn(None, "org metadata unavailable: field/module names were NOT checked against the org")

    planned_links = {i.link_name for i in draft.items if isinstance(i, ConnectionItem)}
    for i in draft.items:
        if isinstance(i, FieldItem):
            if not module_ok(i.module):
                err(i.id, f"module {i.module!r} does not exist in the org or this plan")
            elif not org.available or not org.has_field(i.module, i.api_name):
                pass
            elif (i.id, f"{i.module}.{i.api_name}") in planned_before:
                warn(
                    i.id,
                    f"{i.module}.{i.api_name} is already in the org (planned in an earlier version)",
                )
            else:
                err(i.id, f"{i.module}.{i.api_name} already exists in the org; reuse or rename")
            if i.data_type == "lookup" and not i.lookup_module:
                err(i.id, "lookup field needs lookup_module")
            if i.lookup_module and not module_ok(i.lookup_module):
                err(i.id, f"lookup_module {i.lookup_module!r} does not exist")
            if i.data_type in ("picklist", "multiselectpicklist") and not i.picklist_values:
                warn(i.id, "picklist without values")
        elif isinstance(i, PicklistChangeItem):
            check_refs(i.id, [f"{i.module}.{i.field_api_name}"])
        elif isinstance(i, ModuleItem):
            if org.available and org.has_module(i.api_name):
                if (i.id, i.api_name) in planned_before:
                    warn(
                        i.id,
                        f"module {i.api_name!r} is already in the org (planned in an earlier version)",
                    )
                else:
                    err(i.id, f"module {i.api_name!r} already exists")
            warn(i.id, "custom modules via API need Enterprise edition or higher (500 credits)")
        elif isinstance(i, LayoutItem):
            if not module_ok(i.module):
                err(i.id, f"module {i.module!r} does not exist in the org or this plan")
            check_refs(i.id, [f"{i.module}.{p.field}" for p in i.field_placements])
            if not i.create_new and not i.field_placements:
                warn(
                    i.id,
                    "no field_placements: stays a handoff step (the Builder can't apply free text)",
                )
        elif isinstance(i, WorkflowItem):
            if not module_ok(i.module):
                err(i.id, f"module {i.module!r} does not exist in the org or this plan")
            check_refs(i.id, i.criteria_fields)
            check_refs(i.id, [f"{i.module}.{c.field}" for c in i.conditions])
            for a in i.actions:
                check_refs(i.id, a.uses_fields)
                if a.field_update:
                    check_refs(i.id, [f"{i.module}.{a.field_update.field}"])
            if any(a.type == "email_notification" for a in i.actions):
                warn(i.id, "email notification needs an existing email template (no create API)")
            fn_actions = [a for a in i.actions if a.type == "function" and a.function]
            planned_fns = {f.name: f for f in draft.items if isinstance(f, FunctionItem)}
            for a in fn_actions:
                f = planned_fns.get(a.function)
                if f is not None and f.category != "automation":
                    err(
                        i.id,
                        f"function {a.function!r} is {f.category}; workflows can only call automation functions",
                    )
            if fn_actions:
                warn(i.id, "EXPERIMENTAL function attachment: the rule will be created INACTIVE; "
                     "check the function's argument mapping in Zoho before activating it")  # fmt: skip
            if not i.api_ready():
                reasons = []
                if not i.conditions:
                    reasons.append("no structured conditions")
                if i.trigger not in ("create", "edit", "create_or_edit", "delete"):
                    reasons.append(f"trigger {i.trigger!r} not supported by the Builder")
                reasons += [f"{a.type} action" for a in i.actions if not a.api_ready()]
                warn(i.id, "stays a handoff step: " + ", ".join(reasons))
        elif isinstance(i, FunctionItem):
            check_refs(i.id, i.uses_fields)
            for link in i.connections:
                if link not in planned_links:
                    warn(
                        i.id,
                        f"connection {link!r} not in this plan; it must already exist in "
                        "the org (cannot be checked via API)",
                    )
        elif isinstance(i, (AppFieldItem, AppFunctionItem)):
            before = (i.id, app_item_name(i)) in planned_before
            for level, message in check_app_item(i, org.apps):
                if level == "error" and before and " already has a " in message:
                    warn(i.id, f"{message} (planned in an earlier version)")
                else:
                    (err if level == "error" else warn)(i.id, message)
        elif isinstance(i, IntegrationItem):
            from copilot.apps import integrate

            for level, message in integrate.check(i, draft.items, org):
                (err if level == "error" else warn)(i.id, message)
        elif isinstance(i, ConnectionItem):
            for s in i.scopes:
                if not s.reason.strip():
                    err(i.id, f"scope {s.scope} has no reason")
            if any(s.scope.endswith(".ALL") for s in i.scopes):
                warn(i.id, "uses an .ALL scope; is a narrower scope enough?")

    issues += impact_issues(draft, units, list(reports))

    # --- delivery and coverage ---
    delivery = {i.id: delivery_for(i) for i in draft.items}
    for q in draft.questions:
        for b in q.blocks:
            if b in delivery:
                delivery[b] = "decision"

    coverage = compute_coverage(draft, units)
    missing = [c.unit_id for c in coverage if c.status == "not_addressed"]
    if missing:
        shown = ", ".join(missing[:15]) + (" ..." if len(missing) > 15 else "")
        err(
            None,
            f"{len(missing)} requirement unit(s) not addressed: {shown}. Cite them from an "
            "item, question or ticket, or list them in out_of_scope with a reason.",
        )
    return issues, delivery, coverage
