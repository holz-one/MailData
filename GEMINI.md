# GEMINI.md — MailData Project Guide

Local-first email intelligence, conversation threading, vector search, threat hunting, and DuckLake archival platform (`v2.0.0`, BSD-3-Clause).

---

## 1. Tech Stack & Environment

- **Runtime**: Python `>=3.11` (CI tests 3.11, 3.12, 3.13; `run_web.py` PEP 723 header specifies `>=3.12`).
- **Package Management**: `uv` (`.venv/` or `uv run`) or `pip` with `pyproject.toml` / `requirements.txt`.
- **Web Stack**: Flask `>=3.0.0` (`create_app()` in `maildata/__init__.py`), Jinja2 templates + Tailwind CSS CDN (`maildata/templates/base.html`).
- **Databases & Storage**:
  - Local DuckDB (`duckdb>=1.1.0`) single-writer store at `databases/emails.duckdb`.
  - Hierarchical single-message `.mbox` archive at `MailBoxData/<account>/YYYY/MM/DD/msg_<HHMMSS>_<hash>.mbox`.
  - Remote DuckLake Lakehouse & Warehouse (`https://ducklake.lab.holz.one`, project `maildata`) via `ducklake_client.py`.
  - Optional PostgreSQL export (`mbox2postgres.py` via `psycopg2-binary`, `sqlalchemy`).
- **Local AI & Search**: Ollama (`http://localhost:11434`) running `gemma2:9b` (fallback `qwen2.5:7b`) and `embeddinggemma-2` (768-dim vectors; optional `GEMINI_API_KEY` fallback).

---

## 2. Essential Commands

```bash
# Setup (creates .venv, links maildata CLI, pulls Ollama models, runs init_db)
bash install.sh
# Or manual editable install with Postgres & dev tools:
uv pip install -e ".[all,dev]"   # or: pip install -e ".[all,dev]"

# Development web server (http://127.0.0.1:5000)
python run_web.py                # or: uv run run_web.py / maildata web

# Offline AI multi-agent pipeline (default: threats + categorizer on ./MailBoxData, no limit)
python scripts/run_ai_agents.py --all
python scripts/run_ai_agents.py --threads --limit 25

# Linting & Type-Checking
ruff check .                     # Dev dependency; no pyproject [tool.ruff] section yet
# Type-checking: None configured (no mypy/pyright in pyproject.toml or CI)

# Tests & Package Build Verification
pytest -v
python -c "import maildata" && python -m maildata.cli --help
python -m build && python -m twine check dist/*
```

---

## 3. Repository Architecture

```text
MailData/
├── app.py / run_web.py          # Flask entrypoints (host/port from .env via config.py)
├── ducklake_client.py           # Zero-dependency stdlib REST SDK for remote DuckLake/Warehouse
├── mbox2postgres.py             # PostgreSQL migration utility
├── maildata/
│   ├── __init__.py              # create_app(): init_db() + 5 Flask Blueprints
│   ├── cli.py                   # `maildata` unified CLI (web, stats, ai-rescan, postgres, archive, oauth)
│   ├── config.py                # Paths (BASE_DIR, DB_FILE), .env loading, accounts.json, get_ducklake_client()
│   ├── db.py                    # DuckDB schema (init_db), queries, whitelist rules, nanobind exit hook
│   ├── lake_db.py               # DuckLake connection over HTTPS, copy of the local database, switching
│   ├── job_queue.py             # Sequential JobQueue singleton (prevents DuckDB writer locks)
│   ├── parser.py / migrator.py  # RFC822/mbox parsing & MailBoxData/<acct>/YYYY/MM/DD/ writer
│   ├── imap_client.py / oauth.py# SSL IMAP sync & OAuth2 device flow
│   ├── threading_engine.py      # Conversation grouping & body cleaning
│   ├── embeddings.py            # Ollama embeddinggemma-2 / Gemini embeddings
│   ├── scam_detector.py         # Heuristic threat scoring, Tesseract OCR, whitelist cache
│   ├── security.py              # URL/Punycode checks, tracking pixel blocking, HTML/SVG sanitization
│   ├── ducklake_service.py      # Category-partitioned Parquet archival & Warehouse sync/migration
│   ├── warehouse_import.py      # MailBoxData into the Warehouse, with attachments, Markdown and JSON
│   ├── mail_markdown.py         # Message -> Markdown (no quoted replies) + JSON metadata; attachment Converter
│   ├── convert_worker.py        # Separate process: MarkItDown, pdftotext, LibreOffice, OpenDocument, with limits
│   ├── warehouse_markdown.py    # `maildata markdown`: Markdown for mail already in the Warehouse; silver rows
│   ├── agents/                  # BaseAgent, AgentOrchestrator, ThreatHunting/Categorization/ThreadInsights/Archival
│   ├── routes/                  # Flask Blueprints: main, search, accounts, server_browser, lakehouse
│   └── templates/               # Tailwind Jinja2 views extending base.html
├── scripts/                     # Batch maintenance, run_ai_agents.py & the old mbox2db.py (see docs/12-old-mailbox-loader.md)
├── docs/                        # Documentation, numbered in reading order; README.md is the short overview
└── tests/                       # pytest suites (test_ducklake_integration.py, test_server_browser_archive.py)
```

---

## 4. Coding & Style Conventions

- **Single-Writer DuckDB Safety**: Execute **all** long-running writes (IMAP sync, server purge, AI scans, deduplication, DuckLake archival) sequentially via `maildata.job_queue.job_queue.enqueue(name=..., func=..., job_type=...)` with `progress_callback(processed, total, step)`. Always close `get_db()` connections in `try/finally`.
- **AI Agent Boundaries**: `BaseAgent` defaults to `gemma2:9b` -> `qwen2.5:7b` (`OLLAMA_HOST`). Consult `email_whitelist` before flagging threats (`*mahdilaw.com` -> `legal`), maintain strict `work`/`legal` and `banking`/`finance` separation, keep `ThreadInsightsAgent` opt-in, and skip promotional categories (`marketing_sales`, `newsletters`, `subscriptions`, `spam`, `scam_fraud`).
- **DuckLake Storage Rules**: Partition structured metadata into category-named Parquet tables via `sanitize_category_table(category)` (never monolithic `maildata_emails`); cross-category SQL uses `emails_source()` (a union over `silver.<project>.<category>`). Raw mail goes to the Warehouse only through `maildata/warehouse_import.py`, as `MailBoxData/<email>/YYYY/MM/DD/msg_*.mbox` with attachments in `msg_*/`. That folder also holds `msg_*.md` (the message without quoted replies), `msg_*.json` (its metadata) and `<attachment stem>.md` for each attachment that converts; the originals are never changed. Pictures, audio and video are never converted, and audio must never go to MarkItDown's speech service. `emails.body` is the message's Markdown; `email_attachments` holds the attachments' Markdown. Categories are true/false columns in `email_categories` (`maildata/categories.py`): rules (`category_rules`, plus mapped `email_whitelist` rules) turn a category on for a matching sender or recipient, the local AI decides the rest, `by_rule`/`by_ai` keep the two apart, and `starred_flagged` comes only from IMAP flags (`email_server_state`), never from the AI; empty means unknown. Reading servers for flags must stay read-only (EXAMINE, BODY.PEEK).
- **Two Databases**: `MAILDATA_DATABASE` selects local DuckDB or shared DuckLake (`maildata/lake_db.py`). SQL must work in both: connect with `get_db()`, write with `upsert()`/`update_rows()`, define columns only in `db.TABLES`, and avoid `INSERT OR REPLACE`, temp tables and multi-call transactions. Run `tests/test_databases.py`.
- **Zero-Trust Email Rendering**: Never inject raw untrusted HTML into templates; serve sanitized bodies via `/emails/<id>/html` (`maildata/security.py`), gate external URLs through `/security/link-gate`, and sanitize SVG/image attachments.
- **Formatting**: Snake_case modules/functions, PascalCase classes, standard library + type hints (`Optional`, `Dict`, Python 3.11+ unions), concise docstrings, BSD-3-Clause file headers on new modules.

---

## 5. Agent Workflow Rules

1. **Implementation Plan Required**: Create and present an Implementation Plan artifact before executing any multi-file code or configuration change.
2. **Pre-Completion Verification**: Run `pytest -v` (and `ruff check .` if installed) after edits and report exact observed pass/skip/fail counts. Mock `IMAPSyncClient` in route tests; tests must not contact the live DuckLake server.
3. **Protected Secrets & Data**: **Never** edit, commit, or expose `.env`, `accounts.json`, `databases/`, `MailBoxData/`, or `private_docs/`. Always use `.env.example` and `is_valid_credential()` placeholders for documentation/tests.
