import email
import email.utils
from email.header import decode_header
import hashlib
import imaplib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from flask import Blueprint, render_template, request, jsonify, abort

from maildata.config import BASE_DIR, get_configured_accounts
from maildata.db import get_db, update_server_message_count, upsert
from maildata.warehouse_import import share_new_mail
from maildata.imap_client import IMAPSyncClient
from maildata.migrator import resolve_account_folder, resolve_date_path, write_single_email_mbox
from maildata.parser import clean_body_from_message, decode_mime_header, parse_date_iso
from maildata.threading_engine import clean_email_body
from maildata.job_queue import job_queue

server_browser_bp = Blueprint("server_browser", __name__)
MAILBOX_DATA_DIR = BASE_DIR / "MailBoxData"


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
                                message_id = msg.get("Message-ID", "").strip("<>").strip()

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
    progress_callback=None,
) -> dict:
    """
    Executes archival and purging of selected messages by UID from the mail server.
    Emits real-time progress callbacks for the JobQueue progress bar.
    """
    accounts = get_configured_accounts()
    acc = next((a for a in accounts if a.get("id") == account_id), None)
    if not acc:
        raise ValueError(f"Account '{account_id}' not found.")

    total = len(uids)
    if progress_callback:
        progress_callback(0, total, f"Connecting to {acc.get('name', 'mail server')}...")

    client = IMAPSyncClient(acc)
    ok, msg = client.connect()
    if not ok:
        raise RuntimeError(f"Connection failed: {msg}")

    archived_count = 0
    deleted_count = 0
    archived_uids = []
    con = get_db(read_only=False)
    stored_files = []

    try:
        # Select folder in readwrite mode so messages can be expunged immediately
        sel_stat, _ = client.client.select(f'"{folder}"', readonly=not delete_from_server)
        if sel_stat != "OK":
            client.client.select(folder, readonly=not delete_from_server)

        if progress_callback:
            progress_callback(0, total, f"Opened folder '{folder}'. Starting archival...")

        for idx, uid_str in enumerate(uids, 1):
            try:
                # Fetch full RFC822 message
                status, fetch_res = client.client.uid("fetch", uid_str, "(RFC822)")
                if status != "OK" or not fetch_res:
                    continue

                raw_bytes = None
                for part in fetch_res:
                    if isinstance(part, tuple) and len(part) == 2:
                        raw_bytes = part[1]
                        break

                if not raw_bytes:
                    continue

                msg_obj = email.message_from_bytes(raw_bytes)
                sender = _decode_header_str(msg_obj.get("From", "Unknown"))
                recipient = _decode_header_str(msg_obj.get("To", acc.get("username", "")))
                raw_date = msg_obj.get("Date", "")
                date_iso = parse_date_iso(raw_date) or raw_date
                subject = _decode_header_str(msg_obj.get("Subject", "(No Subject)"))
                message_id = msg_obj.get("Message-ID", "").strip("<>").strip()
                in_reply_to = msg_obj.get("In-Reply-To", "").strip("<>").strip()

                body_text = clean_body_from_message(msg_obj)
                cleaned_body_res = clean_email_body(body_text)
                cleaned_body = cleaned_body_res[0] if isinstance(cleaned_body_res, tuple) else (cleaned_body_res or "")

                # 1. Organize into single-mbox tree: MailBoxData/[account]/YYYY/MM/DD/
                acc_folder = resolve_account_folder(recipient, sender, acc.get("username", ""), msg_obj)
                year, month, day, time_str = resolve_date_path(date_iso)
                day_dir = MAILBOX_DATA_DIR / acc_folder / year / month / day
                day_dir.mkdir(parents=True, exist_ok=True)

                msg_hash = hashlib.sha256(raw_bytes).hexdigest()[:12]
                clean_time = re.sub(r"[^0-9]", "", time_str)[:6] or "000000"
                dest_path = day_dir / f"msg_{clean_time}_{msg_hash}.mbox"

                write_single_email_mbox(dest_path, raw_bytes, sender, raw_date)
                mbox_source_rel = str(dest_path.relative_to(BASE_DIR))

                # 2. Upsert into DuckDB
                email_id = f"imap_{uid_str}_{msg_hash}"
                thread_id = hashlib.sha256((message_id or email_id).encode()).hexdigest()[:16]

                upsert(con, "emails", [{
                    "id": email_id,
                    "mbox_source": mbox_source_rel,
                    "date": date_iso,
                    "sender": sender,
                    "recipient": recipient,
                    "subject": subject,
                    "body": body_text[:10000],
                    "btc_wallets": [],
                    "category": "work",
                    "ai_processed": False,
                    "is_suspicious": False,
                    "scam_type": None,
                    "scam_confidence": 0.0,
                    "scam_analysis": None,
                    "is_archived": True,
                    "message_id": message_id,
                    "in_reply_to": in_reply_to,
                    "thread_id": thread_id,
                    "clean_body": cleaned_body[:10000],
                    "thread_depth": 0,
                }])
                stored_files.append(mbox_source_rel)

                archived_count += 1
                archived_uids.append(uid_str)

                # 3. Purge from server right away after successful archive
                if delete_from_server:
                    client.client.uid("store", uid_str, "+FLAGS", "(\\Deleted)")
                    try:
                        client.client.uid("expunge", uid_str)
                    except Exception:
                        client.client.expunge()
                    deleted_count += 1

                if progress_callback:
                    subj_preview = (subject[:32] + "...") if len(subject) > 32 else subject
                    step_msg = f"Archived {idx}/{total}: {subj_preview}"
                    if delete_from_server:
                        step_msg += " (purged from server)"
                    progress_callback(idx, total, step_msg)

            except Exception as single_err:
                print(f"Error archiving UID {uid_str}: {single_err}")

        # Final expunge to guarantee commit
        if delete_from_server and deleted_count > 0:
            try:
                client.client.expunge()
            except Exception:
                pass

        # Update server counts
        try:
            folders = client.get_folder_stats()
            tot = sum(f.get("messages", 0) for f in folders)
            update_server_message_count(account_id, tot)
        except Exception:
            pass

    finally:
        con.close()
        client.disconnect()
        shared = share_new_mail(stored_files)

    summary_msg = f"Successfully archived {archived_count} email(s) into single-mbox store" + (
        f" and purged {deleted_count} from mail server." if delete_from_server else "."
    ) + shared
    if progress_callback:
        progress_callback(total, total, summary_msg)

    return {
        "success": True,
        "archived_count": archived_count,
        "deleted_count": deleted_count,
        "archived_uids": archived_uids,
        "message": summary_msg,
    }


@server_browser_bp.route("/api/server/archive", methods=["POST"])
def archive_server_messages():
    """Enqueues a background job to archive and purge selected messages by UID from the server into single-mbox and DuckDB."""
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
    action_label = "Archive & Purge" if delete_from_server else "Archive"
    job_name = f"{action_label}: {total_uids} email{'s' if total_uids != 1 else ''} from {folder}"

    def run_task(progress_callback=None):
        return execute_server_archive(
            account_id=account_id,
            folder=folder,
            uids=uids,
            delete_from_server=delete_from_server,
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

    agent = ArchivalAgent()

    def job_task(progress_callback=None):
        return agent.run(
            account_id=account_id,
            months=months,
            domains=domains,
            delete_from_server=delete_from_server,
            dry_run=dry_run,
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

