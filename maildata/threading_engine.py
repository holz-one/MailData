"""
Email Chain Threading & Repeated Text Cleanup Engine for MailData.

Responsibilities:
1. Strips repeated/quoted text from email replies (clean_email_body).
2. Normalizes subjects (stripping Re:, Fwd:, etc.) to correlate conversational exchanges.
3. Maps RFC Message-ID and In-Reply-To/References hierarchies into unified thread_id groups.
4. Computes thread_depth (0 = root message, 1 = first reply, 2 = reply-to-reply...).
5. Links new mail to its conversation and provides retrieval APIs for the web UI.
"""

import re
import hashlib
from datetime import datetime, timedelta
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


SUBJECT_DAYS = 183
_REPLY_PREFIX = re.compile(r"^\s*(?:\[[^\]]*\]\s*)?(?:re|fwd?|fw|aw|sv|vs|ref|antw|tr|wg)\s*:", re.IGNORECASE)


def _clean_id(value) -> str:
    return re.sub(r"[\s<>]", "", str(value or ""))


def _thread_key(message_id: str) -> str:
    """The id of the conversation that this message started. The same one if the message itself arrives later, or never."""
    return f"th_{hashlib.sha256(message_id.encode('utf-8', 'replace')).hexdigest()[:16]}"


def _addresses(*values) -> set:
    return {a.strip().lower() for a in (parseaddr(v or "")[1] for v in values) if "@" in a}


def link_threads(con, everything: bool = False, dry_run: bool = False) -> dict:
    """
    Puts every email that is not in a conversation yet into one. Conversations that exist keep their id and
    their emails, so summaries and links to them stay valid.

    An email joins the conversation of the message it answers (In-Reply-To, then References, the nearest first),
    or of one that answers it. Without those headers, a "Re:" or "Fwd:" joins an earlier email with the same
    subject, from the half year before, that shares a person with it. Mail that only has the same subject, as
    alerts and ads do, is not joined.

    everything: link all mail again by these rules, as older versions did join all mail with the same subject.
    dry_run: change nothing, and return what would change.
    """
    from maildata.categories import own_addresses
    from maildata.db import update_rows

    new, last_id = {}, ""
    while page := con.execute("""
            SELECT id, date, sender, recipient, subject, message_id, in_reply_to, reference_ids,
                   CASE WHEN clean_body IS NULL THEN body END
                   , thread_id, coalesce(thread_depth, 0)
            FROM emails WHERE (? OR thread_id IS NULL OR thread_id NOT LIKE 'th\\_%' ESCAPE '\\') AND id > ? ORDER BY id LIMIT 5000
            """, [everything, last_id]).fetchall():
        for eid, date, sender, recipient, subject, message_id, reply_to, references, body, thread, depth in page:
            mid = _clean_id(message_id) or generate_fallback_message_id(sender or "", date or "", subject or "", body or "")
            references = [r for r in (_clean_id(x) for x in references or []) if r and r != mid]
            answers = list(dict.fromkeys(r for r in (_clean_id(reply_to), *reversed(references)) if r and r != mid))
            new[eid] = {"id": eid, "date": date or "", "subject": subject or "", "mid": mid, "reply_to": _clean_id(reply_to),
                        "answers": answers, "oldest": (references or answers or [mid])[0], "body": body,
                        "people": (sender, recipient), "before": (thread, depth)}
        last_id = page[-1][0]
    if not new:
        return {"linked": 0, "replies": 0, "conversations": 0}

    by_mid: dict = {}
    for item in sorted(new.values(), key=lambda i: (i["date"], i["id"])):
        by_mid.setdefault(item["mid"], item["id"])

    def linked(column: str, ids) -> dict:
        """{Message-ID in this column: (thread, depth)} of emails that are in a conversation"""
        found, ids = {}, [] if everything else sorted(set(ids))
        for n in range(0, len(ids), 500):
            part = [x for i in ids[n:n + 500] for x in (i, f"<{i}>")]
            for mid, thread, depth in con.execute(
                    f"SELECT {column}, thread_id, coalesce(thread_depth, 0) FROM emails WHERE {column} IN ({','.join('?' * len(part))}) "
                    "AND thread_id LIKE 'th\\_%' ESCAPE '\\' ORDER BY thread_depth DESC, id DESC", part).fetchall():
                found[_clean_id(mid)] = (thread, depth)
        return found

    stored = linked("message_id", [m for i in new.values() for m in (i["mid"], *i["answers"])])
    answered = linked("in_reply_to", by_mid)
    own = own_addresses()
    done: dict = {}

    def subject_rows(item, subject: str, oldest: str) -> list:
        """(id, date, subject, sender, recipient, thread, depth) of earlier emails with this in their subject, the latest first"""
        sql = "SELECT id, date, subject, sender, recipient, thread_id, coalesce(thread_depth, 0) FROM emails "
        if len(new) < 100:
            return con.execute(sql + "WHERE contains(lower(subject), ?) AND date < ? AND date >= ? ORDER BY date DESC LIMIT 200",
                               [subject, item["date"], oldest]).fetchall()
        if not by_subject:  # many to link: all subjects are read once
            for row in con.execute(sql + "WHERE subject <> '' ORDER BY date DESC").fetchall():
                by_subject.setdefault(normalize_subject(row[2]), []).append(row)
        return [r for r in by_subject.get(subject, []) if oldest <= (r[1] or "") < item["date"]]

    by_subject: dict = {}

    def same_subject(item) -> Optional[tuple]:
        """(thread, depth) or the id of a new email, for a reply without headers"""
        subject = normalize_subject(item["subject"])
        people = _addresses(*item["people"]) - own
        if not _REPLY_PREFIX.match(item["subject"]) or len(subject) < 3 or subject == "no_subject" or not people:
            return None
        try:
            oldest = (datetime.fromisoformat(item["date"][:19]) - timedelta(days=SUBJECT_DAYS)).isoformat(" ")
        except ValueError:
            return None
        best = None
        for eid, date, text, sender, recipient, thread, depth in subject_rows(item, subject, oldest):
            if eid != item["id"] and normalize_subject(text) == subject and people & _addresses(sender, recipient):
                best = (eid, None, None) if eid in new else (None, thread, depth)
                break
        return best

    def place(eid: str, above: tuple = ()) -> tuple:
        if eid in done:
            return done[eid]
        item, result = new[eid], None
        for mid in item["answers"]:
            if mid in stored:
                result = (stored[mid][0], stored[mid][1] + 1)
            elif by_mid.get(mid) and by_mid[mid] != eid and by_mid[mid] not in above and len(above) < 400:
                thread, depth = place(by_mid[mid], (*above, eid))
                result = (thread, depth + 1)
            if result:
                break
        if not result and item["mid"] in stored:  # the same message in another account
            result = stored[item["mid"]]
        if not result and item["mid"] in answered:
            result = (answered[item["mid"]][0], 0)
        if not result and by_mid[item["mid"]] != eid and by_mid[item["mid"]] not in above:
            result = place(by_mid[item["mid"]], (*above, eid))
        if not result and not item["answers"] and (match := same_subject(item)):
            if match[0] is None:
                result = (match[1], match[2] + 1)
            elif match[0] not in above:
                thread, depth = place(match[0], (*above, eid))
                result = (thread, depth + 1)
        if not result:
            result = (_thread_key(item["oldest"]), len(item["answers"]))
        done[eid] = (result[0], min(result[1], 50))
        return done[eid]

    for item in sorted(new.values(), key=lambda i: (i["date"], i["id"])):
        place(item["id"])
    if everything:  # a conversation with the same emails as before keeps its id, and so its summary
        was, now = {}, {}
        for eid, item in new.items():
            was.setdefault(item["before"][0], set()).add(eid)
            now.setdefault(done[eid][0], set()).add(eid)
        for members in now.values():
            old = new[next(iter(members))]["before"][0]
            if (old or "").startswith("th_") and was[old] == members:
                done.update({eid: (old, done[eid][1]) for eid in members})
    moved = [eid for eid, item in new.items() if done[eid] != item["before"]]
    if not dry_run:
        update_rows(con, "emails", [{
            "id": eid, "thread_id": done[eid][0], "thread_depth": done[eid][1],
            "message_id": new[eid]["mid"], "in_reply_to": new[eid]["reply_to"] or None,
        } for eid in moved])
        update_rows(con, "emails", [
            {"id": eid, "clean_body": clean_email_body(item["body"])[0]} for eid, item in new.items() if item["body"] is not None])
    return {"linked": len(moved), "replies": sum(1 for _, depth in done.values() if depth), "conversations": len({t for t, _ in done.values()})}


def build_and_sync_threads(progress_callback=None) -> dict:
    """Links all mail that is not in a conversation yet (see link_threads) and counts the conversations."""
    from maildata.db import get_db, init_db

    init_db()
    con = get_db(read_only=False)
    try:
        if progress_callback:
            progress_callback(0, 0, "Linking new mail to its conversations...")
        linked = link_threads(con)
        total, threads, replies, deepest = con.execute("""
            SELECT count(*), count(DISTINCT thread_id), count(*) FILTER (thread_depth > 0), coalesce(max(thread_depth), 0) FROM emails
        """).fetchone()
        if progress_callback:
            progress_callback(linked["linked"], linked["linked"], f"Linked {linked['linked']:,} emails. There are {threads:,} conversations.")
        return {"success": True, "total_emails_processed": linked["linked"], "total_emails": total, "total_threads": threads,
                "total_replies_linked": replies, "max_chain_depth": deepest}
    finally:
        con.close()


def get_conversation_thread(thread_id: str) -> list[dict]:
    """
    Retrieves all emails belonging to the same conversation thread,
    ordered chronologically with clean bodies and parent-reply depth.
    """
    if not thread_id:
        return []

    from maildata.categories import categories_of
    from maildata.db import get_db
    from maildata.mail_text import attachment_text

    con = get_db(read_only=True)
    try:
        rows = con.execute("""
            SELECT id, mbox_source, date, sender, recipient, subject, 
                   COALESCE(clean_body, body) as display_body, body as raw_body,
                   thread_id, thread_depth, message_id, in_reply_to, is_suspicious, scam_type, category
            FROM emails
            WHERE thread_id = ?
            ORDER BY date ASC, thread_depth ASC, id;
        """, [thread_id]).fetchall()

        cols = [
            "id", "mbox_source", "date", "sender", "recipient", "subject",
            "display_body", "raw_body", "thread_id", "thread_depth",
            "message_id", "in_reply_to", "is_suspicious", "scam_type", "category"
        ]
        messages = [dict(zip(cols, r)) for r in rows]
        groups = categories_of([m["id"] for m in messages], con)
        files = attachment_text(con, [m["id"] for m in messages])
        for m in messages:
            m["categories"] = groups.get(m["id"], [])
            m["attachment_text"] = files.get(m["id"], "")
        return messages
    finally:
        con.close()
