# ==============================================================================
# MailData • Local AI Multi-Agent Intelligence System
# Archival Agent: Bulk, Age-Based & Domain/Email Archival
# Copyright (c) 2026 A. K. Holz (salamcast@gmail.com)
# BSD-3-Clause License
# ==============================================================================

import email
import email.utils
from email.header import decode_header
import gc
import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Any, List, Optional, Callable

from maildata.agents.base import BaseAgent
from maildata.config import BASE_DIR, get_configured_accounts
from maildata.db import get_db, save_archival_run, update_server_message_count, is_sender_whitelisted, upsert
from maildata.warehouse_import import share_new_mail
from maildata.imap_client import IMAPSyncClient
from maildata.migrator import resolve_account_folder, resolve_date_path, write_single_email_mbox
from maildata.parser import clean_body_from_message, parse_date_iso
from maildata.scam_detector import get_cached_whitelist
from maildata.threading_engine import clean_email_body

logger = logging.getLogger("maildata.agents.archival")
MAILBOX_DATA_DIR = BASE_DIR / "MailBoxData"

COMMON_ARCHIVE_DOMAINS = [
    "linkedin.com",
    "uber.com",
    "amazon.com",
    "amazon.ca",
    "facebookmail.com",
    "twitter.com",
    "x.com",
    "github.com",
    "paypal.com",
    "netflix.com",
]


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


class ArchivalAgent(BaseAgent):
    """
    Autonomous local agent that connects to configured IMAP mailboxes, identifies
    messages by age (1, 3, 6, 12 months) or by domain/email (LinkedIn, Uber, Amazon, etc.),
    archives them into single-mbox format, indexes into DuckDB, and purges them from the server.
    """

    def __init__(
        self,
        preferred_model: str = "gemma2:9b",
        fallback_model: str = "qwen2.5:7b",
    ):
        super().__init__(
            name="ArchivalAgent",
            preferred_model=preferred_model,
            fallback_model=fallback_model,
        )

    def run(
        self,
        account_id: Optional[str] = None,
        folders: Optional[List[str]] = None,
        months: Optional[int] = None,
        domains: Optional[List[str]] = None,
        delete_from_server: bool = True,
        dry_run: bool = False,
        limit: Optional[int] = None,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> Dict[str, Any]:
        """
        Executes archival task matching the requested criteria.
        
        Args:
            account_id: ID of account to archive (or None / 'all' for all configured accounts)
            folders: Folders to scan (defaults to ['INBOX', 'Junk', 'Archive'])
            months: Filter messages older than X months (e.g. 1, 3, 6, 12)
            domains: Filter messages from specific domains/emails (e.g. ['linkedin.com', 'uber.com'])
            delete_from_server: Whether to purge archived messages from the server mailbox
            dry_run: If True, only scans and returns preview counts without writing to disk
            limit: Maximum messages to archive per folder
            progress_callback: Optional callback for UI progress tracking (current, total, status)
        """
        run_id = f"arc_{int(datetime.now().timestamp())}_{uuid.uuid4().hex[:6]}"
        all_accounts = get_configured_accounts()
        if not all_accounts:
            return {"success": False, "message": "No external accounts configured."}

        target_accounts = (
            all_accounts
            if not account_id or account_id.lower() == "all"
            else [a for a in all_accounts if a.get("id") == account_id]
        )

        if not target_accounts:
            return {"success": False, "message": f"Account '{account_id}' not found."}

        if progress_callback:
            progress_callback(0, 0, f"Starting Archival Agent across {len(target_accounts)} account(s)...")

        total_scanned = 0
        total_archived = 0
        total_deleted = 0
        by_domain_counts: Dict[str, int] = {}
        by_folder_counts: Dict[str, int] = {}
        processed_uids: List[str] = []
        shared = ""

        filter_type = "bulk"
        if months and domains:
            filter_type = "combined"
        elif months:
            filter_type = f"older_than_{months}m"
        elif domains:
            filter_type = "domains"

        filter_criteria = []
        if months:
            filter_criteria.append(f"Older than {months} month(s)")
        if domains:
            filter_criteria.append(f"Domains: {', '.join(domains)}")
        criteria_str = " | ".join(filter_criteria) if filter_criteria else "Bulk archive (All matching)"

        whitelist_rules = get_cached_whitelist()

        for acc in target_accounts:
            acc_name = acc.get("name", acc.get("username", "Account"))
            client = IMAPSyncClient(acc)
            ok, conn_msg = client.connect()
            if not ok:
                logger.warning(f"Could not connect to {acc_name}: {conn_msg}")
                continue

            try:
                # Default target folders
                target_folders = folders or acc.get("folders") or ["INBOX", "Junk", "Archive"]

                for folder_name in target_folders:
                    if progress_callback:
                        progress_callback(
                            total_archived,
                            total_archived + 10,
                            f"Scanning {acc_name} / {folder_name}...",
                        )

                    # Select folder
                    sel_stat, _ = client.client.select(
                        f'"{folder_name}"', readonly=dry_run or not delete_from_server
                    )
                    if sel_stat != "OK":
                        sel_stat, _ = client.client.select(
                            folder_name, readonly=dry_run or not delete_from_server
                        )
                        if sel_stat != "OK":
                            continue

                    # Build search queries
                    matched_mids = set()

                    cutoff_str = None
                    if months:
                        cutoff_date = datetime.now() - timedelta(days=months * 30)
                        cutoff_str = cutoff_date.strftime("%d-%b-%Y")

                    if domains:
                        for dom in domains:
                            search_args = []
                            if cutoff_str:
                                search_args.append(f"BEFORE {cutoff_str}")
                            search_args.append(f'FROM "{dom.strip()}"')
                            stat, res = client.client.search(None, *search_args)
                            if stat == "OK" and res and res[0]:
                                for mid in res[0].split():
                                    matched_mids.add(mid)
                                    by_domain_counts[dom] = by_domain_counts.get(dom, 0) + 1
                    elif cutoff_str:
                        stat, res = client.client.search(None, f"BEFORE {cutoff_str}")
                        if stat == "OK" and res and res[0]:
                            for mid in res[0].split():
                                matched_mids.add(mid)
                    else:
                        stat, res = client.client.search(None, "ALL")
                        if stat == "OK" and res and res[0]:
                            for mid in res[0].split():
                                matched_mids.add(mid)

                    # Sort numerically ascending so older emails are processed and archived first
                    sorted_mids = sorted(matched_mids, key=lambda m: int(m) if m.isdigit() else 0)
                    folder_mids = sorted_mids[:limit] if (limit is not None and limit > 0) else sorted_mids
                    total_scanned += len(folder_mids)

                    if dry_run:
                        total_archived += len(folder_mids)
                        by_folder_counts[f"{acc_name}:{folder_name}"] = len(folder_mids)
                        continue

                    if not folder_mids:
                        continue

                    con = get_db(read_only=False)
                    stored_files = []
                    folder_archived = 0

                    try:
                        for mid in folder_mids:
                            try:
                                stat, fetch_res = client.client.fetch(mid, "(RFC822 UID)")
                                if stat != "OK" or not fetch_res:
                                    continue

                                raw_bytes = None
                                uid_str = mid.decode()
                                for part in fetch_res:
                                    if isinstance(part, tuple) and len(part) == 2:
                                        raw_bytes = part[1]
                                        meta = part[0].decode(errors="ignore") if isinstance(part[0], bytes) else str(part[0])
                                        u_match = re.search(r"UID\s+(\d+)", meta)
                                        if u_match:
                                            uid_str = u_match.group(1)
                                        break

                                if not raw_bytes:
                                    continue

                                msg = email.message_from_bytes(raw_bytes)
                                sender = _decode_header_str(msg.get("From", "Unknown"))
                                recipient = _decode_header_str(msg.get("To", acc.get("username", "")))
                                raw_date = msg.get("Date", "")
                                date_iso = parse_date_iso(raw_date) or raw_date
                                subject = _decode_header_str(msg.get("Subject", "(No Subject)"))
                                message_id = msg.get("Message-ID", "").strip("<>").strip()
                                in_reply_to = msg.get("In-Reply-To", "").strip("<>").strip()

                                body_text = clean_body_from_message(msg)
                                cleaned_body_res = clean_email_body(body_text)
                                cleaned_body = cleaned_body_res[0] if isinstance(cleaned_body_res, tuple) else (cleaned_body_res or "")

                                # Auto categorize using whitelist or heuristic
                                category = "work"
                                is_whitelisted, rule_match = is_sender_whitelisted(sender, whitelist_rules)
                                if is_whitelisted and rule_match and rule_match.get("category"):
                                    category = rule_match["category"]
                                elif any(k in sender.lower() for k in ["linkedin", "uber", "amazon", "apple", "receipt", "order"]):
                                    category = "receipts" if "receipt" in sender.lower() or "amazon" in sender.lower() else "subscriptions"
                                elif any(k in sender.lower() for k in ["bank", "chase", "citi", "rbc", "td", "bmo", "paypal"]):
                                    category = "banking"
                                elif any(k in sender.lower() for k in ["court", "law", "attorney", "legal", "counsel"]):
                                    category = "legal"

                                # Save into single-mbox tree: MailBoxData/[account]/YYYY/MM/DD/
                                acc_folder = resolve_account_folder(recipient, sender, acc.get("username", ""), msg)
                                year, month, day, time_str = resolve_date_path(date_iso)
                                day_dir = MAILBOX_DATA_DIR / acc_folder / year / month / day
                                day_dir.mkdir(parents=True, exist_ok=True)

                                msg_hash = hashlib.sha256(raw_bytes).hexdigest()[:12]
                                clean_time = re.sub(r"[^0-9]", "", time_str)[:6] or "000000"
                                dest_path = day_dir / f"msg_{clean_time}_{msg_hash}.mbox"

                                write_single_email_mbox(dest_path, raw_bytes, sender, raw_date)
                                mbox_source_rel = str(dest_path.relative_to(BASE_DIR))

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
                                    "category": category,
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

                                folder_archived += 1
                                total_archived += 1
                                processed_uids.append(uid_str)

                                # Purge from server right away after successful archive
                                if delete_from_server:
                                    try:
                                        client.client.store(mid, "+FLAGS", "(\\Deleted)")
                                        client.client.expunge()
                                        total_deleted += 1
                                    except Exception as del_err:
                                        logger.warning(f"Error purging mid {mid}: {del_err}")

                                if progress_callback and total_archived % 5 == 0:
                                    progress_callback(
                                        total_archived,
                                        total_scanned,
                                        f"Archived {total_archived} email(s)...",
                                    )

                            except Exception as email_err:
                                logger.error(f"Error archiving mid {mid}: {email_err}")

                        # Final expunge to guarantee commit
                        if delete_from_server and folder_archived > 0:
                            try:
                                client.client.expunge()
                            except Exception:
                                pass

                        by_folder_counts[f"{acc_name}:{folder_name}"] = folder_archived

                    finally:
                        con.close()
                        shared = share_new_mail(stored_files) or shared
                        del con
                        gc.collect()

                # Refresh server counts cache
                folders_stats = client.get_folder_stats()
                tot_srv = sum(f.get("messages", 0) for f in folders_stats)
                update_server_message_count(acc.get("id"), tot_srv)

            finally:
                client.disconnect()

        summary_data = {
            "id": run_id,
            "account_id": account_id or "all",
            "account_name": target_accounts[0].get("name", "All Accounts") if len(target_accounts) == 1 else "All Accounts",
            "filter_type": filter_type,
            "filter_criteria": criteria_str,
            "total_scanned": total_scanned,
            "total_archived": total_archived,
            "total_deleted": total_deleted,
            "details_json": json.dumps({
                "by_domain": by_domain_counts,
                "by_folder": by_folder_counts,
                "dry_run": dry_run,
                "delete_from_server": delete_from_server,
            }),
            "created_at": datetime.now().isoformat(),
        }

        # Save run record in DuckDB
        save_archival_run(summary_data)

        if progress_callback:
            progress_callback(
                total_archived,
                total_scanned,
                f"Completed Archival Agent: {total_archived} archived, {total_deleted} purged from server.",
            )

        return {
            "success": True,
            "run_id": run_id,
            "dry_run": dry_run,
            "total_scanned": total_scanned,
            "total_archived": total_archived,
            "total_deleted": total_deleted,
            "by_domain": by_domain_counts,
            "by_folder": by_folder_counts,
            "criteria": criteria_str,
            "message": (
                f"{'[DRY RUN] Would archive' if dry_run else 'Archived'} {total_archived} email(s) "
                f"matching criteria '{criteria_str}' into single-mbox store"
                + (f" and purged {total_deleted} message(s) from server." if delete_from_server else ".")
                + shared
            ),
        }
