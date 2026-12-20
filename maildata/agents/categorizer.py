# ==============================================================================
# MailData • Granular Categorization & Grouping Agent
# Copyright (c) 2026 A. K. Holz (salamcast@gmail.com)
# BSD-3-Clause License
# ==============================================================================

from typing import Any, Callable, Dict, Optional

from maildata.agents.base import BaseAgent


class CategorizationAgent(BaseAgent):
    """Sorts emails into the categories, with the rules first and then the local AI. The work is done in maildata/categories.py."""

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

    def run(
        self,
        mode: str = "unclassified",
        limit: int = 100,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> Dict[str, Any]:
        """Sorts emails that have not been sorted yet, or with mode 'all' also those that have."""
        from maildata.categories import categorize

        result = categorize(limit=limit or None, force=mode == "all", progress=progress_callback)
        message = f"Sorted {result['categorized']:,} email(s) into categories."
        if result["failed"]:
            message += f" The AI gave no answer for {result['failed']:,}."
        return {
            "processed": result["categorized"] + result["failed"],
            "updated": result["categorized"],
            "category_breakdown": result["counts"],
            "message": message,
        }
