"""The scripts of an exported Creator app that work with another app or service, one at a time.

One at a time, because two scripts often use the same variable names, and because a person wants to
know which one to open. What starts a script is told in the words of the export.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from copilot.apps.creator_app import App, Node, Part, page_code, prop
from copilot.deluge.checks import VERSION
from copilot.impact.code_refs import Code
from copilot.impact.creator_refs import Place, page_place, runners, runs
from copilot.impact.creator_refs import scripts as own_scripts

# Values that Deluge knows everywhere (zoho.currentdate.addDay(1)). They look like calls to an app.
NOT_SERVICES = ("currentdate", "currenttime", "loginuser", "loginuserid", "loginuserrole", "adminuser",
                "adminuserid", "ipaddress", "appname", "appuri", "device", "encryption", "map", "string")  # fmt: skip
LEAVES = re.compile(
    rf"\bzoho\.(?!(?:{'|'.join(NOT_SERVICES)})\b)\w+\.{VERSION}\w+\s*\(|\b(?:invokeurl|geturl|posturl)\b", re.I)  # fmt: skip
_CRM_URL = re.compile(r"/crm/v\d", re.I)  # may be put together here and called elsewhere
MAX_BLOCK_LINES = 150
# A line that defines a form or field in an export, not a script: "type = picklist" has no ";".
_DEFINITION = re.compile(r"^\s*(type|displayname|values|width|height)\s*=[^;]*$", re.M)


@dataclass
class Script:
    id: str
    label: str  # "workflow 'Tell the customer' (Orders)"
    code: str  # after empty lines, so its line numbers are those of the file (of a page: its own)
    started_by: list[str] = field(default_factory=list)
    active: bool = True


def scripts(app: App) -> list[Script]:
    if app.root is None:
        return []
    owners = {id(part.node): (place, part) for place, part in own_scripts(app)}
    pages = {id(p.node) for p in app.pages}
    called, found = runs(app), {}
    hits = [m.start() for m in LEAVES.finditer(app.code.bare)]
    hits += [at for at, text in app.code.literals if _CRM_URL.search(text)]
    for at in sorted(hits):
        path = list(app.root.at(at).up())
        if any(id(n) in pages for n in path):
            continue  # read below, without its markup
        mine = next((n for n in path if id(n) in owners or _is_form(n)), None)
        place, part = owners.get(id(mine), (None, None))
        inside = path[: path.index(mine)] if mine else path[:-1]
        unit = mine if place and place.id.startswith("function:") else _unit(app, inside, mine)
        if (unit.start, unit.end) in found:
            continue
        first = app.text.count("\n", 0, unit.start) + 1
        if place:
            started = _started(app, place, part, unit, inside, called)
        elif mine:
            name = mine.header.split()[1]
            place = Place(f"form:{name}", f"form '{name}'")
            started = [f"a record of {name}: {', '.join(_steps(unit, inside))}"]
        else:
            last = app.text.count("\n", 0, unit.end) + 1
            place, started = Place("other", f"lines {first}-{last}"), []
        found[unit.start, unit.end] = Script(
            f"{place.id}:{first}", place.label + ("" if place.active else " [inactive]"),
            "\n" * (first - 1) + app.text[unit.start : unit.end], started, place.active)  # fmt: skip
    out = list(found.values())
    for p in app.pages:
        code = page_code(app, p)
        if LEAVES.search(Code(code, by_line=True).bare):
            out.append(Script(page_place(p).id, page_place(p).label, code, ["somebody opens the page"]))  # fmt: skip
    return out


def _is_form(n: Node) -> bool:
    return n.kind == "{" and bool(re.match(r"form\s+\w+$", n.header))


def _unit(app: App, inside: list[Node], owner: Node | None) -> Node:
    """The brackets around one script. `inside`: from the call outwards, up to its workflow or form."""
    round_ = [n for n in inside if n.kind == "("]
    if owner and round_:  # custom deluge script ( ... ), or success ( ... ) in older exports
        return round_[-1]

    def is_script(n: Node) -> bool:
        text = app.text[n.start : n.end]
        return n.kind == "{" and text.count("\n") < MAX_BLOCK_LINES and not _DEFINITION.search(text)

    blocks = [n for n in inside if is_script(n)]
    return blocks[-1] if blocks else inside[0] if inside else owner or app.root


def _steps(unit: Node, inside: list[Node]) -> list[str]:
    """["on success"], or ["on add", "success"] as older exports have it."""
    words = [n.header for n in inside[inside.index(unit) :] if n.header] if unit in inside else []
    return [w for w in reversed(words) if not re.match(r"actions\b|custom deluge script", w)]


def _started(app: App, place: Place, part: Part, unit, inside, called) -> list[str]:
    if place.id.startswith("function:"):
        return runners(called, place.id)
    on = f" on {part.form}" if part.form else ""
    if part.kind == "form":
        event = prop(app, part.node, "record event")
        return [f"a record of {part.form}: {', '.join([*([event] if event else []), *_steps(unit, inside)])}"]  # fmt: skip
    if part.kind == "schedule":
        when = prop(app, part.node, "frequency") or prop(app, part.node, "start") or "no time found"
        return [f"a schedule{on}: {when}"]
    return [f"a button{on}" if part.kind == "functions" else f"{part.kind or 'workflow'}{on}"]
