"""Integrations between two Zoho apps: checking the field mapping, and writing the Deluge for it.

A plan item says: when this happens in app A, create a record in app B, with this mapping. Code
checks both sides against the connected apps and generates the first version of the function. The
agent may improve it; it goes through the same checks, approval and build as any other function.

Created records are written once: the new record's id is stored in a field of the source record,
and the function does nothing when that field is filled.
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
    if it.store_id_in is None:
        out.append(("warning", "without store_id_in, running twice creates the record twice"))
    elif it.source_app not in CAN_STORE:
        out.append(("warning", f"generated code can't write store_id_in back in {profiles.title(it.source_app)}: add that part by hand"))  # fmt: skip
    elif isinstance(source, Side) and it.store_id_in not in source.names | source.planned:
        out.append(
            ("error", f"store_id_in: '{it.store_id_in}' does not exist on '{it.source_where}'")
        )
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


def generate(it: IntegrationItem, org) -> dict[str, str]:
    """Function name -> Deluge. For CRM a testable core and a thin wrapper (house convention)."""
    if it.target_app != "crm" and profiles.get(it.target_app).deluge is None:
        raise LookupError(
            f"how Deluge creates records in {profiles.title(it.target_app)} is not known"
        )
    setup = next((s for s in org.apps or [] if s.connection.app == it.target_app), None)
    account = setup.connection.account if setup else "ORGANIZATION_ID"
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
    used = sorted({m.source for m in it.mapping if m.source})
    if it.source_app not in ("creator", "books", "inventory"):
        top.append(f"// Arguments to add (Edit Params): {', '.join(used)}")
    if it.source_app in ("books", "inventory"):
        top.append(
            f"// The record is expected in the variable `{it.source_where}`. Check this in the editor."
        )
    if it.store_id_in and not store:
        top.append(f"// TODO: skip when {it.store_id_in} is filled, and store the new id in it")
    return {it.function: "\n".join([*top, 'status = "error";', *body, "info status;"]) + "\n"}
