"""What the client gets: sign-off, test script and change request, in Word and in their language."""

import ast
import copy
import json
import re
from pathlib import Path

import docx
import human
import pytest

from copilot import cli
from copilot.mcp_server import server as mcp
from copilot.planner import client_docs, language, store, word
from copilot.planner import service as planner
from copilot.projects.office import docx_blocks
from copilot.projects.requirements import load_units
from copilot.projects.workspace import create_project

REQS = """- Agents must flag how hot a lead is.
- We need the temperature on every lead.
- Post hot leads to our Slack channel.
- Import the website listings every night.
- Which colours does it have?
- Keep the web form as it is.
- Thanks and see you on Monday.
"""
PLAN = {
    "summary": "Hot leads are flagged and posted to Slack.",
    "items": [
        {"kind": "field", "id": "P-001", "title": "Lead temperature", "rationale": "Agents see hot leads first",
         "sources": ["r:1", "r:2"], "estimate_minutes": 10, "module": "Leads", "field_label": "Lead Temperature",
         "api_name": "Lead_Temperature", "data_type": "picklist", "picklist_values": ["Hot", "Cold"],
         "acceptance_test": "Create a lead and pick Hot"},
        {"kind": "function", "id": "P-002", "title": "Post hot leads", "rationale": "Reads the field of P-001",
         "sources": ["r:3"], "estimate_minutes": 45, "name": "post_hot_lead", "category": "automation",
         "purpose": "post a message", "connections": ["slack_conn"]},
        {"kind": "connection", "id": "P-003", "title": "Slack connection", "rationale": "needed by P-002",
         "sources": ["r:3"], "estimate_minutes": 5, "service": "Slack", "connection_name": "Slack",
         "link_name": "slack_conn", "scopes": [{"scope": "chat:write", "reason": "post the message"}]},
    ],
    "questions": [{"id": "Q-001", "question": "Which colours do you want?", "why_it_matters": "The list shows them",
                   "options": ["Red and blue", "None"], "sources": ["r:5"]}],
    "tickets": [{"id": "T-001", "title": "Nightly listings", "description": "d", "estimate_hours": 6,
                 "acceptance_criteria": ["New listings are there in the morning"], "sources": ["r:4"]}],
    "out_of_scope": [{"unit_id": "r:6", "reason": "no change needed"},
                     {"unit_id": "r:7", "reason": "small talk", "nothing_asked": True}],
}  # fmt: skip
CHANGE = "- We also need feedback after each viewing.\n- Please drop Slack.\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "projects"))
    p = create_project("Acme", "Docs")
    (p.requirements_dir / "r.md").write_text(REQS, "utf-8")
    save(p)
    return p


def save(p, draft=None):
    out = planner.save(p, draft or PLAN, lambda: None)
    assert not out.get("errors"), out
    return out


def changed() -> dict:
    """The client drops Slack, wants a field for feedback and one more temperature."""
    d = copy.deepcopy(PLAN)
    d["items"] = [d["items"][0]]
    d["items"][0] |= {"picklist_values": ["Hot", "Warm", "Cold"], "rationale": "other words"}
    d["items"].append({"kind": "field", "id": "P-004", "title": "Viewing feedback", "rationale": "Learn from viewings",
                       "sources": ["r2:1"], "estimate_minutes": 20, "module": "Deals", "field_label": "Feedback",
                       "api_name": "Feedback", "data_type": "textarea"})  # fmt: skip
    d["questions"] = []
    d["out_of_scope"] += [{"unit_id": "r:3", "reason": "withdrawn by you"}, {"unit_id": "r:5", "reason": "answered"},
                          {"unit_id": "r2:2", "reason": "done with this change", "nothing_asked": True}]  # fmt: skip
    return d


def change(p, draft=None):
    human.approve(p, 1)
    (p.requirements_dir / "r2.md").write_text(CHANGE, "utf-8")
    save(p, draft or changed())


def signoff(p, **kw) -> str:
    return client_docs.render_signoff(store.load_plan(p), load_units(p.requirements_dir), "Acme", **kw)  # fmt: skip


def uat(p, **kw) -> str:
    return client_docs.render_uat_script(store.load_plan(p), load_units(p.requirements_dir), "Acme", **kw)  # fmt: skip


def part(md: str, title: str) -> str:
    return re.split(r"^## ", md, flags=re.M)[
        [s.partition("\n")[0] for s in re.split(r"^## ", md, flags=re.M)].index(title)
    ]


def run(*args) -> int:
    return cli.main(["plan", *args])


def file(p, name: str) -> Path:
    return p.exports_dir / name


# ---------------------------------------------------------------- what the documents say


def test_signoff_is_written_for_the_client(project):
    md = signoff(project)
    assert md.startswith("# Acme: what we will build\n")
    assert "r:1" not in md and "Zoho CRM" in md and "Zoho Books" not in md
    get = part(md, "What you asked for, and what you get")
    # two sentences about the same thing are shown together, and the thing once
    assert "> Agents must flag how hot a lead is.\n>\n> We need the temperature on every lead.\n" in get  # fmt: skip
    assert get.count("**Lead temperature** (P-001): Agents see hot leads first") == 1
    assert "Reads the field of “Lead temperature” (P-001)" in get  # an id alone says nothing
    assert "**Nightly listings** (T-001, custom development)" in get
    assert "To confirm: Which colours do you want?" in get
    assert "Slack connection" not in get
    needs = part(md, "What we need from you")
    assert "Slack" in needs and "post the message" in needs and "chat:write" not in needs


def test_signoff_questions_can_be_answered_on_paper(project):
    q = part(signoff(project), "Open questions")
    assert "1. Which colours do you want? (Q-001)" in q
    assert "The list shows them" in q and "Red and blue / None" in q and "Your answer: ______" in q


def test_signoff_leaves_out_small_talk(project):
    md = signoff(project)
    assert "> Keep the web form as it is.\n\n- no change needed" in part(md, "Not included")
    assert "Monday" not in md and "Approved by (client): ____" in part(md, "Sign-off")


def test_a_plan_without_crm_does_not_speak_of_crm(project):
    d = copy.deepcopy(PLAN)
    d["items"] = [{"kind": "app_field", "id": "P-001", "title": "Deal on invoices", "rationale": "x", "app": "books",
                   "sources": ["r:1", "r:2", "r:3"], "estimate_minutes": 5, "where": "invoice", "label": "Deal",
                   "data_type": "string"}]  # fmt: skip
    save(project, d)
    md = signoff(project)
    assert "Zoho Books" in md and "CRM" not in md


def test_the_test_script_is_a_form(project):
    md = uat(project)
    assert "> Agents must flag how hot a lead is.\n>\n> We need the temperature on every lead.\n" in md  # fmt: skip
    rows = {
        c[1].strip(): c[2].strip() for c in (x.split("|") for x in md.splitlines()) if len(c) == 6
    }
    assert rows["P-001"] == "Create a lead and pick Hot"
    assert rows["P-002"] == "We will show you this one: Post hot leads"
    assert rows["T-001"] == "New listings are there in the morning"
    assert "P-003" not in rows and "Which colours" not in md  # not theirs to test, not built yet
    assert "Tested by: ____" in md and "- [ ] Everything works" in md


def test_nothing_to_test_yet(project):
    d = copy.deepcopy(PLAN)
    d |= {"items": [], "tickets": []}
    d["out_of_scope"] = [{"unit_id": u, "reason": "later"} for u in ("r:1-4", "r:6-7")]
    save(project, d)
    assert "Nothing to test yet." in uat(project) and "Tested by" not in uat(project)


def test_export_tells_the_implementer_about_missing_tests(project, capsys):
    assert run("export", project.slug, "uat") == 0
    out = capsys.readouterr().out
    assert "P-002" in out and "no acceptance test" in out and "P-001" not in out


def test_change_request_says_what_and_why(project, capsys):
    change(project)
    assert run("diff", project.slug) == 0
    md = file(project, "change-request-v1-to-v2.md").read_text("utf-8")
    assert md in capsys.readouterr().out
    assert "# Acme: change request" in md and "compared with what was approved on 20" in md
    new = part(md, "New")
    assert "**Viewing feedback** (P-004, 0.3 h): Learn from viewings" in new
    assert "> We also need feedback after each viewing." in new
    gone = part(md, "No longer included")
    assert "**Post hot leads** (P-002, 0.8 h): withdrawn by you" in gone
    assert "**Lead temperature** (P-001, no change)" in part(md, "Changed")
    assert "options: added Warm" in part(md, "Changed") and "other words" not in md
    assert "Which colours do you want?" in part(md, "Answered, or no longer needed")
    assert "0.5 h less" in md  # 20 minutes more, 50 less
    assert "Approved by (client): ____" in md


def test_other_words_are_no_change(project):
    d = copy.deepcopy(PLAN)
    d["items"][0] |= {"rationale": "other words", "acceptance_test": "another test"}
    save(project, d)
    assert run("diff", project.slug) == 0
    md = file(project, "change-request-v1-to-v2.md").read_text("utf-8")
    assert "Nothing that gets built changes." in md and "## Changed" not in md


# ---------------------------------------------------------------- Word


def test_word_files_hold_the_same(project):
    assert run("export", project.slug, "signoff", "uat") == 0
    d = docx.Document(file(project, "signoff-v1.docx"))
    styles = {p.text: p.style.name for p in d.paragraphs}
    assert styles["Acme: what we will build"] == "Title"
    assert styles["Open questions"] == "Heading 1"
    assert styles["Agents must flag how hot a lead is."] == "Quote"
    item = next(p for p in d.paragraphs if p.text.startswith("Lead temperature (P-001)"))
    assert item.style.name == "List Bullet" and item.runs[0].bold and not item.runs[1].bold
    assert not any("**" in p.text or p.text.startswith(("#", ">", "- ")) for p in d.paragraphs)
    signatures = [p for p in d.paragraphs if p.text.startswith("Approved by")]
    assert [bool(p.paragraph_format.keep_with_next) for p in signatures] == [True, False]

    form = docx.Document(file(project, "uat-v1.docx"))
    header, row = form.tables[0].rows[:2]
    assert [c.text for c in header.cells] == ["Ref.", "What to try", "Works?", "Remarks"]
    assert row.cells[1].text == "Create a lead and pick Hot" and row.cells[3].text == ""
    assert row.cells[3].width > row.cells[2].width  # room to write
    assert any(p.text == "☐ Everything works" for p in form.paragraphs)
    # and this tool can read it, should the client send it back
    text = "\n".join(b.text for b in docx_blocks(file(project, "uat-v1.docx").read_bytes(), "x"))
    assert "Create a lead and pick Hot" in text


def test_word_files_do_not_show_how_they_were_made(project):
    run("export", project.slug, "signoff")
    d = docx.Document(file(project, "signoff-v1.docx"))
    c = d.core_properties
    assert c.title == "Acme: what we will build"
    assert "python" not in f"{c.author} {c.comments} {c.title} {c.last_modified_by}".lower()
    footer = d.sections[0].footer._element.xml
    assert "NUMPAGES" in footer and "acme/docs, plan v1" in footer


def test_a_word_file_somebody_changed_is_kept(project, capsys):
    run("export", project.slug, "signoff")
    path = file(project, "signoff-v1.docx")
    d = docx.Document(path)
    d.add_paragraph("Price: 900 EUR")
    d.core_properties.last_modified_by = "Sam"
    d.save(path)
    before = path.read_bytes()
    capsys.readouterr()
    assert run("export", project.slug, "signoff") == 0
    assert path.read_bytes() == before
    assert "signoff-v1 (2).docx" in capsys.readouterr().out
    run("export", project.slug, "signoff")  # nobody changed the second one
    assert not file(project, "signoff-v1 (3).docx").exists()


def test_a_word_file_that_is_open_somewhere(project, monkeypatch, capsys):
    def locked(*_):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(word, "_save", locked)
    assert run("export", project.slug, "signoff") == 1
    assert "Close signoff-v1.docx" in capsys.readouterr().err


def test_own_letterhead(project):
    t = docx.Document()
    t.sections[0].header.paragraphs[0].text = "Sam's Zoho Studio"
    t.add_paragraph("This is a template")
    t.save(project.path.parent.parent / "template.docx")
    run("export", project.slug, "signoff")
    d = docx.Document(file(project, "signoff-v1.docx"))
    assert d.sections[0].header.paragraphs[0].text == "Sam's Zoho Studio"
    assert "This is a template" not in [p.text for p in d.paragraphs]
    assert "NUMPAGES" not in d.sections[0].footer._element.xml  # their footer is theirs


def test_text_that_looks_like_formatting(tmp_path):
    md = "# T\n\n> 3 * 4 _is_ 12, a_b_c\n\n| **A** | B |\n|---|---|\n| x \\| y | `Leads.Name` |\n"
    word.write_docx(md, tmp_path / "x.docx")
    d = docx.Document(tmp_path / "x.docx")
    assert "3 * 4 _is_ 12, a_b_c" in [p.text for p in d.paragraphs]
    assert [c.text for c in d.tables[0].rows[1].cells] == ["x | y", "Leads.Name"]
    assert d.tables[0].rows[0].cells[0].text == "A"  # bold in a bold row


# ---------------------------------------------------------------- the client's language


def arabic(p, lang="ar") -> dict:
    """What an agent does: get the texts, translate them, save them."""
    todo = mcp.get_client_texts(p.slug, lang)["data"]["texts"]
    return mcp.save_client_texts(p.slug, lang, {k: f"ترجمة {k}" for k in todo})


def direction(paragraph) -> str:
    return "rtl" if "<w:bidi/>" in paragraph._p.xml else "ltr"


def test_a_document_is_never_half_translated(project, capsys):
    assert run("export", project.slug, "signoff", "--lang", "ar") == 1
    err = capsys.readouterr().err
    assert "client_documents" in err and "Hot leads are flagged" in err
    assert not list(project.exports_dir.iterdir())


def test_arabic_documents(project):
    out = arabic(project)
    assert out["left"] == 0 and "--lang ar" in out["next_step"]
    assert run("export", project.slug, "signoff", "uat", "--lang", "ar") == 0
    d = docx.Document(file(project, "signoff-v1.ar.docx"))
    title = d.paragraphs[0]
    assert title.text == "Acme: ما سننفّذه" and direction(title) == "rtl"
    assert "<w:rtl/>" in title.runs[0]._r.xml
    quote = next(p for p in d.paragraphs if p.text.startswith("Agents must flag"))
    assert direction(quote) == "ltr"  # the client wrote this one in English
    form = docx.Document(file(project, "uat-v1.ar.docx"))
    assert "w:bidiVisual" in form.tables[0]._tbl.xml
    # nothing of ours is left in English, apart from names
    ours = [p.text for p in d.paragraphs if direction(p) == "rtl"]
    assert not re.search(r"\b(what|you|the|by|date|open)\b", " ".join(ours), re.I)


def test_a_plan_in_arabic_gives_arabic_documents(project):
    d = copy.deepcopy(PLAN)
    text = json.dumps(d)
    for old in ("Hot leads are flagged and posted to Slack.", "Lead temperature", "Agents see hot leads first",
                "Create a lead and pick Hot", "Post hot leads", "Reads the field of P-001", "Slack connection",
                "needed by P-002", "post the message", "Which colours do you want?", "The list shows them",
                "Red and blue", "None", "Nightly listings", "New listings are there in the morning",
                "no change needed"):  # fmt: skip
        assert f'"{old}"' in text, old
        text = text.replace(f'"{old}"', '"نص عربي عن Zoho CRM"')
    save(project, json.loads(text))
    assert run("export", project.slug, "signoff") == 0
    assert "# Acme: ما سننفّذه" in file(project, "signoff-v2.md").read_text("utf-8")
    assert run("export", project.slug, "signoff", "--lang", "en") == 1  # and English needs English


def test_only_new_texts_have_to_be_translated(project):
    arabic(project)
    change(project)
    todo = mcp.get_client_texts(project.slug, "ar")["data"]["texts"]
    assert "Viewing feedback" in todo.values() and "Lead temperature" not in todo.values()
    arabic(project)
    assert run("diff", project.slug, "--lang", "ar") == 0
    assert "طلب تغيير" in file(project, "change-request-v1-to-v2.ar.md").read_text("utf-8")


def test_translations_are_checked(project):
    d = copy.deepcopy(PLAN)
    d["items"][0]["acceptance_test"] = "Wait 30 minutes and look at P-001"
    save(project, d)
    todo = mcp.get_client_texts(project.slug, "ar")["data"]["texts"]
    key = next(k for k, v in todo.items() if v.startswith("Wait 30"))
    out = mcp.save_client_texts(project.slug, "ar", {key: "انتظر", "nope": "x"})
    assert out["unknown"] == ["nope"] and out["left"] == len(todo) - 1
    assert any("30" in c and "P-001" in c for c in out["check"])
    out = mcp.save_client_texts(project.slug, "ar", {key: "انتظر ٣٠ دقيقة ثم افتح P-001"})
    assert out["check"] == []  # Arabic digits are fine
    assert mcp.save_client_texts(project.slug, "ar", {key: "  "})["unknown"] == [key]


def test_a_language_without_our_sentences(project):
    with pytest.raises(ValueError, match="ar, en"):
        mcp.get_client_texts(project.slug, "fr")


def test_which_language_a_text_is():
    f = language.language_of
    assert f("اربط Zoho Books مع Zoho CRM عبر Webhook") == "ar"
    assert f('The field "الحالة" is renamed to something else') == "en"
    assert f("12 >= 0") is None and f("") is None


def test_every_sentence_of_ours_has_an_arabic_one():
    said = set(client_docs.PARTS.values())
    for n in ast.walk(ast.parse(Path(client_docs.__file__).read_text("utf-8"))):
        if isinstance(n, ast.Call) and ast.unparse(n.func) == "say":
            assert isinstance(n.args[0], ast.Constant) or ast.unparse(n.args[0]) == "PARTS[name]"
            said.add(
                getattr(n.args[0], "value", "name")
                if isinstance(n.args[0], ast.Constant)
                else "name"
            )
    assert said and not said - set(language.ARABIC), said - set(language.ARABIC)
    assert not set(language.ARABIC) - said, "not used any more"
    for en, ar in language.ARABIC.items():
        assert sorted(re.findall(r"\{\w+\}", en)) == sorted(re.findall(r"\{\w+\}", ar)), en
