"""Code outside an app that uses it: functions in CRM and Books, scripts of exported Creator apps,
and functions this project wrote for apps that have no API to read them back.

Used for a change that starts in Creator or in any other app than CRM. Code is matched as text, so
everything found here is a heuristic.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field

from copilot.apps import creator_code, links, profiles
from copilot.apps.creator_app import App
from copilot.apps.setup import AppSetup
from copilot.impact import collect
from copilot.impact.code_refs import Code
from copilot.impact.creator_refs import Place, scripts
from copilot.impact.resolve import norm
from copilot.impact.rules import INACTIVE_MINUTES, Rule
from copilot.impact.schema import (
    VALUE_KINDS,
    Finding,
    FunctionSource,
    NotChecked,
    SourceStatus,
    Target,
)

RANK = {"high": 0, "medium": 1, "low": 2}


def finding(
    prefix: str, t: Target, kind: str, place: Place, cls: str, severity: str, rule: Rule,
    evidence: list[str], exact: bool, used_by: list[str] | None = None,
) -> Finding:  # fmt: skip
    why, minutes = f"{severity}: {rule.why}", rule.minutes
    if not place.active and severity != "low":
        severity, minutes = "low", INACTIVE_MINUTES
        why = f"low instead of {why}, because it is switched off: it would break if switched on again"  # fmt: skip
    node = f"{prefix}{place.id}"
    key = f"{node}|{cls}|{kind}|{t.node}"
    return Finding(
        id="F-" + hashlib.sha256(key.encode()).hexdigest()[:6], node=node, severity=severity,
        confidence="exact" if exact else "heuristic", what=rule.title,
        where=place.label + ("" if place.active else " [inactive]"), evidence=evidence, severity_rule=why,
        used_by=used_by or [], suggested_action=rule.action, estimate_minutes=minutes,
    )  # fmt: skip


# ---------------------------------------------------------------- the code


@dataclass
class Source:
    place: Place
    code: str
    by_line: bool = False
    app: str = ""  # where it runs: "CRM", "Books", "Creator", "People"
    where: str | None = None  # the module or form it belongs to


def sources(
    project, apps, exports: list[App], reader=None, org_wide=None, mine: App | None = None
) -> tuple[list[Source], list[SourceStatus], list[NotChecked]]:
    """`mine`: the exported app that changes. Its own scripts are named without the app."""
    out, checked, missing = [], [], []
    crm, status = crm_functions(project, reader, org_wide)
    if status:
        checked.append(status)
    else:
        missing.append(NotChecked(area="Zoho CRM functions", why="no CRM org is linked to this project"))  # fmt: skip
    out += [Source(Place(f"crm:{f.id}", f"CRM function '{f.api_name}'"), f.code, app="CRM") for f in crm if f.code]  # fmt: skip
    if any(s.connection.app == "books" for s in apps.setups):
        checked += [s for s in apps.sources if s.area == "Books functions"]
    else:
        missing.append(NotChecked(area="Zoho Books functions", why="not connected to this project"))
    for f in (f for s in apps.setups for f in s.functions if f.code):
        label = f"Books function '{f.api_name}'" + (f" ({f.where})" if f.where else "")
        out.append(Source(Place(f"books:{f.id}", label, f.active), f.code, app="Books", where=f.where))  # fmt: skip
    for x in exports:
        key, of = ("", "") if x is mine else (f"app:{norm(x.name)}/", f" in the app '{x.name}'")
        for place, part in scripts(x):  # one by one, so the lines shown are of the right script
            place = Place(f"{key}{place.id}", place.label + of, place.active)
            out.append(Source(place, x.text[part.node.start : part.node.end], True, "Creator"))
        for s in creator_code.scripts(x):  # in a page, or in the form as older exports have it
            if not s.id.startswith(("workflow:", "function:")):
                out.append(Source(Place(f"{key}{s.id}", s.label + of), s.code.lstrip("\n"), True, "Creator"))  # fmt: skip
    for app, functions in apps.saved.items():
        for f in functions:
            name = profiles.short(app)
            label = f"{name} function '{f.api_name}' ({f.where}), as saved in this project"
            out.append(Source(Place(f.id, label), f.code, app=name, where=f.where))
    return out, checked, missing


def crm_functions(project, reader, org_wide) -> tuple[list[FunctionSource], SourceStatus | None]:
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


# ---------------------------------------------------------------- what in it uses the change


@dataclass
class Subject:
    """What changes, as code would call it."""

    app: str  # as links name it: "Creator", "Books"
    mine: Callable[[str], bool]  # does the target of a link mean the changed module or report?
    named: Callable[[Code], set[int]]  # where code names the changed field
    labelled: Callable[[Code], set[int]] = lambda code: set()  # ... by the label people see
    known: set[str] = field(default_factory=set)  # names that may be shown. All of them are setup
    setups: list[AppSetup] = field(default_factory=list)


@dataclass
class Hit:
    source: Source
    cls: str  # uses, label (uses it by its label), field (but not the option), weak, adds
    evidence: list[str]


def uses(s: Subject, t: Target, kind: str, code: list[Source]) -> tuple[list[Hit], list[str]]:
    """What was found, and which code hides the module it works with."""
    out, unclear = [], []
    for source in code:
        found, hidden = _uses(s, t, kind, source)
        if found:
            out.append(found)
        if hidden:
            unclear.append(source.place.label)
    return out, list(dict.fromkeys(unclear))


def _uses(s: Subject, t: Target, kind: str, source: Source) -> tuple[Hit | None, bool]:
    f = FunctionSource(id=source.place.id, api_name=source.place.id, code=source.code, by_line=source.by_line)  # fmt: skip
    code = Code(source.code, by_line=source.by_line)
    calls = [x for x in links.find([f], s.setups, "-") if x.app == s.app]
    hidden = any(not x.target or "(set at run time)" in x.target for x in calls)
    calls = [x for x in calls if x.target and s.mine(x.target)]
    home = source.app == s.app and source.where is not None and s.mine(source.where)
    if not calls and not home:
        return None, hidden
    starts = [0, *(i + 1 for i, c in enumerate(source.code) if c == "\n")]
    lines = {starts[x.line - 1] for x in calls}
    labelled = s.labelled(code)
    named = s.named(code) | labelled
    values = {v.casefold() for v in t.value_names}
    said = {p for p, text in code.literals if text.casefold() in values}
    if kind == "require_field":
        cls, hits = "adds", set() if named else {starts[x.line - 1] for x in calls if x.adds}
    elif not t.field:
        cls, hits = "uses", lines
        if not hits:  # it is a script of what goes away
            return Hit(source, cls, [f"runs on {t.module}"]), hidden
    elif named and (said or kind not in VALUE_KINDS):
        cls = "label" if labelled and kind == "rename_field" else "uses"
        hits = named | said
    elif named:
        cls, hits = "field", named
    else:
        cls, hits = "weak", lines
    if not hits:
        return None, hidden
    return Hit(source, cls, code.evidence(hits, t, s.known)), hidden
