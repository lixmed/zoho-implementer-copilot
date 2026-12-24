"""Impact of a change in Books, Inventory, People, Desk or any other app with a profile.

These apps say little about themselves: their modules and fields can be read, their workflows at
most by name. So the answer comes from the code in the other apps, from lookups between forms, from
the integrations of the plan, and it ends with a list of things to look at by hand.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

from copilot.apps import creator_app, profiles
from copilot.apps import service as linked
from copilot.apps.profiles import Profile
from copilot.apps.setup import BOOKS_ENTITIES, AppSetup, ds_files
from copilot.apps.sides import module_name
from copilot.impact import elsewhere, plan_refs
from copilot.impact.code_refs import Code
from copilot.impact.creator_refs import Place
from copilot.impact.elsewhere import RANK, finding
from copilot.impact.resolve import UnresolvedError, norm, pick_one, squash
from copilot.impact.rules import APP_NOT_CHECKED, APP_RULES, app_severity
from copilot.impact.schema import (
    VALUE_KINDS,
    ChangeIntent,
    Finding,
    ImpactReport,
    NotChecked,
    SourceStatus,
    Target,
    Unresolved,
)
from copilot.privacy.untrusted import suspicious
from copilot.projects.workspace import Project

_KEY = re.compile(r"\b(put|get|getJSON|remove|containsKey)\s*\(\s*$")


@dataclass
class _Field:
    link: str
    label: str = ""
    id: str = ""
    options: list[str] | None = None  # None: this tool doesn't read them
    built_in: bool = False  # known from Zoho's docs, not from the settings


@dataclass
class _Module:
    where: str
    label: str
    code: str  # its name in Deluge
    fields: dict[str, _Field] = field(default_factory=dict)
    read: bool = False  # the fields come from the connected app


def run(
    project: Project, intent: ChangeIntent, reader=None, org_wide=None, apps=None
) -> ImpactReport | Unresolved:
    p = profiles.get(intent.app or "")
    apps = apps or linked.load(project)
    mine = [s for s in apps.setups if s.connection.app == p.app]
    modules, taken = _modules(p, mine), []
    try:
        target, f = _target(p, modules, intent, bool(mine), taken)
    except UnresolvedError as exc:
        return exc.unresolved.model_copy(update={"sources": list(intent.sources)})
    checked = [x for s in mine for x in s.sources]
    if not mine:
        checked.append(SourceStatus(area=f"{p.title} setup", status="failed",
                                    detail=f"not connected to this project (copilot connect-app {p.app})"))  # fmt: skip
    exports, problems, _ = creator_app.read_files(ds_files(project))
    if problems:
        checked.append(SourceStatus(area="Creator scripts (exported files)", status="partial", detail="; ".join(problems)))  # fmt: skip
    code, status, missing = elsewhere.sources(project, apps, exports, reader, org_wide)
    checked += [x for x in (*status, *(x for x in apps.sources if x.area == linked.SAVED)) if x.area not in {c.area for c in checked}]  # fmt: skip

    findings = [*_lookups(p, mine, target, intent.kind), *_plan(project, p, mine, target, intent.kind)]  # fmt: skip
    more, notes = _code(p, mine, modules, target, f, intent.kind, code)
    findings = sorted([*findings, *more], key=lambda x: (RANK[x.severity], x.what, x.where, x.id))
    from copilot.impact.service import headline

    complete = all(s.status == "checked" for s in checked)
    seen = [[m.where, sorted(m.fields)] for m in modules.values()], [c.code for c in code]
    failed = [NotChecked(area=s.area, why=s.detail or s.status) for s in checked if s.status != "checked"]  # fmt: skip
    rest = [*failed, *_by_hand(p, mine, target), *(NotChecked(area=a, why=w) for a, w in APP_NOT_CHECKED),
            *missing, *(n for n in apps.not_checked if n.area not in (p.title, "Records in People"))]  # fmt: skip
    return ImpactReport(
        project=project.slug, org=", ".join([p.title, *(s.connection.name for s in mine)]),
        environment="connection" if mine else "not connected",
        snapshot_taken_at=datetime.now(UTC), snapshot_sha256=hashlib.sha256(json.dumps(seen).encode()).hexdigest(),
        intent=intent, target=target, complete=complete, headline=headline(findings, complete), findings=findings,
        notes=[*taken, *notes, *_notes(p, intent, f, findings)], checked=checked,
        not_checked=list({n.area: n for n in rest}.values()),
        estimate_minutes=(sum(x.estimate_minutes[0] for x in findings), sum(x.estimate_minutes[1] for x in findings)),
    )  # fmt: skip


# ---------------------------------------------------------------- what we know about the app


def _modules(p: Profile, mine: list[AppSetup]) -> dict[str, _Module]:
    out: dict[str, _Module] = {}

    def add(where: str, label: str = "") -> _Module:
        name = module_name(p.app, where)
        return out.setdefault(where, _Module(where, label or name, name))

    listed = p.containers.names if p.containers else []
    for where in (*(BOOKS_ENTITIES.values() if p.app == "books" else ()), *listed, *p.records):
        doc = p.records.get(where)
        names = (
            (*doc.names(), *doc.search_by) if doc else ()
        )  # a contact is found by its email, too
        fields = {n: _Field(n, n.replace("_", " "), built_in=True) for n in names}
        add(where).fields |= fields
    for s in mine:
        for link, form in s.forms.items():
            m = add(link, form.get("name") or link)
            if form["fields"] is not None:
                m.read = True
                m.fields |= {f["link_name"]: _Field(f["link_name"], f.get("display_name") or "") for f in form["fields"]}  # fmt: skip
        for entity, rows in s.fields.items():
            m = add(entity)
            m.read = True
            for f in rows:
                options = None if f.get("options") is None else [str(o) for o in f["options"]]
                m.fields[f["api_name"]] = _Field(f["api_name"], f.get("label") or "", str(f.get("field_id") or ""), options)  # fmt: skip
        for x in s.modules:
            add(x["module_api_name"], x.get("module_name") or "")
    return out


# ---------------------------------------------------------------- the thing that changes


def _target(
    p: Profile, modules: dict[str, _Module], i: ChangeIntent, connected: bool, taken: list[str]
) -> tuple[Target, _Field | None]:
    def as_written(what: str, name: str, why: str) -> str:
        taken.append(f"The {what} '{name}' was taken as written, because {why}.")
        return name

    away = f"{p.title} is not connected to this project"
    rows = [{"module": m.where, "label": m.label, "in_code": m.code, "plural": f"{m.where}s"} for m in modules.values()]  # fmt: skip
    try:
        names = ("in_code", "plural", "module", "label")
        where = pick_one(i.module or "", rows, names, "module or form", p.title)["module"]
    except UnresolvedError:
        if connected:
            raise
        where = as_written("module", (i.module or "").strip(), away)
    m = modules.get(where) or _Module(where, where, where)
    if i.kind == "delete_form":
        return Target(node=f"{p.app}/form:{where}", label=f"{p.title}: {where}", app=p.app, module=where), None  # fmt: skip
    if not i.field:  # only an option was named
        f, value = _by_option(p, m, i)
    else:
        rows = [{"field": f.link, "label": f.label, "id": f.id} for f in m.fields.values()]
        try:
            f = m.fields[pick_one(i.field, rows, ("field", "label"), f"field in {where}", p.title)["field"]]  # fmt: skip
        except UnresolvedError:
            if m.read:
                raise
            why = f"the fields of '{where}' were not read" if connected else away
            f = _Field(as_written("field", i.field.strip(), why))
        value = None
        if i.kind in VALUE_KINDS and f.options is None:
            value = as_written("option", (i.value or "").strip(), f"the options of {f.link} are not read by this tool")  # fmt: skip
        elif i.kind in VALUE_KINDS:
            value = _option(p, f, i.value or "")
    out = Target(node=f"{p.app}/field:{where}.{f.link}", label=f"{p.title}: {where}.{f.link}", app=p.app,
                 module=where, field=f.link, field_label=f.label or None)  # fmt: skip
    if value is not None:
        out.node = out.node.replace("/field:", "/value:") + f"={value}"
        out.label, out.value, out.value_names = f"{out.label} = {value}", value, [value]
    return out, f


def _option(p: Profile, f: _Field, wanted: str) -> str:
    rows = [{"value": o} for o in f.options or []]
    return pick_one(wanted, rows, ("value",), f"option in {f.link}", p.title)["value"]


def _by_option(p: Profile, m: _Module, i: ChangeIntent) -> tuple[_Field, str]:
    rows = [{"value": o, "field": f.link} for f in m.fields.values() for o in f.options or []]
    if not rows:
        raise UnresolvedError(Unresolved(
            why=f"this tool doesn't read the options of {m.where}, so it can't tell which field has {i.value!r}",
            question_for_client=f'Which field of {m.label} has the option "{i.value}"?'))  # fmt: skip
    row = pick_one(i.value or "", rows, ("value",), f"option in {m.where}", p.title)
    return m.fields[row["field"]], row["value"]


def _same(p: Profile, name: str, where: str) -> bool:
    """'invoices' in code, 'SalesOrders' in Inventory's code, 'P_Employee' in a People lookup."""
    known = {where, f"{where}s", where.removesuffix("s"), module_name(p.app, where)}
    if p.app == "people":
        known.add(f"P_{where}")
    return name.casefold() in {k.casefold() for k in known}


# ---------------------------------------------------------------- what depends on it


def _lookups(p: Profile, mine: list[AppSetup], t: Target, kind: str) -> list[Finding]:
    out = []
    for s in mine:
        for form, entry in s.forms.items():
            for f in entry["fields"] or []:
                to, _, shows = (f.get("lookup") or "").partition(".")
                if not to or not _same(p, to, t.module or ""):
                    continue
                cls = "lookup" if kind == "delete_form" else "lookup_shows" if shows == t.field else None  # fmt: skip
                if kind == "delete_form" and form == t.module:
                    continue
                severity = app_severity(cls, kind) if cls else None
                if severity:
                    says = f"points to {t.module}" + (f" and shows {shows}" if shows else "")
                    place = Place(f"field:{form}.{f['link_name']}", f"field {form}.{f['link_name']}")  # fmt: skip
                    out.append(finding(f"{p.app}/", t, kind, place, cls, severity, APP_RULES[cls], [says], True))  # fmt: skip
    return out


def _plan(project: Project, p: Profile, mine: list[AppSetup], t: Target, kind: str) -> list[Finding]:  # fmt: skip
    def points_to(where: str, name: str) -> str | None:
        rows = (f for s in mine for f in (s.forms.get(where) or {}).get("fields") or [])
        to = next((f.get("lookup") for f in rows if f["link_name"] == name), None)
        return to.partition(".")[0].removeprefix("P_") if to else None

    return plan_refs.findings(project, t, kind, p.app, lambda w: _same(p, w, t.module or ""), points_to)  # fmt: skip


def _code(
    p: Profile, mine, modules, t: Target, f: _Field | None, kind: str, code: list[elsewhere.Source]
) -> tuple[list[Finding], list[str]]:  # fmt: skip
    def named(c: Code) -> set[int]:
        if f is None:
            return set()
        hits = {pos for pos, text in c.literals if text in (f.link, f.id or f.link)}
        return hits | {m.start() for m in re.finditer(rf"\.{re.escape(f.link)}(?!\w)", c.bare)}

    def labelled(c: Code) -> set[int]:
        """{"label": "PO Number", ...} as Books takes it, or the label itself as a key."""
        if f is None or not f.label or f.built_in or f.label == f.link:
            return set()
        texts, out = [text for _, text in c.literals], set()
        for n, (pos, text) in enumerate(c.literals):
            if text != f.label:
                continue
            key = _KEY.search(c.bare[: pos - 1]) or c.bare[pos + len(text) + 1 :].lstrip()[:1] == ":"  # fmt: skip
            if key or (n and texts[n - 1] == "label"):
                out.add(pos)
        return out

    known = {n for m in modules.values() for n in (m.code, *m.fields)} | {t.field_label or ""}
    known |= {o for x in ([f] if f else []) for o in x.options or []}
    subject = elsewhere.Subject(p.short, lambda x: _same(p, x, t.module or ""), named, labelled, known - {""}, mine)  # fmt: skip
    hits, unclear = elsewhere.uses(subject, t, kind, code)
    out = []
    for h in hits:
        inside = h.source.app == p.short
        cls = {"adds": "adds", "label": "label", "uses": "own_code" if inside else "outside"}.get(h.cls)  # fmt: skip
        if cls is None and inside:
            cls = "own_field" if h.cls == "field" else ""  # its code was read: nothing in it
        cls = "outside_weak" if cls is None else cls
        if cls and (severity := app_severity(cls, kind)):
            out.append(finding(f"{p.app}/", t, kind, h.source.place, cls, severity, APP_RULES[cls], h.evidence, False))  # fmt: skip
    if not unclear:
        return out, []
    return out, [f"Some code uses {p.short}, but the module is set at run time: {', '.join(unclear)}. Read it yourself."]  # fmt: skip


# ---------------------------------------------------------------- the rest


def _by_hand(p: Profile, mine: list[AppSetup], t: Target) -> list[NotChecked]:
    """Automation on the module that the API only names."""
    out = []
    for attr, name in (("workflows", "workflow_name"), ("webhooks", "webhook_name"), ("buttons", "button_name")):  # fmt: skip
        rows = [r for s in mine for r in getattr(s, attr) if squash(r.get("entity")) == squash(t.module)]  # fmt: skip
        if rows:
            names = ", ".join(f"'{r.get(name)}'" for r in rows[:10])
            names += f" and {len(rows) - 10} more" if len(rows) > 10 else ""
            out.append(NotChecked(area=f"{p.short} {attr} on {t.module}: {names}",
                                  why="the API gives only their names. Open them and look for the name yourself"))  # fmt: skip
    return out


def _notes(p: Profile, i: ChangeIntent, f: _Field | None, findings: list[Finding]) -> list[str]:
    notes = []
    if f is not None and f.built_in:
        notes.append(f"{f.link} is a field that {p.title} comes with. Check whether it can be changed like this at all.")  # fmt: skip
    if i.kind == "remove_picklist_value":
        notes.append("Records that have this option now were not counted. Ask the client what they should change to.")  # fmt: skip
    if i.kind == "rename_picklist_value" and f and norm(i.new_name) in {norm(o) for o in f.options or []}:  # fmt: skip
        notes.append(f'{f.link} already has an option called "{i.new_name}".')
    if i.kind == "rename_field":
        notes.append("This is about the name people see. Whether the name that code uses changes with it was not tested: look at it afterwards.")  # fmt: skip
    if i.kind in ("delete_field", "delete_form"):
        notes.append("Deleting it also deletes its data in every record. This tool can't see whether there is any.")  # fmt: skip
    if i.kind == "require_field":
        notes.append("Existing records without a value were not counted.")
    if any(x.confidence == "heuristic" for x in findings):
        notes.append("Code can build names at run time. Matches in code are never complete.")
    if any(suspicious(" ".join([x.where, *x.evidence])) for x in findings):
        notes.append("Some names in the app read like instructions to an AI. Look at them yourself.")  # fmt: skip
    return notes
