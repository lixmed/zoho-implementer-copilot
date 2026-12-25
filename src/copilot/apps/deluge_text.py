"""Pieces of Deluge text for the code generators."""

from __future__ import annotations

from datetime import date


def quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def indent(lines: list[str]) -> list[str]:
    return [f"\t{y}" for x in lines for y in x.split("\n")]


def block(head: str, lines: list[str]) -> list[str]:
    return [head, "{", *indent(lines), "}"]


def when(condition: str, then: list[str], otherwise: list[str] | None = None) -> list[str]:
    out = block(f"if({condition})", then)
    return out + block("else", otherwise) if otherwise else out


def steps(parts: list[list[str]]) -> list[str]:
    """One after the other, until one of them sets `stop`."""
    first, *rest = [s for s in parts if s]
    return [*first, *(x for s in rest for x in when('stop == ""', s))]


def attempt(lines: list[str], failed: tuple[str, ...] = ()) -> list[str]:
    return [*block("try", lines), *block("catch (e)", ["info e;", *failed])]


def invoke(url: str, method: str, connection: str | None, **more: str) -> str:
    """invokeurl as an expression. `url` and the values of `more` are Deluge, not plain text."""
    rows = {"url": url, "type": method, **more, "connection": f'"{connection}"'}
    return "invokeurl\n[\n" + "\n".join(f"\t{k}: {v}" for k, v in rows.items()) + "\n]"


def invoke_json(url: str, method: str, connection: str | None, body: str) -> str:
    return invoke(
        url, method, connection, body=body, headers='{"content-type": "application/json"}'
    )


def written(day: str, form: str | None) -> str:
    """A fixed date of the plan (2026-12-31) the way the target app wants it."""
    if form not in ("dd-MMM-yyyy", "dd/MM/yyyy"):
        return day
    try:
        found = date.fromisoformat(day)
    except ValueError:
        return day
    return found.strftime("%d-%b-%Y" if form == "dd-MMM-yyyy" else "%d/%m/%Y")
