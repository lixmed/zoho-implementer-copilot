"""impact.vN.md: the report for people."""

from __future__ import annotations

from copilot.impact.schema import ImpactReport


def _line(text: str, limit: int = 220) -> str:
    """Org names come from other people: keep them on one line and out of the table markup."""
    text = " ".join(str(text).split()).replace("|", "\\|").replace("`", "'")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _time(minutes: tuple[int, int]) -> str:
    low, high = minutes
    if high < 90:
        return f"{low}–{high} min"
    return f"{low / 60:.1f}–{high / 60:.1f} h"


def describe(r: ImpactReport) -> str:
    i, t = r.intent, r.target.label
    return {
        "hide_field": f"Hide the field {t}",
        "delete_field": f"Delete the field {t}",
        "rename_field": f'Rename the field {t} to "{i.new_name}"',
        "change_field_type": f"Change the type of {t} to {i.new_type}",
        "require_field": f"Make {t} required",
        "rename_picklist_value": f'Rename the option {t} to "{i.new_name}"',
        "remove_picklist_value": f"Remove the option {t}",
        "deactivate_workflow": f"Deactivate the {t}",
        "delete_form": f"Delete the form {t}",
        "delete_report": f"Delete the report {t}",
    }[i.kind]


def render_impact_md(r: ImpactReport) -> str:
    out = [
        f"# Impact analysis: {r.project} (v{r.version})",
        "",
        f"**Change:** {_line(describe(r))}",
    ]
    out += [f"**Asked for in:** {', '.join(r.intent.sources)}",
            f"**Org:** {r.org} ({r.environment}), read {r.snapshot_taken_at:%Y-%m-%d %H:%M} UTC", ""]  # fmt: skip
    if not r.complete:
        out += ["> **INCOMPLETE.** Some areas could not be read, so there may be more references. "
                "See \"Checked\" below.", ""]  # fmt: skip
    out += [f"**{r.headline}**", ""]
    if r.findings:
        out += [f"**Estimated time:** {_time(r.estimate_minutes)}. This is an estimate from a fixed table, not a quote.", ""]  # fmt: skip
    for level in ("high", "medium", "low"):
        found = [f for f in r.findings if f.severity == level]
        if not found:
            continue
        out += [f"## {level.title()} ({len(found)})", ""]
        for f in found:
            out += [f"### {f.id}: {f.what}: {_line(f.where)}", ""]
            out += [f"- `{_line(e)}`" for e in f.evidence]
            if f.used_by:
                out.append(f"- Run by: {_line('; '.join(f.used_by), 400)}")
            if f.other_apps:
                out.append(f"- Also: {_line('; '.join(f.other_apps), 400)}")
            if f.recent_usage:
                out.append(f"- Recent use: {_line(f.recent_usage, 400)}")
            sure = (
                "Zoho's metadata, the exported app or the plan names it"
                if f.confidence == "exact"
                else "found by matching text, so check it"
            )
            out += [f"- Confidence: {f.confidence} ({sure})", f"- Severity: {_line(f.severity_rule)}",
                    f"- Suggested: {f.suggested_action} ({_time(f.estimate_minutes)})", ""]  # fmt: skip
    if r.notes:
        out += ["## Also know", "", *(f"- {_line(n, 400)}" for n in r.notes), ""]
    out += ["## Checked", "", "| Area | Result | Entries | |", "|---|---|---|---|"]
    out += [
        f"| {s.area} | {s.status} | {s.count} | {_line(s.detail or '', 400)} |" for s in r.checked
    ]
    out += ["", "## Not checked", "", "Look at these yourself if they matter for this change:", ""]
    out += [f"- **{n.area}**: {_line(n.why, 400)}" for n in r.not_checked]
    return "\n".join(out) + "\n"
