"""What the client reads: the scope to sign, the test script and the change request.

The client's own sentences are quoted. Ids of the plan (P-001) are only reference numbers next to a
title, so that the documents, the plan and a remark on the phone can be matched.
"""

from __future__ import annotations

import re
from datetime import datetime

from copilot.planner.language import Say
from copilot.planner.schema import ConnectionItem, Plan
from copilot.planner.store import ONLY_WORDS, diff_plans
from copilot.projects.requirements import Unit

LINE = "______________________"
# How a change request names what changed in an item. Other names are shown as the plan has them.
PARTS = {
    "field_label": "name", "label": "name", "singular_label": "name", "plural_label": "name", "layout": "name",
    "picklist_values": "options", "add_values": "options", "rename_values": "options", "retire_values": "options",
    "options": "options", "data_type": "type", "required": "required", "trigger": "starts when", "event": "starts when",
    "runs_when": "starts when", "criteria": "condition", "conditions": "condition", "actions": "actions",
    "mapping": "copied fields",
    "lines": "order lines", "steps_hint": "set up", "changes": "layout", "placement": "layout", "purpose": "purpose",
    "scopes": "access", "profiles": "access", "module": "place", "where": "place", "source_where": "place",
    "target_where": "place", "plural": "name", "record_name": "name", "app_label": "name", "time_zone": "place",
    "fields": "fields", "columns": "fields", "reports": "lists", "lookup_to": "type", "runs": "actions", "operation": "actions",
    "every": "starts when", "at": "starts when", "on_fields": "starts when", "only": "condition", "mode": "starts when",
    "title": "name", "description": "purpose", "acceptance_criteria": "tests",
}  # fmt: skip


def app_titles(plan: Plan) -> list[str]:
    from copilot.apps import profiles

    apps: set[str] = set()
    for i in plan.items:
        if i.kind in ("integration", "command", "pull"):
            apps |= {i.source_app, i.target_app}
        elif i.kind != "connection":
            apps.add(getattr(i, "app", "crm"))
    return [profiles.title(a) for a in sorted(apps, key=lambda a: (a != "crm", a))]


def parts_of(plan: Plan) -> dict[str, str]:
    """Functions and rules -> what they are a part of: the integration, command or read they carry
    out. A rule that starts a function of its own belongs to that function."""
    whole = {i.name: i.id for i in plan.items if i.kind in ("function", "app_function")}
    whole |= {i.function: i.id for i in plan.items if i.kind in ("integration", "command", "pull")}
    named = {i.id: getattr(i, "name", None) if i.kind in ("function", "app_function") else i.runs
             for i in plan.items if i.kind in ("function", "app_function", "app_workflow")}  # fmt: skip
    return {i: whole[f] for i, f in named.items() if whole.get(f, i) != i}


class _Doc:
    """One plan in one language."""

    def __init__(self, plan: Plan, units: list[Unit], say: Say) -> None:
        self.plan, self.say = plan, say
        self.items = {i.id: i for i in plan.items}
        self.tickets = {t.id: t for t in plan.tickets}
        self.questions = {q.id: q for q in plan.questions}
        self.text_of = {u.id: u.text for u in units}
        self.inside = parts_of(plan)

    def title(self, ref: str) -> str:
        obj = self.items.get(ref) or self.tickets.get(ref)
        return self.say.plan(obj.title if obj else self.questions[ref].question)

    def text(self, text: str) -> str:
        """A text of the plan. 'Needed by P-004' also says what P-004 is, and 'see mail:3' quotes it."""

        def named(m: re.Match) -> str:
            if m[0] in self.items or m[0] in self.tickets or m[0] in self.questions:
                return f"“{self.title(m[0])}” ({m[0]})"
            return f"“{self.text_of[m[0]]}”" if m[0] in self.text_of else m[0]

        return re.sub(r"\b[PQT]-\d{3,}\b|[\w.-]+:\d+\b", named, self.say.plan(text))

    def quote(self, unit_ids: list[str]) -> list[str]:
        """The client's sentences, a paragraph each."""
        texts = [self.text_of[u].replace("\n", " / ") for u in unit_ids if u in self.text_of]
        return ["\n>\n".join(f"> {t}" for t in texts), ""] if texts else []

    def by_answer(self, *statuses: str) -> list[tuple[list[str], list[str]]]:
        """(the client's sentences, what they get), with sentences about the same thing together."""
        groups: dict[tuple[str, ...], list[str]] = {}
        for c in self.plan.coverage:
            if c.status in statuses and c.unit_id in self.text_of:
                groups.setdefault(tuple(c.refs), []).append(c.unit_id)
        return [(unit_ids, list(refs)) for refs, unit_ids in groups.items()]

    def worth_naming(self, refs: list[str]) -> list[str]:
        """Without connections: they are a means, and listed under what we need from the client. And
        without the function and the rule that carry out something else in the list."""
        rest = [
            r
            for r in refs
            if not isinstance(self.items.get(r), ConnectionItem) and self.inside.get(r) not in refs
        ]
        return rest or refs


def _signature(say: Say) -> list[str]:
    date = say("Date: {line}", line="____________")
    return [f"{say('Approved by (client): {line}', line=LINE)}   {date}", "",
            f"{say('Approved by (implementer): {line}', line=LINE)}   {date}", ""]  # fmt: skip


def render_signoff(plan: Plan, units: list[Unit], client: str, say: Say | None = None) -> str:
    """What gets built, per requirement, for the client to sign."""
    say = say or Say()
    d = _Doc(plan, units, say)
    out = [f"# {say('{client}: what we will build', client=client)}", "", f"_{say('Scope of work, plan v{n}', n=plan.version)}_", ""]  # fmt: skip
    if apps := app_titles(plan):
        out += [say("Zoho apps: {apps}", apps=say.list(apps)), ""]
    out += [d.text(plan.summary), "", f"## {say('What you asked for, and what you get')}", ""]
    for unit_ids, refs in d.by_answer("covered", "needs_clarification"):
        out += d.quote(unit_ids)
        for ref in d.worth_naming(refs):
            if ref in d.items:
                out.append(f"- **{d.title(ref)}** ({ref}): {d.text(d.items[ref].rationale)}")
            elif ref in d.tickets:
                out.append(f"- **{d.title(ref)}** ({say.list([ref, say('custom development')])})")
            elif ref in d.questions:
                out.append(f"- {say('To confirm: {question}', question=d.title(ref))} ({ref})")
        out.append("")

    needs = [
        say('Access to {service}: somebody with an administrator account there allows the connection "{name}" once. It is used to: {reasons}',
            service=c.service, name=c.connection_name, reasons=say.list(dict.fromkeys(d.text(s.reason) for s in c.scopes)))
        for c in plan.items if isinstance(c, ConnectionItem)
    ]  # fmt: skip
    if plan.questions:
        needs.append(say("Answers to the open questions below"))
    if needs:
        out += [f"## {say('What we need from you')}", "", *(f"- {n}" for n in needs), ""]

    left_out: dict[str, list[str]] = {}
    for c in plan.coverage:
        if c.status == "out_of_scope" and not c.nothing_asked and c.unit_id in d.text_of:
            left_out.setdefault(c.note or "", []).append(c.unit_id)
    if left_out:
        out += [f"## {say('Not included')}", ""]
        for reason, unit_ids in left_out.items():
            out += [*d.quote(unit_ids), f"- {d.text(reason)}", ""]
    if plan.questions:
        out += [f"## {say('Open questions')}", "", say("We need the answers before we build the parts they are about."), ""]  # fmt: skip
        for n, q in enumerate(plan.questions, 1):
            out += [f"{n}. {d.title(q.id)} ({q.id})", f"  - {say('Why we ask: {why}', why=d.text(q.why_it_matters))}"]  # fmt: skip
            if q.options:
                out.append(f"  - {say('Possible answers: {options}', options=' / '.join(d.text(o) for o in q.options))}")  # fmt: skip
            out += [f"  - {say('Your answer: {line}', line=LINE)}", ""]
    return "\n".join([*out, f"## {say('Sign-off')}", "", *_signature(say)])


def untested(plan: Plan) -> list[str]:
    """Items the client will find in the test script without a test."""
    d = _Doc(plan, [], Say())
    listed = {r for c in plan.coverage if c.status == "covered" for r in d.worth_naming(c.refs)}
    return [i.id for i in plan.items if i.id in listed and not i.acceptance_test
            and not isinstance(i, ConnectionItem)]  # fmt: skip


def render_uat_script(plan: Plan, units: list[Unit], client: str, say: Say | None = None) -> str:
    """The client accepts the build with this. Every test traces back to their own words. An item
    without a test is listed too, so that it isn't skipped unseen."""
    say = say or Say()
    d = _Doc(plan, units, say)
    out = [f"# {say('{client}: test script', client=client)}", "", f"_{say('Plan v{n}', n=plan.version)}_", ""]  # fmt: skip
    tests = []
    for unit_ids, refs in d.by_answer("covered"):
        rows = []
        for ref in d.worth_naming(refs):
            if ref in d.items:
                test = d.items[ref].acceptance_test
                rows.append((ref, d.text(test) if test else say("We will show you this one: {title}", title=d.title(ref))))  # fmt: skip
            elif ref in d.tickets:
                rows += [(ref, d.text(c)) for c in d.tickets[ref].acceptance_criteria]
        if rows:
            # the spaces set the widths in Word: there has to be room to write
            head = f"| {say('Ref.'):7} | {say('What to try'):36} | {say('Works?'):7} | {say('Remarks'):28} |"  # fmt: skip
            tests += [*d.quote(unit_ids), head, "|---|---|---|---|"]
            tests += [f"| {ref} | {text.replace('|', '\\|')} | | |" for ref, text in rows] + [""]
    if not tests:
        return "\n".join([*out, say("Nothing to test yet."), ""])
    out += [say("Please try every line and write down whether it works. If something is wrong, note what you did and what you saw."), "", *tests]  # fmt: skip
    out += [f"## {say('Result')}", "", f"- [ ] {say('Everything works')}", f"- [ ] {say('It works, except for the remarks above')}", "",
            f"{say('Tested by: {line}', line=LINE)}   {say('Date: {line}', line='____________')}", ""]  # fmt: skip
    return "\n".join(out)


def _hours(minutes: float) -> str:
    return f"{abs(minutes) / 60:.1f}"


def _more_or_less(minutes: float, say: Say) -> str:
    if _hours(minutes) == "0.0":
        return say("no change")
    if minutes > 0:
        return say("{hours} h more", hours=_hours(minutes))
    return say("{hours} h less", hours=_hours(minutes))


def _short(value: object, say: Say) -> str:
    """A value of the plan in words."""
    if value in (None, "", [], {}):
        return say("nothing")
    if isinstance(value, bool):
        return say("yes") if value else say("no")
    if isinstance(value, list):
        return say.list(_short(v, say) for v in value)
    if isinstance(value, dict):
        if value.get("details") or value.get("reason"):  # an action, a permission
            return say.plan(value.get("details") or value["reason"])
        if "target" in value and "mapping" not in value:
            return f"{value['target']} = {value.get('source') or repr(value.get('constant'))}"
        if "label" in value:  # a field or list of a new form
            kind = f" ({value['data_type']})" if value.get("data_type") else ""
            return say.plan(value["label"]) + kind
        if "comparator" in value:
            return f"{value['field']} {value['comparator']} {_short(value['value'], say)}"
        return say.list(_short(v, say) for v in value.values() if v not in (None, "", [], {}))
    return say.plan(value) if isinstance(value, str) and " " in value else str(value)


def _named(name: str, say: Say) -> str:
    return say(PARTS[name]) if name in PARTS else name.replace("_", " ")


def _same_part(a: object, b: object) -> bool:
    return isinstance(a, dict) and isinstance(b, dict) and a.get("label") is not None and a["label"] == b.get("label")  # fmt: skip


def _change(what: str, before: object, now: object, say: Say) -> list[str]:
    if isinstance(before, dict) and isinstance(now, dict):  # arguments, renamed options
        before, now = [[f"{k}: {v}" for k, v in x.items()] for x in (before, now)]
    if isinstance(before or [], list) and isinstance(now or [], list):
        before, now = before or [], now or []
        rows = []
        for a, b in ((a, b) for a in before for b in now if a != b and _same_part(a, b)):
            before, now = [x for x in before if x is not a], [x for x in now if x is not b]
            for k in (k for k in b if a.get(k) != b[k]):
                rows += _change(f"{say.plan(b['label'])}, {_named(k, say)}", a.get(k), b[k], say)
        if added := [x for x in now if x not in before]:
            rows.append(say("{what}: added {values}", what=what, values=_short(added, say)))
        if removed := [x for x in before if x not in now]:
            rows.append(say("{what}: removed {values}", what=what, values=_short(removed, say)))
        return rows
    return [say("{what}: was {before}, now {now}", what=what, before=_short(before, say), now=_short(now, say))]  # fmt: skip


def render_change_request(
    old: Plan, new: Plan, units: list[Unit], client: str, say: Say | None = None, agreed: datetime | None = None,
) -> str:  # fmt: skip
    """What a change asks for and what it costs, for the client to sign. `agreed`: when `old` was
    approved."""
    say = say or Say()
    diff = diff_plans(old, new)
    before, now = _Doc(old, units, say), _Doc(new, units, say)
    known = {c.unit_id for c in old.coverage}
    notes = {c.unit_id: c.note for c in new.coverage if c.status == "out_of_scope" and c.note}

    since = say("From plan v{old} to v{new}", old=old.version, new=new.version)
    if agreed:
        since = say.list([since, say("compared with what was approved on {date}", date=f"{agreed:%Y-%m-%d}")])  # fmt: skip
    settings, code = diff.estimate_delta_minutes, diff.estimate_delta_ticket_hours * 60
    out = [f"# {say('{client}: change request', client=client)}", "", f"_{since}_", "",
           f"**{say('Effort: {effort}', effort=_more_or_less(settings + code, say))}**", ""]  # fmt: skip
    if _hours(settings) != "0.0" and _hours(code) != "0.0":
        out += [f"- {say('configuration: {effort}', effort=_more_or_less(settings, say))}",
                f"- {say('custom development: {effort}', effort=_more_or_less(code, say))}", ""]  # fmt: skip

    added = [i for i in new.items if i.id not in before.items]
    added += [t for t in new.tickets if t.id not in before.tickets]
    gone = [i for i in old.items if i.id not in now.items]
    gone += [t for t in old.tickets if t.id not in now.tickets]

    def hours(obj) -> str:
        minutes = getattr(obj, "estimate_minutes", None)
        return say("{hours} h", hours=_hours(obj.estimate_hours * 60 if minutes is None else minutes))  # fmt: skip

    if added:
        out += [f"## {say('New')}", ""]
        for i in added:
            why = f": {now.text(i.rationale)}" if i.id in now.items else ""
            out += now.quote([u for u in i.sources if u not in known])
            out += [f"- **{now.title(i.id)}** ({say.list([i.id, hours(i)])}){why}", ""]
    if gone:
        out += [f"## {say('No longer included')}", ""]
        for i in gone:
            why = next((notes[u] for u in i.sources if u in notes), None)
            out.append(f"- **{before.title(i.id)}** ({say.list([i.id, hours(i)])})" + (f": {now.text(why)}" if why else ""))  # fmt: skip
        out.append("")
    changed = [(c.id, c.fields, c.estimate_delta_minutes) for c in diff.changed]
    for t in new.tickets:
        if was := before.tickets.get(t.id):
            a, b = was.model_dump(mode="json"), t.model_dump(mode="json")
            minutes = (t.estimate_hours - was.estimate_hours) * 60
            changed.append((t.id, {k: (a[k], b[k]) for k in a if a[k] != b[k]}, minutes))
    rows = []
    for ref, fields, minutes in changed:
        lines = []
        for name, (a, b) in fields.items():
            if name not in (*ONLY_WORDS, "estimate_hours", "related_items"):
                lines += _change(_named(name, say), a, b, say)
        if lines or _hours(minutes) != "0.0":  # the hours have to add up
            rows += [f"- **{now.title(ref)}** ({say.list([ref, _more_or_less(minutes, say)])})"]
            rows += [f"  - {line}" for line in dict.fromkeys(lines)]
    if rows:
        out += [f"## {say('Changed')}", "", *rows, ""]
    for heading, ids, doc in (
        (say("New questions"), diff.questions_added, now),
        (say("Answered, or no longer needed"), diff.questions_resolved, before),
    ):
        if ids:
            out += [f"## {heading}", "", *(f"- {doc.title(q)} ({q})" for q in ids), ""]
    if not (added or gone or rows):
        out += [say("Nothing that gets built changes."), ""]
    return "\n".join([*out, f"## {say('Sign-off')}", "", *_signature(say)])
