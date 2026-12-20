"""
Archiving mail from the mail servers: by folder, by sender or domain, and what is stored already.
How a message is saved, checked and moved to Trash is the same for all: see mail_store.
"""

import email.utils
import re
from typing import Callable, Dict, List, Optional

from maildata import mail_store
from maildata.categories import AI_CATEGORIES, CATEGORIES, turn_on
from maildata.db import get_db
from maildata.imap_client import IMAPSyncClient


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
    model: Optional[str] = None,
    categories: Optional[List[str]] = None,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> dict:
    """
    Saves the oldest mail of an account's folders (Junk, Deleted, Archive, Inbox, then Sent) that is not stored yet.
    With delete_from_server, saved mail is then moved to the server's Trash, also what was stored before. Starred
    mail stays, and with categories, mail in other categories too. model is the one that sorts the new mail.
    """
    say = progress_callback or (lambda *a: None)
    say(0, 0, "Connecting to the mail server...")
    client = IMAPSyncClient(account)
    ok, reason = client.connect()
    if not ok:
        return {"success": False, "message": f"Could not connect: {reason}"}

    totals = mail_store.new_totals()
    scanned, by_folder, error = 0, {}, ""
    try:
        available = [f["folder"] for f in client.get_folder_stats()] or account.get("folders") or ["INBOX"]
        for folder, role in prioritize_imap_folders(available, explicitly_selected=folders):
            uids = client.open_uids(folder)
            if not uids:
                continue
            say(0, 0, f"Looking for mail to archive in {folder}...")
            todo = mail_store.pick(client, folder, uids, delete_from_server, categories, max_emails_per_folder)
            scanned += len(todo)
            by_folder[role] = by_folder.get(role, 0) + len(todo)
            if todo and not dry_run:
                mail_store.archive_uids(client, account, folder, todo, delete_from_server, categories, progress=progress_callback, totals=totals)
    except Exception as exc:
        error = str(exc)
    finally:
        client.disconnect()
        shared = mail_store.finish(totals, progress=progress_callback, model=model)

    if dry_run:
        message = f"[DRY RUN] Would look at {scanned:,} email(s). Nothing was saved or moved."
    else:
        message = mail_store.summary_text(totals, delete_from_server) + shared
    if error:
        message = f"Stopped early: {error}. {message}"
    return {
        "success": not error,
        "dry_run": dry_run,
        "total_scanned": scanned,
        "total_archived": totals["saved"],
        "already_stored": totals["already_stored"],
        "total_deleted": totals["moved_to_trash"],
        "starred_left": totals["starred_left"],
        "failed": totals["failed"],
        "folder_breakdown": by_folder,
        "created_mbox_files": totals["files"],
        "message": message,
    }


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


def search_from(client: IMAPSyncClient, wanted: str, *more: str) -> List[str]:
    """UIDs in the open folder whose From header contains this text. Raises if the server could not search."""
    quoted = wanted.replace("\\", "\\\\").replace('"', '\\"')
    status, found = client.client.uid("SEARCH", None, *more, f'FROM "{quoted}"')
    if status != "OK":
        raise OSError("the server could not search")
    return (found[0] or b"").decode().split() if found else []


def archive_by_target(
    target_type: str,
    target: str,
    category: str = "",
    delete_from_server: bool = True,
    progress_callback=None
) -> dict:
    """
    Saves every message from exactly this sender or domain that is on the mail servers, and then moves it to
    the server's Trash if asked. Starred mail stays. New mail is put in category, besides those it is sorted into.
    """
    from maildata.config import get_configured_accounts

    if target_type not in ("sender", "domain"):
        return {"success": False, "message": "Invalid target type"}
    wanted = _sender_target(target_type, target)
    if not wanted:
        return {"success": False, "message": f"Not a valid {target_type}"}

    def in_folder(client, account, folder, totals):
        mail_store.archive_uids(
            client, account, folder, search_from(client, wanted), delete_from_server,
            label=category if category not in CATEGORIES else None,
            wanted=lambda msg: _is_from(msg, target_type, wanted), progress=progress_callback, totals=totals)

    return _in_all_accounts(get_configured_accounts(), in_folder, delete_from_server, progress_callback, category)


def purge_archived_from_server(progress_callback=None) -> dict:
    """Moves mail that is stored already from the mail servers' folders to their Trash. Each copy is checked first."""
    from maildata.config import get_configured_accounts

    def in_folder(client, account, folder, totals):
        uids = mail_store.pick(client, folder, client.open_uids(folder) or [], remove=True, only_stored=True)
        mail_store.archive_uids(client, account, folder, uids, remove=True, progress=progress_callback, totals=totals)

    return _in_all_accounts(get_configured_accounts(), in_folder, True, progress_callback)


def _in_all_accounts(accounts: List[Dict], in_folder: Callable, remove: bool, progress_callback, category: str = "") -> dict:
    """Calls in_folder for each account's folders, and reports on all of them together."""
    if not accounts:
        return {"success": False, "message": "No mail accounts are configured."}
    totals, unreachable = mail_store.new_totals(), 0
    for account in accounts:
        name = account.get("name") or account.get("username")
        if progress_callback:
            progress_callback(0, 0, f"Connecting to {name}...")
        client = IMAPSyncClient(account)
        try:
            ok, reason = client.connect()
            if not ok:
                unreachable += 1
                totals["problems"].append(f"{name}: {reason}")
                continue
            for folder in account.get("folders") or ["INBOX", "Junk"]:
                if client.open_uids(folder):
                    in_folder(client, account, folder, totals)
        except Exception as exc:
            totals["problems"].append(f"{name}: {exc}")
        finally:
            client.disconnect()
    shared = mail_store.finish(totals, progress=progress_callback)
    if category in AI_CATEGORIES and totals["new_ids"]:
        con = get_db()
        try:
            turn_on(con, totals["new_ids"], category)
        finally:
            con.close()
    return {
        "success": unreachable < len(accounts),
        "total_archived": totals["saved"],
        "already_stored": totals["already_stored"],
        "server_deleted": totals["moved_to_trash"],
        "starred_left": totals["starred_left"],
        "failed": totals["failed"],
        "message": mail_store.summary_text(totals, remove) + shared,
    }
