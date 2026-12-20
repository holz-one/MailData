"""Mail is kept the same way with DuckDB and DuckLake: the same columns, files, categories and conversations."""

import email
from email.message import EmailMessage

import pytest

from maildata import categories, config, create_app, db, embeddings, mail_store, threading_engine, warehouse_import as wi
from maildata.mail_store import Fetched, save_messages
from test_databases import lake  # noqa: F401  (fixture)
from test_warehouse_import import FakeServer

ME = {"id": "acc", "username": "me@example.org"}


def message(number, subject="Trip", sender="friend@example.com", to="me@example.org", body="Hello", attachments=(), **headers):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    msg["Date"] = f"Tue, 05 Mar 2024 12:{number:02d}:00 +0000"
    msg["Message-ID"] = f"<{number}@example.com>"
    for name, value in headers.items():
        msg[name.replace("_", "-")] = value
    msg.set_content(body)
    for name, text in attachments:
        msg.add_attachment(text, filename=name)
    return msg.as_bytes()


@pytest.fixture(params=["duckdb", "ducklake"])
def store(request, tmp_path, monkeypatch):
    server = FakeServer()
    if request.param == "ducklake":
        request.getfixturevalue("lake")
    for module in (config, wi):
        monkeypatch.setattr(module, "DATABASE", request.param)
        monkeypatch.setattr(module, "BASE_DIR", tmp_path)
    monkeypatch.setattr(wi, "get_ducklake_client", lambda timeout=45: server)
    monkeypatch.setattr(wi, "MANIFEST", tmp_path / "manifest.sqlite3")
    monkeypatch.setattr(wi.time, "sleep", lambda s: None)
    monkeypatch.setattr(categories, "own_addresses", lambda: {"me@example.org"})
    db.init_db()
    con = db.get_db()
    for table in ("emails", "email_attachments", "email_categories", "email_embeddings", "email_server_state", "category_rules"):
        con.execute(f"DELETE FROM {table}")
    con.close()
    server.kind, server.home = request.param, tmp_path
    return server


def query(sql, *args):
    con = db.get_db()
    try:
        return con.execute(sql, list(args)).fetchall()
    finally:
        con.close()


def files_kept(store):
    """{path: content} of where the mail is kept: this computer, or the Warehouse."""
    if store.kind == "ducklake":
        return store.files
    return {str(p.relative_to(store.home)): p.read_bytes() for p in (store.home / "MailBoxData").rglob("*") if p.is_file()}


def test_the_same_files_and_rows_in_both(store):
    kept, = save_messages([Fetched(message(1, attachments=[("notes.txt", "Bring boots")]), ME, "INBOX", ["\\Flagged"])])
    assert kept.new and not kept.error
    base = wi.warehouse_path(kept.mbox_source).removesuffix(".mbox")
    name = base.rsplit("/", 1)[-1]
    assert base.startswith("MailBoxData/me@example.org/2024/03/05/")
    assert {f"{base}.mbox", f"{base}/notes.txt", f"{base}/{name}.md", f"{base}/{name}.json"} <= set(files_kept(store))
    (body, depth, starred), = query("SELECT e.body, e.thread_depth, c.starred_flagged FROM emails e JOIN email_categories c ON c.email_id = e.id")
    assert "Hello" in body and depth == 0 and starred is True
    (email_id, text), = query("SELECT email_id, markdown FROM email_attachments")
    assert email_id == kept.email_id and "Bring boots" in text


def test_moving_to_the_warehouse_sends_what_is_here(store, monkeypatch):
    if store.kind != "duckdb":
        pytest.skip("starts from a local database")
    save_messages([Fetched(message(1, attachments=[("notes.txt", "Bring boots")]), ME)])
    here = files_kept(store)
    monkeypatch.setattr(wi, "prepare", lambda *a, **k: pytest.fail("converted again"))
    result = wi.import_mailboxes()
    assert (result["status"], result["mailboxes"]) == ("success", 1)
    assert store.files == here


def test_a_changed_local_file_is_converted_again(store):
    if store.kind != "duckdb":
        pytest.skip("only about files on this computer")
    kept, = save_messages([Fetched(message(1, attachments=[("notes.txt", "Bring boots")]), ME)])
    data = wi.find_local(kept.mbox_source).read_bytes()
    assert wi.read_prepared(kept.mbox_source, data)
    assert wi.read_prepared(kept.mbox_source, data + b"x") is None
    (wi.local_file(kept.mbox_source).with_suffix("") / "notes.txt").write_text("changed")
    assert wi.read_prepared(kept.mbox_source, data) is None


def test_mail_of_an_older_version_is_brought_up_to_date(store):
    if store.kind != "duckdb":
        pytest.skip("only about files on this computer")
    source = "MailBoxData/me_AT_example_org/2024/03/05/msg_1.mbox"
    old = store.home / source
    old.parent.mkdir(parents=True)
    old.write_bytes(b"From a\n" + message(1, body="Hi there", attachments=[("notes.txt", "Bring boots")]))
    con = db.get_db()
    db.upsert(con, "emails", [{"id": "x", "mbox_source": source, "message_id": "1@example.com", "body": "old"}])
    con.close()
    assert wi.find_mailboxes() == [source] and mail_store.read_stored(source)
    result = wi.prepare_local(wi.find_mailboxes(), body=True)
    assert (result["mailboxes"], result["moved"], result["errors"]) == (1, 1, {})
    assert not old.exists() and (store.home / "MailBoxData/me@example.org/2024/03/05/msg_1/notes.txt").exists()
    assert not (store.home / "MailBoxData/me_AT_example_org").exists()
    assert "Hi there" in query("SELECT body FROM emails")[0][0] and len(query("SELECT * FROM email_attachments")) == 1
    assert wi.prepare_local(wi.find_mailboxes(), body=True)["already_done"] == 1


def test_nothing_is_stored_twice(store):
    raw = message(1)
    first, again = save_messages([Fetched(raw, ME), Fetched(raw, ME)])
    later, = save_messages([Fetched(raw.replace(b"\n", b"\r\n"), ME)])
    assert (first.new, again.new, later.new) == (True, False, False)
    assert first.email_id == again.email_id == later.email_id and len(query("SELECT id FROM emails")) == 1
    changed, = save_messages([Fetched(message(1, body="Another text"), ME)])  # the same Message-ID, but not the same message
    assert changed.new


def test_same_message():
    raw = message(1, subject="A long subject " * 9, attachments=[("a.txt", "From here on\nx")])
    unfolded = raw.replace(b"\n ", b" ")
    assert mail_store.same_message(b"From a\n" + raw + b"\n", raw)
    assert mail_store.same_message(unfolded.replace(b"\n", b"\r\n"), raw)
    for other in (raw[:-40], raw.replace(b"Hello", b"Hallo"), raw.replace(b"friend@", b"fiend@"), b"", None):
        assert not mail_store.same_message(other, raw)


def test_new_mail_joins_its_conversation(store):
    save_messages([Fetched(message(1, "Trip"), ME)])
    (thread,), = query("SELECT thread_id FROM emails")
    save_messages([
        Fetched(message(3, "Re: Trip", References="<1@example.com> <2@example.com>"), ME),  # 2 was never fetched
        Fetched(message(2, "Re: Trip", In_Reply_To="<1@example.com>"), ME)])
    save_messages([Fetched(message(4, "RE: Trip", sender="me@example.org", to="friend@example.com"), ME)])  # without headers
    assert {t for (t,) in query("SELECT thread_id FROM emails")} == {thread}
    assert [m["message_id"] for m in threading_engine.get_conversation_thread(thread)] == [f"{n}@example.com" for n in (1, 2, 3, 4)]


def test_a_conversation_whose_start_arrives_last(store):
    save_messages([Fetched(message(3, "Re: Trip", In_Reply_To="<2@example.com>", References="<1@example.com> <2@example.com>"), ME)])
    save_messages([Fetched(message(1, "Trip"), ME)])
    assert len(query("SELECT DISTINCT thread_id FROM emails")) == 1


def test_the_same_subject_is_not_a_conversation(store):
    save_messages([Fetched(message(n, "Security alert", sender="alerts@bank.example"), ME) for n in (1, 2)])
    save_messages([Fetched(message(3, "Re: Security alert", sender="stranger@else.example"), ME)])
    late = message(4, "Re: Security alert", sender="alerts@bank.example").replace(b"05 Mar 2024", b"05 Mar 2025")
    save_messages([Fetched(late, ME)])
    assert len(query("SELECT DISTINCT thread_id FROM emails")) == 4


def test_linking_everything_again(store):
    save_messages([Fetched(message(1, "Trip"), ME), Fetched(message(2, "Re: Trip", In_Reply_To="<1@example.com>"), ME)]
                  + [Fetched(message(n, "Security alert", sender="alerts@bank.example"), ME) for n in (3, 4)])
    con = db.get_db()
    try:
        # As an older version left it: its own ids, and one conversation for all alerts
        con.execute("UPDATE emails SET thread_id = CASE WHEN subject LIKE '%Trip' THEN 'th_trip' ELSE 'th_alerts' END")
        assert threading_engine.link_threads(con)["linked"] == 0
        assert threading_engine.link_threads(con, everything=True, dry_run=True)["linked"] == 2
        assert con.execute("SELECT count(DISTINCT thread_id) FROM emails").fetchone() == (2,)
        assert threading_engine.link_threads(con, everything=True)["linked"] == 2
        assert con.execute("SELECT count(DISTINCT thread_id), count(*) FILTER (thread_id = 'th_trip') FROM emails").fetchone() == (3, 2)
    finally:
        con.close()


def test_rules_sort_new_mail_at_once(store):
    categories.add_rule("example.com", "family")
    save_messages([Fetched(message(1), ME)])
    emails, _ = db.get_emails(category="family")
    assert [e["categories"] for e in emails] == [["family"]] and db.get_emails(category="uncategorized")[1] == 0
    db.tag_emails("domain", "example.com", "school")
    assert db.get_emails()[0][0]["categories"] == ["school", "family"]
    groups = {g["category"]: g["count"] for g in db.get_category_groups()}
    assert groups == {"school": 1, "family": 1}


def test_conversations_in_the_app(store):
    save_messages([Fetched(message(1, "Trip"), ME), Fetched(message(2, "Re: Trip", In_Reply_To="<1@example.com>"), ME), Fetched(message(3, "Other"), ME)])
    rows, total = db.get_emails(conversations=True)
    assert total == 2 and [(r["subject"], r["thread_count"]) for r in rows] == [("Other", 1), ("Re: Trip", 2)]
    assert db.get_emails(conversations=True, limit=1, offset=5) == ([], 2)
    assert db.get_emails(thread=rows[1]["thread_id"])[1] == 2
    client = create_app().test_client()
    page = client.get("/emails?view=conversations").get_data(as_text=True)
    assert "2 in conversation" in page
    page = client.get(f"/emails/{rows[1]['id']}").get_data(as_text=True)
    assert "Conversation Thread (2 messages" in page
    for path in ("/categories", "/senders", "/senders?tab=domains&category=uncategorized", "/accounts", "/server-browser", "/intelligence/threads"):
        assert client.get(path).status_code == 200, path


def test_search_compares_only_vectors_of_one_model(store, monkeypatch):
    save_messages([Fetched(message(n, f"Mail {n}", body=f"body {n}", attachments=[("a.txt", f"attached {n}")]), ME) for n in (1, 2)])
    asked = []

    def embed(texts, model):
        asked.append((model, texts))
        return [[1.0 if (model == "old") == (k == 0) else 0.0 for k in range(768)] for _ in texts]
    monkeypatch.setattr(embeddings, "_embed", embed)
    monkeypatch.setattr(embeddings, "active_model", lambda: "old")
    assert embeddings.index_emails(limit=1) == 1
    monkeypatch.setattr(embeddings, "active_model", lambda: "new")
    assert embeddings.index_emails() == 1 and "attached" in asked[-1][1][0]
    found = embeddings.vector_search("anything")
    assert len(found) == 2 and all(f["similarity_score"] == pytest.approx(1) for f in found)
    assert embeddings.index_emails(rebuild=True) == 1 and query("SELECT DISTINCT model FROM email_embeddings") == [("new",)]


def test_mail_is_not_sent_to_the_cloud_unless_asked(monkeypatch):
    monkeypatch.setattr(embeddings, "GEMINI_API_KEY", "key")
    monkeypatch.setattr(embeddings, "generate_gemini_embeddings", lambda *a, **k: pytest.fail("sent to the cloud"))
    for provider in ("auto", "ollama", "none"):
        monkeypatch.setattr(embeddings, "EMBEDDING_PROVIDER", provider)
        embeddings.get_embeddings_for_texts(["private"])
        assert embeddings._embed(["private"], "gemini-text-embedding-004") is None


def test_an_older_local_database_gets_the_new_columns(tmp_path):
    import duckdb
    con = duckdb.connect(str(tmp_path / "old.duckdb"))
    con.execute("CREATE TABLE emails (id VARCHAR PRIMARY KEY, mbox_source VARCHAR, body VARCHAR)")
    con.execute("CREATE TABLE email_embeddings (email_id VARCHAR PRIMARY KEY, embedding FLOAT[768], model VARCHAR)")
    con.execute("INSERT INTO emails VALUES ('a', 'x', 'kept')")
    con.execute("INSERT INTO email_embeddings SELECT 'a', list_transform(range(768), lambda i: 0.5)::FLOAT[768], 'm'")
    for table in ("emails", "email_embeddings"):
        db.update_table(con, table)
        kinds = {r[0]: r[1] for r in con.execute(f"DESCRIBE {table}").fetchall()}
        assert set(kinds) == set(db.TABLES[table])
    assert kinds["embedding"] == "FLOAT[]"
    assert con.execute("SELECT body, thread_depth FROM emails").fetchone() == ("kept", 0)
    assert len(con.execute("SELECT embedding FROM email_embeddings").fetchone()[0]) == 768


def test_reference_ids():
    msg = email.message_from_bytes(b"References: <a@x> <b@x>\n <a@x>\n\nHi")
    assert mail_store.reference_ids(msg) == ["a@x", "b@x"]


def test_unknown_categories_are_refused():
    assert mail_store.clean_categories("Marketing, spam") == ["marketing", "spam"]
    with pytest.raises(ValueError):
        mail_store.clean_categories(["everything"])
