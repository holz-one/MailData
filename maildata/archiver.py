import email
import email.utils
import gc
import hashlib
import imaplib
import os
import re
import ssl
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from maildata.categories import fetch_flags, record_state, state_row
from maildata.config import BASE_DIR
from maildata.db import get_db, get_whitelist, is_sender_whitelisted, upsert
from maildata.warehouse_import import read_warehouse_mailbox, share_new_mail
from maildata.embeddings import generate_ollama_embeddings
from maildata.migrator import (
    resolve_account_folder,
    resolve_date_path,
    write_single_email_mbox,
)
from maildata.parser import (
    clean_body_from_message,
    decode_mime_header,
    extract_crypto_wallets,
    extract_email_addresses,
    parse_date_iso,
)
from maildata.scam_detector import analyze_with_ollama, heuristic_scam_score
from maildata.threading_engine import clean_email_body

MAILBOX_DATA_DIR = BASE_DIR / "MailBoxData"


def prioritize_imap_folders(available_folders: list[str], explicitly_selected: list[str] | None = None) -> list[tuple[str, str]]:
    """
    Categorizes and orders mail folders strictly by user priority:
    1. Junk / Spam ('junk') - Priority 1
    2. Deleted / Trash ('deleted') - Priority 2
    3. Archive ('archive') - Priority 3
    4. Inbox ('inbox') - Priority 4 (oldest messages first)
    5. Sent ('sent') - Priority 5

    Other custom folders are only included when explicitly selected from the list.
    """
    junk_f = []
    deleted_f = []
    archive_f = []
    inbox_f = []
    sent_f = []
    other_f = []

    selected_set = set(s.lower().strip() for s in explicitly_selected) if explicitly_selected else None

    for f in available_folders:
        fl = f.lower().strip()

        # If user passed specific folders, filter to only those
        if selected_set is not None:
            if fl not in selected_set and not any(sel in fl for sel in selected_set):
                continue

        # Ignore non-email artifacts like drafts or notes unless explicitly requested
        if selected_set is None and any(skip in fl for skip in ["notes", "drafts", "apple mail to do"]):
            continue

        if any(j in fl for j in ["junk", "spam", "bulk"]):
            junk_f.append((f, "junk"))
        elif any(d in fl for d in ["deleted", "trash", "bin"]):
            deleted_f.append((f, "deleted"))
        elif any(a in fl for a in ["archive", "archives"]):
            archive_f.append((f, "archive"))
        elif "inbox" in fl:
            inbox_f.append((f, "inbox"))
        elif any(s in fl for s in ["sent messages", "sent items", "sent"]):
            sent_f.append((f, "sent"))
        else:
            # Other folders only when explicitly selected from the list
            if selected_set is not None:
                other_f.append((f, "other"))

    # Strict priority: Junk -> Deleted -> Archive -> Inbox -> Sent -> Other
    return junk_f + deleted_f + archive_f + inbox_f + sent_f + other_f


def run_smart_archival(
    account: dict,
    folders: list[str] | None = None,
    delete_from_server: bool = True,
    dry_run: bool = False,
    max_emails_per_folder: int = 50,
    model: str = "gemma2:9b",
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
    **kwargs,
) -> dict:
    """
    Executes smart archival on configured email account:
    1. Prioritizes: Spam/Junk -> Sent -> Oldest Inbox.
    2. Saves messages in single-mbox format: MailBoxData/[account]/[year]/[month]/[day]/msg_[time]_[hash].mbox
    3. Runs AI scan (Gemma 2 9B), regex heuristics, cryptocurrency extraction, and vector embeddings.
    4. Records to DuckDB as is_archived = TRUE.
    5. Deletes message from server mailbox (expunge) if delete_from_server is True.
    """
    if progress_callback:
        progress_callback(0, 0, "Connecting to IMAP mail server...")

    host = account.get("host")
    port = int(account.get("port", 993))
    username = account.get("username", "")
    password = account.get("password", "")
    acc_id = account.get("id", "default_acc")

    oauth_data = account.get("oauth2")
    has_oauth = bool(
        account.get("auth_type") == "oauth2"
        or (oauth_data and isinstance(oauth_data, dict) and (oauth_data.get("access_token") or oauth_data.get("refresh_token")))
        or account.get("provider") in ("hotmail", "outlook")
    )

    if not host or not username or (not password and not has_oauth):
        return {"success": False, "message": "Missing credentials for account"}

    # 1. Connect to IMAP server
    try:
        context = ssl.create_default_context()
        mail = imaplib.IMAP4_SSL(host, port, ssl_context=context)

        if has_oauth:
            from maildata.oauth import get_valid_access_token, build_xoauth2_string
            token = get_valid_access_token(account)
            auth_string = build_xoauth2_string(username, token)
            sent = False

            def xoauth2_callback(response):
                nonlocal sent
                if not sent:
                    sent = True
                    return auth_string
                return None

            mail.authenticate("XOAUTH2", xoauth2_callback)
        else:
            mail.login(username, password)
    except Exception as e:
        err_msg = str(e)
        if "basic authentication is disabled" in err_msg.lower():
            err_msg = f"{err_msg} (Microsoft requires Modern Auth. Please authenticate via 'Authorize with Microsoft (OAuth 2.0)' or run 'maildata oauth')."
        return {"success": False, "message": f"Connection/Auth error: {err_msg}"}

    # 2. Discover and prioritize folders
    available_folders = []
    try:
        status, folder_data = mail.list()
        if status == "OK":
            for f in folder_data:
                f_str = f.decode(errors="ignore") if isinstance(f, bytes) else str(f)
                parts = f_str.split(' "/" ')
                folder_name = parts[1].strip('"').strip() if len(parts) == 2 else f_str.strip('"')
                available_folders.append(folder_name)
    except Exception:
        available_folders = account.get("folders", ["Junk", "Sent Messages", "INBOX"])

    prioritized_folders = prioritize_imap_folders(available_folders, explicitly_selected=folders)

    # 3. Cache whitelist and existing database fingerprints
    whitelist = get_whitelist()
    existing_fingerprints = set()
    try:
        con_read = get_db(read_only=True)
        rows = con_read.execute("SELECT sender || '|' || subject || '|' || date FROM emails WHERE sender IS NOT NULL AND subject IS NOT NULL;").fetchall()
        existing_fingerprints = set(r[0] for r in rows)
        con_read.close()
        del con_read
        gc.collect()
    except Exception as e:
        print(f"Notice: Could not load fingerprints: {e}")

    total_scanned = 0
    total_archived = 0
    total_deleted = 0
    created_mbox_files = []
    category_counts = {}
    folder_breakdown = {"junk": 0, "deleted": 0, "archive": 0, "inbox": 0, "sent": 0, "other": 0}

    # Calculate overall total estimated to archive for accurate progress bar
    estimated_total = len(prioritized_folders) * max_emails_per_folder

    try:
        for folder_name, role in prioritized_folders:
            if progress_callback:
                progress_callback(
                    total_archived,
                    estimated_total,
                    f"Checking folder '{folder_name}' (Priority: {role.upper()})..."
                )

            status, count_data = mail.select(f'"{folder_name}"', readonly=dry_run)
            if status != "OK":
                status, count_data = mail.select(folder_name, readonly=dry_run)
                if status != "OK":
                    continue

            status, msg_ids = mail.search(None, "ALL")
            if status != "OK" or not msg_ids[0]:
                continue

            all_ids = msg_ids[0].split()
            if not all_ids:
                continue

            # PRIORITY SELECTION:
            # For INBOX: Process OLDEST emails first (all_ids are already ascending sequence numbers, 1 is oldest)
            # For Spam / Sent: Process oldest first up to limit
            ids_to_process = all_ids[:max_emails_per_folder]
            ids_to_delete = []

            for mid in ids_to_process:
                total_scanned += 1
                try:
                    # Fetch full RFC822 message body
                    status, full_data = mail.fetch(mid, "(FLAGS RFC822)")
                    if status != "OK" or not full_data:
                        continue

                    raw_bytes = None
                    for part in full_data:
                        if isinstance(part, tuple):
                            raw_bytes = part[1]
                            break

                    if not raw_bytes:
                        continue

                    full_msg = email.message_from_bytes(raw_bytes)

                    # Extract metadata
                    raw_subject = full_msg.get("Subject", "")
                    subject = decode_mime_header(raw_subject) or "(No Subject)"
                    senders = extract_email_addresses(full_msg.get("From"))
                    recipients = extract_email_addresses(full_msg.get("To"))
                    sender = senders[0] if senders else "unknown@local.invalid"
                    recipient = recipients[0] if recipients else "unknown@local.invalid"

                    raw_date = full_msg.get("Date", "")
                    date_iso = parse_date_iso(raw_date) or raw_date

                    msg_id_header = full_msg.get("Message-ID") or full_msg.get("Message-Id")
                    clean_msg_id = str(msg_id_header).strip().strip("<>") if msg_id_header else f"gen_{hashlib.sha256(raw_bytes).hexdigest()[:24]}"
                    in_reply_to = str(full_msg.get("In-Reply-To", "")).strip().strip("<>") or None

                    raw_body = clean_body_from_message(full_msg)
                    clean_body, _ = clean_email_body(raw_body)
                    btc_wallets = extract_crypto_wallets(f"{subject}\n{raw_body}")

                    # Determine single-mbox path in MailBoxData
                    account_folder = resolve_account_folder(
                        recipient=recipient,
                        sender=sender,
                        mbox_source=username,
                        msg=full_msg
                    )
                    year, month, day, time_str = resolve_date_path(date_iso)
                    raw_hash = hashlib.sha256(raw_bytes).hexdigest()[:10]
                    file_name = f"msg_{time_str}_{raw_hash}.mbox"

                    dest_dir = MAILBOX_DATA_DIR / account_folder / year / month / day
                    dest_path = dest_dir / file_name
                    rel_mbox_path = f"MailBoxData/{account_folder}/{year}/{month}/{day}/{file_name}"

                    # AI Scan & Classification
                    whitelisted, rule = is_sender_whitelisted(sender, whitelist)
                    if whitelisted:
                        cat = rule.get("category", "work")
                        is_susp = False
                        scam_type = None
                        scam_conf = 0.0
                        scam_analysis = f"Whitelisted: {rule.get('pattern', '')} ({rule.get('notes', '')})"
                    else:
                        heur = heuristic_scam_score(subject, clean_body, sender)
                        ai_res = analyze_with_ollama(subject, clean_body, sender, model=model)

                        if role in ("junk", "spam"):
                            cat = "scam_fraud" if ai_res.get("is_suspicious") else "junk"
                            is_susp = ai_res.get("is_suspicious", True)
                            scam_type = ai_res.get("scam_type") or heur.get("scam_type")
                            scam_conf = ai_res.get("confidence", 0.9)
                            scam_analysis = ai_res.get("summary_reason") or heur.get("reason", "Archived from Spam/Junk mailbox.")
                        elif role in ("deleted", "trash"):
                            cat = "deleted"
                            is_susp = ai_res.get("is_suspicious", False)
                            scam_type = ai_res.get("scam_type")
                            scam_conf = ai_res.get("confidence", 0.0)
                            scam_analysis = ai_res.get("summary_reason") or "Archived from Deleted/Trash folder."
                        elif role == "sent":
                            cat = ai_res.get("category") or "personal"
                            is_susp = False
                            scam_type = None
                            scam_conf = 0.0
                            scam_analysis = "Outbound correspondence from Sent mailbox."
                        elif role == "archive":
                            cat = ai_res.get("category", "archive")
                            is_susp = ai_res.get("is_suspicious", False)
                            scam_type = ai_res.get("scam_type")
                            scam_conf = ai_res.get("confidence", 0.0)
                            scam_analysis = ai_res.get("summary_reason") or "Archived from server Archive folder."
                        else:  # inbox or other custom folder
                            cat = ai_res.get("category", "inbox")
                            is_susp = ai_res.get("is_suspicious", False)
                            scam_type = ai_res.get("scam_type")
                            scam_conf = ai_res.get("confidence", 0.0)
                            scam_analysis = ai_res.get("summary_reason", "")

                    # Vector embedding generation
                    embedding = None
                    try:
                        embs = generate_ollama_embeddings([f"{subject} {clean_body[:1000]}"])
                        if embs and len(embs) > 0 and len(embs[0]) == 768:
                            embedding = embs[0]
                    except Exception:
                        pass

                    # Write single-email mbox file
                    if not dry_run:
                        write_single_email_mbox(dest_path, raw_bytes, sender, raw_date)
                        created_mbox_files.append(rel_mbox_path)

                        # Write to DuckDB with is_archived = TRUE
                        record_id = hashlib.sha256(f"{rel_mbox_path}:{clean_msg_id}".encode()).hexdigest()[:32]
                        con = get_db(read_only=False)
                        try:
                            # 1. Clean up old active imap entry if present
                            con.execute("""
                                DELETE FROM emails 
                                WHERE (message_id = ? OR (sender = ? AND subject = ? AND date = ?))
                                  AND mbox_source LIKE 'imap_%';
                            """, [clean_msg_id, sender, subject, date_iso])

                            # 2. Insert new archived single-mbox record
                            upsert(con, "emails", [{
                                "id": record_id,
                                "mbox_source": rel_mbox_path,
                                "date": date_iso,
                                "sender": sender,
                                "recipient": recipient,
                                "subject": subject,
                                "body": raw_body,
                                "clean_body": clean_body,
                                "btc_wallets": btc_wallets,
                                "category": cat,
                                "ai_processed": True,
                                "is_archived": True,
                                "is_suspicious": is_susp,
                                "scam_type": scam_type,
                                "scam_confidence": scam_conf,
                                "scam_analysis": scam_analysis,
                                "message_id": clean_msg_id,
                                "in_reply_to": in_reply_to,
                                "thread_id": clean_msg_id,
                                "thread_depth": 0,
                            }])

                            # 3. Which folder it came from, and its flags (\\Flagged = starred)
                            record_state(con, [state_row(record_id, acc_id, folder_name, fetch_flags(full_data))])

                            # 4. Insert embedding if generated
                            if embedding:
                                upsert(con, "email_embeddings", [
                                    {"email_id": record_id, "embedding": embedding, "model": "embeddinggemma-2"}
                                ])
                        finally:
                            con.close()
                            del con
                            gc.collect()

                    total_archived += 1
                    category_counts[cat] = category_counts.get(cat, 0) + 1
                    folder_breakdown[role] = folder_breakdown.get(role, 0) + 1

                    if delete_from_server and not dry_run:
                        ids_to_delete.append(mid)

                    if progress_callback:
                        progress_callback(
                            total_archived,
                            estimated_total,
                            f"[{role.upper()}] Archived {total_archived}: {subject[:35]}..."
                        )

                except Exception as msg_err:
                    print(f"Error archiving message {mid} from {folder_name}: {msg_err}")

            # Permanently delete and expunge archived messages from server mailbox
            if delete_from_server and not dry_run and ids_to_delete:
                for mid in ids_to_delete:
                    mail.store(mid, "+FLAGS", "\\Deleted")
                mail.expunge()
                total_deleted += len(ids_to_delete)

        parts = []
        if folder_breakdown.get("junk", 0) > 0:
            parts.append(f"Junk: {folder_breakdown['junk']}")
        if folder_breakdown.get("deleted", 0) > 0:
            parts.append(f"Deleted: {folder_breakdown['deleted']}")
        if folder_breakdown.get("archive", 0) > 0:
            parts.append(f"Archive: {folder_breakdown['archive']}")
        if folder_breakdown.get("inbox", 0) > 0:
            parts.append(f"Inbox: {folder_breakdown['inbox']}")
        if folder_breakdown.get("sent", 0) > 0:
            parts.append(f"Sent: {folder_breakdown['sent']}")
        if folder_breakdown.get("other", 0) > 0:
            parts.append(f"Other: {folder_breakdown['other']}")
        breakdown_str = ", ".join(parts) if parts else "No matching emails"

        summary_msg = (
            f"{'[DRY RUN] Would archive' if dry_run else 'Successfully archived'} {total_archived} email(s) "
            f"into single-mbox format with Gemma 2 AI scan ({breakdown_str}). "
            f"{'Would delete' if dry_run else 'Deleted'} {total_deleted} message(s) from server mailbox."
        )

        summary_msg += share_new_mail(created_mbox_files)
        return {
            "success": True,
            "dry_run": dry_run,
            "total_scanned": total_scanned,
            "total_archived": total_archived,
            "total_deleted": total_deleted,
            "folder_breakdown": folder_breakdown,
            "category_counts": category_counts,
            "created_mbox_files": created_mbox_files,
            "message": summary_msg,
        }

    except Exception as e:
        return {"success": False, "message": f"Archival error: {str(e)}.{share_new_mail(created_mbox_files)}"}
    finally:
        try:
            mail.close()
        except Exception:
            pass
        try:
            mail.logout()
        except Exception:
            pass
        gc.collect()


def _sender_target(target_type: str, target: str) -> str:
    """The plain address or domain to match. Targets come from stored senders, such as 'Name <a@b.com>'."""
    if target_type == "sender":
        address = email.utils.parseaddr(target)[1].lower()
        return address if re.fullmatch(r"[^\s@]+@[^\s@]+", address) else ""
    domain = target.strip(" <>@").lower()
    return domain if re.fullmatch(r"[^\s@<>]+", domain) else ""


def _is_from(msg, target_type: str, wanted: str) -> bool:
    """Exact check of the From header: an IMAP search also finds example.com in example.com.au and in names."""
    addresses = [a.lower() for _, a in email.utils.getaddresses([str(msg.get("From", ""))]) if "@" in a]
    if not addresses:
        return False
    return (addresses[0] if target_type == "sender" else addresses[0].rpartition("@")[2]) == wanted


def _has_copy(mbox_source: str, raw_bytes: bytes) -> bool:
    """Whether the whole message is in this mailbox file, here or in the Warehouse."""
    file = BASE_DIR / mbox_source
    try:
        data = file.read_bytes() if file.is_file() else read_warehouse_mailbox(mbox_source)
    except Exception:
        return False
    return bool(data) and raw_bytes in data


def _save_server_message(con, raw_bytes: bytes, msg, username: str, category: str, stored: dict) -> str | None:
    """
    Makes sure the message is in MailData. Returns the path of a new mailbox file, or None if it was
    already there. Raises if it could not be saved, so that the caller does not delete it.
    """
    digest = hashlib.sha256(raw_bytes).hexdigest()[:10]
    if any(_has_copy(source, raw_bytes) for source in stored.get(digest, ())):
        return None

    senders = extract_email_addresses(msg.get("From"))
    recipients = extract_email_addresses(msg.get("To"))
    date_iso = parse_date_iso(msg.get("Date", "")) or msg.get("Date", "")
    subject = decode_mime_header(msg.get("Subject", "")) or "(No Subject)"
    message_id = str(msg.get("Message-ID") or f"gen_{digest}").strip().strip("<>")
    body = clean_body_from_message(msg)

    folder = resolve_account_folder(recipient=recipients[0], sender=senders[0], mbox_source=username, msg=msg)
    year, month, day, time_str = resolve_date_path(date_iso)
    relative = f"{folder}/{year}/{month}/{day}/msg_{time_str}_{digest}.mbox"
    source = f"MailBoxData/{relative}"
    write_single_email_mbox(MAILBOX_DATA_DIR / relative, raw_bytes, senders[0], msg.get("Date", ""))
    if not _has_copy(source, raw_bytes):
        raise OSError(f"{source} is not complete")
    upsert(con, "emails", [{
        "id": hashlib.sha256(f"{source}:{message_id}".encode()).hexdigest()[:32],
        "mbox_source": source,
        "date": date_iso,
        "sender": senders[0],
        "recipient": recipients[0],
        "subject": subject,
        "body": body,
        "clean_body": clean_email_body(body)[0],
        "btc_wallets": extract_crypto_wallets(f"{subject}\n{body}"),
        "category": category,
        "ai_processed": False,
        "is_archived": True,
        "is_suspicious": False,
        "scam_type": None,
        "scam_confidence": 0.0,
        "scam_analysis": None,
        "message_id": message_id,
        "in_reply_to": str(msg.get("In-Reply-To", "")).strip().strip("<>") or None,
        "thread_id": message_id,
        "thread_depth": 0,
    }])
    stored.setdefault(digest, []).append(source)
    return source


def archive_by_target(
    target_type: str,
    target: str,
    category: str = "marketing_sales",
    delete_from_server: bool = True,
    progress_callback=None
) -> dict:
    """
    Saves every message from exactly this sender or domain that is on the mail servers, and then
    removes it there if asked. A message is only removed once a complete copy is confirmed in MailData.
    """
    from maildata.config import get_configured_accounts
    from maildata.imap_client import IMAPSyncClient

    if target_type not in ("sender", "domain"):
        return {"success": False, "message": "Invalid target type"}
    wanted = _sender_target(target_type, target)
    if not wanted:
        return {"success": False, "message": f"Not a valid {target_type}"}
    accounts = get_configured_accounts()
    if not accounts:
        return {"success": False, "message": "No mail accounts are configured."}

    saved, present, deleted, failed = [], 0, 0, 0
    problems = []
    quoted = wanted.replace("\\", "\\\\").replace('"', '\\"')
    con = get_db(read_only=False)
    try:
        # Files are named after the start of the message's SHA-256
        stored = {}
        for (source,) in con.execute("SELECT DISTINCT mbox_source FROM emails WHERE sender ILIKE ?", [f"%{wanted}%"]).fetchall():
            if match := re.search(r"_([0-9a-f]{10})[0-9a-f]*\.mbox$", source or ""):
                stored.setdefault(match[1], []).append(source)

        for acc in accounts:
            name = acc.get("name") or acc.get("username")
            if progress_callback:
                progress_callback(0, 0, f"Connecting to {name}...")
            client = IMAPSyncClient(acc)
            try:
                ok, reason = client.connect()
                if not ok:
                    problems.append(f"{name}: {reason}")
                    continue
                for folder in acc.get("folders") or ["INBOX", "Junk"]:
                    status, _ = client.client.select(f'"{folder}"', readonly=not delete_from_server)
                    if status != "OK":
                        status, _ = client.client.select(folder, readonly=not delete_from_server)
                        if status != "OK":
                            continue
                    status, found = client.client.uid("SEARCH", None, f'FROM "{quoted}"')
                    if status != "OK":
                        problems.append(f"{name}: could not search {folder}")
                        continue
                    uids = (found[0] or b"").decode().split() if found else []
                    for n, uid in enumerate(uids, 1):
                        try:
                            status, data = client.client.uid("FETCH", uid, "(BODY.PEEK[])")
                            raw_bytes = next((p[1] for p in data or [] if isinstance(p, tuple)), None)
                            if status != "OK" or not raw_bytes:
                                raise OSError("the server did not send the message")
                            msg = email.message_from_bytes(raw_bytes)
                            if not _is_from(msg, target_type, wanted):
                                continue
                            source = _save_server_message(con, raw_bytes, msg, acc.get("username", ""), category, stored)
                            if source:
                                saved.append(source)
                            else:
                                present += 1
                            if delete_from_server and client.delete_uid(uid):
                                deleted += 1
                        except (imaplib.IMAP4.abort, ConnectionError, ssl.SSLError):
                            raise
                        except Exception as exc:
                            failed += 1
                            print(f"Not archived, left on the server ({name}, {folder}, UID {uid}): {exc}")
                        if progress_callback:
                            progress_callback(n, len(uids), f"{name} / {folder}: checked {n} of {len(uids)}")
            except Exception as exc:
                problems.append(f"{name}: {exc}")
            finally:
                client.disconnect()
    finally:
        con.close()
        shared = share_new_mail(saved)

    message = f"Saved {len(saved)} new email(s) from the mail server; {present} were already in MailData."
    if delete_from_server:
        message += f" Removed {deleted} from the mail server."
        if left := len(saved) + present - deleted:
            message += f" The server did not confirm removing {left}."
    if failed:
        message += f" {failed} could not be archived and were left on the server."
    if problems:
        message += " Problems: " + "; ".join(problems)
    message += shared
    if len(problems) >= len(accounts) and not saved and not present:
        return {"success": False, "message": message}
    return {
        "success": True,
        "total_archived": len(saved),
        "already_stored": present,
        "server_deleted": deleted,
        "failed": failed,
        "message": message,
    }
