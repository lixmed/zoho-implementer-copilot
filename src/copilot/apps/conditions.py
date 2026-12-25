"""Conditions on a record of another app: does the field have what is asked, and how is it written?

Used for what starts a function (its code checks them first), for the lists of a Creator app and
for the records a function reads.
"""

from __future__ import annotations

import re
from datetime import date

from copilot.apps.deluge_text import quoted
from copilot.planner.schema import Condition

NUMBER = re.compile(r"-?\d+(\.\d+)?")
SIGNS = {"equal": "==", "not_equal": "!=", "greater_than": ">", "less_than": "<"}
WORDS = {"equal": "is", "not_equal": "is not", "contains": "contains", "greater_than": "is more than",
         "less_than": "is less than", "empty": "is empty", "not_empty": "is not empty"}  # fmt: skip
_ORDERED = ("number", "date")
_ONLY_EMPTY = ("lookup", "owner", "datetime", "group", "file", "lines")


def problems(c: Condition, kind: str, options: set[str]) -> list[tuple[str, str]]:
    """What is wrong with asking this of a field of this kind."""
    if c.comparator in ("empty", "not_empty"):
        return []
    said = f"'{c.field}' {WORDS[c.comparator]} '{c.value}'"
    if kind in _ONLY_EMPTY:
        return [("error", f"{said}: only empty and not_empty can be asked of this kind of field")]
    if c.comparator in ("greater_than", "less_than") and kind and kind not in _ORDERED:
        return [("error", f"{said}: more and less can only be asked of a number or a date")]
    if kind == "number" and not NUMBER.fullmatch(c.value):
        return [("error", f"{said}: that is not a number")]
    if kind == "boolean" and (c.value not in ("true", "false") or c.comparator != "equal"):
        return [("error", f"{said}: use equal, with true or false")]
    if kind == "date":
        try:
            date.fromisoformat(c.value)
        except ValueError:
            return [("error", f"{said}: that is not a date like 2026-12-31")]
        if c.comparator == "contains":
            return [("error", f"{said}: a date does not contain a text")]
    if options and c.comparator in ("equal", "not_equal") and c.value not in options:
        return [("error", f"{said}: the options are {', '.join(sorted(options))}")]
    return []


def ask(c: Condition, read: str, kind: str, typed: bool) -> str:
    """As Deluge. `typed`: Creator's own fields, which are numbers and dates and not texts."""
    if c.comparator in ("empty", "not_empty"):
        sign = "==" if c.comparator == "empty" else "!="
        if typed and kind not in ("", "text"):
            return f"{read} {sign} null"
        return f'ifnull({read}, "").toString() {sign} ""' if not typed else f'ifnull({read}, "") {sign} ""'  # fmt: skip
    if kind == "boolean":
        return f"{read} == {c.value}" if typed else f'ifnull({read}, "").toString() == "{c.value}"'
    if kind == "number":
        have = f"{read} != null" if typed else f'ifnull({read}, "").toString() != ""'
        value = read if typed else f"{read}.toString().toDecimal()"
        return f"({have} && {value} {SIGNS[c.comparator]} {c.value})"
    if kind == "date":
        value = read if typed else f'{read}.toString().subString(0, 10).toDate("yyyy-MM-dd")'
        have = f"{read} != null" if typed else f'ifnull({read}, "").toString() != ""'
        return f'({have} && {value} {SIGNS[c.comparator]} "{c.value}".toDate("yyyy-MM-dd"))'
    if kind == "list":
        return f"({read} != null && {read}.contains({quoted(c.value)}))"
    if c.comparator == "contains":
        return f'ifnull({read}, "").contains({quoted(c.value)})'
    return f'ifnull({read}, "") {SIGNS[c.comparator]} {quoted(c.value)}'


def criteria(c: Condition, kind: str) -> str:
    """As in the lists of a Creator app."""
    if c.comparator in ("empty", "not_empty"):
        return f"{c.field} is {'not ' if c.comparator == 'not_empty' else ''}null"
    if c.comparator == "contains":
        return f"{c.field}.contains({quoted(c.value)})"
    bare = kind in ("number", "boolean")
    return f"{c.field} {SIGNS[c.comparator]} {c.value if bare else quoted(c.value)}"


def words(c: Condition, label: str) -> str:
    """For people."""
    return f"{label} {WORDS[c.comparator]}" + ("" if c.comparator in ("empty", "not_empty") else f" {c.value}")  # fmt: skip
