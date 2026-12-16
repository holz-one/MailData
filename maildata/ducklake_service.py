"""
DuckLake Archival & Analytical Lakehouse Service
================================================
Handles moving and archiving emails and raw .mbox files from local storage (DuckDB / MailBoxData)
into the remote DuckLake analytical lakehouse and warehouse storage (Orange Pi RV2).
"""

import os
import re
import shutil
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from maildata.config import get_ducklake_client, BASE_DIR, DUCKLAKE_BASE_URL, DUCKLAKE_PROJECT
from maildata.db import get_db

logger = logging.getLogger("maildata.ducklake_service")


def sanitize_category_table(category: Optional[str]) -> str:
    """
    Normalizes an email category into a valid DuckLake table name.
    e.g., 'marketing_sales' -> 'marketing_sales', 'work' -> 'work', None -> 'unclassified'.
    """
    cat = (category or "").strip().lower()
    if not cat:
        return "unclassified"
    clean = re.sub(r"[^a-z0-9_]+", "_", cat).strip("_")
    return clean or "unclassified"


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
        }

    proj_resp = client.get_project_details()
    proj_data = proj_resp.get("project", {})
    stats = proj_data.get("stats", {})
    storage = status_resp.get("storage", {})

    raw_files = proj_data.get("raw_files", [])
    if raw_files:
        normalized_files = []
        prefix_rel = f"{DUCKLAKE_PROJECT}/"
        prefix_abs = f"/srv/Warehouse/{DUCKLAKE_PROJECT}/"
        for rf in raw_files:
            item = dict(rf)
            rel = item.get("relative_path") or ""
            fpath = item.get("file_path") or ""
            if rel.startswith(prefix_rel):
                src = rel[len(prefix_rel):]
            elif fpath.startswith(prefix_abs):
                src = fpath[len(prefix_abs):]
            else:
                src = item.get("source_path") or item.get("name") or item.get("file_name") or ""
            src = os.path.normpath(src).replace("\\", "/").lstrip("/")
            item["source_path"] = src
            item.setdefault("format", item.get("file_format") or "mbox")
            item.setdefault("updated_at", item.get("last_scanned") or "")
            normalized_files.append(item)
        raw_files = normalized_files
    else:
        try:
            src_res = client.query(f"SELECT DISTINCT mbox_source FROM read_parquet('/srv/DuckLake/{DUCKLAKE_PROJECT}/*.parquet') WHERE mbox_source IS NOT NULL AND mbox_source != ''")
            if src_res.status == "success" and src_res.rows:
                raw_files = []
                for r in src_res.rows:
                    src = os.path.normpath(r[0]).replace("\\", "/").lstrip("/")
                    raw_files.append({
                        "file_name": os.path.basename(src),
                        "name": src,
                        "source_path": src,
                        "format": "mbox",
                        "relative_path": f"{DUCKLAKE_PROJECT}/{src}",
                    })
        except Exception:
            pass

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


def get_lakehouse_emails(
    limit: int = 50,
    offset: int = 0,
    search: Optional[str] = None,
    category: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Queries archived emails from DuckLake category tables.
    If category is specified, queries the dedicated maildata_<category> table.
    Otherwise queries across all category Parquet files in the project partition.
    """
    client = get_ducklake_client(timeout=30)
    where_clauses = []

    if category and category.strip():
        cat_tbl = sanitize_category_table(category)
        table_source = f"maildata_{cat_tbl}"
    else:
        table_source = f"read_parquet('/srv/DuckLake/{DUCKLAKE_PROJECT}/*.parquet')"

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
    Retrieves full archived email metadata from DuckLake category parquet files.
    """
    client = get_ducklake_client(timeout=15)
    safe_id = email_id.replace("'", "''")
    res = client.query(f"SELECT * FROM read_parquet('/srv/DuckLake/{DUCKLAKE_PROJECT}/*.parquet') WHERE id = '{safe_id}' LIMIT 1")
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

    Args:
        email_ids: Specific list of email IDs to archive.
        older_than_months: Filter emails older than N months (e.g. 1, 3, 6, 12, 24).
        category: Filter by specific category.
        mbox_path: Specific mbox source prefix or file path.
        upload_raw_mbox: If True, uploads raw .mbox file(s) into DuckLake Warehouse partition.
        move_and_delete_local: If True, deletes local .mbox files after successful upload to DuckLake.
        delete_from_local_db: If True, deletes archived records from local DuckDB; otherwise sets is_archived = TRUE.
        batch_size: Number of records per DuckLake REST append batch.
        progress_callback: Optional (current, total, message) callback for tracking.

    Returns:
        Summary dict containing counts of archived emails, uploaded files, and status.
    """
    client = get_ducklake_client(timeout=60)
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
    archived_count = 0
    for cat_table, cat_records in records_by_category.items():
        for i in range(0, len(cat_records), batch_size):
            chunk = cat_records[i : i + batch_size]
            res = client.write_table(cat_table, chunk, mode="append")
            if res.get("status") != "success":
                logger.error("DuckLake write_table error for '%s': %s", cat_table, res)
                raise RuntimeError(f"DuckLake write for '{cat_table}' failed: {res.get('error', 'unknown error')}")

            archived_count += len(chunk)
            if progress_callback:
                progress_callback(
                    archived_count,
                    total_emails,
                    f"Archived {archived_count}/{total_emails} emails into DuckLake table '{cat_table}'...",
                )

        # Flush inlined small records buffer for this category table
        try:
            client.flush_inlined(cat_table)
        except Exception as e:
            logger.warning("Flush inlined error for %s (non-fatal): %s", cat_table, e)

    # 2. Upload raw .mbox files to DuckLake Warehouse partition if requested
    uploaded_files_count = 0
    deleted_files_count = 0
    if upload_raw_mbox and unique_mbox_sources:
        total_sources = len(unique_mbox_sources)
        if progress_callback:
            progress_callback(
                archived_count,
                total_emails,
                f"Uploading {total_sources} raw .mbox files to DuckLake Warehouse...",
            )

        for s_idx, mbox_rel_path in enumerate(unique_mbox_sources, 1):
            local_full_path = os.path.abspath(mbox_rel_path)
            if not os.path.isfile(local_full_path):
                continue

            # Preserve identical original directory and file layout in DuckLake Warehouse
            try:
                rel_from_base = os.path.relpath(local_full_path, str(BASE_DIR))
                if not rel_from_base.startswith(".."):
                    remote_filename = rel_from_base.replace("\\", "/").lstrip("/")
                else:
                    remote_filename = os.path.normpath(mbox_rel_path).replace("\\", "/").lstrip("/")
            except ValueError:
                remote_filename = os.path.normpath(mbox_rel_path).replace("\\", "/").lstrip("/")

            upload_res = client.upload_warehouse_file(remote_filename, local_full_path)
            if upload_res.get("status") == "success":
                uploaded_files_count += 1
                # If move_and_delete_local is requested, remove the local file
                if move_and_delete_local:
                    try:
                        os.remove(local_full_path)
                        deleted_files_count += 1
                        # Cleanup empty directory if empty
                        parent_dir = os.path.dirname(local_full_path)
                        if os.path.isdir(parent_dir) and not os.listdir(parent_dir):
                            os.removedirs(parent_dir)
                    except Exception as del_err:
                        logger.warning("Failed to remove local file %s: %s", local_full_path, del_err)

            if progress_callback and (s_idx % 5 == 0 or s_idx == total_sources):
                progress_callback(
                    archived_count,
                    total_emails,
                    f"Uploaded {uploaded_files_count}/{total_sources} mbox files to Warehouse...",
                )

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

    summary_msg = f"Successfully moved {archived_count} email(s) and {uploaded_files_count} raw file(s) to DuckLake."
    if progress_callback:
        progress_callback(total_emails, total_emails, summary_msg)

    return {
        "status": "success",
        "archived_count": archived_count,
        "uploaded_files_count": uploaded_files_count,
        "deleted_local_files_count": deleted_files_count,
        "message": summary_msg,
    }


def migrate_flat_warehouse_files(
    workers: int = 2,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """
    Migrates legacy flat Warehouse files (e.g. 'MailBoxData__acct__2017__09__10__msg.mbox')
    into the identical nested folder structure ('MailBoxData/acct/2017/09/10/msg.mbox').
    Verifies successful upload and byte count before removing each legacy flat file.
    """
    client = get_ducklake_client(timeout=120)
    proj_resp = client.get_project_details()
    raw_files = proj_resp.get("project", {}).get("raw_files", [])

    prefix_rel = f"{DUCKLAKE_PROJECT}/"
    nested_sizes: Dict[str, int] = {}
    flat_items: List[Tuple[str, int]] = []

    for rf in raw_files:
        rel = rf.get("relative_path") or ""
        src = rel[len(prefix_rel):] if rel.startswith(prefix_rel) else (rf.get("file_name") or "")
        src = os.path.normpath(src).replace("\\", "/").lstrip("/")
        size = int(rf.get("file_size_bytes") or 0)
        if "/" not in src and "__" in src:
            flat_items.append((src, size))
        else:
            nested_sizes[src] = size

    total_flat = len(flat_items)
    if total_flat == 0:
        msg = "All DuckLake Warehouse files already match the nested folder structure."
        if progress_callback:
            progress_callback(0, 0, msg)
        return {
            "status": "success",
            "total_flat": 0,
            "migrated_count": 0,
            "failed_count": 0,
            "errors": [],
            "message": msg,
        }

    def _migrate_one(item: Tuple[str, int]) -> Tuple[bool, str, Optional[str]]:
        flat_name, expected_size = item
        nested_path = flat_name.replace("__", "/")
        worker_client = get_ducklake_client(timeout=180)
        try:
            # If exact nested file already exists with same size, just remove the flat duplicate
            if expected_size > 0 and nested_sizes.get(nested_path) == expected_size:
                del_res = worker_client.delete_warehouse_file(flat_name)
                if del_res.get("status") == "success":
                    return True, nested_path, None
                return False, flat_name, f"Delete duplicate failed: {del_res.get('error', del_res)}"

            read_res = worker_client.read_warehouse_file(flat_name, preview=False)
            raw_bytes = read_res.get("raw_content")
            if read_res.get("status") != "success" or not isinstance(raw_bytes, (bytes, bytearray)):
                # Fallback to local file if exact copy exists
                local_candidate = os.path.join(str(BASE_DIR), nested_path)
                if os.path.isfile(local_candidate):
                    with open(local_candidate, "rb") as f:
                        raw_bytes = f.read()
                else:
                    return False, flat_name, f"Read failed: {read_res.get('error', 'missing bytes')}"

            if expected_size > 0 and len(raw_bytes) != expected_size:
                return False, flat_name, f"Size mismatch: got {len(raw_bytes)}, expected {expected_size}"

            up_res = worker_client.upload_warehouse_file(nested_path, raw_bytes)
            if up_res.get("status") != "success":
                return False, flat_name, f"Upload failed: {up_res.get('error', up_res)}"

            written_size = int(up_res.get("file_size_bytes") or up_res.get("bytes_written") or 0)
            if len(raw_bytes) > 0 and written_size != len(raw_bytes):
                return False, flat_name, f"Uploaded size mismatch: {written_size} vs {len(raw_bytes)}"

            del_res = worker_client.delete_warehouse_file(flat_name)
            if del_res.get("status") != "success":
                return False, flat_name, f"Delete flat failed after upload: {del_res.get('error', del_res)}"

            return True, nested_path, None
        except Exception as exc:
            return False, flat_name, str(exc)

    migrated_count = 0
    failed_count = 0
    errors: List[str] = []

    safe_workers = max(1, min(int(workers), 3))
    with ThreadPoolExecutor(max_workers=safe_workers) as executor:
        futures = {executor.submit(_migrate_one, item): item[0] for item in flat_items}
        for idx, fut in enumerate(as_completed(futures), 1):
            ok, target, err = fut.result()
            if ok:
                migrated_count += 1
            else:
                failed_count += 1
                errors.append(f"{target}: {err}")
            if progress_callback:
                progress_callback(idx, total_flat, f"Migrated {migrated_count}/{total_flat} files ({failed_count} failed)")

    summary = f"Migrated {migrated_count}/{total_flat} legacy flat Warehouse files to nested layout ({failed_count} failed)."
    return {
        "status": "success" if failed_count == 0 else ("partial" if migrated_count > 0 else "error"),
        "total_flat": total_flat,
        "migrated_count": migrated_count,
        "failed_count": failed_count,
        "errors": errors[:25],
        "message": summary,
    }
