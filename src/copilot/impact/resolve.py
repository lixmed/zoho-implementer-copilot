"""From the client's words to one thing in the org, or to a question.

A name only counts if it is the same apart from case, spaces and punctuation, and fits exactly one
thing. "Negotiation" does NOT silently become "Negotiation/Review": a close match is a candidate
and a question for the client.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable

from copilot.impact.schema import VALUE_KINDS, ChangeIntent, Target, Unresolved

# Zoho's own samples call Deals "Potentials" in the blueprint API.
_OLD_NAMES = {"Potentials": "Deals"}


class UnresolvedError(LookupError):
    def __init__(self, unresolved: Unresolved):
        super().__init__(unresolved.why)
        self.unresolved = unresolved


class ModuleNames:
    """Zoho refers to a module by {id, api_name} or by name, and not always by the same name."""

    def __init__(self, modules: list[dict]):
        self._by_id = {str(m["id"]): m["api_name"] for m in modules if m.get("id")}
        self._known = {m["api_name"] for m in modules}

    def name(self, ref) -> str | None:
        if isinstance(ref, dict):
            if found := self._by_id.get(str(ref.get("id"))):
                return found
            ref = ref.get("api_name")
        if not isinstance(ref, str):
            return None
        return ref if ref in self._known else _OLD_NAMES.get(ref, ref)

    def is_module(self, text: str) -> bool:
        return text in self._known or text in _OLD_NAMES


def norm(text: object) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", str(text or "")).casefold().split())


def squash(text: object) -> str:
    return norm(text).replace(" ", "")


def pick_one(
    wanted: str, rows: list[dict], names: tuple[str, ...], what: str, place: str = "your CRM"
) -> dict:
    by_id = [r for r in rows if str(r.get("id")) == wanted.strip()]
    if len(by_id) == 1:
        return by_id[0]
    key = norm(wanted)
    same = [r for r in rows if key and squash(key) in {squash(r.get(n)) for n in names}]
    if len(same) == 1:
        return same[0]
    if same:
        raise UnresolvedError(Unresolved(
            why=f"{wanted!r} fits {len(same)} {what}s", candidates=_show(same, names),
            question_for_client=f"More than one {what} is called \"{wanted}\". Which one do you mean?"))  # fmt: skip

    def close(r: dict) -> bool:
        for n in names:
            other = norm(r.get(n))
            if other and key and (key in other or other in key
                                  or difflib.SequenceMatcher(None, key, other).ratio() > 0.75):  # fmt: skip
                return True
        return False

    near = [r for r in rows if close(r)]
    options = ", ".join(f'"{r.get(names[-1]) or r.get(names[0])}"' for r in near[:8])
    raise UnresolvedError(Unresolved(
        why=f"there is no {what} called {wanted!r}", candidates=_show(near or rows, names),
        question_for_client=f"We found no {what} called \"{wanted}\"."
        + (f" Do you mean {options}?" if near else f" What is it called in {place}?")))  # fmt: skip


def _show(rows: list[dict], names: tuple[str, ...]) -> list[dict]:
    keys = tuple(dict.fromkeys(("id", *names, "module", "field")))
    return [{k: r[k] for k in keys if r.get(k) is not None} for r in rows[:20]]


def module_of(intent: ChangeIntent, modules: list[dict]) -> str:
    rows = [m for m in modules if m.get("api_supported") is not False]
    names = ("api_name", "singular_label", "plural_label")
    return pick_one(intent.module or "", rows, names, "module")["api_name"]


def field_target(
    intent: ChangeIntent,
    module: str,
    fields: list[dict],
    values_of: Callable[[dict], list[dict]],
) -> tuple[Target, dict]:
    """The target, and its field row. `values_of` loads the options of one picklist field."""
    names = ("api_name", "field_label")
    if intent.kind not in VALUE_KINDS:
        f = pick_one(intent.field or "", fields, names, f"field in {module}")
        return _field(module, f), f
    if intent.field:
        picklists = [pick_one(intent.field, fields, names, f"field in {module}")]
    else:
        picklists = [f for f in fields if "picklist" in str(f.get("data_type"))]
    options = [{**v, "field": f["api_name"], "_row": f} for f in picklists for v in values_of(f)]
    where = f"{module}.{picklists[0]['api_name']}" if intent.field else module
    v = pick_one(
        intent.value or "", options, ("actual_value", "display_value"), f"value in {where}"
    )
    f = v["_row"]
    actual = str(v.get("actual_value") or v.get("display_value"))
    shown = str(v.get("display_value") or actual)
    target = _field(module, f)
    return target.model_copy(update={
        "node": f"value:{module}.{f['api_name']}={actual}", "label": f"{target.label} = {shown}",
        "value": actual, "value_names": sorted({actual, shown})}), f  # fmt: skip


def _field(module: str, f: dict) -> Target:
    return Target(node=f"field:{module}.{f['api_name']}", label=f"{module}.{f['api_name']}",
                  module=module, field=f["api_name"], field_label=f.get("field_label"))  # fmt: skip


def workflow_target(intent: ChangeIntent, workflows: list[dict], names: ModuleNames) -> Target:
    rows = [{"id": w["id"], "name": w.get("name"), "module": names.name(w.get("module"))}
            for w in workflows]  # fmt: skip
    if intent.module:
        rows = [r for r in rows if norm(r["module"]) == norm(intent.module)]
    w = pick_one(intent.workflow or "", rows, ("name",), "workflow rule")
    return Target(node=f"workflow:{w['id']}", label=f"workflow rule '{w['name']}' ({w['module']})",
                  module=w["module"], workflow_id=str(w["id"]))  # fmt: skip
