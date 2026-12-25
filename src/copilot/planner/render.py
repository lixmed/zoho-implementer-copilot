"""plan.md, for the implementer. What the client reads is in client_docs.py."""

from __future__ import annotations

from collections import Counter

from copilot.planner.schema import (
    ConnectionItem,
    FieldItem,
    FunctionItem,
    Plan,
    WorkflowItem,
)
from copilot.projects.requirements import Unit

DELIVERY_TITLES = {
    "api": "Applied via API (after your approval, sandbox first)",
    "handoff": "Handoff: placed by hand from the handoff pack",
    "decision": "Waiting on a client decision",
}
STATUS_ICON = {
    "covered": "✅",
    "needs_clarification": "❓",
    "out_of_scope": "➖",
    "not_addressed": "❌",
}


def _cell(text: str, limit: int = 110) -> str:
    text = text.replace("|", "\\|").replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def short_hash(sha256: str) -> str:
    return sha256[:16]


def _hours(minutes: int) -> str:
    return f"{minutes / 60:.1f} h"


def _app(app: str) -> str:
    from copilot.apps import profiles

    return profiles.title(app)


def _integration(item) -> str:
    how = {"create": "create", "update": "update", "update_or_create": "update or create"}[item.action]  # fmt: skip
    how += f", found by `{item.match_by}`" if item.match_by else ""
    filled, maps = f"{len(item.mapping)} field(s)", list(item.mapping)
    if item.lines:
        of = f"per line of `{item.lines.source}`" if item.lines.source else "in one line"
        filled += f" and {len(item.lines.mapping)} field(s) {of}"
        maps += item.lines.mapping
    finds = [
        f"`{f.where}` by `{f.by}`" + (" (created if missing)" if f.if_missing == "create" else "")
        for f in (m.find for m in maps)
        if f
    ]
    looks_up = f", looks up {', '.join(dict.fromkeys(finds))}" if finds else ""
    return (f"{_app(item.source_app)} `{item.source_where}` → {how} {_app(item.target_app)} `{item.target_where}` "
            f"when {item.event}: {filled}{looks_up}, code in `{item.function}`")  # fmt: skip


def _item_detail(item) -> str:
    if isinstance(item, FieldItem):
        extra = f", values: {', '.join(item.picklist_values)}" if item.picklist_values else ""
        lookup = f" → {item.lookup_module}" if item.lookup_module else ""
        return f"`{item.module}.{item.api_name}` ({item.data_type}{lookup}{extra})"
    if isinstance(item, WorkflowItem):
        acts = ", ".join(a.type for a in item.actions)
        return f"`{item.module}` on {item.trigger} when {item.criteria} → {acts}"
    if isinstance(item, FunctionItem):
        return f"`{item.name}` ({item.category}): {item.purpose}"
    if isinstance(item, ConnectionItem):
        return f"{item.service}, link name `{item.link_name}`"
    if item.kind == "integration":
        return _integration(item)
    if item.kind == "command":
        filled = ", ".join(m.target for m in item.mapping)
        return (f"{_app(item.source_app)} `{item.source_where}`, when {item.event} → {_app(item.target_app)}: "
                f"`{item.operation}` with {filled or 'nothing'}, code in `{item.function}`")  # fmt: skip
    if item.kind == "pull":
        how = "every record, " if item.mode == "sync" else "the record somebody asks for, "
        return (f"{_app(item.source_app)} `{item.source_where}` → {_app(item.target_app)} `{item.target_where}`: {how}"
                f"{len(item.mapping)} field(s), found by `{item.match_by}`, when {item.event}, code in `{item.function}`")  # fmt: skip
    if item.kind == "app_module":
        fields = ", ".join(f"{f.label} ({f.data_type}{f' → {f.lookup_to}' if f.lookup_to else ''})" for f in item.fields)  # fmt: skip
        return f"{_app(item.app)} `{item.where}`: {fields or 'no fields'}"
    if item.kind == "app_workflow":
        from copilot.planner.click_list import starts_when

        return f"{_app(item.app)} `{item.where}`: when {starts_when(item)} → `{item.runs}`"
    if item.kind == "app_field":
        from copilot.apps.handoff import details

        extra = f", {more}" if (more := details(item)) else ""
        return f"{_app(item.app)} `{item.where}`: {item.label} ({item.data_type}{extra})"
    if item.kind == "app_function":
        return f"{_app(item.app)} `{item.name}` on {item.where}: {item.purpose}. Runs: {item.runs_when}"
    return item.kind


def render_plan_md(plan: Plan, units: list[Unit], plan_sha256: str) -> str:
    """`plan_sha256` is the hash of plan.vN.json. `plan approve` shows the same short hash, so
    the reader can tell that what they approve is what they read."""
    unit_text = {u.id: u.text for u in units}
    counts = Counter(c.status for c in plan.coverage)
    total_min = sum(i.estimate_minutes for i in plan.items)
    ticket_h = sum(t.estimate_hours for t in plan.tickets)

    out = [
        f"# Implementation plan: {plan.project} (v{plan.version})",
        "",
        f"_Org: {plan.org or 'not linked'} · created {plan.created_at:%Y-%m-%d %H:%M} UTC"
        + (f" · revises v{plan.based_on_version}_" if plan.based_on_version else "_"),
        "",
        f"**Plan hash:** `{short_hash(plan_sha256)}` (`copilot plan approve` must show the same)",
        "",
        plan.summary,
        "",
        f"**Coverage:** {counts['covered']} covered · {counts['needs_clarification']} need "
        f"clarification · {counts['out_of_scope']} out of scope · "
        f"{counts['not_addressed']} not addressed",
        f"**Estimate:** {_hours(total_min)} configuration + {ticket_h:.1f} h developer tickets",
        "",
    ]
    for level in ("error", "warning"):
        found = [i for i in plan.issues if i.level == level]
        if found:
            out.append(f"### {level.title()}s")
            out += [f"- {f'**{i.ref}** ' if i.ref else ''}{i.message}" for i in found]
            out.append("")

    for delivery, title in DELIVERY_TITLES.items():
        items = [i for i in plan.items if plan.delivery.get(i.id) == delivery]
        if not items:
            continue
        out += [
            f"## {title}",
            "",
            "| ID | What | Detail | Est. | Sources |",
            "|---|---|---|---|---|",
        ]
        for i in items:
            limit = 400 if i.kind == "app_module" else 160
            out.append(
                f"| {i.id} | {_cell(i.title, 60)} | {_cell(_item_detail(i), limit)} | "
                f"{i.estimate_minutes}m | {', '.join(i.sources)} |"
            )
        out.append("")

    conns = [i for i in plan.items if isinstance(i, ConnectionItem)]
    if conns:
        out += ["## Connections and scopes", ""]
        for c in conns:
            out.append(f"**{c.connection_name}** ({c.service}), link name `{c.link_name}`")
            out += [f"- `{s.scope}`: {s.reason}" for s in c.scopes]
            out.append("")

    if plan.questions:
        out += ["## Questions for the client", ""]
        for q in plan.questions:
            blocks = f" _(blocks {', '.join(q.blocks)})_" if q.blocks else ""
            out.append(f"**{q.id}.** {q.question}{blocks}  ")
            out.append(f"Why: {q.why_it_matters}")
            if q.options:
                out.append(f"Options: {' / '.join(q.options)}")
            out.append("")

    if plan.impact:
        handled: dict[str, list[str]] = {}
        for obj in (*plan.items, *plan.questions, *plan.tickets):
            for fid in obj.addresses:
                handled.setdefault(fid, []).append(obj.id)
        out += ["## Impact on what is already in the org", ""]
        for r in plan.impact:
            state = "" if r.complete else " **INCOMPLETE**"
            out.append(
                f"- {_cell(r.change)}: {r.headline}{state} (details: impact.v{r.version}.md)"
            )
        out += [f"- {fid}: handled by {', '.join(ids)}" for fid, ids in sorted(handled.items())]
        out += [
            f"- {a.finding_id}: **accepted risk**: {_cell(a.reason, 300)}"
            for a in plan.accepted_risks
        ]
        out.append("")

    if plan.tickets:
        out += ["## Developer tickets", ""]
        for t in plan.tickets:
            out += [f"### {t.id}: {t.title} ({t.estimate_hours:g} h)", "", t.description, ""]
            out += [f"- [ ] {c}" for c in t.acceptance_criteria]
            out.append("")

    out += [
        "## Requirements coverage",
        "",
        "| | Unit | Requirement | Covered by |",
        "|---|---|---|---|",
    ]
    for c in plan.coverage:
        refs = ", ".join(c.refs) or (c.note or "")
        out.append(
            f"| {STATUS_ICON[c.status]} | {c.unit_id} | {_cell(unit_text.get(c.unit_id, '?'))} | "
            f"{_cell(refs, 60)} |"
        )
    out.append("")
    return "\n".join(out)
