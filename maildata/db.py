import gc
import os
import sys
import atexit
import json
import duckdb
from datetime import datetime
from maildata import config


def _suppress_nanobind_shutdown_noise():
    """Silences cosmetic nanobind C++ debug leak warnings on Python 3.13 during interpreter teardown."""
    try:
        sys.stdout.flush()
        sys.stderr.flush()
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, 2)
        os.close(devnull)
    except Exception:
        pass


atexit.register(_suppress_nanobind_shutdown_noise)


# Every table and column, as {table: {column: (type, default)}}. The first column is the key.
# The local DuckDB file and DuckLake (so its Parquet files) have the same columns, in this order and of these types.
# A new column goes at the end of its table: that is where existing databases get it.
TABLES = {
    "emails": {
        "id": ("VARCHAR", None),
        "mbox_source": ("VARCHAR", None),
        "date": ("VARCHAR", None),
        "sender": ("VARCHAR", None),
        "recipient": ("VARCHAR", None),
        "subject": ("VARCHAR", None),
        "body": ("VARCHAR", None),
        "btc_wallets": ("VARCHAR[]", None),
        "category": ("VARCHAR", None),
        "ai_processed": ("BOOLEAN", "false"),
        "is_suspicious": ("BOOLEAN", "false"),
        "scam_type": ("VARCHAR", None),
        "scam_confidence": ("FLOAT", None),
        "scam_analysis": ("VARCHAR", None),
        "is_archived": ("BOOLEAN", "true"),
        "message_id": ("VARCHAR", None),
        "in_reply_to": ("VARCHAR", None),
        "thread_id": ("VARCHAR", None),
        "clean_body": ("VARCHAR", None),
        "thread_depth": ("INTEGER", "0"),
        "reference_ids": ("VARCHAR[]", None),  # the Message-IDs in the References header, oldest first
    },
    "accounts": {
        "id": ("VARCHAR", None),
        "name": ("VARCHAR", None),
        "provider": ("VARCHAR", None),
        "username": ("VARCHAR", None),
        "host": ("VARCHAR", None),
        "port": ("INTEGER", None),
        "ssl": ("BOOLEAN", None),
        "folders": ("VARCHAR[]", None),
        "last_synced_at": ("TIMESTAMP", None),
        "total_synced": ("INTEGER", "0"),
        "status": ("VARCHAR", "'configured'"),
    },
    "email_embeddings": {
        "email_id": ("VARCHAR", None),
        "embedding": ("FLOAT[]", None),
        "model": ("VARCHAR", None),
        "created_at": ("TIMESTAMP", "CURRENT_TIMESTAMP"),
    },
    "email_whitelist": {
        "id": ("VARCHAR", None),
        "pattern": ("VARCHAR", None),
        "type": ("VARCHAR", "'domain'"),
        "category": ("VARCHAR", "'work'"),
        "notes": ("VARCHAR", None),
        "created_at": ("TIMESTAMP", "CURRENT_TIMESTAMP"),
    },
    "thread_summaries": {
        "thread_id": ("VARCHAR", None),
        "subject": ("VARCHAR", None),
        "email_count": ("INTEGER", None),
        "first_date": ("VARCHAR", None),
        "last_date": ("VARCHAR", None),
        "participants": ("VARCHAR[]", None),
        "summary": ("VARCHAR", None),
        "key_insights": ("VARCHAR", None),
        "action_items": ("VARCHAR[]", None),
        "sentiment": ("VARCHAR", None),
        "updated_at": ("TIMESTAMP", "CURRENT_TIMESTAMP"),
    },
    "threat_findings": {
        "id": ("VARCHAR", None),
        "email_id": ("VARCHAR", None),
        "mbox_source": ("VARCHAR", None),
        "date": ("VARCHAR", None),
        "sender": ("VARCHAR", None),
        "subject": ("VARCHAR", None),
        "threat_type": ("VARCHAR", None),
        "risk_level": ("VARCHAR", None),
        "confidence": ("FLOAT", None),
        "indicators": ("VARCHAR[]", None),
        "summary": ("VARCHAR", None),
        "scanned_at": ("TIMESTAMP", "CURRENT_TIMESTAMP"),
    },
    "email_attachments": {
        "id": ("VARCHAR", None),  # the attachment's path in the Warehouse
        "email_id": ("VARCHAR", None),
        "mbox_source": ("VARCHAR", None),
        "name": ("VARCHAR", None),
        "content_type": ("VARCHAR", None),
        "size_bytes": ("BIGINT", None),
        "sha256": ("VARCHAR", None),
        "markdown_path": ("VARCHAR", None),  # its Markdown in the Warehouse, if it could be converted
        "markdown": ("VARCHAR", None),
        "converter": ("VARCHAR", None),
        "note": ("VARCHAR", None),
        "converted_at": ("TIMESTAMP", None),
    },
    # One row per email: each category true or false (see maildata/categories.py). Empty means not known.
    "email_categories": {
        "email_id": ("VARCHAR", None),
        "work": ("BOOLEAN", None),
        "bank": ("BOOLEAN", None),
        "finance": ("BOOLEAN", None),
        "marketing": ("BOOLEAN", None),
        "sales": ("BOOLEAN", None),
        "receipts": ("BOOLEAN", None),
        "school": ("BOOLEAN", None),
        "family": ("BOOLEAN", None),
        "services": ("BOOLEAN", None),
        "starred_flagged": ("BOOLEAN", None),  # from the mail server; empty if it no longer has the message
        "spam": ("BOOLEAN", None),
        "scams": ("BOOLEAN", None),
        "jobs": ("BOOLEAN", None),
        "subscription": ("BOOLEAN", None),
        "by_rule": ("VARCHAR[]", None),  # the categories a rule turned on, e.g. ['work']
        "by_ai": ("VARCHAR[]", None),  # the categories the AI turned on, so rules can change without asking it again
        "model": ("VARCHAR", None),
        "version": ("INTEGER", None),
        "categorized_at": ("TIMESTAMP", None),
    },
    # What the mail server said about a message: the folders holding it, and its flags (\Flagged = starred)
    "email_server_state": {
        "email_id": ("VARCHAR", None),
        "account": ("VARCHAR", None),
        "folders": ("VARCHAR[]", None),
        "flags": ("VARCHAR[]", None),
        "checked_at": ("TIMESTAMP", None),
    },
    # Addresses or domains that always turn a category on, for the sender or a recipient
    "category_rules": {
        "id": ("VARCHAR", None),
        "pattern": ("VARCHAR", None),
        "category": ("VARCHAR", None),
        "notes": ("VARCHAR", None),
        "created_at": ("TIMESTAMP", "CURRENT_TIMESTAMP"),
    },
    "archival_runs": {
        "id": ("VARCHAR", None),
        "account_id": ("VARCHAR", None),
        "account_name": ("VARCHAR", None),
        "filter_type": ("VARCHAR", None),
        "filter_criteria": ("VARCHAR", None),
        "total_scanned": ("INTEGER", None),
        "total_archived": ("INTEGER", None),
        "total_deleted": ("INTEGER", None),
        "details_json": ("VARCHAR", None),
        "created_at": ("TIMESTAMP", "CURRENT_TIMESTAMP"),
    },
}

DEFAULT_WHITELIST = [
    ("wl_mahdilaw", "*@mahdilaw.com", "domain", "legal", "Immigration legal counsel"),
    ("wl_nccm", "*@nccm.ca", "domain", "subscriptions", "National Council of Canadian Muslims newsletter"),
    ("wl_bholz_tpl", "*@torontopubliclibrary.ca", "domain", "personal", "Mother (Barbara Holz) - Toronto Public Library"),
    ("wl_bholz_rogers", "bholz@rogers.com", "email", "personal", "Mother (Barbara Holz)"),
    ("wl_bholz_bell", "bholz@bell.net", "email", "personal", "Mother (Barbara Holz)"),
    ("wl_ges", "*@ges.com", "domain", "work", "Employer / AV Production"),
    ("wl_psav", "*@psav.com", "domain", "work", "Employer / AV Production"),
    ("wl_apple", "*@apple.com", "domain", "receipts", "Apple receipts and notices"),
    ("wl_amazon", "*@amazon.com", "domain", "receipts", "Amazon orders and receipts"),
    ("wl_amazon_ca", "*@amazon.ca", "domain", "receipts", "Amazon Canada orders and receipts"),
    ("wl_paypal", "*@paypal.com", "domain", "receipts", "PayPal receipts"),
]


def get_db(read_only: bool = False):
    """A connection to the configured database: the local DuckDB file, or the shared DuckLake."""
    if config.DATABASE == "ducklake":
        from maildata.lake_db import LakeConnection

        return LakeConnection()
    try:
        return duckdb.connect(config.DB_FILE, read_only=False)
    except Exception:
        return duckdb.connect(config.DB_FILE, read_only=True)


def create_table_sql(table: str, lake: bool = False) -> str:
    """The only difference: DuckLake has no primary keys. upsert() keeps keys unique there."""
    columns = []
    for i, (name, (kind, default)) in enumerate(TABLES[table].items()):
        key = " PRIMARY KEY" if i == 0 and not lake else ""
        columns.append(f"{name} {kind}{f' DEFAULT {default}' if default else ''}{key}")
    return f"CREATE TABLE IF NOT EXISTS {table} ({', '.join(columns)})"


def update_table(con, table: str) -> None:
    """Brings a table made by an older version up to date: adds columns it lacks and corrects their types."""
    have = {r[0]: r[1] for r in con.execute(f"DESCRIBE {table}").fetchall()}
    for name, (kind, default) in TABLES[table].items():
        if name not in have:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}{f' DEFAULT {default}' if default else ''}")
        elif kind == "FLOAT[]" and have[name] != kind:  # FLOAT[768] before
            con.execute(f"ALTER TABLE {table} ALTER COLUMN {name} TYPE {kind}")


def _batches(rows: list[dict], max_rows: int = 2000, max_bytes: int = 8_000_000):
    """The rows as JSON arrays of a size one statement can take."""
    def clean(value):
        # Mail can hold characters that a database text column can't
        return value.replace("\x00", "").encode("utf-8", "replace").decode() if isinstance(value, str) else value

    batch, size = [], 0
    for row in rows:
        item = json.dumps({k: [clean(x) for x in v] if isinstance(v, (list, tuple)) else clean(v) for k, v in row.items()}, default=str)
        if batch and (len(batch) >= max_rows or size + len(item) > max_bytes):
            yield f"[{','.join(batch)}]"
            batch, size = [], 0
        batch.append(item)
        size += len(item)
    if batch:
        yield f"[{','.join(batch)}]"


def _rows_source(table: str, columns: list[str]) -> str:
    """SQL that turns one JSON parameter into typed rows."""
    types = json.dumps([{c: TABLES[table][c][0] for c in columns}])
    return f"(SELECT unnest(from_json(?, '{types}'), max_depth := 2))"


def _same_columns(rows: list[dict]) -> list[str]:
    columns = list(rows[0])
    if any(row.keys() != rows[0].keys() for row in rows):
        raise ValueError("All rows must have the same columns")
    return columns


def upsert(con, table: str, rows: list[dict], replace: bool = True) -> None:
    """
    Inserts rows, all with the same columns. A row whose key exists is updated, or with replace=False left alone.
    Works the same in DuckDB and DuckLake.
    """
    key = next(iter(TABLES[table]))
    rows = list({r[key]: r for r in (rows if replace else reversed(rows))}.values())  # a key may appear only once
    if not rows:
        return
    columns = _same_columns(rows)
    others = [c for c in columns if c != key]
    sql = f"MERGE INTO {table} t USING {_rows_source(table, columns)} s ON t.{key} = s.{key}"
    if replace and others:
        sql += f" WHEN MATCHED THEN UPDATE SET {', '.join(f'{c} = s.{c}' for c in others)}"
    sql += f" WHEN NOT MATCHED THEN INSERT ({', '.join(columns)}) VALUES ({', '.join(f's.{c}' for c in columns)})"
    for batch in _batches(rows):
        con.execute(sql, [batch])


def update_rows(con, table: str, rows: list[dict]) -> None:
    """Sets the given columns on existing rows, many per statement. Each row needs the table's key."""
    if not rows:
        return
    key = next(iter(TABLES[table]))
    columns = _same_columns(rows)
    sets = ", ".join(f"{c} = s.{c}" for c in columns if c != key)
    for batch in _batches(rows):
        con.execute(f"UPDATE {table} SET {sets} FROM {_rows_source(table, columns)} s WHERE {table}.{key} = s.{key}", [batch])


def _seed_whitelist(con) -> None:
    if con.execute("SELECT COUNT(*) FROM email_whitelist;").fetchone()[0] == 0:
        columns = ("id", "pattern", "type", "category", "notes")
        upsert(con, "email_whitelist", [dict(zip(columns, rule)) for rule in DEFAULT_WHITELIST], replace=False)
    else:
        # Ensure Mahdilaw is categorized as legal per user requirement
        con.execute("""
            UPDATE email_whitelist SET category = 'legal'
            WHERE (id = 'wl_mahdilaw' OR pattern LIKE '%mahdilaw%') AND category IS DISTINCT FROM 'legal';
        """)


def init_db(con: duckdb.DuckDBPyConnection | None = None) -> None:
    """Creates missing tables, in whichever database is configured."""
    if con is None and config.DATABASE == "ducklake":
        from maildata.lake_db import ensure_ready

        ensure_ready(_seed_whitelist)
        return

    close_after = False
    if con is None:
        con = get_db(read_only=False)
        close_after = True

    for table in TABLES:
        con.execute(create_table_sql(table))
        update_table(con, table)
    _seed_whitelist(con)

    # Optional VSS index if extension is available
    try:
        con.execute("INSTALL vss; LOAD vss;")
    except Exception:
        pass

    if close_after:
        con.close()
        del con
        gc.collect()


def get_stats() -> dict:
    """Returns aggregate dashboard metrics."""
    con = get_db(read_only=True)
    try:
        total_emails = con.execute("SELECT COUNT(*) FROM emails;").fetchone()[0]
        wallets_count = con.execute("SELECT COUNT(*) FROM emails WHERE len(btc_wallets) > 0;").fetchone()[0]
        ai_processed = con.execute("SELECT COUNT(*) FROM emails WHERE ai_processed = TRUE;").fetchone()[0]
        embeddings_count = con.execute("SELECT COUNT(*) FROM email_embeddings;").fetchone()[0]

        # Top sources
        sources = con.execute("""
            SELECT mbox_source, COUNT(*) as count 
            FROM emails 
            GROUP BY mbox_source 
            ORDER BY count DESC 
            LIMIT 10;
        """).fetchall()

        # Categories
        categories = con.execute("""
            SELECT COALESCE(category, 'unclassified') as cat, COUNT(*) as count 
            FROM emails 
            GROUP BY cat 
            ORDER BY count DESC;
        """).fetchall()

        return {
            "total_emails": total_emails,
            "wallets_count": wallets_count,
            "ai_processed": ai_processed,
            "embeddings_count": embeddings_count,
            "sources": sources,
            "categories": categories,
        }
    finally:
        con.close()
        del con
        gc.collect()





def get_email_status_counts() -> dict:
    """Returns counts of total, active (unarchived), archived, and suspicious/scam emails."""
    con = get_db(read_only=True)
    try:
        total = con.execute("SELECT COUNT(*) FROM emails;").fetchone()[0]
        archived = con.execute("""
            SELECT COUNT(*) FROM emails 
            WHERE is_archived = TRUE 
               OR mbox_source LIKE 'MailBoxData/%' 
               OR mbox_source LIKE 'mail/archives/%' 
               OR mbox_source LIKE '%archives/%';
        """).fetchone()[0]
        suspicious = con.execute("SELECT COUNT(*) FROM emails WHERE is_suspicious = TRUE;").fetchone()[0]
        return {
            "total": total,
            "archived": archived,
            "unarchived": max(0, total - archived),
            "suspicious": suspicious,
        }
    finally:
        con.close()
        del con
        gc.collect()





def get_emails(
    limit: int = 50,
    offset: int = 0,
    source: str | None = None,
    category: str | None = None,
    has_wallets: bool | None = None,
    search: str | None = None,
    status: str | None = None,
    year: str | None = None,
    month: str | None = None,
    day: str | None = None,
    thread: str | None = None,
    conversations: bool = False,
) -> tuple[list[dict], int]:
    """
    Retrieves paginated emails with optional filtering. thread: only this conversation. conversations: one row for
    each conversation with a matching email, the newest of those, and the total counts conversations.
    Each row has its categories, and thread_count, the number of emails in its conversation.
    """
    from maildata import categories

    con = get_db(read_only=True)
    try:
        conditions = []
        params = []

        if status == "unarchived":
            conditions.append("(is_archived = FALSE AND mbox_source NOT LIKE 'MailBoxData/%' AND mbox_source NOT LIKE 'mail/archives/%' AND mbox_source NOT LIKE '%archives/%')")
        elif status == "archived":
            conditions.append("(is_archived = TRUE OR mbox_source LIKE 'MailBoxData/%' OR mbox_source LIKE 'mail/archives/%' OR mbox_source LIKE '%archives/%')")
        elif status == "scam" or status == "suspicious":
            conditions.append("is_suspicious = TRUE")

        if source:
            conditions.append("mbox_source LIKE ?")
            params.append(f"%{source}%")
        if category:
            sql, values = categories.condition(category)
            conditions.append(sql)
            params.extend(values)
        if thread:
            conditions.append("thread_id = ?")
            params.append(thread)
        if has_wallets:
            conditions.append("len(btc_wallets) > 0")
        if search:
            conditions.append("(subject ILIKE ? OR sender ILIKE ? OR body ILIKE ?)")
            wild = f"%{search}%"
            params.extend([wild, wild, wild])

        # Date hierarchy filtering (year > month > day)
        if year and month and day:
            mo_str = f"{int(month):02d}"
            dy_str = f"{int(day):02d}"
            conditions.append("(mbox_source LIKE ? OR (mbox_source NOT LIKE 'MailBoxData/%' AND strftime(try_strptime(substr(date, 1, 25), '%a, %d %b %Y %H:%M:%S'), '%Y-%m-%d') = ?))")
            params.append(f"%/{year}/{mo_str}/{dy_str}/%")
            params.append(f"{year}-{mo_str}-{dy_str}")
        elif year and month:
            mo_str = f"{int(month):02d}"
            conditions.append("(mbox_source LIKE ? OR (mbox_source NOT LIKE 'MailBoxData/%' AND strftime(try_strptime(substr(date, 1, 25), '%a, %d %b %Y %H:%M:%S'), '%Y-%m') = ?))")
            params.append(f"%/{year}/{mo_str}/%")
            params.append(f"{year}-{mo_str}")
        elif year:
            conditions.append("(mbox_source LIKE ? OR (mbox_source NOT LIKE 'MailBoxData/%' AND strftime(try_strptime(substr(date, 1, 25), '%a, %d %b %Y %H:%M:%S'), '%Y') = ?))")
            params.append(f"%/{year}/%")
            params.append(f"{year}")

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        columns = """id, mbox_source, date, sender, recipient, subject, 
                   SUBSTRING(COALESCE(clean_body, body), 1, 400) as body_snippet, btc_wallets, category, ai_processed,
                   is_archived, is_suspicious, scam_type, scam_confidence, scam_analysis,
                   thread_id, thread_depth, message_id, in_reply_to"""
        count_query = f"SELECT COUNT(*) FROM emails {where_clause}"
        if search or conversations:
            # A text search reads every body, so the matches are found once, for both the total and the page
            newest = "QUALIFY row_number() OVER (PARTITION BY coalesce(nullif(thread_id, ''), id) ORDER BY date DESC, id DESC) = 1"
            records = con.execute(f"""
                WITH matches AS MATERIALIZED (SELECT id, date FROM emails {where_clause} {newest if conversations else ''}),
                     page AS MATERIALIZED (SELECT id FROM matches ORDER BY date DESC LIMIT ? OFFSET ?)
                SELECT {columns}, (SELECT COUNT(*) FROM matches) as total
                FROM emails
                WHERE id IN (SELECT id FROM page)
                ORDER BY date DESC
            """, params + [limit, offset]).fetchall()
            if records:
                total = records[0][-1]
            else:
                # A page past the last one has no row to carry the total
                if conversations:
                    count_query = f"SELECT COUNT(DISTINCT coalesce(nullif(thread_id, ''), id)) FROM emails {where_clause}"
                total = con.execute(count_query, params).fetchone()[0] if offset or not limit else 0
        else:
            total = con.execute(count_query, params).fetchone()[0]
            records = con.execute(
                f"SELECT {columns} FROM emails {where_clause} ORDER BY date DESC LIMIT ? OFFSET ?",
                params + [limit, offset],
            ).fetchall()

        cols = [
            "id", "mbox_source", "date", "sender", "recipient", "subject", 
            "body_snippet", "btc_wallets", "category", "ai_processed",
            "is_archived", "is_suspicious", "scam_type", "scam_confidence", "scam_analysis",
            "thread_id", "thread_depth", "message_id", "in_reply_to"
        ]
        email_list = [dict(zip(cols, row)) for row in records]
        _add_categories_and_counts(con, email_list)
        return email_list, total
    finally:
        con.close()
        del con
        gc.collect()


def _add_categories_and_counts(con, emails: list[dict]) -> None:
    """Sets categories and thread_count, with one question for the whole page."""
    from maildata.categories import CATEGORIES

    if not emails:
        return
    ids, threads = [e["id"] for e in emails], list({e["thread_id"] for e in emails if e["thread_id"]}) or [""]
    found = con.execute(f"""
        SELECT email_id, [{', '.join(f"CASE WHEN {c} THEN '{c}' END" for c in CATEGORIES)}], 0
        FROM email_categories WHERE email_id IN ({','.join('?' * len(ids))})
        UNION ALL
        SELECT thread_id, NULL, count(*) FROM emails WHERE thread_id IN ({','.join('?' * len(threads))}) GROUP BY thread_id
    """, ids + threads).fetchall()
    groups = {i: [c for c in on if c] for i, on, _ in found if on is not None}
    counts = {i: n for i, on, n in found if on is None}
    for e in emails:
        e["categories"] = groups.get(e["id"], [])
        e["thread_count"] = counts.get(e["thread_id"], 1)


def _add_group_categories(con, items: list[dict], key: str, expression: str) -> None:
    """Sets categories to those that at least half of the emails of each sender or domain are in, the most common first."""
    from maildata.categories import CATEGORIES

    if not items:
        return
    for name, total, *counts in con.execute(f"""
            SELECT {expression}, count(*), {', '.join(f'count(*) FILTER (c.{c})' for c in CATEGORIES)}
            FROM emails e JOIN email_categories c ON c.email_id = e.id
            WHERE {expression} IN ({','.join('?' * len(items))}) GROUP BY 1
            """, [i[key] for i in items]).fetchall():
        item = next(i for i in items if i[key] == name)
        item["categories"] = [c for n, c in sorted(zip(counts, CATEGORIES), key=lambda x: -x[0]) if n * 2 >= total]
    for item in items:
        item.setdefault("categories", [])


def get_timeline_years() -> list[dict]:
    """Returns all years with total email counts and active account breakdown."""
    con = get_db(read_only=True)
    try:
        rows = con.execute("""
            SELECT 
                regexp_extract(mbox_source, 'MailBoxData/[^/]+/([0-9]{4})', 1) as yr,
                COUNT(*) as count,
                COUNT(DISTINCT regexp_extract(mbox_source, 'MailBoxData/([^/]+)/', 1)) as accounts_count
            FROM emails 
            WHERE mbox_source LIKE 'MailBoxData/%'
            GROUP BY yr 
            ORDER BY yr DESC;
        """).fetchall()
        return [{"year": r[0], "count": r[1], "accounts_count": r[2]} for r in rows if r[0]]
    finally:
        con.close()
        del con
        gc.collect()


def get_timeline_months(year: str) -> list[dict]:
    """Returns months for a specific year with email counts."""
    con = get_db(read_only=True)
    try:
        rows = con.execute("""
            SELECT 
                regexp_extract(mbox_source, 'MailBoxData/[^/]+/[0-9]{4}/([0-9]{2})', 1) as mo,
                COUNT(*) as count
            FROM emails 
            WHERE mbox_source LIKE ?
            GROUP BY mo 
            ORDER BY mo DESC;
        """, [f"MailBoxData/%/{year}/%"]).fetchall()
        
        MONTH_NAMES = {
            "01": "January", "02": "February", "03": "March", "04": "April",
            "05": "May", "06": "June", "07": "July", "08": "August",
            "09": "September", "10": "October", "11": "November", "12": "December"
        }
        return [{
            "month": r[0],
            "month_name": MONTH_NAMES.get(r[0], f"Month {r[0]}"),
            "count": r[1]
        } for r in rows if r[0]]
    finally:
        con.close()
        del con
        gc.collect()


def get_timeline_days(year: str, month: str) -> list[dict]:
    """Returns days for a specific year and month with email counts."""
    con = get_db(read_only=True)
    try:
        month_str = f"{int(month):02d}"
        rows = con.execute("""
            SELECT 
                regexp_extract(mbox_source, 'MailBoxData/[^/]+/[0-9]{4}/[0-9]{2}/([0-9]{2})', 1) as dy,
                COUNT(*) as count
            FROM emails 
            WHERE mbox_source LIKE ?
            GROUP BY dy 
            ORDER BY dy DESC;
        """, [f"MailBoxData/%/{year}/{month_str}/%"]).fetchall()
        return [{"day": r[0], "count": r[1]} for r in rows if r[0]]
    finally:
        con.close()
        del con
        gc.collect()


def get_category_groups() -> list[dict]:
    """Statistics for each category, and for mail that is in none. An email can be in several, so they add up to more than all mail."""
    from maildata.categories import CATEGORIES, LOOKS, UNSORTED

    names = ", ".join(f"CASE WHEN c.{c} THEN '{c}' END" for c in CATEGORIES)
    none = " OR ".join(f"coalesce(c.{c}, FALSE)" for c in CATEGORIES)
    sorted_mail = f"""
        WITH sorted_mail AS MATERIALIZED (
            SELECT unnest(list_filter([{names}, CASE WHEN NOT ({none}) THEN '{UNSORTED}' END], lambda x: x IS NOT NULL)) AS cat,
                   e.sender, e.is_suspicious, e.is_archived, e.date
            FROM emails e LEFT JOIN email_categories c ON c.email_id = e.id)"""
    con = get_db(read_only=True)
    try:
        total = con.execute("SELECT COUNT(*) FROM emails;").fetchone()[0] or 1
        rows = con.execute(f"""{sorted_mail}
            SELECT cat, count(*), count(*) FILTER (is_suspicious), count(*) FILTER (is_archived), max(date)
            FROM sorted_mail GROUP BY cat ORDER BY (cat = '{UNSORTED}'), count(*) DESC, cat""").fetchall()
        top_senders: dict[str, list[dict]] = {}
        for cat, sender, count in con.execute(f"""{sorted_mail}
                SELECT cat, sender, count(*) AS n FROM sorted_mail WHERE sender <> '' GROUP BY cat, sender
                QUALIFY row_number() OVER (PARTITION BY cat ORDER BY n DESC, sender) <= 3 ORDER BY cat, n DESC, sender""").fetchall():
            top_senders.setdefault(cat, []).append({"sender": sender, "count": count})
        return [{
            "category": cat, "label": LOOKS[cat][0], "icon": LOOKS[cat][1], "color": LOOKS[cat][2],
            "count": count, "percentage": round(count / total * 100, 1),
            "suspicious_count": suspicious, "archived_count": archived, "latest_date": latest,
            "top_senders": top_senders.get(cat, []),
        } for cat, count, suspicious, archived, latest in rows]
    finally:
        con.close()


def get_email_by_id(email_id: str) -> dict | None:
    """Fetches a single email by ID."""
    con = get_db(read_only=True)
    try:
        row = con.execute("""
            SELECT id, mbox_source, date, sender, recipient, subject, body, btc_wallets, category, ai_processed,
                   is_archived, is_suspicious, scam_type, scam_confidence, scam_analysis,
                   message_id, in_reply_to, thread_id, clean_body, thread_depth
            FROM emails 
            WHERE id = ?
        """, [email_id]).fetchone()

        if not row:
            return None

        cols = [
            "id", "mbox_source", "date", "sender", "recipient", "subject", "body", "btc_wallets", "category", "ai_processed",
            "is_archived", "is_suspicious", "scam_type", "scam_confidence", "scam_analysis",
            "message_id", "in_reply_to", "thread_id", "clean_body", "thread_depth"
        ]
        email = dict(zip(cols, row))
        _add_categories_and_counts(con, [email])
        return email
    finally:
        con.close()


def get_crypto_intelligence() -> list[dict]:
    """Retrieves all detected cryptocurrency addresses and their linked senders and messages."""
    con = get_db(read_only=True)
    try:
        rows = con.execute("""
            SELECT id, mbox_source, date, sender, subject, btc_wallets, category, is_suspicious, scam_type, scam_analysis
            FROM emails
            WHERE len(btc_wallets) > 0
            ORDER BY date DESC
        """).fetchall()

        cols = ["id", "mbox_source", "date", "sender", "subject", "btc_wallets", "category", "is_suspicious", "scam_type", "scam_analysis"]
        return [dict(zip(cols, r)) for r in rows]
    finally:
        con.close()
        del con
        gc.collect()





def get_scam_intelligence() -> list[dict]:
    """Retrieves all emails flagged as suspicious, scams, extortion threats, or fraud."""
    con = get_db(read_only=True)
    try:
        rows = con.execute("""
            SELECT id, mbox_source, date, sender, recipient, subject, category, is_suspicious, scam_type, scam_confidence, scam_analysis, btc_wallets
            FROM emails
            WHERE is_suspicious = TRUE OR len(btc_wallets) > 0
            ORDER BY date DESC;
        """).fetchall()

        cols = ["id", "mbox_source", "date", "sender", "recipient", "subject", "category", "is_suspicious", "scam_type", "scam_confidence", "scam_analysis", "btc_wallets"]
        return [dict(zip(cols, r)) for r in rows]
    finally:
        con.close()
        del con
        gc.collect()





def save_account_record(account_data: dict) -> None:
    """Saves or updates account metadata in the database."""
    con = get_db(read_only=False)
    try:
        upsert(con, "accounts", [{
            "id": account_data["id"],
            "name": account_data.get("name", account_data["id"]),
            "provider": account_data.get("provider", "custom"),
            "username": account_data.get("username", ""),
            "host": account_data.get("host", ""),
            "port": int(account_data.get("port", 993)),
            "ssl": bool(account_data.get("ssl", True)),
            "folders": account_data.get("folders", ["INBOX"]),
            "last_synced_at": account_data.get("last_synced_at"),
            "total_synced": account_data.get("total_synced", 0),
            "status": account_data.get("status", "configured"),
        }])
    finally:
        con.close()
        del con
        gc.collect()





def get_all_accounts() -> list[dict]:
    """Retrieves all accounts recorded in the database."""
    con = get_db(read_only=True)
    try:
        rows = con.execute("""
            SELECT id, name, provider, username, host, port, ssl, folders, last_synced_at, total_synced, status
            FROM accounts
        """).fetchall()
        cols = ["id", "name", "provider", "username", "host", "port", "ssl", "folders", "last_synced_at", "total_synced", "status"]
        return [dict(zip(cols, r)) for r in rows]
    finally:
        con.close()
        del con
        gc.collect()





_SERVER_COUNTS_CACHE: dict[str, tuple[float, int]] = {
    "icloud_newaeon_mac_com": (0, 237),
    "hotmail_binholz_hotmail_com": (0, 812),
}

def get_server_message_count(account: dict) -> int:
    acc_id = account.get("id", "")
    if acc_id in _SERVER_COUNTS_CACHE:
        return _SERVER_COUNTS_CACHE[acc_id][1]
    con = get_db(read_only=True)
    try:
        row = con.execute("SELECT total_synced FROM accounts WHERE id = ?;", [acc_id]).fetchone()
        if row and row[0]:
            return row[0]
    except Exception:
        pass
    finally:
        con.close()
    return 0

def update_server_message_count(acc_id: str, count: int) -> None:
    import time
    _SERVER_COUNTS_CACHE[acc_id] = (time.time(), count)

def save_archival_run(record: dict) -> None:
    from datetime import datetime
    con = get_db(read_only=False)
    try:
        upsert(con, "archival_runs", [{
            "id": record.get("id"),
            "account_id": record.get("account_id"),
            "account_name": record.get("account_name"),
            "filter_type": record.get("filter_type"),
            "filter_criteria": record.get("filter_criteria"),
            "total_scanned": record.get("total_scanned", 0),
            "total_archived": record.get("total_archived", 0),
            "total_deleted": record.get("total_deleted", 0),
            "details_json": record.get("details_json", "{}"),
            "created_at": record.get("created_at") or datetime.now().isoformat(),
        }])
    finally:
        con.close()
        del con
        gc.collect()

def get_archival_runs(limit: int = 20) -> list[dict]:
    con = get_db(read_only=True)
    try:
        rows = con.execute("""
            SELECT id, account_id, account_name, filter_type, filter_criteria, total_scanned, total_archived, total_deleted, details_json, created_at
            FROM archival_runs
            ORDER BY created_at DESC
            LIMIT ?;
        """, [limit]).fetchall()
        cols = ["id", "account_id", "account_name", "filter_type", "filter_criteria", "total_scanned", "total_archived", "total_deleted", "details_json", "created_at"]
        return [dict(zip(cols, r)) for r in rows]
    finally:
        con.close()
        del con
        gc.collect()


def classify_account_group(source_str: str) -> str:
    """Classifies a mailbox source string into an account identity."""
    s = source_str.lower()
    if "senders" in s or "domain" in s:
        return "Sender & Domain Archives"
    elif "icloud" in s or "newaeon" in s or "mac.com" in s:
        return "newaeon@mac.com (iCloud / .Mac)"
    elif "gmail" in s or "salamcast" in s:
        return "salamcast@gmail.com (Gmail)"
    elif "hotmail" in s or "binholz" in s or "outlook" in s:
        return "binholz@hotmail.com (Hotmail / Outlook)"
    elif "old-unknown" in s:
        return "Legacy Archives (old-unknown)"
    elif "archives" in s:
        return "Archival Exports"
    else:
        return "Other Mailboxes"


def get_mailboxes_by_account() -> dict[str, list[dict]]:
    """Returns all distinct mailboxes (both in DuckDB and detected on disk) grouped by email account."""
    from maildata.config import BASE_DIR
    from maildata.parser import format_size

    con = get_db(read_only=False)
    db_sources = {}
    try:
        db_rows = con.execute("""
            SELECT 
                CASE 
                    WHEN mbox_source LIKE 'MailBoxData/%' THEN 
                        SPLIT_PART(mbox_source, '/', 1) || '/' || SPLIT_PART(mbox_source, '/', 2)
                    ELSE mbox_source 
                END as clean_source,
                COUNT(*) as count,
                MIN(date) as earliest_date,
                MAX(date) as latest_date,
                COUNT(CASE WHEN len(btc_wallets) > 0 THEN 1 END) as wallets_count
            FROM emails
            GROUP BY clean_source;
        """).fetchall()

        for r in db_rows:
            e_date = str(r[2])[:10] if r[2] else None
            l_date = str(r[3])[:10] if r[3] else None
            db_sources[r[0]] = {
                "count": r[1],
                "earliest_date": e_date,
                "latest_date": l_date,
                "wallets_count": r[4],
            }
    finally:
        con.close()
        del con
        gc.collect()




    # Scan disk for all available mbox files and MailBoxData recipient stores
    found_disk_targets = {}

    # 1. Scan MailBoxData stores
    mbd_dir = BASE_DIR / "MailBoxData"
    if mbd_dir.exists():
        for p in mbd_dir.iterdir():
            if p.is_dir():
                rel_key = f"MailBoxData/{p.name}"
                try:
                    total_sz = sum(f.stat().st_size for f in p.glob("**/*") if f.is_file())
                except Exception:
                    total_sz = 0
                found_disk_targets[rel_key] = (p, total_sz)

    # 2. Scan mail/ directory
    mail_dir = BASE_DIR / "mail"
    if mail_dir.exists():
        for p in mail_dir.glob("**/*"):
            if p.is_file():
                if p.name == "mbox" and p.parent.suffix == ".mbox":
                    folder_mbox = p.parent
                    rel_key = str(folder_mbox.relative_to(mail_dir))
                    found_disk_targets[rel_key] = (p, p.stat().st_size)
                elif p.suffix == ".mbox":
                    rel_key = str(p.relative_to(BASE_DIR))
                    found_disk_targets[rel_key] = (p, p.stat().st_size)

    all_keys = set(db_sources.keys()) | set(found_disk_targets.keys())
    grouped: dict[str, list[dict]] = {}

    for key in all_keys:
        grp = classify_account_group(key)
        if grp not in grouped:
            grouped[grp] = []

        db_info = db_sources.get(key)
        if not db_info:
            for alt in [f"mail/{key}", key.replace("mail/", "")]:
                if alt in db_sources:
                    db_info = db_sources[alt]
                    break

        disk_info = found_disk_targets.get(key)
        if not disk_info:
            for alt in [f"mail/{key}", key.replace("mail/", "")]:
                if alt in found_disk_targets:
                    disk_info = found_disk_targets[alt]
                    break

        count = db_info["count"] if db_info else 0
        earliest = db_info["earliest_date"] if db_info else None
        latest = db_info["latest_date"] if db_info else None
        wallets = db_info["wallets_count"] if db_info else 0
        in_db = db_info is not None

        disk_size_str = format_size(disk_info[1]) if disk_info else "N/A"
        file_path = str(disk_info[0]) if disk_info else ""

        is_recent_archive = "mail/archives" in key or "archives" in key or "imap_" in key
        is_mailbox_data = key.startswith("MailBoxData/")
        clean_name = key.rsplit("/", 1)[-1].replace(".mbox", "")
        if is_mailbox_data:
            folder_part = key.rsplit("/", 1)[-1]
            if "_AT_" in folder_part:
                u_part, d_part = folder_part.split("_AT_", 1)
                clean_display = f"{u_part}@{d_part.replace('_', '.')}"
            else:
                clean_display = folder_part
            clean_name = clean_display

        grouped[grp].append({
            "source": key,
            "clean_name": clean_name,
            "is_server": False,
            "count": count,
            "earliest_date": earliest,
            "latest_date": latest,
            "wallets_count": wallets,
            "is_recent_archive": is_recent_archive,
            "is_mailbox_data": is_mailbox_data,
            "in_db": in_db,
            "disk_size": disk_size_str,
            "file_path": file_path,
        })

    # Incorporate configured external accounts as the second row in their group
    from maildata.config import get_configured_accounts
    try:
        configured_accs = get_configured_accounts()
    except Exception:
        configured_accs = []

    for acc in configured_accs:
        u = acc.get("username", "")
        grp = classify_account_group(u)
        if grp not in grouped:
            grouped[grp] = []

        s_count = get_server_message_count(acc)
        server_entry = {
            "source": f"Server: {acc.get('username')}",
            "clean_name": f"{acc.get('username')} ({acc.get('host', 'IMAP')})",
            "is_server": True,
            "account_id": acc.get("id"),
            "account_username": acc.get("username"),
            "account_host": acc.get("host"),
            "count": s_count if s_count is not None else 0,
            "earliest_date": "Oldest",
            "latest_date": "Present",
            "wallets_count": 0,
            "is_recent_archive": False,
            "is_mailbox_data": False,
            "in_db": False,
            "disk_size": "-",
            "file_path": "",
        }
        grouped[grp].append(server_entry)

    # Sort mailboxes within groups: local archives first (by count descending), then server row second
    for grp in grouped:
        grouped[grp].sort(key=lambda x: (x.get("is_server", False), not x.get("in_db", False), -x.get("count", 0)))

    # Sort groups in logical priority
    priority_order = [
        "newaeon@mac.com (iCloud / .Mac)",
        "salamcast@gmail.com (Gmail)",
        "binholz@hotmail.com (Hotmail / Outlook)",
        "Sender & Domain Archives",
        "Archival Exports",
        "Legacy Archives (old-unknown)",
        "Other Mailboxes"
    ]
    sorted_grouped = {}
    for p in priority_order:
        if p in grouped:
            sorted_grouped[p] = grouped[p]
    for k in sorted(grouped.keys()):
        if k not in sorted_grouped:
            sorted_grouped[k] = grouped[k]

    return sorted_grouped


def get_senders_summary(
    limit: int = 50, 
    offset: int = 0, 
    search: str | None = None, 
    category: str | None = None,
    hide_archived: bool = False
) -> tuple[list[dict], int]:
    """Returns senders grouped with total emails, dominant category, and counts."""
    from maildata import categories

    con = get_db(read_only=True)
    try:
        conditions = ["sender IS NOT NULL", "sender != ''"]
        params = []
        if hide_archived:
            conditions.append("(is_archived = FALSE AND mbox_source NOT LIKE 'MailBoxData/%' AND mbox_source NOT LIKE '%archives/%')")
        if search:
            conditions.append("sender ILIKE ?")
            params.append(f"%{search}%")
        if category:
            sql, values = categories.condition(category)
            conditions.append(sql)
            params.extend(values)

        where_clause = f"WHERE {' AND '.join(conditions)}"

        count_q = f"SELECT COUNT(DISTINCT sender) FROM emails {where_clause};"
        total_senders = con.execute(count_q, params).fetchone()[0]

        query = f"""
            SELECT 
                sender,
                COUNT(*) as total_emails,
                MAX(date) as latest_date,
                MODE(category) as dominant_category,
                ANY_VALUE(subject) as sample_subject
            FROM emails
            {where_clause}
            GROUP BY sender
            ORDER BY total_emails DESC
            LIMIT ? OFFSET ?;
        """
        rows = con.execute(query, params + [limit, offset]).fetchall()
        cols = ["sender", "total_emails", "latest_date", "dominant_category", "sample_subject"]
        items = [dict(zip(cols, r)) for r in rows]
        _add_group_categories(con, items, "sender", "e.sender")
        return items, total_senders
    finally:
        con.close()
        del con
        gc.collect()





def get_domains_summary(
    limit: int = 50, 
    offset: int = 0, 
    search: str | None = None, 
    category: str | None = None,
    hide_archived: bool = False
) -> tuple[list[dict], int]:
    """Returns email domains grouped with total email count and unique senders count."""
    from maildata import categories

    con = get_db(read_only=True)
    try:
        conditions = ["sender IS NOT NULL", "sender != ''", "sender LIKE '%@%'"]
        params = []
        if hide_archived:
            conditions.append("(is_archived = FALSE AND mbox_source NOT LIKE 'MailBoxData/%' AND mbox_source NOT LIKE '%archives/%')")
        if search:
            conditions.append("LOWER(SPLIT_PART(sender, '@', 2)) ILIKE ?")
            params.append(f"%{search}%")
        if category:
            sql, values = categories.condition(category)
            conditions.append(sql)
            params.extend(values)

        where_clause = f"WHERE {' AND '.join(conditions)}"

        count_q = f"SELECT COUNT(DISTINCT LOWER(SPLIT_PART(sender, '@', 2))) FROM emails {where_clause};"
        total_domains = con.execute(count_q, params).fetchone()[0]

        query = f"""
            SELECT 
                LOWER(SPLIT_PART(sender, '@', 2)) as domain,
                COUNT(*) as total_emails,
                COUNT(DISTINCT sender) as senders_count,
                MAX(date) as latest_date,
                MODE(category) as dominant_category,
                ANY_VALUE(subject) as sample_subject
            FROM emails
            {where_clause}
            GROUP BY domain
            ORDER BY total_emails DESC
            LIMIT ? OFFSET ?;
        """
        rows = con.execute(query, params + [limit, offset]).fetchall()
        cols = ["domain", "total_emails", "senders_count", "latest_date", "dominant_category", "sample_subject"]
        items = [dict(zip(cols, r)) for r in rows]
        _add_group_categories(con, items, "domain", "lower(split_part(e.sender, '@', 2))")
        return items, total_domains
    finally:
        con.close()
        del con
        gc.collect()





def tag_emails(target_type: str, target: str, category: str) -> int:
    """
    Puts all emails of a sender or domain, or one email by its id, in a category. Another word than one
    of the categories is kept as a tag, in the older single category column.
    """
    from maildata.categories import AI_CATEGORIES, old_label, turn_on

    name = category.strip().lower().replace(" ", "_")
    where = {"sender": "sender = ?", "domain": "lower(split_part(sender, '@', 2)) = lower(?)", "email_id": "id = ?"}.get(target_type)
    if not where or not name:
        return 0
    con = get_db(read_only=False)
    try:
        ids = [r[0] for r in con.execute(f"SELECT id FROM emails WHERE {where}", [target]).fetchall()]
        if name in AI_CATEGORIES:
            turn_on(con, ids, name)
        con.execute(f"UPDATE emails SET category = ? WHERE {where}", [old_label([name]) if name in AI_CATEGORIES else name, target])
        return len(ids)
    finally:
        con.close()


def get_attachment_texts(email_id: str) -> list[dict]:
    """The attachments of an email, with their text as Markdown, or a note saying why there is none."""
    con = get_db(read_only=True)
    try:
        return [dict(zip(("name", "markdown", "note"), r)) for r in con.execute(
            "SELECT name, markdown, note FROM email_attachments WHERE email_id = ? ORDER BY name", [email_id]).fetchall()]
    finally:
        con.close()


def get_all_distinct_categories() -> list[str]:
    """Returns all unique category tags existing in the database + standard defaults."""
    con = get_db(read_only=True)
    try:
        rows = con.execute("""
            SELECT DISTINCT category 
            FROM emails 
            WHERE category IS NOT NULL AND category != '' 
            ORDER BY category ASC;
        """).fetchall()
        default_cats = ["marketing_sales", "subscriptions", "work", "personal", "scam_phishing"]
        found = [r[0] for r in rows if r[0]]
        return sorted(list(set(default_cats + found)))
    finally:
        con.close()
        del con
        gc.collect()





def get_all_distinct_sources() -> list[str]:
    """Returns all unique mbox_source values in the database, grouping MailBoxData by recipient store."""
    con = get_db(read_only=False)
    try:
        rows = con.execute("""
            SELECT DISTINCT 
                CASE 
                    WHEN mbox_source LIKE 'MailBoxData/%' THEN 
                        SPLIT_PART(mbox_source, '/', 1) || '/' || SPLIT_PART(mbox_source, '/', 2)
                    ELSE mbox_source 
                END as clean_source 
            FROM emails 
            ORDER BY clean_source ASC;
        """).fetchall()
        return [r[0] for r in rows if r[0]]
    finally:
        con.close()
        del con
        gc.collect()

def get_whitelist() -> list[dict]:
    """Retrieves all active whitelist rules."""
    init_db()
    con = get_db(read_only=True)
    try:
        rows = con.execute("""
            SELECT id, pattern, type, category, notes, created_at
            FROM email_whitelist
            ORDER BY created_at DESC;
        """).fetchall()
        cols = ["id", "pattern", "type", "category", "notes", "created_at"]
        return [dict(zip(cols, r)) for r in rows]
    finally:
        con.close()
        del con
        gc.collect()


def add_to_whitelist(pattern: str, type_str: str = "domain", category: str = "work", notes: str = "") -> dict:
    """Adds a new rule to the email whitelist."""
    import uuid
    init_db()
    clean_pattern = pattern.strip().lower()
    clean_type = type_str.strip().lower()
    clean_cat = category.strip().lower() or "work"
    rule_id = f"wl_{uuid.uuid4().hex[:8]}"

    con = get_db(read_only=False)
    try:
        existing = con.execute("SELECT id FROM email_whitelist WHERE LOWER(pattern) = ?", [clean_pattern]).fetchone()
        if existing:
            con.execute("""
                UPDATE email_whitelist 
                SET type = ?, category = ?, notes = ? 
                WHERE id = ?;
            """, [clean_type, clean_cat, notes, existing[0]])
            return {"id": existing[0], "pattern": clean_pattern, "updated": True}

        con.execute("""
            INSERT INTO email_whitelist (id, pattern, type, category, notes)
            VALUES (?, ?, ?, ?, ?);
        """, [rule_id, clean_pattern, clean_type, clean_cat, notes])
        return {"id": rule_id, "pattern": clean_pattern, "created": True}
    finally:
        con.close()
        del con
        gc.collect()


def remove_from_whitelist(rule_id: str) -> bool:
    """Removes a rule from the email whitelist."""
    init_db()
    con = get_db(read_only=False)
    try:
        con.execute("DELETE FROM email_whitelist WHERE id = ?", [rule_id])
        return True
    finally:
        con.close()
        del con
        gc.collect()


def match_whitelist_rule(email_addr: str, rule: dict) -> bool:
    """Tests if an email address satisfies a whitelist rule."""
    import fnmatch
    addr = (email_addr or "").strip().lower()
    pat = rule.get("pattern", "").strip().lower()
    rtype = rule.get("type", "domain").lower()

    if not addr or not pat:
        return False

    if rtype == "email":
        return addr == pat
    elif rtype == "domain":
        clean_pat = pat.lstrip("*@").lstrip("@")
        if "@" in addr:
            _, domain = addr.split("@", 1)
            return domain == clean_pat or domain.endswith("." + clean_pat)
        return addr == clean_pat
    else:  # wildcard
        return fnmatch.fnmatch(addr, pat)


def is_sender_whitelisted(sender_str: str, whitelist_cache: list[dict] | None = None) -> tuple[bool, dict | None]:
    """
    Checks if a sender header matches any whitelist rule.
    Returns (is_whitelisted, matched_rule).
    """
    from email.utils import parseaddr
    email_addr = parseaddr(sender_str or "")[1].lower()
    if not email_addr:
        return False, None

    rules = whitelist_cache if whitelist_cache is not None else get_whitelist()
    for rule in rules:
        if match_whitelist_rule(email_addr, rule):
            return True, rule

    return False, None


def apply_whitelist_to_existing_emails() -> dict:
    """
    Scans the database and clears false positives on any email matching whitelist rules.
    Sets is_suspicious = FALSE, removes scam tags, and assigns the whitelist category.
    """
    rules = get_whitelist()
    con = get_db(read_only=False)
    try:
        rows = con.execute("""
            SELECT id, sender, recipient, subject, category 
            FROM emails 
            WHERE is_suspicious = TRUE;
        """).fetchall()

        unflagged = []
        for r in rows:
            eid, snd, rec, subj, cat = r
            matched = False
            target_cat = cat or "work"

            whitelisted, rule = is_sender_whitelisted(snd, rules)
            if whitelisted:
                matched = True
                target_cat = rule.get("category") or "work"

            if not matched and rec:
                whitelisted, rule = is_sender_whitelisted(rec, rules)
                if whitelisted:
                    matched = True
                    target_cat = rule.get("category") or "work"

            if matched:
                unflagged.append((target_cat, eid))

        if unflagged:
            update_rows(con, "emails", [{
                "id": eid,
                "is_suspicious": False,
                "scam_type": None,
                "scam_confidence": 0.0,
                "scam_analysis": "Cleared by whitelist rule.",
                "category": category,
            } for category, eid in unflagged])

        return {
            "total_suspicious_before": len(rows),
            "unflagged_count": len(unflagged),
            "remaining_suspicious": len(rows) - len(unflagged),
            "rules_count": len(rules),
        }
    finally:
        con.close()
        del con
        gc.collect()


# ==============================================================================
# AI Agent DuckDB Persistence APIs
# ==============================================================================

def upsert_thread_summary(data: dict) -> None:
    """Inserts or updates a thread summary record produced by the Thread Insights Agent."""
    from datetime import datetime
    now_str = datetime.now().isoformat()
    con = get_db(read_only=False)
    try:
        upsert(con, "thread_summaries", [{
            "thread_id": data.get("thread_id"),
            "subject": data.get("subject", ""),
            "email_count": data.get("email_count", 1),
            "first_date": data.get("first_date", ""),
            "last_date": data.get("last_date", ""),
            "participants": data.get("participants", []),
            "summary": data.get("summary", ""),
            "key_insights": data.get("key_insights", ""),
            "action_items": data.get("action_items", []),
            "sentiment": data.get("sentiment", "informational"),
            "updated_at": now_str,
        }])
    finally:
        con.close()


def get_thread_summary(thread_id: str) -> dict | None:
    """Retrieves an existing AI summary for a conversation thread."""
    if not thread_id:
        return None
    con = get_db(read_only=False)
    try:
        row = con.execute("""
            SELECT thread_id, subject, email_count, first_date, last_date,
                   participants, summary, key_insights, action_items, sentiment, updated_at
            FROM thread_summaries
            WHERE thread_id = ?;
        """, [thread_id]).fetchone()
        if not row:
            return None
        cols = [
            "thread_id", "subject", "email_count", "first_date", "last_date",
            "participants", "summary", "key_insights", "action_items", "sentiment", "updated_at"
        ]
        return dict(zip(cols, row))
    finally:
        con.close()


def get_recent_thread_summaries(limit: int = 50) -> list[dict]:
    """Retrieves the most recently analyzed thread summaries."""
    con = get_db(read_only=False)
    try:
        rows = con.execute("""
            SELECT thread_id, subject, email_count, first_date, last_date,
                   participants, summary, key_insights, action_items, sentiment, updated_at
            FROM thread_summaries
            WHERE thread_id IN (SELECT thread_id FROM emails)
            ORDER BY updated_at DESC
            LIMIT ?;
        """, [limit]).fetchall()
        cols = [
            "thread_id", "subject", "email_count", "first_date", "last_date",
            "participants", "summary", "key_insights", "action_items", "sentiment", "updated_at"
        ]
        return [dict(zip(cols, r)) for r in rows]
    finally:
        con.close()


def record_threat_finding(data: dict) -> None:
    """Inserts a detailed threat finding record produced by the Threat Hunting Agent."""
    import uuid
    fid = data.get("id") or f"threat_{uuid.uuid4().hex[:10]}"
    con = get_db(read_only=False)
    try:
        con.execute("""
            INSERT INTO threat_findings (
                id, email_id, mbox_source, date, sender, subject,
                threat_type, risk_level, confidence, indicators, summary, scanned_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP);
        """, [
            fid,
            data.get("email_id", ""),
            data.get("mbox_source", ""),
            data.get("date", ""),
            data.get("sender", ""),
            data.get("subject", ""),
            data.get("threat_type", "suspicious"),
            data.get("risk_level", "HIGH"),
            data.get("confidence", 0.0),
            data.get("indicators", []),
            data.get("summary", "")
        ])
    finally:
        con.close()


def get_threat_findings(limit: int = 100) -> list[dict]:
    """Retrieves all detected threat findings from the Threat Hunting Agent."""
    con = get_db(read_only=False)
    try:
        rows = con.execute("""
            SELECT id, email_id, mbox_source, date, sender, subject,
                   threat_type, risk_level, confidence, indicators, summary, scanned_at
            FROM threat_findings
            ORDER BY scanned_at DESC, date DESC
            LIMIT ?;
        """, [limit]).fetchall()
        cols = [
            "id", "email_id", "mbox_source", "date", "sender", "subject",
            "threat_type", "risk_level", "confidence", "indicators", "summary", "scanned_at"
        ]
        return [dict(zip(cols, r)) for r in rows]
    finally:
        con.close()


def normalize_categories_in_db() -> dict:
    """
    Normalizes legacy categories to enforce strict separation:
    - Normalizes 'bank' to 'banking' (separate from 'finance')
    - Migrates Mahdilaw and legal counsel from 'work' to 'legal'
    """
    con = get_db(read_only=False)
    try:
        # 1. Bank -> Banking
        con.execute("UPDATE emails SET category = 'banking' WHERE category = 'bank';")
        # 2. Mahdilaw -> Legal
        con.execute("UPDATE emails SET category = 'legal' WHERE sender LIKE '%mahdilaw%' OR recipient LIKE '%mahdilaw%';")
        con.execute("UPDATE email_whitelist SET category = 'legal' WHERE pattern LIKE '%mahdilaw%';")
        return {"success": True}
    finally:
        con.close()


