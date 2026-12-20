import email
import re
from datetime import datetime, timedelta
from email.header import decode_header

from flask import Blueprint, render_template, request, jsonify, abort

from maildata import mail_store
from maildata.config import get_configured_accounts
from maildata.db import get_db, update_server_message_count
from maildata.imap_client import IMAPSyncClient
from maildata.parser import parse_date_iso
from maildata.job_queue import job_queue

server_browser_bp = Blueprint("server_browser", __name__)


def _decode_header_str(val: str | None) -> str:
    """Decodes MIME encoded header strings safely."""
    if not val:
        return ""
    try:
        decoded_parts = decode_header(val)
        result = []
        for part, enc in decoded_parts:
            if isinstance(part, bytes):
                result.append(part.decode(enc or "utf-8", errors="replace"))
            else:
                result.append(str(part))
        return " ".join(result).strip()
    except Exception:
        return str(val)


@server_browser_bp.route("/server-browser")
def browser_page():
    """Renders the Server Email Browser for configured external email accounts."""
    order = request.args.get("order", "desc").strip().lower()
    if order not in ("asc", "desc"):
        order = "desc"

    per_page_raw = request.args.get("per_page", "25").strip().lower()
    if per_page_raw == "all":
        per_page = "all"
    else:
        try:
            val = int(per_page_raw)
            if val in (25, 50, 100):
                per_page = val
            elif val > 0:
                per_page = val
            else:
                per_page = 25
        except (ValueError, TypeError):
            per_page = 25

    accounts = get_configured_accounts()
    if not accounts:
        return render_template(
            "server_browser.html",
            accounts=[],
            current_account=None,
            folders=[],
            current_folder="INBOX",
            emails=[],
            total_messages=0,
            page=1,
            per_page=per_page,
            total_pages=1,
            order=order,
            error="No external email accounts configured. Please add an account in Accounts settings.",
        )

    account_id = request.args.get("account_id", "").strip()
    target_acc = next((a for a in accounts if a.get("id") == account_id), accounts[0])
    current_account_id = target_acc.get("id")

    folder = request.args.get("folder", "").strip()
    try:
        page = max(1, int(request.args.get("page", 1)))
    except (ValueError, TypeError):
        page = 1
    domain_filter = request.args.get("domain", "").strip()
    search_query = request.args.get("search", "").strip()
    age_months = request.args.get("months", "").strip()

    client = IMAPSyncClient(target_acc)
    ok, conn_msg = client.connect()
    if not ok:
        return render_template(
            "server_browser.html",
            accounts=accounts,
            current_account=target_acc,
            folders=[],
            current_folder=folder or "INBOX",
            emails=[],
            total_messages=0,
            page=1,
            per_page=per_page,
            total_pages=1,
            order=order,
            error=f"Could not connect to mail server: {conn_msg}",
        )

    folders = []
    emails_list = []
    total_matching = 0
    total_pages = 1

    try:
        # Get live folder stats
        folders = client.get_folder_stats()
        
        # Update server message count cache
        total_srv_count = sum(f.get("messages", 0) for f in folders)
        update_server_message_count(current_account_id, total_srv_count)

        if not folder:
            # Pick INBOX or first folder with messages
            inbox_f = next((f["folder"] for f in folders if f["folder"].lower() == "inbox"), None)
            folder = inbox_f or (folders[0]["folder"] if folders else "INBOX")

        # Select folder in readonly mode
        sel_status, sel_cnt = client.client.select(f'"{folder}"', readonly=True)
        if sel_status != "OK":
            sel_status, sel_cnt = client.client.select(folder, readonly=True)

        # Build search terms
        search_terms = []
        if domain_filter:
            search_terms.append(f'FROM "{domain_filter}"')
        if search_query:
            search_terms.append(f'SUBJECT "{search_query}"')
        if age_months and age_months.isdigit():
            m_val = int(age_months)
            cutoff = datetime.now() - timedelta(days=m_val * 30)
            cutoff_str = cutoff.strftime("%d-%b-%Y")
            search_terms.append(f'BEFORE {cutoff_str}')

        if search_terms:
            search_stat, search_res = client.client.search(None, *search_terms)
        else:
            search_stat, search_res = client.client.search(None, "ALL")

        all_mids = search_res[0].split() if search_stat == "OK" and search_res and search_res[0] else []
        total_matching = len(all_mids)

        if total_matching > 0:
            # If order == 'asc', oldest messages appear first (natural ascending sequence)
            # If order == 'desc', newest messages appear first
            ordered_mids = list(all_mids) if order == "asc" else list(reversed(all_mids))

            if per_page == "all":
                total_pages = 1
                page = 1
                target_mids = ordered_mids
            else:
                total_pages = max(1, (total_matching + per_page - 1) // per_page)
                offset = (page - 1) * per_page
                target_mids = ordered_mids[offset : offset + per_page]

            if target_mids:
                # Batch fetch message headers in chunks to avoid IMAP command line buffer limits
                parsed_items = {}
                chunk_size = 250
                for c_idx in range(0, len(target_mids), chunk_size):
                    chunk_mids = target_mids[c_idx : c_idx + chunk_size]
                    seq_set = b",".join(chunk_mids)
                    fetch_stat, fetch_data = client.client.fetch(
                        seq_set, "(UID BODY.PEEK[HEADER.FIELDS (DATE FROM TO SUBJECT MESSAGE-ID)])"
                    )
                    if fetch_stat == "OK" and fetch_data:
                        for part in fetch_data:
                            if isinstance(part, tuple) and len(part) == 2:
                                header_bytes = part[1]
                                meta_str = part[0].decode(errors="ignore") if isinstance(part[0], bytes) else str(part[0])
                                
                                # Extract UID
                                uid_match = re.search(r"UID\s+(\d+)", meta_str)
                                uid_val = uid_match.group(1) if uid_match else None
                                
                                # Extract MID sequence number
                                mid_match = re.match(r"^(\d+)", meta_str.strip())
                                mid_num = mid_match.group(1).encode() if mid_match else None

                                msg = email.message_from_bytes(header_bytes)
                                raw_date = msg.get("Date", "")
                                date_iso = parse_date_iso(raw_date) or raw_date
                                sender = _decode_header_str(msg.get("From", "Unknown"))
                                subject = _decode_header_str(msg.get("Subject", "(No Subject)"))
                                message_id = mail_store.clean_id(msg.get("Message-ID"))

                                parsed_items[mid_num] = {
                                    "mid": mid_num.decode() if mid_num else "",
                                    "uid": uid_val or (mid_num.decode() if mid_num else ""),
                                    "date": date_iso[:10] if date_iso else "",
                                    "raw_date": raw_date,
                                    "sender": sender,
                                    "subject": subject,
                                    "message_id": message_id,
                                    "is_archived_locally": False,
                                }

                # Maintain the reverse order of target_mids
                for m in target_mids:
                    if m in parsed_items:
                        emails_list.append(parsed_items[m])

                # Cross-reference with DuckDB to check which emails are already archived
                msg_ids = [e["message_id"] for e in emails_list if e.get("message_id")]
                if msg_ids:
                    con = get_db(read_only=True)
                    try:
                        archived_set = set()
                        for i in range(0, len(msg_ids), 500):
                            chunk_ids = msg_ids[i : i + 500]
                            placeholders = ",".join(["?"] * len(chunk_ids))
                            rows = con.execute(f"SELECT message_id FROM emails WHERE message_id IN ({placeholders});", chunk_ids).fetchall()
                            archived_set.update(r[0] for r in rows if r[0])
                        for e in emails_list:
                            if e.get("message_id") in archived_set:
                                e["is_archived_locally"] = True
                    except Exception:
                        pass
                    finally:
                        con.close()

    except Exception as ex:
        return render_template(
            "server_browser.html",
            accounts=accounts,
            current_account=target_acc,
            folders=folders,
            current_folder=folder,
            emails=[],
            total_messages=0,
            page=1,
            per_page=per_page,
            total_pages=1,
            domain_filter=domain_filter,
            search_query=search_query,
            age_months=age_months,
            order=order,
            error=f"Error reading server folder '{folder}': {str(ex)}",
        )
    finally:
        client.disconnect()

    return render_template(
        "server_browser.html",
        accounts=accounts,
        current_account=target_acc,
        folders=folders,
        current_folder=folder,
        emails=emails_list,
        total_messages=total_matching,
        page=page,
        per_page=per_page,
        total_pages=total_pages,
        domain_filter=domain_filter,
        search_query=search_query,
        age_months=age_months,
        order=order,
    )


def execute_server_archive(
    account_id: str,
    folder: str,
    uids: list,
    delete_from_server: bool = True,
    categories: list | None = None,
    progress_callback=None,
) -> dict:
    """Saves the selected messages. With delete_from_server they are then moved to the server's Trash (see mail_store)."""
    acc = next((a for a in get_configured_accounts() if a.get("id") == account_id), None)
    if not acc:
        raise ValueError(f"Account '{account_id}' not found.")
    if progress_callback:
        progress_callback(0, len(uids), f"Connecting to {acc.get('name', 'mail server')}...")

    client = IMAPSyncClient(acc)
    ok, msg = client.connect()
    if not ok:
        raise RuntimeError(f"Connection failed: {msg}")
    totals = mail_store.new_totals()
    try:
        mail_store.archive_uids(client, acc, folder, uids, delete_from_server, categories, progress=progress_callback, totals=totals)
        try:
            update_server_message_count(account_id, sum(f.get("messages", 0) for f in client.get_folder_stats()))
        except Exception:
            pass
    finally:
        client.disconnect()
        shared = mail_store.finish(totals)

    message = mail_store.summary_text(totals, delete_from_server) + shared
    if progress_callback:
        progress_callback(len(uids), len(uids), message)
    return {
        "success": True,
        "archived_count": totals["saved"],
        "already_stored": totals["already_stored"],
        "deleted_count": totals["moved_to_trash"],
        "starred_left": totals["starred_left"],
        "failed": totals["failed"],
        "message": message,
    }


@server_browser_bp.route("/api/server/archive", methods=["POST"])
def archive_server_messages():
    """Enqueues a background job that saves the selected messages, and moves them to the server's Trash if asked."""
    data = request.get_json(force=True) or {}
    account_id = data.get("account_id")
    folder = data.get("folder", "INBOX")
    uids = data.get("uids", [])
    delete_from_server = bool(data.get("delete_from_server", True))

    if not account_id or not uids:
        return jsonify({"success": False, "message": "Missing account_id or uids"}), 400

    accounts = get_configured_accounts()
    acc = next((a for a in accounts if a.get("id") == account_id), None)
    if not acc:
        return jsonify({"success": False, "message": "Account not found"}), 404

    total_uids = len(uids)
    try:
        categories = mail_store.clean_categories(data.get("categories"))
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400
    action_label = "Save & Move to Trash" if delete_from_server else "Save"
    job_name = f"{action_label}: {total_uids} email{'s' if total_uids != 1 else ''} from {folder}"

    def run_task(progress_callback=None):
        return execute_server_archive(
            account_id=account_id,
            folder=folder,
            uids=uids,
            delete_from_server=delete_from_server,
            categories=categories,
            progress_callback=progress_callback,
        )

    job_id = job_queue.enqueue(
        name=job_name,
        func=run_task,
        job_type="server_archive",
    )

    return jsonify({
        "success": True,
        "job_id": job_id,
        "total": total_uids,
        "message": f"{action_label} job enqueued for {total_uids} email(s).",
    })


@server_browser_bp.route("/api/agents/archive", methods=["POST"])
def trigger_agent_archival():
    """Triggers the Archival Agent to execute background bulk, age, or domain-based archival."""
    from maildata.job_queue import job_queue
    from maildata.agents.archival_agent import ArchivalAgent

    data = request.get_json(force=True) or {}
    account_id = data.get("account_id")
    months = data.get("months")
    domains = data.get("domains")
    delete_from_server = bool(data.get("delete_from_server", True))
    dry_run = bool(data.get("dry_run", False))
    try:
        categories = mail_store.clean_categories(data.get("categories"))
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400

    agent = ArchivalAgent()

    def job_task(progress_callback=None):
        return agent.run(
            account_id=account_id,
            months=months,
            domains=domains,
            delete_from_server=delete_from_server,
            dry_run=dry_run,
            categories=categories,
            progress_callback=progress_callback,
        )

    action_label = "Dry Run" if dry_run else "Live Archival"
    criteria_note = f"Older than {months}m" if months else "Bulk"
    if domains:
        criteria_note += f" ({', '.join(domains[:2])})"

    job_id = job_queue.enqueue(
        name=f"Archival Agent: {action_label} - {criteria_note}",
        func=job_task,
        job_type="archive",
    )
    return jsonify({"success": True, "job_id": job_id})

