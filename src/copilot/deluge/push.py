"""Push a saved Deluge function to a developer/sandbox org, only with human approval.

Gates, in order (any failure = nothing is sent):
  1. project is linked to an org, and that org is developer or sandbox
  2. the project has an APPROVED plan (unchanged since approval) containing the function
  3. the org was connected with function write scopes (--allow-writes)
  4. local static checks pass against live metadata (no errors)
  5. the human sees the code (or the diff to what is in the org), types the function name, then unlocks write access with the passphrase
The function is saved in Zoho but NOT attached to any workflow.
"""

from __future__ import annotations

import difflib
from collections.abc import Callable

import httpx

from copilot.apps import profiles
from copilot.audit.log import AuditLog
from copilot.deluge import handoff, orgcode
from copilot.deluge.checks import check_function as check_deluge
from copilot.orgs.registry import WRITABLE_ENVS, OrgRegistry
from copilot.orgs.session import open_read_client
from copilot.orgs.write_access import Unlock, open_write_client
from copilot.planner.service import org_metadata
from copilot.planner.store import NotApprovedError, require_approved_plan
from copilot.projects.workspace import Project
from copilot.zoho.write import FUNCTION_WRITE_SCOPES, WriteRefusedError


class PushRefusedError(PermissionError):
    pass


def _has_scope(scopes: list[str], needed: str) -> bool:
    return (
        needed in scopes
        or "ZohoCRM.settings.functions.ALL" in scopes
        or "ZohoCRM.settings.ALL" in scopes
    )


def _what_changes(reader, existing: dict | None, code: str) -> str:
    """The code the human is about to put in the org."""
    if not existing:
        return f"The full code:\n\n{code}"
    current, why = orgcode.read_code(reader, str(existing["id"]))
    if current is None:
        return (f"The function already exists in the org, but its current code could not be read "
                f"({why}), so this shows the full new code, not the difference:\n\n{code}")  # fmt: skip
    diff = "".join(difflib.unified_diff(
        orgcode.normalized(current).splitlines(True), orgcode.normalized(code).splitlines(True),
        "now in the org", "after this push"))  # fmt: skip
    return f"Changes to the code in the org:\n\n{diff or '(none, the code is already the same)'}"


def push_function(
    project: Project,
    name: str,
    confirm: Callable[[str], bool],
    unlock: Unlock,
    http: httpx.Client | None = None,
    audit: AuditLog | None = None,
    expected_code: str | None = None,
) -> dict:
    """`expected_code`: the code the human already reviewed (the loop shows a diff first). The push
    is refused if the saved file no longer holds exactly that."""
    if not project.info.org:
        raise PushRefusedError("project has no linked org (copilot project new ... --org <slug>)")
    org = OrgRegistry().get(project.info.org)
    if org.environment not in WRITABLE_ENVS:
        raise PushRefusedError(
            f"org {org.slug} is {org.environment}; pushes go to {', '.join(WRITABLE_ENVS)} orgs only"
        )

    try:
        approved = require_approved_plan(project)
    except NotApprovedError as exc:
        raise PushRefusedError(str(exc)) from None
    plan, version = approved.plan, approved.plan.version
    fn = handoff.find_function(plan, name)
    if fn.kind == "app_function":
        raise PushRefusedError(
            f"{name} runs in {profiles.title(fn.app)}: "
            + (
                "it is created by `copilot apply`"
                if fn.app == "books"
                else "place it by hand from the handoff pack"
            )
        )

    missing = [s for s in FUNCTION_WRITE_SCOPES if not _has_scope(org.write_scopes, s)]
    if missing:
        raise PushRefusedError(
            f"org {org.slug} has no write access for functions (missing {', '.join(missing)}). Reconnect with: "
            f"copilot connect --name '{org.name}' --slug {org.slug} --env {org.environment} --allow-writes"
        )

    code = handoff.load_function_code(project, name)
    if expected_code is not None and code != expected_code:
        raise PushRefusedError("the saved code changed after you reviewed it; nothing was pushed")
    _, reader = open_read_client(org.slug, http=http)
    catalog = handoff.field_catalog(plan, org_metadata(reader))
    issues = check_deluge(code, fn, catalog)
    errors = [i for i in issues if i.level == "error"]
    if errors:
        raise PushRefusedError(
            "static checks failed: " + "; ".join(f"{i.ref}: {i.message}" for i in errors)
        )

    existing = orgcode.find(reader, name)
    action = "UPDATE" if existing else "CREATE"
    if not confirm(
        f"{action} function '{name}' in {org.name} ({org.environment}, {org.dc}) from plan v{version}.\n"
        f"{_what_changes(reader, existing, code)}\n"
        f"It will NOT be attached to any workflow. Type the function name to confirm: "
    ):
        return {"pushed": False, "reason": "not confirmed"}

    try:
        key = unlock()
        approved.confirm_signed_by(key)
        writer = open_write_client(org, key, http, audit, project.slug, version)
    except (WriteRefusedError, NotApprovedError) as exc:
        raise PushRefusedError(str(exc)) from None

    if existing:
        before = {
            k: existing.get(k) for k in ("id", "api_name", "name", "category", "modified_time")
        }
        result = writer.update_function(
            existing["id"], name, code, f"copilot: plan v{version} {fn.id}", before
        )
    else:
        label = handoff.CATEGORY_LABEL[fn.category]
        result = writer.create_function(name, label, code, fn.purpose)

    outcome = {
        "pushed": result.ok,
        "action": action.lower(),
        "org": org.slug,
        "plan_version": version,
        "code": result.get("code"),
        "message": result.get("message"),
        "details": result.get("details"),
        "attached_to_workflow": False,
        "code_sha": handoff.code_sha(code),
    }
    if not result.ok and result.get("code") == "INVALID_REQUEST" and not existing:
        # Seen on a real free/trial org (2026-11-26): GET /settings/functions works but
        # POST returns INVALID_REQUEST for both inline _code and a .ds file. Fall back to paste.
        outcome["fallback"] = (
            "This org does not accept function creation via the API. Paste the code instead: "
            f"{handoff.handoff_dir(project) / (name + '.dg')} (the header says where)."
        )
    handoff.record_push(project, name, outcome)
    return outcome
