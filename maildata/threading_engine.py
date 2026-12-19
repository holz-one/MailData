"""
Email Chain Threading & Repeated Text Cleanup Engine for MailData.

Responsibilities:
1. Strips repeated/quoted text from email replies (clean_email_body).
2. Normalizes subjects (stripping Re:, Fwd:, etc.) to correlate conversational exchanges.
3. Maps RFC Message-ID and In-Reply-To/References hierarchies into unified thread_id groups.
4. Computes thread_depth (0 = root message, 1 = first reply, 2 = reply-to-reply...).
5. Links conversation chains in DuckDB and provides retrieval APIs for the web UI.
"""

import re
import hashlib
from typing import Optional
from email.utils import parseaddr
import duckdb


# Common email quotation header regexes
QUOTE_HEADER_PATTERNS = [
    re.compile(r"(?m)^On\s+.+?\s+wrote:\s*$", re.IGNORECASE),
    re.compile(r"(?m)^-{3,}\s*Original Message\s*-{3,}", re.IGNORECASE),
    re.compile(r"(?m)^-{3,}\s*Forwarded message\s*-{3,}", re.IGNORECASE),
    re.compile(r"(?m)^From:\s+.+?\nSent:\s+.+?\nTo:\s+.+?\nSubject:\s+.+?", re.IGNORECASE),
    re.compile(r"(?m)^From:\s+.+?\nDate:\s+.+?\nSubject:\s+.+?", re.IGNORECASE),
    re.compile(r"(?m)^_{10,}\s*$"),
    re.compile(r"(?m)^Begin forwarded message:\s*$", re.IGNORECASE),
]

# Signature / footer markers to strip from clean body
SIG_PATTERNS = [
    re.compile(r"(?m)^--\s*$", re.IGNORECASE),
    re.compile(r"(?m)^Sent from my (?:iPhone|iPad|Galaxy|phone).*?$", re.IGNORECASE),
    re.compile(r"(?m)^Get Outlook for (?:iOS|Android).*?$", re.IGNORECASE),
]


_MARKDOWN_LINK = re.compile(r"!?\[([^\]\n]*)\]\((?:[^()\s]|\([^()\s]*\))+\)")


def clean_email_body(raw_body: str) -> tuple[str, str]:
    """
    Strips repeated quoted text and forwarded thread history from the raw body.
    Returns (clean_body, quoted_history).
    """
    if not raw_body or not isinstance(raw_body, str):
        return "", ""

    body = raw_body.replace("\r\n", "\n").replace("\r", "\n")
    # Markdown links and pictures as their text: long tracking addresses would crowd out the words
    body = _MARKDOWN_LINK.sub(lambda m: m.group(1), body)
    clean = body
    quoted = ""

    # 1. Check for standard quote introduction lines
    for pat in QUOTE_HEADER_PATTERNS:
        m = pat.search(clean)
        if m:
            quoted = clean[m.start():].strip()
            clean = clean[:m.start()].strip()
            break

    # 2. Check for trailing quote blocks (lines starting with > or |)
    lines = clean.splitlines()
    non_quote_lines = []
    trailing_quotes = []
    in_trailing = True

    for line in reversed(lines):
        s_line = line.strip()
        if in_trailing and (s_line.startswith(">") or s_line.startswith("&gt;") or s_line.startswith("|")):
            trailing_quotes.insert(0, line)
        else:
            in_trailing = False
            non_quote_lines.insert(0, line)

    if trailing_quotes:
        clean = "\n".join(non_quote_lines).strip()
        quoted_part = "\n".join(trailing_quotes)
        quoted = quoted_part + ("\n\n" + quoted if quoted else "")

    # 3. Strip trailing email client signatures from clean body
    for sig_pat in SIG_PATTERNS:
        m = sig_pat.search(clean)
        if m:
            clean = clean[:m.start()].strip()

    return clean, quoted


def normalize_subject(subject: str) -> str:
    """
    Strips 'Re:', 'Fwd:', 'Aw:', bracketed tags, and collapses spaces.
    e.g. 'Re: [Showtech] Work Schedule Friday' -> 'work schedule friday'
    """
    if not subject or not isinstance(subject, str):
        return "no_subject"

    s = subject.strip()
    # Repeatedly strip prefixes
    prefix_pat = re.compile(r"^(?:re|fwd|fw|aw|sv|vs|ref|antw)\s*:\s*", re.IGNORECASE)
    while True:
        sub_s = prefix_pat.sub("", s).strip()
        if sub_s == s:
            break
        s = sub_s

    # Strip bracketed tags e.g. [Tag] or (EXTERNAL)
    s = re.sub(r"\[.*?\]|\(.*?\)", "", s).strip()
    # Normalize whitespace
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s or "no_subject"


def generate_fallback_message_id(sender: str, date_str: str, subject: str, body_snippet: str = "") -> str:
    """Generates a deterministic surrogate message_id if the header is missing."""
    seed = f"{sender}|{date_str}|{subject}|{body_snippet[:80]}".encode("utf-8")
    return f"gen_{hashlib.sha256(seed).hexdigest()[:24]}@maildata.local"


def build_and_sync_threads(progress_callback=None) -> dict:
    """
    Scans all emails in DuckDB, computes thread_id and thread_depth,
    strips repeated quoted text, and updates the database.
    """
    from maildata.db import get_db, update_rows

    con = get_db(read_only=False)
    try:
        # Fetch all emails
        # In pages, because the bodies of a whole mailbox are too much for one answer from a shared database
        rows, last_id = [], ""
        while page := con.execute("""
            SELECT id, date, sender, recipient, subject, body, message_id, in_reply_to, mbox_source
            FROM emails
            WHERE id > ?
            ORDER BY id
            LIMIT 5000;
        """, [last_id]).fetchall():
            rows.extend(page)
            last_id = page[-1][0]
        rows.sort(key=lambda r: (r[1] is None, r[1] or "", r[0]))  # by date, undated last

        total = len(rows)
        if progress_callback:
            progress_callback(0, total, "Analyzing email chains and conversation threads...")

        # 1. Build lookup tables
        msg_id_to_id = {}
        email_items = []

        for r in rows:
            eid, dt, snd, rec, subj, body, msg_id, in_rep, source = r
            raw_mid = str(msg_id or "").strip()
            clean_msg_id = re.sub(r"[\r\n\s<>]", "", raw_mid)
            if not clean_msg_id:
                clean_msg_id = generate_fallback_message_id(snd or "", dt or "", subj or "", body or "")

            msg_id_to_id[clean_msg_id] = eid
            msg_id_to_id[f"<{clean_msg_id}>"] = eid
            if raw_mid:
                msg_id_to_id[raw_mid] = eid

            raw_in_rep = str(in_rep or "").strip()
            clean_in_rep = re.sub(r"[\r\n\s<>]", "", raw_in_rep)

            email_items.append({
                "id": eid,
                "date": dt or "",
                "sender": snd or "",
                "recipient": rec or "",
                "subject": subj or "",
                "body": body or "",
                "message_id": clean_msg_id,
                "in_reply_to": clean_in_rep,
                "raw_in_reply_to": raw_in_rep,
                "norm_subj": normalize_subject(subj or ""),
                "source": source or "",
            })

        # 2. Build thread clusters
        # Group by In-Reply-To parent linkage first
        parent_map = {}  # child_eid -> parent_eid
        for item in email_items:
            clean_in_rep = item["in_reply_to"]
            raw_in_rep = item["raw_in_reply_to"]
            parent_eid = None

            if clean_in_rep and clean_in_rep in msg_id_to_id:
                parent_eid = msg_id_to_id[clean_in_rep]
            elif raw_in_rep and raw_in_rep in msg_id_to_id:
                parent_eid = msg_id_to_id[raw_in_rep]

            if parent_eid and parent_eid != item["id"]:
                parent_map[item["id"]] = parent_eid

        # Fallback grouping by normalized subject for non-empty subjects
        subject_buckets = {}
        for item in email_items:
            norm = item["norm_subj"]
            if norm and norm != "no_subject" and len(norm) > 4:
                if norm not in subject_buckets:
                    subject_buckets[norm] = []
                subject_buckets[norm].append(item)

        for norm, bucket in subject_buckets.items():
            if len(bucket) > 1:
                # Chronologically sorted
                earliest = bucket[0]
                for candidate in bucket[1:]:
                    if candidate["id"] not in parent_map:
                        parent_map[candidate["id"]] = earliest["id"]

        # 3. Find root for each email and compute thread_depth
        def find_root_and_depth(eid: str) -> tuple[str, int]:
            curr = eid
            depth = 0
            visited = set()
            while curr in parent_map and parent_map[curr] not in visited and depth < 50:
                visited.add(curr)
                curr = parent_map[curr]
                depth += 1
            return curr, depth

        # 4. Prepare database updates
        updates = []
        for idx, item in enumerate(email_items):
            root_eid, depth = find_root_and_depth(item["id"])
            thread_id = f"th_{hashlib.sha256(root_eid.encode('utf-8')).hexdigest()[:16]}"
            clean_body, _ = clean_email_body(item["body"])

            updates.append({
                "id": item["id"],
                "message_id": item["message_id"],
                "in_reply_to": item["in_reply_to"] or None,
                "thread_id": thread_id,
                "clean_body": clean_body,
                "thread_depth": depth,
            })

            if progress_callback and idx % 5000 == 0:
                progress_callback(idx, total, f"Linked {idx:,}/{total:,} conversation messages...")

        # 5. Commit to DuckDB in batches
        if progress_callback:
            progress_callback(total, total, "Writing linked email chains to DuckDB...")

        update_rows(con, "emails", updates)

        # Thread statistics
        thread_counts = con.execute("""
            SELECT 
                COUNT(DISTINCT thread_id) as total_threads,
                COUNT(CASE WHEN thread_depth > 0 THEN 1 END) as total_replies,
                MAX(thread_depth) as max_thread_depth
            FROM emails;
        """).fetchone()

        result = {
            "success": True,
            "total_emails_processed": total,
            "total_threads": thread_counts[0] if thread_counts else 0,
            "total_replies_linked": thread_counts[1] if thread_counts else 0,
            "max_chain_depth": thread_counts[2] if thread_counts else 0,
        }

        if progress_callback:
            progress_callback(total, total, f"Done! Linked {result['total_replies_linked']:,} replies across {result['total_threads']:,} conversation threads.")

        return result
    finally:
        con.close()


def get_conversation_thread(thread_id: str) -> list[dict]:
    """
    Retrieves all emails belonging to the same conversation thread,
    ordered chronologically with clean bodies and parent-reply depth.
    """
    if not thread_id:
        return []

    from maildata.db import get_db

    con = get_db(read_only=False)
    try:
        rows = con.execute("""
            SELECT id, mbox_source, date, sender, recipient, subject, 
                   COALESCE(clean_body, body) as display_body, body as raw_body,
                   thread_id, thread_depth, message_id, in_reply_to, is_suspicious, scam_type
            FROM emails
            WHERE thread_id = ?
            ORDER BY date ASC, thread_depth ASC;
        """, [thread_id]).fetchall()

        cols = [
            "id", "mbox_source", "date", "sender", "recipient", "subject",
            "display_body", "raw_body", "thread_id", "thread_depth",
            "message_id", "in_reply_to", "is_suspicious", "scam_type"
        ]
        return [dict(zip(cols, r)) for r in rows]
    finally:
        con.close()
