"""
MailData Unified CLI Entry Point
================================
Author: A. K. Holz <salamcast@gmail.com>
License: BSD-3-Clause
"""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys


def _categories_command(parser, args):
    from maildata import categories as cats

    if args.action == "run":
        def progress(proc, tot, msg):
            print(f"\r[{proc:,}/{tot:,}] {msg[:65]:<65}", end="", flush=True)

        res = cats.categorize(limit=args.limit, force=args.force, dry_run=args.dry_run, model=args.model, progress=progress, parallel=args.parallel)
        print(f"\n{'Would set' if res['dry_run'] else 'Set'} the categories of {res['categorized']:,} emails "
              f"with {res['model']} ({res['seconds_per_email']} s each); {res['set_by_rule']:,} matched a rule.")
        if res["failed"]:
            print(f"{res['failed']:,} got no usable answer from the AI; run again to retry them.")
        for name, count in res["counts"].items():
            print(f"  {name:<16} {count:,}")
    elif args.action == "recheck":
        def progress(proc, tot, msg):
            print(f"\r[{proc:,}/{tot:,}] {msg[:65]:<65}", end="", flush=True)

        try:
            before = datetime.fromisoformat(args.before).astimezone(timezone.utc).replace(tzinfo=None) if args.before else None
            res = cats.recheck(args.values[0] if args.values else "work", before=before, dry_run=args.dry_run, model=args.model,
                               progress=progress, parallel=args.parallel)
        except ValueError as exc:
            parser.error(str(exc))
        print(f"\nAsked {res['model']} again about {res['checked']:,} emails: {res['kept']:,} stay, "
              f"{res['turned_off']:,} {'would be' if res['dry_run'] else 'were'} turned off, {res['failed']:,} got no usable answer.")
    elif args.action == "flags":
        res = cats.server_flags(account=args.account, progress=lambda m: print(f"\r  {m[:70]:<70}", end="", flush=True))
        print(f"\nFound {res['emails_found']:,} stored emails on the mail servers: {res['starred']:,} starred, "
              f"{res['junk_folder']:,} in a junk folder. {res['not_on_server']:,} are no longer there (starred stays unknown).")
        for name, reason in res["errors"].items():
            print(f"  {name}: {reason}")
    elif args.action == "rules":
        for rule in cats.list_rules():
            print(f"  {rule['id']:<14} {rule['category']:<13} {rule['pattern']:<36} {rule['from']}")
    elif args.action == "add-rule":
        if len(args.values) < 2:
            parser.error("add-rule CATEGORY PATTERN [NOTES], e.g. add-rule work example.com")
        try:
            rule = cats.add_rule(args.values[1], args.values[0], " ".join(args.values[2:]))
        except ValueError as exc:
            parser.error(str(exc))
        print(f"{'Added' if rule['created'] else 'Already there:'} {rule['id']}: {rule['pattern']} -> {rule['category']}")
        print(f"Emails already categorised that changed: {cats.apply_rules()['changed']:,}")
    elif args.action == "remove-rule":
        if not args.values:
            parser.error("remove-rule RULE_ID (see: maildata categories rules)")
        if not cats.remove_rule(args.values[0]):
            parser.error("No category rule with that id (see: maildata categories rules). Whitelist rules are changed in the web app.")
        print(f"Removed. Emails already categorised that changed: {cats.apply_rules()['changed']:,}")
    else:
        res = cats.summary()
        print(f"{res['categorized']:,} of {res['emails']:,} emails have categories; "
              f"starred is unknown for {res['starred_unknown']:,} of them.")
        for name, count in res["counts"].items():
            print(f"  {name:<16} {count:,}")


def _database_command(parser, args):
    from maildata import config
    from maildata.lake_db import LakeError, copy_local_database, use_database
    from maildata.warehouse_import import WarehouseImportError, import_mailboxes

    def progress(proc, tot, msg):
        print(f"\r[{proc:,}/{tot:,}] {msg[:65]:<65}", end="", flush=True)

    moving = args.command == "move-to-ducklake"
    if moving and config.DATABASE == "ducklake":
        sys.exit("MailData already uses DuckLake. New mail goes to the Warehouse with: maildata warehouse-import")
    try:
        if moving:
            res = import_mailboxes(progress=progress)
            print(f"\n{res['message']}")
            for path, reason in list(res["errors"].items())[:20]:
                print(f"  {path}: {reason}")
            if res["errors"]:
                sys.exit("Not switched, because of the problems above. Run the command again to continue.")
        if moving or args.action == "copy":
            copy_local_database(replace=args.replace, progress=print)
        if moving or args.action == "use":
            kind = "ducklake" if moving else args.kind
            if not kind:
                parser.error("database use: choose duckdb or ducklake")
            use_database(kind)
            print(f"MailData now uses {kind}. Restart the web app if it is running.")
            if kind == "duckdb":
                print("The local file doesn't have changes made in DuckLake.")
        elif args.action == "show":
            from maildata.db import get_stats

            where = f"{config.DUCKLAKE_BASE_URL}, project {config.DUCKLAKE_DATABASE_PROJECT}" if config.DATABASE == "ducklake" else config.DB_FILE
            print(f"{config.DATABASE}: {where}")
            print(f"{get_stats()['total_emails']:,} emails")
    except (LakeError, WarehouseImportError) as exc:
        sys.exit(f"\nStopped: {exc}")


def main():
    parser = argparse.ArgumentParser(
        prog="maildata",
        description="MailData: High-performance email intelligence, conversation threading, vector search, and archival platform built on DuckDB."
    )
    subparsers = parser.add_subparsers(dest="command", help="Available subcommands")

    # 1. Web subcommand
    web_parser = subparsers.add_parser("web", help="Start the MailData web dashboard interface")
    web_parser.add_argument("--host", default=None, help="Host address to bind to")
    web_parser.add_argument("--port", type=int, default=None, help="Port to bind to")
    web_parser.add_argument("--debug", action="store_true", help="Enable Flask debug mode")

    # 2. Stats subcommand
    subparsers.add_parser("stats", help="Display DuckDB database metrics and category breakdown")

    # 3. AI Rescan subcommand
    ai_parser = subparsers.add_parser("ai-rescan", help="Rescan emails with local Gemma 2 9B Ollama model")
    ai_parser.add_argument("--mode", choices=["unprocessed", "suspicious", "all"], default="unprocessed")
    ai_parser.add_argument("--limit", type=int, default=100, help="Maximum emails to rescan")
    ai_parser.add_argument("--model", default="gemma2:9b", help="Ollama model identifier")

    # 4. Postgres subcommand
    pg_parser = subparsers.add_parser("postgres", help="Ingest mbox files into PostgreSQL")
    pg_parser.add_argument("-m", "--mbox", help="Path to single mbox file")
    pg_parser.add_argument("-d", "--dir", default="./MailBoxData", help="Path to mbox directory")
    pg_parser.add_argument("--url", help="PostgreSQL connection string")

    # 5. Archive subcommand
    arch_parser = subparsers.add_parser("archive", help="Save mail from the mail servers, then move it to their Trash",
        description="Saves the oldest mail of each folder (Junk, Deleted, Archive, Inbox, Sent) that is not stored yet, and sorts it into "
                    "categories. Saved mail is then moved to the server's Trash once its copy is checked. Starred mail stays.")
    arch_parser.add_argument("--account", help="Account ID to archive (default: all configured)")
    arch_parser.add_argument("--limit", type=int, default=50, help="Max emails to archive per folder")
    arch_parser.add_argument("--model", help="The Ollama model that sorts new mail (default: LOCAL_CLASSIFIER_MODEL or gemma2:9b)")
    arch_parser.add_argument("--categories", help="Only move mail in these categories to Trash, for example: marketing,spam")
    arch_parser.add_argument("--dry-run", action="store_true", help="Simulate without modifying server or writing files")
    arch_parser.add_argument("--no-delete", action="store_true", help="Only save; leave the mail servers as they are")

    # 6. OAuth subcommand
    oauth_parser = subparsers.add_parser("oauth", help="Authorize Microsoft account (Hotmail/Outlook) via OAuth 2.0 Device Flow")
    oauth_parser.add_argument("--account", help="Account ID to authorize (default: first Microsoft account found)")

    # 7. Warehouse import subcommand
    imp_parser = subparsers.add_parser(
        "warehouse-import",
        help="Import local mailboxes and their attachments into the DuckLake Warehouse",
        description="Copies MailBoxData into the Warehouse as MailBoxData/<email>/<year>/<month>/<day>/<file>.mbox, with the "
                    "attachments in a folder named after each file. Safe to interrupt and run again.",
    )
    imp_parser.add_argument("--dry-run", action="store_true", help="Only report what would be imported")
    imp_parser.add_argument("--account", help="Only this email address")
    imp_parser.add_argument("--year", help="Only this year, for example 2024")
    imp_parser.add_argument("--limit", type=int, help="Stop after this many mailbox files")
    imp_parser.add_argument("--all-copies", action="store_true", help="Also import exact copies of messages")
    imp_parser.add_argument("--force", action="store_true", help="Import again, replacing what is in the Warehouse")
    imp_parser.add_argument(
        "--delete-local", action="store_true",
        help="Move instead of copy: delete each local mailbox once the server confirms its checksum. "
             "The Warehouse then holds the only copy, so back it up",
    )

    # 7b. Markdown for the mail in the Warehouse
    md_parser = subparsers.add_parser(
        "markdown",
        help="Add attachments, Markdown and JSON to the mail stored before, and use them in the tables",
        description="For each MailBoxData/.../msg_X.mbox, in the Warehouse or with a local database on this computer, adds msg_X/msg_X.md (the message, without quoted "
                    "replies), msg_X/msg_X.json (its metadata) and a .md for each attachment that can be converted. "
                    "Nothing that is there is changed. Then sets the body in the emails table to the Markdown and fills "
                    "email_attachments. Safe to interrupt and run again.",
    )
    md_parser.add_argument("--dry-run", action="store_true", help="Only count the mailboxes to do")
    md_parser.add_argument("--account", help="Only this email address")
    md_parser.add_argument("--year", help="Only this year, for example 2024")
    md_parser.add_argument("--limit", type=int, help="Stop after this many mailboxes")
    md_parser.add_argument("--force", action="store_true", help="Convert again what was done before")
    md_parser.add_argument("--no-silver", action="store_true", help="Only add the files; leave the tables as they are")
    md_parser.add_argument("--to-folder", type=Path, help="Write the files to this local folder instead, to look at them first. "
                                                          "Nothing on the server changes")

    # 7b2. Search index
    index_parser = subparsers.add_parser(
        "index", help="Make stored mail findable by meaning, with the local embedding model",
        description="Indexes the subject, text and attachments of emails not indexed yet. Safe to interrupt and run again.")
    index_parser.add_argument("--limit", type=int, help="Stop after this many emails")
    index_parser.add_argument("--rebuild", action="store_true", help="Also do again the emails indexed with another model")

    # 7b3. Conversations
    thread_parser = subparsers.add_parser(
        "threads", help="Put stored mail into conversations",
        description="New mail joins its conversation when it is saved; this does the same for mail stored before.")
    thread_parser.add_argument("--all", action="store_true", help="Link all mail again, also what is in a conversation. Older versions "
                                                                  "joined all mail with the same subject; this takes it apart")
    thread_parser.add_argument("--dry-run", action="store_true", help="Only say how much would change")

    # 7c. Categories
    cat_parser = subparsers.add_parser(
        "categories",
        help="True/false categories for each email (work, bank, spam, ...), from your rules and the local AI",
        description="run: let the local AI (Ollama) decide the categories of emails not done yet; safe to interrupt. "
                    "flags: ask the mail servers, read-only, which stored emails are starred/flagged and which folders hold them. "
                    "rules / add-rule / remove-rule: addresses or domains that always turn a category on. "
                    "stats: how many emails are in each category.",
    )
    cat_parser.add_argument("action", choices=["run", "recheck", "flags", "rules", "add-rule", "remove-rule", "stats"])
    cat_parser.add_argument("values", nargs="*", help="add-rule CATEGORY PATTERN [NOTES]; remove-rule RULE_ID; recheck [CATEGORY]")
    cat_parser.add_argument("--before", help="recheck: leave out emails done since this time, to go on with a stopped one")
    cat_parser.add_argument("--limit", type=int, help="run: stop after this many emails")
    cat_parser.add_argument("--force", action="store_true", help="run: decide again the emails done before")
    cat_parser.add_argument("--dry-run", action="store_true", help="run: decide, but write nothing; show the counts")
    cat_parser.add_argument("--model", help="run: the Ollama model (default: LOCAL_CLASSIFIER_MODEL or gemma2:9b)")
    cat_parser.add_argument("--parallel", type=int, default=1, help="run: emails to ask the AI about at once (default 1). "
                                                                    "Start Ollama with OLLAMA_NUM_PARALLEL set to the same number")
    cat_parser.add_argument("--account", help="flags: only this account (its id, address or provider)")

    # 8. Database subcommand
    db_parser = subparsers.add_parser(
        "database",
        help="Show or change the database: local DuckDB (one user) or shared DuckLake (more users)",
    )
    db_parser.add_argument(
        "action", nargs="?", choices=["show", "copy", "use"], default="show",
        help="show (default); copy the local database to DuckLake and compare them; or use one of the two",
    )
    db_parser.add_argument("kind", nargs="?", choices=["duckdb", "ducklake"], help="For 'use'")
    db_parser.add_argument("--replace", action="store_true", help="For 'copy': overwrite what the shared database holds")

    # 9. Everything at once
    move_parser = subparsers.add_parser(
        "move-to-ducklake",
        help="Import all mail into the Warehouse, copy the database to DuckLake, then switch to it",
        description="Runs warehouse-import, database copy and database use ducklake. Switches only if every step "
                    "succeeded. Nothing local is deleted. Stop the MailData web app first.",
    )
    move_parser.add_argument("--replace", action="store_true", help="Overwrite what the shared database holds")

    args = parser.parse_args()

    if args.command == "web" or args.command is None:
        # Default to web interface if no arguments or 'web' specified
        from maildata import create_app
        from maildata.config import FLASK_HOST, FLASK_PORT, FLASK_DEBUG

        host = args.host if getattr(args, "host", None) else FLASK_HOST
        port = args.port if getattr(args, "port", None) else FLASK_PORT
        debug = args.debug if getattr(args, "debug", False) else FLASK_DEBUG

        app = create_app()
        print("=" * 60)
        print("  MailData • DuckDB Vector Search & Archival Intelligence")
        print(f"  Web Interface running at: http://{host}:{port}")
        print("=" * 60)
        app.run(host=host, port=port, debug=debug)

    elif args.command == "stats":
        from maildata.db import get_stats, get_email_status_counts, get_category_groups
        stats = get_stats()
        status_counts = get_email_status_counts()
        cats = get_category_groups()

        print("=" * 60)
        print("  MailData System Statistics")
        print("=" * 60)
        print(f"Total Emails:        {stats['total_emails']:,}")
        print(f"Archived:            {status_counts['archived']:,}")
        print(f"Active / Unarchived: {status_counts['unarchived']:,}")
        print(f"Suspicious Threats:  {status_counts['suspicious']:,}")
        print(f"Crypto Wallets:      {stats['wallets_count']:,}")
        print(f"Vector Embeddings:   {stats['embeddings_count']:,}")
        print("\nCategory Breakdown:")
        for c in cats[:10]:
            print(f"  - {c['label']:<28} {c['count']:>6,} ({c['percentage']:>4.1f}%)")

    elif args.command == "ai-rescan":
        from maildata.scam_detector import rescan_emails_with_ai

        def progress(proc, tot, msg):
            print(f"\r[{proc}/{tot}] {msg[:60]:<60}", end="", flush=True)

        print(f"Rescanning up to {args.limit} emails (mode: {args.mode}) using {args.model}...")
        result = rescan_emails_with_ai(
            mode=args.mode,
            limit=args.limit,
            model=args.model,
            progress_callback=progress
        )
        print(f"\n{result.get('message', 'Complete.')}")

    elif args.command == "postgres":
        import mbox2postgres
        sys.argv = ["mbox2postgres.py"]
        if args.mbox:
            sys.argv.extend(["--mbox", args.mbox])
        if args.dir:
            sys.argv.extend(["--dir", args.dir])
        if args.url:
            sys.argv.extend(["--url", args.url])
        mbox2postgres.main()

    elif args.command == "archive":
        from maildata.config import get_configured_accounts
        from maildata.archiver import run_smart_archival
        from maildata.mail_store import clean_categories

        try:
            categories = clean_categories(args.categories)
        except ValueError as exc:
            sys.exit(str(exc))
        accounts = get_configured_accounts()
        if not accounts:
            print("No configured email accounts found. Please add credentials in .env or via web interface.")
            return

        target_accs = [a for a in accounts if a.get("id") == args.account] if args.account else accounts
        if not target_accs:
            print(f"Account '{args.account}' not found.")
            return

        def progress(proc, tot, msg):
            print(f"\r[{proc}/{tot}] {msg[:65]:<65}", end="", flush=True)

        for acc in target_accs:
            print(f"\nArchiving account: {acc.get('name')} ({acc.get('username')})")
            res = run_smart_archival(
                account=acc,
                delete_from_server=not args.no_delete,
                dry_run=args.dry_run,
                max_emails_per_folder=args.limit,
                model=args.model,
                categories=categories,
                progress_callback=progress
            )
            print(f"\n{res.get('message')}")

    elif args.command == "warehouse-import":
        from maildata.warehouse_import import WarehouseImportError, import_mailboxes

        def progress(proc, tot, msg):
            print(f"\r[{proc:,}/{tot:,}] {msg[:65]:<65}", end="", flush=True)

        try:
            res = import_mailboxes(
                account=args.account, year=args.year, limit=args.limit, all_copies=args.all_copies,
                dry_run=args.dry_run, force=args.force, delete_local=args.delete_local, progress=progress,
            )
        except WarehouseImportError as exc:
            print(f"\nImport stopped: {exc}\nRun the command again to continue.")
            sys.exit(1)
        print(f"\n{res['message']}")
        for path, reason in list(res["errors"].items())[:20]:
            print(f"  {path}: {reason}")
        if res["errors"]:
            sys.exit(1)

    elif args.command == "markdown":
        from maildata.warehouse_import import WarehouseImportError
        from maildata.warehouse_markdown import add_markdown, summary_lines

        def progress(proc, tot, msg):
            print(f"\r[{proc:,}/{tot:,}] {msg[:65]:<65}", end="", flush=True)

        from maildata import config
        if config.DATABASE == "duckdb" and not args.to_folder:
            from maildata.warehouse_import import find_mailboxes, prepare_local

            found = find_mailboxes(args.account, args.year)[:args.limit]
            if args.dry_run:
                print(f"{len(found):,} mailboxes on this computer would be checked.")
                return
            if args.no_silver:
                sys.exit("--no-silver is only for mail in the Warehouse.")
            res = prepare_local(found, body=True, force=args.force, progress=progress)
            print(f"\n{res['mailboxes']:,} mailboxes done, {res['already_done']:,} were done before. "
                  f"{res['attachments']:,} attachments, {res['converted']:,} converted to Markdown.")
            for path, reason in list(res["errors"].items())[:20]:
                print(f"  {path}: {reason}")
            sys.exit(1 if res["errors"] else 0)
        try:
            res = add_markdown(
                account=args.account, year=args.year, limit=args.limit, dry_run=args.dry_run, force=args.force,
                silver=not args.no_silver, to_folder=args.to_folder, progress=progress,
            )
        except (WarehouseImportError, RuntimeError) as exc:
            print(f"\nStopped: {exc}\nRun the command again to continue.")
            sys.exit(1)
        print()
        print("\n".join(summary_lines(res)))
        for path, reason in list(res["errors"].items())[:20]:
            print(f"  {path}: {reason}")
        if res["errors"]:
            sys.exit(1)

    elif args.command == "threads":
        from contextlib import closing
        from maildata.db import get_db, init_db
        from maildata.threading_engine import link_threads

        init_db()
        with closing(get_db()) as con:
            res = link_threads(con, everything=args.all, dry_run=args.dry_run)
        print(f"{res['linked']:,} emails {'would be' if args.dry_run else 'were'} linked to another conversation than before.")

    elif args.command == "index":
        from maildata.embeddings import index_emails

        try:
            done = index_emails(args.limit, rebuild=args.rebuild, progress=lambda n, t, m: print(f"\r[{n:,}/{t:,}] {m}", end="", flush=True))
        except RuntimeError as exc:
            sys.exit(f"\nStopped: {exc}")
        print(f"\nIndexed {done:,} emails.")

    elif args.command == "categories":
        _categories_command(cat_parser, args)

    elif args.command in ("database", "move-to-ducklake"):
        _database_command(parser, args)

    elif args.command == "oauth":
        import time
        from maildata.config import get_configured_accounts
        from maildata.oauth import initiate_microsoft_device_code, poll_microsoft_device_token, save_account_oauth_tokens

        accounts = get_configured_accounts()
        acc_id = args.account
        if not acc_id:
            ms_acc = next((a for a in accounts if a.get("provider") in ("hotmail", "outlook") or "hotmail" in a.get("username", "").lower() or "outlook" in a.get("username", "").lower()), None)
            if not ms_acc:
                print("No Microsoft/Hotmail account found in configuration.")
                return
            acc_id = ms_acc["id"]

        acc = next((a for a in accounts if a.get("id") == acc_id), None)
        if not acc:
            print(f"Account '{acc_id}' not found.")
            return

        print("=" * 65)
        print("  Microsoft Modern Authentication (OAuth 2.0 Device Flow)")
        print(f"  Account: {acc.get('name')} ({acc.get('username')})")
        print("=" * 65)
        print("\nInitiating Microsoft Device Code Flow...")
        try:
            flow = initiate_microsoft_device_code()
            print(f"\n1. Open your web browser to: \033[1;34m{flow['verification_uri']}\033[0m")
            print(f"2. Enter the code:            \033[1;32m{flow['user_code']}\033[0m")
            print(f"3. Sign in as '{acc.get('username')}' and grant permissions.\n")
            print("Waiting for browser authorization...", end="", flush=True)

            interval = flow.get("interval", 5)
            device_code = flow["device_code"]
            start_time = time.time()
            expires_in = flow.get("expires_in", 900)

            while time.time() - start_time < expires_in:
                time.sleep(interval)
                res = poll_microsoft_device_token(device_code)
                status = res.get("status")
                if status == "success":
                    save_account_oauth_tokens(acc_id, res)
                    print(f"\n\n\033[1;32m✓ Successfully authenticated via OAuth 2.0!\033[0m")
                    print(f"Account '{acc.get('name')}' is now authorized and ready for live IMAP sync & archival.")
                    break
                elif status == "pending":
                    print(".", end="", flush=True)
                else:
                    print(f"\n\n\033[1;31m✗ Authorization failed: {res.get('error')}\033[0m")
                    break
        except Exception as e:
            print(f"\n\033[1;31m✗ Error during OAuth initiation: {e}\033[0m")
            sys.exit(1)


if __name__ == "__main__":
    main()
