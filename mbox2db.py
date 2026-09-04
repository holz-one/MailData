#!/usr/bin/env uv run
# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "beautifulsoup4>=4.12.0",
#     "duckdb>=1.0.0",
#     "pandas>=2.2.3",
# ]
# ///

import glob
import mailbox
import os
import re
import warnings
from datetime import datetime
from pathlib import Path

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning
import duckdb
import pandas as pd

warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)

DB_FILE = "emails.duckdb"

# Fixed BTC regex: P2PKH (1...), P2SH (3...), and Bech32/Bech32m (bc1...)
BTC_REGEX = r"\b(1[a-km-zA-HJ-NP-Z1-9]{25,34}|3[a-km-zA-HJ-NP-Z1-9]{25,34}|bc1[a-z0-9]{38,59})\b"


def clean_html(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    return "\n".join(line.strip() for line in soup.get_text().splitlines() if line.strip())


def strip_replies(text: str) -> str:
    lines = [l for l in text.split("\n") if len(l) > 0 and not l.startswith(">")]
    return "\n".join(lines)


def clean_body(msg: mailbox.Message) -> str:
    if msg.is_multipart():
        body_parts = []
        for part in msg.walk():
            if part.get_content_type() == "text/plain":
                pl = part.get_payload(decode=True)
                if pl:
                    body_parts.append(pl.decode(errors="ignore"))
        body = "\n".join(body_parts)
    else:
        pl = msg.get_payload(decode=True)
        body = pl.decode(errors="ignore") if pl else ""
    return clean_html(strip_replies(body))


def extract_emails(text: str | None) -> list[str]:
    if not text:
        return ["unknown@email_address.uea"]
    return re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", text) or ["unknown@email_address.uea"]


def extract_btc_wallets(text: str) -> list[str]:
    matches = re.findall(BTC_REGEX, text)
    # Filter out empty tuples or matches if regex returns groups
    return list(set(m[0] if isinstance(m, tuple) else m for m in matches if m))


def init_db(con: duckdb.DuckDBPyConnection):
    """Initializes schema ready for future AI classification."""
    con.execute("""
        CREATE TABLE IF NOT EXISTS emails (
            id VARCHAR PRIMARY KEY,
            mbox_source VARCHAR,
            date VARCHAR,
            sender VARCHAR,
            recipient VARCHAR,
            subject VARCHAR,
            body VARCHAR,
            btc_wallets VARCHAR[],
            category VARCHAR,      -- AI Label: marketing, scam, purchase, sales, social
            ai_processed BOOLEAN DEFAULT FALSE
        );
    """)


def resolve_mbox_target(path_str: str) -> Path | None:
    path = Path(path_str)
    if path.is_file():
        return path
    elif path.is_dir():
        inner_mbox = path / "mbox"
        if inner_mbox.is_file():
            return inner_mbox
    return None


def process_mbox_folder(mail_dir: str = "./mail") -> None:
    con = duckdb.connect(DB_FILE)
    init_db(con)

    raw_paths = glob.glob(f"{mail_dir}/**/*.mbox", recursive=True) + glob.glob(f"{mail_dir}/*.mbox")
    
    if not raw_paths:
        print(f"No .mbox targets found in {mail_dir}")
        return

    valid_targets = set()
    for p in raw_paths:
        target = resolve_mbox_target(p)
        if target:
            valid_targets.add(target)

    for mbox_file in valid_targets:
        print(f"Processing: {mbox_file}")
        mbox = mailbox.mbox(str(mbox_file))
        records = []

        for idx, msg in enumerate(mbox):
            sender = extract_emails(msg.get("from"))[0]
            recipient = extract_emails(msg.get("to"))[0]
            subject = str(msg.get("subject", ""))
            body = clean_body(msg)
            
            wallets = extract_btc_wallets(f"{subject}\n{body}")
            
            # Derive source name cleanly (handles path structure gracefully)
            rel_path = mbox_file.relative_to(Path(mail_dir))
            source_name = str(rel_path.parent if rel_path.name == "mbox" else rel_path)
            email_id = f"{source_name}_{idx}".replace("/", "_").replace("\\", "_")

            records.append({
                "id": email_id,
                "mbox_source": source_name,
                "date": str(msg.get("date", "")),
                "sender": sender,
                "recipient": recipient,
                "subject": subject,
                "body": body,
                "btc_wallets": wallets,
                "category": None,
                "ai_processed": False,
            })

        if records:
            df = pd.DataFrame(records)
            con.execute("INSERT OR IGNORE INTO emails SELECT * FROM df")
            print(f"Successfully imported {len(records)} messages from {source_name}")

    con.close()


if __name__ == "__main__":
    process_mbox_folder()
