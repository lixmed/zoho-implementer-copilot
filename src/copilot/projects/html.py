"""HTML (mails, saved pages) as lines of text, for people who write mails in Outlook and Gmail."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from copilot.projects.tables import Row, table_blocks
from copilot.projects.text import Block, clean

_VOID = {"br", "img", "hr", "input", "meta", "link", "col", "area", "base", "wbr", "source"}
_SKIP = {"script", "style", "head", "title", "template", "noscript", "o:p"}
_BLOCK = {
    # fmt: off
    "p",
    "div",
    "li",
    "ul",
    "ol",
    "table",
    "tr",
    "td",
    "th",
    "tbody",
    "thead",
    "tfoot",
    "blockquote",
    "section",
    "article",
    "header",
    "footer",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "pre",
    "address",
    "dl",
    "dt",
    "dd",
    "body",
    "html",
    "center",
    # fmt: on
}
_CLOSES = {"li": {"li"}, "p": {"p"}, "tr": {"tr", "td", "th"}, "td": {"td", "th"}, "th": {"td", "th"}}  # fmt: skip


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list = field(default_factory=list)  # _Node or str

    def all(self, tag: str) -> list[_Node]:
        out = []
        for c in self.children:
            if isinstance(c, _Node):
                out += ([c] if c.tag == tag else []) + c.all(tag)
        return out


class _Tree(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("root")
        self.open = [self.root]

    def handle_starttag(self, tag: str, attrs: list) -> None:
        # mails often leave out </li>, </p> and </td>
        if self.open[-1].tag in _CLOSES.get(tag, ()):
            self.open.pop()
        node = _Node(tag, {k: v or "" for k, v in attrs})
        self.open[-1].children.append(node)
        if tag not in _VOID:
            self.open.append(node)

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        self.open[-1].children.append(_Node(tag, {k: v or "" for k, v in attrs}))

    def handle_endtag(self, tag: str) -> None:
        for n in range(len(self.open) - 1, 0, -1):
            if self.open[n].tag == tag:
                del self.open[n:]
                return

    def handle_data(self, data: str) -> None:
        self.open[-1].children.append(data)


def _is_quote(node: _Node) -> bool:
    """An older mail inside a reply. Outlook has no element for it, but writes From:, Sent:, To:."""
    marks = f"{node.attrs.get('class', '')} {node.attrs.get('id', '')}"
    return bool(re.search(r"gmail_quote|yahoo_quoted", marks)) or (
        node.tag == "blockquote" and node.attrs.get("type") == "cite"
    )


class _Lines:
    def __init__(self) -> None:
        self.out: list[str | Block] = []
        self.text: list[str] = []
        self.quoted = False

    def flush(self, prefix: str = "") -> None:
        text = " ".join(clean("".join(self.text)).replace("\u00a0", " ").split())
        self.text.clear()
        if text:
            # like in a plain mail. The empty line is there because HTML has no wrapped lines
            self.out += [("> " if self.quoted else "") + prefix + text, ""]

    def walk(self, node: _Node, prefix: str = "") -> None:
        for c in node.children:
            if isinstance(c, str):
                self.text.append(c)
                continue
            if c.tag in _SKIP or "gmail_signature" in c.attrs.get("class", ""):
                continue
            if c.tag == "br":
                self.flush(prefix)
                continue
            if c.tag not in _BLOCK:
                self.walk(c, prefix)
                continue
            self.flush(prefix)
            if c.tag == "table" and (rows := _data_rows(c)):
                self.out += [
                    b.model_copy(update={"quoted": self.quoted}) for b in table_blocks(rows)
                ]
                continue
            before, self.quoted = self.quoted, self.quoted or _is_quote(c)
            mark = {"li": "- "}.get(c.tag, "#" * int(c.tag[1]) + " " if re.fullmatch(r"h[1-6]", c.tag) else prefix)  # fmt: skip
            self.walk(c, mark)
            self.flush(mark)
            self.quoted = before


def _text(node: _Node) -> str:
    parts = []
    for c in node.children:
        if isinstance(c, str):
            parts.append(c)
        elif c.tag not in _SKIP:
            parts.append(f" {_text(c)} " if c.tag in _BLOCK or c.tag == "br" else _text(c))
    return " ".join("".join(parts).replace("\u00a0", " ").split())


def _data_rows(table: _Node) -> list[Row]:
    """The rows of a real table. Mails are full of tables that only arrange things: those have
    other tables inside, or a single row or column."""
    if table.all("table"):
        return []
    rows = []
    for tr in table.all("tr"):
        cells = [c for c in tr.children if isinstance(c, _Node) and c.tag in ("td", "th")]
        strong = bool(cells) and all(c.tag == "th" or c.all("b") or c.all("strong") for c in cells)
        rows.append(Row([clean(_text(c)) for c in cells], strong))
    wide = [r for r in rows if sum(bool(c) for c in r.cells) > 1]
    return rows if len(wide) > 1 else []


def html_lines(html: str) -> list[str | Block]:
    tree = _Tree()
    tree.feed(html)
    tree.close()
    lines = _Lines()
    lines.walk(tree.root)
    lines.flush()
    return lines.out


def has_table(lines: list[str | Block]) -> bool:
    return any(isinstance(x, Block) and x.whole for x in lines)
