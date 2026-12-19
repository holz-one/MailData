"""Archiving to DuckLake adds each message once."""

from types import SimpleNamespace

import duckdb
import pytest

from maildata import ducklake_service
from maildata.db import create_table_sql


class Lake:
    """Stands in for the server, with a real DuckDB behind it."""

    def __init__(self):
        self.con = duckdb.connect()
        self.con.execute("ATTACH ':memory:' AS silver; CREATE SCHEMA silver.mailboxdata")
        self.fail_on = None
        self.writes = 0

    def _names(self):
        return [r[0] for r in self.con.execute(
            "SELECT table_name FROM duckdb_tables() WHERE database_name = 'silver'").fetchall()]

    def get_project_details(self, project_id=None, files_limit=None):
        if self.fail_on == "details":
            return {"status": "error", "error": "server is down"}
        return {"project": {"tables": [
            {"table_name": n, "tier": "silver", "schema": [{"name": "mbox_source"}]} for n in self._names()
        ]}}

    def query(self, sql, params=None):
        if self.fail_on == "query":
            return SimpleNamespace(status="error", rows=[], truncated=False, error="server is down")
        rows = [list(r) for r in self.con.execute(sql, params or []).fetchall()]
        return SimpleNamespace(status="success", rows=rows, truncated=self.fail_on == "truncated", error=None)

    def write_table(self, table, records, mode="append"):
        self.writes += 1
        if self.fail_on == self.writes:
            return {"status": "error", "error": "disk full"}
        if table not in self._names():
            columns = ", ".join(f"{k} {'INTEGER' if isinstance(v, int) else 'VARCHAR'}" for k, v in records[0].items())
            self.con.execute(f'CREATE TABLE silver.mailboxdata."{table}" ({columns})')
        marks = ", ".join("?" * len(records[0]))
        self.con.executemany(f'INSERT INTO silver.mailboxdata."{table}" VALUES ({marks})', [list(r.values()) for r in records])
        return {"status": "success"}

    def flush_inlined(self, table):
        pass

    def ids(self, table):
        return sorted(r[0] for r in self.con.execute(f'SELECT id FROM silver.mailboxdata."{table}"').fetchall())


@pytest.fixture
def lake(monkeypatch):
    fake = Lake()
    monkeypatch.setattr(ducklake_service, "get_ducklake_client", lambda timeout=45: fake)
    return fake


@pytest.fixture
def mail(monkeypatch, tmp_path):
    path = str(tmp_path / "emails.duckdb")
    monkeypatch.setattr(ducklake_service, "get_db", lambda read_only=False: duckdb.connect(path))

    def run(sql, params=None):
        with duckdb.connect(path) as con:
            return con.execute(sql, params or []).fetchall()

    run(create_table_sql("emails"))

    def add(id, category="work", message_id=None, source=None):
        run("INSERT INTO emails (id, category, message_id, mbox_source, sender, date, is_archived) VALUES (?, ?, ?, ?, 'a@example.com', '2024-01-01', FALSE)",
            [id, category, f"<{id}>" if message_id is None else message_id, source or f"{id}.mbox"])

    return SimpleNamespace(run=run, add=add)


def archive(**kwargs):
    return ducklake_service.archive_emails_to_ducklake(upload_raw_mbox=False, **(kwargs or {"category": "work"}))


def test_archiving_twice_adds_each_message_once(lake, mail):
    for i in range(5):
        mail.add(f"m{i}")
    assert archive(category="work", batch_size=2)["archived_count"] == 5
    mail.add("m5")
    again = archive(category="work", batch_size=2)
    assert (again["archived_count"], again["already_archived_count"]) == (1, 5)
    assert "5 email(s) were already archived" in again["message"]
    assert lake.ids("work") == [f"m{i}" for i in range(6)]
    assert mail.run("SELECT count(*) FROM emails WHERE NOT is_archived") == [(0,)]


def test_a_changed_category_does_not_repeat_a_message(lake, mail):
    mail.add("m")
    archive()
    mail.run("UPDATE emails SET category = 'legal'")
    assert archive(category="legal")["already_archived_count"] == 1
    assert lake._names() == ["work"]


def test_a_new_id_from_another_import_does_not_repeat_a_message(lake, mail):
    mail.add("old", message_id="<x>", source="a.mbox")
    archive()
    mail.run("UPDATE emails SET id = 'new'")
    assert archive()["archived_count"] == 0


def test_different_messages_are_all_kept(lake, mail):
    """The same message in two mailboxes, and messages without a Message-ID."""
    mail.add("a", message_id="<x>", source="a.mbox")
    mail.add("n1", message_id="", source="c.mbox")
    archive()
    mail.add("b", message_id="<x>", source="b.mbox")
    mail.add("n2", message_id="", source="c.mbox")
    assert archive()["archived_count"] == 2
    assert lake.ids("work") == ["a", "b", "n1", "n2"]


def test_retry_after_a_failed_batch_adds_only_the_rest(lake, mail):
    for i in range(4):
        mail.add(f"m{i}")
    lake.fail_on = 2
    with pytest.raises(RuntimeError, match="disk full"):
        archive(category="work", batch_size=2)
    lake.fail_on = None
    result = archive(category="work", batch_size=2)
    assert (result["archived_count"], result["already_archived_count"]) == (2, 2)
    assert lake.ids("work") == ["m0", "m1", "m2", "m3"]


@pytest.mark.parametrize("failure", ["details", "query", "truncated"])
def test_nothing_is_written_or_deleted_when_the_check_fails(lake, mail, failure):
    mail.add("m")
    lake.fail_on = failure
    with pytest.raises(RuntimeError, match="[Nn]othing"):
        archive(category="work", delete_from_local_db=True)
    assert lake.writes == 0
    assert mail.run("SELECT count(*) FROM emails WHERE NOT is_archived") == [(1,)]


def test_with_the_live_tables_in_ducklake_archiving_only_marks_them(lake, mail, monkeypatch):
    """No copy tables, and the only full copy of the emails is never deleted."""
    monkeypatch.setattr(ducklake_service.config, "DATABASE", "ducklake")
    mail.add("m1")
    mail.add("m2", category="legal")
    result = archive(category="work", delete_from_local_db=True)
    assert result["status"] == "success" and result["archived_count"] == 1
    assert lake.writes == 0 and lake._names() == []
    assert mail.run("SELECT id, is_archived FROM emails ORDER BY id") == [("m1", True), ("m2", False)]

    lake.con.execute(create_table_sql("emails", lake=True).replace("EXISTS emails", "EXISTS silver.mailboxdata.emails"))
    lake.con.execute("INSERT INTO silver.mailboxdata.emails (id, category, is_archived) VALUES ('m1', 'work', true), ('m2', 'legal', false)")
    page = ducklake_service.get_lakehouse_emails
    assert [e["id"] for e in page()["emails"]] == ["m1"] and page(category="legal")["total"] == 0


def test_live_tables_are_not_taken_for_archive_tables():
    tables = [{"table_name": n, "schema": [{"name": "mbox_source"}]} for n in ("emails", "email_attachments", "work")]
    sql = ducklake_service.emails_source(tables)
    assert '"work"' in sql and '"emails"' not in sql and "attachments" not in sql
    assert ducklake_service.sanitize_category_table("Emails") == "emails_mail"
