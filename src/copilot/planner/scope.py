"""Pre-sale scope: what a client's documents ask for, before anyone has seen their org.

The model proposes items, assumptions, exclusions and questions, each tied to the client's
sentences. Code checks that nothing is left out, sets the hours from a fixed table, and marks what
can't be known without the org. There is no field for a price: one appears only if the human gives
an hourly rate on the command line. No org is read, also if the project has one.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from copilot.planner.schema import OutOfScope, SourceIds
from copilot.planner.validate import expand_ranges, unread_error
from copilot.privacy.untrusted import suspicious
from copilot.projects.requirements import Unit, load_units, requirements_hash
from copilot.projects.workspace import Project

Kind = Literal[
    "setup", "automation", "custom_code", "integration", "data_migration", "reporting", "training",
]  # fmt: skip
Size = Literal["small", "medium", "large"]

# Hours (from, to). The author's rough guesses, not measurements: change them to fit your team.
HOURS: dict[str, dict[str, tuple[float, float]]] = {
    "setup": {"small": (0.5, 1), "medium": (1, 3), "large": (3, 8)},
    "automation": {"small": (1, 2), "medium": (2, 5), "large": (5, 12)},
    "custom_code": {"small": (3, 6), "medium": (6, 16), "large": (16, 40)},
    "integration": {"small": (4, 10), "medium": (10, 30), "large": (30, 80)},
    "data_migration": {"small": (2, 6), "medium": (6, 16), "large": (16, 40)},
    "reporting": {"small": (0.5, 1), "medium": (1, 3), "large": (3, 6)},
    "training": {"small": (1, 2), "medium": (2, 4), "large": (4, 8)},
}
OVERHEAD = (0.20, 0.35)  # testing, delivery and project management
OPEN_QUESTION_FACTOR = 1.5  # on the upper end, if an answer could change the item
ALWAYS_NEEDS_ORG = {
    "custom_code": "whether the edition allows custom functions, and what exists already",
    "integration": "existing connections, and the other system's access",
    "data_migration": "the amount and quality of the existing data",
}
MONEY = re.compile(
    r"(?:[$€£]|\b(?:USD|EUR|GBP|AED|SAR|EGP)\b)\s*\d|\d[\d.,]*\s*(?:[$€£]|\b(?:USD|EUR|GBP|AED|SAR|EGP|dollars?|euros?)\b)",
    re.I,
)


class ScopeItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^S-\d{3,}$")
    title: str
    description: str = Field(description="what the client gets, in their words")
    kind: Kind
    size: Size = Field(description="your judgement; the server turns it into hours")
    sources: SourceIds
    needs_org_access: str | None = Field(
        default=None, description="what can only be known after seeing the client's CRM"
    )


class Assumption(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    affects: list[str] = Field(default_factory=list, description="scope item ids")


class Exclusion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(description="something a client could expect, but that is not included")


class ScopeQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str
    why_it_matters: str
    affects: list[str] = Field(default_factory=list, description="scope item ids")
    sources: SourceIds


class ScopeDraft(BaseModel):
    """What the model submits. Don't add hours or prices: the server computes hours, and prices
    are the human's decision."""

    model_config = ConfigDict(extra="forbid")
    summary: str = Field(description="3-5 sentences, client-readable")
    items: list[ScopeItem] = Field(min_length=1)
    assumptions: list[Assumption] = Field(min_length=1)
    exclusions: list[Exclusion] = Field(min_length=1)
    questions: list[ScopeQuestion] = Field(default_factory=list)
    not_a_requirement: list[OutOfScope] = Field(default_factory=list)


class Scope(ScopeDraft):
    project: str
    version: int
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    requirements_sha256: str
    hours: dict[str, tuple[float, float]]
    total_hours: tuple[float, float]  # with overhead


def check(raw: dict, units: list[Unit]) -> tuple[ScopeDraft | None, list[str]]:
    try:
        d = ScopeDraft.model_validate(raw)
    except ValidationError as exc:
        return None, [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors(include_url=False)]  # fmt: skip
    d.not_a_requirement = expand_ranges(d.not_a_requirement, units)
    errors, known = [], {u.id for u in units}
    unread = {u.id for u in units if u.unread}
    errors += [f"{i.id}: {unread_error(s, 'not_a_requirement')}" for i in d.items for s in i.sources if s in unread]  # fmt: skip
    ids = [i.id for i in d.items]
    errors += [f"duplicate id {x}" for x in sorted({x for x in ids if ids.count(x) > 1})]
    cited = [(i.id, s) for i in d.items for s in i.sources]
    cited += [("question", s) for q in d.questions for s in q.sources]
    cited += [("not_a_requirement", o.unit_id) for o in d.not_a_requirement]
    errors += [f"{who}: {s!r} is not a requirement unit id" for who, s in cited if s not in known]
    for x in (*d.assumptions, *d.questions):
        errors += [f"unknown scope item {a!r}" for a in x.affects if a not in ids]
    missing = sorted(known - {s for _, s in cited})
    if missing:
        errors.append(f"not addressed: {', '.join(missing)}. Cite them, or list them in not_a_requirement with a reason")  # fmt: skip
    client_text = " ".join(u.text for u in units)
    for m in MONEY.finditer(" ".join(_texts(d))):
        if m.group(0) not in client_text:
            errors.append(f"{m.group(0)!r} looks like a price. Prices are the human's decision")
    return d, errors


def _texts(d: ScopeDraft) -> list[str]:
    out = [d.summary]
    for i in d.items:
        out += [i.title, i.description, i.needs_org_access or ""]
    out += [a.text for a in d.assumptions] + [e.text for e in d.exclusions]
    return out + [t for q in d.questions for t in (q.question, q.why_it_matters)]


def item_hours(item: ScopeItem, questions: list[ScopeQuestion]) -> tuple[float, float]:
    low, high = HOURS[item.kind][item.size]
    if any(item.id in q.affects for q in questions):
        high *= OPEN_QUESTION_FACTOR
    return low, high


def scope_dir(project: Project) -> Path:
    return project.path / "scope"


def _versions(project: Project) -> list[int]:
    names = (
        re.fullmatch(r"scope\.v(\d+)\.json", p.name) for p in scope_dir(project).glob("*.json")
    )
    return sorted(int(m.group(1)) for m in names if m)


def save(project: Project, raw: dict) -> tuple[Scope | None, list[str]]:
    units = load_units(project.requirements_dir)
    draft, errors = check(raw, units)
    if draft is None or errors:
        return None, errors
    hours = {i.id: item_hours(i, draft.questions) for i in draft.items}
    low, high = (sum(h[n] for h in hours.values()) for n in (0, 1))
    old = _versions(project)
    scope = Scope(
        **draft.model_dump(), project=project.slug, version=old[-1] + 1 if old else 1,
        requirements_sha256=requirements_hash(units), hours=hours,
        total_hours=(round(low * (1 + OVERHEAD[0]), 1), round(high * (1 + OVERHEAD[1]), 1)),
    )  # fmt: skip
    for i in scope.items:
        i.needs_org_access = i.needs_org_access or ALWAYS_NEEDS_ORG.get(i.kind)
    scope_dir(project).mkdir(exist_ok=True)
    path = scope_dir(project) / f"scope.v{scope.version}.json"
    path.write_text(scope.model_dump_json(indent=2), "utf-8")
    path.with_suffix(".md").write_text(render_scope(scope, units), "utf-8")
    return scope, []


def load(project: Project) -> Scope:
    versions = _versions(project)
    if not versions:
        raise LookupError(
            "no scope yet. In Claude Code, use the presale_scope prompt for this project: it reads the "
            "client's documents and saves a first version"
        )
    path = scope_dir(project) / f"scope.v{versions[-1]}.json"
    return Scope.model_validate_json(path.read_text("utf-8"))


def _h(hours: tuple[float, float]) -> str:
    return f"{hours[0]:g}–{hours[1]:g} h"


def _line(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def render_scope(s: Scope, units: list[Unit], rate: float | None = None, currency: str = "") -> str:
    out = [f"# Scope: {s.project} (v{s.version})", "", _line(s.summary), "",
           "> Based on the documents only. **Nobody has looked at the CRM yet**, so sizes can change.", ""]  # fmt: skip
    if s.requirements_sha256 != requirements_hash(units):
        out += ["> **The documents changed after this scope was made.** Make a new version.", ""]
    if flagged := [u.id for u in units if suspicious(u.text)]:
        out += [f"> Text that reads like instructions to an AI in: {', '.join(flagged)}. Check the items based on it.", ""]  # fmt: skip
    out += ["## What is included", "", "| ID | What | Hours | Needs access to the CRM first | Asked for in |", "|---|---|---|---|---|"]  # fmt: skip
    out += [f"| {i.id} | **{_line(i.title)}**: {_line(i.description)} | {_h(s.hours[i.id])} | "
            f"{'🔍 ' + _line(i.needs_org_access) if i.needs_org_access else ''} | {', '.join(i.sources)} |" for i in s.items]  # fmt: skip
    waiting = sum(bool(i.needs_org_access) for i in s.items)
    out += ["", f"**Total: {_h(s.total_hours)}**, including {OVERHEAD[0]:.0%} to {OVERHEAD[1]:.0%} for testing, delivery and "
            f"project management. This is an estimate from a fixed table, not an offer. {waiting} of {len(s.items)} items "
            "can only be confirmed with access to the CRM.", ""]  # fmt: skip
    if rate is not None:
        low, high = (f"{h * rate:,.0f}" for h in s.total_hours)
        out += [f"**Price range at {rate:g} {currency} per hour: {low} to {high} {currency}.**".replace("  ", " "), ""]  # fmt: skip
    out += ["## Assumptions", ""]
    out += [f"- {_line(a.text)}" + (f" ({', '.join(a.affects)})" if a.affects else "") for a in s.assumptions]  # fmt: skip
    out += ["", "## Not included", "", *(f"- {_line(e.text)}" for e in s.exclusions), ""]
    if s.questions:
        out += ["## Open questions", ""]
        out += [f"{n}. {_line(q.question)} _{_line(q.why_it_matters)}_" + (f" Affects {', '.join(q.affects)}." if q.affects else "")
                for n, q in enumerate(s.questions, 1)]  # fmt: skip
        out.append("")
    if s.not_a_requirement:
        text = {u.id: u.text for u in units}
        out += ["## Read, but not part of the scope", ""]
        out += [f"- \"{_line(text.get(o.unit_id, o.unit_id))}\": {_line(o.reason)}" for o in s.not_a_requirement
                if not o.nothing_asked]  # fmt: skip
        out.append("")
    return "\n".join(out)
