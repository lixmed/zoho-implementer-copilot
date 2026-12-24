"""Reads the parts of an org that can refer to a field, a picklist value or a workflow rule.

Every area ends up in `sources` as checked, partial or failed. Nothing fails silently: an area that
could not be read completely makes the whole report incomplete.

Shapes come from Zoho's v8 docs. Where the docs are unclear, the code says so and checks what it
got: an unknown format counts as "not read", never as "no reference".
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

import httpx

from copilot.deluge.orgcode import read_code
from copilot.impact.resolve import ModuleNames
from copilot.impact.schema import FunctionSource, SourceStatus, Usage
from copilot.privacy.masking import pick
from copilot.zoho import metadata
from copilot.zoho.client import RateLimitedError, ZohoAPIError, ZohoReadClient

RULES_PATH = "/settings/automation/workflow_rules"
UPDATES_PATH = "/settings/automation/field_updates"
# The docs: "You must pass the complete list of keys", and then `module` is mandatory.
INNER = (
    "conditions,conditions.instant_actions,conditions.criteria_details,conditions.scheduled_actions"
)
USAGE_DAYS = 89  # Zoho allows at most 90 days back from today
MAX_USAGE_RULES = 50
ERRORS = (ZohoAPIError, httpx.HTTPError, OSError, ValueError, LookupError, TypeError)


@dataclass
class OrgWide:
    """What does not depend on the change. Can be reused for a few minutes."""

    taken_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    workflows: list[dict] = field(default_factory=list)
    field_updates: list[dict] = field(default_factory=list)
    blueprints: list[dict] = field(default_factory=list)
    functions: list[FunctionSource] = field(default_factory=list)
    sources: list[SourceStatus] = field(default_factory=list)


class _Once:
    """After "too many requests", stop asking: more calls would only fail too."""

    def __init__(self, reader: ZohoReadClient):
        self._reader, self._limited = reader, None

    def __getattr__(self, name):
        call = getattr(self._reader, name)

        def guarded(*args, **kwargs):
            if self._limited:
                raise self._limited
            try:
                return call(*args, **kwargs)
            except RateLimitedError as exc:
                self._limited = exc
                raise

        return guarded


def reason(exc: Exception) -> str:
    code = getattr(exc, "code", None)
    if code == "OAUTH_SCOPE_MISMATCH":
        return "this connection has no permission for it. Connect the org again to add it"
    return f"Zoho answered {code}" if code else type(exc).__name__


def _status(area: str, count: int, problems: Iterable[str], failed: bool = False) -> SourceStatus:
    problems = list(dict.fromkeys(problems))
    state = "failed" if failed else "partial" if problems else "checked"
    return SourceStatus(area=area, status=state, count=count, detail="; ".join(problems) or None)


def collect_org(reader: ZohoReadClient, modules: list[dict]) -> OrgWide:
    out, r, names = OrgWide(), _Once(reader), ModuleNames(modules)
    steps = (
        ("workflow rules", "workflows", _workflows),
        ("field update actions", "field_updates", _field_updates),
        ("blueprints", "blueprints", _blueprints),
        ("Deluge functions", "functions", _functions),
    )
    for area, attr, load in steps:
        try:
            rows, problems = load(r, names)
        except ZohoAPIError as exc:
            if exc.code == "FEATURE_NOT_SUPPORTED":  # this edition has none of them
                out.sources.append(
                    SourceStatus(
                        area=area, status="checked", detail="not part of this Zoho edition"
                    )
                )
            else:
                out.sources.append(_status(area, 0, [reason(exc)], failed=True))
            continue
        except ERRORS as exc:
            out.sources.append(_status(area, 0, [reason(exc)], failed=True))
            continue
        setattr(out, attr, rows)
        out.sources.append(_status(area, len(rows), problems))
    _add_missing_updates(r, out)
    return out


def layouts(reader, module: str) -> tuple[list[dict], SourceStatus]:
    area = f"layouts of {module}"
    try:
        rows = reader.get("/settings/layouts", {"module": module}).get("layouts", [])
    except ERRORS as exc:
        return [], SourceStatus(area=area, status="failed", detail=reason(exc))
    keep = []
    for lay in rows:
        sections = [{
            **{k: s.get(k) for k in ("id", "name", "display_label")},
            "fields": [{k: f[k] for k in ("id", "api_name", "required", "pick_list_values") if k in f}
                       for f in s.get("fields") or []],
        } for s in lay.get("sections") or []]  # fmt: skip
        keep.append({"id": lay.get("id"), "name": lay.get("name"), "sections": sections})
    return keep, SourceStatus(area=area, status="checked", count=len(keep))


# ---------------------------------------------------------------- workflow rules


def _workflows(r, names) -> tuple[list[dict], list[str]]:
    by_module: dict[str, list[dict]] = defaultdict(list)
    for rule in metadata.all_workflow_rules(r):
        by_module[(rule.get("module") or {}).get("api_name") or ""].append(rule)
    rules, problems = [], []
    for module in sorted(by_module):
        try:
            params = {"module": module, "include_inner_details": INNER}
            detailed = {str(x["id"]): x for x in r.get_all(RULES_PATH, "workflow_rules", params)}
        except ERRORS:
            detailed = {}  # the rules are read one by one instead
        for rule in by_module[module]:
            full = detailed.get(str(rule["id"]))
            if full is None or not _has_details(full):
                try:
                    full = r.get(f"{RULES_PATH}/{rule['id']}")["workflow_rules"][0]
                    if not _has_details(full):
                        raise ValueError("no conditions in the answer")
                except ERRORS as exc:
                    problems.append(
                        f"the rule '{rule.get('name')}' could not be read ({reason(exc)})"
                    )
                    continue
            rules.append(
                pick(full, ("id", "name", "module", "status", "execute_when", "conditions"))
            )
    return rules, problems


def _has_details(rule: dict) -> bool:
    """The docs call the list's version a "summary view" without showing it. Trust it only if every
    condition has both its criteria and its actions."""
    conditions = rule.get("conditions")
    return isinstance(conditions, list) and all(
        isinstance(c, dict) and "criteria_details" in c and "instant_actions" in c
        for c in conditions
    )


def rule_actions(rule: dict) -> list[dict]:
    """Instant and scheduled actions. `instant_actions` is an object in one doc page and a list in
    another, so both are accepted."""
    out = []
    for c in rule.get("conditions") or []:
        for group in (c.get("instant_actions"), c.get("scheduled_actions")):
            for block in group if isinstance(group, list) else [group]:
                if isinstance(block, dict):
                    nested = block.get("actions")
                    out += (
                        nested if isinstance(nested, list) else [block] if "type" in block else []
                    )
    return [a for a in out if isinstance(a, dict)]


# ---------------------------------------------------------------- field updates


_UPDATE_KEYS = ("id", "name", "module", "field", "value", "associated", "feature_type")


def _field_updates(r, names) -> tuple[list[dict], list[str]]:
    return [pick(u, _UPDATE_KEYS) for u in r.get_all(UPDATES_PATH, "field_updates")], []


def _add_missing_updates(r, out: OrgWide) -> None:
    """Rules and blueprints may run field updates that the list left out. Read those by id."""
    known = {str(u["id"]) for u in out.field_updates}
    actions = [a for w in out.workflows for a in rule_actions(w)]
    actions += [a for b in out.blueprints for a in blueprint_actions(b)]
    wanted = {str(action_id(a)) for a in actions if a.get("type") == "field_updates"}
    source = next(s for s in out.sources if s.area == "field update actions")
    missing = sorted(wanted - known - {"None"})
    for uid in missing:
        try:
            row = r.get(f"{UPDATES_PATH}/{uid}")["field_updates"][0]
            out.field_updates.append(pick(row, _UPDATE_KEYS))
            source.count += 1
        except ERRORS as exc:
            if source.status == "checked":
                source.status = "partial"
                source.detail = f"action {uid} could not be read ({reason(exc)})"


def action_id(action: dict):
    """Blueprints put the action's own id in `details`; there `id` is the link to the transition."""
    details = action.get("details")
    if isinstance(details, dict) and details.get("id"):
        return details["id"]
    return action.get("id")


# ---------------------------------------------------------------- blueprints


_BLUEPRINT_KEYS = ("id", "name", "module", "field", "status", "criteria", "connections", "states",
                   "transitions")  # fmt: skip


def _blueprints(r, names) -> tuple[list[dict], list[str]]:
    """The list has no states or transitions. One blueprint returns them with `include`, for which
    the docs give two possible values and no sample, so each is asked for separately."""
    rows, problems = [], []
    for summary in r.get_all("/settings/blueprints", "blueprints"):
        full = dict(summary)
        try:
            for part in ("state", "transition"):
                body = r.get(f"/settings/blueprints/{summary['id']}", {"include": part})
                full |= {k: v for k, v in body["blueprints"][0].items() if v is not None}
        except ERRORS as exc:
            problems.append(
                f"the blueprint '{summary.get('name')}' could not be read ({reason(exc)})"
            )
            continue
        missing = [k for k in ("states", "transitions") if not isinstance(full.get(k), list)]
        if missing:
            problems.append(f"Zoho sent no {' or '.join(missing)} for the blueprint '{summary.get('name')}'")  # fmt: skip
        rows.append(pick(full, _BLUEPRINT_KEYS))
    return rows, problems


def blueprint_actions(bp: dict) -> list[dict]:
    out = [a for t in bp.get("transitions") or [] for a in t.get("actions") or []]
    for s in bp.get("states") or []:
        for trigger in (s.get("state_escalation") or {}).get("trigger_details") or []:
            out += trigger.get("actions") or []
    return [a for a in out if isinstance(a, dict)]


# ---------------------------------------------------------------- functions


def _functions(r, names) -> tuple[list[FunctionSource], list[str]]:
    rows, problems = [], []
    for f in metadata.all_functions(r, use_cache=True):
        name = f.get("api_name") or f.get("display_name") or str(f["id"])
        code, why = None, ""
        language = str(f.get("language") or "deluge")
        if language.casefold() != "deluge":
            why = f"it is written in {language}"
        else:
            try:
                code, why = read_code(r, str(f["id"]))
            except ERRORS as exc:
                why = reason(exc)
        if code is None:
            problems.append(f"the code of '{name}' was not checked ({why})")
        rows.append(
            FunctionSource(id=str(f["id"]), api_name=name, category=f.get("category"), code=code)
        )
    return rows, problems


functions = _functions


# ---------------------------------------------------------------- recent usage


def usage(reader: ZohoReadClient, rule_ids: list[str], today: date | None = None):
    """(rule id -> Usage, status). How often the affected rules ran in the last weeks."""
    r = _Once(reader)
    today = today or datetime.now(UTC).date()
    since = today - timedelta(days=USAGE_DAYS)
    params = {"executed_from": since.isoformat(), "executed_till": today.isoformat()}
    out, problems = {}, []
    if len(rule_ids) > MAX_USAGE_RULES:
        problems.append(f"read for the first {MAX_USAGE_RULES} of {len(rule_ids)} rules only")
    for rid in rule_ids[:MAX_USAGE_RULES]:
        try:
            body = r.get(f"{RULES_PATH}/{rid}/actions/usage", params)
            # The docs describe the object on its own, the sample wraps it in `workflow_rules`.
            row = body["workflow_rules"][0] if "workflow_rules" in body else body
            if "trigger_count" not in row:
                raise ValueError("unknown format")
        except ERRORS as exc:
            problems.append(f"rule {rid}: {reason(exc)}")
            continue
        count = row["trigger_count"]
        ran = sum(int(a.get("success_count") or 0) + int(a.get("failure_count") or 0)
                  for a in rule_actions(row))  # fmt: skip
        out[rid] = Usage(since=since.isoformat(), till=today.isoformat(), actions_run=ran,
                         trigger_count=int(count) if str(count).isdigit() else None,
                         reset_time=row.get("reset_time"))  # fmt: skip
    return out, _status("recent usage of affected rules", len(out), problems,
                        failed=bool(rule_ids) and not out)  # fmt: skip
