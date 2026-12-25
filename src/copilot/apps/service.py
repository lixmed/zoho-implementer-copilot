"""The link map of a project, and what the impact analysis needs from the other apps."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from copilot.apps import creator_app, links, profiles, setup, starts
from copilot.apps.connection import AppRegistry, open_app
from copilot.apps.creator_app import App
from copilot.impact import collect
from copilot.impact.collect import OrgWide
from copilot.impact.resolve import ModuleNames, norm
from copilot.impact.schema import FunctionSource, NotChecked, SourceStatus
from copilot.projects.workspace import Project
from copilot.zoho import metadata

SAVED = "Functions for apps without an API, as saved in this project"
BUILT_IN = NotChecked(
    area="Built-in links between Zoho apps (for example the CRM integration in Zoho Books)",
    why="settings without a public API that this tool could find. Look at the field mapping yourself",
)


@dataclass
class ProjectApps:
    setups: list[setup.AppSetup] = field(default_factory=list)
    scripts: list[FunctionSource] = field(default_factory=list)  # Creator, from exported files
    saved: dict[str, list[FunctionSource]] = field(default_factory=dict)  # app -> functions
    sources: list[SourceStatus] = field(default_factory=list)
    not_checked: list[NotChecked] = field(default_factory=list)

    def code_using_crm(self) -> list[FunctionSource]:
        books = [f for s in self.setups for f in s.functions]
        saved = [f for rows in self.saved.values() for f in rows]
        return [f for f in (*books, *self.scripts, *saved) if setup.uses_crm(f)]


def load(project: Project, http=None, cached: dict | None = None) -> ProjectApps:
    """`cached`: slug -> AppSetup, reused if present. If an app is connected twice, the test account
    comes first: that is where things are built and names are checked."""
    out, registry = ProjectApps(), AppRegistry()
    for slug in sorted(project.info.apps, key=lambda a: registry.get(a).live):
        if cached is not None and slug in cached:
            s = cached[slug]
        else:
            s = setup.load(*open_app(slug, http))
            if cached is not None and all(x.status == "checked" for x in s.sources):
                cached[slug] = s
        out.setups.append(s)
        out.sources += s.sources
    out.scripts, status = setup.ds_scripts(project)
    if status:
        out.sources.append(status)
    out.saved = _saved(project)
    if out.saved:
        count = sum(len(rows) for rows in out.saved.values())
        out.sources.append(SourceStatus(area=SAVED, status="checked", count=count,
                                        detail="what was changed in the app since then can't be seen"))  # fmt: skip
    kinds = {s.connection.app for s in out.setups}
    missing = [n for n in ("books", "people") if n not in kinds]
    if missing:
        names = " and ".join(profiles.title(n) for n in missing)
        out.not_checked.append(NotChecked(area=names, why=f"not connected to this project (copilot connect-app {missing[0]})"))  # fmt: skip
    for kind in sorted(kinds - {"books", "creator"}):
        out.not_checked.append(NotChecked(area=f"{profiles.title(kind)} functions and workflows", why="no API found to read them"))  # fmt: skip
    if status:
        out.not_checked.append(NotChecked(area="Changes made in Zoho Creator after the export", why="its scripts have no API, so only the exported file was read"))  # fmt: skip
    else:
        out.not_checked.append(NotChecked(area="Zoho Creator scripts", why=f"no API. Export the app (Settings > Application IDE > Export) and put the .ds file into {setup.ds_dir(project)}"))  # fmt: skip
    out.not_checked.append(BUILT_IN)
    if any(s.connection.app == "people" for s in out.setups):
        out.not_checked.append(NotChecked(area="Records in People", why="only the forms are read, never employee data"))  # fmt: skip
    return out


def _saved(project: Project) -> dict[str, list[FunctionSource]]:
    """The functions this project wrote for People, Creator, Desk... Nothing can read them back from
    there, so the code in the handoff folder is the only copy. An exported Creator app is newer."""
    from copilot.deluge import handoff
    from copilot.planner import store
    from copilot.planner.schema import AppFunctionItem

    have = store.versions(project)
    wanted = {i.name: i for v in dict.fromkeys(x for x in (store.last_signed_version(project), have[-1] if have else None) if x)
              for i in store.load_plan(project, v).items if isinstance(i, AppFunctionItem) and i.app != "books"}  # fmt: skip
    exported = " ".join(p.read_text("utf-8-sig", errors="replace") for p in setup.ds_files(project)) if wanted else ""  # fmt: skip
    out: dict[str, list[FunctionSource]] = {}
    for i in wanted.values():
        if i.app == "creator" and re.search(rf"\b{re.escape(i.name)}\b", exported):
            continue
        try:
            code = handoff.load_function_code(project, i.name)
        except LookupError:
            continue  # not written yet
        name = profiles.short(i.app)
        out.setdefault(i.app, []).append(FunctionSource(
            id=f"saved:{i.name}", api_name=i.name, category=f"{name} function, as saved in this project", code=code, where=i.where,
            label=f"{name} function '{i.name}' ({i.where}), as saved in this project", started_by=[i.runs_when],
            own_app=i.where.split("/")[0] if i.app == "creator" else None))  # fmt: skip
    return out


def relevant(sources: list[SourceStatus]) -> list[SourceStatus]:
    """What matters for a change in CRM: code in the other apps. Their other setup does not."""
    return [s for s in sources if s.area in ("Books functions", "Creator scripts (exported files)", SAVED)]  # fmt: skip


@dataclass
class LinkReport:
    project: str
    links: list[links.Link]
    sources: list[SourceStatus]
    not_checked: list[NotChecked]
    connected: list[str]
    crm_fields: list[str]  # Creator fields that hold CRM or other integration data
    creator: list[App] = field(default_factory=list)

    @property
    def problems(self) -> int:
        return sum(len(x.problems) for x in self.links)


CRM_AREAS = {"Deluge functions": "CRM functions", "workflow rules": "CRM workflow rules", "blueprints": "CRM blueprints"}  # fmt: skip


@dataclass
class Crm:
    """What the link map needs from the CRM org."""

    modules: list[dict] = field(default_factory=list)
    wide: OrgWide = field(default_factory=OrgWide)
    sources: list[SourceStatus] = field(default_factory=list)

    @property
    def names(self) -> ModuleNames:
        return ModuleNames(self.modules)


def read_crm(reader, wide: OrgWide | None = None) -> Crm:
    """`wide`: read before, if there is one."""
    out = Crm()
    try:
        out.modules = metadata.list_modules(reader)
    except collect.ERRORS as exc:
        out.sources.append(collect._status("CRM modules", 0, [collect.reason(exc)], failed=True))
    out.wide = wide or collect.collect_org(reader, out.modules)
    starts.crm(out.wide, out.names)
    out.sources += [s.model_copy(update={"area": CRM_AREAS[s.area]}) for s in out.wide.sources if s.area in CRM_AREAS]  # fmt: skip
    return out


def link_report(
    project: Project, reader, http=None, cached: dict | None = None,
    crm: Crm | None = None, apps: ProjectApps | None = None,
) -> LinkReport:  # fmt: skip
    """`reader`: None if the project has no CRM org."""
    apps = apps or load(project, http, cached)
    crm = crm or (read_crm(reader) if reader is not None else None)
    sources, not_checked = [*(crm.sources if crm else []), *apps.sources], list(apps.not_checked)
    if crm is None:
        not_checked.insert(0, NotChecked(area="Zoho CRM", why="no CRM org is linked to this project"))  # fmt: skip
    found = links.find(crm.wide.functions, apps.setups, "CRM") if crm else []
    for s in apps.setups:
        starts.books(s)
        found += links.find(s.functions, apps.setups, "Books")
    incoming = links.find(apps.scripts, apps.setups, "Creator")
    for app, rows in apps.saved.items():
        incoming += links.find(rows, apps.setups, profiles.short(app))
    creator = _creator_apps(project, apps.setups)
    found += [*_webhooks(crm, apps.setups), *incoming, *_lookups(creator)]
    if crm and crm.modules:
        _check_crm(crm.modules, found)
    crm_fields = [
        f"{link}/{form}: {f['display_name']} ({f['type']})"
        for s in apps.setups for link, a in s.apps.items() for form, x in (a["forms"] or {}).items()
        for f in x["fields"] or [] if f["type"] in ("Zoho CRM", "Zoho CRM link", "integration")
    ]  # fmt: skip
    return LinkReport(project.slug, found, sources, not_checked,
                      [f"{s.connection.name} ({s.connection.app})" for s in apps.setups], crm_fields, creator)  # fmt: skip


def _creator_apps(project: Project, setups: list[setup.AppSetup]) -> list[App]:
    exports, _, _ = creator_app.read_files(setup.ds_files(project))
    live: dict[str, App] = {}
    for s in setups:
        for link, entry in s.apps.items():
            live.setdefault(norm(entry.get("name") or link), creator_app.from_api(link, entry))
    out = [creator_app.merged(x, live.pop(norm(x.name), None)) for x in exports]
    return sorted([*out, *live.values()], key=lambda a: a.name.casefold())


def _lookups(apps: list[App]) -> list[links.Link]:
    """A Creator lookup can point to a form of another app: a connection without any code."""
    return [
        links.Link(source=f"Creator app '{a.name}', field {form.link}.{f.link}", source_id=f"creator:{a.name}:{form.link}.{f.link}",
                   own="Creator", own_app=a.name, app="Creator", target=f"{f.ref_app}/{f.ref}", action="looks up",
                   does="looks up", line=0, started_by=["a lookup field, no code"])
        for a in apps for form in a.forms.values() for f in form.fields.values() if f.ref_app and f.ref
    ]  # fmt: skip


def _webhooks(crm: Crm | None, setups: list[setup.AppSetup]) -> list[links.Link]:
    """Settings that send data out without code."""
    out = []
    for s in setups:
        for w in s.webhooks:
            started = f"something on {w.get('entity')}. Zoho doesn't say which workflow"
            out.append(links.Link(source=f"Books webhook '{w.get('webhook_name')}'", source_id=f"webhook:{w.get('webhook_id')}", own="Books",
                                  app=w.get("host") or "an unknown address", action="calls", does="sends to", line=0, started_by=[started]))  # fmt: skip
    for text, a in starts.actions(crm.wide, crm.names) if crm else ():
        if a.get("type") == "webhooks":
            out.append(links.Link(source=f"CRM webhook '{a.get('name')}'", source_id=f"webhook:{collect.action_id(a)}", own="CRM",
                                  app="an address this tool can't read", action="calls", does="sends to", line=0, started_by=[text]))  # fmt: skip
    return out


def _check_crm(modules: list[dict], found: list[links.Link]) -> None:
    """Do the CRM modules that the other apps use exist?"""
    targets = [x for x in found if x.app == "CRM" and x.target]
    names = {m["api_name"] for m in modules} | {"Potentials"}
    not_modules = {
        "settings",
        "org",
        "users",
        "coql",
        "bulk",
        "functions",
        "actions",
    }  # parts of the REST API
    for x in targets:
        if x.target in not_modules:
            continue
        x.checked = True
        if x.target not in names:
            x.problems.append(f"CRM has no module '{x.target}'")


def describe(apps: ProjectApps, wide: OrgWide) -> dict[str, list[str]]:
    """CRM function id -> what it does with other apps, for the impact report."""
    out: dict[str, list[str]] = {}
    for x in links.find(wide.functions, apps.setups, "CRM"):
        text = x.text() + (f" (problem: {'; '.join(x.problems)})" if x.problems else "")
        out.setdefault(f"function:{x.source_id}", [])
        if text not in out[f"function:{x.source_id}"]:
            out[f"function:{x.source_id}"].append(text)
    return out


def check_code(
    project: Project, name: str, code: str, cached: dict | None = None, own: str = "CRM"
) -> list[tuple[str, str]]:
    """("error" | "warning", message) for calls to other Zoho apps in new Deluge code of `own`."""
    source = FunctionSource(id=name, api_name=name, code=code)
    others = {p.short for p in profiles.all_profiles().values()}
    if not any(x.app in others for x in links.find([source], [], own)):
        return []
    out = []
    apps = load(project, cached=cached)
    for x in links.find([source], apps.setups, own):
        if x.app not in others:
            continue
        out += [("warning" if "does not fill" in p else "error", f"line {x.line}: {p}") for p in x.problems]  # fmt: skip
        if not x.checked:
            out.append(("warning", f"line {x.line}: '{x.text()}' was not checked: {x.app} is not connected to the project, or the name is set at run time"))  # fmt: skip
    return out


def require_known(slugs: list[str]) -> None:
    for slug in slugs:
        AppRegistry().get(slug)
