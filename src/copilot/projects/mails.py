"""Mails: the text without greeting and signature, what is attached, and the older mails below it.

Often only the last mail of a thread is saved, so the quoted ones are kept. They are dropped again
where the same sentence is found in another file (copilot.projects.requirements).
"""

from __future__ import annotations

import email
import email.policy
import io
import re
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.message import EmailMessage

from copilot.projects.html import has_table, html_lines
from copilot.projects.text import (
    BULLET_RE,
    SENTENCE_SPLIT_RE,
    Block,
    answer,
    clean,
    is_greeting,
    not_read,
    text_blocks,
)

SMALL_PICTURE = 10_000  # bytes: logos and icons in signatures
ANSWER_WORDS = 12  # an answer this short is shown with the text it answers
OLDER, FORWARDED = "older mail, quoted", "forwarded mail"

_FROM = re.compile(r"^\*?(From|Von|De|من)\s*:\*?\s*\S", re.IGNORECASE)
_HEADERS = re.compile(
    r"^\*?(From|Sent|Date|To|Cc|Bcc|Subject|Reply-To|Importance|Attachments|Von|Gesendet|An|Betreff"
    r"|De|Envoyé|À|Objet|من|إلى|الى|تاريخ الإرسال|التاريخ|الموضوع|نسخة)\s*:\*?(\s|$)",
    re.IGNORECASE,
)
_WROTE_STARTS = re.compile(r"^(On|Am|Le|El|في|بتاريخ)\s", re.IGNORECASE)
_WROTE = re.compile(r"^\S+\s.{5,300}(wrote|schrieb|a écrit|escribió|كتب|كتابة).{0,120}:$", re.I)
_MARKER = re.compile(
    r"^[-_ ]*-{2,}\s*(?P<what>Original (Message|Appointment)|Ursprüngliche Nachricht|الرسالة الأصلية"
    r"|(?P<forwarded>Forwarded message|Begin forwarded message|رسالة (معاد|مُعاد) توجيهها))\s*:?\s*-{2,}\s*$",
    re.IGNORECASE,
)
_FOOTER = re.compile(r"^(Sent from my |Sent from Outlook|Get Outlook for |[أا]رسلت من |تم الإرسال من )", re.I)  # fmt: skip
_CLOSING = re.compile(
    r"^((best|kind|warm|many)\s+)?(regards|wishes|thanks|thank you|thanks (and|&) regards|cheers"
    r"|(yours )?sincerely|yours (faithfully|truly)|br|مع (خالص )?(التحية|تحياتي|الشكر|الشكر والتقدير)"
    r"|(خالص )?تحياتي|شكرا( جزيلا| لكم)?|وتفضلوا .{0,60})[\s,.!،]*$",
    re.IGNORECASE,
)


@dataclass
class Mail:
    subject: str = ""
    date: str = ""  # 2026-12-21
    plain: str | None = None
    html: str | None = None
    files: list[tuple[str, bytes | Mail]] = field(default_factory=list)
    pictures: list[str] = field(default_factory=list)  # shown inside the text


# ---------------- .eml ----------------


def _leaves(part: EmailMessage) -> list[EmailMessage]:
    if part.is_multipart() and part.get_content_type() != "message/rfc822":
        return [x for p in part.iter_parts() for x in _leaves(p)]
    return [part]


def _text(part: EmailMessage) -> str:
    try:
        return part.get_content()
    except (LookupError, UnicodeError):  # a character set Python does not know
        return (part.get_payload(decode=True) or b"").decode("utf-8", errors="replace")


def _date(msg: EmailMessage) -> str:
    try:
        return msg["date"].datetime.date().isoformat()
    except (AttributeError, TypeError, ValueError):  # none, or not a date
        return ""


def parse_eml(data: bytes) -> Mail:
    return _parse(email.message_from_bytes(data, policy=email.policy.default))


def _parse(msg: EmailMessage) -> Mail:
    mail = Mail(subject=str(msg.get("subject") or ""), date=_date(msg))
    for part in _leaves(msg):
        kind, name = part.get_content_type(), part.get_filename()
        attached = bool(name) or part.get_content_disposition() == "attachment"
        if kind == "message/rfc822":
            inner = part.get_content()
            mail.files.append((name or f"{inner.get('subject') or 'mail'}.eml", _parse(inner)))
        elif kind == "text/plain" and not attached:
            mail.plain = f"{mail.plain}\n\n{_text(part)}" if mail.plain else _text(part)
        elif kind == "text/html" and not attached:
            mail.html = f"{mail.html}{_text(part)}" if mail.html else _text(part)
        elif kind in ("text/calendar", "application/pkcs7-signature", "application/pgp-signature"):
            continue
        else:
            data = part.get_payload(decode=True) or b""
            shown = part.get("content-id") or part.get_content_disposition() == "inline"
            if part.get_content_maintype() == "image" and shown:
                if len(data) >= SMALL_PICTURE:
                    mail.pictures.append(name or "a picture")
            else:
                mail.files.append((name or f"attachment.{part.get_content_subtype()}", data))
    return mail


# ---------------- .msg, as classic Outlook saves it ----------------
# Names and numbers from Microsoft's description of the format, [MS-OXMSG] and [MS-OXPROPS].
# Checked with files made for the tests, not yet with one that Outlook wrote.

_SENT, _DELIVERED, _CODEPAGE, _HTML_CODEPAGE = 0x0039, 0x0E06, 0x3FFD, 0x3FDE


def parse_msg(data: bytes) -> Mail:
    import olefile

    with olefile.OleFileIO(io.BytesIO(data)) as ole:
        return _msg(ole, [])


def _msg(ole, at: list[str]) -> Mail:
    streams = {tuple(p) for p in ole.listdir()}

    def raw(tag: str, where: list[str] = at) -> bytes | None:
        path = [*where, f"__substg1.0_{tag}"]
        return ole.openstream(path).read() if tuple(path) in streams else None

    numbers: dict[int, int] = {}
    if (*at, "__properties_version1.0") in streams:
        found = ole.openstream([*at, "__properties_version1.0"]).read()[24 if at else 32 :]
        for i in range(0, len(found) - 15, 16):
            _, prop, _, value = struct.unpack_from("<HHIQ", found, i)
            numbers.setdefault(prop, value)

    def text(prop: str, where: list[str] = at) -> str:
        if (wide := raw(f"{prop}001F", where)) is not None:
            return wide.decode("utf-16-le", errors="replace").rstrip("\0")
        narrow = raw(f"{prop}001E", where)
        return _narrow(narrow, numbers.get(_CODEPAGE, 0)) if narrow else ""

    mail = Mail(subject=text("0037"), plain=text("1000") or None)
    if html := raw("10130102"):
        mail.html = _narrow(html, numbers.get(_HTML_CODEPAGE, 0))
    if ticks := numbers.get(_SENT) or numbers.get(_DELIVERED):  # 0.1 microseconds since 1601
        mail.date = (datetime(1601, 1, 1) + timedelta(microseconds=ticks // 10)).date().isoformat()
    for name in sorted({p[len(at)] for p in streams if len(p) > len(at) + 1 and list(p[: len(at)]) == at}):  # fmt: skip
        if not name.startswith("__attach"):
            continue
        here = [*at, name]
        title = text("3707", here) or text("3704", here) or text("3001", here) or "attachment"
        content = raw("37010102", here)
        if content is None:
            inside = [*here, "__substg1.0_3701000D"]
            if any(list(p[: len(inside)]) == inside for p in streams):
                mail.files.append((f"{title}.msg", _msg(ole, inside)))
        elif title.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".bmp")) and text("3712", here):  # fmt: skip
            if len(content) >= SMALL_PICTURE:
                mail.pictures.append(title)
        else:
            mail.files.append((title, content))
    return mail


def _narrow(data: bytes, codepage: int) -> str:
    """Text in the code page the mail names. UTF-8 if it names none that Python knows."""
    name = {65001: "utf-8", 20127: "ascii", 28591: "latin-1", 28596: "iso8859-6"}.get(codepage, f"cp{codepage}")  # fmt: skip
    try:
        return data.decode(name, errors="replace").rstrip("\0")
    except LookupError:
        return data.decode("utf-8", errors="replace").rstrip("\0")


# ---------------- the text of a mail ----------------

Line = str | Block


def _header_lines(lines: list[Line], i: int) -> int:
    """How many lines from i on are From:, Sent:, To: ... of an older mail."""
    n, last = i, i
    while n < len(lines) and isinstance(lines[n], str):
        line = lines[n].strip()
        if _HEADERS.match(line):
            last = n + 1
        elif line and n - last >= 1:  # one line in between: a long list of recipients
            break
        n += 1
        if n - last > 2:
            break
    return last - i


def _older_mail(lines: list[Line], i: int) -> tuple[int, str] | None:
    """If an older mail starts at line i: the number of lines before its text, and what it is."""
    line = lines[i].strip() if isinstance(lines[i], str) else ""
    if m := _MARKER.match(line):
        return 1 + _header_lines(lines, i + 1), FORWARDED if m["forwarded"] else OLDER
    if _FROM.match(line):
        ahead = [x.strip() for x in lines[i + 1 : i + 9] if isinstance(x, str) and x.strip()]
        if sum(bool(_HEADERS.match(x)) for x in ahead[:4]) >= 2:
            return _header_lines(lines, i), OLDER
    if _WROTE_STARTS.match(line):
        for n in range(1, 4):  # mail programs wrap this line
            if _WROTE.match(line):
                return n, OLDER
            if i + n >= len(lines) or not isinstance(lines[i + n], str):
                break
            line += " " + lines[i + n].strip()
    return None


def _segments(lines: list[Line]) -> list[tuple[str, list[Line]]]:
    """The mail in pieces: ("", own text) and (what it is, quoted text), in order."""
    out: list[tuple[str, list[Line]]] = []

    def add(kind: str, line: Line) -> None:
        if not out or out[-1][0] != kind:
            out.append((kind, []))
        out[-1][1].append(line)

    i, kind = 0, OLDER
    while i < len(lines):
        line = lines[i]
        if isinstance(line, Block):
            add(kind if line.quoted else "", line)
        elif line.lstrip().startswith(">"):
            add(kind, re.sub(r"^\s*(>\s?)+", "", line))
        elif not line.strip():
            if out:
                out[-1][1].append("")
        elif older := _older_mail(lines, i):
            i, kind = i + older[0], older[1]
            after = next((x for x in lines[i:] if not isinstance(x, str) or x.strip()), "")
            if isinstance(after, Block) and after.quoted or str(after).lstrip().startswith(">"):
                continue  # the older mail is marked line by line, there may be new text after it
            out.append((kind, lines[i:]))
            break
        else:
            add("", line)
        i += 1
    return out


def _own_text(lines: list[Line], left_out: list[str]) -> list[Block]:
    kept: list[Line] = []
    for n, line in enumerate(lines):
        if isinstance(line, str):
            text = line.strip()
            if text == "--":  # the signature
                left_out += [x.strip() for x in lines[n + 1 :] if isinstance(x, str) and x.strip()]
                break
            if is_greeting(text) or _FOOTER.match(text):
                left_out.append(text)
                continue
        kept.append(line)
    # "Best regards," and a few short lines with names and titles
    texts = [n for n, x in enumerate(kept) if isinstance(x, Block) or x.strip()]
    for n in texts[-8:]:
        rest = [kept[m] for m in texts if m >= n]
        if isinstance(kept[n], str) and _CLOSING.match(kept[n].strip()) and all(
            isinstance(x, str) and len(x.split()) <= 8 and not BULLET_RE.match(x) and not x.rstrip().endswith((".", "?", "؟"))
            for x in rest[1:]
        ):  # fmt: skip
            left_out += [x.strip() for x in rest]
            kept = kept[:n]
            break
    blocks: list[Block] = []
    run: list[str] = []
    for line in [*kept, None]:
        if isinstance(line, str):
            run.append(line)
            continue
        blocks += text_blocks("\n".join(run))
        run.clear()
        if line is not None:
            blocks.append(line)
    return blocks


def _blocks(lines: list[Line], left_out: list[str]) -> list[Block]:
    out: list[Block] = []
    asked = ""  # the quoted text right above
    for kind, segment in _segments(lines):
        if kind:
            older = _blocks(segment, left_out)
            asked = next((b.text for b in reversed(older) if not b.is_heading), "")
            out += [b.model_copy(update={"section": kind, "quoted": True, "is_heading": False})
                    for b in older]  # fmt: skip
            continue
        own = _own_text(segment, left_out)
        if own and asked and not own[0].whole and len(own[0].text.split()) <= ANSWER_WORDS:
            question = SENTENCE_SPLIT_RE.split(asked)[-1]
            own[0] = Block(text=answer(own[0].text, question), whole=True)
        out += own
        asked = ""
    return out


def mail_blocks(mail: Mail) -> tuple[list[Block], list[str]]:
    plain = clean(mail.plain or "").splitlines()
    if mail.html:
        html = html_lines(mail.html)
        words = sum(len(x.split()) for x in plain)
        # the plain text version of a table is unreadable, and some mails only have a stub
        if words < 5 or has_table(html):
            plain = html
    left_out: list[str] = []
    blocks = _blocks(plain, left_out)
    subject = mail.subject + (f" (mail of {mail.date})" if mail.date else "")
    if mail.pictures:
        n = len(mail.pictures)
        names = ", ".join(dict.fromkeys(mail.pictures))
        what = f"the picture in this mail ({names})" if n == 1 else f"{n} pictures in this mail ({names})"  # fmt: skip
        file = mail.pictures[0] if n == 1 else None
        blocks.append(Block(text=not_read(what, "Type what matters in it into a text file"),
                            whole=True, unread=True, file=file))  # fmt: skip
    if not mail.subject:
        return blocks, left_out
    if not blocks and mail.files:
        left_out.append(mail.subject)  # "Price list", and the list is attached
        return blocks, left_out
    return [Block(text=subject, is_heading=True, level=0), *blocks], left_out
