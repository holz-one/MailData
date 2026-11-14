# ==============================================================================
# MailData • Local AI Multi-Agent System
# Copyright (c) 2026 A. K. Holz (salamcast@gmail.com)
# BSD-3-Clause License
# ==============================================================================

from maildata.agents.base import BaseAgent
from maildata.agents.thread_insights import ThreadInsightsAgent
from maildata.agents.categorizer import CategorizationAgent
from maildata.agents.threat_hunter import ThreatHuntingAgent
from maildata.agents.orchestrator import AgentOrchestrator

__all__ = [
    "BaseAgent",
    "ThreadInsightsAgent",
    "CategorizationAgent",
    "ThreatHuntingAgent",
    "AgentOrchestrator",
]
