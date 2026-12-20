# ==============================================================================
# MailData • Local AI Multi-Agent Intelligence System
# Archival Agent: Bulk, Age-Based & Domain/Email Archival
# Copyright (c) 2026 A. K. Holz (salamcast@gmail.com)
# BSD-3-Clause License
# ==============================================================================

import json
import logging
import uuid
from datetime import datetime, timedelta
from email.utils import getaddresses
from typing import Any, Callable, Dict, List, Optional

from maildata import mail_store
from maildata.agents.base import BaseAgent
from maildata.archiver import search_from
from maildata.config import get_configured_accounts
from maildata.db import save_archival_run, update_server_message_count
from maildata.imap_client import IMAPSyncClient

logger = logging.getLogger("maildata.agents.archival")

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


def _from_one_of(msg, domains: List[str]) -> bool:
    """Whether the sender is one of these addresses, or at one of these domains or a part of it (mail.example.com)."""
    sender = next((a.lower() for _, a in getaddresses([str(msg.get("From", ""))]) if "@" in a), "")
    host = sender.rpartition("@")[2]
    return any(sender == d if "@" in d else host == d or host.endswith(f".{d}") for d in domains)


class ArchivalAgent(BaseAgent):
    """
    Autonomous local agent that connects to configured IMAP mailboxes, identifies
    messages by age (1, 3, 6, 12 months) or by domain/email (LinkedIn, Uber, Amazon, etc.),
    saves them, and can then move them to the server's Trash. How that is done is in mail_store.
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
        categories: Optional[List[str]] = None,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> Dict[str, Any]:
        """
        Archives the mail matching the criteria.

        Args:
            account_id: ID of account to archive (or None / 'all' for all configured accounts)
            folders: Folders to look in (defaults to the account's, or ['INBOX', 'Junk', 'Archive'])
            months: Only messages older than X months (e.g. 1, 3, 6, 12)
            domains: Only messages from these domains or addresses (e.g. ['linkedin.com', 'uber.com'])
            delete_from_server: Whether saved messages are moved to the server's Trash. Starred ones stay
            dry_run: If True, only counts the messages
            limit: Maximum messages to archive per folder
            categories: Only messages in one of these categories are moved to Trash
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

        domains = [d.strip().lower().lstrip("@") for d in domains or [] if d.strip(" @")]
        totals = mail_store.new_totals()
        total_scanned = 0
        by_domain_counts: Dict[str, int] = {}
        by_folder_counts: Dict[str, int] = {}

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

        before = [f"BEFORE {(datetime.now() - timedelta(days=months * 30)).strftime('%d-%b-%Y')}"] if months else []
        for acc in target_accounts:
            acc_name = acc.get("name", acc.get("username", "Account"))
            client = IMAPSyncClient(acc)
            try:
                ok, conn_msg = client.connect()
                if not ok:
                    totals["problems"].append(f"{acc_name}: {conn_msg}")
                    continue
                for folder in folders or acc.get("folders") or ["INBOX", "Junk", "Archive"]:
                    if progress_callback:
                        progress_callback(0, 0, f"Searching {acc_name} / {folder}...")
                    if client.open_uids(folder) is None:
                        continue
                    matched = set()
                    for domain in domains:
                        found = search_from(client, domain, *before)
                        by_domain_counts[domain] = by_domain_counts.get(domain, 0) + len(found)
                        matched.update(found)
                    if not domains:
                        status, res = client.client.uid("SEARCH", None, *(before or ["ALL"]))
                        if status != "OK":
                            raise OSError(f"the server could not search {folder}")
                        matched.update((res[0] or b"").decode().split() if res else [])
                    todo = mail_store.pick(client, folder, sorted(matched, key=int), delete_from_server, categories, limit)
                    total_scanned += len(todo)
                    by_folder_counts[f"{acc_name}:{folder}"] = len(todo)
                    if todo and not dry_run:
                        mail_store.archive_uids(
                            client, acc, folder, todo, delete_from_server, categories,
                            wanted=(lambda msg: _from_one_of(msg, domains)) if domains else None,
                            progress=progress_callback, totals=totals)
                if not dry_run:
                    update_server_message_count(acc.get("id"), sum(f.get("messages", 0) for f in client.get_folder_stats()))
            except Exception as exc:
                logger.warning("%s: %s", acc_name, exc)
                totals["problems"].append(f"{acc_name}: {exc}")
            finally:
                client.disconnect()
        shared = mail_store.finish(totals, progress=progress_callback)
        total_archived, total_deleted = totals["saved"], totals["moved_to_trash"]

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

        save_archival_run(summary_data)

        if dry_run:
            message = f"[DRY RUN] {total_scanned:,} email(s) match '{criteria_str}'. Nothing was saved or moved."
        else:
            message = f"{criteria_str}: {mail_store.summary_text(totals, delete_from_server)}{shared}"
        if progress_callback:
            progress_callback(total_scanned, total_scanned, message)
        return {
            "success": True,
            "run_id": run_id,
            "dry_run": dry_run,
            "total_scanned": total_scanned,
            "total_archived": total_archived,
            "already_stored": totals["already_stored"],
            "total_deleted": total_deleted,
            "starred_left": totals["starred_left"],
            "failed": totals["failed"],
            "by_domain": by_domain_counts,
            "by_folder": by_folder_counts,
            "criteria": criteria_str,
            "message": message,
        }
