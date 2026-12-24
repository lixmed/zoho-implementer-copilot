"""Word, Excel, PowerPoint, CSV and PDF files as blocks.

What these files hold and this module does not read (pictures, hidden sheets, scanned pages) is
named in a block of its own, so that nobody takes the rest for everything.
"""

from __future__ import annotations

import csv
import io
import logging
import posixpath
import re
import zipfile
from collections.abc import Iterator

from copilot.projects.tables import Row, table_blocks
from copilot.projects.text import Block, clean, not_read, short, text_blocks

SMALL_PICTURE = 10_000  # bytes: logos and icons
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
# deleted text, text boxes (read on their own), the copy of a text box for old Word versions
_NOT_HERE = {f"{_W}del", f"{_W}moveFrom", f"{_W}txbxContent", f"{_W}pPr", f"{_W}rPr", f"{_MC}Fallback"}  # fmt: skip


def _xml(data: bytes):
    from docx.oxml import parse_xml  # lxml, set up not to resolve entities

    return parse_xml(data)


def _targets(z: zipfile.ZipFile, part: str) -> dict[str, str]:
    """Relationship id -> path in the file, for one part of an Office file."""
    rels = posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")
    if rels not in z.namelist():
        return {}
    out = {}
    for r in _xml(z.read(rels)):
        if r.get("TargetMode") != "External":
            path = posixpath.join(posixpath.dirname(part), r.get("Target", ""))
            out[r.get("Id")] = posixpath.normpath(path).lstrip("/")
    return out


def _pictures(z: zipfile.ZipFile, part: str) -> int:
    sizes = {i.filename: i.file_size for i in z.infolist()}
    found = {t for t in _targets(z, part).values() if "/media/" in t}
    return sum(sizes.get(t, 0) >= SMALL_PICTURE for t in found)


def _drawn_text(z: zipfile.ZipFile, folder: str) -> list[str]:
    """The text of diagrams (SmartArt) and shapes, one string per drawing."""
    out = []
    for name in z.namelist():
        if re.fullmatch(rf"{folder}/(diagrams/data|drawings/drawing)\d+\.xml", name):
            texts = ["".join(t.text or "" for t in p.iter(f"{_A}t")).strip() for p in _xml(z.read(name)).iter(f"{_A}p")]  # fmt: skip
            if texts := [t for t in texts if t]:
                out.append(" / ".join(texts))
    return out


def _pictures_block(n: int, name: str, where: str = "") -> list[Block]:
    if not n:
        return []
    what = f"{'a picture' if n == 1 else f'{n} pictures'} in {name}{where}"
    return [Block(text=not_read(what, "Type what matters in it into a text file"), whole=True, unread=True)]  # fmt: skip


# ---------------- Word ----------------


def _word_text(el) -> str:
    if el.tag == f"{_W}t":
        return el.text or ""
    if el.tag == f"{_W}tab":
        return "\t"
    if el.tag in (f"{_W}br", f"{_W}cr"):
        return "\n"
    return "".join(_word_text(c) for c in el if c.tag not in _NOT_HERE)


def _paragraphs(el) -> list[str]:
    """The text of every paragraph below el, also of tables inside a cell."""
    out = []
    for c in el:
        if c.tag == f"{_W}p":
            out.append(_word_text(c).strip())
        elif c.tag not in _NOT_HERE:
            out += _paragraphs(c)
    return [t for t in out if t]


def _on(el, tag: str) -> bool:
    found = el.find(f"{_W}{tag}") if el is not None else None
    return found is not None and found.get(f"{_W}val") not in ("0", "false")


def _word_rows(tbl) -> list[Row]:
    rows, above = [], {}
    for tr in tbl.iter(f"{_W}tr"):
        if next(tr.iterancestors(f"{_W}tbl")) is not tbl:
            continue  # of a table inside a cell
        cells: list[str] = []
        runs = []
        for tc in tr.iter(f"{_W}tc"):
            if next(tc.iterancestors(f"{_W}tr")) is not tr:
                continue
            pr = tc.find(f"{_W}tcPr")
            span = pr.find(f"{_W}gridSpan") if pr is not None else None
            merged = pr.find(f"{_W}vMerge") if pr is not None else None
            text = "\n".join(_paragraphs(tc))
            if merged is not None and merged.get(f"{_W}val") != "restart":
                text = above.get(len(cells), "")
            above[len(cells)] = text
            cells += [text] + [""] * (int(span.get(f"{_W}val") or 1) - 1 if span is not None else 0)
            runs += [r for r in tc.iter(f"{_W}r") if _word_text(r).strip()]
        strong = _on(tr.find(f"{_W}trPr"), "tblHeader") or (
            bool(runs) and all(_on(r.find(f"{_W}rPr"), "b") for r in runs)
        )
        rows.append(Row(cells, strong))
    return rows


def docx_blocks(data: bytes, name: str) -> list[Block]:
    import docx  # python-docx
    from docx.text.paragraph import Paragraph

    doc = docx.Document(io.BytesIO(data))
    blocks: list[Block] = []
    commented: dict[str, str] = {}  # comment id -> the paragraph it is about

    def paragraph(el) -> None:
        text = clean(_word_text(el)).strip()
        for ref in el.iter(f"{_W}commentReference"):
            commented[ref.get(f"{_W}id")] = text
        p = Paragraph(el, doc)
        style = (p.style.name or "").lower() if p.style is not None else ""
        if text and not style.startswith("toc "):
            if style.startswith(("heading", "title")):
                level = int(style[-1]) if style[-1:].isdigit() else 0
                blocks.append(Block(text=text, is_heading=True, level=level))
            elif "\n" in text:  # lines within a paragraph, often a list typed by hand
                blocks.extend(text_blocks(text))
            else:
                pr = el.find(f"{_W}pPr")
                listed = pr is not None and pr.find(f"{_W}numPr") is not None
                blocks.append(Block(text=text, bullet=listed or style.startswith("list")))
        for box in el.iter(f"{_W}txbxContent"):
            if not any(a.tag == f"{_MC}Fallback" for a in box.iterancestors()):
                walk(box)

    def walk(parent) -> None:
        for el in parent:
            if el.tag == f"{_W}p":
                paragraph(el)
            elif el.tag == f"{_W}tbl":
                blocks.extend(b.model_copy(update={"text": clean(b.text)}) for b in table_blocks(_word_rows(el)))  # fmt: skip
            elif el.tag == f"{_W}sdt":  # a form field, or the table of contents
                kinds = [g.get(f"{_W}val") for g in el.iter(f"{_W}docPartGallery")]
                if "Table of Contents" not in kinds:
                    walk(el)
            elif el.tag in (f"{_W}sdtContent", f"{_W}ins", f"{_W}moveTo", f"{_W}customXml"):
                walk(el)

    walk(doc.element.body)
    for rel in doc.part.rels.values():
        if rel.reltype.endswith(("/footnotes", "/endnotes")):
            for note in _xml(rel.target_part.blob):
                if text := " ".join(_paragraphs(note)):
                    blocks.append(Block(text=clean(text), section="footnote"))
    for c in doc.comments:
        about = commented.get(str(c.comment_id), "")
        if text := " ".join(c.text.split()):
            blocks.append(Block(text=clean(text), bullet=True,
                                section=f'comment on "{short(about, 80)}"' if about else "comment"))  # fmt: skip
    embedded = sum(1 for _ in doc.element.body.iter("{urn:schemas-microsoft-com:office:office}OLEObject"))  # fmt: skip
    if embedded:
        what = f"{embedded} file(s) placed inside {name}"
        blocks.append(Block(text=not_read(what, "Save each one as a file of its own in this folder"), whole=True, unread=True))  # fmt: skip
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        blocks += [Block(text=clean(t), whole=True, section="diagram") for t in _drawn_text(z, "word")]  # fmt: skip
        blocks += _pictures_block(_pictures(z, "word/document.xml"), name)
    return blocks


# ---------------- Excel and CSV ----------------


def _cell(value, number_format: str = "") -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float) or (isinstance(value, int) and "%" in number_format):
        return f"{value * 100:g}%" if "%" in number_format else f"{value:.10g}"
    if hasattr(value, "isoformat"):
        return re.sub(r"[T ]00:00:00$", "", value.isoformat())
    return clean(str(value))


def _note(comment) -> str:
    text = comment.text or ""
    if text.startswith("[Threaded comment]"):  # Excel's explanation for its older versions
        text = text.partition("Comment:")[2]
    return " ".join(text.removeprefix(f"{comment.author}:").split())


def _sheet_rows(sheet) -> tuple[list[Row], list[int]]:
    """Rows with their numbers. Only cells that exist: a sheet can claim a million empty rows."""
    cells: dict[int, dict[int, object]] = {}
    for (r, c), cell in sheet._cells.items():
        if cell.value not in (None, ""):
            cells.setdefault(r, {})[c] = cell
    for area in sheet.merged_cells.ranges:  # one cell over several rows counts for each of them
        top = cells.get(area.min_row, {}).get(area.min_col)
        for r in range(area.min_row + 1, area.max_row + 1):
            if top is not None and r in cells:
                cells[r].setdefault(area.min_col, top)
    rows, numbers, last = [], [], 0
    for r in sorted(cells):
        if last and r - last > 1:
            rows.append(Row([]))
            numbers.append(0)
        width = max(cells[r])
        found = [cells[r].get(c) for c in range(1, width + 1)]
        strong = all(x.font is not None and x.font.b for x in found if x is not None)
        rows.append(Row([_cell(x.value, x.number_format) if x is not None else "" for x in found], strong))  # fmt: skip
        numbers.append(r)
        last = r
    return rows, numbers


def _calculated(sheet, rows: list[Row], numbers: list[int]) -> list[Block]:
    """A calculated column is a rule of the client's business. Its first formula, with the names
    of the columns in place of the letters."""
    from openpyxl.utils import column_index_from_string, get_column_letter

    out, seen = [], set()
    for (r, c), cell in sorted(sheet._cells.items()):
        if cell.data_type != "f" or c in seen or not isinstance(cell.value, str):
            continue
        seen.add(c)
        head = next((x.cells for x, n in zip(rows, numbers, strict=True) if 0 < n < r and len(x.cells) >= c and x.cells[c - 1]), [])  # fmt: skip

        def name(m: re.Match, head=head, r=r) -> str:
            n = column_index_from_string(m[1]) - 1
            return f"[{head[n]}]" if int(m[2]) == r and n < len(head) and head[n] else m[0]

        formula = re.sub(r"\$?\b([A-Z]{1,3})\$?(\d+)\b", name, cell.value)
        column = head[c - 1] if head else get_column_letter(c)
        out.append(Block(text=f"The column {column} is calculated: {short(formula, 300)}", whole=True))  # fmt: skip
    return out


def xlsx_blocks(data: bytes, name: str) -> list[Block]:
    import openpyxl

    book = openpyxl.load_workbook(io.BytesIO(data), data_only=True)  # results of formulas
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        sheets = [n for n in z.namelist() if n.startswith("xl/worksheets/sheet")]
        calculates = any(re.search(rb"<f[ >]", z.read(n)) for n in sheets)
    # the formulas themselves. Loading takes a while, so only if there are any
    code = openpyxl.load_workbook(io.BytesIO(data)) if calculates else None
    blocks: list[Block] = []
    for sheet in book.worksheets:
        rows, numbers = _sheet_rows(sheet)
        if not rows:
            continue
        if sheet.sheet_state != "visible":
            what = f"the hidden sheet '{sheet.title}' of {name}"
            blocks.append(Block(text=not_read(what, "Ask the client whether it counts. If so, unhide it"), whole=True, unread=True))  # fmt: skip
            continue
        title = " ".join(sheet.title.split())
        blocks.append(Block(text=title, is_heading=True))
        blocks += table_blocks(rows, title)
        blocks += _calculated(code[sheet.title], rows, numbers) if code else []
        for (_, _), cell in sorted(sheet._cells.items()):
            if cell.comment and (text := _note(cell.comment)):
                about = short(_cell(cell.value, cell.number_format), 60)
                blocks.append(Block(text=clean(text), bullet=True, section=f"{title}: note on {about or cell.coordinate}"))  # fmt: skip
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        blocks += [Block(text=clean(t), whole=True, section="diagram") for t in _drawn_text(z, "xl")]  # fmt: skip
        drawings = [n for n in z.namelist() if re.fullmatch(r"xl/drawings/drawing\d+\.xml", n)]
        blocks += _pictures_block(sum(_pictures(z, d) for d in drawings), name)
    return blocks


def csv_blocks(text: str) -> list[Block]:
    try:
        dialect = csv.Sniffer().sniff(text[:20_000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return table_blocks([Row(r) for r in csv.reader(io.StringIO(clean(text)), dialect)])


# ---------------- PowerPoint ----------------


def _slides(z: zipfile.ZipFile) -> list[str]:
    targets = _targets(z, "ppt/presentation.xml")
    show = _xml(z.read("ppt/presentation.xml"))
    return [targets[s.get(f"{_R}id")] for s in show.iter(f"{_P}sldId")]


def _slide_shapes(root) -> Iterator[Block | list[Row]]:
    for shape in root.iter(f"{_P}sp", f"{_A}tbl"):
        if shape.tag == f"{_A}tbl":
            yield [
                Row([" ".join("".join(t.text or "" for t in p.iter(f"{_A}t")) for p in tc.iter(f"{_A}p"))
                     for tc in tr.iter(f"{_A}tc")])
                for tr in shape.iter(f"{_A}tr")
            ]  # fmt: skip
            continue
        kind = next((ph.get("type", "") for ph in shape.iter(f"{_P}ph")), "")
        if kind in ("sldNum", "dt", "ftr"):
            continue
        for p in shape.iter(f"{_A}p"):
            text = clean("".join(t.text or "" for t in p.iter(f"{_A}t"))).strip()
            if text:
                title = kind in ("title", "ctrTitle")
                yield Block(text=text, is_heading=title, level=1, bullet=True)


def pptx_blocks(data: bytes, name: str) -> list[Block]:
    blocks: list[Block] = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        pictures: dict[int, int] = {}
        for n, part in enumerate(_slides(z), 1):
            found: list[Block] = []
            for x in _slide_shapes(_xml(z.read(part))):
                found += [x] if isinstance(x, Block) else table_blocks(x)
            if not any(b.is_heading for b in found):
                found.insert(0, Block(text=f"slide {n}", is_heading=True, level=9))
            found.sort(key=lambda b: not b.is_heading)  # the title can come last in the file
            notes = [t for t in _targets(z, part).values() if "/notesSlide" in t]
            for t in notes:
                found += [b.model_copy(update={"section": f"speaker notes of slide {n}"})
                          for b in _slide_shapes(_xml(z.read(t))) if isinstance(b, Block)]  # fmt: skip
            if len(found) > 1 or found[0].level != 9:
                blocks += [b.model_copy(update={"page": n}) for b in found]
            if count := _pictures(z, part):
                pictures[n] = count
        blocks += [Block(text=clean(t), whole=True, section="diagram") for t in _drawn_text(z, "ppt")]  # fmt: skip
        where = f" (slide {', '.join(map(str, pictures))})" if pictures else ""
        blocks += _pictures_block(sum(pictures.values()), name, where)
    return blocks


# ---------------- PDF ----------------


def _backwards(text: str) -> bool:
    """Some PDFs give Arabic letters in the order they are drawn: every word comes out reversed.
    Normal words start with the article, reversed ones end with it."""
    words = re.findall(r"[\u0621-\u064a]{4,}", text)
    normal = sum(w.startswith("ال") for w in words)
    reverse = sum(w.endswith("لا") for w in words)
    return reverse > 3 and reverse > 2 * normal


def _shows_something(page) -> bool:
    contents = page.get_contents()
    return contents is not None and bool(contents.get_data().strip())


def pdf_blocks(data: bytes, name: str) -> list[Block]:
    import unicodedata

    from pypdf import PdfReader

    logging.getLogger("pypdf").setLevel(logging.ERROR)  # it reports every oddity it repairs
    reader = PdfReader(io.BytesIO(data))
    blocks: list[Block] = []
    silent: list[int] = []
    for i, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        if re.search(r"[\ufb50-\ufdff\ufe70-\ufefc]", text):  # letters in the shape they are drawn
            text = unicodedata.normalize("NFKC", text)
        if text.strip() and not _backwards(text):
            blocks += text_blocks(text, page=i)
        elif text.strip() or _shows_something(page):
            silent.append(i)
        for note in page.annotations or []:
            said = str(note.get_object().get("/Contents") or "").strip()
            if said and note.get_object().get("/Subtype") != "/Link":
                blocks.append(Block(text=clean(said), bullet=True, page=i, section="comment in the PDF"))  # fmt: skip
    for field, f in (reader.get_fields() or {}).items():
        value = str(f.get("/V") or "").strip()
        if value and value != "/Off":
            blocks.append(Block(text=clean(f"{field}: {value.removeprefix('/')}"), whole=True, section="form"))  # fmt: skip
    if silent and blocks:
        pages = f"page{'s' if len(silent) > 1 else ''} {', '.join(map(str, silent))}"
        hint = (
            "They are scans, or their text cannot be taken out. Type what matters into a text file"
        )
        blocks.append(Block(text=not_read(f"{pages} of {name}", hint), whole=True, unread=True))
    return blocks
