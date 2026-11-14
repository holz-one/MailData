#!/usr/bin/env python3
# ==============================================================================
# MailData • Offline Local AI Multi-Agent Pipeline Runner
# Copyright (c) 2026 A. K. Holz (salamcast@gmail.com)
# BSD-3-Clause License
# ==============================================================================

import argparse
import sys
import time
from pathlib import Path

# Ensure maildata package is on PYTHONPATH
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from maildata.db import init_db, normalize_categories_in_db
from maildata.agents.orchestrator import AgentOrchestrator


def main():
    parser = argparse.ArgumentParser(
        description="MailData Offline Local AI Multi-Agent Pipeline: Threat Hunting, Granular Categorization, and Thread Insights.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scripts/run_ai_agents.py --all --limit 50
  python scripts/run_ai_agents.py --threads --limit 20
  python scripts/run_ai_agents.py --categorize --limit 100
  python scripts/run_ai_agents.py --threats --limit 100
  python scripts/run_ai_agents.py --all --continuous --interval 300
        """,
    )

    parser.add_argument("--all", action="store_true", help="Run all 3 AI agents sequentially.")
    parser.add_argument("--threads", action="store_true", help="Run Thread Insights & Summarization Agent.")
    parser.add_argument("--categorize", action="store_true", help="Run Granular Categorization Agent (Work/Legal & Banking/Finance).")
    parser.add_argument("--threats", action="store_true", help="Run Comprehensive Threat Hunting Agent.")
    parser.add_argument("--limit", type=int, default=50, help="Maximum items to process per agent (default: 50).")
    parser.add_argument("--model", type=str, default="gemma2:9b", help="Target Ollama model (default: gemma2:9b).")
    parser.add_argument("--fallback-model", type=str, default="qwen2.5:7b", help="Fallback Ollama model (default: qwen2.5:7b).")
    parser.add_argument("--continuous", action="store_true", help="Run continuously in offline background loop.")
    parser.add_argument("--interval", type=int, default=300, help="Seconds between cycles in continuous mode (default: 300).")

    args = parser.parse_args()

    # Determine which agents to execute
    selected_agents = []
    if args.threats:
        selected_agents.append("threats")
    if args.categorize:
        selected_agents.append("categorizer")
    if args.threads:
        selected_agents.append("threads")

    # If --all or no specific agent chosen, default to all three
    if args.all or not selected_agents:
        selected_agents = ["threats", "categorizer", "threads"]

    print("=" * 68)
    print("  MailData • Local AI Multi-Agent Offline Pipeline")
    print(f"  Target Model: {args.model} (Fallback: {args.fallback_model})")
    print(f"  Selected Agents: {', '.join(selected_agents)}")
    print(f"  Batch Limit: {args.limit} per agent")
    print("=" * 68)

    # Initialize DuckDB tables and normalize categories
    init_db()
    normalize_categories_in_db()

    orchestrator = AgentOrchestrator(
        preferred_model=args.model,
        fallback_model=args.fallback_model,
    )

    def cli_progress(cur, tot, msg):
        pct = int((cur / max(tot, 1)) * 100)
        print(f"[{time.strftime('%H:%M:%S')}] [{pct:3d}%] {msg}")

    if args.continuous:
        print(f"\n[INFO] Starting continuous scan daemon (sleeping {args.interval}s between cycles)... Press Ctrl+C to stop.")
        try:
            orchestrator.run_continuous(
                interval_seconds=args.interval,
                limit_per_cycle=args.limit,
            )
        except KeyboardInterrupt:
            print("\n[INFO] Stopped by user.")
    else:
        print("\n[INFO] Executing offline agent pipeline...")
        start_time = time.time()
        results = orchestrator.run_pipeline(
            agents=selected_agents,
            limit=args.limit,
            progress_callback=cli_progress,
        )
        elapsed = time.time() - start_time
        print("\n" + "=" * 68)
        print(f"  Pipeline Execution Complete in {elapsed:.1f}s")
        for ag, res in results.get("pipeline_results", {}).items():
            print(f"  • {ag.upper()}: {res.get('message', res)}")
        print("=" * 68)


if __name__ == "__main__":
    main()
