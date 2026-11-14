#!/usr/bin/env python3
"""
MailData Storage Restructuring CLI:
Breaks monolithic multi-gigabyte .mbox files into individual single-email .mbox files
organized cleanly by:
  MailBoxData/[name_AT_domain]/[year]/[month]/[day]/msg_[hash].mbox

Also generates 768-d vector embeddings in batches via Ollama (nomic-embed-text),
runs fraud/scam detection (extortion, romance, job scams, phishing),
updates DuckDB database records, and removes processed monolithic mbox files.
"""

import argparse
import sys
import time
from maildata.db import get_db, init_db
from maildata.migrator import migrate_all_mailboxes, migrate_single_mbox_source


def main():
    parser = argparse.ArgumentParser(description="Migrate MailData to single-email .mbox files in MailBoxData/")
    parser.add_argument("--source", type=str, default=None, help="Migrate a specific mbox source instead of all")
    parser.add_argument("--no-embed", action="store_true", help="Skip generating vector embeddings")
    parser.add_argument("--no-scam", action="store_true", help="Skip deep LLM scam/fraud analysis")
    parser.add_argument("--keep-old", action="store_true", help="Keep old monolithic mbox files instead of removing them")
    args = parser.parse_args()

    init_db()

    print("=" * 65)
    print("  MailData • MailBoxData Storage Migration & Intelligence Pipeline")
    print("=" * 65)

    def print_progress(current, total, step):
        pct = (current / total * 100) if total > 0 else 0
        bar = ("#" * int(pct // 4)).ljust(25)
        print(f"\r[{bar}] {pct:5.1f}% ({current}/{total}) - {step[:55]:<55}", end="", flush=True)

    t0 = time.time()
    if args.source:
        print(f"\nTargeting specific source: {args.source}")
        res = migrate_single_mbox_source(
            mbox_source=args.source,
            embed_with_ollama=not args.no_embed,
            deep_scam_scan=not args.no_scam,
            remove_old_file=not args.keep_old,
            progress_callback=print_progress,
        )
    else:
        print("\nStarting full migration across all unmigrated mailboxes...")
        res = migrate_all_mailboxes(
            embed_with_ollama=not args.no_embed,
            deep_scam_scan=not args.no_scam,
            remove_old_file=not args.keep_old,
            progress_callback=print_progress,
        )

    t1 = time.time()
    print("\n" + "=" * 65)
    print("  Migration Result:")
    print(f"  Success: {res.get('success')}")
    print(f"  Summary: {res.get('message')}")
    print(f"  Total Duration: {t1 - t0:.1f}s")
    print("=" * 65)


if __name__ == "__main__":
    main()
