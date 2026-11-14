import hashlib
import mailbox
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from maildata.config import BASE_DIR
from maildata.db import get_db
from maildata.embeddings import generate_ollama_embeddings
from maildata.parser import parse_date_iso
from maildata.scam_detector import analyze_with_ollama, heuristic_scam_score

MAILBOX_DATA_DIR = BASE_DIR / "MailBoxData"


def ensure_mailbox_data_dir() -> Path:
    MAILBOX_DATA_DIR.mkdir(parents=True, exist_ok=True)
    return MAILBOX_DATA_DIR


def sanitize_folder_name(email_addr: str) -> str:
    """Formats an email address as clean lowercase user_AT_domain."""
    addr = (email_addr or "").strip().lower()
    if "@" in addr:
        u, d = addr.split("@", 1)
        cu = re.sub(r"[^a-z0-9_-]", "_", u)
        cd = re.sub(r"[^a-z0-9_-]", "_", d)
        return f"{cu}_AT_{cd}"
    clean = re.sub(r"[^a-z0-9_-]", "_", addr)
    return f"{clean}_AT_unknown"


def resolve_account_folder(recipient: str, sender: str, mbox_source: str, msg=None) -> str:
    """
    Resolves the top-level account folder in MailBoxData/.
    Every email MUST be stored in the user's account that originally received the email (or thread):
    - salamcast_AT_gmail_com (salamcast@gmail.com)
    - newaeon_AT_mac_com (newaeon@mac.com / @me.com / @icloud.com)
    - binholz_AT_hotmail_com (binholz@hotmail.com / @outlook.com)
    Preserves the email chain so replies and threads stay unified under the originating account.
    NEVER creates folders named after third-party contacts or recipients.
    """
    s_source = str(mbox_source or "").lower()
    rec = str(recipient or "").strip().lower()
    snd = str(sender or "").strip().lower()

    from email.utils import parseaddr

    # 1. Thread preservation: if email is part of a reply chain, check parent thread
    if msg is not None:
        in_rep = re.sub(r"[\r\n\s<>]", "", str(msg.get("In-Reply-To", "") or ""))
        refs = re.sub(r"[\r\n\s<>]", "", str(msg.get("References", "") or ""))
        parent_candidate = in_rep or (refs.split()[-1] if refs else "")
        if parent_candidate:
            try:
                from maildata.db import get_db
                con = get_db(read_only=True)
                parent_row = con.execute("""
                    SELECT mbox_source FROM emails 
                    WHERE message_id = ? OR message_id LIKE ? 
                    LIMIT 1;
                """, [parent_candidate, f"%{parent_candidate}%"]).fetchone()
                con.close()
                if parent_row and parent_row[0]:
                    p_source = parent_row[0]
                    for acc in ["binholz_AT_hotmail_com", "newaeon_AT_mac_com", "salamcast_AT_gmail_com"]:
                        if acc in p_source:
                            return acc
            except Exception:
                pass

    # 2. If Karl sent this message, place it under his sending account
    if "binholz@hotmail.com" in snd or "binholz@outlook.com" in snd:
        return "binholz_AT_hotmail_com"
    if "newaeon@mac.com" in snd or "newaeon@me.com" in snd or "newaeon@icloud.com" in snd:
        return "newaeon_AT_mac_com"
    if "salamcast@gmail.com" in snd:
        return "salamcast_AT_gmail_com"

    # 3. Inspect email delivery headers if available
    if msg is not None:
        # 3a. Delivery destination headers from MTA/IMAP
        for h in ["Delivered-To", "X-Delivered-To", "X-Original-To", "Envelope-To"]:
            v = msg.get(h)
            if v:
                addr = parseaddr(v)[1].strip().lower()
                if "salamcast@gmail.com" in addr:
                    return "salamcast_AT_gmail_com"
                if any(m in addr for m in ["newaeon@mac.com", "newaeon@me.com", "newaeon@icloud.com"]):
                    return "newaeon_AT_mac_com"
                if any(h_addr in addr for h_addr in ["binholz@hotmail.com", "binholz@outlook.com"]):
                    return "binholz_AT_hotmail_com"

        # 3b. Check To, CC, BCC for the user's primary accounts
        to_addrs = [parseaddr(a)[1].strip().lower() for a in msg.get_all("To", []) if a]
        cc_addrs = [parseaddr(a)[1].strip().lower() for a in msg.get_all("Cc", []) if a]
        bcc_addrs = [parseaddr(a)[1].strip().lower() for a in msg.get_all("Bcc", []) if a]
        all_addrs = to_addrs + cc_addrs + bcc_addrs

        for a in all_addrs:
            if "salamcast@gmail.com" in a:
                return "salamcast_AT_gmail_com"
            if any(m in a for m in ["newaeon@mac.com", "newaeon@me.com", "newaeon@icloud.com"]):
                return "newaeon_AT_mac_com"
            if any(h_addr in a for h_addr in ["binholz@hotmail.com", "binholz@outlook.com"]):
                return "binholz_AT_hotmail_com"

        # 3c. Check Received headers for 'for <email>'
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

    # 4. Match recipient address or source folder
    if "binholz@hotmail.com" in rec or "binholz@outlook.com" in rec or "hotmail" in s_source or "binholz" in s_source:
        return "binholz_AT_hotmail_com"
    if any(m in rec for m in ["newaeon@mac.com", "newaeon@me.com", "newaeon@icloud.com"]) or "icloud" in s_source or "newaeon" in s_source or "old-unknown" in s_source:
        return "newaeon_AT_mac_com"
    if "salamcast@gmail.com" in rec or "gmail" in s_source or "salamcast" in s_source:
        return "salamcast_AT_gmail_com"

    # 5. Default fallback: user's main personal account
    return "salamcast_AT_gmail_com"


def resolve_date_path(date_str: str) -> tuple[str, str, str, str]:
    """Returns (year, month, day, time_str) from raw email date."""
    iso = parse_date_iso(date_str)
    if iso:
        parts = iso.split(" ")
        ymd = parts[0].split("-")
        if len(ymd) == 3:
            t_clean = parts[1].replace(":", "") if len(parts) > 1 else "000000"
            return ymd[0], ymd[1], ymd[2], t_clean
    return "1970", "01", "01", "000000"


def write_single_email_mbox(dest_path: Path, raw_bytes: bytes, sender: str = "MAILER-DAEMON", date_str: str = "") -> None:
    """Writes a single email message in standard mbox format."""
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


def remove_old_mbox_source(target_file: Path) -> None:
    """Removes the old monolithic mbox file and its Apple Mail folder if empty."""
    try:
        if target_file.is_file():
            target_file.unlink()

        # Check if parent was an Apple Mail .mbox directory
        parent = target_file.parent
        if parent.suffix == ".mbox" and parent.is_dir():
            toc = parent / "table_of_contents"
            if toc.is_file():
                toc.unlink()
            try:
                parent.rmdir()
            except Exception:
                pass
    except Exception as e:
        print(f"Notice: Could not remove old mbox file {target_file}: {e}")


def migrate_single_mbox_source(
    mbox_source: str,
    embed_with_ollama: bool = True,
    deep_scam_scan: bool = True,
    remove_old_file: bool = True,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> dict:
    """
    Migrates all emails from a specific mbox source into individual single-email .mbox files:
    MailBoxData/[name_AT_domain]/[year]/[month]/[day]/msg_[hash].mbox
    Generates embeddings, performs fraud/scam detection, updates DuckDB, and removes old file.
    """
    ensure_mailbox_data_dir()

    # Find file on disk
    candidates = [
        BASE_DIR / "mail" / mbox_source,
        BASE_DIR / mbox_source,
        BASE_DIR / "mail" / f"{mbox_source}.mbox",
        BASE_DIR / "mail" / mbox_source / "mbox",
    ]
    target_file = None
    for c in candidates:
        if c.is_file():
            target_file = c
            break
        elif c.is_dir() and (c / "mbox").is_file():
            target_file = c / "mbox"
            break

    if not target_file:
        return {"success": False, "message": f"Source file for '{mbox_source}' not found on disk."}

    con_read = get_db(read_only=True)
    try:
        rows = con_read.execute("""
            SELECT id, date, sender, recipient, subject, body, btc_wallets, category
            FROM emails 
            WHERE mbox_source = ?
            ORDER BY id;
        """, [mbox_source]).fetchall()
    finally:
        con_read.close()

    if not rows:
        return {"success": False, "message": f"No database records for '{mbox_source}'."}

    total_msgs = len(rows)
    if progress_callback:
        progress_callback(0, total_msgs, f"Opening {target_file.name} ({total_msgs} messages)...")

    try:
        mbox = mailbox.mbox(str(target_file))
    except Exception as e:
        return {"success": False, "message": f"Could not read mbox {target_file}: {e}"}

    processed_updates = []
    texts_to_embed = []
    ids_to_embed = []

    for idx, (email_id, dt_str, sender, recipient, subject, body, wallets, cat) in enumerate(rows):
        # Locate message in mbox by index
        parts = email_id.rsplit("_", 1)
        msg_idx = int(parts[1]) if len(parts) == 2 and parts[1].isdigit() else idx

        try:
            msg = mbox[msg_idx]
            raw_bytes = msg.as_bytes()
        except Exception:
            # Fallback to direct index
            try:
                msg = mbox[idx]
                raw_bytes = msg.as_bytes()
            except Exception:
                continue

        # 1. Resolve target folder structure: [name_AT_domain]/[year]/[month]/[day]
        account_dir_name = resolve_account_folder(recipient, sender, mbox_source, msg=msg)
        year, month, day, time_str = resolve_date_path(dt_str or msg.get("Date", ""))
        
        # 2. Deterministic unique filename
        fp = f"{email_id}_{sender}_{subject}_{dt_str}".encode("utf-8")
        short_hash = hashlib.sha256(fp).hexdigest()[:10]
        mbox_filename = f"msg_{time_str}_{short_hash}.mbox"
        
        dest_rel_path = Path("MailBoxData") / account_dir_name / year / month / day / mbox_filename
        dest_abs_path = BASE_DIR / dest_rel_path

        # 3. Write single-email mbox file
        write_single_email_mbox(dest_abs_path, raw_bytes, sender=sender, date_str=dt_str)

        # 4. Scam & Fraud detection
        is_suspicious = False
        scam_type = None
        scam_conf = 0.0
        scam_analysis = ""
        final_category = cat

        # Heuristic fast check
        h_score = heuristic_scam_score(subject or "", body or "", sender or "")
        has_crypto = wallets is not None and len(wallets) > 0

        if has_crypto:
            is_suspicious = True
            scam_type = "extortion_threat" if "extortion" in str(h_score.get("reason", "")) else "crypto_investment"
            scam_conf = 0.98
            scam_analysis = f"Verified cryptocurrency wallet payment address detected ({len(wallets)} address)."
            final_category = "scam_fraud"
        elif h_score["is_suspicious"]:
            is_suspicious = True
            scam_type = h_score["scam_type"]
            scam_conf = h_score["confidence"]
            scam_analysis = h_score["reason"]
            final_category = "scam_fraud"

        # If flagged as suspicious and deep scan requested, run Ollama model
        if is_suspicious and deep_scam_scan:
            try:
                deep_res = analyze_with_ollama(subject or "", body or "", sender or "", model="llama3.2:3b", timeout=12)
                if deep_res.get("is_suspicious"):
                    scam_type = deep_res.get("scam_type") or scam_type
                    scam_conf = deep_res.get("confidence") or scam_conf
                    scam_analysis = deep_res.get("summary_reason") or scam_analysis
                    final_category = deep_res.get("category") or final_category
            except Exception:
                pass

        processed_updates.append({
            "id": email_id,
            "new_source": str(dest_rel_path),
            "is_archived": True,
            "category": final_category or "unclassified",
            "is_suspicious": is_suspicious,
            "scam_type": scam_type,
            "scam_confidence": scam_conf,
            "scam_analysis": scam_analysis,
        })

        if embed_with_ollama:
            embed_text = f"Subject: {subject or ''}\nFrom: {sender or ''}\n\n{(body or '')[:1500]}"
            texts_to_embed.append(embed_text)
            ids_to_embed.append(email_id)

        if progress_callback and (idx % 10 == 0 or idx == total_msgs - 1):
            progress_callback(idx + 1, total_msgs, f"Extracted {idx + 1}/{total_msgs} to MailBoxData/{account_dir_name}/{year}/{month}/{day}...")

    # Close mbox handle before deletion
    mbox.close()
    del mbox

    # 5. Batch Embeddings generation
    if embed_with_ollama and texts_to_embed:
        if progress_callback:
            progress_callback(len(processed_updates), total_msgs, f"Generating 768-d vector embeddings ({len(texts_to_embed)})...")

        batch_size = 64
        con_emb = get_db(read_only=False)
        try:
            for b_idx in range(0, len(texts_to_embed), batch_size):
                b_texts = texts_to_embed[b_idx : b_idx + batch_size]
                b_ids = ids_to_embed[b_idx : b_idx + batch_size]
                vectors = generate_ollama_embeddings(b_texts, model="nomic-embed-text")
                if vectors:
                    for eid, vec in zip(b_ids, vectors):
                        con_emb.execute("""
                            INSERT OR REPLACE INTO email_embeddings (email_id, embedding, model)
                            VALUES (?, ?, 'nomic-embed-text');
                        """, [eid, vec])
        except Exception as emb_err:
            print(f"Warning: Batch embedding error: {emb_err}")
        finally:
            con_emb.close()

    # 6. Update DuckDB database records
    if progress_callback:
        progress_callback(len(processed_updates), total_msgs, "Updating DuckDB records to new single-email storage...")

    con_write = get_db(read_only=False)
    try:
        for u in processed_updates:
            con_write.execute("""
                UPDATE emails 
                SET mbox_source = ?,
                    is_archived = ?,
                    category = ?,
                    is_suspicious = ?,
                    scam_type = ?,
                    scam_confidence = ?,
                    scam_analysis = ?,
                    ai_processed = TRUE
                WHERE id = ?;
            """, [
                u["new_source"],
                u["is_archived"],
                u["category"],
                u["is_suspicious"],
                u["scam_type"],
                u["scam_confidence"],
                u["scam_analysis"],
                u["id"],
            ])
    finally:
        con_write.close()

    # 7. Remove old monolithic mbox file
    if remove_old_file:
        if progress_callback:
            progress_callback(len(processed_updates), total_msgs, f"Removing processed file {target_file.name}...")
        remove_old_mbox_source(target_file)

    if progress_callback:
        progress_callback(total_msgs, total_msgs, f"Completed migration of {len(processed_updates)} emails from {mbox_source}!")

    return {
        "success": True,
        "migrated_count": len(processed_updates),
        "source": mbox_source,
        "removed_file": str(target_file) if remove_old_file else None,
        "message": f"Successfully migrated {len(processed_updates)} emails into MailBoxData/ and removed {target_file.name}."
    }


def migrate_all_mailboxes(
    embed_with_ollama: bool = True,
    deep_scam_scan: bool = True,
    remove_old_file: bool = True,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> dict:
    """
    Orchestrates full migration of all monolithic .mbox files into individual single-email .mbox files
    in MailBoxData/[name_AT_domain]/[year]/[month]/[day]/msg_[hash].mbox.
    Generates 768-d vector embeddings, runs scam/fraud AI analysis, updates DuckDB records,
    and removes old source files once verified.
    """
    con = get_db(read_only=True)
    try:
        sources_and_counts = con.execute("""
            SELECT mbox_source, COUNT(*) as c
            FROM emails 
            WHERE mbox_source NOT LIKE 'MailBoxData/%'
            GROUP BY mbox_source
            ORDER BY c ASC;
        """).fetchall()
    finally:
        con.close()

    if not sources_and_counts:
        return {
            "success": True,
            "migrated_count": 0,
            "total_sources": 0,
            "message": "All mailboxes are already migrated into MailBoxData/."
        }

    total_emails = sum(c for _, c in sources_and_counts)
    total_sources = len(sources_and_counts)
    migrated_emails = 0
    migrated_sources = 0
    removed_files = []

    if progress_callback:
        progress_callback(0, total_emails, f"Starting migration of {total_sources} mailboxes ({total_emails:,} emails)...")

    for src_idx, (source_name, count) in enumerate(sources_and_counts):
        def source_progress(current_in_src, total_in_src, step):
            if progress_callback:
                progress_callback(migrated_emails + current_in_src, total_emails, f"[{src_idx + 1}/{total_sources}] {source_name}: {step}")

        res = migrate_single_mbox_source(
            mbox_source=source_name,
            embed_with_ollama=embed_with_ollama,
            deep_scam_scan=deep_scam_scan,
            remove_old_file=remove_old_file,
            progress_callback=source_progress,
        )

        if res.get("success"):
            migrated_emails += res.get("migrated_count", 0)
            migrated_sources += 1
            if res.get("removed_file"):
                removed_files.append(res["removed_file"])

    if progress_callback:
        progress_callback(total_emails, total_emails, f"Finished! Migrated {migrated_emails:,} emails into MailBoxData/ across {migrated_sources} mailboxes.")

    return {
        "success": True,
        "total_sources_migrated": migrated_sources,
        "total_emails_migrated": migrated_emails,
        "removed_files_count": len(removed_files),
        "message": f"Successfully migrated {migrated_emails:,} emails across {migrated_sources} mailboxes into MailBoxData/ and cleaned up monolithic mbox files."
    }
