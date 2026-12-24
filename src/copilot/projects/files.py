"""Every file in a project's requirements folder: read, or named as not read. Never skipped.

A file nobody can read (a photo, a voice message) becomes one block that says so. If somebody types
its content into "<its name>.txt" next to it, that text takes its place.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import zipfile
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path, PurePosixPath

from copilot.orgs.registry import slugify
from copilot.projects import chats, mails, office
from copilot.projects.text import Block, not_read, text_blocks

log = logging.getLogger(__name__)

MAX_BYTES = 50_000_000  # one file, or everything in a .zip
MAX_FILES = 2_000  # in a .zip
TYPED = (".txt", ".md")
_IGNORED = {"thumbs.db", "desktop.ini"}

_KINDS = {
    "the picture": (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".tif", ".tiff", ".svg"),
    "the sound recording": (".opus", ".ogg", ".oga", ".m4a", ".mp3", ".wav", ".aac", ".amr", ".wma", ".flac"),
    "the video": (".mp4", ".mov", ".avi", ".mkv", ".3gp", ".webm", ".wmv"),
}  # fmt: skip
_SAVE_AS = {
    ".doc": ".docx", ".dot": ".docx", ".rtf": ".docx", ".odt": ".docx", ".pages": ".docx", ".xls": ".xlsx",
    ".xlsb": ".xlsx", ".ods": ".xlsx", ".numbers": ".xlsx", ".ppt": ".pptx", ".odp": ".pptx", ".key": ".pptx",
}  # fmt: skip


class NotReadableError(ValueError):
    def __init__(self, reason: str, hint: str):
        super().__init__(reason)
        self.reason, self.hint = reason, hint


@dataclass
class Doc:
    """One document. A mail or a .zip can hold several."""

    name: str
    blocks: list[Block] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)  # greetings, signatures
    people: list[str] = field(default_factory=list)  # names that were replaced in it
    inside: tuple[str, ...] = ()  # the mail or .zip it came in
    known_kind: bool = True


def suffix(name: str) -> str:
    return PurePosixPath(name).suffix.lower()


def ignored(name: str) -> bool:
    """Files that programs leave behind, not the client."""
    return name.startswith((".", "~$")) or name.casefold() in _IGNORED


def decode(data: bytes) -> str:
    """The text of a file, or an error. Never a guess that would turn letters into others."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    # Western text has single accented letters. Longer runs mean another script (Arabic, Cyrillic)
    if not re.search(rb"[\x80-\xff]{3,}", data):
        try:
            return data.decode("cp1252")
        except UnicodeDecodeError:
            pass
    raise NotReadableError("its letters are stored in an old way", "Open it, and save it as UTF-8")


# ---------------- readers ----------------


def _text(data: bytes, name: str) -> Doc:
    text = decode(data)
    if suffix(name) in (".vtt", ".srt"):
        return Doc(name, *chats.transcript_blocks(text))
    if chats.is_chat(text):
        return Doc(name, *chats.chat_blocks(text))
    return Doc(name, text_blocks(text))


def _html(data: bytes, name: str) -> Doc:
    return _mail(mails.Mail(html=decode(data)), name)[0]


def _mail(mail: mails.Mail, name: str) -> list[Doc]:
    blocks, left_out = mails.mail_blocks(mail)
    docs = [Doc(name, blocks, left_out)]
    for inner, content in mail.files:
        inside = _mail(content, inner) if isinstance(content, mails.Mail) else read(inner, content)
        docs += [replace(d, inside=(name, *d.inside)) for d in inside]
    if not blocks and len(docs) == 1:
        raise NotReadableError("it has no text", "Open it, and type what matters into a text file")
    return docs if blocks or left_out else docs[1:]


def _zip(data: bytes, name: str) -> list[Doc]:
    docs = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        files = [i for i in z.infolist() if not i.is_dir() and "__MACOSX/" not in i.filename]
        if len(files) > MAX_FILES or sum(i.file_size for i in files) > MAX_BYTES:
            raise NotReadableError("it is too large", "Unpack it, and keep what matters")
        for i in sorted(files, key=lambda i: i.filename.casefold()):
            inner = PurePosixPath(i.filename).name
            if ignored(inner):
                continue
            if suffix(inner) == ".zip":
                docs.append(_unread(inner, "it is a .zip in a .zip", "Unpack it into this folder"))
            else:
                docs += read(inner, z.read(i))
    return [replace(d, inside=(name, *d.inside)) for d in docs]


_READERS = {
    ".md": _text, ".txt": _text, ".vtt": _text, ".srt": _text, ".html": _html, ".htm": _html,
    ".csv": lambda data, name: Doc(name, office.csv_blocks(decode(data))),
    ".tsv": lambda data, name: Doc(name, office.csv_blocks(decode(data))),
    ".eml": lambda data, name: _mail(mails.parse_eml(data), name),
    ".mht": lambda data, name: _mail(mails.parse_eml(data), name),
    ".msg": lambda data, name: _mail(mails.parse_msg(data), name),
    ".zip": _zip,
    ".docx": lambda data, name: Doc(name, office.docx_blocks(data, name)),
    ".docm": lambda data, name: Doc(name, office.docx_blocks(data, name)),
    ".xlsx": lambda data, name: Doc(name, office.xlsx_blocks(data, name)),
    ".xlsm": lambda data, name: Doc(name, office.xlsx_blocks(data, name)),
    ".pptx": lambda data, name: Doc(name, office.pptx_blocks(data, name)),
    ".pdf": lambda data, name: Doc(name, office.pdf_blocks(data, name)),
}  # fmt: skip


def _unread(name: str, reason: str, hint: str, what: str = "", known: bool = True) -> Doc:
    text = not_read(f"{what} {name}".strip() + (f", because {reason}" if reason else ""), hint)
    return Doc(name, [Block(text=text, whole=True, unread=True, file=name)], known_kind=known)


def _unknown(name: str) -> Doc:
    ext = suffix(name)
    for what, endings in _KINDS.items():
        if ext in endings:
            verb = "says" if what == "the sound recording" else "shows"
            return _unread(name, "", f"Type what it {verb} into {name}.txt", what, known=False)
    if ext in _SAVE_AS:
        return _unread(name, "", f"Open it, and save it as {_SAVE_AS[ext]}", known=False)
    if ext == ".ds":
        hint = "It is an exported Creator app, and belongs in the project's apps folder"
        return _unread(name, "", hint, known=False)
    return _unread(name, "", f"Type what matters in it into {name}.txt", known=False)


def _failed(name: str, data: bytes, exc: Exception) -> Doc:
    if isinstance(exc, NotReadableError):
        return _unread(name, exc.reason, exc.hint)
    log.info("cannot read a client file: %s", type(exc).__name__)
    if "decrypted" in str(exc) or type(exc).__name__ in ("FileNotDecryptedError", "WrongPasswordError"):  # fmt: skip
        return _unread(name, "it is locked with a password", "Save a copy without one")
    if (
        data.startswith(b"\xd0\xcf\x11\xe0") and suffix(name) != ".msg"
    ):  # an encrypted .docx or .xlsx, or an old .doc renamed
        return _unread(name, "it is locked with a password, or an old Office file with a new name",
                       "Open it, and save a copy without a password")  # fmt: skip
    return _unread(name, "it cannot be opened", "It may be damaged: ask for it again")


@lru_cache(maxsize=256)  # by content, in memory only. The files are still read every time
def _read(name: str, data: bytes) -> tuple[Doc, ...]:
    reader = _READERS.get(suffix(name))
    if reader is None:
        return (_unknown(name),)
    if len(data) > MAX_BYTES:
        return (_unread(name, "it is too large", "Keep only what matters"),)
    try:
        found = reader(data, name)
        docs = found if isinstance(found, list) else [found]
        if len(docs) == 1 and not docs[0].blocks and not docs[0].left_out:
            if suffix(name) == ".pdf":
                raise NotReadableError("it is a scan: there are only pictures in it", f"Type what matters in it into {name}.txt")  # fmt: skip
            raise NotReadableError("there is no text in it", "Ask what it was meant to say")
    except Exception as exc:  # noqa: BLE001 (one bad file must not hide the others, and it is named)
        docs = [_failed(name, data, exc)]
    return tuple(docs)


def read(name: str, data: bytes) -> list[Doc]:
    return list(_read(name, data))


# ---------------- the folder ----------------


def doc_id(doc: Doc, folder: str = "", people: list[str] | None = None) -> str:
    """From the file's name, without the names of people in a chat."""
    names = [PurePosixPath(n).stem for n in doc.inside] + [PurePosixPath(doc.name).stem]
    label = " ".join([*folder.split("/"), *names]).strip()
    if not doc.known_kind:
        label += f" {suffix(doc.name)}"
    if people and (hidden := chats.hide_names(label, people)) != label:
        mark = hashlib.sha256(label.encode()).hexdigest()[:4]
        label = f"{re.sub(r'person [0-9]+', '', hidden)} {mark}"
    return slugify(label)


@dataclass
class ClientFile:
    path: str  # below the requirements folder
    docs: list[Doc]
    typed_in: str | None = None  # not readable, but its content was typed into this file


def _attachments(docs: list[Doc]) -> set[str]:
    return {d.name.casefold() for d in docs}


def read_folder(root: Path) -> list[ClientFile]:
    paths = [
        p for p in root.rglob("*")
        if p.is_file() and not any(ignored(part) for part in p.relative_to(root).parts)
    ]  # fmt: skip
    paths.sort(key=lambda p: (p.relative_to(root).as_posix().casefold(), p.as_posix()))
    files = [
        ClientFile(p.relative_to(root).as_posix(), read(p.name, p.read_bytes())) for p in paths
    ]
    typed = {
        PurePosixPath(f.path).name.casefold(): f.path for f in files if suffix(f.path) in TYPED
    }
    beside = {f.path.casefold(): f.path for f in files if suffix(f.path) in TYPED}
    names = {PurePosixPath(f.path).name.casefold() for f in files}

    def typed_in(name: str, path: str | None = None) -> str | None:
        """The file somebody typed the content of `name` into: photo.jpg.txt. For pictures and
        recordings photo.txt will do. (notes.txt next to notes.doc is probably something else.)"""
        found = next((typed[n] for t in TYPED if (n := f"{name.casefold()}{t}") in typed), None)
        if found or path is None:
            return found
        stem = str(PurePosixPath(path).with_suffix("")).casefold()
        return next((beside[n] for t in TYPED if (n := f"{stem}{t}") in beside), None)

    for f in files:
        here = names | _attachments(f.docs)
        for n, d in enumerate(f.docs):
            # a chat names the files that were sent. They count once: here, or as the file itself
            is_file = len(d.blocks) == 1 and d.blocks[0].file == d.name
            kept = []
            for b in d.blocks:
                if b.unread and b.file and not is_file:
                    if b.file.casefold() in here or typed_in(b.file):
                        continue
                    if b.text == b.file:
                        b = b.model_copy(update={"text": _unknown(b.file).blocks[0].text, "whole": True})  # fmt: skip
                kept.append(b)
            f.docs[n] = replace(d, blocks=kept)
            if is_file and d.blocks[0].unread:
                media = not d.inside and any(suffix(f.path) in e for e in _KINDS.values())
                f.typed_in = typed_in(d.name, f.path if media else None)
                if f.typed_in:
                    f.docs[n] = replace(d, blocks=[])
    return files
