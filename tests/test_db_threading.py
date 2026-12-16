"""Integration tests against a throwaway DuckDB file (see conftest.py)."""

import pytest

from maildata.db import get_db, init_db
from maildata.threading_engine import build_and_sync_threads, get_conversation_thread


@pytest.fixture
def con():
    init_db()
    connection = get_db(read_only=False)
    connection.execute("DELETE FROM emails;")
    yield connection
    try:
        connection.close()
    except Exception:
        pass
    cleanup = get_db(read_only=False)
    cleanup.execute("DELETE FROM emails;")
    cleanup.close()


def _insert(con, eid, date, subject, body, message_id, in_reply_to=None):
    con.execute(
        """
        INSERT INTO emails (id, mbox_source, date, sender, recipient, subject, body, message_id, in_reply_to)
        VALUES (?, 'MailBoxData/test.mbox', ?, 'a@example.com', 'b@example.com', ?, ?, ?, ?);
        """,
        [eid, date, subject, body, message_id, in_reply_to],
    )


def test_init_db_is_idempotent_and_adds_newer_columns(con):
    init_db()
    init_db()
    columns = {row[0] for row in con.execute("DESCRIBE emails;").fetchall()}
    for expected in ("clean_body", "thread_id", "thread_depth", "message_id", "in_reply_to", "is_archived", "is_suspicious"):
        assert expected in columns


def test_build_and_sync_threads_links_reply_chain(con):
    _insert(con, "e1", "2025-01-01 09:00:00", "Project kickoff", "Let's start.", "<root@example.com>")
    _insert(
        con,
        "e2",
        "2025-01-01 10:00:00",
        "Re: Project kickoff",
        "Agreed.\n\nOn Wed, Jan 1, 2025 a@example.com wrote:\n> Let's start.",
        "<reply1@example.com>",
        "<root@example.com>",
    )
    _insert(con, "e3", "2025-01-01 11:00:00", "Re: Re: Project kickoff", "Great.", "<reply2@example.com>", "<reply1@example.com>")
    _insert(con, "e4", "2025-01-02 08:00:00", "Unrelated topic", "Hello.", "<other@example.com>")
    con.close()

    result = build_and_sync_threads()
    assert result["success"] is True
    assert result["total_emails_processed"] == 4
    assert result["total_threads"] == 2
    assert result["max_chain_depth"] == 2

    check = get_db(read_only=True)
    try:
        rows = {r[0]: r[1:] for r in check.execute("SELECT id, thread_id, thread_depth, clean_body FROM emails;").fetchall()}
    finally:
        check.close()

    assert rows["e1"][0] == rows["e2"][0] == rows["e3"][0]
    assert rows["e4"][0] != rows["e1"][0]
    assert [rows[e][1] for e in ("e1", "e2", "e3", "e4")] == [0, 1, 2, 0]
    assert rows["e2"][2] == "Agreed."

    thread = get_conversation_thread(rows["e1"][0])
    assert [m["id"] for m in thread] == ["e1", "e2", "e3"]
