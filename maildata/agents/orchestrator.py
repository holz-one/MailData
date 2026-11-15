# ==============================================================================
# MailData • AI Agent Orchestrator & Pipeline Runner
# Copyright (c) 2026 A. K. Holz (salamcast@gmail.com)
# BSD-3-Clause License
# ==============================================================================

import logging
import time
import threading
from typing import Optional, Dict, Any, List, Callable
from maildata.agents.thread_insights import ThreadInsightsAgent
from maildata.agents.categorizer import CategorizationAgent
from maildata.agents.threat_hunter import ThreatHuntingAgent
from maildata.agents.archival_agent import ArchivalAgent

logger = logging.getLogger("maildata.agents.orchestrator")


class AgentOrchestrator:
    """
    Coordinates and executes MailData's local AI agents:
    1. ThreatHuntingAgent: scans *.mbox files for all threat categories.
    2. CategorizationAgent: classifies groupings with strict work/legal & banking/finance separation.
    3. ThreadInsightsAgent: summarizes conversation chains and extracts decisions & action items.
    4. ArchivalAgent: archives messages in bulk, older than 1/3/6/12 months, or by domain.

    Agents can run individually, grouped in an offline batch, or continuously in the background.
    """

    def __init__(
        self,
        preferred_model: str = "gemma2:9b",
        fallback_model: str = "qwen2.5:7b",
    ):
        self.preferred_model = preferred_model
        self.fallback_model = fallback_model
        self.threat_agent = ThreatHuntingAgent(preferred_model=preferred_model, fallback_model=fallback_model)
        self.categorizer_agent = CategorizationAgent(preferred_model=preferred_model, fallback_model=fallback_model)
        self.thread_agent = ThreadInsightsAgent(preferred_model=preferred_model, fallback_model=fallback_model)
        self.archival_agent = ArchivalAgent(preferred_model=preferred_model, fallback_model=fallback_model)

    def run_pipeline(
        self,
        agents: Optional[List[str]] = None,
        limit: int = 100,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        **archive_kwargs,
    ) -> Dict[str, Any]:
        """
        Runs the specified agents sequentially (or all if none specified).
        Valid agent names: 'threats', 'categorizer', 'threads', 'archive'.
        """
        selected = agents or ["threats", "categorizer", "threads"]
        results: Dict[str, Any] = {}
        total_steps = len(selected)

        for step_idx, ag_name in enumerate(selected):
            base_pct = int((step_idx / total_steps) * 100)

            def sub_callback(cur, tot, msg, name=ag_name, b_pct=base_pct):
                if progress_callback:
                    step_contrib = int((cur / max(tot, 1)) * (100 / total_steps))
                    overall = min(100, b_pct + step_contrib)
                    progress_callback(overall, 100, f"[{name.upper()}] {msg}")

            if ag_name == "threats":
                if progress_callback:
                    progress_callback(base_pct, 100, "Starting Threat Hunting Agent...")
                results["threats"] = self.threat_agent.run(limit=limit, progress_callback=sub_callback)

            elif ag_name == "categorizer":
                if progress_callback:
                    progress_callback(base_pct, 100, "Starting Categorization Agent (Work/Legal & Banking/Finance)...")
                results["categorizer"] = self.categorizer_agent.run(limit=limit, progress_callback=sub_callback)

            elif ag_name == "threads":
                if progress_callback:
                    progress_callback(base_pct, 100, "Starting Thread Insights & Summarizer Agent...")
                results["threads"] = self.thread_agent.run(limit=limit, progress_callback=sub_callback)

            elif ag_name in ("archive", "archival"):
                if progress_callback:
                    progress_callback(base_pct, 100, "Starting Archival Agent (Bulk / Age / Domain)...")
                results["archive"] = self.archival_agent.run(limit=limit, progress_callback=sub_callback, **archive_kwargs)

        if progress_callback:
            progress_callback(100, 100, "Offline AI agent pipeline execution completed.")

        return {
            "success": True,
            "pipeline_results": results,
            "message": f"Successfully completed pipeline for {len(selected)} agent(s).",
        }

    def run_continuous(
        self,
        interval_seconds: int = 300,
        limit_per_cycle: int = 50,
        stop_event: Optional[threading.Event] = None,
    ) -> None:
        """
        Runs the agent pipeline continuously in an offline background loop,
        sleeping between cycles until stopped.
        """
        logger.info(f"Starting continuous AI agent daemon (cycle interval: {interval_seconds}s)...")
        while True:
            if stop_event and stop_event.is_set():
                logger.info("Continuous AI agent daemon received stop signal. Exiting.")
                break

            try:
                self.run_pipeline(limit=limit_per_cycle)
            except Exception as e:
                logger.error(f"Error in continuous AI agent cycle: {e}")

            # Sleep with periodic checks for stop signal
            for _ in range(max(1, interval_seconds // 2)):
                if stop_event and stop_event.is_set():
                    break
                time.sleep(2)
