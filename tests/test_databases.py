"""The same behaviour is expected from the local DuckDB file and from the shared DuckLake."""

import json
from datetime import datetime

import duckdb
import pytest

from ducklake_client import DuckLakeQueryResult
from maildata import config, db, dedup, embeddings, lake_db, threading_engine


class LakeServer:
    """A real DuckLake, answering the way DuckLakeHouse does: JSON in, JSON out."""

    def __init__(self, folder):
        self.con = duckdb.connect()
        try:
            self.con.execute("LOAD ducklake")
        except duckdb.Error:
            self.con.execute("INSTALL ducklake; LOAD ducklake")
        self.con.execute(f"ATTACH 'ducklake:{folder}/meta.db' AS silver (DATA_PATH '{folder}/data')")
        self.queries, self.limit = [], None

    def query(self, sql, params=None, project_id=None, max_rows=5000):
        params = json.loads(json.dumps(params))
        self.queries.append(sql)
        max_rows = self.limit or max_rows
        try:
            self.con.execute(f"USE silver.{project_id}" if project_id else "USE silver")
            rel = self.con.execute(sql, params) if params else self.con.execute(sql)
            rows = rel.fetchall()
        except duckdb.Error as exc:
            return DuckLakeQueryResult({"status": "error", "error": str(exc)})
        return DuckLakeQueryResult({
            "status": "success", "columns": [d[0] for d in rel.description], "types": [str(d[1]) for d in rel.description],
            "rows": json.loads(json.dumps(rows[:max_rows], default=lambda v: v.isoformat())), "truncated": len(rows) > max_rows,
        })

    def create_project(self, project_id, display_name=None, description=""):
        self.con.execute(f"CREATE SCHEMA IF NOT EXISTS silver.{project_id}")
        return {"status": "success"}

    def upload_table_file(self, table, path, mode, project_id):
        assert mode == "append"
        self.con.execute(f"INSERT INTO silver.{project_id}.{table} BY NAME SELECT * FROM read_parquet('{path}')")
        return {"status": "success"}


@pytest.fixture
def lake(tmp_path, monkeypatch):
    (tmp_path / "lake").mkdir()
    server = LakeServer(tmp_path / "lake")
    monkeypatch.setattr(config, "get_ducklake_client", lambda timeout=45: server)
    monkeypatch.setattr(config, "DB_FILE", str(tmp_path / "local.duckdb"))
    monkeypatch.setattr(lake_db, "_ready", False)
    return server


@pytest.fixture(params=config.DATABASE_KINDS)
def database(request, lake, monkeypatch):
    monkeypatch.setattr(config, "DATABASE", request.param)
    db.init_db()
    return request.param


def mail(mail_id, **values):
    return {"id": mail_id, "mbox_source": f"MailBoxData/me_AT_example_com/2024/03/05/{mail_id}.mbox", "date": "2024-03-05",
            "sender": "a@example.com", "subject": "Hello", "body": "text", "btc_wallets": [],
            "message_id": None, "in_reply_to": None, "is_suspicious": False, "scam_confidence": None, **values}


def test_upsert(database):
    con = db.get_db()
    db.upsert(con, "emails", [mail("1", btc_wallets=["x", "y"], subject="it's \"quoted\"; \\ é 😀")])
    db.upsert(con, "emails", [mail("1", subject="second"), mail("2", body="nul\x00 and \ud800 half"), mail("2", subject="last")])
    assert con.execute("SELECT id, subject, btc_wallets, ai_processed, is_archived FROM emails ORDER BY id").fetchall() == [
        ("1", "second", [], False, True), ("2", "last", [], False, True)]
    db.upsert(con, "emails", [mail("1", subject="ignored"), mail("3", subject="first"), mail("3", subject="no")], replace=False)
    assert con.execute("SELECT subject FROM emails ORDER BY id").fetchall() == [("second",), ("last",), ("first",)]
    db.upsert(con, "emails", [])
    with pytest.raises(ValueError):
        db.upsert(con, "emails", [{"id": "1"}, {"id": "2", "subject": "lost"}])
    con.close()


def test_text_survives_exactly(database):
    text = "it's \"quoted\"; \\n \\u0041 é 😀\r\n\ttab ?, $1 -- /* */"
    db.upsert(db.get_db(), "emails", [mail("1", subject=text, body="a\x00b\ud800c")])
    row = db.get_email_by_id("1")
    assert row["subject"] == text and row["body"] == "ab?c"


def test_update_many_rows(database, lake):
    con = db.get_db()
    db.upsert(con, "emails", [mail(str(i)) for i in range(5000)])
    lake.queries.clear()
    db.update_rows(con, "emails", [{"id": str(i), "category": f"c{i}", "scam_confidence": 0.5} for i in range(0, 5000, 2)])
    assert len(lake.queries) <= 2
    assert con.execute("SELECT count(*), count(category), max(scam_confidence) FROM emails").fetchone() == (5000, 2500, 0.5)
    assert con.execute("SELECT category FROM emails WHERE id = '42'").fetchone() == ("c42",)
    con.close()


def test_app_functions(database):
    con = db.get_db()
    db.upsert(con, "emails", [
        mail("1", message_id="m1", subject="Trip", btc_wallets=["w"], is_suspicious=True),
        mail("2", message_id="m2", in_reply_to="m1", subject="Re: Trip", date="2024-03-06"),
        mail("3", message_id="m3", subject="Other", sender="b@other.org", date=None),
    ])
    con.close()
    assert threading_engine.build_and_sync_threads()["total_replies_linked"] == 1
    thread = db.get_email_by_id("2")["thread_id"]
    assert [m["id"] for m in threading_engine.get_conversation_thread(thread)] == ["1", "2"]

    emails, total = db.get_emails(search="trip", year="2024", month="3", limit=1)
    assert total == 2 and emails[0]["id"] == "2"
    assert db.get_stats()["wallets_count"] == 1
    assert db.tag_emails("domain", "other.org", "Work") == 1
    assert {c["category"] for c in db.get_category_groups()} == {"work", "uncategorized"}
    assert db.get_senders_summary()[1] == 2 and db.get_domains_summary()[1] == 2
    assert db.get_timeline_days("2024", "3") and db.get_timeline_months("2024") and db.get_timeline_years()
    assert db.get_mailboxes_by_account() and db.get_all_distinct_sources() and db.get_email_status_counts()["total"] == 3

    synced = datetime(2026, 1, 2, 3, 4, 5)
    db.save_account_record({"id": "a", "last_synced_at": synced})
    db.save_account_record({"id": "a", "last_synced_at": synced, "total_synced": 7})
    assert [(a["total_synced"], a["last_synced_at"], a["folders"]) for a in db.get_all_accounts()] == [(7, synced, ["INBOX"])]
    for sentiment in ("calm", "urgent"):
        db.upsert_thread_summary({"thread_id": thread, "participants": ["a", "b"], "sentiment": sentiment})
    assert db.get_thread_summary(thread)["sentiment"] == "urgent" and len(db.get_recent_thread_summaries()) == 1
    db.save_archival_run({"id": "r"})
    assert isinstance(db.get_archival_runs()[0]["created_at"], datetime)
    db.record_threat_finding({"email_id": "1", "indicators": ["i"]})
    assert isinstance(db.get_threat_findings()[0]["scanned_at"], datetime)

    rules = len(db.get_whitelist())
    added = db.add_to_whitelist("a@example.com", "email", "personal")
    assert isinstance(db.get_whitelist()[0]["created_at"], datetime) and len(db.get_whitelist()) == rules + 1
    assert db.apply_whitelist_to_existing_emails()["unflagged_count"] == 1
    db.remove_from_whitelist(added["id"])
    assert len(db.get_whitelist()) == rules and db.normalize_categories_in_db()["success"]


def test_pages_of_a_search(database, lake):
    con = db.get_db()
    db.upsert(con, "emails", [mail(str(i), date=f"2024-03-0{i}", body="Invoice") for i in range(1, 6)] + [mail("6")])
    con.close()
    pages = [db.get_emails(search="invoice", limit=2, offset=n) for n in (0, 2, 4, 6)]
    assert [[m["id"] for m in page] for page, _ in pages] == [["5", "4"], ["3", "2"], ["1"], []]
    assert [total for _, total in pages] == [5] * 4
    assert "total" not in pages[0][0][0] and pages[0][0][0]["body_snippet"] == "Invoice"
    assert db.get_emails(search="nothing like this") == ([], 0)
    assert db.get_emails(limit=1)[1] == 6

    if database == "ducklake":
        lake.queries.clear()
        db.get_emails(search="invoice")
        assert sum("ILIKE" in str(q) for q in lake.queries) == 1  # each one reads every body


def test_vector_search(database, monkeypatch):
    con = db.get_db()
    db.upsert(con, "emails", [mail("1"), mail("2")])
    con.close()
    near, far = [1.0] + [0.0] * 767, [0.0] * 767 + [1.0]
    monkeypatch.setattr(embeddings, "_embed", lambda texts, model: [near, far][: len(texts)])
    assert embeddings.index_emails_batch() == 2
    assert embeddings.index_emails_batch() == 0
    found = embeddings.vector_search("query")
    assert [round(f["similarity_score"], 3) for f in found] == [1.0, 0.0]


def test_deduplicate(database):
    con = db.get_db()
    db.upsert(con, "emails", [mail("1"), mail("2"), mail("3", subject="Different")])
    con.close()
    assert dedup.deduplicate_database()["duplicates_removed"] == 1


# ---------------------------------------------------------------------------
# DuckLake only
# ---------------------------------------------------------------------------
def test_incomplete_results_are_an_error(lake, monkeypatch):
    lake.create_project(config.DUCKLAKE_DATABASE_PROJECT)
    lake.limit = 2
    with pytest.raises(lake_db.LakeError, match="more rows"):
        lake_db.LakeConnection().execute("FROM range(3)")
    monkeypatch.setattr(lake, "query", lambda *a, **k: DuckLakeQueryResult({"status": "success", "rows": []}))
    with pytest.raises(lake_db.LakeError, match="updated"):
        lake_db.LakeConnection().execute("SELECT 1")


def local_data():
    db.init_db()
    con = db.get_db()
    db.upsert(con, "emails", [mail("1", body="é\n" * 100), mail("2", btc_wallets=None, scam_confidence=0.1)])
    db.upsert(con, "email_embeddings", [{"email_id": "1", "embedding": [0.1] * 768, "model": "m"}])
    con.close()


def test_copy_to_ducklake(lake, monkeypatch):
    local_data()
    assert lake_db.copy_local_database()["emails"] == 2
    with pytest.raises(lake_db.LakeError, match="already has data"):
        lake_db.copy_local_database()
    assert lake_db.copy_local_database(replace=True)["emails"] == 2
    monkeypatch.setattr(config, "DATABASE", "ducklake")
    assert db.get_stats()["total_emails"] == 2 and db.get_stats()["embeddings_count"] == 1


def test_copy_notices_damage(lake, monkeypatch):
    local_data()
    upload = lake.upload_table_file

    def damaged(table, path, **kwargs):
        upload(table, path, **kwargs)
        if table == "emails":
            lake.con.execute(f"UPDATE silver.{config.DUCKLAKE_DATABASE_PROJECT}.emails SET subject = 'x' WHERE id = '2'")
        return {"status": "success"}

    monkeypatch.setattr(lake, "upload_table_file", damaged)
    with pytest.raises(lake_db.LakeError, match="differs"):
        lake_db.copy_local_database()


def test_switching_keeps_the_rest_of_env(tmp_path):
    env = tmp_path / ".env"
    env.write_text("SECRET_KEY='a=b'\n# note\nMAILDATA_DATABASE=duckdb\nX=1\n")
    env.chmod(0o600)
    lake_db.use_database("ducklake", env)
    assert env.read_text() == "SECRET_KEY='a=b'\n# note\nMAILDATA_DATABASE=ducklake\nX=1\n"
    assert env.stat().st_mode & 0o777 == 0o600 and list(tmp_path.iterdir()) == [env]
    env.write_text("X=1")
    lake_db.use_database("ducklake", env)
    assert env.read_text() == "X=1\nMAILDATA_DATABASE=ducklake\n"
