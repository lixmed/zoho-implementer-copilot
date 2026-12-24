"""Text handling shared by the readers of client files."""

from __future__ import annotations

import re

from pydantic import BaseModel


class Block(BaseModel):
    """A paragraph-ish chunk before sentence splitting."""

    text: str
    is_heading: bool = False
    level: int = 1  # of a heading
    page: int | None = None
    section: str | None = None  # instead of the heading above it
    bullet: bool = False  # from a list: kept also if it is a single word
    whole: bool = False  # one unit as it is, e.g. a row of a table
    unread: bool = False  # not the client's words: it names something nobody has read
    file: str | None = None  # unread: the file it is about
    quoted: bool = False  # from an older mail, dropped if that mail is there too


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE_RE = re.compile(r"(?<![\w])\+?\d[\d\s().-]{7,}\d(?![\w])")
_YEAR, _DAY, _MONTH = r"(?:19|20)\d\d", r"(?:0?[1-9]|[12]\d|3[01])", r"(?:0?[1-9]|1[0-2])"
_DATE = rf"(?:{_YEAR}[-. ]{_MONTH}[-. ]{_DAY}|(?:{_DAY}[-. ]{_MONTH}|{_MONTH}[-. ]{_DAY})[-. ]{_YEAR}|{_YEAR})"  # fmt: skip
_NOT_A_PHONE = re.compile(
    rf"{_DATE}(?:\s*-?\s*(?:{_DATE}|\d{{1,2}}))?"  # a date, two dates, a date and an hour
    r"|[1-9]\d{0,2}(?:[ .]\d{3})*[ .]000"  # 1.500.000
    r"|[1-9]\d{0,2}(?:[ .]?\d{3})* +- +[1-9]\d{0,2}(?:[ .]?\d{3})*"  # 1000 - 5000
)
# "1- " is how lists are often numbered in Arabic documents
BULLET_RE = re.compile(
    r"^\s*(?:[-*•◦▪●○‣·–—✓✔➢]|\d{1,3}[.)]|\d{1,2}-|[a-z][.)]|[\u0621-\u064a][-.)])\s+"
)
# A new sentence starts with a capital, a digit, a quote, or a letter of a script without capitals.
# Not after a single Arabic letter: that is a title (Dr., Eng.).
SENTENCE_SPLIT_RE = re.compile(
    r"(?<=[.!?؟۔])(?<!\s[\u0621-\u064a]\.)(?<!^[\u0621-\u064a]\.)\s+"
    r"(?=[A-Z0-9\"'(«À-ÖØ-Þ\u0391-\u03a9\u0410-\u042f\u0621-\u064a\u0660-\u0669])"
)
MD_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+(.*)$")
_HELLO = re.compile(r"^(?:hi|hello|hey|dear|good (?:morning|afternoon|evening|day))\b(.*)$", re.I)
# "Hi, we need a stock report" is not only a greeting
_TALK = frozenset(
    [
        "we",
        "i",
        "you",
        "he",
        "she",
        "they",
        "it",
        "please",
        "can",
        "could",
        "would",
        "should",
        "need",
        "want",
        "the",
        "a",
        "an",
        "is",
        "are",
        "was",
        "do",
        "does",
        "did",
        "your",
        "our",
        "this",
        "that",
        "these",
        "those",
        "add",
        "remove",
        "change",
        "make",
        "about",
        "for",
        "from",
        "to",
        "in",
        "on",
        "with",
        "just",
        "any",
        "how",
        "what",
        "when",
        "where",
        "why",
        "who",
        "which",
        "if",
        "not",
    ]
)
_ARABIC_HELLO = re.compile(
    r"^(?:(?:و?عليكم السلام|السلام عليكم)(?: ورحمة الله)?(?: تعالى)?(?: و ?بركاته)?"
    r"|(?:صباح|مساء) (?:الخير|النور)(?: يا(?: \S+){1,2}| \S+)?"
    r"|(?:[أا]هلا|مرحبا|تحية طيبة)(?: وسهلا| وبعد)?(?: يا)?(?: \S+)?)[\s،,.!]*$"
)
# Direction marks are normal in Arabic text and in WhatsApp exports, and invisible. Only the two
# overrides (which make text look like something else) and zero-width characters stay in, so that
# they get reported (copilot.privacy.untrusted).
_MARKS_RE = re.compile(
    "[\u200e\u200f\u061c\u202a-\u202c\u2066-\u2069\ufeff]"
    "|(?<=[\u2190-\u2bff\U0001f000-\U0001faff\ufe0f])\u200d"
)


def clean(text: str) -> str:
    return _MARKS_RE.sub("", text)


def _phone(m: re.Match) -> str:
    found = m.group(0)
    if sum(c.isdigit() for c in found) < 7 or _NOT_A_PHONE.fullmatch(found):
        return found
    return "[phone]"


def mask_contacts(text: str) -> str:
    return PHONE_RE.sub(_phone, EMAIL_RE.sub("[email]", text))


def has_contacts(text: str) -> bool:
    return mask_contacts(text) != text


def short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def is_greeting(line: str) -> bool:
    line = line.strip()
    if m := _HELLO.match(line):
        words = re.findall(r"[^\W\d_]+", m[1].casefold())
        return len(words) <= 4 and not _TALK & set(words) and not re.search(r"\d", m[1])
    return bool(_ARABIC_HELLO.match(line))


def not_read(what: str, hint: str) -> str:
    return f"[Not read: {what}. {hint}]"


def same(text: str) -> str:
    """For comparing sentences: only letters and digits."""
    return re.sub(r"[\W_]+", "", text).casefold()


def answer(text: str, question: str) -> str:
    """A short answer means nothing without its question."""
    return f'{text} (answer to: "{short(question, 200)}")'


def last_question(text: str) -> str | None:
    text = " ".join(text.split())
    return SENTENCE_SPLIT_RE.split(text)[-1] if text.endswith(("?", "؟")) else None


def text_blocks(text: str, page: int | None = None) -> list[Block]:
    from copilot.projects.tables import Row, table_blocks

    blocks: list[Block] = []
    para: list[str] = []
    table: list[Row] = []

    def flush() -> None:
        if table:
            blocks.extend(b.model_copy(update={"page": page}) for b in table_blocks(table))
            table.clear()
        if para:
            blocks.append(Block(text=" ".join(para), page=page))
            para.clear()

    for raw in clean(text).splitlines():
        line = raw.strip()
        if len(line) > 2 and line[0] == line[-1] == "|":  # a markdown table
            if para:
                flush()
            if not set(line) - set("|-: "):
                if len(table) == 1:
                    table[0].strong = True  # the line under the column names
                continue
            table.append(Row([c.strip() for c in line[1:-1].split("|")]))
            continue
        if table:
            flush()
        if not line:
            flush()
        elif m := MD_HEADING_RE.match(line):
            flush()
            blocks.append(Block(text=m[2].strip(), is_heading=True, level=len(m[1]), page=page))
        elif BULLET_RE.match(line):
            flush()  # each bullet is its own requirement-sized block
            blocks.append(Block(text=BULLET_RE.sub("", line), bullet=True, page=page))
        else:
            para.append(line)
    flush()
    return blocks
