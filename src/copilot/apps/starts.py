"""What starts a function: the rules, buttons and other functions that run it, where Zoho shows them."""

from __future__ import annotations

from copilot.apps.setup import AppSetup
from copilot.impact.code_refs import Code
from copilot.impact.collect import OrgWide, action_id, blueprint_actions, rule_actions
from copilot.impact.resolve import ModuleNames, norm
from copilot.impact.schema import FunctionSource


def crm(wide: OrgWide, names: ModuleNames) -> None:
    """Fills in `started_by` of the CRM functions."""
    by_key = {norm(f.api_name): f.id for f in wide.functions} | {f.id: f.id for f in wide.functions}
    direct: dict[str, list[str]] = {f.id: _by_type(f) for f in wide.functions}

    for text, a in actions(wide, names):
        fid = by_key.get(str(action_id(a))) or by_key.get(norm(a.get("name")))
        if a.get("type") == "functions" and fid and text not in direct[fid]:
            direct[fid].append(text)

    callers: dict[str, list[FunctionSource]] = {}
    for f in wide.functions:
        for name in sorted(Code(f.code).calls()) if f.code else ():
            if (fid := by_key.get(norm(name))) and fid != f.id:
                callers.setdefault(fid, []).append(f)
    for f in wide.functions:
        f.started_by, seen, queue = list(direct[f.id]), {f.id}, [f.id]
        while queue:
            for c in callers.get(queue.pop(0), ()):
                if c.id not in seen:
                    seen.add(c.id)
                    queue.append(c.id)
                    f.started_by += [f"function '{c.api_name}'", *(f"{x}, through '{c.api_name}'" for x in direct[c.id])]  # fmt: skip


def actions(wide: OrgWide, names: ModuleNames) -> list[tuple[str, dict]]:
    """(the rule or blueprint, an action it runs)"""
    out = [(f"workflow rule {rule_name(w, names, quote=True)}", a) for w in wide.workflows for a in rule_actions(w)]  # fmt: skip
    for b in wide.blueprints:
        off = "" if str(b.get("status") or "Active").casefold() == "active" else " [inactive]"
        out += [(f"blueprint '{b.get('name')}' ({names.name(b.get('module'))}){off}", a) for a in blueprint_actions(b)]  # fmt: skip
    return out


def _by_type(f: FunctionSource) -> list[str]:
    """A button's or a schedule's function says so itself. Which button it is, isn't in the API."""
    kind = str(f.category or "").casefold()
    return [] if kind in ("", "automation", "standalone") else [f"a {kind.replace('_', ' ')}"]


def rule_name(w: dict, names: ModuleNames, quote: bool = False) -> str:
    """Only names of fields, never the values of a condition: those can be about people."""
    when = str((w.get("execute_when") or {}).get("type") or "").replace("_", " ")
    fields: list[str] = []
    for c in w.get("conditions") or []:
        _fields((c.get("criteria_details") or {}).get("criteria"), fields)
    asks = f", condition on {' and '.join(dict.fromkeys(fields))}" if fields else ""
    off = "" if (w.get("status") or {}).get("active") else " [inactive]"
    name = f"'{w.get('name')}'" if quote else w.get("name")
    return f"{name} ({names.name(w.get('module'))}, on {when or '?'}{asks}){off}"


def _fields(criteria, out: list[str]) -> None:
    if isinstance(criteria, list):
        for c in criteria:
            _fields(c, out)
    elif isinstance(criteria, dict):
        if "group" in criteria:
            _fields(criteria["group"], out)
        elif name := (criteria.get("field") or {}).get("api_name"):
            out.append(str(name))


def books(s: AppSetup) -> None:
    """Books lists its workflows, buttons and schedules, but not which function each one runs."""
    for f in s.functions:
        near = [f"workflow '{w.get('workflow_name')}'" for w in s.workflows if w.get("entity") == f.where and w.get("is_active", True)]  # fmt: skip
        near += [f"button '{b.get('button_name')}'" for b in s.buttons if b.get("entity") == f.where and b.get("is_active", True)]  # fmt: skip
        more = f" and {len(near) - 4} more" if len(near) > 4 else ""
        f.started_by = [f"something on {f.where or 'Books'}. Zoho doesn't say which"
                        + (f", it could be: {', '.join(near[:4])}{more}" if near else "")]  # fmt: skip
