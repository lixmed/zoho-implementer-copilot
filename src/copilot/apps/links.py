"""Which code talks to which other Zoho app, and whether the names it uses exist there.

Found by reading Deluge, so it is a heuristic: a name that is put together at run time is reported
as "set at run time", never guessed. Built-in syncs, such as the CRM integration in Books, are
settings without an API and can't be seen at all.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from copilot.apps import profiles
from copilot.apps.setup import BOOKS_ENTITIES, AppSetup
from copilot.deluge.checks import VERSION, _line_of
from copilot.impact.code_refs import Code
from copilot.impact.schema import FunctionSource

_TASK = re.compile(rf"\bzoho\.(\w+)\.{VERSION}(\w+)\s*\(")
_URL = re.compile(r"https?://[^\s\"'<>]+")
_READS = ("get", "fetch", "search", "list")
_ADDS = ("create", "add", "insert", "upsert", "bulkcreate")
NOT_SERVICES = {"currentdate", "currenttime", "loginuser", "adminuserid", "encryption", "map", "string"}  # fmt: skip


class Link(BaseModel):
    source: str  # e.g. "CRM function 'push_invoice'"
    source_id: str
    app: str  # Creator, Books, CRM, another Zoho app, or a host name
    target: str | None = (
        None  # "viewings/Viewing_Form", "invoices", "Deals"; None = set at run time
    )
    action: str
    line: int
    adds: bool = False  # it makes new records there
    checked: bool = False  # the target was compared with the connected app
    problems: list[str] = Field(default_factory=list)

    def text(self) -> str:
        return f"{self.action} {self.app} {self.target or '(set at run time)'}".strip()


@dataclass
class _Call:
    service: str
    task: str
    line: int
    args: list[tuple[str, str]]  # ("text", content) or ("code", expression)


def _split(code: Code, start: int) -> list[tuple[str, str]]:
    """The arguments of the call whose "(" is right before `start`."""
    depth, at, out, i = 0, start, [], start
    bare = code.bare
    while i < len(bare):
        c = bare[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif c == "," and depth == 0:
            out.append((at, i))
            at = i + 1
        i += 1
    out.append((at, i))
    args = []
    for a, b in out:
        piece = bare[a:b].strip()
        begin = a + (len(bare[a:b]) - len(bare[a:b].lstrip()))
        if len(piece) >= 2 and piece[0] in "\"'" and piece[-1] == piece[0] and piece.count(piece[0]) == 2:  # fmt: skip
            args.append(("text", code.source[begin + 1 : begin + len(piece) - 1]))
        elif piece:
            args.append(("code", code.source[begin : begin + len(piece)]))
    return args


def _calls(code: Code) -> list[_Call]:
    return [
        _Call(
            m.group(1).lower(), m.group(2), _line_of(code.source, m.start()), _split(code, m.end())
        )
        for m in _TASK.finditer(code.bare)
        if m.group(1).lower() not in NOT_SERVICES
    ]


def _keys(code: Code, arg: tuple[str, str]) -> set[str] | None:
    """Keys of the map given to a call. None if they can't be seen completely."""
    kind, text = arg
    if kind != "code":
        return None
    literal = re.compile(r"\"([^\"]*)\"\s*:")
    if text.startswith("{"):
        return set(literal.findall(text))
    if not re.fullmatch(r"\w+", text):
        return None
    name, out, started = re.escape(text), set(), False
    for m in re.finditer(rf"\b{name}\s*=\s*([^;]*);", code.bare):
        value = m.group(1).strip()
        if re.fullmatch(r"(?i)map\s*\(\s*\)", value):
            started = True
        elif value.startswith("{"):
            started = True
            out |= set(literal.findall(code.source[m.start(1) : m.end(1)]))
        else:
            return None
    for m in re.finditer(rf"\b{name}\.(\w+)\s*\(", code.bare):
        if m.group(1) == "put":
            args = _split(code, m.end())
            if not args or args[0][0] != "text":
                return None
            out.add(args[0][1])
        elif m.group(1).lower() in ("putall", "remove"):
            return None
    return out if started else None


def find(sources: Iterable[FunctionSource], setups: list[AppSetup], own: str) -> list[Link]:
    """Links that leave the app `own` ("CRM", "Books" or "Creator")."""
    out, services = [], profiles.by_service()
    for f in sources:
        if f.code is None:
            continue
        code = Code(f.code, by_line=f.by_line)
        label = (
            f"{own} function '{f.api_name}'" if own != "Creator" else f"Creator app '{f.api_name}'"
        )
        for call in _calls(code):
            profile = services.get(call.service)
            app = profile.short if profile else profiles.short(call.service)
            if app == own:
                continue
            action = "reads from" if call.task.lower().startswith(_READS) else "writes to"
            link = Link(source=label, source_id=f.id, app=app, action=action, line=call.line,
                        adds=call.task.lower().startswith(_ADDS))  # fmt: skip
            if app == "Creator":
                _creator(link, call, code, setups)
            elif app == "Books":
                _books(link, call, code, setups)
            elif profile is not None:
                _by_profile(link, call, code, setups, profile)
            elif app == "CRM":
                at = (
                    1 if call.task.lower() == "getrelatedrecords" else 0
                )  # the related list is first
                if len(call.args) > at and call.args[at][0] == "text":
                    link.target = call.args[at][1]
            out.append(link)
        out += _urls(code, label, f.id, own, setups)
    unique = {(x.source_id, x.app, x.target, x.action, x.line): x for x in out}
    return sorted(unique.values(), key=lambda x: (x.source, x.line, x.app))


def _method(code: Code, at: int) -> str:
    """GET, POST, ... of the call that a URL is in. "" if the URL is only put into a variable."""
    before = code.bare[: at - 1]  # without the quote
    if re.search(r"\bpostUrl\s*\(\s*$", before, re.I):
        return "POST"
    start = before.lower().rfind("invokeurl")
    if start == -1 or "]" in before[start:]:
        return ""
    end = code.bare.find("]", at)
    m = re.search(r"\btype\s*:\s*(\w+)", code.bare[start : None if end == -1 else end], re.I)
    return m.group(1).upper() if m else "GET"


def _module_in(path: str, p: profiles.Profile, setups: list[AppSetup]) -> str | None:
    """The first part of a path that is a module or form of this app."""
    d = p.deluge.modules if p.deluge else {}
    names = {*(p.containers.names if p.containers else ()), *p.records, *d, *d.values()}
    names |= {n for s in setups if s.connection.app == p.app for n in s.forms}
    known = {n.casefold() for n in names} | {f"{n.casefold()}s" for n in names}
    return next((x for x in path.split("/") if x.casefold() in known), None)


def _urls(code: Code, label: str, source_id: str, own: str, setups: list[AppSetup]) -> list[Link]:  # fmt: skip
    """Calls by URL. Only the host and a module name are kept: the rest can hold keys or data."""
    out = []
    for pos, text in code.literals:
        for url in _URL.findall(text):
            parts = urlsplit(url)
            host, path = parts.hostname or "", parts.path
            app, target = host, None
            if host.startswith("creator.zoho") or (
                ".zohoapis." in f".{host}" and "/creator/" in path
            ):
                app = "Creator"
                if m := re.search(
                    r"/v2(?:\.1)?/(?:data/|meta/)?[^/]+/([\w-]+)/(?:form|report)/(\w+)", path
                ):
                    target = f"{m.group(1)}/{m.group(2)}"
            elif m := re.search(r"/(books|crm)/v\d(?:\.\d)?/?(\w+)?", path):
                app, target = profiles.short(m.group(1)), m.group(2)
            elif own_host := next((p for p in profiles.all_profiles().values() if p.host != "api"
                                   and host.startswith(f"{p.host}.zoho.")), None):  # fmt: skip
                app, target = own_host.short, _module_in(path, own_host, setups)
            elif same_host := next((p for p in profiles.all_profiles().values() if p.host == "api"
                                    and ".zohoapis." in f".{host}" and path.startswith(f"/{p.app}/")), None):  # fmt: skip
                app, target = same_host.short, _module_in(path, same_host, setups)
            if app != own:
                line, part = _line_of(code.source, pos), (target or "").split("/")[-1]
                adds = bool(part) and path.rstrip("/").endswith(part) and _method(code, pos) == "POST"  # fmt: skip
                out.append(Link(source=label, source_id=source_id, app=app, target=target, action="calls", line=line, adds=adds))  # fmt: skip
    return out


# ---------------------------------------------------------------- does the target exist?


def _creator(link: Link, call: _Call, code: Code, setups: list[AppSetup]) -> None:
    """zoho.creator.createRecord(owner, app, form, values, ..) and the others with a report."""
    texts = [a[1] if a[0] == "text" else None for a in call.args[:3]] + [None] * 3
    app, part = texts[1], texts[2]
    if app:
        link.target = f"{app}/{part or '(set at run time)'}"
    mine = [s for s in setups if s.connection.app == "creator" and s.apps]
    if not app or not mine:
        return
    entry = next((s.apps[app] for s in mine if app in s.apps), None)
    link.checked = True
    if entry is None:
        link.problems.append(f"there is no app '{app}' in the connected Creator workspace")
        return
    creates = call.task.lower().startswith("create")
    known = entry["forms"] if creates else entry["reports"]
    if known is None or not part:
        link.checked = False
        return
    if part not in known:
        what = "form" if creates else "report"
        link.problems.append(f"the Creator app '{app}' has no {what} '{part}'")
        return
    fields = entry["forms"][part]["fields"] if creates else None
    keys = _keys(code, call.args[3]) if creates and len(call.args) > 3 else None
    if fields is None or keys is None:
        return
    names = {f["link_name"] for f in fields}
    link.problems += [f"the form '{part}' has no field '{k}'" for k in sorted(keys - names)]
    needed = {f["link_name"] for f in fields if f.get("mandatory")}
    link.problems += [f"the form '{part}' requires '{k}', which the code does not fill"
                      for k in sorted(needed - keys)]  # fmt: skip


def _by_profile(link: Link, call: _Call, code: Code, setups: list[AppSetup], p: profiles.Profile) -> None:  # fmt: skip
    """Any app whose profile says where the module or form and the values are in its tasks."""
    d, name = p.deluge, p.short
    if len(call.args) <= d.container_at or call.args[d.container_at][0] != "text":
        return
    form = link.target = call.args[d.container_at][1]
    mine = [s for s in setups if s.connection.app == p.app and s.forms]
    if not mine:
        return
    known = {k.casefold(): v for s in mine for k, v in s.forms.items()}
    entry = known.get(form.casefold()) or known.get(form.casefold().removesuffix("s"))
    if entry is None and p.fields and p.fields.custom_only:
        return  # the profile lists only some of the app's modules
    link.checked = True
    if entry is None:
        link.problems.append(f"{name} has no form '{form}'")
        return
    tasks = {k.lower(): v for k, v in (d.create | d.update).items()}
    at = tasks.get(call.task.lower())
    keys = _keys(code, call.args[at]) if at is not None and len(call.args) > at else None
    if entry["fields"] is None:
        link.checked = False
        return
    if keys is None:
        return
    names = {f["link_name"] for f in entry["fields"]}
    unknown = keys - names - set(d.ignore_keys)
    if p.fields and p.fields.custom_only:
        unknown = {k for k in unknown if k.startswith("cf_")}
    link.problems += [f"the {name} form '{form}' has no field '{k}'" for k in sorted(unknown)]
    if call.task.lower() in {k.lower() for k in d.create}:
        needed = {
            f["link_name"] for f in entry["fields"] if f.get("mandatory") and not f.get("section")
        }
        link.problems += [f"the {name} form '{form}' requires '{k}', which the code does not fill"
                          for k in sorted(needed - keys)]  # fmt: skip


def _books(link: Link, call: _Call, code: Code, setups: list[AppSetup]) -> None:
    """zoho.books.createRecord(module, org id, values, connection)"""
    if not call.args or call.args[0][0] != "text":
        return
    module = call.args[0][1]
    link.target = module
    mine = [s for s in setups if s.connection.app == "books"]
    if not mine:
        return
    if module.lower().startswith("cm_"):
        if any(s.read("Books custom modules") for s in mine):
            link.checked = True
            if not any(m.get("module_api_name") == module for s in mine for m in s.modules):
                link.problems.append(f"Books has no custom module '{module}'")
        return
    entity = BOOKS_ENTITIES.get(module.lower())
    known = [f.get("api_name") for s in mine for f in s.fields.get(entity or "", [])]
    if not any(entity in s.fields for s in mine):
        return
    link.checked = True
    used = {text for _, text in code.literals if re.fullmatch(r"cf_\w+", text)}
    everywhere = {f.get("api_name") for s in mine for rows in s.fields.values() for f in rows}
    link.problems += [f"Books has no custom field '{k}'" + (" on this module" if k in everywhere else "")
                      for k in sorted(used - set(known))]  # fmt: skip
