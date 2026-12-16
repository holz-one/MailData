# ==============================================================================
# MailData • Granular Categorization & Grouping Agent
# Copyright (c) 2026 A. K. Holz (salamcast@gmail.com)
# BSD-3-Clause License
# ==============================================================================

import logging
import re
from typing import Optional, Dict, Any, List, Callable
from maildata.agents.base import BaseAgent
from maildata.db import get_db, is_sender_whitelisted, update_rows
from maildata.scam_detector import get_cached_whitelist

logger = logging.getLogger("maildata.agents.categorizer")

# Explicit categories supported by MailData with strict work/legal and banking/finance separation
CATEGORIES = [
    "work",
    "legal",
    "banking",
    "finance",
    "personal",
    "receipts",
    "newsletters",
    "marketing_sales",
    "subscriptions",
    "education",
    "security",
    "scam_fraud",
]

# Fast high-precision heuristic classifiers before invoking LLM
LEGAL_KEYWORDS = re.compile(
    r"(mahdilaw|immigration counsel|attorney at law|law firm|legal counsel|solicitor|court of appeal|"
    r"statutory declaration|affidavit|retainer agreement|settlement agreement|notary public|subpoena|"
    r"legal representation|ircc application|judicial review)",
    re.IGNORECASE,
)
BANKING_KEYWORDS = re.compile(
    r"(td canada trust|royal bank|rbc royal|bmo bank|cibc online|scotiabank|chase\.com|bank of america|"
    r"checking account|chequing account|debit card alert|atm withdrawal|credit card statement|"
    r"direct deposit posted|e-transfer received|interac e-transfer|overdraft notice)",
    re.IGNORECASE,
)
FINANCE_KEYWORDS = re.compile(
    r"(canada revenue agency|cra notice|internal revenue service|irs tax|tax return|t4 slip|"
    r"cryptocurrency|bitcoin wallet|crypto exchange|binance|coinbase|kraken|ledger wallet|"
    r"wealthsimple|questrade|vanguard|fidelity investments|stock dividend|portfolio summary|"
    r"mortgage statement|accounting audit|financial year end)",
    re.IGNORECASE,
)


class CategorizationAgent(BaseAgent):
    """
    AI Agent that classifies emails into granular categories with strict separation:
    - 'work' vs 'legal' are strictly segregated.
    - 'banking' vs 'finance' are strictly segregated.
    - Other classes: personal, receipts, newsletters, marketing_sales, subscriptions, education, security, scam_fraud.
    """

    def __init__(
        self,
        preferred_model: str = "gemma2:9b",
        fallback_model: str = "qwen2.5:7b",
        timeout: int = 120,
    ):
        super().__init__(
            name="CategorizationAgent",
            preferred_model=preferred_model,
            fallback_model=fallback_model,
            timeout=timeout,
        )

    def classify_email(self, subject: str, body: str, sender: str = "") -> Dict[str, Any]:
        """
        Classifies an email into one of the designated categories.
        Enforces strict work vs legal and banking vs finance rules.
        """
        # 1. Check whitelist rules first
        try:
            whitelisted, rule = is_sender_whitelisted(sender, get_cached_whitelist())
            if whitelisted:
                return {
                    "category": rule.get("category", "work"),
                    "confidence": 1.0,
                    "reason": f"Whitelisted: {rule.get('notes', rule.get('pattern', ''))}",
                }
        except Exception:
            pass

        full_text = f"{sender}\n{subject}\n{body[:1500]}"

        # 2. Heuristic Pre-classification for Legal, Banking, and Finance
        if LEGAL_KEYWORDS.search(full_text):
            return {
                "category": "legal",
                "confidence": 0.95,
                "reason": "Matched legal counsel, immigration law, court, or legal agreement keywords.",
            }
        if BANKING_KEYWORDS.search(full_text):
            return {
                "category": "banking",
                "confidence": 0.95,
                "reason": "Matched retail bank account, credit/debit card, or Interac e-transfer indicators.",
            }
        if FINANCE_KEYWORDS.search(full_text):
            return {
                "category": "finance",
                "confidence": 0.95,
                "reason": "Matched tax filings (CRA/IRS), crypto investments, stock portfolios, or accounting.",
            }

        # 3. Local LLM Classification with strict categorization rules
        prompt = f"""You are an email categorization AI system. Analyze this email:

From: {sender}
Subject: {subject}
Body:
{body[:1800]}

Categories Available:
- "work": general employment, corporate tasks, AV production, client communication.
- "legal": attorneys, law firms, immigration legal counsel (e.g. Mahdilaw), contracts, NDAs, court notices.
- "banking": retail bank accounts, debit/credit cards, ATM alerts, bank statements (TD, RBC, BMO, CIBC, Chase).
- "finance": crypto/Bitcoin, tax returns (CRA/IRS), stock investments, accounting, loans, wealth portfolios.
- "receipts": store order confirmations, Amazon/Apple receipts, shipping tracking.
- "personal": family, friends, direct personal messages.
- "newsletters": informational digests, news publications.
- "marketing_sales": promotional pitches, sales discounts, commercial ads.
- "subscriptions": recurring SaaS, streaming, utilities, telecom bills.
- "education": universities, courses, academic correspondence.
- "security": 2FA codes, password reset notices from verified services.
- "scam_fraud": extortion, phishing lures, 419 advance-fee fraud, tech support scams.

IMPORTANT RULES:
- "work" and "legal" are strictly SEPARATE. Legal counsel and immigration lawyers MUST be categorized as "legal".
- "banking" and "finance" are strictly SEPARATE. Daily retail bank accounts and debit/credit cards are "banking", while investments, taxes, and crypto are "finance".

Return ONLY a valid JSON object:
{{
  "category": "...",
  "confidence": 0.0 to 1.0,
  "reason": "1-sentence reason"
}}"""

        res = self.call_llm(prompt, format_json=True)
        cat = res.get("category", "").lower().strip()
        if cat in CATEGORIES:
            return {
                "category": cat,
                "confidence": float(res.get("confidence", 0.85)),
                "reason": res.get("reason", "Classified by local LLM"),
            }

        # Fallback to unclassified if invalid output
        return {
            "category": "unclassified",
            "confidence": 0.0,
            "reason": "Could not determine category with confidence",
        }

    def run(
        self,
        mode: str = "unclassified",
        limit: int = 100,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> Dict[str, Any]:
        """
        Scans email records stored in DuckDB and *.mbox files, updates categories,
        and ensures strict work vs legal and banking vs finance separation.
        Modes: 'unclassified' (default), 'work_legal_audit', 'all'.
        """
        con = get_db(read_only=False)
        try:
            if mode == "work_legal_audit":
                # Specifically re-evaluate work and finance emails to catch misclassified legal or banking
                query = """
                    SELECT id, sender, subject, SUBSTRING(COALESCE(clean_body, body), 1, 2500)
                    FROM emails
                    WHERE category IN ('work', 'finance', 'unclassified')
                      AND mbox_source LIKE 'MailBoxData/%'
                    ORDER BY date DESC
                """
            elif mode == "all":
                query = """
                    SELECT id, sender, subject, SUBSTRING(COALESCE(clean_body, body), 1, 2500)
                    FROM emails
                    WHERE mbox_source LIKE 'MailBoxData/%'
                    ORDER BY date DESC
                """
            else:  # 'unclassified'
                query = """
                    SELECT id, sender, subject, SUBSTRING(COALESCE(clean_body, body), 1, 2500)
                    FROM emails
                    WHERE (category = 'unclassified' OR category IS NULL OR category = '')
                      AND mbox_source LIKE 'MailBoxData/%'
                    ORDER BY date DESC
                """

            if limit and limit > 0:
                query += f" LIMIT {int(limit)}"

            rows = con.execute(query).fetchall()
            total = len(rows)

            if total == 0:
                if progress_callback:
                    progress_callback(0, 0, "No emails matching categorization criteria.")
                return {"processed": 0, "updated": 0, "message": "No emails required categorization."}

            if progress_callback:
                progress_callback(0, total, f"Starting Categorization Agent ({total} emails)...")

            updates = []
            category_counts: Dict[str, int] = {}

            for idx, (eid, sender, subject, body) in enumerate(rows):
                res = self.classify_email(subject or "", body or "", sender or "")
                cat = res.get("category", "unclassified")
                category_counts[cat] = category_counts.get(cat, 0) + 1
                updates.append((cat, eid))

                if progress_callback and (idx % 10 == 0 or idx == total - 1):
                    progress_callback(
                        idx + 1,
                        total,
                        f"Categorized {idx + 1}/{total} (Latest: {cat})",
                    )

            # Write batch updates to DuckDB
            update_rows(con, "emails", [{"id": eid, "category": cat} for cat, eid in updates])

            return {
                "processed": total,
                "updated": len(updates),
                "category_breakdown": category_counts,
                "message": f"Successfully updated categories for {len(updates)} emails.",
            }
        finally:
            con.close()
