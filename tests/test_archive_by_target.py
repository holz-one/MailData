"""Senders page, "Archive & Purge": save first, then remove, and only the exact sender or domain."""

import pytest

from maildata import archiver, config, db, imap_client, mail_store, migrator, warehouse_import
from test_archival_agent import FakeMailbox

SENDERS = {
    1: "News <news@shop.com>", 2: "a@shop.com.au", 3: "a@myshop.com", 4: "Other <other@shop.com>",
    5: '"news@shop.com" <thief@evil.com>', 6: "NEWS@SHOP.COM", 7: "friend@home.org",
}


class Server(FakeMailbox):
    def __init__(self):
        super().__init__(("UIDPLUS", "MOVE"))
        self.mail = dict(SENDERS)
        self.unreadable = set()

    def _answer(self, command, keys, args):
        if command == "SEARCH" and args[-1].startswith("FROM"):
            text = args[-1][6:-1].lower()
            return "OK", [b" ".join(b"%d" % k for k in sorted(keys) if text in self.mail[k].lower())]
        if command == "FETCH" and "HEADER" not in args[1]:
            uid = int(args[0])
            if uid in self.unreadable:
                return "NO", [None]
            return "OK", [(b"1 (UID %d BODY[]", self.raw(uid)), b")"]
        return super()._answer(command, keys, args)

    def headers(self, uid):
        return b"Message-ID: <%d@x>\r\n\r\n" % uid

    def raw(self, uid):
        return (f"From: {self.mail[uid]}\r\nTo: me@example.org\r\nDate: Tue, 05 Mar 2024 12:00:00 +0000\r\n"
                f"Subject: mail {uid}\r\nMessage-ID: <{uid}@x>\r\n\r\nHello {uid}").encode()


@pytest.fixture
def server(tmp_path, monkeypatch):
    server = Server()
    account = {"id": "acc", "name": "Test", "username": "me@example.org", "password": "x", "host": "imap.invalid", "folders": ["INBOX"]}
    monkeypatch.setattr("imaplib.IMAP4_SSL", lambda *a, **k: server)
    monkeypatch.setattr(config, "get_configured_accounts", lambda: [account])
    monkeypatch.setattr(config, "DATABASE", "duckdb")
    monkeypatch.setattr(warehouse_import, "DATABASE", "duckdb")
    monkeypatch.setattr(warehouse_import, "BASE_DIR", tmp_path)
    db.init_db()
    db.get_db().execute("DELETE FROM emails")
    server.home = tmp_path
    return server


def saved(server):
    """Message numbers in the database whose complete original is on disk."""
    rows = db.get_db().execute("SELECT subject, mbox_source FROM emails").fetchall()
    return sorted(int(s.split()[1]) for s, path in rows if f"Hello {s.split()[1]}".encode() in warehouse_import.local_file(path).read_bytes())


@pytest.mark.parametrize("kind, target, expected", [
    ("domain", "shop.com", [1, 4, 6]),
    ("domain", "shop.com>", [1, 4, 6]),  # as stored for 'News <news@shop.com>'
    ("sender", "news@shop.com", [1, 6]),
    ("sender", "News <news@shop.com>", [1, 6]),
])
def test_saves_then_removes_exact_matches_only(server, kind, target, expected):
    result = archiver.archive_by_target(kind, target, "shopping")
    assert saved(server) == expected
    assert sorted(server.mail) == [u for u in SENDERS if u not in expected]
    assert (result["total_archived"], result["server_deleted"]) == (len(expected), len(expected))
    assert db.get_db().execute("SELECT DISTINCT category FROM emails").fetchall() == [("shopping",)]


def test_without_removal_it_saves_and_does_not_save_twice(server):
    for new, old in ((3, 0), (0, 3)):
        result = archiver.archive_by_target("domain", "shop.com", delete_from_server=False)
        assert (result["total_archived"], result["already_stored"], result["server_deleted"]) == (new, old, 0)
    assert len(server.mail) == 7 and saved(server) == [1, 4, 6] and not server.writable


def test_stored_mail_is_moved_to_trash_later(server):
    archiver.archive_by_target("domain", "shop.com", delete_from_server=False)
    server.flagged = {4}
    result = archiver.purge_archived_from_server()
    assert sorted(server.mail) == [2, 3, 4, 5, 7] and len(server.trash) == 2
    assert (result["server_deleted"], result["total_archived"]) == (2, 0)


def test_a_database_row_without_its_file_is_not_a_copy(server):
    archiver.archive_by_target("domain", "shop.com", delete_from_server=False)
    for file in server.home.rglob("*.mbox"):
        file.unlink()
    assert archiver.archive_by_target("domain", "shop.com")["total_archived"] == 3
    assert saved(server) == [1, 4, 6] and len(server.mail) == 4


@pytest.mark.parametrize("broken", ["read", "file", "database", "truncated"])
def test_what_could_not_be_saved_stays_on_the_server(server, monkeypatch, broken):
    def fail(*a, **k):
        raise OSError("failed")

    if broken == "read":
        server.unreadable = {1, 4, 6}
    elif broken == "file":
        monkeypatch.setattr(migrator, "write_single_email_mbox", fail)
    elif broken == "database":
        monkeypatch.setattr(mail_store, "upsert", fail)
    else:
        real = migrator.write_single_email_mbox
        monkeypatch.setattr(migrator, "write_single_email_mbox", lambda path, raw, *a: real(path, raw[:40], *a))
    result = archiver.archive_by_target("domain", "shop.com")
    assert len(server.mail) == 7 and not server.deleted
    assert (result["failed"], result["server_deleted"]) == (3, 0) and "left on the server" in result["message"]


@pytest.mark.parametrize("kind, target", [("domain", ""), ("domain", "@"), ("sender", "nobody"), ("domain", "a b.com"), ("all", "shop.com")])
def test_refuses_unclear_targets(server, kind, target):
    assert archiver.archive_by_target(kind, target)["success"] is False
    assert len(server.mail) == 7


def test_failed_login_is_reported(server, monkeypatch):
    monkeypatch.setattr(imap_client.IMAPSyncClient, "connect", lambda self: (False, "wrong password"))
    result = archiver.archive_by_target("domain", "shop.com")
    assert result["success"] is False and "wrong password" in result["message"]


def test_sender_names_cannot_run_scripts_on_the_page(server):
    from maildata import create_app
    db.upsert(db.get_db(), "emails", [{"id": "x", "mbox_source": "x", "date": "2024-03-05 12:00:00", "sender": "x');alert(1);//' <a@b.com>"}])
    html = create_app().test_client().get("/senders").get_data(as_text=True)
    assert "openArchiveModal(\"sender\"," in html
    for handler in ("onclick='openArchiveModal", "onchange='handleTagSelect"):
        code = html.split(handler, 1)[1].split("class=")[0]
        assert "\\u0027);alert(1)" in code and "&#39;" not in code
