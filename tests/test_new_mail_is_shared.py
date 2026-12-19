"""Every way of fetching mail must also put it in the Warehouse when the database is shared."""

import mailbox
from unittest.mock import MagicMock

import pytest

from maildata import archiver, config, db, imap_client, migrator, warehouse_import as wi
from maildata.agents import archival_agent
from maildata.routes import server_browser
from test_databases import lake  # noqa: F401  (fixture)
from test_warehouse_import import FakeServer

RAW = (b"From: friend@example.com\r\nTo: me@example.org\r\nDate: Tue, 05 Mar 2024 12:00:00 +0000\r\n"
       b"Subject: Photos\r\nMessage-ID: <1@example.com>\r\nMIME-Version: 1.0\r\n"
       b"Content-Type: multipart/mixed; boundary=B\r\n\r\n--B\r\nContent-Type: text/plain\r\n\r\nHi\r\n"
       b"--B\r\nContent-Type: image/png; name=a.png\r\nContent-Disposition: attachment; filename=a.png\r\n\r\npng\r\n--B--\r\n")
ACCOUNT = {"id": "acc", "name": "Test", "username": "me@example.org", "password": "x", "host": "imap.invalid", "folders": ["INBOX"]}


@pytest.fixture
def warehouse(lake, tmp_path, monkeypatch):  # noqa: F811
    server = FakeServer()
    monkeypatch.setattr(config, "DATABASE", "ducklake")
    monkeypatch.setattr(wi, "DATABASE", "ducklake")
    monkeypatch.setattr(wi, "get_ducklake_client", lambda timeout=45: server)
    monkeypatch.setattr(wi, "MANIFEST", tmp_path / "manifest.sqlite3")
    monkeypatch.setattr(wi.time, "sleep", lambda s: None)
    for module in (wi, config, migrator, archival_agent, server_browser):
        monkeypatch.setattr(module, "BASE_DIR", tmp_path)
    for module in (migrator, archiver, archival_agent, server_browser):
        monkeypatch.setattr(module, "MAILBOX_DATA_DIR", tmp_path / "MailBoxData")
    for module in (archival_agent, server_browser):
        monkeypatch.setattr(module, "get_configured_accounts", lambda: [ACCOUNT])

    imap = MagicMock()
    imap.select.return_value = imap.login.return_value = ("OK", [b"1"])
    imap.search.return_value = ("OK", [b"1"])
    imap.list.return_value = ("OK", [b'(\\HasNoChildren) "/" "INBOX"'])
    imap.fetch.return_value = ("OK", [(b"1 (UID 7 RFC822)", RAW)])
    imap.uid.side_effect = lambda command, *a: ("OK", [b"7"] if command == "SEARCH" else [(b"1 (UID 7 RFC822)", RAW)])
    monkeypatch.setattr("imaplib.IMAP4_SSL", lambda *a, **k: imap)
    monkeypatch.setattr(archiver, "analyze_with_ollama", lambda *a, **k: {"category": "personal"})
    monkeypatch.setattr(archiver, "generate_ollama_embeddings", lambda texts: None)
    db.init_db()
    server.home = tmp_path
    return server


def sync():
    return imap_client.IMAPSyncClient(dict(ACCOUNT)).sync_folder("INBOX")[1]


def smart_archive():
    return archiver.run_smart_archival(ACCOUNT, delete_from_server=False)["message"]


def agent():
    return archival_agent.ArchivalAgent().run(delete_from_server=False)["message"]


def browser():
    return server_browser.execute_server_archive("acc", "INBOX", ["7"], delete_from_server=False)["message"]


def migration():
    box = mailbox.mbox(str(config.BASE_DIR / "old.mbox"))
    box.add(RAW)
    box.close()
    con = db.get_db()
    db.upsert(con, "emails", [{"id": "old_0", "mbox_source": "old.mbox", "date": "2024-03-05 12:00:00",
                               "sender": "friend@example.com", "recipient": "me@example.org", "subject": "Photos"}])
    return migrator.migrate_single_mbox_source("old.mbox", embed_with_ollama=False, deep_scam_scan=False)["message"]


@pytest.mark.parametrize("fetch", [sync, smart_archive, agent, browser, migration])
def test_fetched_mail_is_sent(warehouse, fetch):
    message = fetch()
    assert "Sent to the Warehouse" in message, message
    (source,), = db.get_db().execute("SELECT mbox_source FROM emails").fetchall()
    stored = wi.warehouse_path(source)
    assert stored.startswith("MailBoxData/") and "/2024/03/05/" in stored
    folder = stored.removesuffix(".mbox")
    name = folder.rsplit("/", 1)[-1]
    assert set(warehouse.files) == {stored, f"{folder}/a.png", f"{folder}/{name}.md", f"{folder}/{name}.json"}
    assert warehouse.files[stored] == (warehouse.home / source).read_bytes()
    # The attachment is listed in the silver table: a picture, so without Markdown
    rows = db.get_db().execute("SELECT id, mbox_source, name, markdown, note FROM email_attachments").fetchall()
    assert rows == [(f"{folder}/a.png", source, "a.png", None, "a picture: not converted")]


def test_failed_upload_is_tried_again_next_time(warehouse):
    warehouse.down = 99
    message = sync()
    assert "will be sent next time" in message and "1 messages" in message
    assert not warehouse.files and db.get_stats()["total_emails"] == 1
    warehouse.down = 0
    other = warehouse.home / "MailBoxData/me_AT_example_org/2024/03/06/new.mbox"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"From a\n" + RAW)
    assert wi.share_new_mail(["MailBoxData/me_AT_example_org/2024/03/06/new.mbox"]) == " Sent to the Warehouse."
    assert sum(name.endswith(".mbox") for name in warehouse.files) == 2
    calls = warehouse.calls
    assert wi.share_new_mail(["MailBoxData/me_AT_example_org/2024/03/06/new.mbox"]) and warehouse.calls == calls


def test_mail_is_still_sent_when_the_mail_server_drops_out(warehouse, monkeypatch):
    monkeypatch.setattr(imap_client, "save_account_record", MagicMock(side_effect=OSError("gone")))
    assert "Sync error" in sync() and warehouse.files
