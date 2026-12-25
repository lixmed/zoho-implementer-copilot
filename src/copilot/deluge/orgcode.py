"""The function as it is in the ORG right now: finding it, reading its code, and what it can do.

A push replaces that code and a test runs it, so both have to look at it, not at our saved file.
"""

from __future__ import annotations

import re

from copilot.deluge.checks import VERSION, _line_of, _strip_comments_and_strings
from copilot.zoho.client import ZohoAPIError, ZohoReadClient
from copilot.zoho.metadata import all_functions


def find(reader: ZohoReadClient, name: str) -> dict | None:
    return next(
        (f for f in all_functions(reader, use_cache=False) if f.get("api_name") == name), None
    )


def read_code(reader: ZohoReadClient, function_id: str) -> tuple[str | None, str]:
    """(code, "") or (None, why it could not be read).

    GET /settings/functions/{id}/code. Zoho's docs say Deluge comes back as a .ds file and other
    runtimes as a ZIP, but show the response only as a picture, so the exact body is UNVERIFIED.
    Anything that does not look like Deluge source is reported as unreadable, not guessed at.
    """
    try:
        raw = reader.get_bytes(f"/settings/functions/{function_id}/code")
    except ZohoAPIError as exc:
        return None, str(exc)
    if raw.startswith(b"PK"):
        return None, "it is a ZIP package, not Deluge"
    try:
        code = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, "unknown file format"
    if not re.search(r"\w+\s*\([^)]*\)\s*\{", code) or code.lstrip()[:1] in "<{[":
        return None, "the answer does not look like Deluge code"
    return code, ""


def normalized(code: str) -> str:
    """For comparing: Zoho may change line endings and trailing spaces when it saves."""
    return "\n".join(line.rstrip() for line in code.strip().splitlines()) + "\n"


# Reading CRM records has no effect outside the function. Every other task is listed.
_CRM_READS = {"getRecordById", "getRecords", "searchRecords", "getRelatedRecords"}
_TASK = re.compile(rf"\bzoho\.(\w+)\.{VERSION}(\w+)\s*\(")
_OTHER = [
    (re.compile(r"\binvokeurl\b", re.I), "invokeurl (calls an external service)"),
    (re.compile(r"\b(getUrl|postUrl)\s*\(", re.I), "getUrl/postUrl (calls an external service)"),
    (re.compile(r"\bsendmail\b", re.I), "sendmail (sends an email)"),
    (re.compile(r"\b(sendsms|pushNotification)\b", re.I), "sends a message"),
]
_CALL = re.compile(
    r"\b(standalone|automation|button|schedule|related_list|validation_rule)\.(\w+)\s*\("
)
_DETAIL = re.compile(r"\b(url|to|cc|bcc|connection)\s*:\s*(\"[^\"]*\"|[\w.]+)", re.I)


def side_effects(code: str) -> list[str]:
    """Calls that can do something outside the function, with their line numbers. A list for the
    human, not proof of safety: code can build names at run time or call other functions."""
    bare = _strip_comments_and_strings(code)
    found: list[tuple[int, str]] = []
    for pattern, what in _OTHER:
        for m in pattern.finditer(bare):
            end = bare.find("]", m.start())
            block = code[m.start() : end if end != -1 else m.start() + 400]
            detail = ", ".join(f"{k}: {v}" for k, v in _DETAIL.findall(block))
            found.append((m.start(), what + (f" -> {detail}" if detail else "")))
    for m in _TASK.finditer(bare):
        service, task = m.groups()
        if service != "crm" or task not in _CRM_READS:
            found.append((m.start(), f"zoho.{service}.{task}"))
    declaration = _CALL.search(bare)
    for m in _CALL.finditer(bare):
        if m.start() != (declaration.start() if declaration else -1):
            found.append((m.start(), f"calls {m.group(1)}.{m.group(2)} (its code was not checked)"))
    return [f"line {_line_of(code, pos)}: {what}" for pos, what in sorted(found)]
