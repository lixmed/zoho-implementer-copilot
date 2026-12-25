"""How a client's Zoho apps work together, on one page (`copilot overview`).

For a person who takes over a client or has to explain the setup: what passes data to what, what
starts it, what is planned, and what each app holds. Zoho is only read, and only its setup.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import BaseModel

from copilot.apps import commands, drafts, profiles, service
from copilot.apps.creator_app import App
from copilot.apps.links import Link, titles
from copilot.apps.setup import AppSetup, ds_files
from copilot.apps.starts import rule_name
from copilot.impact.resolve import norm
from copilot.orgs.registry import OrgRegistry
from copilot.projects.workspace import Project

IN_CODE = ("done", "built, to try out")


class Planned(BaseModel):
    """What the project's plan sends to another app, reads from it, or makes happen there."""

    id: str
    title: str
    event: str
    source_app: str
    source: str  # "Deals", or "viewings/Viewing" in Creator
    does: str
    target_app: str
    target: str
    function: str
    state: str


@dataclass
class Row:
    """All calls of one script to one place."""

    links: list[Link]

    @property
    def first(self) -> Link:
        return self.links[0]

    def _all(self, values) -> list:
        return list(dict.fromkeys(v for v in values if v))

    @property
    def does(self) -> str:
        return " and ".join(self._all(x.does for x in self.links))

    @property
    def lines(self) -> str:
        return ", ".join(str(n) for n in self._all(x.line for x in self.links))

    @property
    def connections(self) -> str:
        return ", ".join(self._all(x.connection for x in self.links))


@dataclass
class Overview:
    project: str
    report: service.LinkReport
    planned: list[Planned] = field(default_factory=list)
    plan: int | None = None
    setups: list[AppSetup] = field(default_factory=list)
    crm: service.Crm | None = None
    crm_name: str = ""

    @property
    def rows(self) -> list[Row]:
        found: dict[tuple, Row] = {}
        for x in self.report.links:
            found.setdefault((x.source_id, x.app, x.target), Row([])).links.append(x)
        return list(found.values())


def load(project: Project, reader, http=None, cached: dict | None = None, crm: service.Crm | None = None) -> Overview:  # fmt: skip
    """`reader`: of the CRM org, None if the project has none."""
    if reader is None and not project.info.apps and not ds_files(project):
        raise LookupError(f"nothing is connected to {project.slug} yet: copilot connect, copilot connect-app, then copilot project link")  # fmt: skip
    crm = crm or (service.read_crm(reader) if reader is not None else None)
    apps = service.load(project, http, cached)
    report = service.link_report(project, reader, crm=crm, apps=apps)
    rows, version = planned(project)
    return Overview(project.slug, report, rows, version, apps.setups, crm, _crm_name(project))


def _crm_name(project: Project) -> str:
    try:
        org = OrgRegistry().get(project.info.production_org or project.info.org or "")
    except LookupError:
        return "Zoho CRM"
    kind = "live" if org.environment == "production" else org.environment
    return f"Zoho CRM '{org.name}' ({kind})"


def planned(project: Project) -> tuple[list[Planned], int | None]:
    """What the plan sends, reads or does between apps, and how far each one is."""
    from copilot.planner import store
    from copilot.projects.status import STATE_LABEL, status

    if not store.versions(project):
        return [], None
    s = status(project)
    plan = store.load_plan(project, s.items_of)
    states = {i.item_id: i.state for i in s.items}
    code = {i.function: i.state for i in s.items if i.kind in ("function", "app_function")}

    def state(i) -> str:
        if s.approved != plan.version:
            return "planned, not approved yet"
        if states.get(i.id) in ("answer", "problem", "done"):
            return STATE_LABEL[states[i.id]]
        built = code.get(i.function, "write_code")
        return "built, to try out" if built == "done" else STATE_LABEL[built]

    verbs = {"create": "creates", "update": "updates", "update_or_create": "updates or creates"}

    def does(i) -> tuple[str, str]:
        """The verb, and what it is about in the other app."""
        if i.kind == "integration":
            return verbs[i.action], i.target_where
        if i.kind == "pull":
            return "is copied into" if i.mode == "sync" else "fills in", i.target_where
        op = commands.operations(i.target_app).get(i.operation)
        return "tells", f"to {op.does.split('. ')[0] if op else i.operation}"

    return [
        Planned(id=i.id, title=i.title, event=i.event, source_app=profiles.short(i.source_app), source=i.source_where,
                does=does(i)[0], target_app=profiles.short(i.target_app), target=does(i)[1],
                function=i.function, state=state(i))
        for i in plan.items if i.kind in drafts.KINDS
    ], plan.version  # fmt: skip


# ---------------------------------------------------------------- the picture


class _Picture:
    def __init__(self, o: Overview):
        self.o, self.ids, self.lines = o, {}, []
        self.creator = {norm(k): a.name for a in o.report.creator for k in (a.name, a.link) if k}
        self.zoho = titles()

    def node(self, app: str, part: str | None = None) -> str:
        """`part`: of Creator, the app: one workspace has many."""
        if app == "Creator" and part:
            key, title = ("Creator", norm(part)), f"Creator: {self.creator.get(norm(part), part)}"
        else:
            key, title = (app,), self.zoho.get(app, app)
        if key not in self.ids:
            known = app in self.zoho
            name = re.sub(r"\W", "", app.lower()) + (f"{len(self.ids)}" if len(key) > 1 else "")
            self.ids[key] = name if known else f"outside{len(self.ids)}"
            text = f'["{_plain(title)}"]' if known else f'(["{_plain(title)}"])'
            self.lines.append(f"    {self.ids[key]}{text}")
        return self.ids[key]

    def edge(self, a: str, b: str, texts: list[str], arrow: str) -> None:
        texts = list(dict.fromkeys(texts))
        more = f" and {len(texts) - 3} more" if len(texts) > 3 else ""
        self.lines.append(f'    {a} {arrow}|"{_plain(", ".join(texts[:3]))}{more}"| {b}')


def _plain(text: str) -> str:
    """Letters, digits and a few signs: anything else could end a text in the picture."""
    return " ".join(re.sub(r"[^\w .,:/&'-]", " ", text).split())


def _part(app: str, target: str | None) -> tuple[str | None, str]:
    """("viewings", "Viewing") of a Creator target. Other apps have one level."""
    if app == "Creator" and target and "/" in target:
        name, _, form = target.partition("/")
        return name, form
    return None, target or ""


def picture(o: Overview) -> str:
    """A Mermaid chart, which GitHub and most Markdown viewers draw."""
    p, solid, dotted = _Picture(o), {}, {}
    if o.crm:
        p.node("CRM")
    for s in o.setups:
        if s.connection.app != "creator":
            p.node(profiles.short(s.connection.app))
    for r in o.rows:
        x = r.first
        name, form = _part(x.app, x.target)
        a, b = p.node(x.own, x.own_app), p.node(x.app, name)
        solid.setdefault((a, b), []).append(f"{r.does} {'' if '(set at' in form else form}".strip())
    for x in o.planned:
        if x.state in IN_CODE:
            continue  # its code was found above, or it runs where nothing can be read
        a_name, _ = _part(x.source_app, x.source)
        b_name, form = _part(x.target_app, x.target)
        a, b = p.node(x.source_app, a_name), p.node(x.target_app, b_name)
        dotted.setdefault((a, b), []).append(f"{x.id}: {x.does} {form}")
    for (a, b), texts in solid.items():
        p.edge(a, b, texts, "-->")
    for (a, b), texts in dotted.items():
        p.edge(a, b, texts, "-.->")
    return "\n".join(["```mermaid", "flowchart LR", *p.lines, "```"])


# ---------------------------------------------------------------- the page


def _cell(text: object) -> str:
    """One line, that can't end a cell or start a tag. Names in the client's apps can be anything."""
    return " ".join(str(text).split()).replace("|", "\\|").replace("<", "‹").replace(">", "›")


def _list(title: str, names: list[str]) -> list[str]:
    return [f"- **{title} ({len(names)}):** {', '.join(_cell(n) for n in names)}"] if names else []


def _count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def render(o: Overview, with_picture: bool = True) -> str:
    r, rows = o.report, o.rows
    waiting = [x for x in o.planned if x.state != "done"]
    out = [f"# How the Zoho apps work together: {o.project}", "",
           f"{_count(len(rows), 'connection')} found, {len(waiting)} planned, {_count(r.problems, 'problem')}. "
           f"Read on {datetime.now():%Y-%m-%d %H:%M}.", ""]  # fmt: skip
    if with_picture and (rows or waiting):
        out += [picture(o), "", "A dotted line is planned, not built yet." if waiting else "", ""]
    if r.problems:
        out += ["## To fix", ""]
        out += [f"- {_cell(x.source)}, line {x.line}: {_cell(p)}" for x in r.links for p in x.problems]  # fmt: skip
        out.append("")
    out += _connections(o, rows)
    if o.planned:
        out += [f"## Planned in this project (plan v{o.plan})", "", "| | When | It | Code | State |", "|---|---|---|---|---|"]  # fmt: skip
        out += [f"| {x.id} | {_cell(x.event)} ({_cell(f'{x.source_app} {x.source}')}) | {x.does} {_cell(f'{x.target_app} {x.target}')} "
                f"| `{x.function}` | {x.state} |" for x in o.planned]  # fmt: skip
        out.append("")
    out += ["## What is in each app", ""]
    if o.crm:
        out += [f"### {_cell(o.crm_name)}", "", *_crm(o.crm), ""]
    for s in sorted(o.setups, key=lambda s: s.connection.app):
        if s.connection.app != "creator":
            out += [f"### {_cell(s.connection.label())}", "", *(_books(s) if s.connection.app == "books" else _forms(s)), ""]  # fmt: skip
    for a in r.creator:
        out += [f"### Zoho Creator app {_cell(repr(a.name))}", "", *_creator(a), ""]
    if r.crm_fields:
        out += ["### Creator fields that show data of another app", "",
                "Zoho's API doesn't say which module or field they use.", "", *(f"- {_cell(x)}" for x in r.crm_fields), ""]  # fmt: skip
    return "\n".join([*out, *_limits(r)]) + "\n"


def _connections(o: Overview, rows: list[Row]) -> list[str]:
    if not rows:
        return ["## Connections", "", "No code was found that connects the apps.", ""]
    out = ["## Connections", "", "Found by reading Deluge code, so some can be missing.", "",
           "| Where the code is | What it does | What starts it | Connection | Line |", "|---|---|---|---|---|"]  # fmt: skip
    for r in rows:
        x = r.first
        out.append(f"| {_cell(x.source)} | {_cell(f'{r.does} {x.app} {x.where}')} | {_cell('; '.join(x.started_by) or _nothing(o, x))} "
                   f"| {_cell(r.connections)} | {r.lines} |")  # fmt: skip
    return [*out, ""]


def _nothing(o: Overview, x: Link) -> str:
    """Only what was read completely can be said to have nothing that runs it."""
    if x.own == "CRM":
        areas = ("CRM workflow rules", "CRM blueprints", "CRM functions")
        read = {s.area for s in o.report.sources if s.status == "checked"} >= set(areas)
        return "nothing found in CRM" if read else "not known"
    return "nothing found in the app" if "function:" in x.source_id else "not known"


def _crm(crm: service.Crm) -> list[str]:
    own = [m.get("plural_label") or m["api_name"] for m in crm.modules if m.get("generated_type") == "custom"]  # fmt: skip
    w = crm.wide
    out = _list("Own modules", own)
    out += _list("Workflow rules", [rule_name(x, crm.names) for x in w.workflows])
    out += _list("Blueprints", [f"{b.get('name')} ({crm.names.name(b.get('module'))})" for b in w.blueprints])  # fmt: skip
    out += _list("Functions", [f"{f.api_name} ({f.category or 'type not known'})" for f in w.functions])  # fmt: skip
    return out or ["Nothing of its own was found."]


def _off(row: dict) -> str:
    return "" if row.get("is_active", True) else ", inactive"


def _books(s: AppSetup) -> list[str]:
    out = _list("Own fields", [f"{f.get('label')} on {entity}" for entity, rows in s.fields.items() for f in rows])  # fmt: skip
    out += _list("Own modules", [str(m.get("module_name")) for m in s.modules])
    out += _list("Workflows", [f"{w.get('workflow_name')} ({w.get('entity')}{_off(w)})" for w in s.workflows])  # fmt: skip
    out += _list("Buttons", [f"{b.get('button_name')} ({b.get('entity')}{_off(b)})" for b in s.buttons])  # fmt: skip
    out += _list("Schedules", [f"{x.get('scheduler_name')} ({x.get('frequency')}{_off(x)})" for x in s.schedulers])  # fmt: skip
    out += _list("Webhooks", [f"{w.get('webhook_name')} ({w.get('entity')}{_off(w)}) to {w.get('host')}" for w in s.webhooks])  # fmt: skip
    out += _list("Functions", [f"{f.api_name} ({f.where}{'' if f.active else ', inactive'})" for f in s.functions])  # fmt: skip
    return out or ["Nothing of its own was found."]


def _forms(s: AppSetup) -> list[str]:
    p = profiles.get(s.connection.app)
    what = "own field" if p.fields and p.fields.custom_only else "field"
    names = []
    for link, f in s.forms.items():
        count = "fields not read" if f["fields"] is None else _count(len(f["fields"]), what)
        names.append(f"{f.get('name') or link} ({'own form, ' if f.get('custom') else ''}{count})")
    return _list("Forms" if p.app == "people" else "Modules", names) or ["Nothing was found."]


def _creator(a: App) -> list[str]:
    """Its forms, what they look up, and where they are shown. The columns of a subform count with
    the form they are in."""
    out = [f"From the export of {a.exported:%Y-%m-%d}." if a.exported else "Its export is not in this project, so its scripts and reports were not read.", ""]  # fmt: skip
    out += ["| Form | Fields | Looks up | Reports |", "|---|---|---|---|"]
    for link, form in a.forms.items():
        if "." in link:
            continue
        rows = [f for k, x in a.forms.items() if k == link or k.startswith(f"{link}.") for f in x.fields.values()]  # fmt: skip
        up = dict.fromkeys(f"{f.ref} (app {f.ref_app})" if f.ref_app else f.ref for f in rows if f.ref and "." not in f.ref)  # fmt: skip
        shown = ", ".join(r.label for r in a.reports if r.form == link)
        out.append(f"| {_cell(form.label or link)} | {len(form.fields)} | {_cell(', '.join(up))} | {_cell(shown)} |")  # fmt: skip
    counts = [_count(len(x), what) for x, what in ((a.workflows, "workflow"), (a.functions, "function"), (a.pages, "page")) if x]  # fmt: skip
    return out + (["", f"It also has {', '.join(counts)}."] if counts else [])


def _limits(r: service.LinkReport) -> list[str]:
    said = {"failed": "could not be read", "partial": "was read in part"}
    out = ["## What this can't show", ""]
    out += [f"- **{_cell(s.area)}** {said.get(s.status, s.status)}: {_cell(s.detail or 'no reason given')}" for s in r.sources if s.status != "checked"]  # fmt: skip
    out += [f"- **{_cell(n.area)}**: {_cell(n.why)}" for n in r.not_checked]
    read = [f"{_cell(s.area)} ({s.count})" for s in r.sources if s.status != "failed"]
    return [*out, "", f"What was read: {', '.join(read) or 'nothing'}."]


def save(project: Project, o: Overview):
    """Markdown with the picture into apps/, and a Word file into exports/."""
    from copilot.planner import export

    out = export.Exported()
    path = project.path / "apps" / "overview.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(render(o), encoding="utf-8")
    out.files.append(path)
    export.write_word(project, "overview", render(o, with_picture=False), f"{project.slug}, {datetime.now():%Y-%m-%d}", out)  # fmt: skip
    return out
