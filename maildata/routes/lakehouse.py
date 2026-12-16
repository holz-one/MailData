"""
DuckLake Analytical Lakehouse Web Routes
========================================
Provides endpoints for browsing archived emails in DuckLake,
moving/archiving emails and raw .mbox files based on selection,
inspecting DuckLake Warehouse files, and executing DuckDB analytical SQL.
"""

import logging
from datetime import datetime, timezone, timedelta
from flask import Blueprint, render_template, request, jsonify, abort

from maildata.ducklake_service import (
    get_ducklake_status,
    query_lakehouse,
    get_lakehouse_emails,
    get_lakehouse_email_detail,
    archive_emails_to_ducklake,
    read_warehouse_raw_file,
    delete_warehouse_raw_file,
    migrate_flat_warehouse_files,
)
from maildata.db import get_db, get_all_distinct_categories
from maildata.job_queue import job_queue
from maildata.config import get_ducklake_client

logger = logging.getLogger("maildata.routes.lakehouse")

lakehouse_bp = Blueprint("lakehouse", __name__, url_prefix="/lakehouse")


@lakehouse_bp.route("")
def lakehouse_page():
    """
    Main Lakehouse dashboard: view archived emails, move/archive tools,
    warehouse files, and DuckDB analytical query runner.
    """
    tab = request.args.get("tab", "emails")
    search = request.args.get("search", "").strip()
    category = request.args.get("category", "").strip()
    try:
        page = max(1, int(request.args.get("page", 1)))
    except (ValueError, TypeError):
        page = 1
    per_page = 25
    offset = (page - 1) * per_page

    # 1. Fetch remote DuckLake cluster / server status
    status_info = get_ducklake_status()

    # 2. Fetch archived emails if DuckLake is reachable
    email_data = {"emails": [], "total": 0, "total_pages": 1, "page": 1}
    if status_info.get("online"):
        try:
            email_data = get_lakehouse_emails(
                limit=per_page,
                offset=offset,
                search=search or None,
                category=category or None,
            )
        except Exception as e:
            logger.error("Failed to query DuckLake emails: %s", e)

    # 3. Fetch local mailbox stats for the selection/move tool
    local_stats = {"total_local": 0, "older_6m": 0, "older_1y": 0, "older_2y": 0}
    all_sources = []
    all_categories = []
    try:
        con = get_db(read_only=True)
        now_dt = datetime.now(timezone.utc)
        d6m = (now_dt - timedelta(days=180)).strftime("%Y-%m-%d")
        d1y = (now_dt - timedelta(days=365)).strftime("%Y-%m-%d")
        d2y = (now_dt - timedelta(days=730)).strftime("%Y-%m-%d")

        row = con.execute(f"""
            SELECT 
                COUNT(*) as total,
                COUNT(CASE WHEN date < '{d6m}' THEN 1 END) as cnt_6m,
                COUNT(CASE WHEN date < '{d1y}' THEN 1 END) as cnt_1y,
                COUNT(CASE WHEN date < '{d2y}' THEN 1 END) as cnt_2y
            FROM emails
        """).fetchone()

        if row:
            local_stats = {
                "total_local": row[0] or 0,
                "older_6m": row[1] or 0,
                "older_1y": row[2] or 0,
                "older_2y": row[3] or 0,
            }

        sources_rows = con.execute("SELECT DISTINCT mbox_source FROM emails WHERE mbox_source IS NOT NULL ORDER BY mbox_source LIMIT 100").fetchall()
        all_sources = [r[0] for r in sources_rows if r[0]]
        con.close()
    except Exception as e:
        logger.warning("Could not calculate local archive stats: %s", e)

    try:
        all_categories = get_all_distinct_categories()
    except Exception:
        all_categories = []

    # 4. Count legacy flat-named warehouse files needing migration
    flat_warehouse_count = 0
    for rf in status_info.get("raw_files", []):
        sp = rf.get("source_path") or rf.get("file_name") or ""
        if "__" in sp and "/" not in sp:
            flat_warehouse_count += 1

    return render_template(
        "lakehouse.html",
        status=status_info,
        tab=tab,
        emails=email_data.get("emails", []),
        total=email_data.get("total", 0),
        page=email_data.get("page", 1),
        total_pages=email_data.get("total_pages", 1),
        search=search,
        category=category,
        local_stats=local_stats,
        all_sources=all_sources,
        all_categories=all_categories,
        flat_warehouse_count=flat_warehouse_count,
    )


@lakehouse_bp.route("/api/archive", methods=["POST"])
def api_archive():
    """
    Enqueues an archival job to move/archive selected emails and/or mbox files to DuckLake.
    """
    data = request.get_json(force=True, silent=True) or {}
    email_ids = data.get("email_ids")
    if isinstance(email_ids, str):
        email_ids = [eid.strip() for eid in email_ids.split(",") if eid.strip()]
    elif isinstance(email_ids, list):
        email_ids = [str(eid).strip() for eid in email_ids if eid]
    else:
        email_ids = None

    try:
        older_than_months = int(data.get("older_than_months", 0))
    except (ValueError, TypeError):
        older_than_months = 0

    category = data.get("category", "").strip() or None
    mbox_path = data.get("mbox_path", "").strip() or None
    upload_raw_mbox = bool(data.get("upload_raw_mbox", True))
    move_and_delete_local = bool(data.get("move_and_delete_local", False))
    delete_from_local_db = bool(data.get("delete_from_local_db", False))

    if not email_ids and older_than_months <= 0 and not category and not mbox_path:
        return jsonify({"success": False, "error": "Please provide emails, an age filter, or a category to archive."}), 400

    desc_parts = []
    if email_ids:
        desc_parts.append(f"{len(email_ids)} selected emails")
    if older_than_months > 0:
        desc_parts.append(f"emails older than {older_than_months} months")
    if category:
        desc_parts.append(f"category '{category}'")
    if mbox_path:
        desc_parts.append(f"mbox '{mbox_path}'")
    desc_str = ", ".join(desc_parts)

    def run_archive_job(progress_callback=None):
        return archive_emails_to_ducklake(
            email_ids=email_ids,
            older_than_months=older_than_months,
            category=category,
            mbox_path=mbox_path,
            upload_raw_mbox=upload_raw_mbox,
            move_and_delete_local=move_and_delete_local,
            delete_from_local_db=delete_from_local_db,
            progress_callback=progress_callback,
        )

    job_id = job_queue.enqueue(
        name=f"DuckLake Archival ({desc_str})",
        func=run_archive_job,
        job_type="lakehouse_archive",
    )

    return jsonify({
        "success": True,
        "job_id": job_id,
        "message": f"Archival job queued: {desc_str}",
    })


@lakehouse_bp.route("/api/query", methods=["POST"])
def api_query():
    """
    Executes an analytical SQL query against the DuckLake compute engine.
    """
    data = request.get_json(force=True, silent=True) or {}
    sql = data.get("query", "").strip()
    if not sql:
        return jsonify({"status": "error", "error": "Empty SQL query."}), 400

    try:
        res = query_lakehouse(sql)
        return jsonify(res)
    except Exception as e:
        logger.error("DuckLake query failed: %s", e)
        return jsonify({"status": "error", "error": str(e)}), 500


@lakehouse_bp.route("/api/email/<email_id>")
def api_email_detail(email_id):
    """
    Retrieves full detail of an archived email from DuckLake.
    """
    detail = get_lakehouse_email_detail(email_id)
    if not detail:
        return jsonify({"status": "error", "error": "Archived email not found in DuckLake"}), 404
    return jsonify({"status": "success", "email": detail})


@lakehouse_bp.route("/api/warehouse/preview", methods=["GET"])
@lakehouse_bp.route("/api/warehouse/preview/<path:filename>", methods=["GET"])
def api_warehouse_preview(filename=None):
    """
    Previews lines of a raw .mbox or log file from the DuckLake Warehouse.
    """
    if not filename:
        filename = request.args.get("file", "").strip()
    if not filename:
        return jsonify({"status": "error", "error": "No filename specified"}), 400
    try:
        max_lines = int(request.args.get("lines", 100))
    except (ValueError, TypeError):
        max_lines = 100
    res = read_warehouse_raw_file(filename, preview=True, max_lines=max_lines)
    return jsonify(res)


@lakehouse_bp.route("/api/warehouse", methods=["DELETE"])
@lakehouse_bp.route("/api/warehouse/<path:filename>", methods=["DELETE"])
def api_warehouse_delete(filename=None):
    """
    Deletes a raw file from the DuckLake Warehouse.
    """
    if not filename:
        filename = request.args.get("file", "").strip()
    if not filename:
        return jsonify({"status": "error", "error": "No filename specified"}), 400
    res = delete_warehouse_raw_file(filename)
    return jsonify(res)


@lakehouse_bp.route("/api/warehouse/migrate", methods=["POST"])
def api_warehouse_migrate():
    """
    Queues a background job to reorganize legacy flat Warehouse files (MailBoxData__...)
    into the identical nested folder structure (MailBoxData/.../...).
    """
    def run_migrate_job(progress_callback=None):
        return migrate_flat_warehouse_files(workers=2, progress_callback=progress_callback)

    job_id = job_queue.enqueue(
        name="Migrate Warehouse Folder Layout",
        func=run_migrate_job,
        job_type="lakehouse_migrate",
    )
    return jsonify({
        "success": True,
        "job_id": job_id,
        "message": "Warehouse layout migration queued.",
    })


@lakehouse_bp.route("/api/flush", methods=["POST"])
def api_flush():
    """
    Forces a flush of inlined small records buffer on DuckLake.
    """
    client = get_ducklake_client(timeout=30)
    data = request.get_json(force=True, silent=True) or {}
    table_name = data.get("table_name")
    res = client.flush_inlined(table_name)
    return jsonify(res)
