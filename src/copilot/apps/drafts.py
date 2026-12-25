"""The three kinds of plan items this tool writes Deluge for: `integration` (records from one app to
another), `command` (telling another app to do something) and `pull` (reading another app's records
into a Creator app)."""

from __future__ import annotations

from types import ModuleType

from copilot.apps import commands, integrate, profiles, pulls
from copilot.apps.sides import an

_BY: dict[str, ModuleType] = {"integration": integrate, "command": commands, "pull": pulls}
KINDS = tuple(_BY)


def check(item, items: list, org) -> list[tuple[str, str]]:
    """("error" | "warning", message)"""
    return _BY[item.kind].check(item, list(items), org)


def generate(item, org, items: list) -> dict[str, str]:
    """Function name -> Deluge. LookupError says why there is none."""
    return _BY[item.kind].generate(item, org, list(items))


def operations(app: str) -> dict:
    """What a `command` can tell an app to do, for whoever writes the plan."""
    p = profiles.get(app)
    out = {}
    for name, o in p.operations.items():
        values = {
            n: {"needs": a.means or f"the id of {an(a.of)}" if a.kind == "id" or a.means else an(a.kind), "required": a.required}
            | ({"options": a.options} if a.options else {})
            for n, a in o.arguments.items()
        }  # fmt: skip
        out[name] = {"does": o.does, "mapping": values, "scope": o.scope, "twice_does_no_harm": o.repeatable, "docs": o.docs}  # fmt: skip
        out[name] |= {k: v for k, v in (("may_tell_people", o.sends), ("limit", o.limit), ("docs_leave_open", o.unverified)) if v}  # fmt: skip
    return {
        "app": p.title, "commands": out,
        "all_records_can_be_read_into_creator": p.lists is not None,
        "records_can_be_created": p.deluge is not None,
    }  # fmt: skip
