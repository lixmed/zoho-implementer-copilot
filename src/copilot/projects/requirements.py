"""Turn client requirement files into addressable units, the basis of traceability.

Every unit gets a stable id like ``kickoff-notes:12``. Plan items cite these ids, so
each item can be traced back to the exact sentence the client wrote.

Which files can be read is decided in copilot.projects.files. A file that can't be is a unit too
(``unread``): the plan has to say what happens with it, and nothing can be built from it.

Contact details (emails, phone numbers) are masked in unit text before anything is
shown to the LLM: they are never needed to design a CRM.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from pydantic import BaseModel

from copilot.orgs.registry import slugify
from copilot.projects import files
from copilot.projects.text import SENTENCE_SPLIT_RE, Block, mask_contacts, same

__all__ = ["Block", "FileUnits", "Unit", "blocks_to_units", "load_units", "mask_contacts",
           "read_blocks", "read_files", "requirements_hash"]  # fmt: skip


class Unit(BaseModel):
    id: str
    doc: str
    text: str
    section: str | None = None
    page: int | None = None
    unread: bool = False  # not a requirement: it names something nobody has read


@dataclass
class FileUnits:
    """What came out of one file. `project ingest` shows it, so nothing is dropped unseen."""

    path: str
    units: list[Unit] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)  # greetings, signatures, single words
    typed_in: str | None = None  # not readable, but its content was typed into this file


def read_blocks(path: Path) -> list[Block]:
    if files.suffix(path.name) not in files._READERS:
        raise ValueError(f"unsupported requirement file type: {path.name}")
    return [b for d in files.read(path.name, path.read_bytes()) for b in d.blocks]


def _nothing_below(blocks: list[Block], i: int) -> bool:
    """A heading with no text under it is all the client wrote about it."""
    after = blocks[i + 1] if i + 1 < len(blocks) else None
    return after is None or (after.is_heading and after.level <= blocks[i].level)


def _units(doc_id: str, blocks: list[Block]) -> tuple[list[tuple[Unit, bool]], list[str]]:
    """(unit, quoted from an older mail), and the single words that were left out."""
    units: list[tuple[Unit, bool]] = []
    left_out: list[str] = []
    section: str | None = None

    def add(text: str, b: Block) -> None:
        unit = Unit(id=f"{doc_id}:{len(units) + 1}", doc=doc_id, text=mask_contacts(text), page=b.page,
                    section=mask_contacts(b.section) if b.section else section, unread=b.unread)  # fmt: skip
        units.append((unit, b.quoted))

    i = 0
    while i < len(blocks):
        b = blocks[i]
        i += 1
        if b.is_heading:
            if _nothing_below(blocks, i - 1):
                add(b.text, b)
            section = mask_contacts(b.text)
        elif b.whole:
            add(b.text, b)
        elif b.bullet and len(b.text.split()) < 2:
            words = [b.text]  # a list of single words, e.g. the stages: one unit
            while i < len(blocks) and blocks[i].bullet and len(blocks[i].text.split()) < 2 \
                    and blocks[i].section == b.section:  # fmt: skip
                words.append(blocks[i].text)
                i += 1
            add(", ".join(words), b)
        else:
            for sentence in SENTENCE_SPLIT_RE.split(b.text):
                sentence = sentence.strip()
                if len(sentence.split()) < 2:  # stray fragments like "Thanks"
                    left_out += [sentence] if sentence else []
                    continue
                add(sentence, b)
    return units, left_out


def blocks_to_units(doc_id: str, blocks: list[Block]) -> list[Unit]:
    return [u for u, _ in _units(doc_id, blocks)[0]]


def read_files(requirements_dir: Path) -> list[FileUnits]:
    """The units of every file (sorted, so ids are stable).

    Always from the files. There used to be a .units.json cache, but it missed deleted files, and
    being an ordinary file it could say something else than the client did.
    """
    out: list[FileUnits] = []
    quoted: list[tuple[FileUnits, Unit]] = []
    seen: set[str] = set()
    for f in files.read_folder(requirements_dir):
        found = FileUnits(f.path, typed_in=f.typed_in)
        people = [p for d in f.docs for p in d.people]
        folder = "/".join(PurePosixPath(f.path).parts[:-1])
        for d in f.docs:
            base = doc_id = files.doc_id(d, folder, people)
            if doc_id in seen:
                base = doc_id = slugify(f"{base}{files.suffix(d.name)}")
            n = 1
            while doc_id in seen:
                n += 1
                doc_id = f"{base}-{n}"
            seen.add(doc_id)
            units, words = _units(doc_id, d.blocks)
            found.units += [u for u, _ in units]
            quoted += [(found, u) for u, q in units if q]
            found.left_out += [*d.left_out, *words]
        out.append(found)
    # a quoted mail that is also there itself, or quoted twice, counts once
    ids = {u.id for _, u in quoted}
    said = {same(u.text) for f in out for u in f.units if u.id not in ids}
    for f, u in quoted:
        if same(u.text) in said:
            f.units.remove(u)
        said.add(same(u.text))
    return out


def load_units(requirements_dir: Path) -> list[Unit]:
    return [u for f in read_files(requirements_dir) for u in f.units]


def requirements_hash(units: list[Unit]) -> str:
    """Hash of what the client asked for, as the planner sees it."""
    # `unread` came later: without it, plans approved before stay approved
    rows = [u.model_dump(exclude=None if u.unread else {"unread"}) for u in units]
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode("utf-8")).hexdigest()
