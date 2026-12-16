---
name: extend-ai-agent
description: Use when creating a new local AI agent or modifying ThreatHuntingAgent, CategorizationAgent, ThreadInsightsAgent, ArchivalAgent, AgentOrchestrator, or scripts/run_ai_agents.py.
---

# Adding or Extending a Local AI Agent

Follow this workflow when creating or updating local Ollama/heuristic agents under `maildata/agents/`.

## 1. Subclass `BaseAgent`
- Implement the agent in `maildata/agents/<agent_name>.py` inheriting from `BaseAgent` (`maildata/agents/base.py`).
- Preserve the default Ollama fallback chain (`preferred_model="gemma2:9b"`, `fallback_model="qwen2.5:7b"`) via `self.call_llm(prompt, format_json=True)`.
- Accept `limit: Optional[int] = None` and `progress_callback: Optional[Callable[[int, int, str], None]] = None` in `run(...)`.

## 2. Respect Domain, Whitelist, & Category Boundaries
- **Scope**: Offline scans target local `.mbox` records / `./MailBoxData` unless explicitly executing IMAP server archival (`ArchivalAgent`).
- **Whitelist first**: Consult `get_cached_whitelist()` and `is_sender_whitelisted()` (`maildata/scam_detector.py` / `maildata/db.py`) before marking any sender suspicious or miscategorizing protected domains (`*@mahdilaw.com` -> `legal`).
- **Strict category splits**: Maintain clear distinction between `work` vs `legal` and `banking` vs `finance`.
- **Thread Insights exclusion**: Any conversational summary logic must skip promotional/non-correspondence categories (`marketing_sales`, `newsletters`, `subscriptions`, `spam`, `scam_fraud`).

## 3. Register in Orchestrator & Entry Points
1. Wire the agent into `AgentOrchestrator` (`maildata/agents/orchestrator.py`) inside `__init__` and `run_pipeline()`.
   - Keep `run_pipeline()` default `agents` as `["threats", "categorizer"]` (leave `"threads"` opt-in).
2. Add CLI flags if needed in `scripts/run_ai_agents.py` (ensuring `--all` runs with no batch limit unless `--limit` is explicitly provided).
3. If triggerable from the web UI, enqueue execution through `maildata.job_queue.job_queue` in `maildata/routes/main.py` or `maildata/routes/server_browser.py` (reference `api_agents_run`).

## 4. Verify Changes
1. Add deterministic unit tests in `tests/` (testing whitelist checks, category exclusions, or mocked LLM JSON outputs without requiring a live Ollama daemon when possible; see `tests/test_ducklake_integration.py`).
2. Run verification commands:
   ```bash
   pytest -v
   python scripts/run_ai_agents.py --help
   ruff check maildata/agents/ scripts/run_ai_agents.py tests/
   ```
