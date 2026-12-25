"""The files clients really send. Each one is read, or named as not read: never skipped silently."""

import asyncio
import csv
import io
import os
import struct
import zipfile
from datetime import date, datetime
from email.message import EmailMessage

import docx
import openpyxl
import pytest
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from ole import compound
from pypdf import PdfWriter
from pypdf.generic import NameObject, StreamObject
from test_requirements import minimal_pdf

from copilot import cli
from copilot.mcp_server import server as mcp
from copilot.planner import scope, store
from copilot.planner.client_docs import render_signoff
from copilot.planner.schema import PlanDraft
from copilot.planner.validate import OrgMetadata
from copilot.projects.requirements import load_units, requirements_hash
from copilot.projects.workspace import create_project

ANDROID = """12/20/26, 10:03 AM - Messages and calls are end-to-end encrypted. Only people in this chat can read them.
12/20/26, 10:03\u202fAM - Karim Nile: Good morning
12/20/26, 10:04 AM - Karim Nile: When a deal is won we want the invoice made in Books.
Also the customer, if he is new.
12/20/26, 10:05 AM - Implementer: Sure Karim, with the products from the deal?
12/20/26, 10:06 AM - Karim Nile: Yes
12/20/26, 10:07 AM - Karim Nile: PTT-20261220-WA0003.opus (file attached)
12/20/26, 10:08 AM - Karim Nile: <Media omitted>
12/20/26, 10:09 AM - Implementer: ok
"""  # fmt: skip
IPHONE = """[20/12/2026, 10:03:22] Karim Nile: \u200eMessages and calls are end-to-end encrypted.
[20/12/2026, 10:04:01] Karim Nile: We want a warning when an item runs low.
\u200e[20/12/2026, 10:05:10] Karim Nile: \u200eimage omitted
\u200e[20/12/2026, 10:05:12] Karim Nile: \u200e<attached: 00000003-PHOTO-2026-12-20-10-05-12.jpg>
"""
ARABIC = """\u0662\u0660\u200f/\u0661\u0662\u200f/\u0662\u0660\u0662\u0666\u060c \u0661\u0660:\u0660\u0663 \u0635 - كريم النيل: السلام عليكم
\u0662\u0660\u200f/\u0661\u0662\u200f/\u0662\u0660\u0662\u0666\u060c \u0661\u0660:\u0660\u0664 \u0635 - كريم النيل: نريد إنشاء الفاتورة تلقائيا عند فوز الصفقة
"""  # fmt: skip


def texts(folder) -> list[str]:
    return [u.text for u in load_units(folder)]


def unread(folder) -> dict[str, str]:
    return {u.id: u.text for u in load_units(folder) if u.unread}


def mail(subject="New fields", text=None, html=None) -> EmailMessage:
    m = EmailMessage()
    m["Subject"], m["From"] = subject, "Karim Nile <karim@nile.example>"
    if text is not None:
        m.set_content(text)
        if html:
            m.add_alternative(html, subtype="html")
    else:
        m.set_content(html, subtype="html")
    return m


def word(*build) -> bytes:
    d, out = docx.Document(), io.BytesIO()
    for f in build:
        f(d)
    d.save(out)
    return out.getvalue()


def excel(**sheets) -> bytes:
    wb, out = openpyxl.Workbook(), io.BytesIO()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    wb.save(out)
    return out.getvalue()


# ---------------------------------------------------------------- nothing is skipped silently


def test_every_file_is_read_or_named(tmp_path):
    (tmp_path / "notes.txt").write_text("Two words here.", "utf-8")
    for name in ("whiteboard.jpg", "voice-note.opus", "notes.one", "old.doc", "process.pptx", "demo.mp4", "noext"):  # fmt: skip
        (tmp_path / name).write_bytes(b"x")
    (tmp_path / "~$notes.docx").write_bytes(b"x")  # Word's own lock file
    (tmp_path / "Thumbs.db").write_bytes(b"x")
    (tmp_path / "older").mkdir()
    (tmp_path / "older" / "mail.txt").write_text("Remember the discount rule.", "utf-8")
    found = unread(tmp_path)
    assert set(found) == {"whiteboard-jpg:1", "voice-note-opus:1", "notes-one:1", "old-doc:1", "process:1",
                          "demo-mp4:1", "noext:1"}  # fmt: skip
    assert "picture" in found["whiteboard-jpg:1"] and "whiteboard.jpg.txt" in found["whiteboard-jpg:1"]  # fmt: skip
    assert "sound" in found["voice-note-opus:1"] and ".docx" in found["old-doc:1"]
    assert "Two words here." in texts(tmp_path)
    assert "Remember the discount rule." in texts(tmp_path)  # a folder inside the folder


def test_typed_in_notes_stand_for_a_file_that_cannot_be_read(tmp_path):
    (tmp_path / "voice-note.opus").write_bytes(b"x")
    (tmp_path / "board.jpg").write_bytes(b"x")
    (tmp_path / "voice-note.opus.txt").write_text("He wants a weekly stock report.", "utf-8")
    (tmp_path / "board.md").write_text("- Three stages: new, won, lost", "utf-8")
    assert unread(tmp_path) == {}
    assert "He wants a weekly stock report." in texts(tmp_path)


def test_a_broken_or_locked_file_does_not_stop_the_others(tmp_path):
    for name in ("a.docx", "b.pdf", "c.xlsx", "d.zip"):
        (tmp_path / name).write_bytes(b"this is not what the name says")
    w = PdfWriter()
    w.add_blank_page(200, 200)
    w.encrypt("secret")
    w.write(tmp_path / "locked.pdf")
    (tmp_path / "e.txt").write_text("This one is fine.", "utf-8")
    assert "This one is fine." in texts(tmp_path)
    assert set(unread(tmp_path)) == {"a:1", "b:1", "c:1", "d:1", "locked:1"}
    assert "password" in unread(tmp_path)["locked:1"]


def test_an_empty_file_is_named(tmp_path):
    (tmp_path / "empty.txt").write_text("", "utf-8")
    w = PdfWriter()
    w.add_blank_page(200, 200)
    w.write(tmp_path / "scan.pdf")
    found = unread(tmp_path)
    assert "no text" in found["empty:1"] and "scan" in found["scan:1"]


def test_pages_without_text_are_named(tmp_path):
    from pypdf import PdfReader

    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(minimal_pdf("Track every viewing."))))
    drawn = w.add_blank_page(200, 200)
    stream = StreamObject()
    stream.set_data(b"0 0 100 100 re f")  # a drawing, like the page of a scanned contract
    drawn[NameObject("/Contents")] = w._add_object(stream)
    w.add_blank_page(200, 200)  # nothing on it: nothing to report
    w.write(tmp_path / "offer.pdf")
    assert texts(tmp_path)[0] == "Track every viewing."
    assert "page 2 of" in unread(tmp_path)["offer:2"]


def test_text_that_is_not_utf8(tmp_path):
    (tmp_path / "ansi.txt").write_bytes("The café needs its own price list.".encode("cp1252"))
    (tmp_path / "arabic-ansi.txt").write_bytes("نريد إنشاء الفاتورة تلقائيا".encode("cp1256"))
    (tmp_path / "wide.txt").write_bytes("The offer needs a date.".encode("utf-16"))
    assert "The café needs its own price list." in texts(tmp_path)
    assert "The offer needs a date." in texts(tmp_path)
    assert "UTF-8" in unread(tmp_path)["arabic-ansi:1"]  # never guessed into other letters


# ---------------------------------------------------------------- chats


def test_whatsapp_messages_become_units_without_names(tmp_path):
    (tmp_path / "chat.txt").write_text(ANDROID, "utf-8")
    units = load_units(tmp_path)
    assert [u.text for u in units] == [
        "When a deal is won we want the invoice made in Books.",
        "Also the customer, if he is new.",
        "Sure person 1, with the products from the deal?",
        'Yes (answer to: "Sure person 1, with the products from the deal?")',
        "[Not read: the sound recording PTT-20261220-WA0003.opus. Type what it says into PTT-20261220-WA0003.opus.txt]",
        "[Not read: a file or picture that the exported chat leaves out (12/20/26). Export the chat with media, or type what matters into a text file]",
    ]  # fmt: skip
    assert units[0].section == "person 1, 12/20/26" and units[2].section == "person 2, 12/20/26"
    assert [u.unread for u in units] == [False] * 4 + [True] * 2
    assert "Karim" not in str(units) and "Nile" not in str(units)


def test_whatsapp_from_an_iphone_and_in_arabic(tmp_path):
    (tmp_path / "iphone.txt").write_text(IPHONE, "utf-8")
    (tmp_path / "محادثة واتساب مع كريم.txt").write_text(ARABIC, "utf-8")
    found = texts(tmp_path)
    assert "We want a warning when an item runs low." in found
    assert "نريد إنشاء الفاتورة تلقائيا عند فوز الصفقة" in found
    assert len(found) == 4 and len(unread(tmp_path)) == 2  # the picture, twice
    assert "كريم" not in str(load_units(tmp_path)) and "سلام" not in str(found)


def test_a_chat_exported_with_its_media(tmp_path):
    with zipfile.ZipFile(tmp_path / "WhatsApp Chat - Karim.zip", "w") as z:
        z.writestr("_chat.txt", "[20/12/2026, 10:04:01] Karim: Please see the list.\n"
                   "[20/12/2026, 10:05:12] Karim: \u200e<attached: 00000003-list.docx>\n"
                   "[20/12/2026, 10:06:12] Karim: \u200e<attached: 00000004-AUDIO.opus>\n")  # fmt: skip
        z.writestr("00000003-list.docx", word(lambda d: d.add_paragraph("Stock needs a minimum.")))
        z.writestr("00000004-AUDIO.opus", b"x")
    assert "Stock needs a minimum." in texts(tmp_path)
    assert len(unread(tmp_path)) == 1  # the voice message once, not again for the chat's line


def test_ordinary_notes_are_not_taken_for_a_chat(tmp_path):
    (tmp_path / "n.txt").write_text("12/20/26 - kickoff\nClient: wants invoices.\n", "utf-8")
    assert texts(tmp_path) == ["12/20/26 - kickoff Client: wants invoices."]


@pytest.mark.parametrize("line", ["<v {who}>{text}</v>", "{who}: {text}"])  # Teams, Zoom
def test_meeting_transcript(tmp_path, line):
    said = [("Karim Nile", "We need the stock"), ("Karim Nile", "in CRM. Every hour is fine."),
            ("Mona Said", "And the prices too.")]  # fmt: skip
    cues = [f"{n}\n00:00:0{n}.000 --> 00:00:0{n + 1}.000\n{line.format(who=w, text=t)}\n" for n, (w, t) in enumerate(said, 1)]  # fmt: skip
    (tmp_path / "call.vtt").write_text("WEBVTT\n\n" + "\n".join(cues), "utf-8")
    assert [(u.section, u.text) for u in load_units(tmp_path)] == [
        ("person 1", "We need the stock in CRM."), ("person 1", "Every hour is fine."),
        ("person 2", "And the prices too.")]  # fmt: skip


def test_names_that_are_also_words_stay_in_the_text(tmp_path):
    chat = "20/12/2026, 10:04 - Mark Sales: Mark the deal as won when sales gets the money.\n20/12/2026, 10:05 - Rana Adel: Rana will ask adel about the discount.\n"  # fmt: skip
    (tmp_path / "WhatsApp Chat with Rana Adel.txt").write_text(chat, "utf-8")
    units = load_units(tmp_path)
    assert units[0].text == "Mark the deal as won when sales gets the money."
    assert units[1].text == "person 2 will ask adel about the discount."
    assert "rana" not in units[0].id  # the file is named after the client


# ---------------------------------------------------------------- mails


HTML = """<html><head><style>p {color: red}</style></head><body><p>Hello,</p>
<p>Please add <b>Payment terms</b> to accounts.</p><ul><li>It has 30 days</li><li>And 60 days</li></ul>
<div class="gmail_signature">Karim Nile, Sales manager</div></body></html>"""


def test_a_mail_that_is_only_html(tmp_path):
    (tmp_path / "m.eml").write_bytes(mail(html=HTML).as_bytes())
    assert texts(tmp_path) == ["Please add Payment terms to accounts.", "It has 30 days", "And 60 days"]  # fmt: skip


def test_files_attached_to_a_mail(tmp_path):
    m = mail(text="See the files.\n")
    m.add_attachment(word(lambda d: d.add_paragraph("Insurance number is required.")), maintype="application",
                     subtype="octet-stream", filename="people fields.docx")  # fmt: skip
    m.add_attachment(b"x", maintype="audio", subtype="ogg", filename="call.ogg")
    inner = mail("Older", text="Vendors need a rating.\n")
    m.add_attachment(inner)
    (tmp_path / "m.eml").write_bytes(m.as_bytes())
    units = load_units(tmp_path)
    assert {"m-people-fields:1": "Insurance number is required."}.items() <= {
        u.id: u.text for u in units
    }.items()
    assert "Vendors need a rating." in texts(tmp_path)
    assert [t for t in unread(tmp_path).values() if "call.ogg" in t]


def test_pictures_in_the_text_of_a_mail(tmp_path):
    m = mail(text="See below.\n", html='<p>See below. <img src="cid:a"></p>')
    part = m.get_payload()[1]
    part.add_related(b"x" * 40_000, "image", "png", cid="<a>", filename="screenshot.png")
    part.add_related(b"x" * 900, "image", "png", cid="<b>", filename="logo.png")
    (tmp_path / "m.eml").write_bytes(m.as_bytes())
    assert len(unread(tmp_path)) == 1 and "screenshot.png" in str(unread(tmp_path))


def outlook(subject, body, files=(), sent="2026-12-21", header=32, codepage=None):
    """A mail as classic Outlook saves it (.msg), written from Microsoft's description of the format."""
    ticks = int((datetime.fromisoformat(sent) - datetime(1601, 1, 1)).total_seconds()) * 10_000_000  # fmt: skip
    props = struct.pack("<HHIQ", 0x40, 0x39, 6, ticks)
    if codepage:
        props += struct.pack("<HHIQ", 3, 0x3FFD, 6, codepage)
        tree = {"__substg1.0_0037001E": subject.encode(f"cp{codepage}"), "__substg1.0_1000001E": body.encode(f"cp{codepage}")}  # fmt: skip
    else:
        tree = {"__substg1.0_0037001F": subject.encode("utf-16-le"), "__substg1.0_1000001F": body.encode("utf-16-le")}  # fmt: skip
    tree["__properties_version1.0"] = b"\0" * header + props
    for n, (name, content, shown) in enumerate(files):
        kind = "3701000D" if isinstance(content, dict) else "37010102"
        tree[f"__attach_version1.0_#{n:08X}"] = {
            "__substg1.0_3707001F": name.encode("utf-16-le"), f"__substg1.0_{kind}": content,
            **({"__substg1.0_3712001F": "image001".encode("utf-16-le")} if shown else {}),
        }  # fmt: skip
    return tree


def test_a_mail_saved_by_outlook(tmp_path):
    inner = outlook("Older", "Vendors need a rating.\r\n", header=24)
    fields = word(lambda d: d.add_paragraph("Insurance number is required."))
    tree = outlook("New fields", "Hi team,\r\nPlease add الرقم الضريبي to accounts.\r\n\r\nBest regards,\r\nKarim\r\n",
                   [("people.docx", fields, False), ("Older", inner, False), ("screen.png", b"x" * 40_000, True)])  # fmt: skip
    (tmp_path / "m.msg").write_bytes(compound(tree))
    units = load_units(tmp_path)
    assert (units[0].section, units[0].text) == ("New fields (mail of 2026-12-21)", "Please add الرقم الضريبي to accounts.")  # fmt: skip
    assert {"Insurance number is required.", "Vendors need a rating."} <= set(texts(tmp_path))
    assert ["screen.png" in t for t in unread(tmp_path).values()] == [True]


def test_an_older_outlook_mail_with_a_code_page(tmp_path):
    (tmp_path / "m.msg").write_bytes(compound(outlook("حقول", "نريد تقرير المخزون كل يوم", codepage=1256)))  # fmt: skip
    assert texts(tmp_path) == ["نريد تقرير المخزون كل يوم"]


QUOTED = "Yes, please do it.\n\nOn Mon, Dec 21, 2026 at 9:00 AM Me <me@x.example> wrote:\n> Should stock be read-only in CRM?\n> And who sees prices?\n"  # fmt: skip
OUTLOOK = "Please go ahead.\n\nFrom: Me <me@x.example>\nSent: Monday, December 21, 2026 9:00 AM\nTo: Karim\nSubject: Stock\n\nShould stock be read-only in CRM?\n"  # fmt: skip


@pytest.mark.parametrize("body", [QUOTED, OUTLOOK])
def test_older_mail_that_is_only_quoted_is_kept(tmp_path, body):
    """Often only the last mail of a thread is saved."""
    (tmp_path / "b.eml").write_bytes(mail(text=body).as_bytes())
    units = load_units(tmp_path)
    old = next(u for u in units if u.text == "Should stock be read-only in CRM?")
    assert old.section == "older mail, quoted" and "me@x" not in str(units)
    # not twice, when the older mail is there too
    (tmp_path / "a.eml").write_bytes(
        mail(text="Should stock be read-only in CRM? And who sees prices?\n").as_bytes()
    )
    assert texts(tmp_path).count("Should stock be read-only in CRM?") == 1


def test_a_forwarded_mail(tmp_path):
    body = "FYI\n\n---------- Forwarded message ---------\nFrom: Karim <karim@nile.example>\nDate: Mon, Dec 21, 2026\nSubject: Stock\nTo: <me@x.example>\n\nThe buyer needs a low stock warning.\n"  # fmt: skip
    (tmp_path / "f.eml").write_bytes(mail("Fwd: Stock", text=body).as_bytes())
    assert texts(tmp_path) == ["The buyer needs a low stock warning."]


def test_an_answer_keeps_its_question(tmp_path):
    body = "Hi,\n\n> Should stock be read-only in CRM?\nYes\n> And who sees the prices?\nOnly managers.\n\nBest regards,\nKarim Nile\nSales manager\n"  # fmt: skip
    (tmp_path / "a.eml").write_bytes(mail(text=body).as_bytes())
    own = [u.text for u in load_units(tmp_path) if "quoted" not in (u.section or "")]
    assert own == ['Yes (answer to: "Should stock be read-only in CRM?")',
                   'Only managers. (answer to: "And who sees the prices?")']  # fmt: skip


def test_long_header_lines_and_text_below_the_quote(tmp_path):
    body = "On Mon, Dec 21, 2026 at 9:00 AM Somebody With A Long Name <somebody@x.example>\nwrote:\n\n> What about stock?\n\nWe want it in CRM, every hour, for all three warehouses and the shop.\n"  # fmt: skip
    (tmp_path / "a.eml").write_bytes(mail(text=body).as_bytes())
    assert [(u.section, u.text) for u in load_units(tmp_path)] == [
        ("older mail, quoted", "What about stock?"),
        ("New fields", "We want it in CRM, every hour, for all three warehouses and the shop.")]  # fmt: skip


def test_a_reply_from_outlook_in_html(tmp_path):
    html = """<div><p>Hi all,</p><p>These are the fields:</p>
    <table><tr><th>Field</th><th>Type</th></tr><tr><td>VAT number</td><td>Text</td></tr></table></div>
    <div id="divRplyFwdMsg"><b>From:</b> Me &lt;me@x.example&gt;<br><b>Sent:</b> Monday<br><b>To:</b> Karim<br>
    <b>Subject:</b> Fields</div><div><p>Which fields do you need?</p></div>"""
    (tmp_path / "a.eml").write_bytes(mail(text="see below in html, many more words", html=html).as_bytes())  # fmt: skip
    assert [(u.section, u.text) for u in load_units(tmp_path)] == [
        ("New fields", "These are the fields:"), ("New fields", "Field: VAT number; Type: Text"),
        ("older mail, quoted", "Which fields do you need?")]  # fmt: skip


def test_the_date_of_a_mail_is_kept(tmp_path):
    """The client changes their mind, and the later mail counts."""
    m = mail(text="Discounts need an approval.\n")
    m["Date"] = "Mon, 21 Dec 2026 09:00:00 +0200"
    (tmp_path / "a.eml").write_bytes(m.as_bytes())
    assert load_units(tmp_path)[0].section == "New fields (mail of 2026-12-21)"


def test_a_mail_with_only_a_subject(tmp_path):
    (tmp_path / "a.eml").write_bytes(mail("Add a VAT number to accounts", text="\n").as_bytes())
    assert texts(tmp_path) == ["Add a VAT number to accounts"]


@pytest.mark.parametrize("line", ["Hi, we need a stock report", "Hello we want prices", "Dear all, add a field"])  # fmt: skip
def test_a_greeting_with_a_request_in_it(tmp_path, line):
    (tmp_path / "a.eml").write_bytes(mail(text=f"{line}\n").as_bytes())
    assert texts(tmp_path) == [line]


# ---------------------------------------------------------------- tables: Excel, CSV and Word


FIELDS = [["Module", "Field", "Type", "Notes"], ["Accounts", "Payment terms", "Pick list", "Only VIP. Ask first."],
          ["Accounts", "Credit limit", "Currency", None]]  # fmt: skip
ROW = "Module: Accounts; Field: Payment terms; Type: Pick list; Notes: Only VIP. Ask first."


def test_excel_rows_carry_their_column_names(tmp_path):
    (tmp_path / "f.xlsx").write_bytes(excel(Fields=[["Fields for phase 1"], [], *FIELDS]))
    units = load_units(tmp_path)
    assert [u.text for u in units if not u.text.startswith("Fields for")] == [
        ROW, "Module: Accounts; Field: Credit limit; Type: Currency"]  # fmt: skip
    assert units[-1].section.startswith("Fields")


def test_word_tables_stay_in_their_place(tmp_path):
    def build(d):
        d.add_heading("Sales", 1)
        t = d.add_table(rows=0, cols=4)
        for r in FIELDS:
            for cell, x in zip(t.add_row().cells, r, strict=True):
                cell.text = x or ""
        d.add_heading("Stock", 1)
        d.add_paragraph("Warn the buyer in time.")

    (tmp_path / "f.docx").write_bytes(word(build))
    assert [(u.section, u.text) for u in load_units(tmp_path)][0::2] == [
        ("Sales", ROW), ("Stock", "Warn the buyer in time.")]  # fmt: skip


def test_csv(tmp_path):
    out = io.StringIO()
    csv.writer(out, delimiter=";").writerows([[c or "" for c in r] for r in FIELDS])
    (tmp_path / "f.csv").write_bytes(out.getvalue().encode("utf-8-sig"))
    assert texts(tmp_path)[0] == ROW


def test_a_table_without_column_names(tmp_path):
    rows = [["REQ-1", "Managers approve discounts"], ["REQ-2", "Sales see their own deals"]]
    (tmp_path / "f.xlsx").write_bytes(excel(S=rows))
    assert texts(tmp_path) == ["REQ-1 | Managers approve discounts", "REQ-2 | Sales see their own deals"]  # fmt: skip


def test_a_list_of_facts_is_not_a_table_with_column_names(tmp_path):
    rows = [["Current system", "Old CRM"], ["Go-live", "March"], ["Name", "Nile Trading"]]
    (tmp_path / "f.xlsx").write_bytes(excel(S=rows))
    assert texts(tmp_path) == ["Current system | Old CRM", "Go-live | March", "Name | Nile Trading"]  # fmt: skip


def test_a_table_goes_on_after_an_empty_row(tmp_path):
    rows = [["Field", "Type"], ["VAT number", "Text"], [], ["Credit limit", "Currency"], [], ["All of them are required."]]  # fmt: skip
    (tmp_path / "f.xlsx").write_bytes(excel(S=rows))
    assert texts(tmp_path) == ["Field: VAT number; Type: Text", "Field: Credit limit; Type: Currency", "All of them are required."]  # fmt: skip


def test_a_cell_over_several_rows_counts_for_each(tmp_path):
    wb = openpyxl.load_workbook(io.BytesIO(excel(S=[["Module", "Field"], ["Accounts", "VAT"], [None, "Limit"]])))  # fmt: skip
    wb["S"].merge_cells("A2:A3")
    wb.save(tmp_path / "f.xlsx")
    assert texts(tmp_path)[1] == "Module: Accounts; Field: Limit"

    def build(d):
        t = d.add_table(rows=3, cols=2)
        for r, row in enumerate([["Module", "Field"], ["Accounts", "VAT"], ["", "Limit"]]):
            for c, x in enumerate(row):
                t.cell(r, c).text = x
        t.cell(1, 0).merge(t.cell(2, 0))

    (tmp_path / "f.xlsx").unlink()
    (tmp_path / "f.docx").write_bytes(word(build))
    assert texts(tmp_path)[1] == "Module: Accounts; Field: Limit"


def test_numbers_dates_and_calculated_columns(tmp_path):
    wb = openpyxl.Workbook()
    for row in (["Product", "Price", "Tax", "Start date", "Total"], ["Chair", 1500.5, 0.14, date(2027, 1, 1), "=B2*(1+C2)"]):  # fmt: skip
        wb.active.append(row)
    wb.active["C2"].number_format = "0%"
    wb.save(tmp_path / "f.xlsx")
    assert texts(tmp_path) == ["Product: Chair; Price: 1500.5; Tax: 14%; Start date: 2027-01-01",
                               "The column Total is calculated: =[Price]*(1+[Tax])"]  # fmt: skip


def test_a_whole_story_in_a_cell(tmp_path):
    story = "The manager approves every discount above five percent. " * 6
    (tmp_path / "f.xlsx").write_bytes(excel(S=[["Id", "Description"], ["R-1", story]]))
    assert len(texts(tmp_path)) == 6
    assert texts(tmp_path)[0] == "Id: R-1; Description: The manager approves every discount above five percent."  # fmt: skip


def test_a_markdown_table(tmp_path):
    (tmp_path / "n.md").write_text("Fields:\n| Module | Field |\n|---|---|\n| Accounts | VAT |\n\nThat is all.", "utf-8")  # fmt: skip
    assert texts(tmp_path) == ["Module: Accounts; Field: VAT", "That is all."]


@pytest.mark.parametrize(
    "rows",
    [
        [["Name", "Phone"], *[[f"Sara {n}", f"+20 100 123 {n:04}"] for n in range(12)]],
        [["Name", "City"], *[[f"Sara {n}", "Cairo"] for n in range(600)]],
    ],
)
def test_a_list_of_customers_is_not_shown_to_the_ai(tmp_path, rows):
    (tmp_path / "customers.xlsx").write_bytes(excel(Customers=rows))
    (text,) = texts(tmp_path)
    assert "Sara" not in text and "Name" in text and f"{len(rows) - 1} rows" in text
    assert unread(tmp_path) == {}  # an item for the import can cite it


def test_notes_and_hidden_sheets_in_excel(tmp_path):
    wb = openpyxl.load_workbook(io.BytesIO(excel(Fields=FIELDS, Old=FIELDS)))
    wb["Fields"]["B2"].comment = openpyxl.comments.Comment("Must be locked after approval", "Karim")
    wb["Old"].sheet_state = "hidden"
    wb.save(tmp_path / "f.xlsx")
    assert any("Must be locked after approval" in t for t in texts(tmp_path))
    assert "hidden sheet 'Old'" in str(unread(tmp_path))


def test_changes_comments_and_boxes_in_word(tmp_path):
    ns = nsdecls("w")

    def build(d):
        p = d.add_paragraph("The price is ")
        p._p.append(parse_xml(f'<w:ins {ns} w:id="1" w:author="K"><w:r><w:t>hidden from sales.</w:t></w:r></w:ins>'))  # fmt: skip
        p._p.append(parse_xml(f'<w:del {ns} w:id="2" w:author="K"><w:r><w:delText>shown to all.</w:delText></w:r></w:del>'))  # fmt: skip
        d.element.body.insert(1, parse_xml(
            f"<w:sdt {ns}><w:sdtContent><w:p><w:r><w:t>Text in a form field counts.</w:t></w:r></w:p></w:sdtContent></w:sdt>"))  # fmt: skip
        d.add_comment(p.runs, text="Also for partners?", author="Karim", initials="K")

    (tmp_path / "f.docx").write_bytes(word(build))
    found = texts(tmp_path)
    assert "The price is hidden from sales." in found and "shown to all" not in str(found)
    assert "Text in a form field counts." in found and "Also for partners?" in found


def test_slides(tmp_path):
    ns = ('xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')  # fmt: skip

    def shape(text, kind=""):
        return f'<p:sp><p:nvSpPr><p:nvPr>{f"<p:ph type=\'{kind}\'/>" if kind else ""}</p:nvPr></p:nvSpPr><p:txBody><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp>'  # fmt: skip

    rel = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{}</Relationships>'
    one = '<Relationship Id="{}" Type="x" Target="{}"/>'
    with zipfile.ZipFile(tmp_path / "process.pptx", "w") as z:
        z.writestr("ppt/presentation.xml", f'<p:presentation {ns}><p:sldIdLst><p:sldId r:id="r2"/><p:sldId r:id="r1"/></p:sldIdLst></p:presentation>')  # fmt: skip
        z.writestr("ppt/_rels/presentation.xml.rels", rel.format(one.format("r1", "slides/slide1.xml") + one.format("r2", "slides/slide2.xml")))  # fmt: skip
        z.writestr("ppt/slides/slide1.xml", f"<p:sld {ns}>{shape('Second slide text')}</p:sld>")
        z.writestr("ppt/slides/slide2.xml", f"<p:sld {ns}>{shape('Orders come by phone')}{shape('Our process', 'title')}</p:sld>")  # fmt: skip
        z.writestr("ppt/slides/_rels/slide2.xml.rels", rel.format(one.format("r1", "../media/image1.png")))  # fmt: skip
        z.writestr("ppt/media/image1.png", b"x" * 30_000)
    units = load_units(tmp_path)
    assert [(u.page, u.section, u.text) for u in units[:2]] == [
        (1, "Our process", "Orders come by phone"), (2, "slide 2", "Second slide text")]  # fmt: skip
    assert "slide 1" in units[2].text and units[2].unread


def test_comments_and_filled_forms_in_a_pdf(tmp_path):
    from pypdf import PdfReader
    from pypdf.annotations import Text

    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(minimal_pdf("Track every viewing."))))
    w.add_annotation(0, Text(rect=(1, 1, 20, 20), text="Only for sold properties"))
    w.write(tmp_path / "offer.pdf")
    assert texts(tmp_path) == ["Track every viewing.", "Only for sold properties"]


def test_pictures_in_word(tmp_path):
    import zlib

    def png(noise):
        def chunk(kind, data):
            body = kind + data
            return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

        rows = b"".join(b"\0" + os.urandom(300) if noise else b"\0" * 301 for _ in range(100))
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 100, 100, 8, 2, 0, 0, 0)) \
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")  # fmt: skip

    def build(d):
        d.add_paragraph("This is our screen today.")
        d.add_picture(io.BytesIO(png(noise=True)))
        d.add_picture(io.BytesIO(png(noise=False)))  # tiny, like a logo

    (tmp_path / "f.docx").write_bytes(word(build))
    assert "a picture in f.docx" in unread(tmp_path)["f:2"]


# ---------------------------------------------------------------- nothing is lost in the text


def test_lists_of_single_words(tmp_path):
    (tmp_path / "a.md").write_text("The stages are:\n- New\n- Won\n- Lost\n\nThanks\n", "utf-8")
    assert texts(tmp_path) == ["The stages are:", "New, Won, Lost"]


def test_a_heading_with_nothing_below(tmp_path):
    (tmp_path / "a.md").write_text("# Scope\n## Reports\n## Approval of discounts\nAbove 5 percent.\n", "utf-8")  # fmt: skip
    assert [(u.section, u.text) for u in load_units(tmp_path)] == [
        ("Scope", "Reports"), ("Approval of discounts", "Above 5 percent.")]  # fmt: skip


@pytest.mark.parametrize("text", ["Go live on 2027-03-01 at the latest.", "Between 01.03.2027 - 15.04.2027 we are closed.",
    "The budget is 1.500.000 pounds.", "Orders are 1000 - 5000 each.", "Sales of 2025 - 2027 are needed."])  # fmt: skip
def test_dates_and_amounts_are_not_phone_numbers(tmp_path, text):
    (tmp_path / "a.txt").write_text(text, "utf-8")
    assert texts(tmp_path) == [text]


@pytest.mark.parametrize("number", ["+20 100 123 4567", "0100 123 4567", "01001234567", "(02) 2735-1234", "٠١٠٠١٢٣٤٥٦٧"])  # fmt: skip
def test_phone_numbers_are_masked(tmp_path, number):
    (tmp_path / "a.txt").write_text(f"Call {number} please.", "utf-8")
    assert "[phone]" in texts(tmp_path)[0] and number[-4:] not in texts(tmp_path)[0]


def test_ids_are_unique(tmp_path):
    for name in ("a b.txt", "a-b.txt", "a_b.txt", "a b.md"):
        (tmp_path / name).write_text("Some text here.", "utf-8")
    ids = [u.id for u in load_units(tmp_path)]
    assert len(ids) == len(set(ids)) == 4


# ---------------------------------------------------------------- Arabic


def test_arabic_sentences_and_file_names(tmp_path):
    (tmp_path / "طلبات العميل.txt").write_text(
        "نحتاج إضافة حقل جديد. عند فوز الصفقة يتم إنشاء فاتورة. هل يمكن ربط المخزون؟\n", "utf-8")  # fmt: skip
    units = load_units(tmp_path)
    assert len(units) == 3 and len({u.doc for u in units}) == 1
    assert units[0].id == "tlbat-alamyl:1"


def test_a_client_with_an_arabic_name(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path))
    p = create_project("شركة النيل", "المرحلة الأولى")
    assert p.slug.isascii() and p.info.client == "شركة النيل"


def test_direction_marks_are_no_hidden_text(tmp_path):
    (tmp_path / "a.txt").write_text("نريد\u200f تقرير\u200e يومي.", "utf-8")
    from copilot.privacy.untrusted import suspicious

    assert suspicious(texts(tmp_path)[0]) is None


# ---------------------------------------------------------------- what the plan makes of it


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "p"))
    p = create_project("Acme", "Files")
    (p.requirements_dir / "r.md").write_text("- Track the lead source.\n", "utf-8")
    (p.requirements_dir / "note.opus").write_bytes(b"x")
    return p


def save(p, **more):
    ticket = {"id": "T-001", "title": "t", "description": "d", "acceptance_criteria": ["a"], "estimate_hours": 1, "sources": ["r:1"]}  # fmt: skip
    draft = PlanDraft.model_validate({"summary": "s", "tickets": [ticket], **more})
    return store.save_plan(p, draft, load_units(p.requirements_dir), OrgMetadata(available=False))


def test_a_plan_has_to_account_for_a_file_nobody_read(project):
    with pytest.raises(store.PlanRejectedError) as e:
        save(project)
    assert "not addressed" in str([i.message for i in e.value.issues]).casefold()
    asked = [{"id": "Q-001", "question": "What does the voice note say?", "why_it_matters": "w", "sources": ["note-opus:1"]}]  # fmt: skip
    plan = save(project, questions=asked)
    assert any("not read" in i.message and i.level == "warning" for i in plan.issues)


def test_nothing_can_be_built_from_a_file_nobody_read(project):
    ticket = {"id": "T-002", "title": "t", "description": "d", "acceptance_criteria": ["a"], "estimate_hours": 1, "sources": ["note-opus:1"]}  # fmt: skip
    with pytest.raises(store.PlanRejectedError) as e:
        save(project, tickets=[{**ticket, "id": "T-001", "sources": ["r:1"]}, ticket])
    assert [i.ref for i in e.value.issues if i.level == "error"] == ["T-002"]
    _, errors = scope.check(
        {"summary": "s", "items": [{"id": "S-001", "title": "t", "description": "d", "kind": "setup", "size": "small", "sources": ["r:1", "note-opus:1"]}],
         "assumptions": [{"text": "a"}], "exclusions": [{"text": "e"}]}, load_units(project.requirements_dir))  # fmt: skip
    assert any("note-opus:1" in e and "not been read" in e for e in errors)


def test_the_person_and_the_agent_are_told(project, capsys):
    assert cli.main(["project", "ingest", project.slug]) == 0
    out = capsys.readouterr().out
    assert "1 not read" in out and "note.opus" in out
    data = asyncio.run(mcp.server.call_tool("get_requirements", {"project": project.slug}))
    assert "note.opus" in str(data) and "unread" in str(data)


def test_approvals_of_plans_without_such_files_stay_valid(tmp_path):
    """The hash of the requirements didn't change with the new kinds of files."""
    (tmp_path / "a.md").write_text("# H\n- One requirement\n", "utf-8")
    assert (
        requirements_hash(load_units(tmp_path))
        == "88da44ba1624312bb4ae81fb2a1ae5783dbde49ace8feddbbb7d0939062105e1"
    )


def test_small_talk_is_covered_by_a_range(project):
    lines = [
        f"20/12/2026, 10:{n:02} - Karim Nile: Message number {n} says nothing"
        for n in range(10, 20)
    ]
    lines.insert(5, "20/12/2026, 10:14 - Karim Nile: voice.opus (file attached)")
    (project.requirements_dir / "chat.txt").write_text("\n".join(lines), "utf-8")
    asked = [{"id": "Q-001", "question": "What does the voice note say?", "why_it_matters": "w", "sources": ["note-opus:1"]}]  # fmt: skip
    talk = {"unit_id": "chat:1-11", "reason": "small talk", "nothing_asked": True}
    with pytest.raises(store.PlanRejectedError) as e:
        save(project, questions=asked, out_of_scope=[talk])
    assert [i.message.split(". ")[0] for i in e.value.issues if i.level == "error"] == ["1 requirement unit(s) not addressed: chat:6"]  # fmt: skip
    plan = save(project, questions=asked, out_of_scope=[talk, {"unit_id": "chat:6", "reason": "they said it is not needed"}])  # fmt: skip
    units = load_units(project.requirements_dir)
    assert len(plan.out_of_scope) == 11
    text = render_signoff(plan, units, "Acme")
    assert "voice.opus" in text and "Message number" not in text


def test_what_was_left_out_can_be_seen(project, capsys):
    (project.requirements_dir / "m.eml").write_bytes(mail(text="Hi team,\nWe need prices.\n--\nKarim, Nile\n").as_bytes())  # fmt: skip
    (project.requirements_dir / "note.opus.txt").write_text("Call the buyer first.", "utf-8")
    cli.main(["project", "ingest", project.slug])
    out = capsys.readouterr().out
    assert "0 not read" in out and "note.opus: its content is in note.opus.txt" in out
    assert "'Hi team,'" in out and "'Karim, Nile'" in out
