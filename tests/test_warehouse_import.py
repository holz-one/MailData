import hashlib
import io
import tarfile
from email.message import EmailMessage

import pytest

from maildata import warehouse_import as wi
from maildata.parser import locate_mbox_message

DAY = "MailBoxData/me_AT_example_com/2024/03/05"


class FakeServer:
    """Keeps uploaded files, and answers like DuckLakeHouse."""

    def __init__(self):
        self.files, self.calls, self.corrupt, self.down = {}, 0, set(), 0
        self.folders = ["MailBoxData"]

    def get_project_details(self, project_id=None, files_limit=None):
        return {"project": {"folders": self.folders}}

    def upload_warehouse_archive(self, body):
        self.calls += 1
        if self.down:
            self.down -= 1
            return {"status": "error", "error": "connection refused"}
        out = {}
        with tarfile.open(fileobj=io.BytesIO(body)) as tar:
            for m in tar:
                data = tar.extractfile(m).read()
                self.files[m.name] = data
                out[m.name] = {"sha256": "bad" if m.name in self.corrupt else hashlib.sha256(data).hexdigest()}
        return {"status": "success", "files": out, "errors": {}}

    def read_warehouse_file(self, name, preview=False):
        return {"status": "success", "raw_content": self.files[name]} if name in self.files else {"status": "error"}


def originals(server):
    """What was sent besides the Markdown and JSON made from it."""
    return {n: d for n, d in server.files.items() if not n.endswith((".md", ".json"))}


@pytest.fixture
def server(tmp_path, monkeypatch):
    fake = FakeServer()
    fake.indexed = set()
    monkeypatch.setattr(wi, "BASE_DIR", tmp_path)
    monkeypatch.setattr("maildata.config.BASE_DIR", tmp_path)
    monkeypatch.setattr(wi, "MANIFEST", tmp_path / "manifest.sqlite3")
    monkeypatch.setattr(wi, "get_ducklake_client", lambda timeout=45: fake)
    monkeypatch.setattr(wi, "get_configured_accounts", lambda: [{"username": "J.Doe@my-site.org"}])
    monkeypatch.setattr(wi, "_indexed_sources", lambda: fake.indexed)
    monkeypatch.setattr(wi.time, "sleep", lambda s: None)

    def write(name, body="hello", attachments=(), from_line=b"From a\n"):
        msg = EmailMessage()
        msg["Subject"] = "test"
        msg.set_content(body)
        for filename, data in attachments:
            msg.add_attachment(data, maintype="application", subtype="octet-stream", filename=filename)
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(from_line + msg.as_bytes() + b"\xff\xfe\n\n")
        return path

    fake.write, fake.root = write, tmp_path
    return fake


def test_layout_and_attachments(server):
    original = server.write(f"{DAY}/msg_1.mbox", attachments=[("a.pdf", b"1"), ("A.PDF", b"2")]).read_bytes()
    result = wi.import_mailboxes()
    base = "MailBoxData/me@example.com/2024/03/05/msg_1"
    assert originals(server) == {f"{base}.mbox": original, f"{base}/a.pdf": b"1", f"{base}/A (2).PDF": b"2"}
    assert {f"{base}/msg_1.md", f"{base}/msg_1.json"} <= set(server.files)
    assert (result["status"], result["mailboxes"], result["attachments"]) == ("success", 1, 2)


def test_account_addresses(server):
    assert wi.account_email("j_doe_AT_my-site_org") == "j.doe@my-site.org"  # dots are known from the account
    assert wi.account_email("me_AT_mail_example_com") == "me@mail.example.com"
    assert wi.warehouse_path("mail/archives/x.mbox") is None
    assert wi.warehouse_path("MailBoxData/../2024/03/05/../../x.mbox") is None


@pytest.mark.parametrize("name,expected", [
    ("../../etc/passwd", "passwd"),
    ("C:\\temp\\run.exe", "run.exe"),
    (".bashrc", "bashrc"),
    ("a\x00b\r\n.txt", "ab.txt"),
    ("evil\u202egpj.exe", "evilgpj.exe"),
    ("...", "attachment"),
    ("x.tmp", "x.tmp_"),
    ("re: plan?.doc", "re_ plan_.doc"),
])
def test_attachment_names_are_made_safe(name, expected):
    assert wi.safe_attachment_name(name) == expected


def test_long_attachment_names_keep_their_extension():
    name = wi.safe_attachment_name("é" * 300 + ".pdf")
    assert name.endswith(".pdf") and len(name.encode()) <= wi.MAX_NAME_BYTES


def test_forwarded_message_is_kept_as_eml(server):
    inner, outer = EmailMessage(), EmailMessage()
    inner.set_content("inner text")
    inner.add_attachment(b"pdf", maintype="application", subtype="pdf", filename="deep.pdf")
    outer.set_content("see attached")
    outer.add_attachment(inner)
    found = dict(wi.mailbox_attachments(b"From a\n" + outer.as_bytes()))
    assert found["deep.pdf"] == b"pdf"
    assert [n for n, data in found.items() if n.endswith(".eml") and b"inner text" in data]


def test_run_again_only_sends_what_changed(server):
    server.write(f"{DAY}/msg_1.mbox")
    server.write(f"{DAY}/msg_2.mbox", body="two")
    wi.import_mailboxes(limit=1)
    assert len(originals(server)) == 1
    assert wi.import_mailboxes()["mailboxes"] == 1
    assert wi.import_mailboxes()["already_imported"] == 2 and server.calls == 2
    server.write(f"{DAY}/msg_2.mbox", body="two, longer")
    assert wi.import_mailboxes()["mailboxes"] == 1


def test_exact_copies_are_left_out_unless_indexed(server):
    for n in (1, 2, 3):
        server.write(f"{DAY}/msg_{n}.mbox", from_line=b"From copy%d\n" % n)
    server.write("MailBoxData/other_AT_example_com/2024/03/05/msg_9.mbox")  # another account keeps its own
    server.indexed = {f"{DAY}/msg_2.mbox", f"{DAY}/msg_3.mbox"}
    result = wi.import_mailboxes()
    assert result["duplicate_copies"] == 1
    assert {n.split("/")[-1] for n in originals(server)} == {"msg_2.mbox", "msg_3.mbox", "msg_9.mbox"}
    assert wi.import_mailboxes(all_copies=True)["mailboxes"] == 1


def test_one_year_leaves_out_the_same_copies(server):
    server.write("MailBoxData/me_AT_example_com/2022/01/01/msg_1.mbox")
    server.write(f"{DAY}/msg_2.mbox")
    assert wi.import_mailboxes(year="2024")["duplicate_copies"] == 1
    assert wi.import_mailboxes()["mailboxes"] == 1


def test_local_files_are_deleted_only_when_confirmed(server):
    good = server.write(f"{DAY}/msg_1.mbox")
    bad = server.write("MailBoxData/me_AT_example_com/2023/01/01/msg_2.mbox", body="two")
    server.corrupt = {"MailBoxData/me@example.com/2023/01/01/msg_2.mbox"}
    result = wi.import_mailboxes(delete_local=True)
    assert bad.exists() and not good.exists() and not good.parent.exists()
    assert result["status"] == "partial" and list(result["errors"]) == ["MailBoxData/me_AT_example_com/2023/01/01/msg_2.mbox"]
    # The viewer now reads the moved message from the Warehouse
    assert locate_mbox_message("id_0", f"{DAY}/msg_1.mbox")["Subject"] == "test"


def test_delete_local_never_trusts_an_earlier_run(server):
    path = server.write(f"{DAY}/msg_1.mbox")
    wi.import_mailboxes()
    server.files.clear()
    wi.import_mailboxes(delete_local=True)
    assert len(originals(server)) == 1 and not path.exists()


def test_retries_then_stops(server):
    server.write(f"{DAY}/msg_1.mbox")
    server.down = 2
    assert wi.import_mailboxes(force=True)["mailboxes"] == 1
    server.down = 3
    with pytest.raises(wi.WarehouseImportError):
        wi.import_mailboxes(force=True)


def test_dry_run_sends_nothing(server):
    server.write(f"{DAY}/msg_1.mbox", attachments=[("a.pdf", b"1")])
    result = wi.import_mailboxes(dry_run=True)
    assert (result["mailboxes"], result["attachments"], server.calls) == (1, 1, 0)
    assert wi.import_mailboxes()["mailboxes"] == 1


def test_stops_when_the_server_would_put_the_mail_elsewhere(server):
    server.write(f"{DAY}/msg_1.mbox")
    server.folders = []
    with pytest.raises(wi.WarehouseImportError, match="project_folders"):
        wi.import_mailboxes()
    assert not server.files


def test_new_mail_is_shared_only_with_a_shared_database(server, monkeypatch):
    server.write(f"{DAY}/msg_1.mbox")
    wi.share_new_mail([f"{DAY}/msg_1.mbox"])
    assert not server.files
    monkeypatch.setattr(wi, "DATABASE", "ducklake")
    wi.share_new_mail([f"{DAY}/msg_1.mbox"])
    assert list(originals(server)) == ["MailBoxData/me@example.com/2024/03/05/msg_1.mbox"]
    server.folders = []
    wi.share_new_mail([f"{DAY}/msg_1.mbox"])  # a problem must not undo the sync that stored the mail
