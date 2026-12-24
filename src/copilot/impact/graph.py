"""Who refers to what, built from a snapshot.

Nodes: module, field, value (picklist value), layout, workflow, action, blueprint, function.
Edges point from the thing that would break to the thing it depends on. Each has a type, evidence,
and a confidence: `exact` when Zoho's metadata names the target, `heuristic` when text was matched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from copilot.impact.code_refs import Code
from copilot.impact.collect import action_id, blueprint_actions, rule_actions
from copilot.impact.resolve import ModuleNames, norm
from copilot.impact.schema import Snapshot, Target

_MERGE = re.compile(r"\$\{([^.}]+)\.([^}]+)\}")
_PARTIAL = ("contain", "start", "end")  # comparators that match a part of a value


@dataclass(frozen=True)
class Node:
    id: str
    type: str
    label: str
    active: bool = True


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    type: str
    evidence: str
    confidence: str = "exact"


@dataclass
class Graph:
    nodes: dict[str, Node] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    unread: dict[str, list[str]] = field(default_factory=dict)  # area -> formats we don't know

    def add(self, node: Node) -> str:
        self.nodes.setdefault(node.id, node)
        return node.id

    def into(self, node_id: str, *types: str) -> list[Edge]:
        return [e for e in self.edges if e.target == node_id and (not types or e.type in types)]

    def out_of(self, node_id: str, *types: str) -> list[Edge]:
        return [e for e in self.edges if e.source == node_id and (not types or e.type in types)]


def build(s: Snapshot, target: Target) -> Graph:
    b = _Builder(s, target)
    b.metadata()
    b.field_updates()
    b.functions()
    b.workflows()
    b.blueprints()
    return b.g


class _Builder:
    def __init__(self, s: Snapshot, target: Target):
        self.s, self.t, self.g = s, target, Graph()
        self.names = ModuleNames(s.modules)
        # picklist options of the changed module: field -> any name -> actual value
        self.options: dict[str, dict[str, str]] = {}
        for f in s.fields:
            values = f.get("pick_list_values") or []
            self.options[f["api_name"]] = {
                str(n).casefold(): str(v.get("actual_value") or v.get("display_value"))
                for v in values
                for n in (v.get("actual_value"), v.get("display_value"))
                if n is not None
            }
        self.by_id = {str(f["id"]): f["api_name"] for f in s.fields if f.get("id")}

    # ---- nodes

    def field(self, module: str | None, ref) -> tuple[str, str] | None:
        """(module, api_name) of a field reference. An id of the changed module decides."""
        if isinstance(ref, dict):
            if api := self.by_id.get(str(ref.get("id"))):
                return self.t.module, api
            ref = ref.get("api_name")
        return (module or "?", ref) if isinstance(ref, str) and ref else None

    def field_node(self, key: tuple[str, str]) -> str:
        name = ".".join(key)
        self.g.add(Node(f"module:{key[0]}", "module", key[0]))
        return self.g.add(Node(f"field:{name}", "field", name))

    def value_node(self, key: tuple[str, str], actual: str) -> str:
        name = f"{key[0]}.{key[1]}={actual}"
        return self.g.add(Node(f"value:{name}", "value", name))

    def known(self, key: tuple[str, str], raw) -> str | None:
        options = self.options.get(key[1], {}) if key[0] == self.t.module else {}
        return options.get(str(raw).strip().casefold())

    # ---- edges

    def link(self, source: str, key: tuple[str, str], type_: str, evidence: str) -> None:
        self.g.edges.append(Edge(source, self.field_node(key), type_, evidence))

    def link_values(
        self, source: str, key, raw, type_: str, where: str, comparator: str = ""
    ) -> None:
        """One edge per picklist value that `raw` names."""
        items = raw if isinstance(raw, list) else [raw]
        for item in items:
            if isinstance(item, dict):
                item = item.get("actual_value") or item.get("display_value") or item.get("name")
            if item is None:
                continue
            if actual := self.known(key, item):
                text = f"{where}: {'.'.join(key)} {comparator or 'is'} {actual}".replace("  ", " ")
                if len(items) > 1:
                    text += f" (one of {len(items)} values)"
                self.g.edges.append(Edge(source, self.value_node(key, actual), type_, text))
                continue
            if key[0] != self.t.module:
                continue
            part = str(item).strip().casefold()
            options = set(self.options.get(key[1], {}).values())
            pieces = {p.strip() for p in part.split(",")} if "," in part else set()
            for actual in sorted(options):
                low = actual.casefold()
                partial = part and part in low and any(c in comparator for c in _PARTIAL)
                if partial or low in pieces:
                    text = (
                        f"{where}: {'.'.join(key)} {comparator} a text that also matches {actual}"
                    )
                    self.g.edges.append(
                        Edge(source, self.value_node(key, actual), type_, text, "heuristic")
                    )

    def criteria(self, source: str, module, crit, type_: str, where: str, area: str) -> None:
        """Walk a criteria tree: groups of {field, comparator, value}."""
        if not crit:
            return
        if isinstance(crit, list):
            for c in crit:
                self.criteria(source, module, c, type_, where, area)
            return
        if isinstance(crit, dict) and "group" in crit:
            self.criteria(source, module, crit["group"], type_, where, area)
            return
        key = self.field(module, crit.get("field")) if isinstance(crit, dict) else None
        if not key:
            self.g.unread.setdefault(area, []).append(
                f"a condition of '{self.g.nodes[source].label}' has a format this tool does not know"
            )
            return
        comparator = str(crit.get("comparator") or "").strip()
        comparator = "any value" if "ANYVALUE" in comparator else comparator.replace("_", " ")
        self.link(source, key, type_, f"{where} uses {'.'.join(key)} ({comparator or 'compared'})")
        self.link_values(source, key, crit.get("value"), type_, where, comparator)
        # a condition can also compare with another field
        if crit.get("type") not in (None, "value") and (
            other := self.field(module, crit.get("value"))
        ):
            self.link(
                source, other, type_, f"{where} compares {'.'.join(key)} with {'.'.join(other)}"
            )

    def runs(self, source: str, action: dict, where: str) -> None:
        aid, kind = str(action_id(action)), str(action.get("type"))
        details = action.get("details")
        name = str((details or {}).get("name") or action.get("name") or kind)
        if kind == "functions":
            by_key = {f.id: f for f in self.s.functions} | {
                norm(f.api_name): f for f in self.s.functions
            }
            f = by_key.get(aid) or by_key.get(norm(name))
            node = f"function:{f.id}" if f else self.g.add(Node(f"action:functions:{aid}", "action", f"function '{name}'"))  # fmt: skip
        else:
            label = f"{kind.replace('_', ' ')} '{name}'"
            node = self.g.add(Node(f"action:{kind}:{aid}", "action", label))
        self.g.edges.append(Edge(source, node, "runs", where))
        for module, fname in _MERGE.findall(name):
            f = next((f for f in self.s.fields if norm(fname) in (norm(f["api_name"]), norm(f.get("field_label")))), None)  # fmt: skip
            if f and norm(module) in (norm(self.t.module), norm(self.names.name(module))):
                key = (self.t.module, f["api_name"])
                self.g.edges.append(Edge(source, self.field_node(key), "text",
                                         f"action text contains ${{{module}.{fname}}}", "heuristic"))  # fmt: skip

    # ---- sources

    def metadata(self) -> None:
        for f in self.s.fields:
            key = (self.t.module, f["api_name"])
            node = self.field_node(key)
            expression = (f.get("formula") or {}).get("expression")
            if expression and self.t.field and self.t.field != f["api_name"]:
                words = {norm(w) for w in re.findall(r"\$\{([^}]+)\}", expression)}
                words |= {norm(w.split(".")[-1]) for w in re.findall(r"\$\{([^}]+)\}", expression)}
                plain = re.search(rf"(?<!\w){re.escape(self.t.field)}(?!\w)", expression)
                if plain or words & {norm(self.t.field), norm(self.t.field_label)}:
                    self.g.edges.append(Edge(node, self.field_node((self.t.module, self.t.field)), "formula",
                                             "its formula names the field", "heuristic"))  # fmt: skip
        for lay in self.s.layouts:
            label = f"layout '{lay.get('name')}' ({self.t.module})"
            node = self.g.add(Node(f"layout:{lay.get('id')}", "layout", label))
            for sec in lay.get("sections") or []:
                where = f"section '{sec.get('display_label') or sec.get('name')}'"
                for f in sec.get("fields") or []:
                    if not (key := self.field(self.t.module, f)):
                        continue
                    self.link(
                        node, key, "layout", where + (", required" if f.get("required") else "")
                    )
                    values = f.get("pick_list_values")
                    if values is None:  # older shape: assume it offers every option
                        values = [{"actual_value": v} for v in sorted(set(self.options.get(key[1], {}).values()))]  # fmt: skip
                    for v in values:
                        self.link_values(node, key, v, "layout", where, "offers")

    def field_updates(self) -> None:
        for u in self.s.field_updates:
            module = self.names.name(u.get("module"))
            node = self.g.add(
                Node(f"action:field_updates:{u['id']}", "action", f"field update '{u.get('name')}' ({module})")
            )  # fmt: skip
            key = self.field(module, u.get("field"))
            if not key:
                self.g.unread.setdefault("field update actions", []).append(
                    f"the field update '{u.get('name')}' does not say which field it changes"
                )
                continue
            value = u.get("value")
            if value in (None, "", [], "${EMPTY}"):
                self.link(node, key, "sets", f"empties {'.'.join(key)}")
                self.link(node, key, "sets_empty", f"empties {'.'.join(key)}")
            else:
                self.link(node, key, "sets", f"writes {'.'.join(key)}")
                self.link_values(node, key, value, "sets", "writes", "=")

    def functions(self) -> None:
        self.codes: dict[str, Code] = {}
        names = {f["api_name"] for f in self.s.fields} | {m["api_name"] for m in self.s.modules}
        names |= set(self.t.value_names) | set(self.options.get(self.t.field or "", {}).values())
        for f in self.s.functions:
            label = f"function '{f.api_name}' ({f.category or 'unknown type'})"
            node = self.g.add(Node(f"function:{f.id}", "function", label))
            if f.code is None:
                continue
            code = Code(f.code)
            for called in sorted(code.calls()):
                other = next((x for x in self.s.functions if x.api_name == called), None)
                if other:
                    self.g.edges.append(
                        Edge(node, f"function:{other.id}", "runs", "calls it", "heuristic")
                    )
            if self.t.field:
                self._code_edges(node, code.refs(self.t, self.names, names))
        for f in self.s.other_apps:
            label = f.label or f"{f.category}: '{f.api_name}'"
            node = self.g.add(Node(f"app:{f.id}", "function", label))
            if f.code is not None and self.t.field:
                refs = Code(f.code, by_line=f.by_line).refs(self.t, self.names, names)
                self._code_edges(node, refs)

    def _code_edges(self, node: str, refs) -> None:
        key = (self.t.module, self.t.field)
        text = "\n".join(refs.evidence)

        def add(target: str, type_: str) -> None:
            self.g.edges.append(Edge(node, target, type_, text, "heuristic"))

        if refs.uses_field:
            add(self.field_node(key), "code_weak" if refs.other_module else "code")
        if refs.creates_records:
            add(self.field_node(key), "creates_with" if refs.uses_field else "creates")
        if self.t.value is None:
            return
        value = self.value_node(key, self.t.value)
        if refs.uses_value and refs.uses_field and not refs.other_module:
            add(value, "code")
        elif refs.uses_value or (refs.weak_value and refs.uses_field):
            add(value, "code_weak")
        elif refs.uses_field:
            add(value, "code_field")

    def workflows(self) -> None:
        area = "workflow rules"
        for w in self.s.workflows:
            module = self.names.name(w.get("module"))
            active = bool((w.get("status") or {}).get("active"))
            label = f"workflow rule '{w.get('name')}' ({module})"
            node = self.g.add(Node(f"workflow:{w['id']}", "workflow", label, active))
            when = w.get("execute_when") or {}
            d = when.get("details") or {}
            trigger_module = self.names.name(d.get("trigger_module")) or module
            self.criteria(node, trigger_module, d.get("criteria"), "trigger", "trigger", area)
            if key := self.field(trigger_module, d.get("field")):
                self.link(node, key, "trigger", f"trigger uses the date in {'.'.join(key)}")
            self._section_trigger(node, trigger_module, d.get("section_ids"))
            for n, c in enumerate(w.get("conditions") or [], 1):
                cd = c.get("criteria_details") or {}
                self.criteria(node, module, cd.get("criteria"), "condition", f"condition {n}", area)
                if rel := cd.get("relational_criteria"):
                    other = self.names.name(rel.get("module")) or trigger_module
                    self.criteria(
                        node, other, rel.get("criteria"), "condition", f"condition {n}", area
                    )
            for a in rule_actions(w):
                self.runs(node, a, "runs it")

    def _section_trigger(self, node: str, module: str | None, ids) -> None:
        wanted = {str(i.get("id") if isinstance(i, dict) else i) for i in ids or []}
        if not wanted or module != self.t.module:
            return
        for lay in self.s.layouts:
            for sec in lay.get("sections") or []:
                if str(sec.get("id")) in wanted:
                    for f in sec.get("fields") or []:
                        if key := self.field(module, f):
                            self.link(
                                node, key, "trigger", "trigger: any change in the field's section"
                            )

    def blueprints(self) -> None:
        area = "blueprints"
        for bp in self.s.blueprints:
            module = self.names.name(bp.get("module"))
            active = str(bp.get("status") or "Active").casefold() == "active"
            label = f"blueprint '{bp.get('name')}' ({module})"
            node = self.g.add(Node(f"blueprint:{bp['id']}", "blueprint", label, active))
            key = self.field(module, bp.get("field"))
            if key:
                self.link(node, key, "controls", f"runs on {'.'.join(key)}")
                self._states(node, key, bp)
            self.criteria(node, module, bp.get("criteria"), "bp_condition", "entry condition", area)
            for t in bp.get("transitions") or []:
                where = f"transition '{t.get('name')}'"
                self.criteria(node, module, t.get("criteria"), "bp_condition", where, area)
                for i in t.get("during_inputs") or []:
                    if ikey := self.field(module, i.get("field")):
                        self.link(node, ikey, "bp_input", f"{where} asks for {'.'.join(ikey)}")
                    check = (i.get("validation_filter") or {}).get("criteria")
                    self.criteria(
                        node, module, check, "bp_condition", f"{where}, input check", area
                    )
            for a in blueprint_actions(bp):
                self.runs(node, a, "runs it")

    def _states(self, node: str, key: tuple[str, str], bp: dict) -> None:
        exact, by_name = set(), set()
        for s in bp.get("states") or []:
            option = s.get("pick_list_value") or {}
            if actual := self.known(key, option.get("actual_value")):
                exact.add(actual)
            elif actual := self.known(key, s.get("name")):
                by_name.add(actual)
        for c in bp.get("connections") or []:
            for side in ("from_state", "to_state"):
                if actual := self.known(key, (c.get(side) or {}).get("name")):
                    by_name.add(actual)
        for actual in sorted(exact | by_name):
            sure = actual in exact
            text = f"has a state for {actual}" + ("" if sure else " (matched by the state's name)")
            self.g.edges.append(Edge(node, self.value_node(key, actual), "state", text, "exact" if sure else "heuristic"))  # fmt: skip
