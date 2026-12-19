"""
DuckLake Archival & Analytical Lakehouse Service
================================================
Handles moving and archiving emails and raw .mbox files from local storage (DuckDB / MailBoxData)
into the remote DuckLake analytical lakehouse and warehouse storage (Orange Pi RV2).
"""

import re
import logging
from datetime import datetime, timezone, timedelta
from typing import Any, Callable, Dict, List, Optional

from maildata import config
from maildata.config import get_ducklake_client, DUCKLAKE_BASE_URL, DUCKLAKE_PROJECT
from maildata.db import TABLES, get_db
from maildata.warehouse_import import WarehouseImportError, import_files, warehouse_path

logger = logging.getLogger("maildata.ducklake_service")

RAW_FILES_SHOWN = 500  # the Warehouse can hold many thousands
EMAIL_COLUMNS = (
    "id", "message_id", "date", "sender", "recipient", "subject", "category", "thread_id",
    "mbox_source", "is_suspicious", "archived_at", "clean_body", "scam_type",
)


def sanitize_category_table(category: Optional[str]) -> str:
    """
    Normalizes an email category into a valid DuckLake table name.
    e.g., 'marketing_sales' -> 'marketing_sales', 'work' -> 'work', None -> 'unclassified'.
    """
    cat = (category or "").strip().lower()
    if not cat:
        return "unclassified"
    clean = re.sub(r"[^a-z0-9_]+", "_", cat).strip("_")
    return f"{clean}_mail" if clean in TABLES else clean or "unclassified"  # never one of the live tables


def _project_relative(path: str) -> str:
    """Path inside the project: files are stored in default/<project>/, and older ones in <project>/."""
    return re.sub(rf"^(default/)?{re.escape(DUCKLAKE_PROJECT)}/", "", path.lstrip("/"))


def emails_source(tables: List[Dict[str, Any]]) -> str:
    """
    SQL for a subquery over the archived emails: those marked as archived in the live table when that is in
    DuckLake, and otherwise every category table, or an empty one when there are none yet.
    """
    if config.DATABASE == "ducklake":
        columns = ", ".join("NULL::VARCHAR AS archived_at" if c == "archived_at" else c for c in EMAIL_COLUMNS)
        return f'(SELECT {columns} FROM silver."{config.DUCKLAKE_DATABASE_PROJECT}"."emails" WHERE is_archived)'
    names = sorted(
        t["table_name"] for t in tables
        if t.get("tier", "silver") == "silver" and t["table_name"] not in TABLES and "mbox_source" in {c.get("name") for c in t.get("schema") or []}
    )
    if not names:
        columns = ", ".join(f"NULL::VARCHAR AS {c}" for c in EMAIL_COLUMNS)
        return f"(SELECT {columns} WHERE false)"
    return "(" + " UNION ALL BY NAME ".join(f"SELECT * FROM {_table(n)}" for n in names) + ")"


def _table(name: str) -> str:
    return f'silver."{DUCKLAKE_PROJECT}"."{name}"'


def get_ducklake_status() -> Dict[str, Any]:
    """
    Checks health and storage stats for the DuckLake lakehouse and project partition.
    """
    client = get_ducklake_client(timeout=10)
    status_resp = client.get_status()
    if status_resp.get("status") != "online":
        return {
            "online": False,
            "base_url": DUCKLAKE_BASE_URL,
            "project": DUCKLAKE_PROJECT,
            "error": status_resp.get("error", "Cannot connect to DuckLake server"),
            "tables_count": 0,
            "raw_files_count": 0,
            "total_rows": 0,
            "total_bytes": 0,
            "tables": [],
            "raw_files": [],
            "emails_sql": emails_source([]),
        }

    proj_resp = client.get_project_details(files_limit=RAW_FILES_SHOWN)
    proj_data = proj_resp.get("project") or {}
    stats = proj_data.get("stats", {})
    storage = status_resp.get("storage", {})

    raw_files = []
    for rf in proj_data.get("raw_files") or []:
        item = dict(rf)
        item["source_path"] = _project_relative(item.get("relative_path") or item.get("file_name") or "")
        item.setdefault("format", item.get("file_format") or "mbox")
        item.setdefault("updated_at", item.get("last_scanned") or "")
        raw_files.append(item)

    raw_files_count = stats.get("raw_files_count", 0) or len(raw_files)

    return {
        "online": True,
        "base_url": DUCKLAKE_BASE_URL,
        "project": DUCKLAKE_PROJECT,
        "duckdb_version": status_resp.get("duckdb_version", "unknown"),
        "disk_free_gb": storage.get("disk_free_gb", "unknown"),
        "memory_free_mb": status_resp.get("memory", {}).get("free_mb", "unknown"),
        "tables_count": stats.get("tables_count", 0),
        "raw_files_count": raw_files_count,
        "total_rows": stats.get("total_rows", 0),
        "total_bytes": stats.get("total_bytes", 0),
        "tables": proj_data.get("tables", []),
        "raw_files": raw_files,
        "emails_sql": emails_source(proj_data.get("tables") or []),
    }


def query_lakehouse(sql_query: str) -> Dict[str, Any]:
    """
    Executes an analytical SQL query on the remote DuckLake DuckDB compute engine.
    """
    client = get_ducklake_client(timeout=60)
    res = client.query(sql_query)
    return {
        "status": res.status,
        "columns": res.columns,
        "types": res.types,
        "rows": res.rows,
        "row_count": res.row_count,
        "execution_time_ms": res.execution_time_ms,
        "error": res.error,
    }


def _all_emails(client) -> str:
    if config.DATABASE == "ducklake":
        return emails_source([])
    details = client.get_project_details(files_limit=0)
    return emails_source((details.get("project") or {}).get("tables") or [])


def get_lakehouse_emails(
    limit: int = 50,
    offset: int = 0,
    search: Optional[str] = None,
    category: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Queries archived emails from DuckLake category tables.
    If category is specified, queries that category's table; otherwise all of them.
    """
    client = get_ducklake_client(timeout=30)
    where_clauses = []

    if config.DATABASE == "ducklake":
        table_source = emails_source([])
        if category and category.strip():
            where_clauses.append("category = '" + category.strip().replace("'", "''") + "'")
    elif category and category.strip():
        table_source = _table(sanitize_category_table(category))
    else:
        table_source = _all_emails(client)

    if search and search.strip():
        safe_s = search.replace("'", "''")
        where_clauses.append(
            f"(subject ILIKE '%{safe_s}%' OR sender ILIKE '%{safe_s}%' OR recipient ILIKE '%{safe_s}%' OR clean_body ILIKE '%{safe_s}%')"
        )

    where_str = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    # Check total count
    count_sql = f"SELECT COUNT(*) as cnt FROM {table_source} {where_str}"
    count_res = client.query(count_sql)
    total = count_res.rows[0][0] if (count_res.status == "success" and count_res.rows) else 0

    # Fetch rows
    data_sql = f"""
        SELECT id, date, sender, recipient, subject, category, thread_id, mbox_source, is_suspicious, archived_at, clean_body
        FROM {table_source}
        {where_str}
        ORDER BY date DESC
        LIMIT {int(limit)} OFFSET {int(offset)}
    """
    data_res = client.query(data_sql)
    emails = []
    if data_res.status == "success":
        for r in data_res.rows:
            emails.append({
                "id": r[0],
                "date": r[1],
                "sender": r[2],
                "recipient": r[3],
                "subject": r[4],
                "category": r[5],
                "thread_id": r[6],
                "mbox_source": r[7],
                "is_suspicious": bool(r[8]),
                "archived_at": r[9],
                "snippet": (r[10] or "")[:200],
            })

    return {
        "emails": emails,
        "total": total,
        "limit": limit,
        "offset": offset,
        "page": (offset // limit) + 1 if limit else 1,
        "total_pages": (total + limit - 1) // limit if limit and total > 0 else 1,
    }


def get_lakehouse_email_detail(email_id: str) -> Optional[Dict[str, Any]]:
    """
    Retrieves full archived email metadata from the DuckLake category tables.
    """
    client = get_ducklake_client(timeout=15)
    safe_id = email_id.replace("'", "''")
    res = client.query(f"SELECT * FROM {_all_emails(client)} WHERE id = '{safe_id}' LIMIT 1")
    if res.status != "success" or not res.rows:
        return None
    d = dict(zip(res.columns, res.rows[0]))
    return d


def read_warehouse_raw_file(remote_filename: str, preview: bool = True, max_lines: int = 100) -> Dict[str, Any]:
    """
    Downloads or previews a raw file from the DuckLake Warehouse.
    If server reports is_binary for .mbox, downloads raw bytes and decodes text lines.
    """
    client = get_ducklake_client(timeout=20)
    res = client.read_warehouse_file(remote_filename, preview=preview, max_lines=max_lines)
    imported_as = warehouse_path(remote_filename)
    if res.get("status") != "success" and imported_as:
        # A local MailBoxData/... name, as stored in mbox_source
        remote_filename = imported_as
        res = client.read_warehouse_file(remote_filename, preview=preview, max_lines=max_lines)
    if preview and res.get("status") == "success" and res.get("is_binary"):
        # Fetch raw bytes and parse text lines for RFC 822 / mbox preview
        raw_res = client.read_warehouse_file(remote_filename, preview=False)
        raw_bytes = raw_res.get("raw_content")
        if raw_bytes and isinstance(raw_bytes, (bytes, bytearray)):
            text = raw_bytes.decode("utf-8", errors="replace")
            lines = text.splitlines()[:max_lines]
            res["content_preview"] = lines
            res["lines_returned"] = len(lines)
            res["is_binary"] = False
    return res


def delete_warehouse_raw_file(remote_filename: str) -> Dict[str, Any]:
    """
    Deletes a raw file from the DuckLake Warehouse.
    """
    client = get_ducklake_client(timeout=15)
    return client.delete_warehouse_file(remote_filename)


def _not_archived(client, source: str, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    The records that no category table holds yet. A message counts as archived if its id is there, or
    its Message-ID from the same mailbox file (a new import can give a message another id).
    """
    ids = [r["id"] for r in records]
    message_ids = sorted({r["message_id"] for r in records if r["message_id"]})
    where = f"id IN ({', '.join('?' * len(ids))})"
    if message_ids:
        where += f" OR message_id IN ({', '.join('?' * len(message_ids))})"
    res = client.query(
        f"SELECT DISTINCT id, message_id, mbox_source FROM {source} WHERE {where}",
        params=ids + message_ids,
    )
    if res.status != "success" or res.truncated:
        raise RuntimeError(
            f"Nothing more was archived: could not check what DuckLake already holds: {res.error or 'too many matches'}"
        )
    stored_ids = {row[0] for row in res.rows}
    stored_messages = {(row[1], row[2]) for row in res.rows if row[1]}
    return [
        r for r in records
        if r["id"] not in stored_ids and (r["message_id"], r["mbox_source"]) not in stored_messages
    ]


def archive_emails_to_ducklake(
    email_ids: Optional[List[str]] = None,
    older_than_months: Optional[int] = None,
    category: Optional[str] = None,
    mbox_path: Optional[str] = None,
    upload_raw_mbox: bool = True,
    move_and_delete_local: bool = False,
    delete_from_local_db: bool = False,
    batch_size: int = 250,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """
    Archives emails and/or .mbox files from local storage to DuckLake Lakehouse & Warehouse.
    Messages that are already in a category table, even under another category, are not added again.

    When the live tables are in DuckLake already, the rows are only marked as archived: a copy would say the
    same thing twice, and delete_from_local_db is ignored, as it would delete the only full copy.

    Args:
        email_ids: Specific list of email IDs to archive.
        older_than_months: Filter emails older than N months (e.g. 1, 3, 6, 12, 24).
        category: Filter by specific category.
        mbox_path: Specific mbox source prefix or file path.
        upload_raw_mbox: If True, uploads raw .mbox file(s) into DuckLake Warehouse partition.
        move_and_delete_local: If True, deletes each local .mbox file once the server has confirmed its content.
        delete_from_local_db: If True, deletes archived records from local DuckDB; otherwise sets is_archived = TRUE.
        batch_size: Number of records per DuckLake REST append batch.
        progress_callback: Optional (current, total, message) callback for tracking.

    Returns:
        Summary dict containing counts of archived emails, uploaded files, and status.
    """
    client = get_ducklake_client(timeout=60)
    in_lake = config.DATABASE == "ducklake"
    delete_from_local_db = delete_from_local_db and not in_lake
    con = get_db(read_only=True)

    conditions = []
    params: List[Any] = []

    if email_ids:
        placeholders = ", ".join(["?"] * len(email_ids))
        conditions.append(f"id IN ({placeholders})")
        params.extend(email_ids)

    if older_than_months and older_than_months > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=older_than_months * 30)).strftime("%Y-%m-%d")
        conditions.append("date < ?")
        params.append(cutoff)

    if category and category.strip():
        conditions.append("category = ?")
        params.append(category.strip())

    if mbox_path and mbox_path.strip():
        conditions.append("mbox_source LIKE ?")
        params.append(f"%{mbox_path.strip()}%")

    # If no conditions provided, do not perform unconstrained full wipe unless specifically intended
    if not conditions:
        return {"status": "error", "error": "No selection criteria provided (select IDs, age, or category)."}

    where_clause = " AND ".join(conditions)
    query = f"""
        SELECT id, message_id, in_reply_to, thread_id, sender, recipient, subject,
               date, clean_body, body, category, mbox_source, is_suspicious,
               scam_type, scam_confidence, btc_wallets
        FROM emails
        WHERE {where_clause}
    """

    try:
        rows = con.execute(query, params).fetchall()
        cols = [c[0] for c in con.description]
    finally:
        con.close()

    total_emails = len(rows)
    if total_emails == 0:
        if progress_callback:
            progress_callback(0, 0, "No emails matched the archival criteria.")
        return {
            "status": "success",
            "archived_count": 0,
            "uploaded_files_count": 0,
            "message": "No matching emails found to archive.",
        }

    if progress_callback:
        progress_callback(0, total_emails, f"Preparing to archive {total_emails} email(s) to DuckLake...")

    now_iso = datetime.now(timezone.utc).isoformat()
    unique_mbox_sources = set()
    records_to_send = []

    for r in rows:
        row_dict = dict(zip(cols, r))
        source = row_dict.get("mbox_source") or ""
        if source:
            unique_mbox_sources.add(source)

        rec = {
            "id": str(row_dict.get("id") or ""),
            "message_id": str(row_dict.get("message_id") or ""),
            "in_reply_to": str(row_dict.get("in_reply_to") or ""),
            "thread_id": str(row_dict.get("thread_id") or ""),
            "sender": str(row_dict.get("sender") or ""),
            "recipient": str(row_dict.get("recipient") or ""),
            "subject": str(row_dict.get("subject") or ""),
            "date": str(row_dict.get("date") or ""),
            "clean_body": str(row_dict.get("clean_body") or row_dict.get("body") or "")[:2500],
            "category": str(row_dict.get("category") or "unclassified"),
            "mbox_source": source,
            "is_suspicious": 1 if row_dict.get("is_suspicious") else 0,
            "scam_type": str(row_dict.get("scam_type") or ""),
            "archived_at": now_iso,
        }
        records_to_send.append(rec)

    # 1. Group structured email records by category table
    records_by_category: Dict[str, List[Dict[str, Any]]] = {}
    for rec in records_to_send:
        cat_tbl = sanitize_category_table(rec.get("category"))
        records_by_category.setdefault(cat_tbl, []).append(rec)

    # Write records into their respective category tables on DuckLake
    archived_count = total_emails if in_lake else 0
    skipped_count = 0
    details = {"project": {"tables": []}} if in_lake else client.get_project_details(files_limit=0)
    if in_lake:
        records_by_category = {}
    if not isinstance((details.get("project") or {}).get("tables"), list):
        # Without the list of tables every message would look new
        raise RuntimeError(f"Nothing was archived: could not read DuckLake's tables: {details.get('error', 'unknown error')}")
    stored_emails = emails_source(details["project"]["tables"])
    for cat_table, cat_records in records_by_category.items():
        for i in range(0, len(cat_records), batch_size):
            chunk = cat_records[i : i + batch_size]
            new = _not_archived(client, stored_emails, chunk)
            if new:
                res = client.write_table(cat_table, new, mode="append")
                if res.get("status") != "success":
                    logger.error("DuckLake write_table error for '%s': %s", cat_table, res)
                    raise RuntimeError(f"DuckLake write for '{cat_table}' failed: {res.get('error', 'unknown error')}")

            archived_count += len(new)
            skipped_count += len(chunk) - len(new)
            if progress_callback:
                progress_callback(
                    archived_count + skipped_count,
                    total_emails,
                    f"Archived {archived_count}/{total_emails} emails into DuckLake table '{cat_table}' "
                    f"({skipped_count} already there)...",
                )

        # Flush inlined small records buffer for this category table
        try:
            client.flush_inlined(cat_table)
        except Exception as e:
            logger.warning("Flush inlined error for %s (non-fatal): %s", cat_table, e)

    # 2. Upload raw .mbox files to DuckLake Warehouse partition if requested
    uploaded_files_count = 0
    deleted_files_count = 0
    file_errors: Dict[str, str] = {}
    if upload_raw_mbox and unique_mbox_sources:
        total_sources = len(unique_mbox_sources)
        if progress_callback:
            progress_callback(
                archived_count + skipped_count,
                total_emails,
                f"Uploading {total_sources} raw .mbox files to DuckLake Warehouse...",
            )

        try:
            imported = import_files(
                sorted(unique_mbox_sources),
                delete_local=move_and_delete_local,
                progress=lambda done, total, msg: progress_callback and progress_callback(archived_count + skipped_count, total_emails, msg),
            )
            uploaded_files_count = imported["mailboxes"] + imported["skipped"]
            deleted_files_count = imported["deleted_local"]
            file_errors = imported["errors"]
        except WarehouseImportError as exc:
            # The rows above are already stored, so still mark them as archived
            file_errors = {"import stopped": str(exc)}

    # 3. Update local DuckDB
    con_write = get_db(read_only=False)
    try:
        archived_ids = [r["id"] for r in records_to_send]
        id_chunks = [archived_ids[i : i + 500] for i in range(0, len(archived_ids), 500)]

        for chunk_ids in id_chunks:
            p_chunk = ", ".join(["?"] * len(chunk_ids))
            if delete_from_local_db:
                con_write.execute(f"DELETE FROM emails WHERE id IN ({p_chunk})", chunk_ids)
            else:
                con_write.execute(
                    f"UPDATE emails SET is_archived = TRUE WHERE id IN ({p_chunk})",
                    chunk_ids,
                )
    finally:
        con_write.close()

    summary_msg = (
        f"Marked {archived_count} email(s) as archived; {uploaded_files_count} raw file(s) are in the Warehouse."
        if in_lake else
        f"Successfully moved {archived_count} email(s) and {uploaded_files_count} raw file(s) to DuckLake."
    )
    if skipped_count:
        summary_msg += f" {skipped_count} email(s) were already archived and were not added again."
    if file_errors:
        logger.error("Mailbox files not imported: %s", file_errors)
        summary_msg += f" {len(file_errors)} mailbox file(s) had problems: see the log."
    if progress_callback:
        progress_callback(total_emails, total_emails, summary_msg)

    return {
        "status": "success",
        "archived_count": archived_count,
        "already_archived_count": skipped_count,
        "uploaded_files_count": uploaded_files_count,
        "deleted_local_files_count": deleted_files_count,
        "file_errors": file_errors,
        "message": summary_msg,
    }
