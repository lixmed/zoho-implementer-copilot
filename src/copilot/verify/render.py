"""verify.vN.md: what was asked for, and what is in the org."""

from __future__ import annotations

from collections import Counter

from copilot.orgs.registry import shown
from copilot.verify.service import LABEL, VerifyReport


def _cell(text: str, limit: int = 160) -> str:
    text = " ".join(str(text).split()).replace("|", "\\|")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render_verify_md(r: VerifyReport) -> str:
    count = Counter(LABEL[x.status] for x in r.requirements)
    out = [
        f"# Delivery check: {r.project} (v{r.version})", "",
        f"Plan v{r.plan_version} compared with **{shown(r.org)}** ({r.environment}) on {r.checked_at:%Y-%m-%d %H:%M} UTC."
        + (f" Other apps: {'; '.join(r.apps)}." if r.apps else ""), "",
        "**Requirements:** " + " · ".join(f"{n} {label}" for label, n in count.most_common()), "",
    ]  # fmt: skip
    if not r.complete:
        out += ["> **INCOMPLETE.** Some parts of the org could not be read. See the end.", ""]
    out += [f"- {_cell(n, 300)}" for n in r.notes] + ([""] if r.notes else [])
    out += ["| Requirement | Text | Status | Items |", "|---|---|---|---|"]
    out += [f"| {x.unit_id} | {_cell(x.text, 110)} | **{LABEL[x.status]}**{f' ({_cell(x.note)})' if x.note else ''} | {', '.join(x.items)} |"
            for x in r.requirements]  # fmt: skip
    out += ["", "## Evidence", ""]
    for i in r.items:
        out += [f"### {i.item_id}: {_cell(i.title)}: {LABEL[i.status]}", ""]
        out += [f"- ❌ {_cell(d, 300)}" for d in i.differences]
        out += [f"- {_cell(e, 300)}" for e in i.evidence]
        out.append("")
    if open_ := [i.item_id for i in r.items if i.status == "needs_manual_confirmation"]:
        out += ["## To confirm by hand", "",
                f"Check {', '.join(open_)} in Zoho yourself, then for each one:", "",
                f'`copilot verify {r.project} --confirm {open_[0]} --note "what you checked"`', ""]  # fmt: skip
    if not r.complete:
        out += ["## Could not be read completely", ""]
        out += [f"- {s.area}: {_cell(s.detail or s.status, 300)}" for s in r.sources if s.status != "checked"]  # fmt: skip
    return "\n".join(out) + "\n"
