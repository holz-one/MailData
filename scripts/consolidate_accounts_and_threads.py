#!/usr/bin/env python3
"""
Consolidates all emails into their true user account folders in MailBoxData,
normalizes database dates and Message-IDs, and re-links all email conversation chains.
"""

import os
import shutil
import re
import hashlib
from pathlib import Path
from email.utils import parseaddr
import duckdb
from maildata.config import DB_FILE
from maildata.parser import parse_date_iso
from maildata.migrator import resolve_account_folder, resolve_date_path
from maildata.threading_engine import build_and_sync_threads

MAILBOX_DATA_DIR = Path("MailBoxData")
PRIMARY_ACCOUNTS = {
    "salamcast_AT_gmail_com",
    "newaeon_AT_mac_com",
    "binholz_AT_hotmail_com",
}


def consolidate_rogue_folders(con: duckdb.DuckDBPyConnection):
    """
    Finds any non-primary folders in MailBoxData/, moves the .mbox files to the
    appropriate primary account folder, updates DuckDB mbox_source, and cleans up empty dirs.
    """
    print("\n--- Step 1: Consolidating rogue contact folders in MailBoxData/ ---")
    moved_count = 0
    rogue_dirs = []

    for item in MAILBOX_DATA_DIR.iterdir():
        if item.is_dir() and item.name not in PRIMARY_ACCOUNTS:
            rogue_dirs.append(item)

    print(f"Found {len(rogue_dirs)} non-primary contact folder(s) to consolidate.")

    for rdir in rogue_dirs:
        for root, dirs, files in os.walk(rdir):
            for f in files:
                if not f.endswith(".mbox"):
                    continue
                old_path = Path(root) / f
                old_rel = f"MailBoxData/{old_path.relative_to(MAILBOX_DATA_DIR)}"

                # Read message to confirm target account
                import email
                with open(old_path, "rb") as fp:
                    msg = email.message_from_binary_file(fp)

                sender = msg.get("From", "")
                recipient = msg.get("To", "")
                raw_date = msg.get("Date", "")
                date_iso = parse_date_iso(raw_date) or raw_date

                target_account = resolve_account_folder(
                    recipient=recipient,
                    sender=sender,
                    mbox_source=rdir.name,
                    msg=msg
                )

                year, month, day, time_str = resolve_date_path(date_iso)
                dest_dir = MAILBOX_DATA_DIR / target_account / year / month / day
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest_path = dest_dir / f

                # Move file
                shutil.move(str(old_path), str(dest_path))
                new_rel = f"MailBoxData/{dest_path.relative_to(MAILBOX_DATA_DIR)}"

                # Update DuckDB mbox_source
                con.execute("""
                    UPDATE emails 
                    SET mbox_source = ? 
                    WHERE mbox_source = ?;
                """, [new_rel, old_rel])

                moved_count += 1

        # Remove the rogue directory tree
        shutil.rmtree(rdir, ignore_errors=True)
        print(f"  Consolidated & removed: {rdir.name}")

    print(f"Total files consolidated into true account folders: {moved_count}")


def normalize_dates_and_ids(con: duckdb.DuckDBPyConnection):
    """
    Normalizes RFC 2822 dates to ISO 8601 (YYYY-MM-DD HH:MM:SS) and strips
    whitespace/newlines/angle brackets from message_id and in_reply_to.
    """
    print("\n--- Step 2: Normalizing Dates and Message-IDs in DuckDB ---")
    rows = con.execute("SELECT id, date, message_id, in_reply_to FROM emails;").fetchall()
    print(f"Scanning {len(rows):,} emails for date and header normalization...")

    updates = []
    normalized_dates_count = 0
    cleaned_ids_count = 0

    for eid, dt, mid, in_rep in rows:
        needs_update = False
        new_dt = dt
        new_mid = mid
        new_in_rep = in_rep

        # Normalize date
        if dt and (not dt.startswith("20") and not dt.startswith("19")):
            iso = parse_date_iso(dt)
            if iso and iso != dt:
                new_dt = iso
                normalized_dates_count += 1
                needs_update = True

        # Clean message_id
        if mid:
            clean_m = re.sub(r"[\r\n\s<>]", "", str(mid)).strip()
            if clean_m != mid:
                new_mid = clean_m
                cleaned_ids_count += 1
                needs_update = True

        # Clean in_reply_to
        if in_rep:
            clean_ir = re.sub(r"[\r\n\s<>]", "", str(in_rep)).strip()
            if clean_ir != in_rep:
                new_in_rep = clean_ir
                cleaned_ids_count += 1
                needs_update = True

        if needs_update:
            updates.append((new_dt, new_mid, new_in_rep, eid))

    if updates:
        print(f"Applying updates: {normalized_dates_count:,} dates normalized, {cleaned_ids_count:,} IDs cleaned.")
        batch_size = 5000
        for i in range(0, len(updates), batch_size):
            chunk = updates[i : i + batch_size]
            con.executemany("""
                UPDATE emails 
                SET date = ?, message_id = ?, in_reply_to = ? 
                WHERE id = ?;
            """, chunk)
    print("Dates and Message-IDs normalized successfully.")


def recompute_email_chains():
    """
    Rebuilds email conversation threads across all emails using the updated
    normalized dates and Message-IDs.
    """
    print("\n--- Step 3: Re-linking Email Chains & Threading Hierarchy ---")
    def progress(current, total, msg):
        if current % 5000 == 0 or current == total:
            print(f"  [{current:,}/{total:,}] {msg}")

    res = build_and_sync_threads(progress_callback=progress)
    print("\nThreading results:")
    for k, v in res.items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    con = duckdb.connect(DB_FILE, read_only=False)
    try:
        consolidate_rogue_folders(con)
        normalize_dates_and_ids(con)
    finally:
        con.close()

    recompute_email_chains()
    print("\nAll steps completed successfully!")
