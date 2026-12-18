import hashlib
import importlib.util
import io
import json
import shutil
import sys
import tarfile
import zipfile
from email.message import EmailMessage
from email.parser import BytesParser

import pytest

from maildata import db
from maildata import mail_markdown as mm
from maildata import warehouse_markdown as wm

needs_markitdown = pytest.mark.skipif(not importlib.util.find_spec("markitdown"), reason="MarkItDown is not installed")


def mail(subject="Plans", text=None, html=None, attachments=(), **headers):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = headers.get("sender", "Friend <Friend@Example.com>")
    msg["To"] = "me@example.org, Other <other@example.org>"
    msg["Date"] = "Tue, 05 Mar 2024 10:00:00 +0100"
    msg["Message-ID"] = "<abc@example.com>"
    msg["In-Reply-To"] = "<earlier@example.com>"
    msg["References"] = "<first@example.com> <earlier@example.com>"
    if text is not None:
        msg.set_content(text)
    if html is not None:
        if text is None:
            msg.set_content(html, subtype="html")
        else:
            msg.add_alternative(html, subtype="html")
    for name, data, mime in attachments:
        main, sub = mime.split("/")
        msg.add_attachment(data, maintype=main, subtype=sub, filename=name)
    return BytesParser().parsebytes(msg.as_bytes())


# ---------------------------------------------------------------------------
# The message
# ---------------------------------------------------------------------------
def test_html_reply_becomes_markdown_without_the_earlier_mail():
    html = """<html><head><style>p{color:red}</style><script>alert(1)</script></head><body>
      <h2>Agenda</h2><p>See the <b>plan</b> and <a href="https://example.com/plan">this link</a>,
      not <a href="javascript:alert(1)">that one</a>. A snake_case name.</p>
      <img src="https://tracker.example/open.gif" width="1"><img src="cid:logo" alt="Company logo">
      <table><tr><th>Step</th><th>Who</th></tr><tr><td>Build</td><td>Me</td></tr></table>
      <table><tr><td><table><tr><td>Layout cell</td></tr></table></td></tr></table>
      <div class="gmail_quote"><div class="gmail_attr">On Mon, someone wrote:</div>
      <blockquote class="gmail_quote">Old text</blockquote></div></body></html>"""
    body, source = mm.message_markdown(mail(html=html))
    assert source == "html"
    assert "## Agenda" in body and "**plan**" in body and "[this link](https://example.com/plan)" in body
    assert "that one" in body and "javascript" not in body
    assert "snake_case" in body and "\\_" not in body
    assert "tracker" not in body and "Company logo" in body and "alert" not in body and "color" not in body
    assert "| Step | Who |" in body and "Layout cell" in body and "| Layout cell |" not in body
    assert "Old text" not in body and "wrote" not in body


def test_plain_reply_loses_its_quote_but_a_forward_is_kept():
    text = "Thanks, see you then.\n\nOn Mon, 4 Mar 2024, Friend <f@example.com> wrote:\n> Shall we meet?\n> Tomorrow\n"
    body, source = mm.message_markdown(mail(text=text))
    assert (body, source) == ("Thanks, see you then.", "text")

    body, _ = mm.message_markdown(mail(subject="Re: x", text="> only a quote\n> nothing else\n"))
    assert body == "> only a quote\n> nothing else"  # nothing would be left, so it is kept

    forwarded = "FYI\n\n---------- Forwarded message ---------\nFrom: a@example.com\nThe news\n"
    body, _ = mm.message_markdown(mail(subject="Fwd: news", text=forwarded))
    assert "The news" in body

    outlook = "Yes.\n\nFrom: Friend <f@example.com>\nSent: Monday\nTo: me\nSubject: question\n\nOld"
    assert mm.message_markdown(mail(text=outlook))[0] == "Yes."


def test_attached_messages_are_not_part_of_the_body():
    inner = mail(subject="inner", text="Inner text")
    outer = EmailMessage()
    outer["Subject"] = "outer"
    outer.set_content("Outer text")
    outer.add_attachment(inner)
    body, _ = mm.message_markdown(BytesParser().parsebytes(outer.as_bytes()))
    assert body == "Outer text"


def test_metadata():
    msg = mail(text="Hi")
    meta = mm.message_metadata(msg, "me@example.org", "msg_1.mbox", b"raw", "text", "msg_1.md")
    assert meta["from"] == [{"name": "Friend", "address": "friend@example.com"}]
    assert [a["address"] for a in meta["to"]] == ["me@example.org", "other@example.org"]
    assert meta["date"] == "2024-03-05T10:00:00+01:00" and meta["message_id"] == "<abc@example.com>"
    assert meta["references"] == ["<first@example.com>", "<earlier@example.com>"]
    assert meta["mbox_sha256"] == hashlib.sha256(b"raw").hexdigest()
    assert meta["body"] == {"file": "msg_1.md", "from": "text", "quoted_replies_removed": True}


def test_names():
    assert mm.markdown_name("plan.pdf", []) == "plan.md"
    assert mm.markdown_name("plan.docx", ["plan.pdf", "plan.md"]) == "plan (2).md"
    assert mm.markdown_name("README", []) == "README.md"
    assert mm.markdown_name(".hidden", []) == "hidden.md"


# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------
def _odt(text: str) -> bytes:
    content = f"""<?xml version="1.0" encoding="UTF-8"?>
<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
  xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
  xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0">
<office:body><office:text>
<text:h text:outline-level="1">Title</text:h><text:p>{text}<text:s text:c="2"/>end</text:p>
<text:list><text:list-item><text:p>one</text:p></text:list-item></text:list>
<table:table><table:table-row><table:table-cell><text:p>A</text:p></table:table-cell>
<table:table-cell><text:p>B</text:p></table:table-cell></table:table-row>
<table:table-row table:number-rows-repeated="2"><table:table-cell table:number-columns-repeated="2"><text:p>x</text:p></table:table-cell></table:table-row>
</table:table></office:text></office:body></office:document-content>"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        z.writestr("content.xml", content)
    return buffer.getvalue()


def _pdf(text: str) -> bytes:
    """A one-page PDF with a line of text, made by hand."""
    stream = f"BT /F1 24 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for i, obj in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % i + obj + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref))
    return out.getvalue()


@pytest.fixture
def converter():
    with mm.Converter(seconds=60) as c:
        yield c


@needs_markitdown
def test_documents(converter):
    odt = converter.convert("notes.odt", _odt("Hello"))
    assert odt["markdown"].startswith("# Title\n\nHello  end\n\n- one\n\n| A | B |\n| --- | --- |\n| x | x |\n| x | x |")

    csv = converter.convert("table.csv", "Name,Amount\nRent,1200\n".encode())
    assert "| Name | Amount |" in csv["markdown"] and csv["converter"].startswith("markitdown")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("a/readme.txt", "hello")
    listing = converter.convert("files.zip", buffer.getvalue())
    assert "a/readme.txt" in listing["markdown"] and listing["note"] == "listed, not unpacked"

    invite = converter.convert("invite.ics", b"BEGIN:VCALENDAR\r\nSUMMARY:Meeting\r\nEND:VCALENDAR\r\n")
    assert invite["markdown"] == "```ics\nBEGIN:VCALENDAR\nSUMMARY:Meeting\nEND:VCALENDAR\n```\n"

    broken = converter.convert("broken.docx", b"not a zip")
    assert broken["markdown"] is None and broken["note"].startswith("could not be read")
    assert converter.convert("same.odt", _odt("Again"))["markdown"]  # the worker carries on


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="Poppler is not installed")
def test_pdf(converter):
    result = converter.convert("letter.pdf", _pdf("Hello from a PDF"))
    assert result == {"markdown": "Hello from a PDF\n", "converter": "pdftotext", "note": None}


def test_what_is_skipped(converter):
    assert converter.convert("photo.JPG", b"x")["note"] == "a picture: not converted"
    assert converter.convert("voice.m4a", b"x")["note"] == "audio or video: not converted"
    assert converter.convert("notes.md", b"x")["note"] == "is Markdown already: not converted"
    assert converter.convert("blob", b"x", "image/png")["note"] == "a picture: not converted"
    assert converter.proc is None  # none of these reached the worker


def test_a_hanging_worker_is_stopped(monkeypatch):
    monkeypatch.setattr(mm.Converter, "command", [sys.executable, "-c", "import time; time.sleep(60)"])
    with mm.Converter(seconds=1) as c:
        result = c.convert("slow.docx", b"PK")
        assert result["markdown"] is None and "longer than 1 s" in result["note"]
        assert c.proc is None


def test_attached_mail_is_converted_here(converter):
    inner = mail(subject="Inner", text="Inner text").as_bytes()
    result = converter.convert("message.eml", inner)
    assert result["markdown"] == "# Inner\n\nInner text\n" and converter.proc is None


# ---------------------------------------------------------------------------
# One mailbox, and the mail already in the Warehouse
# ---------------------------------------------------------------------------
REMOTE = "MailBoxData/me@example.org/2024/03/05/msg_1.mbox"


def _mbox(msg) -> bytes:
    return b"From a@example.com Tue Mar  5 10:00:00 2024\n" + msg.as_bytes()


def test_mailbox_files(converter):
    from maildata.warehouse_import import mailbox_attachment_parts

    data = _mbox(mail(text="See attached", attachments=[
        ("plan.odt", _odt("Plan"), "application/vnd.oasis.opendocument.text"),
        ("plan.png", b"\x89PNG", "image/png"),
        ("msg_1.md", b"# sender's own file", "text/markdown"),
    ]))
    files, meta = mm.mailbox_files(REMOTE, data, mailbox_attachment_parts(data), "me@example.org", converter)
    folder = REMOTE.removesuffix(".mbox")
    # The sender's msg_1.md keeps its name: the message's own file gives way
    assert set(files) == {f"{folder}/msg_1 (2).md", f"{folder}/msg_1.json", f"{folder}/plan.md"}
    assert files[f"{folder}/msg_1 (2).md"] == b"# Plans\n\nSee attached\n"
    saved = json.loads(files[f"{folder}/msg_1.json"])
    assert saved["body"]["file"] == "msg_1 (2).md" and "body_markdown" not in saved
    assert [(a["name"], a["markdown"], a["note"]) for a in saved["attachments"]] == [
        ("plan.odt", "plan.md", None), ("plan.png", None, "a picture: not converted"),
        ("msg_1.md", None, "is Markdown already: not converted"),
    ]
    assert meta["body_markdown"] == "See attached" and meta["attachment_markdown"]["plan.odt"].startswith("# Title")


class Warehouse:
    def __init__(self):
        self.files, self.calls = {}, 0

    def get_project_details(self, project_id=None, files_limit=None):
        return {"project": {"folders": ["MailBoxData"]}}

    def search_warehouse_files(self, query="", format_filter=None, limit=500, offset=0, store=None):
        names = sorted(n for n in self.files if query in n and n.endswith(f".{format_filter}"))
        return {"status": "success", "total_count": len(names),
                "files": [{"relative_path": n} for n in names[offset:offset + limit]]}

    def read_warehouse_file(self, name, preview=False):
        return {"status": "success", "raw_content": self.files[name]} if name in self.files else {"status": "error"}

    def upload_warehouse_archive(self, body):
        self.calls += 1
        out = {}
        with tarfile.open(fileobj=io.BytesIO(body)) as tar:
            for m in tar:
                data = tar.extractfile(m).read()
                self.files[m.name] = data
                out[m.name] = {"sha256": hashlib.sha256(data).hexdigest()}
        return {"status": "success", "files": out, "errors": {}}


@pytest.fixture
def warehouse(tmp_path, monkeypatch):
    w = Warehouse()
    w.files[REMOTE] = _mbox(mail(text="Old body\n\nOn Mon, someone wrote:\n> quote",
                                 attachments=[("notes.odt", _odt("Notes"), "application/vnd.oasis.opendocument.text")]))
    w.files[REMOTE.replace("msg_1", "msg_2")] = _mbox(mail(subject="Second", text="Two"))
    w.files[REMOTE.replace("msg_1.mbox", "msg_1/notes.odt")] = _odt("Notes")
    w.files["MailBoxData/elsewhere.mbox"] = b"not in the layout"
    db.init_db()
    con = db.get_db()
    con.execute("DELETE FROM emails")
    con.execute("DELETE FROM email_attachments")
    db.upsert(con, "emails", [{"id": "e1", "mbox_source": wm.local_source(REMOTE), "subject": "Plans", "body": "old"}])
    con.close()
    monkeypatch.setattr(wm, "MANIFEST", tmp_path / "manifest.sqlite3")
    return w


def test_add_markdown_to_the_mail_in_the_warehouse(warehouse):
    before = dict(warehouse.files)
    assert wm.add_markdown(dry_run=True, client=warehouse)["to_do"] == 2

    result = wm.add_markdown(client=warehouse)
    assert result["status"] == "success", result["errors"]
    assert (result["mailboxes"], result["attachments"], result["converted"], result["bodies"]) == (2, 1, 1, 1)
    assert all(warehouse.files[n] == data for n, data in before.items())  # nothing that was there changed
    folder = REMOTE.removesuffix(".mbox")
    added = set(warehouse.files) - set(before)
    assert added == {f"{folder}/msg_1.md", f"{folder}/msg_1.json", f"{folder}/notes.md",
                     f"{folder.replace('msg_1', 'msg_2')}/msg_2.md", f"{folder.replace('msg_1', 'msg_2')}/msg_2.json"}

    con = db.get_db()
    assert con.execute("SELECT body FROM emails WHERE id = 'e1'").fetchone()[0] == "Old body"
    rows = con.execute("SELECT id, email_id, markdown_path, markdown FROM email_attachments").fetchall()
    assert rows == [(f"{folder}/notes.odt", "e1", f"{folder}/notes.md", warehouse.files[f"{folder}/notes.md"].decode())]
    con.close()

    calls = warehouse.calls
    assert wm.add_markdown(client=warehouse)["mailboxes"] == 0 and warehouse.calls == calls  # done already


def test_a_sample_goes_to_a_local_folder_only(warehouse, tmp_path):
    before = dict(warehouse.files)
    result = wm.add_markdown(limit=1, to_folder=tmp_path / "sample", client=warehouse)
    assert result["mailboxes"] == 1 and warehouse.files == before and warehouse.calls == 0
    assert (tmp_path / "sample" / REMOTE.removesuffix(".mbox") / "msg_1.md").read_text() == "# Plans\n\nOld body\n"
    con = db.get_db()
    assert con.execute("SELECT body FROM emails").fetchone()[0] == "old"
    con.close()
    assert wm.add_markdown(dry_run=True, client=warehouse)["to_do"] == 2  # a sample doesn't count as done


def test_clean_body_shows_links_as_their_text():
    from maildata.threading_engine import clean_email_body

    body = "See [the plan](https://t.example/x?a=(1)&b=2) and ![logo](cid:x).\n\nOn Mon, X wrote:\n> old"
    assert clean_email_body(body)[0] == "See the plan and logo."
