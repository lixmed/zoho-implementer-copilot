"""Integrations between two Zoho apps: checking the field mapping, and writing the Deluge for it.

A plan item says: when this happens in app A, create or update a record in app B, with this mapping. Code
checks both sides against the connected apps and generates the first version of the function. The
agent may improve it; it goes through the same checks, approval and build as any other function.

Created records are written once: the new record's id is stored in a field of the source record,
and the function does nothing when that field is filled.

Updates find their record by that stored id, or by one field that must match exactly. When it is
not clear which record is meant, or the search failed, nothing is written.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from copilot.apps import profiles
from copilot.apps.setup import BOOKS_ENTITIES
from copilot.planner.schema import (
    AppFieldItem,
    AppFunctionItem,
    ConnectionItem,
    FieldItem,
    FunctionItem,
    IntegrationItem,
)

CAN_STORE = ("crm", "creator")  # where generated code can write the new id back to the source
CRM = profiles.DelugeSpec(
    service="crm", container_at=0, create={"createRecord": 1}, update={"updateRecord": 2},
    create_call='zoho.crm.createRecord("{where}", {values}, quiet, "{connection}")', new_id='response.get("id")',
    update_call='zoho.crm.updateRecord("{where}", {record}.toLong(), {values}, quiet, "{connection}")',
    updated='response.get("id") != null', quiet=True,
    search_call='zoho.crm.searchRecords("{where}", "({key}:equals:" + {match} + ")", 1, 200, Map(), "{connection}")',
)  # fmt: skip
UNSAFE_IN_SEARCH = ('"', "\\", "(", ")", ",", "|")  # could end the value and change the search


def spec(app: str) -> profiles.DelugeSpec | None:
    if app == "crm":
        return CRM
    p = profiles.all_profiles().get(app)
    return p.deluge if p else None


@dataclass
class Side:
    """The fields of one end of an integration."""

    names: set[str] = field(default_factory=set)
    required: set[str] = field(default_factory=set)
    planned: set[str] = field(default_factory=set)  # api names we expect for fields of this plan
    complete: bool = True  # False: the app lists only custom fields


def planned_names(label: str) -> set[str]:
    """Names an app is likely to give a new field. Known for sure only after it was created."""
    word = re.sub(r"\W+", "_", label.strip()).strip("_")
    return {word, f"cf_{word.lower()}"}


def side(app: str, where: str, items: list, org) -> Side | str:
    """The fields of `where`, or why they are not known."""
    out = Side()
    for i in items:
        if isinstance(i, AppFieldItem) and (i.app, i.where) == (app, where):
            out.planned |= planned_names(i.label)
    if app == "crm":
        out.planned |= {i.api_name for i in items if isinstance(i, FieldItem) and i.module == where}
        if not org.available:
            return "the CRM setup could not be read"
        if not org.has_module(where):
            return f"!CRM has no module '{where}'"
        out.names = set(org.fields_by_module[where]) | {"id"}
        return out
    title = profiles.title(app)
    setups = [s for s in org.apps or [] if s.connection.app == app]
    if not setups:
        return f"no {title} connected"
    if app == "books":
        rows = next((s.fields[where] for s in setups if where in s.fields), None)
        if rows is None:
            known = where in BOOKS_ENTITIES.values()
            return (
                f"the fields of '{where}' could not be read"
                if known
                else f"!Books has no entity '{where}'"
            )
        out.names, out.complete = {f.get("api_name") for f in rows}, False
        out.required = {f.get("api_name") for f in rows if f.get("is_mandatory")}
        return out
    if app == "creator":
        link, _, form = where.partition("/")
        entry = next((s.apps[link] for s in setups if link in s.apps), None)
        if entry is None:
            return f"!the connected Creator workspace has no app '{link}'"
        if form not in (entry["forms"] or {}):
            return f"!the Creator app '{link}' has no form '{form}'"
        rows = entry["forms"][form]["fields"]
    else:
        entry = next((s.forms[where] for s in setups if where in s.forms), None)
        if entry is None:
            return f"!{title} has no form or module '{where}'"
        rows = entry["fields"]
        spec = profiles.get(app).fields
        out.complete = not (spec and spec.custom_only)
    if rows is None:
        return f"the fields of '{where}' could not be read"
    out.names = {f["link_name"] for f in rows}
    out.required = {f["link_name"] for f in rows if f.get("mandatory") and not f.get("section")}
    return out


def check(it: IntegrationItem, items: list, org) -> list[tuple[str, str]]:
    """("error" | "warning", message) for one integration of a plan."""
    out: list[tuple[str, str]] = []
    known = profiles.all_profiles()
    for app in (it.source_app, it.target_app):
        if app != "crm" and app not in known:
            return [("error", f"unknown app '{app}' (known: crm, {', '.join(sorted(known))})")]
    if it.target_app != "crm" and known[it.target_app].deluge is None:
        out.append(("warning", f"how Deluge creates records in {profiles.title(it.target_app)} is not known, so no code is generated"))  # fmt: skip

    fn = next((i for i in items if isinstance(i, (FunctionItem, AppFunctionItem)) and i.name == it.function), None)  # fmt: skip
    if fn is None:
        out.append(("error", f"the plan has no function '{it.function}' to hold the code"))
    else:
        runs_in = fn.app if isinstance(fn, AppFunctionItem) else "crm"
        if runs_in != it.source_app:
            out.append(("error", f"'{it.function}' runs in {profiles.title(runs_in)}, but the integration starts in {profiles.title(it.source_app)}"))  # fmt: skip
        if it.connection not in fn.connections:
            out.append(
                (
                    "error",
                    f"the function '{it.function}' must list the connection '{it.connection}'",
                )
            )
    if not any(isinstance(i, ConnectionItem) and i.link_name == it.connection for i in items):
        out.append(
            (
                "warning",
                f"connection '{it.connection}' is not in this plan, so it must exist already",
            )
        )

    source = side(it.source_app, it.source_where, items, org)
    target = side(it.target_app, it.target_where, items, org)
    for end, found, used in (("source", source, {m.source for m in it.mapping if m.source}),
                             ("target", target, {m.target for m in it.mapping})):  # fmt: skip
        if isinstance(found, str):
            level = "error" if found.startswith("!") else "warning"
            out.append(
                (
                    level,
                    found.lstrip("!")
                    + ("" if level == "error" else f", so the {end} fields were not checked"),
                )
            )
            continue
        for name in sorted(used - found.names):
            if name in found.planned:
                out.append(("warning", f"{end} field '{name}' is new in this plan. The app decides its real name: check it after it was created"))  # fmt: skip
            elif found.complete or name.startswith("cf_"):
                out.append(("error", f"{end} field '{name}' does not exist on '{it.source_where if end == 'source' else it.target_where}'"))  # fmt: skip
    if isinstance(target, Side):
        missing = target.required - {m.target for m in it.mapping}
        out += [
            ("error", f"'{it.target_where}' requires '{m}', which the mapping does not fill")
            for m in sorted(missing)
        ]
    if it.action != "create":
        out += _check_update(it, org)
    out += _check_circles(it, items)
    for name in ("last_sent_in", "result_in"):
        value = getattr(it, name)
        if value is None:
            continue
        if it.source_app not in CAN_STORE or it.action == "create":
            out.append(("error", f"{name} works only for updates that start in CRM or Creator"))
        elif isinstance(source, Side) and value not in source.names | source.planned:
            out.append(("error", f"{name}: '{value}' does not exist on '{it.source_where}'"))
    if it.store_id_in is None:
        if it.action == "create":
            out.append(("warning", "without store_id_in, running twice creates the record twice"))
    elif it.source_app not in CAN_STORE:
        out.append(("warning", f"generated code can't write store_id_in back in {profiles.title(it.source_app)}: add that part by hand"))  # fmt: skip
    elif isinstance(source, Side) and it.store_id_in not in source.names | source.planned:
        out.append(
            ("error", f"store_id_in: '{it.store_id_in}' does not exist on '{it.source_where}'")
        )
    return out


def _check_update(it: IntegrationItem, org) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    d, name = spec(it.target_app), profiles.title(it.target_app)
    if d is None:
        return out  # already said: no code is generated
    if d.update_call is None:
        return [("error", f"how Deluge updates records in {name} is not known: write that function by hand")]  # fmt: skip
    if it.target_where in d.no_update:
        out.append(("error", f"{name} '{it.target_where}' can't be updated from a field mapping: its docs require the whole "
                    "list of lines (line_items) and delete the ones left out. Write that function by hand"))  # fmt: skip
    if it.store_id_in is None and it.match_by is None:
        out.append(("error", f"action '{it.action}' needs store_id_in or match_by to find the record"))  # fmt: skip
    elif it.action == "update_or_create" and it.match_by is None and it.source_app not in CAN_STORE:
        out.append(("error", f"generated code can't store the new id in {profiles.title(it.source_app)}, so every run "
                    "would create a record: add match_by"))  # fmt: skip
    if it.match_by:
        if d.search_call is None or (it.match_by.startswith("cf_") and it.target_app != "creator"):
            out.append(("error", f"{name} can't be searched by '{it.match_by}' in generated code: use store_id_in"))  # fmt: skip
        if not any(m.target == it.match_by and m.source for m in it.mapping):
            out.append(("error", f"match_by '{it.match_by}' must be filled from a source field in the mapping"))  # fmt: skip
        out.append(("warning", f"records are matched by '{it.match_by}': it must be unique in {name}"))  # fmt: skip
    if it.target_app == "creator":
        app = it.target_where.partition("/")[0]
        known = next((s.apps[app]["reports"] for s in org.apps or []
                      if s.connection.app == "creator" and app in s.apps), None)  # fmt: skip
        if it.target_report is None:
            out.append(("error", "updating Creator needs target_report: records are updated through a report"))  # fmt: skip
        elif known is None:
            out.append(("warning", f"the reports of '{app}' are not known, so '{it.target_report}' was not checked"))  # fmt: skip
        elif it.target_report not in known:
            out.append(("error", f"the Creator app '{app}' has no report '{it.target_report}'"))
    if it.target_app != "crm":
        out += [("warning", n) for n in profiles.get(it.target_app).unverified if n.startswith("Updating:")]  # fmt: skip
    return out


def _ends(it: IntegrationItem) -> tuple[tuple[str, str], tuple[str, str]]:
    return (it.source_app, it.source_where.casefold()), (it.target_app, it.target_where.casefold())


def _check_circles(it: IntegrationItem, items: list) -> list[tuple[str, str]]:
    """Integrations of this plan that could start each other. Workflows that are already in the
    apps are not seen here."""
    out: list[tuple[str, str]] = []
    others = [i for i in items if isinstance(i, IntegrationItem) and i.id != it.id]
    start, end = _ends(it)
    if start == end:
        return [("error", "it writes to the module it starts from, so it would start itself")]

    def quiet(i: IntegrationItem) -> bool:
        return bool((d := spec(i.target_app)) and d.quiet)

    for back in (o for o in others if _ends(o) == (end, start)):
        out.append(("warning", f"with {back.id} this goes both ways: if both records change at once, the last change wins"))  # fmt: skip
        own_id = {m.target for m in it.mapping if m.source and m.source.casefold() == "id"}
        if it.action != "update" and back.action != "update" and back.store_id_in not in own_id:
            out.append(("error", f"{back.id} would create a duplicate of the source record: map the source id into "
                        f"'{back.store_id_in or '(the store_id_in of ' + back.id + ')'}', so it knows its partner"))  # fmt: skip
        if not (quiet(it) or quiet(back) or it.last_sent_in or back.last_sent_in) and "create" not in (it.action, back.action):  # fmt: skip
            out.append(("error", f"it and {back.id} could start each other forever: give one of them last_sent_in"))  # fmt: skip

    def circle(at, path: list[IntegrationItem]) -> bool:
        """A circle of three or more, with no step that is known to start no workflow."""
        for o in others:
            if o in path or quiet(o) or _ends(o)[0] != at:
                continue
            if _ends(o)[1] == start and len(path) >= 1:
                return True
            if circle(_ends(o)[1], [*path, o]):
                return True
        return False

    if not quiet(it) and circle(end, []):
        out.append(("error", "with other integrations of this plan it forms a circle that could run forever: remove one step"))  # fmt: skip
    return out


# ---------------------------------------------------------------- the code


def _text(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def _read(app: str, where: str, name: str) -> str:
    """How code that runs in `app` reads a field of the record that started it."""
    if app == "crm":
        return f'source.get("{name}")'
    if app == "creator":
        return f"input.{name}"
    if app in ("books", "inventory"):
        return f'{where}.get("{name}")'
    return name  # an argument, set under Edit Params (or its like) in that app


def _call(it: IntegrationItem, org_id: str) -> tuple[str, str | None]:
    """(the create call, the expression for the new id)."""
    if it.target_app == "crm":
        return (
            f'zoho.crm.createRecord("{it.target_where}", values, Map(), "{it.connection}")',
            'response.get("id")',
        )
    d = profiles.get(it.target_app).deluge
    where = it.target_where
    singular = where
    if it.target_app == "books":
        where = next((k for k, v in BOOKS_ENTITIES.items() if v == where), where)
    app, _, form = where.partition("/")
    parts = {"org": org_id, "where": where, "app": app, "form": form, "values": "values",
             "connection": it.connection, "singular": singular}  # fmt: skip

    def fill(template: str) -> str:
        for k, v in parts.items():
            template = template.replace("{" + k + "}", v)
        return template

    return fill(d.create_call), fill(d.new_id) if d.new_id else None


def _values(it: IntegrationItem, read) -> list[str]:
    """The map for an update. Empty source fields are left out, so they erase nothing."""
    lines, custom = ["values = Map();"], []
    for m in it.mapping:
        value = _text(m.constant) if m.constant is not None else read(m.source)
        if not m.target.startswith("cf_") or it.target_app == "creator":
            put = [f'values.put("{m.target}", {value});']
        elif it.target_app == "desk":
            put, custom = [f'custom.put("{m.target}", {value});'], ["custom = Map();"]
        else:
            put = ["entry = Map();", f'entry.put("api_name", "{m.target}");', f'entry.put("value", {value});', "custom.add(entry);"]  # fmt: skip
            custom = ["custom = List();"]
        lines += put if m.constant is not None else [f'if(ifnull({value}, "") != "")', "{", *_in(put), "}"]  # fmt: skip
    if custom:
        key = "cf" if it.target_app == "desk" else "custom_fields"
        lines = custom + lines + ["if(custom.size() > 0)", "{", f'\tvalues.put("{key}", custom);', "}"]  # fmt: skip
    return lines


def _in(lines: list[str]) -> list[str]:
    return [f"\t{x}" for x in lines]


def _update_body(it: IntegrationItem, org_id: str, read) -> list[str]:
    """Statements that find the record, write it, and say in `status` what happened."""
    d = spec(it.target_app)
    where = it.target_where
    if it.target_app == "books":
        where = next((k for k, v in BOOKS_ENTITIES.items() if v == where), where)
    app, _, form = where.partition("/")
    parts = {"org": org_id, "where": where, "app": app, "form": form, "values": "values", "record": "target_id",
             "connection": it.connection, "singular": it.target_where, "report": it.target_report or "",
             "key": it.match_by or "", "match": "match", "RECRUIT": where.upper().removesuffix("S")}  # fmt: skip

    def fill(template: str) -> str:
        for k, v in parts.items():
            template = template.replace("{" + k + "}", v)
        return template

    can_store, from_crm = it.source_app in CAN_STORE, it.source_app == "crm"

    def put(name: str, value: str) -> str:
        return f'back.put("{name}", {value});' if from_crm else f"input.{name} = {value};"

    def store(lines: list[str]) -> list[str]:
        """Write to the source record, in one call. Starts none of its own workflows (CRM)."""
        if not lines or not can_store:
            return []
        if not from_crm:
            return lines
        return ["back = Map();", *lines,
                f'info zoho.crm.updateRecord("{it.source_where}", record_id.toLong(), back, quiet);']  # fmt: skip

    linked = f'ifnull({read(it.store_id_in)}, "").toString()' if it.store_id_in else '""'
    find = [f"target_id = {linked};", 'found = "no match";']
    if it.match_by:
        source = next(m.source for m in it.mapping if m.target == it.match_by and m.source)
        bad = " || ".join(['match == ""', *[f"match.contains({_text(c)})" for c in UNSAFE_IN_SEARCH]])  # fmt: skip
        find += [
            'if(target_id == "")', "{",
            f'\tmatch = ifnull({read(source)}, "").toString();',
            f"\tif({bad})", "\t{", '\t\tfound = "match value not usable";', "\t}", "\telse", "\t{",
            *_in(_in([
                f"response = {fill(d.search_call)};",
                f"rows = {fill(d.search_rows)};",
                "matches = List();",
                "// a failed search is not the same as no match: then nothing may be created",
                "if(rows == null)", "{", '\tfound = "search failed";', "}", "else", "{",
                "\tcount = 0;",
                "\tfor each row in rows", "\t{",
                "\t\tcount = count + 1;",
                f'\t\tif(row.get("{fill(d.search_id)}") == null)', "\t\t{", '\t\t\tfound = "search failed";', "\t\t}",
                f'\t\telse if(ifnull(row.get("{it.match_by}"), "").toString().toLowerCase() == match.toLowerCase())',
                "\t\t{", f'\t\t\tmatches.add(row.get("{fill(d.search_id)}").toString());', "\t\t}",
                "\t}",
                "\t// a full page may hide more matches",
                f"\tif(count >= {d.search_limit})", "\t{", '\t\tfound = "search failed";', "\t}",
                "}",
                'if(found == "no match" && matches.size() > 1)', "{", '\tfound = "several matches";', "}",
                'else if(found == "no match" && matches.size() == 1)', "{", "\ttarget_id = matches.get(0);", "}",
                'if(found == "search failed")', "{", "\tinfo response;", "}",
            ])),
            "\t}", "}",
        ]  # fmt: skip
    write = [
        *([f'values.put("{d.update_id_key}", target_id);'] if d.update_id_key else []),
        f"response = {fill(d.update_call)};",
        f"if({fill(d.updated)})", "{", '\tstatus = "updated";', "}",
        "else", "{", '\tinfo "update failed: " + response.toString();', "}",
    ]  # fmt: skip
    act = ['if(target_id != "")', "{", *_in(write), "}"]
    if it.action == "update_or_create":
        act += [
            'else if(found == "no match")', "{",
            f"\tresponse = {fill(d.create_call)};",
            f"\tnew_id = {fill(d.new_id)};",
            "\tif(new_id != null)", "\t{", "\t\ttarget_id = new_id.toString();", '\t\tstatus = "created";', "\t}",
            "\telse", "\t{", '\t\tinfo "create failed: " + response.toString();', "\t}",
            "}",
        ]  # fmt: skip
    act += ["else", "{", "\tstatus = found;", "}"]
    # The mark is saved before sending: the other app may answer before this function has ended.
    mark = store([put(it.last_sent_in, "fingerprint")] if it.last_sent_in else [])
    after = []
    if it.store_id_in:
        after += ['if(status == "updated" || status == "created")', "{", f"\t{put(it.store_id_in, 'target_id')}", "}"]  # fmt: skip
    if it.last_sent_in:
        after += ['if(status != "updated" && status != "created")', "{", f"\t{put(it.last_sent_in, chr(34) * 2)}", "}"]  # fmt: skip
    if it.result_in:
        after.append(put(it.result_in, "status"))
    after = store(after)
    body = ["try", "{", *_in([*find, *mark, *act]), "}", "catch (e)", "{", "\tinfo e;", "}", *after, "info status;"]  # fmt: skip
    if it.last_sent_in:
        body = ["fingerprint = zoho.encryption.md5(values.toString());",
                f'if(fingerprint == ifnull({read(it.last_sent_in)}, ""))', "{", '\tstatus = "nothing changed";', "}",
                "else", "{", *_in(body), "}"]  # fmt: skip
    quiet = ["// what this function writes starts no CRM workflows", "quiet = Map();", 'quiet.put("trigger", List());'] if "crm" in (it.source_app, it.target_app) else []  # fmt: skip
    return [*quiet, *_values(it, read), *body]


def generate(it: IntegrationItem, org) -> dict[str, str]:
    """Function name -> Deluge. For CRM a testable core and a thin wrapper (house convention)."""
    if it.target_app != "crm" and profiles.get(it.target_app).deluge is None:
        raise LookupError(
            f"how Deluge creates records in {profiles.title(it.target_app)} is not known"
        )
    setup = next((s for s in org.apps or [] if s.connection.app == it.target_app), None)
    account = setup.connection.account if setup else "ORGANIZATION_ID"
    updates = it.action != "create"
    if updates and (bad := [m for lv, m in _check_update(it, org) if lv == "error" and "no report" not in m]):  # fmt: skip
        raise LookupError(f"no code for {it.id}: {'; '.join(bad)}")
    call, new_id = _call(it, account)
    store = it.store_id_in if it.source_app in CAN_STORE else None

    def read(name: str) -> str:
        return _read(it.source_app, it.source_where, name)

    lines = ["values = Map();"]
    custom = [m for m in it.mapping if m.target.startswith("cf_")]
    for m in it.mapping:
        value = _text(m.constant) if m.constant is not None else f'ifnull({read(m.source)}, "")'
        if m not in custom:
            lines.append(f'values.put("{m.target}", {value});')
    if custom and it.target_app == "desk":
        lines.append("custom = Map();")
        lines += [f'custom.put("{m.target}", {_text(m.constant) if m.constant is not None else f"ifnull({read(m.source)}, {chr(34)}{chr(34)})"});' for m in custom]  # fmt: skip
        lines.append('values.put("cf", custom);')
    elif custom:
        lines.append("custom = List();")
        for m in custom:
            value = _text(m.constant) if m.constant is not None else f'ifnull({read(m.source)}, "")'
            lines += ["entry = Map();", f'entry.put("api_name", "{m.target}");', f'entry.put("value", {value});', "custom.add(entry);"]  # fmt: skip
        lines.append('values.put("custom_fields", custom);')
    lines += [f"response = {call};", "info response;"]
    if new_id:
        lines.append(f"new_id = {new_id};")
        saved = []
        if store and it.source_app == "crm":
            saved = ["back = Map();", f'back.put("{store}", new_id.toString());',
                     f'info zoho.crm.updateRecord("{it.source_where}", record_id.toLong(), back);']  # fmt: skip
        elif store:
            saved = [f"input.{store} = new_id.toString();"]
        lines += ["if(new_id != null)", "{", *[f"\t{x}" for x in (*saved, 'status = "ok";')], "}"]
    else:
        lines.append('status = "ok";')
    body = ["try", "{", *[f"\t{x}" for x in lines], "}", "catch (e)", "{", "\tinfo e;", "}"]
    if store:
        body = [f'if(ifnull({read(store)}, "") != "")', "{", '\tstatus = "already sent";',
                '\tinfo "already sent, nothing to do";', "}", "else", "{", *[f"\t{x}" for x in body], "}"]  # fmt: skip

    if updates:
        body = _update_body(it, account, read)

    about = f"// {profiles.title(it.source_app)} {it.source_where} -> {profiles.title(it.target_app)} {it.target_where} ({it.id})"
    if it.source_app == "crm":
        core = [
            f"string standalone.{it.function}_core(String record_id)", "{", f"\t{about}",
            "\tresult = Map();", '\tstatus = "error";',
            f'\tsource = zoho.crm.getRecordById("{it.source_where}", record_id.toLong());',
            "\tif(source != null)", "\t{", *[f"\t\t{x}" for x in body], "\t}",
            '\tresult.put("status", status);', "\tinfo result;", "\treturn result.toString();", "}",
        ]  # fmt: skip
        wrapper = [f"void automation.{it.function}(String record_id)", "{",
                   f"\tinfo standalone.{it.function}_core(record_id);", "}"]  # fmt: skip
        return {
            f"{it.function}_core": "\n".join(core) + "\n",
            it.function: "\n".join(wrapper) + "\n",
        }
    top = [about]
    used = sorted(
        {m.source for m in it.mapping if m.source}
        | ({it.store_id_in} - {None} if updates else set())
    )
    if it.source_app not in ("creator", "books", "inventory"):
        top.append(f"// Arguments to add (Edit Params): {', '.join(used)}")
    if it.source_app in ("books", "inventory"):
        top.append(
            f"// The record is expected in the variable `{it.source_where}`. Check this in the editor."
        )
    if it.store_id_in and not store:
        todo = (
            "store the record's id in it"
            if updates
            else "skip when it is filled, and store the new id in it"
        )
        top.append(f"// TODO for {it.store_id_in}: {todo}")
    return {it.function: "\n".join([*top, 'status = "error";', *body, "info status;"]) + "\n"}
