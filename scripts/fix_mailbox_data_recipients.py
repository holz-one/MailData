#!/usr/bin/env python3
"""
Fixes existing MailBoxData directories so that the top-level folder
is ONLY the person that received the email, followed by [year]/[month]/[day].
Also updates mbox_source paths in DuckDB emails table and removes empty folders.
"""

import os
import re
import shutil
import mailbox
from pathlib import Path
from email.utils import parseaddr, getaddresses
import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
MAILBOX_DATA = BASE_DIR / "MailBoxData"
from maildata.config import DB_FILE


def sanitize_folder_name(email_addr: str) -> str:
    """Formats an email address as user_AT_domain."""
    addr = (email_addr or "").strip().lower()
    if "@" in addr:
        u, d = addr.split("@", 1)
        cu = re.sub(r"[^a-z0-9_-]", "_", u)
        cd = re.sub(r"[^a-z0-9_-]", "_", d)
        return f"{cu}_AT_{cd}"
    clean = re.sub(r"[^a-z0-9_-]", "_", addr)
    return f"{clean}_AT_unknown"


def extract_true_recipient_folder(msg, current_folder: str) -> str:
    """
    Determines the recipient (the person that received the email)
    from email message headers in strict priority order.
    """
    # 1. Delivery destination headers from MTA/IMAP
    for h in ["Delivered-To", "X-Delivered-To", "X-Original-To", "Envelope-To"]:
        v = msg.get(h)
        if v:
            addr = parseaddr(v)[1].strip().lower()
            if addr and "@" in addr and not addr.endswith(".uea"):
                if "salamcast@gmail.com" in addr:
                    return "salamcast_AT_gmail_com"
                if "newaeon@mac.com" in addr or "newaeon@me.com" in addr or "newaeon@icloud.com" in addr:
                    return "newaeon_AT_mac_com"
                if "binholz@hotmail.com" in addr or "binholz@outlook.com" in addr:
                    return "binholz_AT_hotmail_com"
                return sanitize_folder_name(addr)

    # 2. Check To, CC, BCC for the user's primary identities
    to_addrs = [parseaddr(a)[1].strip().lower() for a in msg.get_all("To", []) if a]
    cc_addrs = [parseaddr(a)[1].strip().lower() for a in msg.get_all("Cc", []) if a]
    bcc_addrs = [parseaddr(a)[1].strip().lower() for a in msg.get_all("Bcc", []) if a]
    all_addrs = to_addrs + cc_addrs + bcc_addrs

    for a in all_addrs:
        if "salamcast@gmail.com" in a:
            return "salamcast_AT_gmail_com"
        if "newaeon@mac.com" in a or "newaeon@me.com" in a or "newaeon@icloud.com" in a:
            return "newaeon_AT_mac_com"
        if "binholz@hotmail.com" in a or "binholz@outlook.com" in a:
            return "binholz_AT_hotmail_com"

    # 3. Check Received headers for 'for <email>'
    for recv in msg.get_all("Received", []) or []:
        m = re.search(r"for\s+<([^>]+)>", recv, re.IGNORECASE)
        if m:
            r_addr = m.group(1).strip().lower()
            if "salamcast" in r_addr:
                return "salamcast_AT_gmail_com"
            if "newaeon" in r_addr:
                return "newaeon_AT_mac_com"
            if "binholz" in r_addr:
                return "binholz_AT_hotmail_com"
            if "@" in r_addr and not r_addr.endswith(".uea"):
                return sanitize_folder_name(r_addr)

    # 4. First valid address in To
    for a in to_addrs:
        if a and "@" in a and not a.endswith(".uea"):
            return sanitize_folder_name(a)

    # 5. First valid address in CC / BCC
    for a in cc_addrs + bcc_addrs:
        if a and "@" in a and not a.endswith(".uea"):
            return sanitize_folder_name(a)

    # 6. If currently under a known user folder, preserve it
    if current_folder in ("salamcast_AT_gmail_com", "newaeon_AT_mac_com", "binholz_AT_hotmail_com"):
        return current_folder

    return "unknown_recipient_AT_maildata_local"


def cleanup_empty_dirs(root_dir: Path):
    """Removes empty directories recursively bottom-up."""
    for dirpath, dirnames, filenames in os.walk(root_dir, topdown=False):
        p = Path(dirpath)
        if p != root_dir and not any(p.iterdir()):
            try:
                p.rmdir()
            except Exception:
                pass


def main():
    print(f"Scanning {MAILBOX_DATA} to fix moves based on actual email recipient...")
    if not MAILBOX_DATA.exists():
        print("MailBoxData directory does not exist. Nothing to fix.")
        return

    updates = []
    total_files = 0
    moved_count = 0

    for root, dirs, files in os.walk(MAILBOX_DATA):
        for f in files:
            if not f.endswith(".mbox"):
                continue
            total_files += 1
            src_file = Path(root) / f
            rel_path = src_file.relative_to(MAILBOX_DATA)
            parts = rel_path.parts

            if len(parts) < 2:
                continue

            curr_folder = parts[0]
            date_and_file_parts = parts[1:]  # (year, month, day, filename)

            try:
                mb = mailbox.mbox(str(src_file))
                if len(mb) == 0:
                    continue
                msg = mb[0]
                target_folder = extract_true_recipient_folder(msg, curr_folder)
            except Exception as e:
                print(f"Error reading {src_file}: {e}")
                continue

            if target_folder != curr_folder:
                dest_file = MAILBOX_DATA / target_folder / Path(*date_and_file_parts)
                dest_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src_file), str(dest_file))
                moved_count += 1

                old_db_source = f"MailBoxData/{'/'.join(parts)}"
                new_db_source = f"MailBoxData/{target_folder}/{'/'.join(date_and_file_parts)}"
                updates.append((new_db_source, old_db_source))

    print(f"Total files examined: {total_files}")
    print(f"Files relocated to true recipient: {moved_count}")

    if updates:
        print(f"Updating {len(updates)} records in DuckDB ({DB_FILE})...")
        con = duckdb.connect(DB_FILE, read_only=False)
        try:
            con.executemany("""
                UPDATE emails 
                SET mbox_source = ? 
                WHERE mbox_source = ?;
            """, updates)
            print("DuckDB mbox_source records updated successfully.")
        finally:
            con.close()

    print("Cleaning up empty leftover directories in MailBoxData...")
    cleanup_empty_dirs(MAILBOX_DATA)

    remaining_dirs = [d for d in os.listdir(MAILBOX_DATA) if (MAILBOX_DATA / d).is_dir()]
    print("\nRemaining top-level folders in MailBoxData (person who received the email):")
    for d in sorted(remaining_dirs):
        file_count = sum(len(files) for _, _, files in os.walk(MAILBOX_DATA / d))
        print(f"  {d}: {file_count:,} emails")


if __name__ == "__main__":
    main()
