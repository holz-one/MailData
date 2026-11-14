#!/usr/bin/env python3
"""
Consolidates all non-primary contact folders in MailBoxData/ into the
user's 3 primary accounts:
- salamcast_AT_gmail_com
- newaeon_AT_mac_com
- binholz_AT_hotmail_com

Moves the single .mbox files, updates DuckDB mbox_source, and removes
the empty contact folders.
"""

import os
import shutil
import mailbox
from pathlib import Path
from email.utils import parseaddr
import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
MAILBOX_DATA = BASE_DIR / "MailBoxData"
from maildata.config import DB_FILE

PRIMARY_ACCOUNTS = {
    "salamcast_AT_gmail_com",
    "newaeon_AT_mac_com",
    "binholz_AT_hotmail_com",
}


def determine_primary_account(msg, default_acc: str = "newaeon_AT_mac_com") -> str:
    # Check headers
    from_addr = parseaddr(msg.get("From", ""))[1].lower()
    to_addr = parseaddr(msg.get("To", ""))[1].lower()
    deliv = parseaddr(msg.get("Delivered-To", ""))[1].lower()
    all_text = f"{from_addr} {to_addr} {deliv} {msg.get('X-Account', '')}".lower()

    if "newaeon" in all_text or "mac.com" in all_text or "icloud" in all_text:
        return "newaeon_AT_mac_com"
    if "binholz" in all_text or "hotmail" in all_text:
        return "binholz_AT_hotmail_com"
    if "salamcast" in all_text or "gmail" in all_text:
        return "salamcast_AT_gmail_com"

    # Check recipient / sender domain or fall back
    return default_acc


def main():
    print("=" * 65)
    print("  Consolidating MailBoxData folders into Primary Accounts")
    print("=" * 65)

    all_dirs = [d for d in MAILBOX_DATA.iterdir() if d.is_dir() and d.name not in PRIMARY_ACCOUNTS]
    print(f"Found {len(all_dirs)} non-primary contact folders to consolidate.")

    con = duckdb.connect(DB_FILE, read_only=False)

    total_moved = 0
    db_updates = []

    for d in all_dirs:
        mbox_files = list(d.glob("**/*.mbox"))
        if not mbox_files:
            try:
                shutil.rmtree(d)
            except Exception:
                pass
            continue

        for mbox_path in mbox_files:
            rel_old = str(mbox_path.relative_to(BASE_DIR))
            target_acc = "newaeon_AT_mac_com"
            try:
                mbox = mailbox.mbox(str(mbox_path))
                if len(mbox) > 0:
                    msg = mbox[0]
                    target_acc = determine_primary_account(msg)
                mbox.close()
            except Exception:
                pass

            # Compute new path
            # path is MailBoxData/<contact>/<year>/<month>/<day>/<filename>
            parts = mbox_path.relative_to(d).parts  # ('year', 'month', 'day', 'msg_....mbox')
            dest_path = MAILBOX_DATA / target_acc / Path(*parts)
            dest_path.parent.mkdir(parents=True, exist_ok=True)

            # Move file
            shutil.move(str(mbox_path), str(dest_path))
            rel_new = str(dest_path.relative_to(BASE_DIR))

            db_updates.append((rel_new, rel_old))
            total_moved += 1

        # Remove the emptied contact folder
        try:
            shutil.rmtree(d)
        except Exception as e:
            print(f"Warning removing {d}: {e}")

    # Commit DuckDB updates
    if db_updates:
        print(f"Updating {len(db_updates):,} mbox_source records in DuckDB...")
        con.executemany("""
            UPDATE emails
            SET mbox_source = ?
            WHERE mbox_source = ?;
        """, db_updates)

    con.close()

    # Verify remaining folders
    remaining_dirs = [d.name for d in MAILBOX_DATA.iterdir() if d.is_dir()]
    print(f"Consolidation complete! Moved {total_moved:,} files.")
    print(f"Remaining top-level folders in MailBoxData: {remaining_dirs}")


if __name__ == "__main__":
    main()
