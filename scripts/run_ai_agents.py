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
        description="MailData Offline Local AI Multi-Agent Pipeline: Threat Hunting, Granular Categorization, Thread Insights, and Archival.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scripts/run_ai_agents.py --all
  python scripts/run_ai_agents.py --threads --limit 20
  python scripts/run_ai_agents.py --categorize --limit 100
  python scripts/run_ai_agents.py --threats --limit 100
  python scripts/run_ai_agents.py --archive --months 3
  python scripts/run_ai_agents.py --all --continuous --interval 300
        """,
    )

    parser.add_argument("--all", action="store_true", help="Run local AI agents (threats, categorizer) sequentially on ./MailBoxData without a limit (threads/insights excluded by default).")
    parser.add_argument("--threads", action="store_true", help="Run Thread Insights & Summarization Agent on ./MailBoxData (excludes marketing & ads).")
    parser.add_argument("--categorize", action="store_true", help="Run Granular Categorization Agent on ./MailBoxData.")
    parser.add_argument("--threats", action="store_true", help="Run Comprehensive Threat Hunting Agent on ./MailBoxData.")
    parser.add_argument("--archive", action="store_true", help="Run Archival Agent (Bulk, Age, or Domain/Email from external mail server).")
    parser.add_argument("--months", type=int, choices=[1, 3, 6, 12], help="Archive messages older than 1, 3, 6, or 12 months.")
    parser.add_argument("--domains", type=str, help="Comma-separated domains/emails to archive (e.g. linkedin.com,uber.com,amazon.com).")
    parser.add_argument("--account", type=str, default="all", help="Target account ID to archive (default: all).")
    parser.add_argument("--no-delete-server", action="store_true", help="Do NOT delete messages from server after archiving.")
    parser.add_argument("--dry-run", action="store_true", help="Simulate archival and preview counts without downloading or deleting.")
    parser.add_argument("--limit", type=int, default=None, help="Maximum items to process per agent (default: no limit for --all, 50 for individual agents).")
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
    if args.archive:
        selected_agents.append("archive")

    # If --all or no specific agent chosen, default to threats and categorizer (threads/insights excluded by default)
    if args.all or not selected_agents:
        selected_agents = ["threats", "categorizer"]
        if args.threads and "threads" not in selected_agents:
            selected_agents.append("threads")
        if args.archive and "archive" not in selected_agents:
            selected_agents.append("archive")

    # Determine effective limit:
    # When running --all, there should be NO limit unless the user explicitly passes --limit
    if args.all and args.limit is None:
        effective_limit = None
    elif args.limit is not None:
        effective_limit = args.limit if args.limit > 0 else None
    else:
        # Default for running individual agents when --limit is not passed
        effective_limit = 50

    archive_domain_list = (
        [d.strip() for d in args.domains.split(",") if d.strip()]
        if args.domains
        else None
    )

    archive_kwargs = {
        "account_id": args.account,
        "months": args.months,
        "domains": archive_domain_list,
        "delete_from_server": not args.no_delete_server,
        "dry_run": args.dry_run,
    }

    limit_desc = f"{effective_limit} per agent" if effective_limit else "No limit (All matching items in ./MailBoxData)"
    print("=" * 68)
    print("  MailData • Local AI Multi-Agent Offline Pipeline")
    print(f"  Target Scope: Local .mbox files in ./MailBoxData")
    print(f"  Target Model: {args.model} (Fallback: {args.fallback_model})")
    print(f"  Selected Agents: {', '.join(selected_agents)}")
    print(f"  Batch Limit: {limit_desc}")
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
                limit_per_cycle=effective_limit or 50,
            )
        except KeyboardInterrupt:
            print("\n[INFO] Stopped by user.")
    else:
        print("\n[INFO] Executing offline agent pipeline...")
        start_time = time.time()
        results = orchestrator.run_pipeline(
            agents=selected_agents,
            limit=effective_limit,
            progress_callback=cli_progress,
            **archive_kwargs,
        )
        elapsed = time.time() - start_time
        print("\n" + "=" * 68)
        print(f"  Pipeline Execution Complete in {elapsed:.1f}s")
        for ag, res in results.get("pipeline_results", {}).items():
            print(f"  • {ag.upper()}: {res.get('message', res)}")
        print("=" * 68)


if __name__ == "__main__":
    main()
