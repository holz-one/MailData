import re
import json
import requests
from typing import Optional
from maildata.config import OLLAMA_HOST

SCAM_CATEGORIES = [
    "extortion_threat",
    "job_offer",
    "advance_fee_419",
    "romance_dating",
    "phishing_credential",
    "crypto_investment",
    "tech_support",
    "impersonation",
    "lottery_prize",
]

# Precise compound regex patterns for heuristic pre-scoring
# Requires conjunctions (e.g. blackmail + bitcoin demand, not just the isolated word 'webcam' or 'bomb')
THREAT_KEYWORDS = re.compile(
    r"(recorded you.*(?:webcam|masturbating|dirty video)|compromised your (?:device|password).*pay (?:me|in bitcoin)|"
    r"extortion.*(?:bitcoin|btc|wallet)|pay me in bitcoin|assassination contract on you|hitman hired to kill you)",
    re.IGNORECASE | re.DOTALL,
)
JOB_SCAM_KEYWORDS = re.compile(
    r"(remote data entry.*(?:send check|cashier check|processing fee)|shortlisted for interview.*(?:fee via bitcoin|gift card payment)|"
    r"home office equipment.*send (?:check|cheque)|mystery shopper.*deposit check)",
    re.IGNORECASE | re.DOTALL,
)
ADVANCE_FEE_KEYWORDS = re.compile(
    r"(unclaimed (?:inheritance|funds).*(?:\$[0-9]+ million|consignment box)|"
    r"diplomatic (?:delivery|consignment).*(?:cash box|overseas funds)|"
    r"transfer \$[0-9]+ million.*(?:next of kin|confidential proposal))",
    re.IGNORECASE | re.DOTALL,
)
ROMANCE_KEYWORDS = re.compile(
    r"(deployed in (?:syria|yemen|peacekeeper).*(?:gift card|steam card|money gram|western union)|"
    r"widowed engineer.*(?:send (?:steam|apple) gift card|wire transfer for medical))",
    re.IGNORECASE | re.DOTALL,
)
TECH_SUPPORT_KEYWORDS = re.compile(
    r"(geek squad.*renewal.*(?:call toll-free|call \+1-[0-9]{3}|call [0-9]{3})|mcafee.*order.*call\s+\+?1-[0-9]{3}|"
    r"norton.*invoice.*call\s+\+?1-[0-9]{3}|refund of \$[0-9]{3,}.*call\s+\+?1-[0-9]{3})",
    re.IGNORECASE | re.DOTALL,
)
PHISHING_KEYWORDS = re.compile(
    r"(account (?:suspended|locked|deactivated|temporarily blocked).*(?:verify your identity|confirm your account|log in immediately|restore access)|"
    r"unauthorized (?:login|sign-in|activity).*(?:click here to secure|verify now|reset password)|"
    r"password (?:expires|expired).*(?:keep current password|renew now))",
    re.IGNORECASE | re.DOTALL,
)


def extract_ocr_from_email_attachments(raw_msg, max_images: int = 2) -> str:
    """Extracts text from attached images via OCR to uncover image-only scams and fake invoices."""
    if not raw_msg:
        return ""
    try:
        from maildata.security import ocr_image_attachment
        found_texts = []
        count = 0
        for part in raw_msg.walk():
            ctype = part.get_content_type().lower()
            fname = str(part.get_filename() or "").lower()
            if ctype.startswith("image/") or fname.endswith((".png", ".jpg", ".jpeg", ".webp")):
                payload = part.get_payload(decode=True)
                if payload and len(payload) > 500:
                    text = ocr_image_attachment(payload)
                    if text and len(text.strip()) > 15:
                        found_texts.append(f"[Image Attachment Text ({fname or 'image'})]:\n{text}")
                        count += 1
                        if count >= max_images:
                            break
        return "\n\n".join(found_texts)
    except Exception:
        return ""

_WHITELIST_CACHE = None
_WHITELIST_CACHE_TIME = 0.0


def get_cached_whitelist() -> list[dict]:
    global _WHITELIST_CACHE, _WHITELIST_CACHE_TIME
    import time
    now = time.time()
    if _WHITELIST_CACHE is None or (now - _WHITELIST_CACHE_TIME) > 60:
        try:
            from maildata.db import get_whitelist
            _WHITELIST_CACHE = get_whitelist()
            _WHITELIST_CACHE_TIME = now
        except Exception:
            return []
    return _WHITELIST_CACHE


def heuristic_scam_score(subject: str, body: str, sender: str = "") -> dict:
    """
    Fast regex pre-screener that flags obvious extortion, 419, job, and tech support scams
    using compound patterns without generating false positives on legal or news correspondence.
    """
    # 1. Whitelist check
    try:
        from maildata.db import is_sender_whitelisted
        whitelisted, rule = is_sender_whitelisted(sender, get_cached_whitelist())
        if whitelisted:
            return {
                "is_suspicious": False,
                "scam_type": None,
                "confidence": 0.0,
                "reason": f"Whitelisted by rule '{rule.get('pattern', '')}' ({rule.get('notes', '')})",
                "whitelisted_category": rule.get("category", "work"),
            }
    except Exception:
        pass

    text = f"{subject}\n{body}"
    detected_type = None
    reason = None
    confidence = 0.0

    if THREAT_KEYWORDS.search(text):
        detected_type = "extortion_threat"
        reason = "Detected blackmail, webcam recording, or extortion payment demand keywords."
        confidence = 0.95
    elif JOB_SCAM_KEYWORDS.search(text):
        detected_type = "job_offer"
        reason = "Detected work-from-home job offer with upfront fee or check payment indicators."
        confidence = 0.88
    elif ADVANCE_FEE_KEYWORDS.search(text):
        detected_type = "advance_fee_419"
        reason = "Detected inheritance, unclaimed funds, or 419 advance-fee scam patterns."
        confidence = 0.92
    elif ROMANCE_KEYWORDS.search(text):
        detected_type = "romance_dating"
        reason = "Detected overseas deployed soldier or romance/dating financial request pattern."
        confidence = 0.85
    elif TECH_SUPPORT_KEYWORDS.search(text):
        detected_type = "tech_support"
        reason = "Detected fake security/antivirus renewal invoice or refund phone scam pattern."
        confidence = 0.90
    elif PHISHING_KEYWORDS.search(text):
        detected_type = "phishing_credential"
        reason = "Detected urgent account suspension, password expiration, or credential-verification lure."
        confidence = 0.92

    return {
        "is_suspicious": detected_type is not None,
        "scam_type": detected_type,
        "confidence": confidence,
        "reason": reason,
        "whitelisted_category": None,
    }


def analyze_with_ollama(
    subject: str,
    body: str,
    sender: str = "",
    model: str = "gemma2:9b",
    timeout: int = 25,
) -> dict:
    """
    Calls local Ollama model (gemma2:9b or fallback to qwen2.5:7b) for deep email classification
    and scam/fraud detection. Whitelisted senders are bypassed automatically.
    """
    # 1. Check Whitelist
    try:
        from maildata.db import is_sender_whitelisted
        whitelisted, rule = is_sender_whitelisted(sender, get_cached_whitelist())
        if whitelisted:
            return {
                "category": rule.get("category", "work"),
                "is_suspicious": False,
                "scam_type": None,
                "confidence": 0.0,
                "summary_reason": f"Whitelisted by rule '{rule.get('pattern', '')}' ({rule.get('notes', '')})",
            }
    except Exception:
        pass

    # Truncate body for prompt efficiency
    clean_body = body[:2500] if body else ""

    prompt = f"""You are an email security and classification system. Analyze the following email:

From: {sender}
Subject: {subject}
Body:
{clean_body}

Determine:
1. "category": Choose the single most accurate category from:
   ["work", "personal", "receipts", "newsletters", "marketing_sales", "subscriptions", "scam_fraud", "education", "finance", "security"]
2. "is_suspicious": boolean (true if phishing, scam, extortion, fake job, fake invoice, fraud, or threat)
3. "scam_type": null if not suspicious; otherwise one of:
   ["extortion_threat", "job_offer", "advance_fee_419", "romance_dating", "phishing_credential", "crypto_investment", "tech_support", "impersonation", "lottery_prize"]
4. "confidence": float between 0.0 and 1.0
5. "summary_reason": a brief 1-sentence explanation of your assessment.

Return ONLY a valid JSON object matching this schema:
{{
  "category": "...",
  "is_suspicious": false,
  "scam_type": null,
  "confidence": 0.0,
  "summary_reason": "..."
}}"""

    # Try target model (e.g. gemma2:9b), fallback to qwen2.5:7b
    models_to_try = [model]
    if model != "qwen2.5:7b":
        models_to_try.append("qwen2.5:7b")

    for candidate_model in models_to_try:
        try:
            url = f"{OLLAMA_HOST.rstrip('/')}/api/generate"
            payload = {
                "model": candidate_model,
                "prompt": prompt,
                "format": "json",
                "stream": False,
                "options": {"temperature": 0.0},
            }
            resp = requests.post(url, json=payload, timeout=timeout)
            if resp.status_code == 200:
                result_json = json.loads(resp.json().get("response", "{}"))
                return {
                    "category": result_json.get("category", "unclassified"),
                    "is_suspicious": bool(result_json.get("is_suspicious", False)),
                    "scam_type": result_json.get("scam_type"),
                    "confidence": float(result_json.get("confidence", 0.0)),
                    "summary_reason": result_json.get("summary_reason", ""),
                }
        except Exception:
            continue

    # Fallback to fast heuristics if Ollama times out or errors
    h = heuristic_scam_score(subject, body, sender)
    if h["is_suspicious"]:
        return {
            "category": "scam_fraud",
            "is_suspicious": True,
            "scam_type": h["scam_type"],
            "confidence": h["confidence"],
            "summary_reason": h["reason"],
        }

    return {
        "category": h.get("whitelisted_category") or "unclassified",
        "is_suspicious": False,
        "scam_type": None,
        "confidence": 0.0,
        "summary_reason": h.get("reason", ""),
    }


def rescan_emails_with_ai(
    mode: str = "unprocessed",
    limit: int = 100,
    model: str = "gemma2:9b",
    progress_callback: Optional[object] = None,
) -> dict:
    """
    Rescans email records using local Gemma 2 9B model via Ollama.
    Supports mode='unprocessed', 'suspicious', or 'all'.
    Updates DuckDB in batches and reports live progress.
    """
    from maildata.db import get_db, get_whitelist, is_sender_whitelisted
    from maildata.mail_text import attachment_text, join_text
    import gc

    con = get_db(read_only=False)
    try:
        whitelist = get_whitelist()

        if mode == "suspicious":
            query = """
                SELECT id, sender, subject, SUBSTRING(COALESCE(clean_body, body), 1, 2500)
                FROM emails
                WHERE is_suspicious = TRUE
                ORDER BY date DESC
            """
            params = []
        elif mode == "all":
            query = """
                SELECT id, sender, subject, SUBSTRING(COALESCE(clean_body, body), 1, 2500)
                FROM emails
                ORDER BY date DESC
            """
            params = []
        else:  # 'unprocessed'
            query = """
                SELECT id, sender, subject, SUBSTRING(COALESCE(clean_body, body), 1, 2500)
                FROM emails
                WHERE (ai_processed = FALSE OR category = 'unclassified' OR category IS NULL)
                ORDER BY date DESC
            """
            params = []

        if limit and limit > 0:
            query += f" LIMIT {int(limit)}"

        rows = con.execute(query, params).fetchall()
        total = len(rows)

        if total == 0:
            if progress_callback:
                progress_callback(0, 0, "No emails matching criteria to rescan.")
            return {"message": "No emails required rescanning.", "scanned": 0, "suspicious_count": 0}

        if progress_callback:
            progress_callback(0, total, f"Starting AI rescan with {model} ({total} emails)...")

        scanned = 0
        suspicious_count = 0
        reclassified_count = 0

        files = attachment_text(con, [r[0] for r in rows])
        for idx, (eid, sender, subject, body) in enumerate(rows):
            sender_str = sender or ""
            subj_str = subject or "(No Subject)"
            body_str = join_text(body, files.get(eid, ""), 2500)

            # Check whitelist first
            whitelisted, rule = is_sender_whitelisted(sender_str, whitelist)
            if whitelisted:
                cat = rule.get("category", "work")
                is_susp = False
                scam_t = None
                conf = 0.0
                reason = f"Whitelisted: {rule.get('notes', rule.get('pattern', ''))}"
            else:
                # If body is short or missing, extract text from attached images via OCR
                if len(body_str.strip()) < 200:
                    try:
                        from maildata.parser import locate_mbox_message
                        row_email = con.execute("SELECT mbox_source FROM emails WHERE id = ?", [eid]).fetchone()
                        if row_email and row_email[0]:
                            raw_msg = locate_mbox_message(eid, row_email[0])
                            if raw_msg:
                                ocr_text = extract_ocr_from_email_attachments(raw_msg)
                                if ocr_text:
                                    body_str += f"\n\n{ocr_text}"
                    except Exception:
                        pass

                analysis = analyze_with_ollama(subj_str, body_str, sender_str, model=model)
                cat = analysis.get("category", "unclassified")
                is_susp = analysis.get("is_suspicious", False)
                scam_t = analysis.get("scam_type")
                conf = analysis.get("confidence", 0.0)
                reason = analysis.get("summary_reason", "")

            if is_susp:
                suspicious_count += 1
            if cat != "unclassified":
                reclassified_count += 1

            con.execute("""
                UPDATE emails
                SET category = ?,
                    is_suspicious = ?,
                    scam_type = ?,
                    scam_confidence = ?,
                    scam_analysis = ?,
                    ai_processed = TRUE
                WHERE id = ?;
            """, [cat, is_susp, scam_t, conf, reason, eid])

            scanned += 1
            if progress_callback and (scanned % 5 == 0 or scanned == total):
                progress_callback(
                    scanned,
                    total,
                    f"Scanned {scanned}/{total} ({reclassified_count} categorized, {suspicious_count} suspicious)"
                )

        msg = f"Completed AI rescan of {scanned} emails using {model}. {reclassified_count} categorized, {suspicious_count} flagged suspicious."
        return {
            "message": msg,
            "scanned": scanned,
            "suspicious_count": suspicious_count,
            "reclassified_count": reclassified_count,
        }
    finally:
        con.close()
        del con
        gc.collect()

