#!/usr/bin/env python3
"""
Migrates all remaining monolithic .mbox files in the mail/ directory
into individual single-email .mbox files in MailBoxData/, updates/inserts
DuckDB database records, and removes the monolithic source files.
"""

import os
import re
import sys
import time
import shutil
import hashlib
import mailbox
from pathlib import Path
from email.utils import parseaddr, parsedate_to_datetime
import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
MAIL_DIR = BASE_DIR / "mail"
MAILBOX_DATA = BASE_DIR / "MailBoxData"
from maildata.config import DB_FILE


def sanitize_folder_name(email_addr: str) -> str:
    addr = (email_addr or "").strip().lower()
    if "@" in addr:
        u, d = addr.split("@", 1)
        cu = re.sub(r"[^a-z0-9_-]", "_", u)
        cd = re.sub(r"[^a-z0-9_-]", "_", d)
        return f"{cu}_AT_{cd}"
    clean = re.sub(r"[^a-z0-9_-]", "_", addr)
    return f"{clean}_AT_unknown"


def resolve_account_folder(rec: str, snd: str, source_str: str) -> str:
    s_source = str(source_str or "").lower()
    rec_l = str(rec or "").lower()
    snd_l = str(snd or "").lower()

    if "icloud" in s_source or "old-unknown" in s_source or "newaeon" in rec_l or "newaeon" in snd_l:
        return "newaeon_AT_mac_com"
    if "hotmail" in s_source or "binholz" in rec_l or "binholz" in snd_l:
        return "binholz_AT_hotmail_com"
    if "gmail" in s_source or "salamcast" in rec_l or "salamcast" in snd_l:
        return "salamcast_AT_gmail_com"

    return "salamcast_AT_gmail_com"


def resolve_date_path(date_str: str) -> tuple[str, str, str, str]:
    if date_str:
        try:
            dt = parsedate_to_datetime(date_str)
            return (
                f"{dt.year:04d}",
                f"{dt.month:02d}",
                f"{dt.day:02d}",
                f"{dt.hour:02d}{dt.minute:02d}{dt.second:02d}",
            )
        except Exception:
            pass
    return "1970", "01", "01", "000000"


def write_single_email_mbox(dest_path: Path, raw_bytes: bytes, sender: str = "MAILER-DAEMON", date_str: str = "") -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with open(dest_path, "wb") as f:
        clean_sender = re.sub(r"[\r\n]", "", sender or "MAILER-DAEMON")
        clean_date = re.sub(r"[\r\n]", "", date_str or "Fri Nov 13 00:00:00 2026")
        from_line = f"From {clean_sender} {clean_date}\n".encode("ascii", errors="replace")
        f.write(from_line)
        f.write(raw_bytes)
        if not raw_bytes.endswith(b"\n"):
            f.write(b"\n")
        f.write(b"\n")


def get_body_from_msg(msg) -> str:
    body = ""
    try:
        if msg.is_multipart():
            for part in msg.walk():
                ctype = part.get_content_type()
                disp = str(part.get("Content-Disposition") or "")
                if ctype == "text/plain" and "attachment" not in disp:
                    payload = part.get_payload(decode=True)
                    if payload:
                        charset = part.get_content_charset() or "utf-8"
                        body = payload.decode(charset, errors="replace")
                        break
            if not body:
                for part in msg.walk():
                    if part.get_content_type() == "text/html":
                        payload = part.get_payload(decode=True)
                        if payload:
                            charset = part.get_content_charset() or "utf-8"
                            body = payload.decode(charset, errors="replace")
                            break
        else:
            payload = msg.get_payload(decode=True)
            if payload:
                charset = msg.get_content_charset() or "utf-8"
                body = payload.decode(charset, errors="replace")
    except Exception:
        pass
    return body or ""


def remove_old_mbox(target_file: Path) -> None:
    try:
        if target_file.is_file():
            target_file.unlink()
        parent = target_file.parent
        # Check if parent is an Apple Mail .mbox directory
        if parent.suffix == ".mbox":
            toc = parent / "table_of_contents"
            if toc.exists():
                try:
                    toc.unlink()
                except Exception:
                    pass
            # Remove parent directory if empty
            try:
                parent.rmdir()
            except Exception:
                pass
    except Exception as e:
        print(f"Warning removing {target_file}: {e}")


def main():
    print("=" * 65)
    print("  MailData • Final Migration of mail/ Directory to Single Mbox")
    print("=" * 65)

    if not MAIL_DIR.exists():
        print("mail/ directory does not exist. Nothing to migrate.")
        return

    # Find all mbox files
    targets = []
    for p in MAIL_DIR.glob("**/*"):
        if p.is_file():
            if p.name == "mbox" and p.parent.suffix == ".mbox":
                targets.append(p)
            elif p.suffix == ".mbox":
                targets.append(p)

    # Sort small files first so large files (2010, 2011) run after
    targets.sort(key=lambda p: p.stat().st_size)

    print(f"Found {len(targets)} remaining mbox files in {MAIL_DIR}:\n")
    for t in targets:
        sz_mb = t.stat().st_size / (1024 * 1024)
        print(f"  • {t.relative_to(BASE_DIR)} ({sz_mb:.1f} MB)")
    print()

    con = duckdb.connect(DB_FILE, read_only=False)

    total_migrated = 0

    for idx, target_file in enumerate(targets, 1):
        rel_target = str(target_file.relative_to(BASE_DIR))
        sz_mb = target_file.stat().st_size / (1024 * 1024)
        print(f"\n[{idx}/{len(targets)}] Processing {rel_target} ({sz_mb:.1f} MB)...")

        if target_file.stat().st_size == 0:
            print("  Empty file, removing...")
            remove_old_mbox(target_file)
            continue

        try:
            mbox = mailbox.mbox(str(target_file))
        except Exception as e:
            print(f"  Error opening {target_file}: {e}")
            continue

        num_msgs = len(mbox)
        print(f"  Contains {num_msgs:,} messages. Extracting and syncing...")

        db_updates_dict = {}
        db_inserts = []

        t0 = time.time()
        for m_idx in range(num_msgs):
            if m_idx % 2000 == 0 and m_idx > 0:
                elapsed = time.time() - t0
                rate = m_idx / elapsed if elapsed > 0 else 0
                print(f"    Progress: {m_idx:,}/{num_msgs:,} ({rate:.1f} msgs/sec)...")

            try:
                msg = mbox[m_idx]
                raw_bytes = msg.as_bytes()
            except Exception:
                continue

            dt_str = msg.get("Date", "")
            snd = parseaddr(msg.get("From", ""))[1] or "MAILER-DAEMON"
            rec = parseaddr(msg.get("To", ""))[1] or ""
            subj = str(msg.get("Subject") or "")
            msg_id = (msg.get("Message-ID") or "").strip()
            in_reply_to = (msg.get("In-Reply-To") or "").strip()

            acc_folder = resolve_account_folder(rec, snd, rel_target)
            year, month, day, time_str = resolve_date_path(dt_str)

            # Deterministic unique filename
            fp_str = f"{msg_id}_{snd}_{subj}_{dt_str}_{m_idx}".encode("utf-8")
            short_hash = hashlib.sha256(fp_str).hexdigest()[:10]
            mbox_filename = f"msg_{time_str}_{short_hash}.mbox"

            dest_rel_path = Path("MailBoxData") / acc_folder / year / month / day / mbox_filename
            dest_abs_path = BASE_DIR / dest_rel_path

            # Write single-email mbox
            if not dest_abs_path.exists():
                write_single_email_mbox(dest_abs_path, raw_bytes, sender=snd, date_str=dt_str)

            # Check if this email exists in DuckDB (by message_id or id or subject+date)
            new_source_str = str(dest_rel_path)
            email_id = f"{target_file.stem}_{m_idx}"

            # Check existence
            existing = None
            if msg_id:
                existing = con.execute("SELECT id FROM emails WHERE message_id = ? LIMIT 1", [msg_id]).fetchone()
            if not existing and subj and dt_str:
                existing = con.execute("SELECT id FROM emails WHERE subject = ? AND date = ? LIMIT 1", [subj, dt_str]).fetchone()

            if existing:
                db_updates_dict[existing[0]] = (new_source_str, msg_id or None, in_reply_to or None, existing[0])
            else:
                body = get_body_from_msg(msg)
                db_inserts.append((
                    email_id,
                    new_source_str,
                    dt_str,
                    snd,
                    rec,
                    subj,
                    body,
                    [],  # btc_wallets
                    "unclassified",  # category
                    False,  # ai_processed
                    True,   # is_archived
                    False,  # is_suspicious
                    msg_id or None,
                    in_reply_to or None,
                ))

        # Commit updates to DuckDB
        if db_updates_dict:
            con.executemany("""
                UPDATE emails 
                SET mbox_source = ?,
                    message_id = COALESCE(message_id, ?),
                    in_reply_to = COALESCE(in_reply_to, ?),
                    is_archived = TRUE
                WHERE id = ?;
            """, list(db_updates_dict.values()))

        if db_inserts:
            con.executemany("""
                INSERT OR IGNORE INTO emails (
                    id, mbox_source, date, sender, recipient, subject, body,
                    btc_wallets, category, ai_processed, is_archived, is_suspicious,
                    message_id, in_reply_to
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """, db_inserts)

        # Close mbox reader before deleting
        mbox.close()
        del mbox

        # Remove monolithic source file
        remove_old_mbox(target_file)
        print(f"  ✓ Finished {rel_target}. Removed monolithic file from disk.")
        total_migrated += num_msgs

    # Final cleanup of any empty directories in mail/
    for dirpath, dirnames, filenames in os.walk(MAIL_DIR, topdown=False):
        p = Path(dirpath)
        if not any(p.iterdir()):
            try:
                p.rmdir()
            except Exception:
                pass

    con.close()
    print("\n" + "=" * 65)
    print(f"  Migration Complete! Migrated {total_migrated:,} total messages.")
    print("=" * 65)


if __name__ == "__main__":
    main()
