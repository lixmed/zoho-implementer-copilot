"""Chat exports and meeting transcripts.

WhatsApp's "Export chat" gives one line per message, with the time and the sender's name. Taken as
plain text the messages run into each other, and the names go to the AI. Here every message stands
alone, people are "person 1", "person 2", and a short answer keeps the question it answers.

Names inside the messages are replaced too, but only full names and first names that are not also
ordinary words: "Mark the deal as won" has to survive a contact called Mark.
"""

from __future__ import annotations

import re
import unicodedata

from copilot.projects.text import (
    Block,
    answer,
    clean,
    is_greeting,
    last_question,
    not_read,
    text_blocks,
)

_STAMP = re.compile(
    r"^\[?(?P<date>\d{1,4}[/.\-]\d{1,2}[/.\-]\d{1,4})[,،]?\s+\d{1,2}[:.]\d{2}(?:[:.]\d{2})?"
    r"(?:\s?(?:[ap]\.?\s?m\.?|[صم])(?!\w))?\]?\s*(?:[-–]\s+)?(?P<rest>.*)$",
    re.IGNORECASE,
)
_SENDER = re.compile(r"^(?P<who>[^:\"“”]{1,60}):(?:\s+|$)(?P<text>.*)$", re.DOTALL)
# written by WhatsApp, not by a person
_SYSTEM = re.compile(
    r"end-to-end encrypted|^(you deleted this message|this message was deleted|waiting for this message)"
    r"|^(missed )?(voice|video) call\b|^null$|security code .{0,60}changed"
    r"|الرسائل والمكالمات مشفرة|حذف(ت)? هذه الرسالة|^مكالمة (صوتية|فيديو)",
    re.IGNORECASE,
)
_EDITED = re.compile(r"\s*<(this message was edited|تم تعديل هذه الرسالة)>\s*$", re.IGNORECASE)
_LEFT_OUT = re.compile(
    r"\b(?P<what>media|image|video|audio|document|sticker|gif|contact card) omitted>?\s*$"
    r"|تم استبعاد (?P<ar>\S+)",
    re.IGNORECASE,
)
_ATTACHED = re.compile(
    r"^<[^:<>]{3,20}:\s*(?P<a>[^<>\n]+\.\w{2,5})>"
    r"|^(?P<b>[^\n<>]+?\.\w{2,5}) \((?:file attached|(?:ال)?ملف مرفق)\)",
    re.IGNORECASE,
)
_NO_CONTENT = (".webp", ".vcf")  # stickers and contact cards

# first words of contact names that must not be replaced inside the text
_ALSO_WORDS = frozenset(
    # fmt: off
    [
        "me",
        "you",
        "mark",
        "will",
        "grant",
        "bill",
        "rose",
        "hope",
        "may",
        "april",
        "june",
        "august",
        "faith",
        "grace",
        "joy",
        "art",
        "rich",
        "pat",
        "sue",
        "drew",
        "chase",
        "dean",
        "jack",
        "frank",
        "miles",
        "max",
        "summer",
        "dawn",
        "ray",
        "rob",
        "cash",
        "price",
        "page",
        "case",
        "major",
        "king",
        "young",
        "long",
        "little",
        "best",
        "good",
        "gold",
        "silver",
        "north",
        "south",
        "east",
        "west",
        "sales",
        "manager",
        "admin",
        "owner",
        "support",
        "office",
        "company",
        "team",
        "client",
        "customer",
        "boss",
        "mister",
        "miss",
        "doctor",
        "eng",
        "engineer",
        "accountant",
        "finance",
        "zoho",
        "project",
        "the",
        "new",
        "old",
        "group",
        "hotel",
        "shop",
        "store",
        "factory",
        "trading",
        "general",
        "head",
        "chief",
        "director",
        "info",
        "contact",
        "marketing",
        "purchase",
        "purchasing",
        "warehouse",
        "stock",
        "order",
        "invoice",
        "lead",
        "deal",
        "account",
        "product",
        "item",
        "book",
        "people",
        "أستاذ",
        "الأستاذ",
        "مهندس",
        "المهندس",
        "دكتور",
        "الدكتور",
        "شركة",
        "مدير",
        "المدير",
        "مكتب",
        "عميل",
        "حساب",
        "محاسب",
        "مبيعات",
        "مجموعة",
        "مصنع",
        "محل",
        "حسن",
        "رضا",
        "صالح",
        "ناجح",
        "سعيد",
        "عادل",
        "سالم",
        "سلامة",
        "نجاح",
        "أمل",
        "نور",
        "هدى",
    ]
    # fmt: on
)


def _messages(text: str) -> list[tuple[str | None, str, str]]:
    """(sender, date, text). The sender is None for lines WhatsApp wrote itself."""
    found: list[list] = []
    for line in clean(text).splitlines():
        if m := _STAMP.match(line.strip()):
            date = "".join(str(unicodedata.digit(c)) if c.isdigit() else c for c in m["date"])
            sent = _SENDER.match(m["rest"])
            who = sent["who"].strip(" ~\u202f\u00a0") if sent else None
            found.append([who or None, date, sent["text"] if sent else m["rest"]])
        elif found:
            found[-1][2] += "\n" + line
        elif line.strip():
            return []  # starts with something else: not a chat
    return [tuple(f) for f in found]


def is_chat(text: str) -> bool:
    return sum(who is not None for who, _, _ in _messages(text)) >= 2


def hide_names(text: str, people: list[str]) -> str:
    for n, name in enumerate(people, 1):
        first = name.split()[0]
        for word in dict.fromkeys((name, first)):
            if len(word) < 3 or word.casefold() in _ALSO_WORDS:
                continue
            text = re.sub(rf"(?<!\w)@?{re.escape(word)}(?!\w)", f"person {n}", text, flags=re.I)
    return text


def chat_blocks(text: str) -> tuple[list[Block], list[str], list[str]]:
    """The blocks, what was left out, and the names of the people."""
    messages = _messages(text)
    people = list(dict.fromkeys(who for who, _, _ in messages if who))
    blocks: list[Block] = []
    left_out: list[str] = []
    omitted: list[str] = []
    before: tuple[str, str] | None = None  # the last message of somebody else
    for who, date, body in messages:
        body = _EDITED.sub("", body).strip()
        if who is None or not body or _SYSTEM.search(body):
            continue
        section = f"person {people.index(who) + 1}, {date}"
        if m := _LEFT_OUT.search(body):
            if (m["what"] or "").casefold() not in ("sticker", "gif", "contact card") and "ملصق" not in body:  # fmt: skip
                omitted.append(section)
            continue
        if m := _ATTACHED.match(body):
            name = (m["a"] or m["b"]).strip()
            if not name.casefold().endswith(_NO_CONTENT):
                blocks.append(Block(text=name, unread=True, file=name, section=section))
            body = body[m.end() :].strip()  # the text under a picture
            if not body:
                continue
        said = hide_names(body, people)
        asked = last_question(before[1]) if before and before[0] != who else None
        if asked and len(said.split()) <= 6:
            blocks.append(Block(text=answer(" ".join(said.split()), asked), whole=True, section=section))  # fmt: skip
        else:
            for b in text_blocks(said):
                if is_greeting(b.text):
                    left_out.append(b.text)
                else:
                    blocks.append(b.model_copy(update={"section": section, "is_heading": False}))
        before = (who, said)
    if omitted:
        n = len(omitted)
        what = "a file or picture" if n == 1 else f"{n} files or pictures"
        when = ", ".join(dict.fromkeys(s.split(", ", 1)[1] for s in omitted))
        what += f" that the exported chat leaves out ({when})"
        hint = "Export the chat with media, or type what matters into a text file"
        blocks.append(Block(text=not_read(what, hint), whole=True, unread=True))
    return blocks, left_out, people


_CUE = re.compile(r"^(?:\d+:)?\d{1,2}:\d{2}[.,]\d{3}\s+-->")
_VOICE = re.compile(r"^<v(?:\.[\w.]+)?\s+([^>]+)>")
_SPEAKER = re.compile(r"^([^:.!?]{2,40}):\s+(?=\S)")
_CHUNK = 60  # words: captions without punctuation still need an end


def transcript_blocks(text: str) -> tuple[list[Block], list[str], list[str]]:
    """Subtitles of a recorded meeting (.vtt, .srt): what each person said, in one piece."""
    cues: list[list[str]] = []
    inside = False
    for raw in clean(text).splitlines():
        line = raw.strip()
        if _CUE.match(line):
            cues.append([])
            inside = True
        elif not line:
            inside = False
        elif inside:
            cues[-1].append(line)
    said = [" ".join(c) for c in cues if c]
    named = sum(bool(_SPEAKER.match(s)) for s in said) * 2 >= len(said)
    turns: list[list[str]] = []
    who = ""
    for s in said:
        if m := _VOICE.match(s) or (_SPEAKER.match(s) if named else None):
            who = m[1].strip()
            s = s[m.end() :]
        s = re.sub(r"<[^>]*>", "", s).strip()
        last = turns[-1] if turns else None
        if last and last[0] == who and (len(last[1].split()) < _CHUNK or not last[1].endswith((".", "?", "!", "؟"))) \
                and len(last[1].split()) < 3 * _CHUNK:  # fmt: skip
            last[1] += f" {s}"
        elif s:
            turns.append([who, s])
    people = list(dict.fromkeys(t[0] for t in turns if t[0]))
    return (
        [
            Block(
                text=hide_names(t, people),
                section=f"person {people.index(w) + 1}" if w else None,
            )
            for w, t in turns
        ],
        [],
        people,
    )
