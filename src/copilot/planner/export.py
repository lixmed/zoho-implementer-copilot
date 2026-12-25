"""Writes the documents of a project into its exports folder: Markdown, and the same as a Word file.

What goes to the client is in the plan's language, or in another one once the agent has translated
the plan's texts. A document is never half translated: if a text is missing, nothing is written.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from copilot.apps import creator_file, golive
from copilot.planner import store, word
from copilot.planner.click_list import render_click_list
from copilot.planner.client_docs import (
    render_change_request,
    render_signoff,
    render_uat_script,
    untested,
)
from copilot.planner.language import (
    LANGUAGES,
    Say,
    language_of,
    load_texts,
    lost,
    save_texts,
)
from copilot.planner.schema import Plan
from copilot.projects.requirements import load_units
from copilot.projects.workspace import Project

FOR_CLIENT = {"signoff": render_signoff, "uat": render_uat_script}
FOR_YOU = {"steps": False, "live": True}  # click lists, in English like the menus they name


class NotTranslatedError(ValueError):
    pass


@dataclass
class Exported:
    files: list[Path] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    text: str = ""  # the last document, as Markdown


def _template(project: Project) -> Path | None:
    """The implementer's own letterhead, for this project, this client or all of them."""
    folders = (project.path, project.path.parent, project.path.parent.parent)
    return next((t for f in folders if (t := f / "template.docx").exists()), None)


def write_word(project: Project, name: str, md: str, footer: str, out: Exported, lang: str = "en") -> None:  # fmt: skip
    wanted = project.exports_dir / f"{name}.docx"
    file = word.free_path(wanted)
    word.write_docx(md, file, lang, _template(project), footer)
    out.files.append(file)
    out.text = md
    if file != wanted:
        out.notes.append(f"Somebody has changed {wanted.name}, so it was kept. The new one is {file.name}.")  # fmt: skip


def _write(project: Project, plan: Plan, name: str, md: str, lang: str, out: Exported) -> None:
    if lang != (language_of(plan.summary) or lang):  # not the plan's own language
        name += f".{lang}"
    path = project.exports_dir / f"{name}.md"
    path.write_text(md, encoding="utf-8")
    write_word(project, name, md, f"{project.slug}, plan v{plan.version}", out, lang)
    out.files.append(path)


def _say(project: Project, plan: Plan, lang: str | None) -> Say:
    lang = lang or language_of(plan.summary) or "en"
    return Say(lang, load_texts(project, lang) if lang in LANGUAGES else None)


def _complete(project: Project, say: Say) -> None:
    if n := len(say.missing):
        name = LANGUAGES[say.lang]
        raise NotTranslatedError(
            f"{n} text(s) of the plan are not in {name} yet, for example: {say.missing[0]}\n"
            f"Ask your agent: use the client_documents prompt for {project.slug} in {name}. Then run this again."
        )  # fmt: skip


def export(project: Project, kinds: list[str], version: int | None = None, lang: str | None = None) -> Exported:  # fmt: skip
    plan = store.load_plan(project, version)
    units = load_units(project.requirements_dir)
    say, out = _say(project, plan, lang), Exported()
    texts = {k: FOR_CLIENT[k](plan, units, project.info.client, say) for k in kinds if k in FOR_CLIENT}  # fmt: skip
    _complete(project, say)
    for kind, md in texts.items():
        _write(project, plan, f"{kind}-v{plan.version}", md, say.lang, out)
    if "live" in kinds:
        golive.write_code(project, plan)
    if set(kinds) & set(FOR_YOU):
        out.files += [f for live in (False, True) if not live or "live" in kinds for f in creator_file.save(project, plan, live)]  # fmt: skip
    for kind in [k for k in kinds if k in FOR_YOU]:
        name = f"{kind}-v{plan.version}"
        md = render_click_list(project, plan, FOR_YOU[kind])
        (project.exports_dir / f"{name}.md").write_text(md, encoding="utf-8")
        write_word(project, name, md, f"{project.slug}, plan v{plan.version}", out)
        out.files.append(project.exports_dir / f"{name}.md")
    if say.lang != "en" and set(kinds) & set(FOR_YOU):
        out.notes.append("The click lists are in English, like the menus in Zoho they name.")
    if store.approved_version(project) != plan.version and set(kinds) & set(FOR_YOU):
        out.notes.append(f"Plan v{plan.version} is not approved. Build nothing from this list yet.")
    if "uat" in kinds and (ids := untested(plan)):
        out.notes.append(f"{', '.join(ids)}: no acceptance test. The test script says that you will show it to the client.")  # fmt: skip
    return out


def _change_request(project: Project, old: Plan, new: Plan, say: Say) -> str:
    agreed = None
    if store.last_signed_version(project) == old.version:
        agreed = next(a.approved_at for a in reversed(store.load_approvals(project).approvals) if a.version == old.version)  # fmt: skip
    return render_change_request(old, new, load_units(project.requirements_dir), project.info.client, say, agreed)  # fmt: skip


def change_request(project: Project, old: Plan, new: Plan, lang: str | None = None) -> Exported:
    say, out = _say(project, new, lang), Exported()
    md = _change_request(project, old, new, say)
    _complete(project, say)
    _write(project, new, f"change-request-v{old.version}-to-v{new.version}", md, say.lang, out)
    return out


# ---------------------------------------------------------------- translating, by the agent


def _key(text: str) -> str:
    return "t-" + hashlib.sha256(text.encode()).hexdigest()[:8]


def _texts(project: Project, lang: str) -> Say:
    """Every text of the plan a document in this language would show."""
    newest = store.load_plan(project)
    say = Say(lang, load_texts(project, lang) if lang in LANGUAGES else None)
    units = load_units(project.requirements_dir)
    signed = store.last_signed_version(project)
    plans = [newest]
    if signed and signed != newest.version:
        plans.append(store.load_plan(project, signed))
        _change_request(project, plans[1], newest, say)
    for plan in plans:
        for render in FOR_CLIENT.values():
            render(plan, units, project.info.client, say)
    return say


def texts_to_translate(project: Project, lang: str) -> dict[str, str]:
    return {_key(t): t for t in _texts(project, lang).missing}


def save_translations(project: Project, lang: str, texts: dict[str, str]) -> dict:
    known = {_key(t): t for t in _texts(project, lang).used}
    good = {known[k]: v.strip() for k, v in texts.items() if k in known and v.strip()}
    save_texts(project, lang, good)
    left = texts_to_translate(project, lang)
    check = [f"{_key(source)}: {', '.join(gone)} is not in the translation"
             for source, text in good.items() if (gone := lost(source, text))]  # fmt: skip
    return {
        "saved": len(good), "left": len(left),
        "unknown": [k for k in texts if k not in known or not texts[k].strip()], "check": check,
        "next_step": f"Human writes the documents with: copilot plan export {project.slug} signoff uat --lang {lang}, "
        "and reads them before the client does" if not left else "get_client_texts gives the rest",
    }  # fmt: skip
