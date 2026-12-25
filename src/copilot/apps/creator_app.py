"""One Creator app as linked forms: from its exported .ds file, from the metadata API, or both.

Zoho says what a .ds file is for but doesn't document its layout. What is read here was learned from
exports that people have published. A part with another layout is named in `problems` or `unknown`,
never skipped silently.
"""

from __future__ import annotations

import contextlib
import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path

from copilot.impact.code_refs import Code

_PAIRS = {"}": "{", ")": "(", "]": "["}
_TEXT = re.compile(r'"((?:[^"\\]|\\.)*)"')
# Blocks of an app that say nothing about what uses a field, form or report.
_LOOKS = ("web", "phone", "tablet", "customize", "translation")
_KNOWN = (*_LOOKS, "forms", "reports", "pages", "functions", "workflow", "share_settings", "section")  # fmt: skip


@dataclass
class Node:
    """A bracket and what is in it. `header` is the last line before the bracket."""

    kind: str
    header: str
    start: int
    end: int
    parent: Node | None = None
    children: list[Node] = field(default_factory=list)

    def up(self) -> Iterator[Node]:
        node = self
        while node is not None:
            yield node
            node = node.parent

    def walk(self) -> Iterator[Node]:
        for c in self.children:
            yield c
            yield from c.walk()

    def at(self, pos: int) -> Node:
        """The innermost bracket around a position."""
        node = self
        while node.children:
            i = bisect_right([c.start for c in node.children], pos) - 1
            if i < 0 or pos >= node.children[i].end:
                break
            node = node.children[i]
        return node


@dataclass
class FieldDef:
    link: str
    label: str | None = None
    type: str = ""
    mandatory: bool = False
    options: list[str] = field(default_factory=list)
    default: str | None = None
    ref: str | None = None  # the form a lookup or subform points to
    ref_app: str | None = None  # only if that form is in another app
    two_way: str | None = None  # the field on the other form
    parts: list[str] = field(default_factory=list)  # of a name or an address: first_name, ...
    node: Node | None = None


@dataclass
class Form:
    link: str  # "Orders", or "Orders.Items" for the rows of a subform that has its own columns
    label: str | None = None
    fields: dict[str, FieldDef] = field(default_factory=dict)


@dataclass
class Part:
    """A report, workflow, function or page."""

    link: str
    label: str
    node: Node
    form: str | None = None
    kind: str = ""
    active: bool = True
    inputs: str = ""  # of a function: "int order_id, Visits visit"


@dataclass
class App:
    name: str
    link: str | None = None  # not in an export
    text: str = ""
    root: Node | None = None
    forms: dict[str, Form] = field(default_factory=dict)
    reports: list[Part] = field(default_factory=list)
    workflows: list[Part] = field(default_factory=list)
    functions: list[Part] = field(default_factory=list)
    pages: list[Part] = field(default_factory=list)
    permissions: list[Part] = field(default_factory=list)
    unknown: list[Part] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    exported: datetime | None = None
    file: str | None = None

    @cached_property
    def code(self) -> Code:
        return Code(self.text, by_line=True)

    def walk(self, form: str | None, names: list[str]) -> str | None:
        """The form you end up in when you follow these lookups. None if one of them isn't one."""
        for name in names:
            f = self.forms[form].fields.get(name) if form in self.forms else None
            if f is None or f.ref_app or f.ref not in self.forms:
                return None
            form = f.ref
        return form


# ---------------------------------------------------------------- brackets


def _tree(text: str, bare: str) -> tuple[Node, list[str]]:
    root, problems = Node("", "", 0, len(text)), []
    node, last = root, 0  # `last`: the end of the bracket before this one
    lost = 0
    for m in re.finditer(r"[{}()\[\]]", bare):
        c, at = m.group(0), m.start()
        if c in "{([":
            before = [x for x in text[last:at].splitlines() if x.strip()]
            header = before[-1].strip() if before else ""
            if not header and c == "{" and node.children and node.children[-1].kind == "(":
                header = node.children[-1].header  # page Bill(id) {   actions (condition) {
            new = Node(c, header, at + 1, len(text), node)
            node.children.append(new)
            node, last = new, at + 1
            continue
        match = next((n for n in node.up() if n.kind == _PAIRS[c]), None)
        if match is None:
            lost += 1
            continue
        for n in node.up():
            n.end = at
            if n is match:
                break
            lost += 1
        node, last = match.parent, at + 1
    lost += sum(n.kind != "" for n in node.up())
    if lost:
        problems.append(f"{lost} brackets have no partner, so parts of the file may be misread")
    return root, problems


# ---------------------------------------------------------------- the export


def own_text(app: App, n: Node) -> str:
    """The text of a block without the blocks inside it."""
    out, at = [], n.start
    for c in n.children:
        out.append(app.text[at : c.start - 1])
        at = c.end + 1
    return "".join([*out, app.text[at : n.end]])


def prop(app: App, n: Node, name: str) -> str | None:
    m = re.search(rf"^[ \t]*{name}[ \t]*=[ \t]*(.*?)[ \t]*$", own_text(app, n), re.M | re.I)
    return m.group(1).strip().strip('"') or None if m else None


def page_code(app: App, page: Part) -> str:
    """The Deluge of a page. Its content is one long text in quotes, with the code in <% ... %>."""
    text = app.text[page.node.start : page.node.end]
    if m := re.search(r'\bcontent\s*=\s*"((?:[^"\\]|\\.)*)"', text, re.I | re.S):
        real = {"n": "\n", "t": "\t", "r": ""}
        text = re.sub(r"\\(.)", lambda x: real.get(x.group(1), x.group(1)), m.group(1), flags=re.S)
    out, at = [], 0
    for m in re.finditer(r"<%=?(.*?)%>", text, re.S):
        out += [re.sub(r"[^\n]", " ", text[at : m.start(1)]), m.group(1)]
        at = m.end(1)
    return "".join([*out, re.sub(r"[^\n]", " ", text[at:])])


class _Reader:
    def __init__(self, text: str):
        self.app = App(name="", text=text)
        self.bare = self.app.code.bare
        self.app.root, self.app.problems = _tree(text, self.bare)

    def prop(self, n: Node, name: str) -> str | None:
        return prop(self.app, n, name)

    def read(self) -> App:
        app = self.app
        top = next((n for n in app.root.walk() if n.kind == "{" and n.header.startswith("application ")), None)  # fmt: skip
        if top is None:
            app.problems.append("it does not look like a Creator export")
            return app
        app.name = _quoted(top.header) or top.header.removeprefix("application ").strip()
        if m := re.search(r"Generated on\s*:\s*(\d{1,2}-\w{3}-\d{4} [\d:]{8})", app.text[:2000]):
            with contextlib.suppress(ValueError):
                app.exported = datetime.strptime(m.group(1), "%d-%b-%Y %H:%M:%S").replace(tzinfo=UTC)  # fmt: skip
        for n in top.children:
            if n.kind == "{":
                self._part(n)
        for parts in (app.reports, app.workflows):  # "Run Scripts - On Always" can exist ten times
            names = Counter((p.label, p.form) for p in parts)
            for p in parts:
                if names[p.label, p.form] > 1:
                    p.label += f" / {p.link}"
        if not app.forms:
            app.problems.append("no forms were found in it")
        return app

    def _part(self, n: Node) -> None:
        word = n.header.split(" ")[0]
        if word == "workflow":
            self._workflows(n)
        elif word == "functions":
            self._functions(n)
        elif word == "share_settings":
            self._permissions(n)
        elif word in _LOOKS:
            return
        elif n.header.startswith("form "):
            self._form(n)
        elif n.header.startswith("page "):
            self._page(n)
        elif re.search(r"\bshow all rows from\s+\w+", self.bare[n.start : n.end]) and not any(
            c.header.startswith(("form ", "page ")) or _is_report(c) for c in n.children
        ):
            self._report(n)
        elif word in _KNOWN:  # forms and reports can also be inside sections
            for c in n.children:
                if c.kind == "{":
                    self._part(c)
        else:
            self.app.unknown.append(Part(link=word, label=n.header, node=n))

    def _form(self, n: Node) -> None:
        link = n.header.split()[1]
        self.app.forms[link] = form = Form(link, self.prop(n, "displayname") or link.replace("_", " "))  # fmt: skip
        self._fields(form, n)

    def _fields(self, form: Form, n: Node) -> None:
        for c in n.children:
            type_ = self.prop(c, "type") if c.kind == "(" else None
            if not type_ or not c.header:
                continue
            words = c.header.split()
            f = FieldDef(link=words[-1], label=self.prop(c, "displayname") or words[-1].replace("_", " "),
                         type=type_, mandatory=c.header.startswith("must have"), node=c,
                         default=self.prop(c, "initial value"), two_way=self.prop(c, "bidirectional"))  # fmt: skip
            if f.type == "section":
                continue
            for x in c.children:
                if x.kind == "{" and re.match(r"values\s*=", x.header):
                    f.options = _TEXT.findall(self.app.text[x.start : x.end])
            if f.type != "grid":
                f.parts = [x.header.split()[-1] for x in c.children if x.header and self.prop(x, "type")]  # fmt: skip
            if m := re.fullmatch(r"(?:([\w-]+)\.)?(\w+)\.(\w+)", (self.prop(c, "values") or "").replace(" ", "")):  # fmt: skip
                f.ref_app, f.ref = m.group(1), m.group(2)
            elif f.type == "grid":
                f.ref = f"{form.link}.{f.link}"
                rows = self.app.forms[f.ref] = Form(f.ref, f"{form.label} > {f.label}")
                self._fields(rows, c)
            form.fields[f.link] = f

    def _report(self, n: Node) -> None:
        m = re.search(r"\bshow all rows from\s+(\w+)", self.bare[n.start : n.end])
        link = n.header.split()[-1]
        self.app.reports.append(Part(link, self.prop(n, "displayname") or link.replace("_", " "), n, m.group(1)))  # fmt: skip

    def _page(self, n: Node) -> None:
        link = n.header.split()[1]
        self.app.pages.append(Part(link, self.prop(n, "displayname") or link, n))

    def _functions(self, n: Node) -> None:
        for language in n.children:
            before = None
            for c in language.children:
                if c.kind == "{" and before is not None and before.kind == "(":
                    name = re.search(r"([\w.]+)\s*$", before.header)
                    if name:
                        kind = language.header.casefold()
                        inputs = self.bare[before.start : before.end]
                        self.app.functions.append(
                            Part(name.group(1), name.group(1), c, kind=kind, inputs=inputs)
                        )
                before = c

    def _workflows(self, n: Node) -> None:
        for group in n.children:
            for c in group.children:
                m = re.fullmatch(r"(\w+)\s+as\s+\"(.*)\"", c.header)
                if c.kind != "{" or not m:
                    if c.kind == "{":
                        self.app.unknown.append(Part(link=c.header, label=f"{group.header} {c.header}", node=c))  # fmt: skip
                    continue
                form = re.match(r"\w+", self.prop(c, "form") or "")
                self.app.workflows.append(Part(
                    m.group(1), m.group(2), c, form.group(0) if form else None,
                    kind=(self.prop(c, "type") or group.header).casefold(),
                    active=(self.prop(c, "status") or "").casefold() != "inactive"))  # fmt: skip

    def _permissions(self, n: Node) -> None:
        for c in n.children:
            if c.kind == "{" and (name := _quoted(c.header)):
                self.app.permissions.append(Part(name, name, c))


def _is_report(n: Node) -> bool:
    return n.kind == "{" and bool(
        re.match(r"(default\s+)?(list|summary|kanban|calendar|timeline|map|gallery|spreadsheet|"
                 r"pivotchart|pivottable|grid)\s+\w+$", n.header))  # fmt: skip


def _quoted(text: str) -> str | None:
    m = _TEXT.search(text)
    return m.group(1) if m else None


def parse(text: str) -> App:
    return _Reader(text.removeprefix("\ufeff").replace("\r\n", "\n")).read()


def read_files(paths: list[Path]) -> tuple[list[App], list[str], list[str]]:
    """(the newest export of each app, unreadable files, older files that were left out)."""
    newest: dict[str, tuple] = {}
    problems, old = [], []
    for path in paths:
        try:
            app = parse(path.read_text("utf-8-sig"))
        except UnicodeDecodeError:
            problems.append(f"{path.name} is not a text file")
            continue
        if not app.name:
            problems.append(f"{path.name}: {app.problems[-1]}")
            continue
        app.file = path.name
        saved = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        age = (app.exported or saved, saved)
        app.exported = age[0]
        if app.name in newest:
            loser = min((newest[app.name], (age, app)), key=lambda x: x[0])[1]
            old.append(loser.file)
            if loser is app:
                continue
        newest[app.name] = (age, app)
    return [a for _, a in newest.values()], problems, old


# ---------------------------------------------------------------- the metadata API


def from_api(link: str, entry: dict) -> App:
    """The same app as the metadata API shows it: forms and fields, but no content of reports."""
    app = App(name=entry.get("name") or link, link=link)
    for form_link, f in (entry["forms"] or {}).items():
        form = app.forms[form_link] = Form(form_link, f.get("name"))
        _api_fields(app, form, f["fields"] or [])
    return app


def _api_fields(app: App, form: Form, rows: list[dict]) -> None:
    for r in rows:
        f = FieldDef(link=r["link_name"], label=r.get("display_name"), type=r.get("type") or "",
                     mandatory=bool(r.get("mandatory")), ref=r.get("ref_form"),
                     options=[str(c) for c in r.get("choices") or [] if c is not None])  # fmt: skip
        if r.get("ref_application") not in (None, app.link):
            f.ref_app = r["ref_application"]
        if r.get("is_lookup_field") and not f.ref:
            app.problems.append(f"Zoho does not say which form the lookup {form.link}.{f.link} points to")  # fmt: skip
        if r.get("fields") and not f.ref_app and (not f.ref or f.ref.startswith("ZC_SUBFORM")):
            f.ref = f"{form.link}.{f.link}"  # rows that exist only inside this form
            rows_form = app.forms[f.ref] = Form(f.ref, f"{form.label} > {f.label}")
            _api_fields(app, rows_form, r["fields"])
        form.fields[f.link] = f


def merged(export: App | None, live: App | None) -> App:
    """The export says more. The connection knows the link name, and what is new since then."""
    if export is None or live is None:
        return export or live
    export.link = live.link
    for link, form in live.forms.items():
        known = export.forms.setdefault(link, Form(link, form.label))
        for name, f in form.fields.items():
            known.fields.setdefault(name, f).label = f.label  # as people see it now
    return export


def missing_in(export: App, api: App) -> list[str]:
    """Forms and fields that the app has now and the export doesn't."""
    out = []
    for link, form in api.forms.items():
        if link not in export.forms:
            out.append(link)
        else:
            out += [f"{link}.{f}" for f in form.fields if f not in export.forms[link].fields]
    return out
