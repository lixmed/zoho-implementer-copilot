"""From graph to findings. A pure function: the same snapshot and change give the same findings,
in the same order, with the same ids. No model is involved."""

from __future__ import annotations

import hashlib
from collections import defaultdict

from copilot.impact.graph import Edge, Graph, build
from copilot.impact.rules import (
    INACTIVE,
    INACTIVE_MINUTES,
    RULES,
    WORKFLOW_RULES,
    Rule,
    severity_for,
)
from copilot.impact.schema import ChangeIntent, Finding, Snapshot, SourceStatus, Target

_RANK = {"high": 0, "medium": 1, "low": 2}


def analyze(
    snapshot: Snapshot, target: Target, intent: ChangeIntent
) -> tuple[list[Finding], list[str], list[SourceStatus]]:
    """(findings, ids of workflow rules involved, source statuses including unknown formats)."""
    g = build(snapshot, target)
    e = _Engine(g, snapshot, target, intent)
    found = e.workflow() if intent.kind == "deactivate_workflow" else e.references()
    found.sort(key=lambda f: (_RANK[f.severity], f.what, f.where, f.id))
    return found, sorted(e.rules), _with_unread(snapshot.sources, g.unread)


def _with_unread(sources: list[SourceStatus], unread: dict[str, list[str]]) -> list[SourceStatus]:
    out = []
    for s in sources:
        if new := list(dict.fromkeys(unread.get(s.area, []))):
            detail = "; ".join(([s.detail] if s.detail else []) + new)
            s = s.model_copy(update={"status": "partial" if s.status == "checked" else s.status,
                                     "detail": detail})  # fmt: skip
        out.append(s)
    return out


class _Engine:
    def __init__(self, g: Graph, s: Snapshot, t: Target, intent: ChangeIntent):
        self.g, self.s, self.t, self.kind = g, s, t, intent.kind
        self.rules: set[str] = set()  # workflow rules whose usage is worth showing

    def references(self) -> list[Finding]:
        groups: dict[tuple[str, str], list[Edge]] = defaultdict(list)
        for edge in self.g.into(self.t.node):
            if edge.type in RULES and severity_for(edge.type, self.kind):
                groups[edge.source, edge.type].append(edge)
        return [
            self._finding(source, type_, edges, RULES[type_], severity_for(type_, self.kind))
            for (source, type_), edges in groups.items()
        ]

    def workflow(self) -> list[Finding]:
        """What stops when the rule is off, and what reacted to it."""
        me, out = self.t.node, []
        for edge in self.g.out_of(me, "runs"):
            others = [e for e in self.g.into(edge.target, "runs") if e.source != me]
            alone = edge.target.startswith("function:") and not others
            severity, rule = WORKFLOW_RULES["stops_only" if alone else "stops"]
            out.append(self._finding(edge.target, "stops", [edge], rule, severity, skip=me))
            for written in self.g.out_of(edge.target, "sets"):
                severity, rule = WORKFLOW_RULES["downstream"]
                groups = defaultdict(list)
                for e in self.g.into(
                    written.target, "trigger", "condition", "bp_condition", "controls"
                ):
                    if e.source != me:
                        groups[e.source].append(e)
                for source, edges in groups.items():
                    edges = [
                        Edge(e.source, e.target, e.type, e.evidence, "heuristic") for e in edges
                    ]
                    out.append(self._finding(source, f"downstream:{written.target}", edges, rule, severity))  # fmt: skip
        if not self.g.nodes[me].active:
            for f in out:
                f.severity, f.severity_rule = "low", "low because the rule is already inactive"
        self.rules.add(str(self.t.workflow_id))
        return list({f.id: f for f in out}.values())

    def _finding(self, source: str, type_: str, edges: list[Edge], rule: Rule, severity: str, skip: str = "") -> Finding:  # fmt: skip
        node = self.g.nodes[source]
        users = self._users(source, skip)
        why, minutes = f"{severity}: {rule.why}", rule.minutes
        if severity != "low" and self._idle(node, users, skip):
            severity, minutes = "low", INACTIVE_MINUTES
            why = f"low instead of {why}, because it is {INACTIVE}"
        involved = [source, *(u.id for u in users)]
        usage = []
        for wid in [i.removeprefix("workflow:") for i in involved if i.startswith("workflow:")]:
            self.rules.add(wid)
            if u := self.s.usage.get(wid):
                name = self.g.nodes[f"workflow:{wid}"].label
                usage.append(u.text() if f"workflow:{wid}" == source else f"{name}: {u.text()}")
        evidence = [line for e in edges for line in e.evidence.split("\n")]
        key = f"{source}|{type_}|{self.kind}|{self.t.node}"
        return Finding(
            id="F-" + hashlib.sha256(key.encode()).hexdigest()[:6],
            node=source,
            severity=severity,
            confidence="exact" if any(e.confidence == "exact" for e in edges) else "heuristic",
            what=rule.title,
            where=node.label + ("" if node.active else " [inactive]"),
            evidence=list(dict.fromkeys(evidence)),
            severity_rule=why,
            used_by=[u.label + ("" if u.active else " [inactive]") for u in users],
            recent_usage="; ".join(usage) or None,
            suggested_action=rule.action,
            estimate_minutes=minutes,
        )

    def _users(self, source: str, skip: str) -> list:
        """Everything that runs this action or function, directly or through another function."""
        found, queue = {}, [source]
        while queue:
            for e in self.g.into(queue.pop(), "runs"):
                if e.source not in found and e.source not in (source, skip):
                    found[e.source] = self.g.nodes[e.source]
                    queue.append(e.source)
        return sorted(found.values(), key=lambda n: n.label)

    def _idle(self, node, users, skip: str) -> bool:
        """Only if we are sure nothing active runs it."""
        if node.type in ("workflow", "blueprint"):
            return not node.active
        if node.type != "action" or skip:
            return False  # functions can be started by buttons, schedules or an API call
        row = next((u for u in self.s.field_updates if node.id == f"action:field_updates:{u['id']}"), {})  # fmt: skip
        read_all = all(s.status == "checked" for s in self.s.sources)
        if any(u.active for u in users) or not read_all:
            return False
        # Zoho says "associated" when anything uses it, also things we don't read
        return bool(users) or row.get("associated") is False
