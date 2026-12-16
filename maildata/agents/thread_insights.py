# ==============================================================================
# MailData • Thread Insights & Conversation Summarizer Agent
# Copyright (c) 2026 A. K. Holz (salamcast@gmail.com)
# BSD-3-Clause License
# ==============================================================================

import logging
from typing import Optional, Dict, Any, List, Callable
from maildata.agents.base import BaseAgent
from maildata.db import get_db, upsert_thread_summary

logger = logging.getLogger("maildata.agents.thread_insights")


class ThreadInsightsAgent(BaseAgent):
    """
    AI Agent that scans email chains in *.mbox files / DuckDB,
    extracts conversational dynamics, generates multi-turn summaries,
    identifies key decisions and action items, and stores insights in DuckDB.
    """

    def __init__(
        self,
        preferred_model: str = "gemma2:9b",
        fallback_model: str = "qwen2.5:7b",
        timeout: int = 120,
    ):
        super().__init__(
            name="ThreadInsightsAgent",
            preferred_model=preferred_model,
            fallback_model=fallback_model,
            timeout=timeout,
        )

    def analyze_thread(self, thread_id: str, messages: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Analyzes a single email chain / conversation thread using local LLM.
        Generates thread summary, key decisions, action items, and tone.
        Explicitly excludes marketing, advertising, newsletters, and promotional emails.
        """
        if not messages:
            return {}

        # Exclude marketing and advertising emails from generating thread insights
        EXCLUDED_CATEGORIES = {"marketing_sales", "newsletters", "subscriptions", "spam", "scam_fraud"}
        msg_categories = {str(m.get("category") or "").lower() for m in messages if m.get("category")}
        # If thread consists solely of marketing/advertising/promotional messages, skip
        if msg_categories and msg_categories.issubset(EXCLUDED_CATEGORIES):
            logger.debug("Skipping thread insights for marketing/advertising thread: %s", thread_id)
            return {}

        # 1. Collect thread metadata
        subject = messages[0].get("subject") or "(No Subject)"
        participants = sorted(list({m.get("sender", "") for m in messages if m.get("sender")}))
        dates = [m.get("date", "") for m in messages if m.get("date")]
        first_date = min(dates) if dates else ""
        last_date = max(dates) if dates else ""

        # 2. Format chronological conversation dialogue
        dialogue_lines = []
        for idx, m in enumerate(messages, 1):
            sender = m.get("sender", "Unknown")
            date = m.get("date", "")
            body = (m.get("clean_body") or m.get("body") or "").strip()
            # Truncate individual messages for context efficiency
            short_body = body[:1200]
            dialogue_lines.append(f"--- Message #{idx} [From: {sender} | Date: {date}] ---\n{short_body}\n")

        conversation_text = "\n".join(dialogue_lines)
        # Cap total conversation context
        if len(conversation_text) > 6000:
            conversation_text = conversation_text[:6000] + "\n...[truncated for length]..."

        prompt = f"""You are an executive email intelligence assistant. Analyze this email chain / conversation thread:

Thread Subject: {subject}
Participants: {', '.join(participants)}
Number of Messages: {len(messages)}
Date Range: {first_date} to {last_date}

Conversation Transcript:
{conversation_text}

Task:
1. Provide a concise 2-3 sentence "summary" of the conversation.
2. Extract "key_insights" (the main outcomes, agreed facts, or status update).
3. List any "action_items" (tasks, next steps, or pending questions). If none, return empty list.
4. Assess "sentiment" (choose one: "collaborative", "formal", "contentious", "informational", "urgent").

Return ONLY a valid JSON object matching this schema:
{{
  "summary": "...",
  "key_insights": "...",
  "action_items": ["...", "..."],
  "sentiment": "..."
}}"""

        res = self.call_llm(prompt, format_json=True)
        if "error" in res and not res.get("summary"):
            # Fallback heuristic summary if Ollama unavailable
            summary = f"Conversation between {len(participants)} participant(s) with {len(messages)} message(s) regarding '{subject}'."
            insights = f"Discussion active between {first_date} and {last_date}."
            return {
                "thread_id": thread_id,
                "subject": subject,
                "email_count": len(messages),
                "first_date": first_date,
                "last_date": last_date,
                "participants": participants,
                "summary": summary,
                "key_insights": insights,
                "action_items": [],
                "sentiment": "informational",
            }

        return {
            "thread_id": thread_id,
            "subject": subject,
            "email_count": len(messages),
            "first_date": first_date,
            "last_date": last_date,
            "participants": participants,
            "summary": res.get("summary", f"Thread regarding {subject}"),
            "key_insights": res.get("key_insights", ""),
            "action_items": res.get("action_items", []) if isinstance(res.get("action_items"), list) else [],
            "sentiment": res.get("sentiment", "informational"),
        }

    def run(
        self,
        mode: str = "multi_message",
        limit: int = 50,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> Dict[str, Any]:
        """
        Scans threads stored in DuckDB / *.mbox files, summarizes each chain,
        and saves insights into the thread_summaries table.
        Modes: 'multi_message' (threads with > 1 email), 'unprocessed', 'all'.
        """
        con = get_db(read_only=True)
        try:
            if mode == "unprocessed":
                query = """
                    SELECT e.thread_id, COUNT(*) as cnt
                    FROM emails e
                    LEFT JOIN thread_summaries ts ON e.thread_id = ts.thread_id
                    WHERE e.thread_id IS NOT NULL AND e.thread_id != '' AND ts.thread_id IS NULL
                      AND e.mbox_source LIKE 'MailBoxData/%'
                      AND (e.category IS NULL OR e.category NOT IN ('marketing_sales', 'newsletters', 'subscriptions', 'spam', 'scam_fraud'))
                    GROUP BY e.thread_id
                    HAVING cnt > 1
                    ORDER BY cnt DESC
                """
            elif mode == "all":
                query = """
                    SELECT thread_id, COUNT(*) as cnt
                    FROM emails
                    WHERE thread_id IS NOT NULL AND thread_id != ''
                      AND mbox_source LIKE 'MailBoxData/%'
                      AND (category IS NULL OR category NOT IN ('marketing_sales', 'newsletters', 'subscriptions', 'spam', 'scam_fraud'))
                    GROUP BY thread_id
                    ORDER BY cnt DESC
                """
            else:  # 'multi_message' (default)
                query = """
                    SELECT thread_id, COUNT(*) as cnt
                    FROM emails
                    WHERE thread_id IS NOT NULL AND thread_id != ''
                      AND mbox_source LIKE 'MailBoxData/%'
                      AND (category IS NULL OR category NOT IN ('marketing_sales', 'newsletters', 'subscriptions', 'spam', 'scam_fraud'))
                    GROUP BY thread_id
                    HAVING cnt > 1
                    ORDER BY cnt DESC
                """

            if limit and limit > 0:
                query += f" LIMIT {int(limit)}"

            thread_rows = con.execute(query).fetchall()
        finally:
            con.close()

        total = len(thread_rows)
        if total == 0:
            if progress_callback:
                progress_callback(0, 0, "No conversation threads requiring summarization.")
            return {"processed": 0, "summarized": 0, "message": "No threads found to analyze."}

        if progress_callback:
            progress_callback(0, total, f"Starting Thread Insights Agent ({total} threads)...")

        from maildata.threading_engine import get_conversation_thread

        summarized_count = 0
        for idx, (tid, count) in enumerate(thread_rows):
            messages = get_conversation_thread(tid)
            if not messages:
                continue

            insight_data = self.analyze_thread(tid, messages)
            if insight_data:
                upsert_thread_summary(insight_data)
                summarized_count += 1

            if progress_callback and (idx % 2 == 0 or idx == total - 1):
                subj = insight_data.get("subject", tid)[:35]
                progress_callback(
                    idx + 1,
                    total,
                    f"Summarized thread {idx + 1}/{total} ('{subj}'...)",
                )

        return {
            "processed": total,
            "summarized": summarized_count,
            "message": f"Successfully generated insights for {summarized_count} conversation threads.",
        }
