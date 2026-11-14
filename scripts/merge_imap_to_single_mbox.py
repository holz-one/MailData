#!/usr/bin/env python3
"""
Merges remaining IMAP mailboxes (imap_icloud_INBOX, imap_hotmail_bank, imap_hotmail_Inbox)
into the single mbox directory structure under MailBoxData/.
"""

import hashlib
import re
from pathlib import Path
import duckdb
from maildata.config import DB_FILE
from maildata.migrator import resolve_account_folder, resolve_date_path, write_single_email_mbox

MAILBOX_DATA_DIR = Path("MailBoxData")


def merge_imap_mailboxes():
    con = duckdb.connect(DB_FILE, read_only=False)
    try:
        rows = con.execute("""
            SELECT id, mbox_source, date, sender, recipient, subject, body, message_id, in_reply_to
            FROM emails
            WHERE mbox_source NOT LIKE 'MailBoxData/%'
            ORDER BY date ASC;
        """).fetchall()

        print(f"Found {len(rows)} emails to migrate into single-mbox format under MailBoxData/...")

        migrated_count = 0
        updates = []

        for eid, source, dt, snd, rec, subj, body, mid, in_rep in rows:
            # 1. Target account
            if "icloud" in source or "mac" in source:
                target_account = "newaeon_AT_mac_com"
            elif "hotmail" in source or "outlook" in source:
                target_account = "binholz_AT_hotmail_com"
            else:
                target_account = "salamcast_AT_gmail_com"

            # 2. Date path & filename
            year, month, day, time_str = resolve_date_path(dt or "")
            
            clean_snd = re.sub(r"[\r\n]", "", snd or "MAILER-DAEMON")
            clean_rec = re.sub(r"[\r\n]", "", rec or "")
            clean_subj = re.sub(r"[\r\n]", "", subj or "(No Subject)")
            clean_dt = re.sub(r"[\r\n]", "", dt or "Fri Nov 13 00:00:00 2026")
            clean_mid = re.sub(r"[\r\n\s<>]", "", str(mid or ""))
            if not clean_mid:
                clean_mid = f"gen_{hashlib.sha256((body or '').encode()).hexdigest()[:24]}@maildata.local"

            headers = [
                f"From: {clean_snd}",
                f"To: {clean_rec}",
                f"Subject: {clean_subj}",
                f"Date: {clean_dt}",
                f"Message-ID: <{clean_mid}>",
            ]
            if in_rep:
                clean_in_rep = re.sub(r"[\r\n\s<>]", "", str(in_rep))
                headers.append(f"In-Reply-To: <{clean_in_rep}>")
            headers.append("MIME-Version: 1.0")
            headers.append("Content-Type: text/plain; charset=utf-8")
            headers.append("Content-Transfer-Encoding: 8bit")

            raw_text = "\n".join(headers) + "\n\n" + (body or "")
            raw_bytes = raw_text.encode("utf-8", errors="replace")

            raw_hash = hashlib.sha256(raw_bytes).hexdigest()[:10]
            mbox_filename = f"msg_{time_str}_{raw_hash}.mbox"

            dest_dir = MAILBOX_DATA_DIR / target_account / year / month / day
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_path = dest_dir / mbox_filename

            write_single_email_mbox(dest_path, raw_bytes, clean_snd, clean_dt)
            rel_mbox_path = f"MailBoxData/{target_account}/{year}/{month}/{day}/{mbox_filename}"

            updates.append((rel_mbox_path, eid))
            migrated_count += 1

        print(f"Written {migrated_count} single-email .mbox files to disk.")

        # Batch update DuckDB
        batch_size = 500
        for i in range(0, len(updates), batch_size):
            chunk = updates[i : i + batch_size]
            con.executemany("""
                UPDATE emails 
                SET mbox_source = ?, is_archived = TRUE 
                WHERE id = ?;
            """, chunk)

        print("DuckDB mbox_source paths updated successfully.")

        # Verify
        remaining = con.execute("SELECT COUNT(*) FROM emails WHERE mbox_source NOT LIKE 'MailBoxData/%';").fetchone()[0]
        print(f"Remaining non-MailBoxData emails: {remaining}")

    finally:
        con.close()


if __name__ == "__main__":
    merge_imap_mailboxes()
