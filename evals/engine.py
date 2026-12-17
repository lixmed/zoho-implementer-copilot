"""Recall and precision of the impact engine on fake orgs with known dependencies. No model, no
network, no cost. Runs in CI through tests/test_evals.py.

    uv run python -m evals.engine            # the tables and every miss
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field

import httpx

from copilot.impact import service
from copilot.impact.rules import RULES, WORKFLOW_RULES
from copilot.impact.schema import ChangeIntent, ImpactReport, Unresolved
from copilot.orgs.registry import OrgProfile
from copilot.projects.workspace import create_project
from copilot.zoho.client import ZohoReadClient
from evals.engine_cases import Case, cases

# Which edges rest on names in Zoho's metadata, and which on matching text.
EXACT = (
    "trigger",
    "condition",
    "sets",
    "state",
    "controls",
    "bp_condition",
    "bp_input",
    "layout",
    "stops",
)
HEURISTIC = ("code", "creates", "formula", "text", "downstream")
_SAME = {
    "sets_empty": "sets",
    "code_weak": "code",
    "code_field": "code",
    "creates_with": "creates",
    "stops_only": "stops",
}
_TYPE = {r.title: k for k, r in RULES.items()} | {
    r.title: k for k, (_, r) in WORKFLOW_RULES.items()
}


class _Token:
    def get(self, force_refresh: bool = False) -> str:
        return "offline"


@dataclass
class Score:
    hit: int = 0
    missed: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)

    @property
    def recall(self) -> float | None:
        total = self.hit + len(self.missed)
        return self.hit / total if total else None

    @property
    def precision(self) -> float | None:
        total = self.hit + len(self.extra)
        return self.hit / total if total else None


logging.getLogger("httpx").setLevel(logging.WARNING)  # its lines look like real Zoho calls


def report_for(case: Case) -> ImpactReport:
    """The real path: HTTP client, collector, graph, engine. Only Zoho is simulated."""
    reader = ZohoReadClient(
        case.org.api_domain, _Token(), http=httpx.Client(transport=case.org.transport())
    )
    profile = OrgProfile(
        slug="eval",
        name="eval",
        environment="production",
        dc="us",
        accounts_server="x",
        api_domain="x",
        scopes=[],
    )
    saved = {k: os.environ.get(k) for k in ("COPILOT_HOME", "COPILOT_PROJECTS")}
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["COPILOT_HOME"], os.environ["COPILOT_PROJECTS"] = (
            f"{tmp}/home",
            f"{tmp}/projects",
        )
        try:
            p = create_project("eval", "case")
            (p.requirements_dir / "r.md").write_text("- please change it\n", "utf-8")
            result = service.run(p, ChangeIntent(sources=["r:1"], **case.change), profile, reader)
        finally:
            for k, v in saved.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    if isinstance(result, Unresolved):
        raise AssertionError(f"{case.id}: {result.why}")
    if not result.complete:
        raise AssertionError(f"{case.id}: the fixture itself is broken: {result.not_checked[0]}")
    return result


def found_in(report: ImpactReport, serious_only: bool = False) -> set[tuple[str, str]]:
    """Findings as (edge type, name), so they can be compared with the hand-written truth."""
    out = set()
    for f in report.findings:
        if serious_only and f.severity == "low" and "inactive" not in f.severity_rule:
            continue
        kind = _TYPE[f.what]
        quoted = f.where.split("'")[1] if "'" in f.where else f.where
        out.add((_SAME.get(kind, kind), quoted))
    return out


def score(split: str | None = None, serious_only: bool = False) -> dict[str, Score]:
    scores: dict[str, Score] = defaultdict(Score)
    for c in cases(split):
        found = found_in(report_for(c), serious_only)
        for kind, name in sorted(c.truth | found):
            s = scores[kind]
            if (kind, name) in c.truth and (kind, name) in found:
                s.hit += 1
            elif (kind, name) in c.truth:
                s.missed.append(f"{c.id}: {name}")
            else:
                s.extra.append(f"{c.id}: {name}")
    return scores


def total(scores: dict[str, Score], kinds: tuple[str, ...]) -> Score:
    out = Score()
    for k in kinds:
        if k in scores:
            out.hit += scores[k].hit
            out.missed += scores[k].missed
            out.extra += scores[k].extra
    return out


def _pct(x: float | None) -> str:
    return "–" if x is None else f"{x:.0%}"


def table(split: str) -> str:
    scores, serious = score(split), score(split, serious_only=True)
    out = [
        '| Edge type | Based on | References | Recall | Precision | Precision without "low" findings |',
        "|---|---|---|---|---|---|",
    ]
    for based, kinds in (("metadata", EXACT), ("text", HEURISTIC)):
        for k in (*[k for k in kinds if k in scores], None):
            s, t = (
                (scores[k], serious.get(k, Score()))
                if k
                else (total(scores, kinds), total(serious, kinds))
            )
            name = k or f"**all {based}**"
            out.append(
                f"| {name} | {based} | {s.hit + len(s.missed)} | {_pct(s.recall)} | {_pct(s.precision)} | {_pct(t.precision)} |"
            )
    every = total(scores, EXACT + HEURISTIC)
    about = {c.id: c.about for c in cases(split)}
    for title, rows in (("Missed", every.missed), ("Wrongly reported", every.extra)):
        out += ["", f"{title}:" if rows else f"{title}: nothing."]
        out += [f"- `{r}`. {about[r.split(':')[0]]}" for r in rows]
    return "\n".join(out)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    for split in ("dev", "held_out"):
        print(f"### {split}: {len(cases(split))} orgs\n\n{table(split)}\n")


if __name__ == "__main__":
    main()
