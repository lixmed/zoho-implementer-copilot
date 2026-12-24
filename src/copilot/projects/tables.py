"""Rows of a table (Excel, CSV, Word, HTML) as blocks.

A row alone means little ("Accounts | Pick list | Yes"), so it gets the names of its columns. They
are only used when the first row clearly holds names: it is bold, or most of its cells are words
like "field" or "type". Otherwise the row stays as it is, and nothing is lost.

A list of customers is not a requirement, and its content must not reach the AI. Such a table
becomes one unit that says how many rows there are and what the columns are called.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from copilot.projects.text import SENTENCE_SPLIT_RE, Block, has_contacts, short

MAX_ROWS = 300  # more than this are records, not requirements
LONG_CELL = 40  # words
HEADER_WORDS = set(
    # fmt: off
    [
        "id",
        "no",
        "nr",
        "number",
        "name",
        "names",
        "title",
        "code",
        "field",
        "fields",
        "label",
        "labels",
        "type",
        "types",
        "data",
        "format",
        "length",
        "module",
        "modules",
        "object",
        "form",
        "forms",
        "screen",
        "page",
        "section",
        "layout",
        "tab",
        "table",
        "column",
        "requirement",
        "requirements",
        "description",
        "details",
        "detail",
        "explanation",
        "meaning",
        "purpose",
        "note",
        "notes",
        "comment",
        "comments",
        "remark",
        "remarks",
        "priority",
        "status",
        "state",
        "phase",
        "stage",
        "step",
        "steps",
        "date",
        "due",
        "owner",
        "responsible",
        "department",
        "role",
        "roles",
        "profile",
        "permission",
        "permissions",
        "access",
        "user",
        "users",
        "group",
        "question",
        "questions",
        "answer",
        "answers",
        "example",
        "examples",
        "sample",
        "default",
        "required",
        "mandatory",
        "optional",
        "unique",
        "visible",
        "editable",
        "readonly",
        "value",
        "values",
        "option",
        "options",
        "list",
        "picklist",
        "choices",
        "old",
        "new",
        "current",
        "future",
        "before",
        "after",
        "source",
        "target",
        "from",
        "to",
        "trigger",
        "condition",
        "conditions",
        "criteria",
        "when",
        "if",
        "then",
        "action",
        "actions",
        "event",
        "result",
        "report",
        "reports",
        "filter",
        "filters",
        "chart",
        "dashboard",
        "formula",
        "calculation",
        "rule",
        "rules",
        "limit",
        "amount",
        "price",
        "cost",
        "quantity",
        "qty",
        "unit",
        "currency",
        "tax",
        "rate",
        "total",
        "sku",
        "item",
        "items",
        "product",
        "products",
        "category",
        "subcategory",
        "brand",
        "customer",
        "customers",
        "client",
        "clients",
        "supplier",
        "vendor",
        "company",
        "account",
        "accounts",
        "contact",
        "contacts",
        "lead",
        "leads",
        "deal",
        "deals",
        "city",
        "country",
        "region",
        "address",
        "phone",
        "mobile",
        "email",
        "e-mail",
        "website",
        "industry",
        "size",
        "frequency",
        "recipient",
        "template",
        "subject",
        "message",
        "system",
        "app",
        "application",
        "integration",
        "hours",
        "effort",
        "estimate",
        "probability",
        "first",
        "last",
        "full",
        "رقم",
        "م",
        "اسم",
        "الاسم",
        "الحقل",
        "حقل",
        "نوع",
        "النوع",
        "البيانات",
        "الوصف",
        "وصف",
        "التفاصيل",
        "ملاحظات",
        "ملاحظة",
        "المتطلب",
        "المتطلبات",
        "الأولوية",
        "الحالة",
        "المرحلة",
        "الخطوة",
        "التاريخ",
        "المسؤول",
        "القسم",
        "الدور",
        "الصلاحية",
        "الصلاحيات",
        "السؤال",
        "الإجابة",
        "مثال",
        "إلزامي",
        "مطلوب",
        "اختياري",
        "القيمة",
        "القيم",
        "الخيارات",
        "المصدر",
        "الشرط",
        "الإجراء",
        "النتيجة",
        "التقرير",
        "القاعدة",
        "الحد",
        "المبلغ",
        "السعر",
        "الكمية",
        "الوحدة",
        "العملة",
        "الضريبة",
        "الإجمالي",
        "الصنف",
        "المنتج",
        "الفئة",
        "العميل",
        "المورد",
        "الشركة",
        "الحساب",
        "المدينة",
        "الدولة",
        "العنوان",
        "الهاتف",
        "الموبايل",
        "الجوال",
        "البريد",
        "الشاشة",
        "الوحدات",
        "النظام",
        "البند",
        "الحقول",
    ]
    # fmt: on
)
# also common in the first row of a plain list of facts ("Current system | Old CRM")
GENERIC = set(
    # fmt: off
    [
        "old",
        "new",
        "current",
        "future",
        "first",
        "last",
        "full",
        "system",
        "app",
        "application",
        "integration",
        "customer",
        "customers",
        "client",
        "clients",
        "supplier",
        "vendor",
        "company",
        "account",
        "accounts",
        "contact",
        "contacts",
        "lead",
        "leads",
        "deal",
        "deals",
        "product",
        "products",
        "item",
        "items",
        "brand",
        "city",
        "country",
        "region",
        "department",
        "owner",
        "user",
        "users",
        "group",
        "industry",
        "website",
        "currency",
        "hours",
        "effort",
        "estimate",
        "to",
        "from",
        "if",
        "then",
        "when",
        "before",
        "after",
        "العميل",
        "المورد",
        "الشركة",
        "الحساب",
        "المدينة",
        "الدولة",
        "النظام",
        "القسم",
        "الوحدة",
        "المنتج",
        "الصنف",
    ]
    # fmt: on
)
PRIVATE_WORDS = re.compile(
    r"\b(phone|mobile|tel|e-?mail|address|iban|passport|national id|salary|birth\w*|bank)\b"
    r"|هاتف|موبايل|جوال|بريد|عنوان|راتب|قومي|هوية|ميلاد|جواز",
    re.IGNORECASE,
)


@dataclass
class Row:
    cells: list[str]
    strong: bool = False  # bold, or marked as the header row


@dataclass
class _Table:
    header: dict[int, str] | None
    rows: list[dict[int, str]] = field(default_factory=list)
    maybe_header: dict[int, str] | None = None  # the first row, if it could be one


def _filled(row: Row) -> dict[int, str]:
    return {n: " ".join(c.split()) for n, c in enumerate(row.cells) if c and c.strip()}


def _label_like(text: str) -> bool:
    return len(text) <= 50 and len(text.split()) <= 6 and not text.rstrip().endswith((".", "!", ";"))  # fmt: skip


def _is_header(rows: list[Row], n: int, hidden: bool = False) -> bool:
    """Is row n the names of the columns? In doubt, no: then it stays a row, and nothing is lost.
    `hidden`: the rows are not shown anyway, so a wrong guess does no harm."""
    names = _filled(rows[n])
    below = [f for r in rows[n + 1 : n + 60] if (f := _filled(r))]
    if len(names) < 2 or not below or not rows[n + 1 : n + 2] or not _filled(rows[n + 1]):
        return False
    if len(set(names.values())) < len(names) or not all(map(_label_like, names.values())):
        return False
    if any(has_contacts(x) or re.fullmatch(r"[\d.,%\s-]+", x) for x in names.values()):
        return False
    if any(x == r.get(c) for c, x in names.items() for r in below):
        return False  # a name does not come back as a value below it
    if rows[n].strong and not rows[n + 1].strong:
        return True
    words = [set(re.findall(r"[^\W\d_]+(?:-\w+)?", x.casefold())) for x in names.values()]
    known = sum(bool(w & HEADER_WORDS) for w in words)
    if hidden:
        return known > 0
    clear = sum(bool(w - GENERIC) and w <= HEADER_WORDS for w in words)
    if len(names) == 2:
        return clear == 2
    return clear > 0 and known * 2 >= len(names)


def _records(t: _Table) -> str | None:
    """Why the rows are data and not requirements, or None."""
    if len(t.rows) > MAX_ROWS:
        return "are too many to be requirements"
    for c in {c for r in t.rows for c in r}:
        values = [r[c] for r in t.rows if c in r]
        private = PRIVATE_WORDS.search((t.header or {}).get(c, ""))
        hits = sum(has_contacts(v) or bool(private and re.search(r"\d", v)) for v in values)
        if hits >= 5 and hits * 2 >= len(t.rows):
            return "hold contact or personal data"
    return None


def _row_blocks(cells: dict[int, str], header: dict[int, str] | None) -> list[Block]:
    if len(cells) == 1 and not (header and set(cells) <= set(header)):
        return [Block(text=next(iter(cells.values())), bullet=True)]
    if not header:
        parts = list(dict.fromkeys(cells.values()))
        glue = " | "
    else:
        parts = [f"{header[c]}: {x}" if c in header else x for c, x in cells.items()]
        glue = "; "
    long = [p for p in parts if len(p.split()) > LONG_CELL]
    if not long:
        return [Block(text=glue.join(parts), whole=True)]
    # a cell with a whole story in it: one unit per sentence, each with the short cells
    start = glue.join(p for p in parts if p not in long)
    return [
        Block(text=f"{start}{glue}{s}" if start else s, whole=True)
        for p in long
        for s in SENTENCE_SPLIT_RE.split(p)
    ]


def table_blocks(rows: list[Row], name: str = "") -> list[Block]:
    """`name` (of the sheet) goes in front of the titles found above a table."""
    out: list[Block | tuple[_Table, dict[int, str]]] = []
    table = _Table(None)
    starts = True  # at the top, or after an empty row
    for n, row in enumerate(rows):
        cells = _filled(row)
        if not cells:
            starts = True
            continue
        if starts:
            text = next(iter(cells.values()))
            after = next((f for r in rows[n + 1 :] if (f := _filled(r))), {})
            if len(cells) == 1 and len(after) > 1 and len(rows) > 1:
                # a line above a table: short ones are its title
                title = _label_like(text)
                title_text = f"{name}: {text}" if name and title else text
                out.append(Block(text=title_text, is_heading=title, level=2, bullet=True))
                continue
            if _is_header(rows, n):
                table, starts = _Table(cells), False
                continue
            if not (table.header and len(cells) > 1 and set(cells) <= set(table.header)):
                table = _Table(None)  # not the table above going on after an empty row
        if not table.rows:
            table.maybe_header = cells if _is_header(rows, n, hidden=True) else None
        starts = False
        table.rows.append(cells)
        out.append((table, cells))

    blocks: list[Block] = []
    told: list[_Table] = []
    for x in out:
        if isinstance(x, Block):
            blocks.append(x)
            continue
        t, cells = x
        why = _records(t)
        if why is None:
            blocks += _row_blocks(cells, t.header)
        elif not any(t is seen for seen in told):
            told.append(t)
            header = t.header or t.maybe_header
            names = ", ".join(short(h, 40) for h in (header or {}).values())
            columns = f"the columns {names}" if names else f"{max(map(len, t.rows))} columns"
            count = len(t.rows) - (header is t.maybe_header and header is not None)
            blocks.append(Block(whole=True, text=f"[Data: {count} rows with {columns}. The rows {why}, "
                                "so they are not shown here]"))  # fmt: skip
    return blocks
