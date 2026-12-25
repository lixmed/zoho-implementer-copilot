"""The documents of this tool as Word files.

Reads the Markdown the renderers write, and only that: headings, quotes, lists, checkboxes, tables,
code, bold. A paragraph runs from right to left if its text is Arabic, so the client's Arabic
sentences are right in an English document too.
"""

from __future__ import annotations

import re
import warnings
from pathlib import Path

import docx
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from copilot.planner.language import language_of

BY = "copilot"  # "last modified by" of a file nobody has touched since
_INLINE = re.compile(r"\*\*(.+?)\*\*|`([^`]+)`")
_LIST = re.compile(r"(\s*)(- \[[ x]\]|-|\d+\.) (.*)")
DARK, GREY = RGBColor(0x1F, 0x2A, 0x44), RGBColor(0x55, 0x55, 0x55)


class WordFileOpenError(RuntimeError):
    pass


def _save(doc, path: Path) -> None:
    doc.save(str(path))


def free_path(path: Path) -> Path:
    """The path to write to. A file that somebody changed in Word is never overwritten."""
    n, candidate = 1, path
    while candidate.exists():
        try:
            if docx.Document(str(candidate)).core_properties.last_modified_by == BY:
                break
        except Exception:  # noqa: S110  not a Word file any more, so not ours either
            pass
        n += 1
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
    return candidate


def _child(parent, tag: str, **attributes: str):
    """A setting such as <w:bidi/>, in the place Word expects it if the parent has it already."""
    el = parent.find(qn(tag))
    if el is None:
        el = OxmlElement(tag)
        parent.append(el)
    for k, v in attributes.items():
        el.set(qn(f"w:{k}"), v)
    return el


class _Writer:
    def __init__(self, lang: str, template: Path | None) -> None:
        self.lang = lang
        self.doc = docx.Document(str(template) if template else None)
        self.own_look = template is None
        self.last = ""  # what the previous block was
        if template:
            body = self.doc.element.body
            for el in list(body):
                if el.tag != qn("w:sectPr"):
                    body.remove(el)
        else:
            self._look()

    def _look(self) -> None:
        s = self.doc.sections[0]
        s.page_width, s.page_height = Cm(21), Cm(29.7)
        s.left_margin = s.right_margin = Cm(2.2)
        s.top_margin = s.bottom_margin = Cm(2)
        for name, size, color in (("Normal", 10.5, None), ("Title", 20, DARK), ("Heading 1", 14, DARK),
                                  ("Heading 2", 12, DARK), ("Heading 3", 11, DARK), ("Quote", 10.5, GREY)):  # fmt: skip
            style = self.doc.styles[name]
            style.font.size = Pt(size)
            if color is not None:
                style.font.color.rgb = color
            pr = style.element.get_or_add_rPr()
            fonts = _child(pr, "w:rFonts", ascii="Calibri", hAnsi="Calibri", cs="Arial", eastAsia="Calibri")  # fmt: skip
            for theme in ("asciiTheme", "hAnsiTheme", "cstheme", "eastAsiaTheme"):
                fonts.attrib.pop(qn(f"w:{theme}"), None)
            _child(pr, "w:szCs", val=str(int(size * 2)))
        self.doc.styles["Normal"].paragraph_format.space_after = Pt(6)
        title = self.doc.styles["Title"].element.get_or_add_pPr()
        if (border := title.find(qn("w:pBdr"))) is not None:
            title.remove(border)
        self.doc.styles["Quote"].paragraph_format.space_after = Pt(4)

    # ---------------------------------------------------------------- text

    def _rtl(self, text: str) -> bool:
        return (language_of(text) or self.lang) == "ar"

    def _style(self, name: str):
        """None if somebody's own template doesn't have it."""
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return self.doc.styles[name] if name in [s.name for s in self.doc.styles] else None

    def _run(self, p, text: str, rtl: bool, **look: bool) -> None:
        r = p.add_run(text)
        if look.get("bold"):
            r.bold = r.font.cs_bold = True
        if look.get("italic"):
            r.italic = True
        if look.get("code"):
            r.font.name = "Consolas"
        elif rtl and language_of(text) != "en":
            r.font.rtl = True
            r.font.cs_italic = False  # Arabic letters are not slanted

    def write(self, p, text: str, rtl: bool | None = None, **look: bool) -> None:
        rtl = self._rtl(text) if rtl is None else rtl
        if rtl:
            pr = p._p.get_or_add_pPr()
            pr.insert_element_before(
                OxmlElement("w:bidi"), "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind",
                "w:contextualSpacing", "w:mirrorIndents", "w:suppressOverlap", "w:jc", "w:textDirection",
                "w:textAlignment", "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr",
                "w:sectPr", "w:pPrChange",
            )  # fmt: skip
        at = 0
        for m in _INLINE.finditer(text):
            if m.start() > at:
                self._run(p, text[at : m.start()], rtl, **look)
            self._run(p, m[1] or m[2], rtl, **(look | {"bold" if m[1] else "code": True}))
            at = m.end()
        if at < len(text) or not text:
            self._run(p, text[at:], rtl, **look)

    # ---------------------------------------------------------------- blocks

    def heading(self, level: int, text: str) -> None:
        style = self._style("Title" if level == 1 else f"Heading {level - 1}")
        p = self.doc.add_paragraph(style=style)
        p.paragraph_format.keep_with_next = True
        self.write(p, text, bold=style is None)
        self.last = "heading"

    def quote(self, text: str) -> None:
        style = self._style("Quote")
        if self.last not in ("quote", "table", "") and self.doc.paragraphs:
            self.doc.paragraphs[-1].paragraph_format.space_after = Pt(5 if self.last == "heading" else 12)  # fmt: skip
        p, self.last = self.doc.add_paragraph(style=style), "quote"
        p.paragraph_format.keep_with_next = True
        rtl = self._rtl(text)
        p.paragraph_format.left_indent = Cm(0.5)
        border = OxmlElement("w:pBdr")
        side = "w:right" if rtl else "w:left"
        _child(border, side, val="single", sz="18", space="8", color="B8C1D1")
        p._p.get_or_add_pPr().insert_element_before(
            border, "w:shd", "w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap", "w:overflowPunct",
            "w:topLinePunct", "w:autoSpaceDE", "w:autoSpaceDN", "w:bidi", "w:adjustRightInd", "w:snapToGrid",
            "w:spacing", "w:ind", "w:contextualSpacing", "w:jc", "w:outlineLvl", "w:rPr",
        )  # fmt: skip
        self.write(p, text, rtl, italic=style is None)

    def item(self, indent: int, mark: str, text: str) -> None:
        level, self.last = indent // 2, "item"
        bullet = self._style("List Bullet" if not level else "List Bullet 2") if mark == "-" else None  # fmt: skip
        p = self.doc.add_paragraph(style=bullet)
        p.paragraph_format.space_after = Pt(3)
        if bullet is None:
            p.paragraph_format.left_indent = Cm(0.7 * (level + 1))
            p.paragraph_format.first_line_indent = Cm(-0.7)
            text = {"-": "•", "- [ ]": "☐", "- [x]": "☑"}.get(mark, mark) + " " + text
        self.write(p, text)

    def table(self, lines: list[str]) -> None:
        raw = [re.split(r"(?<!\\)\|", line.strip())[1:-1] for line in lines]
        raw = [r for r in raw if not all(re.fullmatch(r"\s*:?-+:?\s*", c) for c in r)]
        cells = [[c.strip().replace("\\|", "|") for c in r] for r in raw]
        columns, self.last = max(map(len, cells)), "table"
        rtl = self.lang == "ar"
        t = self.doc.add_table(rows=0, cols=columns, style=self._style("Table Grid"))
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        t.autofit = False
        if rtl:
            pr = t._tbl.tblPr
            pr.insert(1 if pr.find(qn("w:tblStyle")) is not None else 0, OxmlElement("w:bidiVisual"))  # fmt: skip
        section = self.doc.sections[0]
        room = section.page_width - section.left_margin - section.right_margin
        # by the longest text, or by the headings alone if they are padded with spaces
        padded = any(c.endswith("  ") for c in raw[0])
        need = [max(8, *(min(len(r[c]), 60) for r in raw[: 1 if padded else None] if c < len(r)), 0) for c in range(columns)]  # fmt: skip
        # no word is broken in two, as long as there is room for all of them
        word = [max(len(w) for r in cells if c < len(r) for w in [*r[c].split(), ""]) for c in range(columns)]  # fmt: skip
        least = [Cm(0.4 + 0.2 * min(n, 30)) for n in word]
        spare = max(0, room - sum(least))
        widths = [int(room / sum(least) * w) if not spare else int(w + spare * n / sum(need))
                  for w, n in zip(least, need, strict=True)]  # fmt: skip
        for col, width in zip(t.columns, widths, strict=True):
            col.width = width
        for n, row in enumerate(cells):
            tr = t.add_row()
            pr = tr._tr.get_or_add_trPr()
            pr.append(OxmlElement("w:cantSplit"))
            if n == 0:
                pr.append(OxmlElement("w:tblHeader"))
            for c, cell in enumerate(tr.cells):
                cell.width = widths[c]
                p = cell.paragraphs[0]
                p.paragraph_format.space_after = Pt(2)
                self.write(p, row[c] if c < len(row) else "", bold=n == 0)
                if n == 0:
                    shade = _child(cell._tc.get_or_add_tcPr(), "w:shd", val="clear", color="auto")
                    shade.set(qn("w:fill"), "E8ECF3")
        self.doc.add_paragraph().paragraph_format.space_after = Pt(0)

    def code(self, lines: list[str]) -> None:
        p, self.last = self.doc.add_paragraph(), "code"
        for n, line in enumerate(lines):
            r = p.add_run(line)
            r.font.name, r.font.size = "Consolas", Pt(9)
            if n < len(lines) - 1:
                r.add_break()

    def footer(self, text: str) -> None:
        font = self.doc.styles["Footer"].font
        font.size, font.color.rgb = Pt(8), GREY
        p = self.doc.sections[0].footer.paragraphs[0]
        p.add_run(f"{text}   ")
        for n, name in enumerate(("PAGE", "NUMPAGES")):
            if n:
                p.add_run(" / ")
            field = OxmlElement("w:fldSimple")
            field.set(qn("w:instr"), name)
            number = p.add_run("1")  # Word counts when it opens the file
            field.append(number._r)
            p._p.append(field)


def write_docx(md: str, path: Path, lang: str = "en", template: Path | None = None, footer: str = "") -> None:  # fmt: skip
    """`template`: a Word file whose styles, header and footer are used, for an own letterhead."""
    w = _Writer(lang, template)
    lines, n = md.splitlines(), 0
    while n < len(lines):
        line = lines[n]
        n += 1
        if m := re.match(r"(#{1,6}) (.*)", line):
            w.heading(min(len(m[1]), 4), m[2])
        elif line.startswith("```"):
            block = []
            while n < len(lines) and not lines[n].startswith("```"):
                block.append(lines[n])
                n += 1
            n += 1
            w.code(block)
        elif line.startswith("|"):
            block = [line]
            while n < len(lines) and lines[n].startswith("|"):
                block.append(lines[n])
                n += 1
            w.table(block)
        elif line.startswith("> "):
            w.quote(line[2:])
        elif m := _LIST.fullmatch(line):
            w.item(len(m[1]), m[2], m[3])
        elif line.strip() and line.strip() != ">":
            whole = re.fullmatch(r"_(.+)_", line)
            w.write(w.doc.add_paragraph(), whole[1] if whole else line, italic=bool(whole))
            w.last = "text"
    # the last part, such as the lines to sign, stays on one page
    written = w.doc.paragraphs
    headings = [n for n, p in enumerate(written) if p.style.name.startswith("Heading")]
    for p in written[headings[-1] : -1] if headings else []:
        p.paragraph_format.keep_with_next = True
    if footer and w.own_look:
        w.footer(footer)
    title = re.match(r"# (.*)", md)
    about = w.doc.core_properties
    about.title, about.last_modified_by = title[1] if title else "", BY
    about.author = about.comments = about.keywords = ""
    try:
        _save(w.doc, path)
    except PermissionError as exc:
        raise WordFileOpenError(f"Close {path.name} in Word, then run this again.") from exc
