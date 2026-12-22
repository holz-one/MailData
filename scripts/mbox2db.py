#!/usr/bin/env uv run
# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "beautifulsoup4>=4.12.0",
#     "duckdb>=2.0.0",
#     "flask>=3.1.0",
#     "pandas>=2.2.3",
#     "python-dotenv>=1.0.0",
#     "requests>=2.32.0",
#     "scikit-learn>=1.6.0",
# ]
# ///

"""Old command-line tool, kept for loading .mbox files by hand. Read docs/12-old-mailbox-loader.md before using it."""

import argparse
import glob
import mailbox
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from maildata.config import DB_FILE, FLASK_HOST, FLASK_PORT
from maildata.db import init_db, get_db, get_stats, upsert
from maildata.parser import parse_email_message
from maildata.embeddings import index_emails_batch, vector_search
from maildata.imap_client import IMAPSyncClient
from maildata.config import get_configured_accounts


def resolve_mbox_target(path_str: str) -> Path | None:
    path = Path(path_str)
    if path.is_file():
        return path
    elif path.is_dir():
        inner_mbox = path / "mbox"
        if inner_mbox.is_file():
            return inner_mbox
    return None


def process_mbox_folder(mail_dir: str = "./mail", db_path: str = DB_FILE, batch_size: int = 1000) -> None:
    init_db()
    con = get_db(read_only=False)

    raw_paths = glob.glob(f"{mail_dir}/**/*.mbox", recursive=True) + glob.glob(f"{mail_dir}/*.mbox")
    if not raw_paths:
        print(f"No .mbox targets found in {mail_dir}")
        con.close()
        return

    valid_targets = set()
    for p in raw_paths:
        target = resolve_mbox_target(p)
        if target:
            valid_targets.add(target)

    print(f"Found {len(valid_targets)} mbox file(s) to process.")

    total_imported = 0
    for mbox_file in sorted(valid_targets):
        print(f"Processing: {mbox_file}")
        mbox = mailbox.mbox(str(mbox_file))
        records = []

        rel_path = mbox_file.relative_to(Path(mail_dir))
        source_name = str(rel_path.parent if rel_path.name == "mbox" else rel_path)

        for idx, msg in enumerate(mbox):
            email_id = f"{source_name}_{idx}".replace("/", "_").replace("\\", "_")
            record = parse_email_message(msg, source_name, email_id)
            records.append(record)

            if len(records) >= batch_size:
                upsert(con, "emails", records, replace=False)
                total_imported += len(records)
                records = []

        if records:
            upsert(con, "emails", records, replace=False)
            total_imported += len(records)

        print(f"  Finished: {source_name}")

    con.close()
    print(f"\nIngestion complete! Total messages processed/imported: {total_imported}")


def main():
    parser = argparse.ArgumentParser(
        description="MailData: High-performance DuckDB Email Ingestion, Vector Search & Intelligence Tool."
    )
    parser.add_argument("--mail-dir", default="./mail", help="Directory containing .mbox files (default: ./mail)")
    parser.add_argument("--web", action="store_true", help="Launch Flask web interface")
    parser.add_argument("--index-vectors", type=int, nargs="?", const=100, help="Generate vector embeddings for N emails")
    parser.add_argument("--sync-account", type=str, help="Sync an account by ID (e.g. icloud, gmail, hotmail)")
    parser.add_argument("--smart-archive", type=str, help="Run smart archival policy on account ID (e.g. icloud_newaeon_mac_com)")
    parser.add_argument("--older-than", type=int, choices=[6, 12, 18], help="Archive emails older than N months (6, 12, or 18)")
    parser.add_argument("--keep-on-server", action="store_true", help="Do not delete archived emails from server")
    parser.add_argument("--dry-run", action="store_true", help="Simulate smart archival without writing or deleting")
    parser.add_argument("--deduplicate", action="store_true", help="Prune redundant duplicate emails in DuckDB")
    parser.add_argument("--stats", action="store_true", help="Show database statistics and summary")

    args = parser.parse_args()

    if args.deduplicate:
        from maildata.dedup import deduplicate_database
        print("Running database deduplication...")
        res = deduplicate_database()
        print(res.get("message"))
        return

    if args.smart_archive:
        from maildata.archiver import run_smart_archival
        acc_id = args.smart_archive
        accounts = get_configured_accounts()
        acc = next((a for a in accounts if a.get("id") == acc_id), None)
        if not acc:
            print(f"Account '{acc_id}' not found.")
            sys.exit(1)
        print(f"Executing smart archival on {acc['name']} ({acc['username']})...")
        print("  - Priority: 1. Spam/Junk -> 2. Sent Messages -> 3. Oldest Inbox")
        print("  - Target: Single-Mbox (MailBoxData) + Gemma 2 AI Scan")
        print(f"  - Delete from server: {not args.keep_on_server}")
        print(f"  - Dry run: {args.dry_run}")

        def progress(proc, tot, msg):
            print(f"\r[{proc}/{tot}] {msg[:65]:<65}", end="", flush=True)

        res = run_smart_archival(
            account=acc,
            delete_from_server=not args.keep_on_server,
            dry_run=args.dry_run,
            max_emails_per_folder=50,
            progress_callback=progress
        )
        print("\n\nResult:", res.get("message"))
        if res.get("folder_breakdown"):
            print("Folder breakdown:")
            for role, cnt in res["folder_breakdown"].items():
                print(f"  - {role.title()}: {cnt} email(s)")
        if res.get("category_counts"):
            print("Category breakdown:")
            for cat, cnt in res["category_counts"].items():
                print(f"  - {cat}: {cnt} email(s)")
        return

    if args.web:
        import signal
        from run_web import app, handle_exit
        signal.signal(signal.SIGINT, handle_exit)
        signal.signal(signal.SIGTERM, handle_exit)
        print("Starting MailData web interface...")
        try:
            app.run(host=FLASK_HOST, port=FLASK_PORT, debug=False, use_reloader=False)
        except KeyboardInterrupt:
            handle_exit()
        return

    if args.stats:
        stats = get_stats()
        print("\n--- MailData Database Statistics ---")
        print(f"Total Emails:       {stats['total_emails']:,}")
        print(f"Crypto Wallets:     {stats['wallets_count']:,}")
        print(f"Vector Embeddings:  {stats['embeddings_count']:,}")
        print(f"AI Categorized:     {stats['ai_processed']:,}")
        print("\nTop Mail Sources:")
        for src, cnt in stats["sources"][:5]:
            print(f"  - {src}: {cnt:,}")
        return

    if args.index_vectors:
        count = args.index_vectors
        print(f"Generating vector embeddings for up to {count} emails...")
        indexed = index_emails_batch(limit=count)
        print(f"Generated {indexed} embeddings in DuckDB.")
        return

    if args.sync_account:
        acc_id = args.sync_account
        accounts = get_configured_accounts()
        acc = next((a for a in accounts if a.get("id") == acc_id), None)
        if not acc:
            print(f"Account '{acc_id}' not found in configuration or .env.")
            sys.exit(1)
        client = IMAPSyncClient(acc)
        print(f"Connecting to {acc['name']} ({acc['host']})...")
        synced, msg = client.sync_folder("INBOX", max_emails=50)
        print(msg)
        return

    # Default action: import mbox files
    process_mbox_folder(mail_dir=args.mail_dir)


if __name__ == "__main__":
    main()
