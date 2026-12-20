import html
import io
from flask import Blueprint, render_template, request, abort, jsonify, send_file, Response, current_app
from maildata.db import (
    get_stats, get_emails, get_email_by_id, get_crypto_intelligence, 
    get_all_accounts, get_mailboxes_by_account, get_all_distinct_sources,
    get_senders_summary, get_domains_summary, tag_emails, get_all_distinct_categories, get_attachment_texts,
    get_email_status_counts, get_scam_intelligence,
    get_whitelist, add_to_whitelist, remove_from_whitelist, apply_whitelist_to_existing_emails,
    get_timeline_years, get_timeline_months, get_timeline_days, get_category_groups
)
from maildata.parser import locate_mbox_message, extract_attachments, get_attachment_by_index, extract_html_body, sanitize_email_html

main_bp = Blueprint("main", __name__)


@main_bp.route("/")
def index():
    return render_template("index.html")


@main_bp.route("/maildata.jpg")
def maildata_image():
    return current_app.send_static_file("maildata.jpg")


@main_bp.route("/dashboard")
def dashboard():
    stats = get_stats()
    accounts = get_all_accounts()
    recent_emails, _ = get_emails(limit=10)
    return render_template(
        "dashboard.html",
        stats=stats,
        accounts=accounts,
        recent_emails=recent_emails,
    )


@main_bp.route("/emails")
def emails():
    page = int(request.args.get("page", 1))
    per_page = int(request.args.get("per_page", 25))
    source = request.args.get("source", "").strip() or None
    category = request.args.get("category", "").strip() or None
    year = request.args.get("year", "").strip() or None
    month = request.args.get("month", "").strip() or None
    day = request.args.get("day", "").strip() or None
    status = request.args.get("status", "all").strip().lower()
    if status not in ("all", "unarchived", "archived", "scam", "suspicious"):
        status = "all"
    has_wallets = request.args.get("has_wallets") == "1"
    thread = request.args.get("thread", "").strip() or None
    conversations = request.args.get("view") == "conversations" and not thread
    search = request.args.get("search", "").strip() or None

    offset = (page - 1) * per_page
    email_list, total = get_emails(
        limit=per_page,
        offset=offset,
        source=source,
        category=category,
        has_wallets=has_wallets,
        search=search,
        status=status,
        year=year,
        month=month,
        day=day,
        thread=thread,
        conversations=conversations,
    )

    total_pages = max(1, (total + per_page - 1) // per_page)
    all_sources = get_all_distinct_sources()
    status_counts = get_email_status_counts()
    categories = get_all_distinct_categories()

    return render_template(
        "emails.html",
        emails=email_list,
        total=total,
        page=page,
        per_page=per_page,
        total_pages=total_pages,
        source=source or "",
        category=category or "",
        year=year or "",
        month=month or "",
        day=day or "",
        status=status,
        has_wallets=has_wallets,
        thread=thread or "",
        view="conversations" if conversations else "",
        search=search or "",
        all_sources=all_sources,
        status_counts=status_counts,
        categories=categories,
    )


@main_bp.route("/emails/<path:email_id>")
def email_detail(email_id):
    msg_meta = get_email_by_id(email_id)
    if not msg_meta:
        abort(404, description="Email not found")

    raw_msg = locate_mbox_message(email_id, msg_meta["mbox_source"])
    attachments = extract_attachments(raw_msg) if raw_msg else []
    html_body = extract_html_body(raw_msg) if raw_msg else None

    # Inspect security metadata (tracking images, suspicious links)
    sec_meta = {"remote_images_count": 0, "has_remote_images": False, "suspicious_links": [], "total_links": 0}
    if html_body:
        _, sec_meta = sanitize_email_html(html_body, allow_remote_images=False, enable_link_gate=False)

    # Retrieve conversation thread if linked
    thread_messages = []
    thread_summary = None
    if msg_meta.get("thread_id"):
        from maildata.threading_engine import get_conversation_thread
        from maildata.db import get_thread_summary
        thread_messages = get_conversation_thread(msg_meta["thread_id"])
        thread_summary = get_thread_summary(msg_meta["thread_id"])

    return render_template(
        "email_detail.html", 
        email=msg_meta, 
        attachments=attachments,
        has_html=bool(html_body),
        has_raw=raw_msg is not None,
        thread_messages=thread_messages,
        thread_summary=thread_summary,
        attachment_texts=[a for a in get_attachment_texts(email_id) if a["markdown"]],
        sec_meta=sec_meta,
    )


@main_bp.route("/emails/<path:email_id>/html")
def email_html_view(email_id):
    msg_meta = get_email_by_id(email_id)
    if not msg_meta:
        abort(404, description="Email not found")

    raw_msg = locate_mbox_message(email_id, msg_meta["mbox_source"])
    if not raw_msg:
        abort(404, description="Raw email mbox source not found on disk")

    html_content = extract_html_body(raw_msg)
    if not html_content:
        clean_text = html.escape(msg_meta.get("body", ""))
        html_content = f"<!DOCTYPE html><html><body style='font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;padding:20px;white-space:pre-wrap;color:#1e293b;line-height:1.6;'>{clean_text}</body></html>"

    show_remote = request.args.get("show_remote_images", "0") in ("1", "true")
    sanitized_html, meta = sanitize_email_html(html_content, allow_remote_images=show_remote, enable_link_gate=True)

    resp = Response(sanitized_html, mimetype="text/html")
    img_policy = "img-src http: https: data: cid:;" if show_remote else "img-src 'self' data: cid:;"

    # Strict Content Security Policy to enforce zero script execution defense-in-depth
    resp.headers["Content-Security-Policy"] = (
        "default-src 'none'; "
        "script-src 'none'; "
        "script-src-elem 'none'; "
        "script-src-attr 'none'; "
        "style-src 'unsafe-inline' https:; "
        f"{img_policy} "
        "font-src https: data:; "
        "frame-ancestors 'self';"
    )
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    return resp


@main_bp.route("/security/link-gate")
def security_link_gate():
    """Anti-phishing link gate: inspects destination URLs and presents a warning for suspicious links."""
    from maildata.security import inspect_url
    url = request.args.get("url", "").strip()
    anchor_text = request.args.get("text", "").strip()
    check = inspect_url(url, anchor_text)
    return render_template("link_warning.html", check=check)


@main_bp.route("/emails/<path:email_id>/attachments/<int:part_index>/<path:filename>")
def download_attachment(email_id, part_index, filename):
    msg_meta = get_email_by_id(email_id)
    if not msg_meta:
        abort(404, description="Email record not found")

    raw_msg = locate_mbox_message(email_id, msg_meta["mbox_source"])
    if not raw_msg:
        abort(404, description="Raw email mbox source not found on disk")

    payload, fname, ctype = get_attachment_by_index(raw_msg, part_index)
    if payload is None:
        abort(404, description="Attachment MIME part not found")

    from maildata.security import sanitize_image_data, sanitize_svg_data

    # If preview requested, return inline with appropriate mimetype and sanitization
    is_preview = request.args.get("preview") == "1"
    ctype_lower = (ctype or "").lower()
    fname_lower = (fname or filename or "").lower()

    if is_preview:
        if fname_lower.endswith(".svg") or ctype_lower == "image/svg+xml":
            clean_svg, _ = sanitize_svg_data(payload)
            resp = Response(clean_svg, mimetype="image/svg+xml")
            resp.headers["Content-Disposition"] = f'inline; filename="{fname or filename}"'
            resp.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline';"
            resp.headers["X-Content-Type-Options"] = "nosniff"
            return resp

        if ctype_lower.startswith("image/") or fname_lower.endswith((".jpg", ".jpeg", ".png", ".gif", ".webp")):
            clean_img, _ = sanitize_image_data(payload, fname_lower)
            resp = Response(clean_img, mimetype=ctype or "image/jpeg")
            resp.headers["Content-Disposition"] = f'inline; filename="{fname or filename}"'
            resp.headers["Content-Security-Policy"] = "default-src 'none';"
            resp.headers["X-Content-Type-Options"] = "nosniff"
            return resp

    return send_file(
        io.BytesIO(payload),
        mimetype=ctype or "application/octet-stream",
        as_attachment=not is_preview,
        download_name=fname or filename
    )


@main_bp.route("/mailboxes")
def mailboxes():
    grouped = get_mailboxes_by_account()
    accounts = get_all_accounts()

    total_mboxes = sum(len(items) for items in grouped.values())
    total_emails = sum(sum(item["count"] for item in items) for items in grouped.values())

    return render_template(
        "mailboxes.html",
        grouped_mailboxes=grouped,
        accounts=accounts,
        total_mboxes=total_mboxes,
        total_emails=total_emails,
    )


@main_bp.route("/senders")
def senders():
    tab = request.args.get("tab", "senders")
    if tab not in ("senders", "domains"):
        tab = "senders"

    page = int(request.args.get("page", 1))
    per_page = int(request.args.get("per_page", 50))
    search = request.args.get("search", "").strip() or None
    category = request.args.get("category", "").strip() or None
    hide_archived_param = request.args.get("hide_archived", "0")
    hide_archived = hide_archived_param in ("1", "true", "yes")

    offset = (page - 1) * per_page
    if tab == "senders":
        items, total = get_senders_summary(
            limit=per_page, offset=offset, search=search, category=category, hide_archived=hide_archived
        )
    else:
        items, total = get_domains_summary(
            limit=per_page, offset=offset, search=search, category=category, hide_archived=hide_archived
        )

    total_pages = max(1, (total + per_page - 1) // per_page)
    categories = get_all_distinct_categories()

    return render_template(
        "senders.html",
        tab=tab,
        items=items,
        total=total,
        page=page,
        per_page=per_page,
        total_pages=total_pages,
        search=search or "",
        category=category or "",
        categories=categories,
        hide_archived=hide_archived,
    )


@main_bp.route("/api/tag", methods=["POST"])
def api_tag():
    data = request.get_json() or {}
    target_type = data.get("type", "sender")
    target = data.get("target")
    category = data.get("category")

    if not target or not category:
        return jsonify({"success": False, "message": "Missing target or category"}), 400

    updated = tag_emails(target_type, target, category)
    return jsonify({
        "success": True,
        "updated": updated,
        "category": category.strip().lower().replace(" ", "_"),
        "message": f"Successfully tagged {updated:,} email(s) as '{category}'."
    })


@main_bp.route("/api/archive-by-target", methods=["POST"])
def api_archive_by_target():
    from maildata.archiver import archive_by_target
    from maildata.job_queue import job_queue

    data = request.get_json() or {}
    target_type = data.get("type", "sender")
    target = data.get("target")
    category = data.get("category", "")
    delete_from_server = bool(data.get("delete_from_server", True))

    if not target:
        return jsonify({"success": False, "message": "Missing target identifier"}), 400

    if request.args.get("sync") == "1":
        res = archive_by_target(target_type, target, category, delete_from_server=delete_from_server)
        return jsonify(res)

    job_name = f"Archive {target_type}: {target}"
    job_id = job_queue.enqueue(
        name=job_name,
        func=archive_by_target,
        kwargs={
            "target_type": target_type,
            "target": target,
            "category": category,
            "delete_from_server": delete_from_server,
        },
        job_type="archive_target"
    )
    return jsonify({
        "success": True,
        "job_id": job_id,
        "queued": True,
        "message": f"Started for {target}"
    })


@main_bp.route("/api/accounts/purge-archived", methods=["POST"])
def api_purge_archived_from_server():
    """
    Enqueues a background task that moves mail that is stored already to the mail servers' Trash.
    """
    from maildata.archiver import purge_archived_from_server
    from maildata.job_queue import job_queue

    if request.args.get("sync") == "1":
        return jsonify(purge_archived_from_server())

    job_id = job_queue.enqueue(
        name="Move Stored Mail to Trash",
        func=purge_archived_from_server,
        job_type="purge_server"
    )
    return jsonify({
        "success": True,
        "job_id": job_id,
        "queued": True,
        "message": "Started: each stored copy is checked before its email is moved to Trash."
    })


@main_bp.route("/api/jobs", methods=["GET"])
def api_get_jobs():
    from maildata.job_queue import job_queue
    return jsonify({
        "success": True,
        "summary": job_queue.get_summary(),
        "jobs": job_queue.get_all_jobs(),
    })


@main_bp.route("/api/jobs/<job_id>", methods=["GET"])
def api_get_job(job_id):
    from maildata.job_queue import job_queue
    job = job_queue.get_job(job_id)
    if not job:
        return jsonify({"success": False, "message": "Job not found"}), 404
    return jsonify({"success": True, "job": job})


@main_bp.route("/api/jobs/clear-completed", methods=["POST"])
def api_clear_completed_jobs():
    from maildata.job_queue import job_queue
    count = job_queue.clear_completed()
    return jsonify({"success": True, "cleared_count": count})


@main_bp.route("/intelligence")
def intelligence():
    crypto_items = get_crypto_intelligence()
    scam_items = get_scam_intelligence()

    # Group by wallet to find linked senders
    wallet_map = {}
    for item in crypto_items:
        for w in item.get("btc_wallets", []):
            if w not in wallet_map:
                wallet_map[w] = {"wallet": w, "senders": set(), "emails": []}
            wallet_map[w]["senders"].add(item.get("sender"))
            wallet_map[w]["emails"].append(item)

    # Convert sets to lists
    summary = []
    for w, data in wallet_map.items():
        summary.append({
            "wallet": w,
            "senders": list(data["senders"]),
            "count": len(data["emails"]),
            "sample_subject": data["emails"][0].get("subject") if data["emails"] else "",
        })

    # Group scams by scam_type
    scam_breakdown = {}
    for s in scam_items:
        stype = s.get("scam_type") or "unclassified_fraud"
        scam_breakdown[stype] = scam_breakdown.get(stype, 0) + 1

    return render_template(
        "intelligence.html",
        items=crypto_items,
        wallets_summary=summary,
        scam_items=scam_items,
        scam_breakdown=scam_breakdown,
    )


@main_bp.route("/api/migration/start", methods=["POST"])
def api_start_migration():
    from maildata.migrator import migrate_all_mailboxes
    from maildata.job_queue import job_queue

    job_id = job_queue.enqueue(
        name="Full Migration to Single-Email MailBoxData & Embeddings",
        func=migrate_all_mailboxes,
        job_type="migration"
    )
    return jsonify({
        "success": True,
        "job_id": job_id,
        "message": "Migration to single-email MailBoxData started in background."
    })


@main_bp.route("/whitelist")
def whitelist_page():
    rules = get_whitelist()
    categories = get_all_distinct_categories()
    return render_template("whitelist.html", rules=rules, categories=categories)


@main_bp.route("/api/whitelist", methods=["POST"])
def api_add_whitelist():
    data = request.get_json(silent=True) or request.form
    pattern = data.get("pattern", "").strip()
    rule_type = data.get("type", "domain").strip().lower()
    category = data.get("category", "work").strip().lower()
    notes = data.get("notes", "").strip()

    if not pattern:
        return jsonify({"success": False, "error": "Pattern is required"}), 400

    rule = add_to_whitelist(pattern=pattern, type_str=rule_type, category=category, notes=notes)
    
    # Auto-apply if requested
    auto_apply = str(data.get("apply", "1")).lower() in ("1", "true", "yes")
    apply_res = {}
    if auto_apply:
        apply_res = apply_whitelist_to_existing_emails()

    return jsonify({
        "success": True,
        "rule": rule,
        "apply_result": apply_res,
        "message": f"Added whitelist rule '{pattern}' successfully."
    })


@main_bp.route("/api/whitelist/<rule_id>", methods=["DELETE"])
def api_delete_whitelist(rule_id):
    success = remove_from_whitelist(rule_id)
    return jsonify({"success": success})


@main_bp.route("/api/whitelist/apply", methods=["POST"])
def api_apply_whitelist():
    result = apply_whitelist_to_existing_emails()
    return jsonify({
        "success": True,
        "result": result,
        "message": f"Applied whitelist: {result.get('unflagged_count', 0)} false positives cleared."
    })


# ==============================================================================
# Date Hierarchy View (Timeline: Year > Month > Day)
# ==============================================================================

@main_bp.route("/timeline")
def timeline():
    years = get_timeline_years()
    selected_year = request.args.get("year", "").strip() or (years[0]["year"] if years else None)
    selected_month = request.args.get("month", "").strip() or None
    selected_day = request.args.get("day", "").strip() or None

    months = get_timeline_months(selected_year) if selected_year else []
    if selected_year and not selected_month and months:
        selected_month = months[0]["month"]

    days = get_timeline_days(selected_year, selected_month) if (selected_year and selected_month) else []

    # Get sample emails for current drill-down
    drill_emails = []
    drill_total = 0
    if selected_year:
        drill_emails, drill_total = get_emails(
            limit=25,
            offset=0,
            year=selected_year,
            month=selected_month,
            day=selected_day,
        )

    return render_template(
        "timeline.html",
        years=years,
        selected_year=selected_year,
        months=months,
        selected_month=selected_month,
        days=days,
        selected_day=selected_day,
        drill_emails=drill_emails,
        drill_total=drill_total,
    )


@main_bp.route("/api/timeline")
def api_timeline():
    year = request.args.get("year", "").strip() or None
    month = request.args.get("month", "").strip() or None

    if year and month:
        days = get_timeline_days(year, month)
        return jsonify({"success": True, "type": "days", "year": year, "month": month, "data": days})
    elif year:
        months = get_timeline_months(year)
        return jsonify({"success": True, "type": "months", "year": year, "data": months})
    else:
        years = get_timeline_years()
        return jsonify({"success": True, "type": "years", "data": years})


# ==============================================================================
# Category Grouping View
# ==============================================================================

@main_bp.route("/categories")
def categories():
    category_groups = get_category_groups()
    counts = get_email_status_counts()  # an email can be in several categories
    total_emails, suspicious_total = counts["total"], counts["suspicious"]
    return render_template(
        "categories.html",
        category_groups=category_groups,
        total_emails=total_emails,
        suspicious_total=suspicious_total,
    )


@main_bp.route("/api/categories")
def api_categories():
    category_groups = get_category_groups()
    return jsonify({"success": True, "categories": category_groups})


# ==============================================================================
# AI Gemma 2 Rescan Endpoint
# ==============================================================================

@main_bp.route("/api/ai/rescan", methods=["POST"])
def api_ai_rescan():
    from maildata.scam_detector import rescan_emails_with_ai
    from maildata.job_queue import job_queue

    data = request.get_json(silent=True) or request.form
    mode = data.get("mode", "unprocessed").strip().lower()
    if mode not in ("unprocessed", "suspicious", "all"):
        mode = "unprocessed"
    try:
        limit = int(data.get("limit", 100))
    except (ValueError, TypeError):
        limit = 100
    model = data.get("model", "gemma2:9b").strip()

    job_id = job_queue.enqueue(
        name=f"Gemma 2 AI Rescan ({mode.title()}, max {limit})",
        func=rescan_emails_with_ai,
        kwargs={"mode": mode, "limit": limit, "model": model},
        job_type="ai_rescan"
    )

    return jsonify({
        "success": True,
        "job_id": job_id,
        "message": f"Queued AI rescan with {model} ({mode} emails, limit {limit})."
    })


# ==============================================================================
# AI Multi-Agent Pipeline Endpoints
# ==============================================================================

@main_bp.route("/api/agents/run", methods=["POST"])
def api_agents_run():
    """Queues the AI Multi-Agent Pipeline (Threats, Categorizer, Threads) in the background."""
    from maildata.agents.orchestrator import AgentOrchestrator
    from maildata.job_queue import job_queue

    data = request.get_json(silent=True) or request.form
    agents_param = data.get("agents")
    if isinstance(agents_param, str):
        agents = [a.strip() for a in agents_param.split(",") if a.strip()]
    elif isinstance(agents_param, list):
        agents = agents_param
    else:
        agents = ["threats", "categorizer"]

    try:
        limit = int(data.get("limit", 50))
    except (ValueError, TypeError):
        limit = 50

    model = data.get("model", "gemma2:9b").strip()

    def run_agent_job(progress_callback=None):
        orchestrator = AgentOrchestrator(preferred_model=model)
        return orchestrator.run_pipeline(
            agents=agents,
            limit=limit,
            progress_callback=progress_callback
        )

    job_id = job_queue.enqueue(
        name=f"AI Multi-Agent Pipeline ({', '.join(agents)}, limit {limit})",
        func=run_agent_job,
        job_type="ai_agents"
    )

    return jsonify({
        "success": True,
        "job_id": job_id,
        "message": f"Queued AI Agents Pipeline ({', '.join(agents)}, limit {limit})."
    })


@main_bp.route("/intelligence/threads")
def intelligence_threads():
    """Displays AI-generated conversation thread summaries."""
    from maildata.db import get_recent_thread_summaries
    summaries = get_recent_thread_summaries(limit=100)
    return render_template("thread_summaries.html", summaries=summaries)


@main_bp.route("/intelligence/threats")
def intelligence_threats():
    """Displays comprehensive threat hunting findings."""
    from maildata.db import get_threat_findings
    findings = get_threat_findings(limit=100)
    return render_template("threat_findings.html", findings=findings)


# ==============================================================================
# Mbox Metadata Endpoint
# ==============================================================================

@main_bp.route("/api/mbox/metadata", methods=["GET"])
def api_mbox_metadata():
    """Returns comprehensive metadata, filesystem statistics, and full RFC 2822 headers for an mbox file or email."""
    import hashlib
    from pathlib import Path
    from datetime import datetime
    from maildata.config import BASE_DIR
    from maildata.parser import format_size, locate_mbox_message
    from maildata.db import get_email_by_id

    email_id = request.args.get("id", "").strip()
    source_path = request.args.get("path", "").strip()

    meta = {
        "success": True,
        "id": email_id,
        "source": source_path,
        "account": "Primary Account",
        "format": "Single-Message Mbox (.mbox)",
        "exists_on_disk": False,
        "file_size": "N/A",
        "file_size_bytes": 0,
        "permissions": None,
        "modified_at": None,
        "created_at": None,
        "sha256": None,
        "md5": None,
        "full_path": None,
        
        # Email Core & Envelope Headers
        "subject": None,
        "sender": None,
        "recipient": None,
        "cc": None,
        "bcc": None,
        "reply_to": None,
        "return_path": None,
        "delivered_to": None,
        "date_raw": None,
        "date": None,
        "message_id": None,
        "in_reply_to": None,
        "references": None,
        
        # MIME & Transport
        "content_type": None,
        "mime_version": None,
        "user_agent": None,
        "authentication_results": None,
        "dkim_signature": None,
        "spam_status": None,
        "list_unsubscribe": None,
        "mime_parts_count": 1,
        "is_multipart": False,
        "attachments": [],
        
        # Threat & AI Intelligence
        "category": None,
        "ai_processed": False,
        "is_suspicious": False,
        "scam_type": None,
        "scam_confidence": None,
        "scam_analysis": None,
        "btc_wallets": [],
        "thread_id": None,
        "thread_depth": 0,
        "is_archived": True,
        
        # Raw Headers
        "raw_headers": None,
        "header_pairs": [],
    }

    if email_id:
        em = get_email_by_id(email_id)
        if em:
            meta["id"] = em.get("id")
            source_path = em.get("mbox_source") or source_path
            meta["source"] = source_path
            meta["subject"] = em.get("subject")
            meta["sender"] = em.get("sender")
            meta["recipient"] = em.get("recipient")
            meta["date"] = em.get("date")
            meta["message_id"] = em.get("message_id")
            meta["in_reply_to"] = em.get("in_reply_to")
            meta["thread_id"] = em.get("thread_id")
            meta["thread_depth"] = em.get("thread_depth") or 0
            meta["category"] = em.get("category")
            meta["ai_processed"] = bool(em.get("ai_processed"))
            meta["is_suspicious"] = bool(em.get("is_suspicious"))
            meta["scam_type"] = em.get("scam_type")
            meta["scam_confidence"] = em.get("scam_confidence")
            meta["scam_analysis"] = em.get("scam_analysis")
            meta["btc_wallets"] = em.get("btc_wallets") or []
            meta["is_archived"] = bool(em.get("is_archived", True))

            # Locate raw RFC message for complete headers
            try:
                raw_msg = locate_mbox_message(email_id, source_path)
                if raw_msg:
                    meta["header_pairs"] = [[k, str(v)] for k, v in raw_msg.items()]
                    try:
                        meta["raw_headers"] = str(raw_msg).split("\n\n", 1)[0]
                    except Exception:
                        meta["raw_headers"] = "\n".join(f"{k}: {v}" for k, v in raw_msg.items())

                    meta["cc"] = raw_msg.get("Cc") or raw_msg.get("CC")
                    meta["bcc"] = raw_msg.get("Bcc") or raw_msg.get("BCC")
                    meta["reply_to"] = raw_msg.get("Reply-To")
                    meta["return_path"] = raw_msg.get("Return-Path")
                    meta["delivered_to"] = raw_msg.get("Delivered-To")
                    meta["date_raw"] = raw_msg.get("Date")
                    meta["references"] = raw_msg.get("References")
                    meta["content_type"] = raw_msg.get_content_type()
                    meta["mime_version"] = raw_msg.get("MIME-Version")
                    meta["user_agent"] = (
                        raw_msg.get("User-Agent")
                        or raw_msg.get("X-Mailer")
                        or raw_msg.get("X-Mailer-Version")
                        or raw_msg.get("X-Originating-Email-Client")
                    )
                    meta["authentication_results"] = (
                        raw_msg.get("Authentication-Results")
                        or raw_msg.get("X-Authentication-Results")
                    )
                    meta["dkim_signature"] = raw_msg.get("DKIM-Signature")
                    meta["spam_status"] = (
                        raw_msg.get("X-Spam-Status")
                        or raw_msg.get("X-Spam-Score")
                        or raw_msg.get("X-Proofpoint-Spam-Details")
                    )
                    meta["list_unsubscribe"] = raw_msg.get("List-Unsubscribe")

                    # Multipart & Attachments inspection
                    meta["is_multipart"] = raw_msg.is_multipart()
                    parts_count = 0
                    attachments = []
                    for part in raw_msg.walk():
                        parts_count += 1
                        fn = part.get_filename()
                        if fn:
                            try:
                                payload = part.get_payload(decode=True) or b""
                                sz = len(payload)
                            except Exception:
                                sz = 0
                            attachments.append({
                                "filename": fn,
                                "content_type": part.get_content_type(),
                                "size": format_size(sz),
                                "size_bytes": sz,
                            })
                    meta["mime_parts_count"] = parts_count
                    meta["attachments"] = attachments
            except Exception as e:
                meta["raw_headers_error"] = str(e)

    if source_path:
        meta["source"] = source_path
        # Derive account name
        if "MailBoxData/" in source_path:
            parts = source_path.split("/")
            idx = parts.index("MailBoxData") if "MailBoxData" in parts else -1
            if idx != -1 and len(parts) > idx + 1:
                acc_folder = parts[idx + 1]
                if "_AT_" in acc_folder:
                    u, d = acc_folder.split("_AT_", 1)
                    meta["account"] = f"{u}@{d.replace('_', '.')}"
                else:
                    meta["account"] = acc_folder
        elif "salamcast" in source_path.lower():
            meta["account"] = "salamcast@gmail.com"
        elif "newaeon" in source_path.lower():
            meta["account"] = "newaeon@mac.com"
        elif "binholz" in source_path.lower():
            meta["account"] = "binholz@hotmail.com"

        # Check physical file
        p = Path(source_path)
        if not p.is_absolute():
            p = BASE_DIR / source_path

        meta["full_path"] = str(p.resolve())
        if p.exists():
            meta["exists_on_disk"] = True
            st = p.stat()
            meta["file_size_bytes"] = st.st_size
            meta["file_size"] = format_size(st.st_size)
            meta["permissions"] = oct(st.st_mode)[-3:]
            meta["modified_at"] = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            meta["created_at"] = datetime.fromtimestamp(st.st_ctime).strftime("%Y-%m-%d %H:%M:%S")

            if p.is_file():
                meta["format"] = "Single-Message Mbox (RFC 4155 / RFC 822)"
                # Compute SHA256 & MD5 if file is under 50 MB
                if st.st_size < 50_000_000:
                    try:
                        content = p.read_bytes()
                        meta["sha256"] = hashlib.sha256(content).hexdigest()
                        meta["md5"] = hashlib.md5(content).hexdigest()
                    except Exception:
                        pass
            elif p.is_dir():
                try:
                    total_sz = sum(f.stat().st_size for f in p.glob("**/*") if f.is_file())
                    file_cnt = sum(1 for f in p.glob("**/*") if f.is_file())
                except Exception:
                    total_sz = 0
                    file_cnt = 0
                meta["file_size_bytes"] = total_sz
                meta["file_size"] = format_size(total_sz)
                meta["format"] = f"Single-Mbox Directory ({file_cnt:,} message files)"

    return jsonify(meta)

