# ==============================================================================
# MailData • Comprehensive Threat Hunting Agent
# Copyright (c) 2026 A. K. Holz (salamcast@gmail.com)
# BSD-3-Clause License
# ==============================================================================

import logging
import re
import uuid
from typing import Optional, Dict, Any, List, Callable
from maildata.agents.base import BaseAgent
from maildata.mail_text import attachment_text, join_text
from maildata.db import get_db, record_threat_finding, is_sender_whitelisted, update_rows
from maildata.parser import locate_mbox_message
from maildata.scam_detector import heuristic_scam_score, extract_ocr_from_email_attachments, get_cached_whitelist
from maildata.security import inspect_email_links, sanitize_image_data

logger = logging.getLogger("maildata.agents.threat_hunter")

THREAT_TYPES = [
    "phishing_credential",
    "extortion_threat",
    "tech_support",
    "advance_fee_419",
    "job_offer",
    "ceo_fraud",
    "crypto_investment",
    "romance_dating",
    "deceptive_link",
    "malicious_attachment",
]


class ThreatHuntingAgent(BaseAgent):
    """
    AI Agent that inspects *.mbox mail data for every category of security threat:
    - Phishing & credential harvesting (forms, fake resets, lockout lures)
    - Extortion & sextortion blackmail (Bitcoin/crypto demands)
    - Tech support & fake invoice refund scams (with OCR on image invoices)
    - 419 advance-fee & consignment fraud
    - Work-from-home job check-cashing scams
    - CEO fraud & urgent executive impersonation
    - Malicious / deceptive links (Punycode, homoglyphs, raw IPs, burner TLDs)
    - Malicious / polyglot attachments (hidden EXEs, SVG scripts)
    """

    def __init__(
        self,
        preferred_model: str = "gemma2:9b",
        fallback_model: str = "qwen2.5:7b",
        timeout: int = 120,
    ):
        super().__init__(
            name="ThreatHuntingAgent",
            preferred_model=preferred_model,
            fallback_model=fallback_model,
            timeout=timeout,
        )

    def scan_message(
        self,
        email_id: str,
        sender: str,
        subject: str,
        body: str,
        mbox_source: str = "",
        date: str = "",
    ) -> Dict[str, Any]:
        """
        Deep security scan of an individual email, its hyperlinks, and attachments.
        """
        # 1. Check whitelist first
        try:
            whitelisted, rule = is_sender_whitelisted(sender, get_cached_whitelist())
            if whitelisted:
                return {
                    "is_suspicious": False,
                    "threat_type": None,
                    "confidence": 0.0,
                    "risk_level": "LOW",
                    "indicators": [],
                    "summary": f"Whitelisted: {rule.get('notes', rule.get('pattern', ''))}",
                }
        except Exception:
            pass

        indicators: List[str] = []
        raw_msg = None
        if mbox_source:
            try:
                raw_msg = locate_mbox_message(email_id, mbox_source)
            except Exception:
                pass

        # 2. Check for image attachments and run OCR if body is minimal
        full_body = body or ""
        if raw_msg and len(full_body.strip()) < 250:
            ocr_text = extract_ocr_from_email_attachments(raw_msg)
            if ocr_text:
                full_body += f"\n\n{ocr_text}"
                indicators.append("Extracted text from image attachment via OCR for inspection.")

        # 3. Check for suspicious attachments (polyglots, executables, scripts)
        if raw_msg:
            for part in raw_msg.walk():
                fname = str(part.get_filename() or "").lower()
                ctype = str(part.get_content_type() or "").lower()
                # Dangerous file extensions
                if fname.endswith((".exe", ".scr", ".bat", ".cmd", ".vbs", ".ps1", ".iso", ".jar", ".hta")):
                    indicators.append(f"Executable / Dangerous attachment detected: '{fname}'")
                elif ctype.startswith("image/"):
                    payload = part.get_payload(decode=True)
                    if payload:
                        _, rep = sanitize_image_data(payload, fname)
                        if rep.get("has_polyglot"):
                            indicators.append(f"Polyglot Alert: {fname} has {rep.get('polyglot_bytes')} bytes appended after image end.")

        # 4. Check for deceptive or high-risk hyperlinks
        if raw_msg:
            from maildata.parser import extract_html_body
            html_body = extract_html_body(raw_msg)
            if html_body:
                inspected_links = inspect_email_links(html_body)
                for l in inspected_links:
                    if l.get("risk_level") == "HIGH":
                        for w in l.get("warnings", []):
                            indicators.append(f"Link Threat ({l.get('host')}): {w}")

        # 5. Fast Heuristic Scoring
        h_score = heuristic_scam_score(subject, full_body, sender)
        if h_score.get("is_suspicious"):
            t_type = h_score.get("scam_type") or "scam_fraud"
            risk = "CRITICAL" if t_type in ("extortion_threat", "phishing_credential") else "HIGH"
            indicators.append(h_score.get("reason", "Matched compound threat heuristics."))
            return {
                "is_suspicious": True,
                "threat_type": t_type,
                "confidence": h_score.get("confidence", 0.90),
                "risk_level": risk,
                "indicators": indicators,
                "summary": h_score.get("reason", "Flagged by security heuristics."),
            }

        # 6. Pre-screen: If no indicators and no suspicious security signals, email is clean
        has_triggers = bool(
            indicators
            or re.search(
                r"(?:invoice|receipt|renew|payment|wallet|bitcoin|btc|password|login|suspend|verify|urgency|account|wire|transfer|gift card|helpdesk|support)",
                f"{subject} {full_body[:500]}",
                re.IGNORECASE,
            )
        )

        if not has_triggers:
            return {
                "is_suspicious": False,
                "threat_type": None,
                "confidence": 0.0,
                "risk_level": "LOW",
                "indicators": [],
                "summary": "Verified clean (no threat indicators or suspicious patterns).",
            }

        # 7. Local LLM Deep Threat Assessment for emails with signals, warnings, or requiring verification
        prompt = f"""You are an advanced email threat hunting system. Inspect this email for all forms of security threats:

From: {sender}
Subject: {subject}
Body:
{full_body[:2000]}

Known Indicators Already Flagged:
{chr(10).join(indicators) if indicators else "None yet"}

Threat Classes:
- "phishing_credential": attempts to steal passwords, fake account suspensions, deceptive verification links.
- "extortion_threat": blackmail, webcam recording threats, Bitcoin ransom demands.
- "tech_support": fake invoices, Geek Squad/Norton renewals, phone refund scams.
- "advance_fee_419": inheritance millions, diplomatic consignment box, unclaimed funds.
- "job_offer": work-from-home processing, deposit cashier checks.
- "ceo_fraud": executive impersonation demanding urgent gift cards or wire transfers.
- "crypto_investment": high-yield trading, recovery scams.
- "deceptive_link": spoofed domains or suspicious URL redirects.
- "malicious_attachment": dangerous file attachments or hidden polyglots.

Instructions:
Normal legitimate emails, standard receipts, order confirmations, newsletters, social alerts, and expected service notifications are NOT threats. Only flag genuine security attacks, extortion, fraudulent invoices, or deceptive phishing lures.

Task:
Determine whether this email poses a security threat.
Return ONLY a valid JSON object:
{{
  "is_threat": true or false,
  "threat_type": null or one of the threat classes above,
  "risk_level": "CRITICAL", "HIGH", "MEDIUM", or "LOW",
  "confidence": 0.0 to 1.0,
  "summary": "1-sentence threat assessment explanation"
}}"""

        res = self.call_llm(prompt, format_json=True)
        is_threat = bool(res.get("is_threat", False))
        t_type = res.get("threat_type") if is_threat else None
        risk = res.get("risk_level", "LOW") if is_threat else "LOW"
        conf = float(res.get("confidence", 0.85)) if is_threat else 0.0
        summary = res.get("summary", "Inspected by Threat Hunting Agent.")

        if is_threat and t_type in THREAT_TYPES:
            indicators.append(summary)
            return {
                "is_suspicious": True,
                "threat_type": t_type,
                "confidence": conf,
                "risk_level": risk,
                "indicators": indicators,
                "summary": summary,
            }

        # If indicators were already found (e.g. polyglot or dangerous link)
        if len(indicators) > 0 and any("alert" in i.lower() or "threat" in i.lower() or "executable" in i.lower() for i in indicators):
            return {
                "is_suspicious": True,
                "threat_type": "deceptive_link" if any("link" in i.lower() for i in indicators) else "malicious_attachment",
                "confidence": 0.90,
                "risk_level": "HIGH",
                "indicators": indicators,
                "summary": "; ".join(indicators),
            }

        return {
            "is_suspicious": False,
            "threat_type": None,
            "confidence": 0.0,
            "risk_level": "LOW",
            "indicators": [],
            "summary": "No security threats detected.",
        }

    def run(
        self,
        mode: str = "unscanned",
        limit: int = 100,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> Dict[str, Any]:
        """
        Scans *.mbox files / DuckDB for all threat types.
        Updates DuckDB emails table and records entries into threat_findings.
        Modes: 'unscanned' (default), 'suspicious_recheck', 'all'.
        """
        con = get_db(read_only=False)
        try:
            if mode == "suspicious_recheck":
                query = """
                    SELECT id, sender, subject, SUBSTRING(COALESCE(clean_body, body), 1, 2500), mbox_source, date
                    FROM emails
                    WHERE is_suspicious = TRUE
                      AND mbox_source LIKE 'MailBoxData/%'
                    ORDER BY date DESC
                """
            elif mode == "all":
                query = """
                    SELECT id, sender, subject, SUBSTRING(COALESCE(clean_body, body), 1, 2500), mbox_source, date
                    FROM emails
                    WHERE mbox_source LIKE 'MailBoxData/%'
                    ORDER BY date DESC
                """
            else:  # 'unscanned'
                query = """
                    SELECT id, sender, subject, SUBSTRING(COALESCE(clean_body, body), 1, 2500), mbox_source, date
                    FROM emails
                    WHERE is_suspicious = FALSE AND ai_processed = FALSE
                      AND mbox_source LIKE 'MailBoxData/%'
                    ORDER BY date DESC
                """

            if limit and limit > 0:
                query += f" LIMIT {int(limit)}"

            rows = con.execute(query).fetchall()
            total = len(rows)

            if total == 0:
                if progress_callback:
                    progress_callback(0, 0, "No emails matching threat hunting criteria.")
                return {"processed": 0, "threats_found": 0, "message": "No emails found to scan for threats."}

            if progress_callback:
                progress_callback(0, total, f"Starting Threat Hunting Agent ({total} emails)...")

            threats_found = 0
            email_updates = []

            files = attachment_text(con, [r[0] for r in rows])
            for idx, (eid, sender, subject, body, mbox_src, date) in enumerate(rows):
                scan_res = self.scan_message(
                    email_id=eid,
                    sender=sender or "",
                    subject=subject or "(No Subject)",
                    body=join_text(body, files.get(eid, ""), 2000),
                    mbox_source=mbox_src or "",
                    date=date or "",
                )

                is_susp = scan_res.get("is_suspicious", False)
                t_type = scan_res.get("threat_type")
                conf = scan_res.get("confidence", 0.0)
                summary = scan_res.get("summary", "")
                risk = scan_res.get("risk_level", "LOW")
                indicators = scan_res.get("indicators", [])

                if is_susp:
                    threats_found += 1
                    # Record into threat_findings table
                    record_threat_finding({
                        "id": f"threat_{uuid.uuid4().hex[:10]}",
                        "email_id": eid,
                        "mbox_source": mbox_src or "",
                        "date": date or "",
                        "sender": sender or "",
                        "subject": subject or "",
                        "threat_type": t_type or "scam_fraud",
                        "risk_level": risk,
                        "confidence": conf,
                        "indicators": indicators,
                        "summary": summary,
                    })

                email_updates.append((is_susp, t_type, conf, summary, eid))

                if progress_callback and (idx % 10 == 0 or idx == total - 1):
                    progress_callback(
                        idx + 1,
                        total,
                        f"Scanned {idx + 1}/{total} ({threats_found} threats found)",
                    )

            # Update emails table with threat flags
            columns = ("is_suspicious", "scam_type", "scam_confidence", "scam_analysis", "id")
            update_rows(con, "emails", [{**dict(zip(columns, u)), "ai_processed": True} for u in email_updates])

            return {
                "processed": total,
                "threats_found": threats_found,
                "message": f"Threat Hunting complete: scanned {total} emails, detected {threats_found} security threats.",
            }
        finally:
            con.close()
