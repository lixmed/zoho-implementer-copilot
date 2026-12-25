"""Impact of a change in a Zoho Creator app: its other forms, reports, workflows, scripts and pages,
and code in CRM, Books and other Creator apps that uses it.

Read-only. Forms and fields come from the metadata API if the app is connected. Everything else has
no API and comes from the app's exported .ds file. Without that file a report is never complete.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime

from copilot.apps import creator_app, links
from copilot.apps import service as linked
from copilot.apps.creator_app import App
from copilot.apps.setup import ds_dir, ds_files
from copilot.impact import collect
from copilot.impact.code_refs import Code
from copilot.impact.creator_refs import (
    Finder,
    Place,
    function_place,
    report_place,
    scripts,
    workflow_place,
)
from copilot.impact.resolve import UnresolvedError, norm, pick_one
from copilot.impact.rules import (
    CREATOR_NOT_CHECKED,
    CREATOR_RULES,
    CREATOR_WORKFLOW_RULES,
    INACTIVE_MINUTES,
    Rule,
    creator_severity,
)
from copilot.impact.schema import (
    VALUE_KINDS,
    ChangeIntent,
    Finding,
    FunctionSource,
    ImpactReport,
    NotChecked,
    SourceStatus,
    Target,
    Unresolved,
)
from copilot.privacy.untrusted import suspicious
from copilot.projects.workspace import Project

_RANK = {"high": 0, "medium": 1, "low": 2}
# What the export states itself. The rest is found by reading code.
_EXACT = {"lookup", "lookup_shows", "lookup_filter", "two_way", "default", "report_of", "filter", "column",
          "sort", "workflow_of", "trigger", "hides", "permission"}  # fmt: skip
_READS = ("filter", "trigger", "condition", "code")
_PLACE = "the Creator app"


@dataclass
class _Apps:
    """Every Creator app of the project."""

    exports: list[App]
    connected: list[App]
    sources: list[SourceStatus] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def pick(self, wanted: str) -> tuple[App | None, App | None]:
        """(from the export, from the connection)"""
        rows = [{"app": a.name, "link": a.link or norm(a.name).replace(" ", "-")} for a in (*self.exports, *self.connected)]  # fmt: skip
        rows = list({norm(r["app"]): r for r in rows}.values())
        name = norm(pick_one(wanted, rows, ("link", "app"), "Creator app", "Creator")["app"])
        return (next((a for a in self.exports if norm(a.name) == name), None),
                next((a for a in self.connected if norm(a.name) == name), None))  # fmt: skip


def run(
    project: Project, intent: ChangeIntent, reader=None, org_wide=None, apps=None
) -> ImpactReport | Unresolved:
    apps = apps or linked.load(project)
    mine = _load(project, apps)
    if not mine.exports and not mine.connected:
        raise LookupError(
            f"this project has no Creator app. Export it (Settings > Application IDE > Export) and put the .ds file "
            f"into {ds_dir(project)}, or connect Creator (copilot connect-app creator)")  # fmt: skip
    try:
        export, live = mine.pick(intent.creator_app or "")
        app = _merged(export, live)
        target = _target(app, intent)
    except UnresolvedError as exc:
        return exc.unresolved.model_copy(update={"sources": list(intent.sources)})

    checked = _status_of(project, export, live, mine)
    if intent.kind == "deactivate_workflow":
        findings, notes = _switched_off(app, target)
    else:
        findings, notes = _references(app, target, intent.kind), []
        findings += _other_apps(app, target, intent.kind, mine)
    outside, not_checked = _code_elsewhere(project, apps, mine, app, reader, org_wide, checked)
    if intent.kind != "deactivate_workflow":
        more, note = _outside(app, target, intent.kind, outside)
        findings += more
        notes += note
    findings.sort(key=lambda f: (_RANK[f.severity], f.what, f.where, f.id))
    from copilot.impact.service import headline

    complete = all(s.status == "checked" for s in checked)
    seen = hashlib.sha256(export.text.encode() if export else b"")
    seen.update(json.dumps([_plain(live) if live else None, [o.code for o in outside]]).encode())
    failed = [NotChecked(area=s.area, why=s.detail or s.status) for s in checked if s.status != "checked"]  # fmt: skip
    return ImpactReport(
        project=project.slug, org=f"Zoho Creator, app {app.name}",
        environment=" and ".join([*(["exported file"] if export else []), *(["connection"] if live else [])]),
        snapshot_taken_at=datetime.now(UTC), snapshot_sha256=seen.hexdigest(), intent=intent, target=target,
        complete=complete, headline=headline(findings, complete), findings=findings,
        notes=[*notes, *_notes(app, intent, target, findings), *mine.notes], checked=checked,
        not_checked=[*failed, *(NotChecked(area=a, why=w) for a, w in CREATOR_NOT_CHECKED), *not_checked],
        estimate_minutes=(sum(f.estimate_minutes[0] for f in findings), sum(f.estimate_minutes[1] for f in findings)),
    )  # fmt: skip


def _plain(app: App) -> list:
    return [[f.link, [[x.link, x.type, x.ref, x.mandatory, x.options] for x in f.fields.values()]]
            for f in app.forms.values()]  # fmt: skip


# ---------------------------------------------------------------- what we know about the app


def _load(project: Project, apps) -> _Apps:
    exports, problems, old = creator_app.read_files(ds_files(project))
    connected = [
        creator_app.from_api(link, entry)
        for s in apps.setups if s.connection.app == "creator" for link, entry in s.apps.items()
    ]  # fmt: skip
    out = _Apps(exports, connected)
    if problems:
        out.sources.append(SourceStatus(area="Exported files", status="partial", count=len(exports), detail="; ".join(problems)))  # fmt: skip
    if old:
        out.notes.append(f"Older exports of the same app were left out: {', '.join(old)}.")
    out.sources += [s for s in apps.sources if s.area.startswith("Creator apps of")]
    return out


def _merged(export: App | None, live: App | None) -> App:
    """The export says more. The connection knows the link name, and what is new since then."""
    if export is None or live is None:
        return export or live
    export.link = live.link
    for link, form in live.forms.items():
        known = export.forms.setdefault(link, creator_app.Form(link, form.label))
        for name, f in form.fields.items():
            known.fields.setdefault(name, f).label = f.label  # as people see it now
    return export


def _status_of(project, export, live, mine: _Apps) -> list[SourceStatus]:
    name = (export or live).name
    area = f"Reports, workflows, scripts and pages of '{name}' (exported file)"
    out = list(mine.sources)
    if export is None:
        why = ("no API. Export the app (Settings > Application IDE > Export) and put the .ds file "
               f"into {ds_dir(project)}")  # fmt: skip
        out.append(SourceStatus(area=area, status="failed", detail=why))
        out += _partial(f"Lookups of '{name}'", live.problems)
        return out
    count = sum(len(x) for x in (export.reports, export.workflows, export.functions, export.pages))
    detail = f"{export.file}, exported {export.exported:%Y-%m-%d}"
    problems = list(export.problems)
    if live is not None:
        fresh = creator_app.parse(export.text)
        if new := creator_app.missing_in(fresh, live):
            shown = ", ".join(new[:10]) + (" and more" if len(new) > 10 else "")
            problems.append(f"the app has something the file doesn't: {shown}. Export the app again")  # fmt: skip
    if export.unknown:
        names = ", ".join(dict.fromkeys(u.label for u in export.unknown[:10]))
        problems.append(f"parts with an unknown layout were only searched for the name: {names}")
    status = "partial" if problems else "checked"
    out.append(SourceStatus(area=area, status=status, count=count, detail="; ".join([detail, *problems])))  # fmt: skip
    return out


def _partial(area: str, problems: list[str]) -> list[SourceStatus]:
    return [SourceStatus(area=area, status="partial", detail="; ".join(problems))] if problems else []  # fmt: skip


# ---------------------------------------------------------------- the thing that changes


def _target(app: App, i: ChangeIntent) -> Target:
    key = f"creator/{norm(app.name)}"
    if i.kind == "delete_report":
        rows = [{"report": r.link, "label": r.label} for r in app.reports]
        r = pick_one(i.report or "", rows, ("report", "label"), "report", _PLACE)
        return Target(node=f"{key}/report:{r['report']}", label=f"{app.name}: {r['label']}", creator_app=app.name,
                      report=r["report"])  # fmt: skip
    if i.kind == "deactivate_workflow":
        rows = [{"workflow": w.link, "label": w.label, "form": w.form} for w in app.workflows
                if not i.module or norm(w.form) == norm(i.module)]  # fmt: skip
        w = pick_one(i.workflow or "", rows, ("workflow", "label", "form")[:2], "workflow", _PLACE)
        return Target(node=f"{key}/workflow:{w['workflow']}", label=f"workflow {app.name}: {w['label']}",
                      creator_app=app.name, module=w["form"], workflow_id=w["workflow"])  # fmt: skip
    rows = [{"form": f.link, "label": f.label} for f in app.forms.values()]
    if i.kind == "delete_form":
        rows = [r for r in rows if "." not in r["form"]]
    form = pick_one(i.module or "", rows, ("form", "label"), "form", _PLACE)["form"]
    if i.kind == "delete_form":
        return Target(node=f"{key}/form:{form}", label=f"{app.name}: {form}", creator_app=app.name, module=form)  # fmt: skip
    rows = [
        {"field": f.link, "label": f.label, "path": f"{x.link}.{f.link}".removeprefix(f"{form}."), "_form": x.link, "_f": f}
        for x in app.forms.values() if x.link == form or x.link.startswith(f"{form}.") for f in x.fields.values()
    ]  # fmt: skip
    names, value = ("field", "label", "path"), None
    if i.kind in VALUE_KINDS:
        picks = [pick_one(i.field, rows, names, f"field in {form}", _PLACE)] if i.field else rows
        options = [{"value": o, "field": r["field"], "_row": r} for r in picks for o in r["_f"].options]  # fmt: skip
        row = pick_one(i.value or "", options, ("value",), f"option in {form}", _PLACE)
        row, value = row["_row"], row["value"]
    else:
        row = pick_one(i.field or "", rows, names, f"field in {form}", _PLACE)
    out = Target(node=f"{key}/field:{row['_form']}.{row['field']}", label=f"{app.name}: {row['_form']}.{row['field']}",
                 creator_app=app.name, module=row["_form"], field=row["field"], field_label=row["label"])  # fmt: skip
    if value is not None:
        out.node = out.node.replace("/field:", "/value:") + f"={value}"
        out.label, out.value, out.value_names = f"{out.label} = {value}", value, [value]
    return out


# ---------------------------------------------------------------- findings


def _finding(
    app: App, t: Target, kind: str, place: Place, cls: str, severity: str, rule: Rule,
    evidence: list[str], exact: bool, used_by: list[str] | None = None,
) -> Finding:  # fmt: skip
    why, minutes = f"{severity}: {rule.why}", rule.minutes
    if not place.active and severity != "low":
        severity, minutes = "low", INACTIVE_MINUTES
        why = f"low instead of {why}, because it is switched off: it would break if switched on again"  # fmt: skip
    node = f"creator/{norm(app.name)}/{place.id}"
    key = f"{node}|{cls}|{kind}|{t.node}"
    return Finding(
        id="F-" + hashlib.sha256(key.encode()).hexdigest()[:6], node=node, severity=severity,
        confidence="exact" if exact else "heuristic", what=rule.title,
        where=place.label + ("" if place.active else " [inactive]"), evidence=evidence, severity_rule=why,
        used_by=used_by or [], suggested_action=rule.action, estimate_minutes=minutes,
    )  # fmt: skip


def _known(app: App) -> set[str]:
    """Names that may be shown when they are in quotes. All of them are setup, not data."""
    fields = [f for form in app.forms.values() for f in form.fields.values()]
    return {*app.forms, *(f.link for f in fields), *(o for f in fields for o in f.options), *(r.link for r in app.reports)}  # fmt: skip


def _evidence(app: App, t: Target, place: Place, positions: set[int], cls: str = "") -> list[str]:
    said = {"lookup": f"points to {t.module}", "two_way": f"goes through {t.module}.{t.field}", "default": f"starts with {t.value}",
            "report_of": f"shows the records of {t.module}", "workflow_of": f"belongs to {t.module}"}  # fmt: skip
    if cls in said:
        return [said[cls]]
    if place.id.startswith("page:"):
        return ["the name is in the content of the page"]  # which is one long line of markup
    if place.id.startswith("permission:"):
        return ["the name is in its permissions"]
    return app.code.evidence(positions, t, _known(app))


def _references(app: App, t: Target, kind: str) -> list[Finding]:
    finder, out = Finder(app, t, kind), []
    runs = finder.runs() if app.root else {}
    for place, uses in finder.all().items():
        for cls, positions in uses.items():
            severity = creator_severity(cls, kind)
            if severity:
                out.append(_finding(app, t, kind, place, cls, severity, CREATOR_RULES[cls], _evidence(app, t, place, positions, cls),
                                    cls in _EXACT, _runners(runs, place.id)))  # fmt: skip
    return out


def _runners(runs: dict[str, set[Place]], start: str) -> list[str]:
    """What starts this function, directly or through another one."""
    found, queue = {}, [start]
    while queue:
        for p in runs.get(queue.pop(), ()):
            if p.id not in found and p.id != start:
                found[p.id] = p
                queue.append(p.id)
    return sorted(p.label + ("" if p.active else " [inactive]") for p in found.values())


def _switched_off(app: App, t: Target) -> tuple[list[Finding], list[str]]:
    """What a workflow runs, and what uses the fields it sets."""
    w = next(w for w in app.workflows if w.link == t.workflow_id)
    me, finder, out, notes = workflow_place(w), Finder(app, t, "deactivate_workflow"), {}, []
    severity, rule = CREATOR_WORKFLOW_RULES["runs"]
    functions = {f.link: f for f in app.functions}
    for name in finder.calls(w):
        place = function_place(functions[name])
        others = [x for x in _runners(finder.runs(), place.id) if not x.startswith(me.label)]
        text = [f"also run by: {', '.join(others)}" if others else "nothing else that was read runs it"]  # fmt: skip
        f = _finding(app, t, "deactivate_workflow", place, "runs", severity, rule, text, False)
        out[f.id] = f
    severity, rule = CREATOR_WORKFLOW_RULES["button"]
    for r in app.reports:
        starts = re.finditer(rf"^\s*(workflow\s*=\s*{re.escape(w.link)})\b", app.code.bare[r.node.start : r.node.end], re.M)  # fmt: skip
        if hits := {r.node.start + m.start(1) for m in starts}:
            text = app.code.evidence(hits, t, _known(app))
            f = _finding(app, t, "deactivate_workflow", report_place(r), "button", severity, rule, text, True)  # fmt: skip
            out[f.id] = f
    severity, rule = CREATOR_WORKFLOW_RULES["downstream"]
    hits: dict[Place, list[str]] = defaultdict(list)
    for form, name in sorted(finder.writes(w)):
        field_target = Target(node="", label="", module=form, field=name)
        for place, uses in Finder(app, field_target, "delete_field").all().items():
            positions = {p for cls in _READS for p in uses.get(cls, ())}
            if positions and place.id != me.id:
                hits[place] += _evidence(app, field_target, place, positions)
    for place, lines in hits.items():
        lines = list(dict.fromkeys(lines))[:5]
        f = _finding(app, t, "deactivate_workflow", place, "downstream", severity, rule, lines, False)  # fmt: skip
        out[f.id] = f
    code = app.code.bare[w.node.start : w.node.end]
    does = [text for word, text in (("sendmail", "sends mail"), ("insert into", "adds records"), ("delete from", "deletes records"),
                                    ("invokeurl", "calls another service")) if word in code]  # fmt: skip
    if does:
        notes.append(f"The workflow itself {', '.join(does)}. That stops too.")
    if not w.active:
        notes.append("The workflow is already inactive.")
        for f in out.values():
            f.severity, f.severity_rule = "low", "low because the workflow is already inactive"
    return list(out.values()), notes


def _other_apps(app: App, t: Target, kind: str, mine: _Apps) -> list[Finding]:
    """Lookups in other Creator apps that point here."""
    out, seen = [], set()
    for other in (*mine.connected, *mine.exports):
        if norm(other.name) == norm(app.name):
            continue
        for form in other.forms.values():
            for f in form.fields.values():
                if f.ref != t.module or not f.ref_app or norm(f.ref_app) not in (norm(app.link), norm(app.name)):  # fmt: skip
                    continue
                cls = "lookup" if kind == "delete_form" else "two_way" if f.two_way == t.field and t.field else None  # fmt: skip
                place = Place(f"app:{norm(other.name)}/field:{form.link}.{f.link}", f"field {form.link}.{f.link} in the app '{other.name}'")  # fmt: skip
                if cls and place.id not in seen and (severity := creator_severity(cls, kind)):
                    seen.add(place.id)
                    out.append(_finding(app, t, kind, place, cls, severity, CREATOR_RULES[cls], [f"points to {t.module}"], True))  # fmt: skip
    return out


# ---------------------------------------------------------------- code outside the app


@dataclass
class _Outside:
    place: Place
    code: str
    by_line: bool = False


def _code_elsewhere(project, apps, mine: _Apps, app: App, reader, org_wide, checked):
    """Deluge that could use this app through Creator's API or tasks, and what couldn't be read."""
    out, not_checked = [], []
    books = [f for s in apps.setups for f in s.functions]
    if any(s.connection.app == "books" for s in apps.setups):
        checked += [s for s in apps.sources if s.area == "Books functions"]
    else:
        not_checked.append(NotChecked(area="Zoho Books functions", why="not connected to this project"))  # fmt: skip
    crm, status = _crm_functions(project, reader, org_wide)
    if status:
        checked.append(status)
    else:
        not_checked.append(NotChecked(area="Zoho CRM functions", why="no CRM org is linked to this project"))  # fmt: skip
    for own, rows in (("CRM", crm), ("Books", books)):
        out += [_Outside(Place(f"{own.casefold()}:{f.id}", f"{own} function '{f.api_name}'"), f.code) for f in rows if f.code]  # fmt: skip
    for x in mine.exports:
        key, of = ("", "") if x is app else (f"app:{norm(x.name)}/", f" in the app '{x.name}'")
        for place, part in scripts(x):  # one by one, so the lines shown are of the right script
            place = Place(f"{key}{place.id}", place.label + of, place.active)
            out.append(_Outside(place, x.text[part.node.start : part.node.end], by_line=True))
    if not mine.connected:
        not_checked.append(NotChecked(area="Other Creator apps", why="Creator is not connected to this project"))  # fmt: skip
    elif missing := [a.name for a in mine.connected if norm(a.name) not in {norm(x.name) for x in (*mine.exports, app)}]:  # fmt: skip
        shown = ", ".join(missing[:10]) + (f" and {len(missing) - 10} more" if len(missing) > 10 else "")  # fmt: skip
        not_checked.append(NotChecked(area=f"Scripts of other Creator apps: {shown}", why="no export of them in this project. Only their lookups were read"))  # fmt: skip
    return out, not_checked


def _crm_functions(project, reader, org_wide) -> tuple[list[FunctionSource], SourceStatus | None]:
    slug = project.info.production_org or project.info.org
    if org_wide is not None:
        status = next((s for s in org_wide.sources if s.area == "Deluge functions"), None)
        if status:
            return org_wide.functions, status.model_copy(update={"area": "CRM functions"})
    if reader is None and not slug:
        return [], None
    try:
        if reader is None:
            from copilot.orgs.session import open_read_client

            _, reader = open_read_client(slug)
        rows, problems = collect.functions(reader, None)
    except (*collect.ERRORS, LookupError) as exc:
        return [], collect._status("CRM functions", 0, [collect.reason(exc)], failed=True)
    return rows, collect._status("CRM functions", len(rows), problems)


def _outside(app: App, t: Target, kind: str, sources: list[_Outside]) -> tuple[list[Finding], list[str]]:  # fmt: skip
    out, unknown = [], []
    me = {norm(app.name), norm(app.link)} - {""}
    form = (t.module or "").split(".")[0]
    reports = {r.link for r in app.reports if r.form == form}
    for s in sources:
        f = FunctionSource(id=s.place.id, api_name=s.place.id, code=s.code, by_line=s.by_line)
        code, lines, adds = Code(s.code, by_line=s.by_line), set(), set()
        for link in links.find([f], [], "-"):
            if link.app != "Creator":
                continue
            if not link.target or "(set at run time)" in link.target:
                unknown.append(s.place.label)
                continue
            name, _, part = link.target.partition("/")
            if norm(name) not in me or part not in ({t.report} if t.report else {form, *reports}):
                continue
            lines.add(link.line)
            if part == form and link.action == "writes to":
                adds.add(link.line)
        if not lines:
            continue
        starts = [0, *(i + 1 for i, c in enumerate(s.code) if c == "\n")]
        named = {p for p, text in code.literals if t.field and text == t.field}
        values = {p for p, text in code.literals if text.casefold() in {v.casefold() for v in t.value_names}}  # fmt: skip
        calls = {starts[n - 1] for n in lines}
        if kind == "require_field":
            cls, hits = "outside_adds", {starts[n - 1] for n in adds} if not named else set()
        elif not t.field:
            cls, hits = "outside", calls
        elif named and (values or kind not in VALUE_KINDS):
            cls, hits = "outside", named | values
        else:
            cls, hits = "outside_weak", named or calls
        severity = creator_severity(cls, kind)
        if hits and severity:
            evidence = code.evidence(hits, t, _known(app))
            out.append(_finding(app, t, kind, s.place, cls, severity, CREATOR_RULES[cls], evidence, False))  # fmt: skip
    notes = []
    if unknown:
        names = ", ".join(dict.fromkeys(unknown))
        notes.append(f"Some code uses Creator, but the app or form is set at run time: {names}. Read it yourself.")  # fmt: skip
    return out, notes


# ---------------------------------------------------------------- notes


def _notes(app: App, i: ChangeIntent, t: Target, findings: list[Finding]) -> list[str]:
    notes = []
    if i.kind == "remove_picklist_value":
        notes.append("Records that have this option now were not counted. Ask the client what they should change to.")  # fmt: skip
    if i.kind == "rename_picklist_value":
        options = app.forms[t.module].fields[t.field].options
        if norm(i.new_name) in {norm(o) for o in options}:
            notes.append(f'{t.field} already has an option called "{i.new_name}".')
        notes.append("Whether Creator updates conditions and scripts by itself after a rename was not tested. Check it in Development.")  # fmt: skip
    if i.kind == "rename_field":
        notes.append("This is about the name people see. Changing the link name is different: scripts use the link name, so every script listed would have to change.")  # fmt: skip
    if i.kind in ("delete_field", "delete_form"):
        notes.append("Deleting it also deletes its data in every record. This tool can't see whether there is any.")  # fmt: skip
    if i.kind == "require_field":
        notes.append("Existing records without a value were not counted.")
    if any(f.confidence == "heuristic" for f in findings):
        notes.append("Scripts can build names at run time. Matches in code are never complete.")
    if any(suspicious(" ".join([f.where, *f.evidence])) for f in findings):
        notes.append("Some names in the app read like instructions to an AI. Look at them yourself.")  # fmt: skip
    return notes
