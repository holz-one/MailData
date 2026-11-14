#!/usr/bin/env uv run
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "beautifulsoup4>=4.12.0",
#     "pandas>=2.2.0",
#     "psycopg2-binary>=2.9.9",
#     "sqlalchemy>=2.0.30",
# ]
# ///
"""
MailData PostgreSQL Ingestion Utility (mbox2postgres.py)
=========================================================
Migrates standard UNIX mbox files or MailBoxData directories into a
PostgreSQL database with schema creation, conversation threading fields,
and clean text extraction.

Usage:
    # Ingest a single mbox file:
    uv run mbox2postgres.py --mbox ./my_mail.mbox --dbname maildata

    # Ingest entire MailBoxData directory tree:
    uv run mbox2postgres.py --dir ./MailBoxData --dbname maildata --create-schema

    # Provide connection string directly:
    uv run mbox2postgres.py --url postgresql://postgres:password@localhost:5432/maildata --dir ./MailBoxData

Author: A. K. Holz <salamcast@gmail.com>
License: BSD-3-Clause
"""

import argparse
import email
from email.header import decode_header
import glob
import hashlib
import mailbox
import os
import re
import sys
import warnings
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning
import pandas as pd
from sqlalchemy import create_engine, text

warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)


# ==============================================================================
# Text Cleaning & MIME Decoding Utilities
# ==============================================================================

def decode_mime_words(raw_header: str | None) -> str:
    """Decodes RFC 2047 MIME encoded-word strings into readable UTF-8 text."""
    if not raw_header:
        return ""
    try:
        decoded_fragments = decode_header(raw_header)
        result_parts = []
        for fragment, encoding in decoded_fragments:
            if isinstance(fragment, bytes):
                encoding = encoding or "utf-8"
                try:
                    result_parts.append(fragment.decode(encoding, errors="replace"))
                except (LookupError, UnicodeDecodeError):
                    result_parts.append(fragment.decode("utf-8", errors="replace"))
            else:
                result_parts.append(str(fragment))
        return " ".join(result_parts).strip()
    except Exception:
        return str(raw_header).strip()


def extract_email_address(text_val: str | None) -> str:
    """Extracts first valid email address from a string, or returns a sanitized fallback."""
    if not text_val:
        return "unknown@local.invalid"
    email_pattern = r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}"
    matches = re.findall(email_pattern, text_val)
    return matches[0] if matches else text_val.strip()


def strip_quoted_replies(body_text: str) -> str:
    """Removes quoted reply lines (lines starting with '>') and standard email forward blocks."""
    lines = body_text.splitlines()
    clean_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(">"):
            continue
        if re.match(r"^-{2,}\s*(Original|Forwarded) Message\s*-{2,}", stripped, re.I):
            break
        if re.match(r"^On\s+.+wrote:$", stripped, re.I):
            break
        clean_lines.append(line)
    return "\n".join(clean_lines).strip()


def clean_html_to_plain_text(html_content: str) -> str:
    """Converts HTML email bodies into clean plaintext."""
    if not html_content:
        return ""
    soup = BeautifulSoup(html_content, "html.parser")
    # Remove script and style elements
    for element in soup(["script", "style"]):
        element.decompose()
    raw_text = soup.get_text(separator="\n")
    # Clean blank lines
    return "\n".join(line.strip() for line in raw_text.splitlines() if line.strip())


def extract_message_body(msg: mailbox.mboxMessage | email.message.Message) -> tuple[str, str]:
    """
    Extracts (raw_body, clean_body) from an email message.
    raw_body preserves full text, clean_body strips HTML tags and quoted reply noise.
    """
    body_parts = []
    html_parts = []

    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            cdisp = str(part.get("Content-Disposition", ""))
            if "attachment" in cdisp.lower():
                continue
            payload = part.get_payload(decode=True)
            if payload:
                charset = part.get_content_charset() or "utf-8"
                try:
                    text_str = payload.decode(charset, errors="replace")
                except (LookupError, UnicodeDecodeError):
                    text_str = payload.decode("utf-8", errors="replace")
                
                if ctype == "text/plain":
                    body_parts.append(text_str)
                elif ctype == "text/html":
                    html_parts.append(text_str)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                body_parts.append(payload.decode(charset, errors="replace"))
            except Exception:
                body_parts.append(payload.decode("utf-8", errors="replace"))

    raw_body = "\n".join(body_parts) if body_parts else ("\n".join(html_parts) if html_parts else "")
    if html_parts and not body_parts:
        raw_body = clean_html_to_plain_text("\n".join(html_parts))

    clean = strip_quoted_replies(raw_body)
    return raw_body, clean


def parse_date_to_timestamp(date_str: str | None) -> datetime:
    """Parses arbitrary email date headers into UTC timezone-aware datetimes."""
    if not date_str:
        return datetime.now(timezone.utc)
    # Strip trailing parenthetical zone notes like (EDT)
    cleaned = re.sub(r"\s*\([A-Za-z]{3,}\)$", "", date_str).strip()
    try:
        dt = parsedate_to_datetime(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        try:
            return datetime.strptime(cleaned, "%a, %d %b %Y %H:%M:%S %z").astimezone(timezone.utc)
        except Exception:
            return datetime.now(timezone.utc)


def compute_message_id(msg: mailbox.mboxMessage | email.message.Message, mbox_source: str, index: int) -> str:
    """Returns canonical Message-ID or computes a deterministic hash if missing."""
    mid = msg.get("Message-ID") or msg.get("Message-Id")
    if mid:
        return str(mid).strip().strip("<>")
    seed = f"{mbox_source}_{index}_{msg.get('Date', '')}_{msg.get('From', '')}_{msg.get('Subject', '')}"
    return "gen_" + hashlib.sha256(seed.encode("utf-8", errors="ignore")).hexdigest()[:24]


# ==============================================================================
# PostgreSQL Schema Setup
# ==============================================================================

CREATE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS emails (
    id VARCHAR(128) PRIMARY KEY,
    mbox_source TEXT NOT NULL,
    date TIMESTAMPTZ NOT NULL,
    sender TEXT,
    recipient TEXT,
    subject TEXT,
    body TEXT,
    clean_body TEXT,
    category TEXT DEFAULT 'unclassified',
    is_suspicious BOOLEAN DEFAULT FALSE,
    scam_type TEXT,
    is_archived BOOLEAN DEFAULT TRUE,
    message_id TEXT,
    in_reply_to TEXT,
    thread_id TEXT,
    thread_depth INTEGER DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_emails_date ON emails (date DESC);
CREATE INDEX IF NOT EXISTS idx_emails_sender ON emails (sender);
CREATE INDEX IF NOT EXISTS idx_emails_recipient ON emails (recipient);
CREATE INDEX IF NOT EXISTS idx_emails_category ON emails (category);
CREATE INDEX IF NOT EXISTS idx_emails_thread_id ON emails (thread_id);
CREATE INDEX IF NOT EXISTS idx_emails_is_archived ON emails (is_archived);
CREATE INDEX IF NOT EXISTS idx_emails_mbox_source ON emails (mbox_source);
"""


def init_postgres_schema(engine) -> None:
    """Initializes tables and indexes in the PostgreSQL database."""
    print("Ensuring PostgreSQL schema and indexes exist...")
    with engine.begin() as conn:
        for stmt in CREATE_SCHEMA_SQL.strip().split(";"):
            cleaned = stmt.strip()
            if cleaned:
                conn.execute(text(cleaned))
    print("PostgreSQL schema ready.")


# ==============================================================================
# Ingestion Core
# ==============================================================================

def ingest_mbox_file(
    file_path: Path,
    engine,
    batch_size: int = 500,
    relative_root: Path | None = None
) -> int:
    """Ingests a single .mbox file into PostgreSQL."""
    rel_path = str(file_path.relative_to(relative_root)) if relative_root else str(file_path)
    print(f"Reading: {rel_path}...")

    try:
        mbox = mailbox.mbox(str(file_path))
    except Exception as e:
        print(f"Error opening mbox file {file_path}: {e}", file=sys.stderr)
        return 0

    records = []
    total_inserted = 0

    for idx, msg in enumerate(mbox):
        try:
            subject = decode_mime_words(msg.get("subject", "(No Subject)"))
            sender = extract_email_address(decode_mime_words(msg.get("from", "")))
            recipient = extract_email_address(decode_mime_words(msg.get("to", "")))
            dt = parse_date_to_timestamp(msg.get("date"))
            raw_body, clean_body = extract_message_body(msg)
            msg_id = compute_message_id(msg, rel_path, idx)
            in_reply_to = str(msg.get("in-reply-to", "")).strip().strip("<>") or None

            record_id = hashlib.sha256(f"{rel_path}:{idx}:{msg_id}".encode()).hexdigest()[:32]

            records.append({
                "id": record_id,
                "mbox_source": rel_path,
                "date": dt,
                "sender": sender,
                "recipient": recipient,
                "subject": subject,
                "body": raw_body,
                "clean_body": clean_body,
                "category": "unclassified",
                "is_suspicious": False,
                "scam_type": None,
                "is_archived": True,
                "message_id": msg_id,
                "in_reply_to": in_reply_to,
                "thread_id": msg_id,
                "thread_depth": 0,
            })

            if len(records) >= batch_size:
                _flush_batch(engine, records)
                total_inserted += len(records)
                records = []
        except Exception as err:
            print(f"Warning: skipped message {idx} in {rel_path}: {err}", file=sys.stderr)

    if records:
        _flush_batch(engine, records)
        total_inserted += len(records)

    return total_inserted


def _flush_batch(engine, records: list[dict]) -> None:
    """Inserts a batch of records using SQLAlchemy on conflict do nothing."""
    if not records:
        return
    insert_sql = text("""
        INSERT INTO emails (
            id, mbox_source, date, sender, recipient, subject, body, clean_body,
            category, is_suspicious, scam_type, is_archived, message_id,
            in_reply_to, thread_id, thread_depth
        ) VALUES (
            :id, :mbox_source, :date, :sender, :recipient, :subject, :body, :clean_body,
            :category, :is_suspicious, :scam_type, :is_archived, :message_id,
            :in_reply_to, :thread_id, :thread_depth
        )
        ON CONFLICT (id) DO UPDATE SET
            mbox_source = EXCLUDED.mbox_source,
            subject = EXCLUDED.subject,
            clean_body = EXCLUDED.clean_body;
    """)
    with engine.begin() as conn:
        conn.execute(insert_sql, records)


# ==============================================================================
# CLI Entry Point
# ==============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="MailData PostgreSQL Ingestion Utility (mbox2postgres)"
    )
    parser.add_argument("-m", "--mbox", help="Path to single .mbox file")
    parser.add_argument("-d", "--dir", help="Path to directory containing .mbox files (e.g. MailBoxData)")
    parser.add_argument("--url", default=os.getenv("DATABASE_URL"), help="Full PostgreSQL connection URL (e.g. postgresql://user:pass@host:5432/dbname)")
    parser.add_argument("--host", default=os.getenv("PGHOST", "localhost"), help="PostgreSQL host")
    parser.add_argument("--port", type=int, default=int(os.getenv("PGPORT", "5432")), help="PostgreSQL port")
    parser.add_argument("--user", default=os.getenv("PGUSER", "postgres"), help="PostgreSQL user")
    parser.add_argument("--password", default=os.getenv("PGPASSWORD", "postgres"), help="PostgreSQL password")
    parser.add_argument("--dbname", default=os.getenv("PGDATABASE", "maildata"), help="PostgreSQL database name")
    parser.add_argument("--create-schema", action="store_true", default=True, help="Create database schema if missing")
    parser.add_argument("--batch-size", type=int, default=500, help="Batch size for DB inserts")

    args = parser.parse_args()

    # Determine connection URL
    db_url = args.url
    if not db_url:
        db_url = f"postgresql+psycopg2://{args.user}:{args.password}@{args.host}:{args.port}/{args.dbname}"

    # Handle interactive prompt if no source provided (backward compatible with mbox2mysql)
    target_mbox = args.mbox
    target_dir = args.dir

    if not target_mbox and not target_dir:
        interactive_target = input("Enter .mbox file or directory path (default: ./MailBoxData): ").strip()
        if not interactive_target:
            interactive_target = "./MailBoxData"
        path = Path(interactive_target)
        if path.is_file():
            target_mbox = str(path)
        else:
            target_dir = str(path)

    print("=" * 60)
    print("  MailData PostgreSQL Ingestion Utility")
    print(f"  Target DB: {db_url.split('@')[-1] if '@' in db_url else db_url}")
    print("=" * 60)

    try:
        engine = create_engine(db_url, pool_pre_ping=True)
    except Exception as e:
        print(f"Database connection error: {e}", file=sys.stderr)
        sys.exit(1)

    if args.create_schema:
        init_postgres_schema(engine)

    total_count = 0
    if target_mbox:
        p = Path(target_mbox)
        if not p.exists():
            print(f"Error: file not found: {p}", file=sys.stderr)
            sys.exit(1)
        total_count = ingest_mbox_file(p, engine, batch_size=args.batch_size)
    elif target_dir:
        p = Path(target_dir)
        if not p.exists():
            print(f"Error: directory not found: {p}", file=sys.stderr)
            sys.exit(1)
        
        mbox_files = sorted(list(p.rglob("*.mbox")))
        if not mbox_files:
            print(f"No .mbox files found in {p}")
            sys.exit(0)

        print(f"Found {len(mbox_files)} .mbox file(s) in {p}. Ingesting...")
        for mbox_f in mbox_files:
            count = ingest_mbox_file(mbox_f, engine, batch_size=args.batch_size, relative_root=p.parent)
            total_count += count

    print("=" * 60)
    print(f"  Ingestion Complete: {total_count} email(s) written to PostgreSQL.")
    print("=" * 60)


if __name__ == "__main__":
    main()
