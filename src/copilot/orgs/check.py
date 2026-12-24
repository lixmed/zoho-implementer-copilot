"""`copilot check-org`: does this real org answer the way Zoho's docs say?

Parts of this tool rest on response formats that the docs leave open. This reads one example of
each and says what came back. Read-only. The output holds counts, key names and Zoho's own error
codes: no names, values or code from the org, so it can be shared.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from copilot.deluge.orgcode import read_code
from copilot.impact import collect
from copilot.zoho import metadata
from copilot.zoho.client import ZohoReadClient


@dataclass
class Result:
    what: str
    state: str  # ok | different | nothing to check | failed
    detail: str


class _Nothing(Exception):
    pass


def _keys(d: dict) -> str:
    return ", ".join(sorted(map(str, d)))


def _first(rows: list, what: str):
    if not rows:
        raise _Nothing(f"the org has no {what}")
    return rows[0]


def run(c: ZohoReadClient) -> list[Result]:
    out: list[Result] = []
    memo: dict[str, list] = {}

    def check(what: str, fn: Callable[[], tuple[bool, str]]) -> None:
        try:
            ok, detail = fn()
            out.append(Result(what, "ok" if ok else "different", detail))
        except _Nothing as exc:
            out.append(Result(what, "nothing to check", str(exc)))
        except collect.ERRORS as exc:
            out.append(Result(what, "failed", collect.reason(exc)))

    def rows(name: str, load: Callable[[], list]) -> list:
        if name not in memo:
            memo[name] = load()
        return memo[name]

    def rules():
        return rows("rules", lambda: metadata.all_workflow_rules(c))

    def blueprints():
        return rows("blueprints", lambda: c.get_all("/settings/blueprints", "blueprints"))

    def functions():
        return rows("functions", lambda: metadata.all_functions(c))

    def picklist() -> tuple[str, dict]:
        """A picklist field, preferably of Deals."""
        for m in sorted(metadata.list_modules(c), key=lambda m: m["api_name"] != "Deals"):
            if m.get("api_supported"):
                for f in metadata.get_fields(c, m["api_name"]):
                    if f.get("data_type") == "picklist":
                        return m["api_name"], f
        raise _Nothing("the org has no picklist field")

    def counts():
        return True, (f"{len(metadata.list_modules(c))} modules, {len(rules())} workflow rules, "
                      f"{len(blueprints())} blueprints")  # fmt: skip

    def options():
        module, f = picklist()
        v = _first(metadata.get_picklist_values(c, module, str(f["id"])), "picklist options")
        return v.get("type") in ("used", "unused"), f"keys: {_keys(v)}; type={v.get('type')!r}"

    def rule_list():
        module = (_first(rules(), "workflow rules").get("module") or {}).get("api_name")
        params = {"module": module, "include_inner_details": collect.INNER}
        r = _first(c.get_all(collect.RULES_PATH, "workflow_rules", params), "workflow rules")
        cond = (r.get("conditions") or [{}])[0]
        return collect._has_details(r), (
            f"keys: {_keys(r)}; condition keys: {_keys(cond)}; "
            f"instant_actions is a {type(cond.get('instant_actions')).__name__}"
        )

    def one_rule():
        rid = _first(rules(), "workflow rules")["id"]
        r = c.get(f"{collect.RULES_PATH}/{rid}")["workflow_rules"][0]
        kinds = sorted({str(a.get("type")) for a in collect.rule_actions(r)})
        return collect._has_details(
            r
        ), f"keys: {_keys(r)}; action types: {', '.join(kinds) or 'none'}"

    def usage():
        rid = _first(rules(), "workflow rules")["id"]
        today = datetime.now(UTC).date()
        since = today - timedelta(days=collect.USAGE_DAYS)
        params = {"executed_from": since.isoformat(), "executed_till": today.isoformat()}
        body = c.get(f"{collect.RULES_PATH}/{rid}/actions/usage", params)
        row = body["workflow_rules"][0] if "workflow_rules" in body else body
        return "trigger_count" in row, f"wrapped: {'workflow_rules' in body}; keys: {_keys(row)}"

    def updates():
        u = _first(c.get_all(collect.UPDATES_PATH, "field_updates"), "field updates")
        return {"field", "module"} <= u.keys(), f"keys: {_keys(u)}"

    def blueprint(part: str, key: str):
        def probe():
            bp = _first(blueprints(), "blueprints")
            full = c.get(f"/settings/blueprints/{bp['id']}", {"include": part})["blueprints"][0]
            row = (full.get(key) or [{}])[0]
            return isinstance(
                full.get(key), list
            ), f"keys: {_keys(full)}; first of {key}: {_keys(row)}"

        return probe

    def deals_name():
        names = {str((b.get("module") or {}).get("api_name")) for b in blueprints()}
        _first(blueprints(), "blueprints")
        known = {m["api_name"] for m in metadata.list_modules(c)} | {"Potentials"}
        return (
            names <= known,
            f"Deals is called Potentials here: {'Potentials' in names}; {len(names - known)} unknown module names",
        )

    def code():
        rows_ = [
            f for f in functions() if str(f.get("language") or "deluge").casefold() == "deluge"
        ]
        f = _first(rows_, "Deluge functions")
        raw = c.get_bytes(f"/settings/functions/{f['id']}/code")
        text, why = read_code(c, str(f["id"]))
        looks = (
            "ZIP"
            if raw[:2] == b"PK"
            else "JSON"
            if raw.lstrip()[:1] in b"{["
            else "HTML"
            if raw.lstrip()[:1] == b"<"
            else "text"
        )
        return text is not None, f"{len(raw)} bytes, looks like {looks}" + (
            f"; {why}" if why else "; read as Deluge"
        )

    def function_list():
        f = _first(functions(), "functions")
        languages = sorted({str(x.get("language")) for x in functions()})
        return (
            "api_name" in f,
            f"{len(functions())} functions; keys: {_keys(f)}; languages: {', '.join(languages)}",
        )

    check("basic reads", counts)
    check("picklist options say used/unused", options)
    check("rule list includes conditions and actions", rule_list)
    check("one rule by id", one_rule)
    check("workflow usage report", usage)
    check("field update actions", updates)
    check("blueprint states", blueprint("state", "states"))
    check("blueprint transitions", blueprint("transition", "transitions"))
    check("module names in blueprints", deals_name)
    check("function list", function_list)
    check("function source code", code)
    return out
