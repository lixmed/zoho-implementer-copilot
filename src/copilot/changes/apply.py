"""Apply a change set (human-confirmed) and roll it back (soft by default).

Gates before anything is sent (same spirit as `deluge push`):
  developer/sandbox/test org only · approved plan unchanged since approval · no build errors ·
  org has write access · the human types the project slug AND unlocks with the passphrase.
On the first failure: stop, save state, offer rollback of what was applied.
Rollback is SOFT by default (hide/deactivate, never delete). --hard deletes created fields
and workflows after a separate typed confirmation, because deleting a field deletes its data.
A rollback does what changeset.json says, so that file is signed while the key is unlocked, after
every operation. An edited file is refused. Nothing happens before the human saw the list.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from copilot.audit.log import AuditLog
from copilot.auth import keys
from copilot.auth.keys import UnlockedKey
from copilot.changes.build import (
    APP_KINDS,
    ChangeSet,
    Operation,
    build_changeset,
    needs_crm,
    render_preview,
)
from copilot.changes.live import LiveOrg
from copilot.orgs.registry import NO_CRM, WRITABLE_ENVS, OrgRegistry, shown
from copilot.orgs.session import open_read_client
from copilot.orgs.write_access import Unlock, open_write_client
from copilot.planner.store import ApprovedPlan, NotApprovedError, require_approved_plan
from copilot.projects.workspace import Project
from copilot.zoho.client import ZohoAPIError
from copilot.zoho.write import ZohoWriteClient, ZohoWriteResult


class ApplyRefusedError(PermissionError):
    pass


# ---------------------------------------------------------------- storage


def changesets_dir(project: Project) -> Path:
    p = project.path / "changesets"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _signed_bytes(data: dict) -> bytes:
    content = {k: v for k, v in data.items() if k != "signature"}
    return json.dumps({"purpose": "zoho-implementer-copilot/change-set/v1", "content": content},
                      sort_keys=True).encode("utf-8")  # fmt: skip


def save(project: Project, cs: ChangeSet, key: UnlockedKey | None = None, **extra: Any) -> Path:
    cs.changed_at = datetime.now(UTC)
    if key:
        cs.signature = key.sign(_signed_bytes(cs.model_dump(mode="json")))
    folder = changesets_dir(project) / cs.id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "changeset.json").write_text(cs.model_dump_json(indent=2), encoding="utf-8")
    (folder / "changes.md").write_text(render_preview(cs), encoding="utf-8")
    for name, data in extra.items():
        (folder / f"{name}.json").write_text(
            json.dumps(data, indent=2, default=str), encoding="utf-8"
        )
    return folder


def _load_for_rollback(project: Project, cs_id: str | None) -> tuple[ChangeSet, bytes | None]:
    """The change set and the public key it was signed with. Refuses a file that was edited."""
    cs = load(project, cs_id)
    if not any(o.status == "applied" for o in cs.operations) and not cs.signature:
        return cs, None  # never applied, so there is nothing to undo
    raw = json.loads((changesets_dir(project) / cs.id / "changeset.json").read_text("utf-8"))
    public = keys.public_key()
    if not cs.signature:
        raise ApplyRefusedError(
            f"change set {cs.id} has no signature (it was applied by an older version), so it "
            "cannot be trusted to say what to undo. Undo it by hand, using its changes.md"
        )
    if public is None or not keys.verify(public, _signed_bytes(raw), cs.signature):
        raise ApplyRefusedError(
            f"changeset.json of {cs.id} changed since it was written, so it cannot be trusted to "
            "say what to undo. Nothing was changed"
        )
    if cs.project != project.slug:
        raise ApplyRefusedError(f"change set {cs.id} belongs to project {cs.project!r}")
    return cs, public


def load(project: Project, cs_id: str | None = None) -> ChangeSet:
    folders = sorted(
        p for p in changesets_dir(project).iterdir() if (p / "changeset.json").exists()
    )
    if not folders:
        raise LookupError("no change sets in this project yet")
    folder = changesets_dir(project) / cs_id if cs_id else folders[-1]
    if not (folder / "changeset.json").exists():
        raise LookupError(f"change set {cs_id} not found (have: {[f.name for f in folders]})")
    return ChangeSet.model_validate_json((folder / "changeset.json").read_text(encoding="utf-8"))


def list_changesets(project: Project) -> list[ChangeSet]:
    return [
        ChangeSet.model_validate_json((p / "changeset.json").read_text("utf-8"))
        for p in sorted(changesets_dir(project).iterdir())
        if (p / "changeset.json").exists()
    ]


# ---------------------------------------------------------------- helpers


def _org_and_reader(project: Project, http: httpx.Client | None):
    """(None, None) for a project that uses other apps but not CRM."""
    if not project.info.org:
        if project.info.apps:
            return None, None
        raise ApplyRefusedError("project has no linked org (copilot project new ... --org <slug>)")
    org = OrgRegistry().get(project.info.org)
    if org.environment not in WRITABLE_ENVS:
        raise ApplyRefusedError(
            f"org {org.slug} is {org.environment}; the Builder writes to {', '.join(WRITABLE_ENVS)} only"
        )
    _, reader = open_read_client(org.slug, http=http)
    return org, reader


def _approved(project: Project) -> ApprovedPlan:
    try:
        return require_approved_plan(project)
    except NotApprovedError as exc:
        raise ApplyRefusedError(str(exc)) from None


def _app_args(project: Project, plan, http) -> dict:
    """The setup of the project's Books, only if the plan builds something there."""
    if not any(i.kind in ("app_field", "app_function") and i.app == "books" for i in plan.items):
        return {}
    from copilot.apps import service as linked
    from copilot.deluge import handoff

    def code_of(name: str) -> str | None:
        try:
            return handoff.load_function_code(project, name)
        except LookupError:
            return None

    return {"apps": linked.load(project, http).setups, "code_of": code_of}


def _changeset(project: Project, plan, org, live: LiveOrg | None, http) -> ChangeSet:
    if org is None and (crm := needs_crm(plan)):
        raise ApplyRefusedError(f"{', '.join(crm)}: built in CRM, but the project has no linked org "
                                f"(copilot project link {project.slug} --org <org>)")  # fmt: skip
    # without CRM only Books is written to, and only if it is a test organization (_books_gate)
    where = (org.slug, org.environment) if org else (NO_CRM, "test")
    return build_changeset(plan, live, project.slug, *where, **_app_args(project, plan, http))


def _books_gate(cs: ChangeSet) -> dict:
    """Every Books organization this change set writes to must be a test org with write access."""
    from copilot.apps.connection import WRITE_SCOPES, AppRegistry
    from copilot.auth import secrets as sec

    out = {}
    for slug in sorted(cs.apps_needed()):
        c = AppRegistry().get(slug)
        accounts = {o.request.get("account") for o in cs.operations
                    if o.kind in APP_KINDS and o.request["app"] == slug}  # fmt: skip
        if accounts - {None, c.account}:  # None: written by an older version
            raise ApplyRefusedError(
                f"'{slug}' is not the same Books organization it was when {cs.id} was made. "
                "Nothing was changed"
            )
        if c.environment != "test":
            raise ApplyRefusedError(
                f"'{slug}' is not marked as a test organization, so it is never written to"
            )
        if set(WRITE_SCOPES["books"]) - set(c.write_scopes) or not sec.load_sealed_app_write_token(
            slug
        ):
            raise ApplyRefusedError(f"'{slug}' has no write access. Connect it with: copilot connect-app books "
                                    f"--name '{c.name}' --slug {slug} --test --allow-writes")  # fmt: skip
        out[slug] = c
    return out


def _books_writers(conns: dict, key, http, audit, project: Project, version: int) -> dict:
    from copilot.apps.write import open_books_writer

    return {
        s: open_books_writer(c, key, http, audit, project.slug, version) for s, c in conns.items()
    }


def preview(project: Project, http: httpx.Client | None = None) -> ChangeSet:
    """Read-only: what would change if the latest approved plan were applied now."""
    org, reader = _org_and_reader(project, http)
    return _changeset(project, _approved(project).plan, org, org and LiveOrg(reader), http)


def _resolve(value: Any, created: dict[str, str]) -> Any:
    if isinstance(value, str) and value.startswith("$op:"):
        op_id = value[4:]
        if op_id not in created:
            raise RuntimeError(f"operation {op_id} has no created id yet")
        return created[op_id]
    if isinstance(value, dict):
        return {k: _resolve(v, created) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, created) for v in value]
    return value


def _options_layout(layout_id: str, section_id: str, field_id: str, keep: list[dict]) -> dict:
    """The layout change that leaves exactly `keep` in use: Zoho marks the others unused."""
    options = [{"display_value": v["display_value"], "id": v["id"]} for v in keep]
    return {"id": layout_id, "sections": [
        {"id": section_id, "fields": [{"id": field_id, "pick_list_values": options}]}]}  # fmt: skip


def _retire(w: ZohoWriteClient, live: LiveOrg, req: dict) -> ZohoWriteResult:
    """Keep what is in use on this layout right now, minus the options to retire."""
    keep = []
    for v in live.picklist_values(req["module"], req["field_id"]):
        on = v.get(
            "layout_associations"
        )  # if Zoho sends it, an option can be on other layouts only
        if v.get("type") == "unused" or (
            on is not None and req["layout_id"] not in {str(x.get("id")) for x in on}
        ):
            continue
        if not {v.get("display_value"), v.get("actual_value")} & set(req["retire"]):
            keep.append(v)
    if not keep:
        return ZohoWriteResult(status="error", code="NO_OPTIONS_LEFT",
                               message="this would leave the field without any option")  # fmt: skip
    layout = _options_layout(req["layout_id"], req["section_id"], req["field_id"], keep)
    return w.patch_layout(req["module"], req["layout_id"], layout)


def _dispatch(w: ZohoWriteClient, live: LiveOrg, op: Operation, req: dict, books: dict | None = None) -> ZohoWriteResult:  # fmt: skip
    k = op.kind
    if k in ("books_field", "books_function"):
        from copilot.apps.write import created_id

        writer = (books or {})[req["app"]]
        res = (
            writer.create_field(req["body"])
            if k == "books_field"
            else writer.create_function(req["body"])
        )
        if res.ok:
            new_id, api_name = created_id(res, "field" if k == "books_field" else "function")
            if not new_id:
                return ZohoWriteResult(status="error", code="NO_ID", message="created, but Zoho's answer has no id: check it in Books")  # fmt: skip
            op.undo |= {"api_name": api_name, "entity": req["entity"], "app": req["app"]}
            return ZohoWriteResult(status="success", details={"id": new_id})
        return res
    if k == "picklist_retire":
        return _retire(w, live, req)
    if k == "create_module":
        return w.create_module(req["module"])
    if k == "create_field":
        return w.create_fields(req["module"], req["fields"])
    if k in ("picklist_add", "picklist_rename"):
        return w.update_field(req["module"], req["field_id"], req["changes"])
    if k == "place_field":
        return w.patch_layout(req["module"], req["layout_id"], req["layout"])
    if k == "create_field_update":
        return w.create_field_update(req["spec"])
    if k == "create_task":
        return w.create_task(req["spec"])
    if k == "create_workflow":
        return w.create_workflow(req["rule"])
    raise ValueError(k)


def _created_id(res: ZohoWriteResult) -> str | None:
    details = res.get("details")
    return str(details["id"]) if isinstance(details, dict) and details.get("id") else None


def summarize_diff(before: dict, after: dict) -> dict:
    out: dict = {
        "fields_added": {},
        "fields_removed": {},
        "workflows_added": [],
        "workflows_removed": [],
    }
    for mod in set(before.get("fields", {})) | set(after.get("fields", {})):
        b, a = set(before.get("fields", {}).get(mod, {})), set(after.get("fields", {}).get(mod, {}))
        if a - b:
            out["fields_added"][mod] = sorted(a - b)
        if b - a:
            out["fields_removed"][mod] = sorted(b - a)
    bw = {w.get("name") for w in before.get("workflow_rules", [])}
    aw = {w.get("name") for w in after.get("workflow_rules", [])}
    out["workflows_added"], out["workflows_removed"] = sorted(aw - bw), sorted(bw - aw)
    return out


# ---------------------------------------------------------------- apply


def apply(
    project: Project,
    confirm: Callable[[str], bool],
    offer_rollback: Callable[[ChangeSet], bool],
    unlock: Unlock,
    http: httpx.Client | None = None,
    audit: AuditLog | None = None,
) -> ChangeSet:
    org, reader = _org_and_reader(project, http)
    approved = _approved(project)
    live = LiveOrg(reader) if org else None
    cs = _changeset(project, approved.plan, org, live, http)
    if cs.errors:
        raise ApplyRefusedError("change set has problems: " + "; ".join(cs.errors))
    if not cs.operations:
        return cs
    missing = sorted(
        s
        for s in (cs.scopes_needed() if org else ())
        if s not in org.write_scopes and not _covered(s, org.write_scopes)
    )
    if missing:
        raise ApplyRefusedError(
            f"org {org.slug} lacks write scopes {missing}. Reconnect with --allow-writes "
            f"(copilot connect --name '{org.name}' --slug {org.slug} --env {org.environment} --allow-writes)"
        )
    books_conns = _books_gate(cs)
    cs.zoho_org_id = org.zoho_org_id if org else None
    touched = sorted({o.module for o in cs.operations})
    before = live.snapshot(touched) if live else {}
    save(project, cs, before=before)
    if not confirm(render_preview(cs) + f"\nType the project slug ({project.slug}) to apply: "):
        return cs

    key = unlock()
    try:
        approved.confirm_signed_by(key)
    except NotApprovedError as exc:
        raise ApplyRefusedError(str(exc)) from None
    writer = open_write_client(org, key, http, audit, project.slug, approved.plan.version) if org else None  # fmt: skip
    books = _books_writers(books_conns, key, http, audit, project, approved.plan.version)
    created: dict[str, str] = {}
    failed = False
    for op in cs.operations:
        if failed:
            op.status = "not_run"
            continue
        try:
            res = _dispatch(writer, live, op, _resolve(op.request, created), books)
        except Exception as exc:  # noqa: BLE001 (network errors etc. must stop the run cleanly)
            res = ZohoWriteResult(status="error", code=type(exc).__name__, message=str(exc))
        if res.ok:
            op.status = "applied"
            op.created_id = _created_id(res)
            if op.created_id:
                created[op.op_id] = op.created_id
        else:
            op.status, failed = "failed", True
            op.error = f"{res.get('code')}: {res.get('message')}"
        cs.status = "partial"
        save(project, cs, key)  # after every step: a crash must not lose what was applied
    cs.status = "partial" if failed else "applied"
    save(project, cs, key)
    try:
        if live:
            reader.clear_cache()
            live.refresh(touched)
            after = live.snapshot(touched)
            save(project, cs, key, after=after, diff=summarize_diff(before, after))
    except ZohoAPIError as exc:  # the writes are done and recorded; only the comparison is missing
        save(project, cs, key, diff={"error": f"could not read the org afterwards: {exc}"})
    if failed and any(o.status == "applied" for o in cs.operations) and offer_rollback(cs):
        # already shown and confirmed by offer_rollback
        return rollback(project, lambda _text: True, lambda: key, cs.id, http=http, audit=audit)
    return cs


def _covered(scope: str, granted: list[str]) -> bool:
    family = scope.rsplit(".", 1)[0]
    return f"{family}.ALL" in granted or "ZohoCRM.settings.ALL" in granted


# ---------------------------------------------------------------- rollback


def describe_rollback(cs: ChangeSet, hard: bool) -> str:
    """What a rollback will do, step by step, in the order it will happen."""
    out = [
        f"{'HARD' if hard else 'Soft'} rollback of {cs.id} in {shown(cs.org)} ({cs.environment}):"
    ]
    for op in reversed([o for o in cs.operations if o.status == "applied"]):
        k, req = op.kind, op.request
        if k == "create_field":
            name = f"{op.module}.{req['api_name']}"
            what = (f"DELETE field {name} and ALL its data" if hard
                    else f"hide field {name} from all layouts (the field and its data is kept)")  # fmt: skip
        elif k == "create_workflow":
            name = req["rule"]["name"]
            what = (
                f"DELETE workflow rule '{name}'" if hard else f"switch off workflow rule '{name}'"
            )
        elif k in ("create_field_update", "create_task"):
            name = req["spec"]["name"]
            what = f"DELETE workflow action '{name}'" if hard else f"leave unused action '{name}'"
        elif k == "create_module":
            what = f"module {op.module}: Zoho has no API to delete it, do it by hand"
        elif k == "books_field":
            name = f"Books {req['entity']}.{req['body']['label']}"
            what = (
                f"DELETE field {name} and ALL its data"
                if hard
                else f"switch off field {name} (data kept)"
            )
        elif k == "books_function":
            name = req["body"]["function_name"]
            what = (
                f"DELETE Books function '{name}'"
                if hard
                else f"leave Books function '{name}' (it is not attached to anything)"
            )
        else:
            what = f"undo: {op.summary}"
        out.append(f"  - {what}")
    if hard:
        out.append("This cannot be undone.")
    return "\n".join(out)


def rollback(
    project: Project,
    confirm: Callable[[str], bool],
    unlock: Unlock,
    cs_id: str | None = None,
    hard: bool = False,
    http: httpx.Client | None = None,
    audit: AuditLog | None = None,
) -> ChangeSet:
    """`confirm` is given the full list of what will happen. If it says no, nothing is changed:
    a declined hard rollback does not turn into a soft one."""
    cs, public_key = _load_for_rollback(project, cs_id)
    applied = [o for o in cs.operations if o.status == "applied"]
    if not applied:
        return cs
    if cs.org not in (NO_CRM, project.info.org):
        raise ApplyRefusedError(
            f"change set {cs.id} was applied to org {cs.org!r}, but the project is now linked to "
            f"{project.info.org!r}. Nothing was changed"
        )
    org, reader = _org_and_reader(project, http) if cs.org != NO_CRM else (None, None)
    if org and (org.zoho_org_id, org.environment) != (cs.zoho_org_id, cs.environment):
        raise ApplyRefusedError(
            f"'{org.slug}' is not the same Zoho org it was when {cs.id} was applied. "
            "Nothing was changed"
        )
    books_conns = _books_gate(cs)
    if not confirm(describe_rollback(cs, hard)):
        raise ApplyRefusedError("rollback cancelled. Nothing was changed")
    key = unlock()
    if key.public_key != public_key:
        raise ApplyRefusedError("the change set was not signed with your key. Nothing was changed")
    live = LiveOrg(reader) if org else None
    w = open_write_client(org, key, http, audit, project.slug, cs.plan_version) if org else None
    books = _books_writers(books_conns, key, http, audit, project, cs.plan_version)
    for op in reversed(applied):
        try:
            res = _undo(w, live, op, hard, books)
        except Exception as exc:  # noqa: BLE001
            res = ZohoWriteResult(status="error", code=type(exc).__name__, message=str(exc))
        if res is None:
            op.status = "manual"
            op.error = "no API to undo this; see the handoff checklist"
        elif res.ok:
            op.status = "rolled_back"
        else:
            op.status = "rollback_failed"
            op.error = f"{res.get('code')}: {res.get('message')}"
        cs.status = "rolled_back_partial"
        save(project, cs, key)
    if all(o.status == "rolled_back" for o in applied):
        cs.status = "rolled_back"
    save(project, cs, key)
    return cs


_OK = ZohoWriteResult(status="success")


def _keep_list_patch(
    w, live: LiveOrg, module: str, field_id: str, keep: list[dict]
) -> ZohoWriteResult:
    res = _OK
    for lay in live.layouts_containing(module, field_id, fresh=True):
        sec, _ = live.find_field_in_layout(lay, field_id)
        layout = _options_layout(str(lay["id"]), str(sec["id"]), field_id, keep)
        res = w.patch_layout(module, str(lay["id"]), layout, before={"keep": keep})
        if not res.ok:
            return res
    return res


def _undo(w: ZohoWriteClient, live: LiveOrg, op: Operation, hard: bool, books: dict | None = None) -> ZohoWriteResult | None:  # fmt: skip
    k, mod = op.kind, op.module
    if k == "books_field":
        writer = (books or {})[op.request["app"]]
        if hard:
            return writer.delete_field(op.created_id, op.request["entity"])
        if not op.undo.get("api_name"):
            return None  # Zoho did not say its api name: switch it off by hand
        return writer.set_field_active(op.undo["api_name"], op.request["entity"], False)
    if k == "books_function":
        return (books or {})[op.request["app"]].delete_function(op.created_id) if hard else _OK
    if k == "create_module":
        return None  # Zoho has no module delete API
    if k == "create_field":
        if hard:
            return w.delete_field(mod, op.created_id)
        res = _OK
        for lay in live.layouts_containing(mod, op.created_id, fresh=True):
            sec, _ = live.find_field_in_layout(lay, op.created_id)
            layout = {
                "id": str(lay["id"]),
                "sections": [
                    {
                        "id": str(sec["id"]),
                        "fields": [{"id": op.created_id, "_delete": {"permanent": False}}],
                    }
                ],
            }
            res = w.patch_layout(mod, str(lay["id"]), layout)
            if not res.ok:
                return res
        return res
    if k in ("picklist_add", "picklist_retire"):
        keep = [v for v in op.undo["before_values"] if not v.get("unused")]
        return _keep_list_patch(w, live, mod, op.undo["field_id"], keep)
    if k == "picklist_rename":
        back = [{"display_value": v["display_value"], "actual_value": v["actual_value"], "id": v["id"]}
                for v in op.undo["before_values"]
                if v["id"] in {r["id"] for r in op.request["changes"]["pick_list_values"]}]  # fmt: skip
        return w.update_field(mod, op.undo["field_id"], {"pick_list_values": back})
    if k == "place_field":
        fid = op.request["layout"]["sections"][0]["fields"][0]["id"]
        lid = op.undo["layout_id"]
        if op.undo.get("was_in_layout"):
            field = {"id": fid, "required": op.undo["required"]}
            layout = {"id": lid, "sections": [{"id": op.undo["section_id"], "fields": [field]}]}
        else:
            if fid.startswith("$op:"):
                return _OK  # the field itself is undone by its create_field operation
            layout = {
                "id": lid,
                "sections": [
                    {
                        "id": op.request["layout"]["sections"][0]["id"],
                        "fields": [{"id": fid, "_delete": {"permanent": False}}],
                    }
                ],
            }
        return w.patch_layout(mod, lid, layout)
    if k == "create_field_update":
        return w.delete_field_update(op.created_id) if hard else _OK  # unused once its rule is off
    if k == "create_task":
        return w.delete_task(op.created_id) if hard else _OK
    if k == "create_workflow":
        return (
            w.delete_workflow(op.created_id)
            if hard
            else w.set_workflow_active(op.created_id, False)
        )
    raise ValueError(k)
