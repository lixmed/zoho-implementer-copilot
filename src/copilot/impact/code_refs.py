"""Finds a field or picklist value in Deluge source, and shows only harmless pieces of the lines.

Deluge has no public parser, so every match here is a heuristic. Comments are ignored.

What may leave this module: the code of matching lines, with every piece of text in quotes replaced
by "…" unless it is a name we already know from the metadata (module, field, picklist value). An
allowlist, so a customer's name or a key in the code is hidden without having to recognise it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from copilot.deluge.checks import VERSION, _line_of, _strip_comments_and_strings
from copilot.impact.resolve import ModuleNames
from copilot.impact.schema import Target
from copilot.projects.requirements import mask_contacts

MAX_LINES = 5
_LITERAL = re.compile(r"\"[^\"]*\"|'[^']*'")
_CREATES = re.compile(rf"\bzoho\.crm\.{VERSION}(createRecord|create|bulkCreate|upsertRecord|upsert|insertRecord)\s*\(", re.I)  # fmt: skip
_CALL = re.compile(r"\b(?:standalone|automation|button|schedule|related_list|validation_rule)\.(\w+)\s*\(")  # fmt: skip


@dataclass
class CodeRefs:
    uses_field: bool = False
    uses_value: bool = False
    weak_value: bool = False  # the value is only part of a longer text
    other_module: bool = False  # works with other modules only, so the name may mean another field
    creates_records: bool = False
    evidence: list[str] = field(default_factory=list)


def _bare_by_line(source: str) -> str:
    out, inside = [], False  # a comment can go on over several lines
    for line in source.split("\n"):
        start = 0
        if inside:
            end = line.find("*/")
            inside, start = end == -1, len(line) if end == -1 else end + 2
        bare = " " * start + _strip_comments_and_strings(line[start:])
        opened = line.rfind("/*")
        if not inside and opened >= start and line.find("*/", opened + 2) == -1:
            before = bare[:opened]
            inside = before.count('"') % 2 == 0 and before.count("'") % 2 == 0
        out.append(bare)
    return "\n".join(out)


class Code:
    def __init__(self, source: str, by_line: bool = False):
        self.source = source
        if by_line:
            self.bare = _bare_by_line(source)
        else:
            self.bare = _strip_comments_and_strings(source)  # same length, so positions match
        self.literals = [
            (m.start() + 1, source[m.start() + 1 : m.end() - 1])
            for m in _LITERAL.finditer(self.bare)
        ]

    def calls(self) -> set[str]:
        """Names of the functions it calls. The first match is its own declaration."""
        return {m.group(1) for m in list(_CALL.finditer(self.bare))[1:]}

    def refs(self, target: Target, names: ModuleNames, known: set[str]) -> CodeRefs:
        out, hits = CodeRefs(), set()
        fname = re.escape(target.field or "")
        in_text = re.compile(rf"(?<![\w]){fname}(?!\w)")
        for pos, text in self.literals:
            if target.field and in_text.search(text):
                out.uses_field = True
                hits.add(pos)
            for v in target.value_names:
                if text.strip().casefold() == v.casefold() or re.search(
                    rf"(equals?|in|starts_with|not_equal):\(?{re.escape(v)}(?!\w)|'{re.escape(v)}'", text, re.I
                ):  # fmt: skip
                    out.uses_value = True
                    hits.add(pos)
                elif re.search(rf"(?<!\w){re.escape(v)}(?!\w)", text, re.I):
                    out.weak_value = True
                    hits.add(pos)
        for m in re.finditer(rf"\.{fname}(?!\w)", self.bare) if target.field else ():
            out.uses_field = True
            hits.add(m.start())
        used = {names.name(text) for _, text in self.literals if names.is_module(text)}
        out.other_module = bool(used) and target.module not in used
        for m in _CREATES.finditer(self.bare):
            first = next((t for p, t in self.literals if p >= m.end()), "")
            if names.is_module(first) and names.name(first) == target.module:
                out.creates_records = True
                hits.add(m.start())
        out.evidence = self.evidence(hits, target, known)
        return out

    def evidence(self, hits: Iterable[int], target: Target, known: set[str]) -> list[str]:
        lines = sorted({_line_of(self.source, p) for p in hits})
        out = [f"line {n}: {self._safe_line(n, target, known)}" for n in lines[:MAX_LINES]]
        if len(lines) > MAX_LINES:
            out.append("also lines " + ", ".join(str(n) for n in lines[MAX_LINES:][:20]))
        return out

    def _safe_line(self, number: int, target: Target, known: set[str]) -> str:
        start = 0
        for _ in range(number - 1):
            start = self.source.index("\n", start) + 1
        end = self.source.find("\n", start)
        end = len(self.source) if end == -1 else end
        out, at = [], start
        for pos, text in self.literals:
            if pos + len(text) < start or pos > end:
                continue
            out.append(self.bare[at : max(pos, start)])
            out.append(self._safe_text(text, target, known))
            at = min(pos + len(text), end)
        out.append(self.bare[at:end])
        line = re.sub(r"\d{5,}", "[number]", " ".join("".join(out).split()))
        line = mask_contacts(line)
        return line if len(line) <= 160 else line[:159] + "…"

    @staticmethod
    def _safe_text(text: str, target: Target, known: set[str]) -> str:
        if text in known:
            return text
        wanted = [w for w in (target.field or target.report, *target.value_names) if w]
        if target.creator_app and not wanted and target.module:
            wanted = [target.module]
        found = [w for w in wanted if re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text, re.I)]
        return "…" + " … ".join(dict.fromkeys(found)) + "…" if found else "…"
