"""The Archival Agent may only remove the messages it was asked to, and only after saving them."""

import pytest

from maildata import config, db, warehouse_import
from maildata.agents import archival_agent


class FakeMailbox:
    """An IMAP folder that renumbers its messages after every deletion, as real servers do."""

    def __init__(self, capabilities):
        self.capabilities = capabilities
        self.mail = {100 + n * 7: ("old" if n % 2 else "recent") + str(n) for n in range(8)}
        self.deleted, self.writable, self.fail_expunge = set(), False, False

    def login(self, *a):
        return "OK", [b""]

    logout = login

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"']

    def status(self, *a):
        return "OK", [b"INBOX (MESSAGES %d UNSEEN 0)" % len(self.mail)]

    def select(self, folder, readonly=False):
        self.writable = not readonly
        return "OK", [b""]

    def _remove(self, uids):
        for uid in uids & self.deleted:
            del self.mail[uid]
        self.deleted -= uids

    def expunge(self):
        self._remove(set(self.deleted))
        return "OK", [None]

    def close(self):
        if self.writable:
            self.expunge()

    def _answer(self, command, keys, args):
        if command == "SEARCH":
            wanted = [k for k in sorted(keys) if (
                keys[k] in self.deleted if args[-1] == "DELETED" else self.mail[keys[k]].startswith("old"))]
            return "OK", [b" ".join(b"%d" % k for k in wanted)]
        uid = keys.get(int(args[0]))
        if command == "FETCH":
            if uid is None:
                return "OK", [None]
            raw = f"From: a@example.com\r\nTo: me@example.org\r\nDate: Tue, 05 Mar 2024 12:00:00 +0000\r\nSubject: {self.mail[uid]}\r\n\r\nHi"
            return "OK", [(b"1 (UID %d RFC822)" % uid, raw.encode()), b")"]
        assert self.writable
        if command == "STORE":
            self.deleted.add(uid)
        elif command == "EXPUNGE":
            if self.fail_expunge:
                return "NO", [b""]
            self._remove({uid})
        return "OK", [None]

    def _by_number(self, command, *args):
        return self._answer(command, dict(enumerate(sorted(self.mail), 1)), args)

    def uid(self, command, *args):
        return self._answer(command.upper(), {u: u for u in self.mail}, args)

    def search(self, *a):
        return self._by_number("SEARCH", *a)

    def fetch(self, *a):
        return self._by_number("FETCH", *a)

    def store(self, *a):
        return self._by_number("STORE", *a)


@pytest.fixture(params=[("IMAP4REV1", "UIDPLUS"), ("IMAP4REV1",)], ids=["uidplus", "basic"])
def box(request, tmp_path, monkeypatch):
    box = FakeMailbox(request.param)
    account = {"id": "acc", "username": "me@example.org", "password": "x", "host": "imap.invalid", "folders": ["INBOX"]}
    monkeypatch.setattr("imaplib.IMAP4_SSL", lambda *a, **k: box)
    monkeypatch.setattr(archival_agent, "get_configured_accounts", lambda: [account])
    monkeypatch.setattr(archival_agent, "BASE_DIR", tmp_path)
    monkeypatch.setattr(archival_agent, "MAILBOX_DATA_DIR", tmp_path / "MailBoxData")
    monkeypatch.setattr(config, "DATABASE", "duckdb")
    monkeypatch.setattr(warehouse_import, "DATABASE", "duckdb")
    db.init_db()
    db.get_db().execute("DELETE FROM emails")
    return box


def saved():
    return sorted(s for (s,) in db.get_db().execute("SELECT subject FROM emails").fetchall())


@pytest.mark.parametrize("criteria", [{"months": 3}, {"domains": ["example.com"]}])
def test_removes_exactly_what_was_asked(box, criteria):
    result = archival_agent.ArchivalAgent().run(**criteria)
    assert saved() == ["old1", "old3", "old5", "old7"]
    assert sorted(box.mail.values()) == ["recent0", "recent2", "recent4", "recent6"]
    assert (result["total_archived"], result["total_deleted"]) == (4, 4)


def test_leaves_messages_someone_else_marked_as_deleted(box):
    box.deleted.add(100)  # recent0
    result = archival_agent.ArchivalAgent().run(months=3)
    assert "recent0" in box.mail.values() and len(saved()) == 4
    assert result["total_deleted"] == (4 if "UIDPLUS" in box.capabilities else 0)


def test_no_matches_removes_nothing(box):
    box.mail = {1: "recent0", 2: "recent1"}
    box.deleted.add(1)
    archival_agent.ArchivalAgent().run(months=3)
    assert len(box.mail) == 2


def test_keeps_mail_that_could_not_be_saved(box, monkeypatch):
    real = archival_agent.write_single_email_mbox

    def write(path, raw, *a):
        if b"old3" in raw:
            raise OSError("disk full")
        real(path, raw, *a)

    monkeypatch.setattr(archival_agent, "write_single_email_mbox", write)
    archival_agent.ArchivalAgent().run(months=3)
    assert "old3" in box.mail.values() and saved() == ["old1", "old5", "old7"]


def test_keep_on_server_and_dry_run_remove_nothing(box):
    archival_agent.ArchivalAgent().run(months=3, dry_run=True)
    assert len(box.mail) == 8 and saved() == []
    archival_agent.ArchivalAgent().run(months=3, delete_from_server=False)
    assert len(box.mail) == 8 and len(saved()) == 4


def test_unconfirmed_deletion_is_not_counted(box):
    if "UIDPLUS" not in box.capabilities:
        pytest.skip("needs UIDPLUS")
    box.fail_expunge = True
    assert archival_agent.ArchivalAgent().run(months=3)["total_deleted"] == 0
