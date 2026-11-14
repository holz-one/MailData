# MailData: High-Performance Email Intelligence, Threading & Archival Platform

<p align="center">
  <img src="maildata.jpg" alt="MailData - Local AI Email Archiving & Inspection" width="100%">
</p>

**Author:** A. K. Holz (<salamcast@gmail.com>)  
**License:** [BSD 3-Clause](LICENCE.md)  
**Database Engine:** [DuckDB](https://duckdb.org)  
**Primary Database Storage:** `databases/emails.duckdb`

MailData is a high-performance local email intelligence, conversational threading, zero-trust security sanitization, semantic search, and archival platform. It manages large email corpuses by decomposing monolithic `.mbox` files into single-email archival trees, linking complex multi-party conversation threads, stripping repeated reply text, enforcing zero-trust HTML email rendering and anti-phishing link protection, running local AI multi-agents (**Gemma 2 9B** / **Qwen 2.5 7B**), and providing natural language vector similarity search.

---

## Table of Contents

- [Key Architecture & Capabilities](#key-architecture--capabilities)
- [Zero-Trust Security & Privacy Armor](#zero-trust-security--privacy-armor)
- [Local AI Multi-Agent Intelligence System](#local-ai-multi-agent-intelligence-system)
- [Database Structure (`databases/`)](#database-structure-databases)
- [Quick Start & Installation](#quick-start--installation)
- [Web Interface & Navigation](#web-interface--navigation)
- [CLI Reference Guide](#cli-reference-guide)
  - [Offline AI Agent Pipeline (`run_ai_agents.py`)](#1-offline-ai-agent-pipeline-scriptsrun_ai_agentspy)
  - [Unified CLI (`maildata`)](#2-unified-cli-maildata)
  - [Batch Ingestion & IMAP Sync (`mbox2db.py`)](#3-batch-ingestion--imap-sync-mbox2dbpy)
  - [PostgreSQL Migration (`mbox2postgres.py`)](#4-postgresql-migration-mbox2postgrespy)
- [License](#license)

---

## Key Architecture & Capabilities

### 1. Single-Email Archival Tree (`MailBoxData/`)
* Deconstructs monolithic `.mbox` archives into granular, individual single-message `.mbox` files.
* Organized strictly by primary account identity and hierarchical date paths:
  ```text
  MailBoxData/
  ├── salamcast_AT_gmail_com/
  │   └── [year]/[month]/[day]/msg_[time]_[hash].mbox
  ├── newaeon_AT_mac_com/
  │   └── [year]/[month]/[day]/msg_[time]_[hash].mbox
  └── binholz_AT_hotmail_com/
      └── [year]/[month]/[day]/msg_[time]_[hash].mbox
  ```
* Safe unlinking: original monolithic files are preserved until individual message extraction and database synchronization are committed.

### 2. Conversation Threading & Chain Linking Engine
* Analyzes RFC `Message-ID`, `In-Reply-To`, `References`, and normalized subjects to correlate conversational exchanges into canonical `thread_id` groups.
* Calculates chronological reply depth (`thread_depth`), constructing complete parent-child conversation trees.
* Provides interactive conversation timelines in the web UI with direct branch navigation between replies.

### 3. Repeated & Quoted Text Stripping
* Detects and strips reply headers (`On ... wrote:`, `-----Original Message-----`, forwarded blocks, lines starting with `>`, and mobile signatures) into `clean_body`.
* Single-email views display the clean body by default, with an expandable collapsible toggle (*"Show Quoted / Repeated Thread History"*) to view original raw context on demand.

### 4. Semantic Vector Similarity Search
* Natural language vector search using DuckDB's native `array_cosine_similarity` on 768-dimensional embeddings.
* Uses local **[embeddinggemma-2](https://ollama.com/library/embeddinggemma-2)** via Ollama for offline privacy, with fallback to Google's **Gemini API** (`text-embedding-004`).

### 5. Multi-Account IMAP Sync & Modern Auth (OAuth 2.0)
* Live bidirectional IMAP synchronization with SSL and modern security:
  * **iCloud / .Mac / .Me** (`imap.mail.me.com:993`) via App-Specific Passwords.
  * **Google Gmail** (`imap.gmail.com:993`) via App Passwords.
  * **Hotmail / Outlook** (`outlook.office365.com:993`) via **Modern Authentication (OAuth 2.0 / SASL XOAUTH2)** RFC 8628 Device Flow with automatic offline token refresh.
* Granular folder selection (`INBOX`, `Junk`, `Archive`, etc.) with UID tracking.

### 6. Archival Job Queue & Live Progress Monitor
* Thread-safe sequential `JobQueue` ensuring non-blocking background task execution and preventing DuckDB write-lock contention.
* Real-time progress monitoring via Server-Sent Events (SSE) with a slide-over drawer and navbar pulse badge.

---

## Zero-Trust Security & Privacy Armor

MailData implements a multi-layered defense-in-depth security model to safely inspect compromised emails (such as those discovered in dark web breach lists):

```text
                               Incoming Email
                                      │
        ┌─────────────────────────────┼─────────────────────────────┐
        ▼                             ▼                             ▼
  [ Link Guard ]             [ Image Privacy Shield ]      [ Attachment Armor ]
 maildata/security.py           maildata/parser.py           maildata/security.py
        │                             │                             │
 • Anchor text mismatch        • Blocks tracking pixels     • OCR extracts text from
 • Punycode / Homoglyph          by default (web beacons)     image-only scam invoices
 • Direct IP addresses         • CSP: img-src 'self' data:  • Polyglot payload strip
 • Burner TLDs (.xyz, .top)    • One-click "Load Remote       (appended EXEs/ZIPs)
 • Interstitial Warning Gate     Images" UI toggle          • EXIF metadata stripping
                                                            • SVG script decomposition
```

### 1. HTML Email Sanitization & Iframe Isolation
* Server-side AST decomposition completely strips `<script>`, `<iframe>`, `<object>`, `<embed>`, `<applet>`, `<meta>` refresh redirects, `<base>` tag hijacking, and interactive phishing `<form>` elements.
* Decomposes all inline event handlers (`onload`, `onerror`, `onclick`, `onmouseover`, etc.) and eliminates `javascript:`, `vbscript:`, and unauthorized `data:` URI schemes.
* Sandboxed iframe viewing uses `sandbox="allow-popups"` (omitting `allow-same-origin`), forcing the rendered email into an opaque null origin (`origin: null`) with zero access to application state, cookies, or parent DOM.
* Enforces strict HTTP response headers:
  ```http
  Content-Security-Policy: default-src 'none'; script-src 'none'; script-src-elem 'none'; script-src-attr 'none'; style-src 'unsafe-inline' https:; img-src 'self' data: cid:; font-src https: data:; frame-ancestors 'self';
  X-Content-Type-Options: nosniff
  X-Frame-Options: SAMEORIGIN
  ```

### 2. Image Privacy Shield & Tracking Pixel Neutralization (Web Beacons)
* Senders frequently embed 1x1 transparent remote images (`<img src="https://tracker.com/pixel.gif?id=...">`) to track email open times, IP addresses, location, and user-agent headers.
* **Default Remote Image Blocking:** MailData blocks all external HTTP/HTTPS images by default, replacing them with a discrete inline placeholder and enforcing `img-src 'self' data: cid:;` in the browser CSP.
* **"Load Remote Images" Toggle:** A Privacy Shield banner reports how many tracking images were blocked, allowing you to load remote images for a specific email on demand with one click.
* **Safe Local Graphics:** Inline MIME attachments (`cid:`) and safe `data:image` graphics are displayed safely since they reside on local disk and make zero external network requests.

### 3. Attachment Armor & Polyglot Neutralization
* **Polyglot Detection & Stripping:** Detects and strips trailing executable binaries or archives appended after image terminators (JPEG `\xFF\xD9` EOI marker or PNG `IEND` chunk) via Pillow.
* **EXIF Metadata Stripping:** Automatically removes GPS coordinates, camera serials, and potential buffer exploit strings embedded in EXIF tags.
* **SVG Vector Sanitization:** Parses `.svg` attachments with BeautifulSoup to strip embedded `<script>`, `<foreignObject>`, and event handlers before previewing.

### 4. Anti-Phishing Link Gate (`/security/link-gate`)
* Inspects hyperlinks across all messages and flags high-risk phishing vectors:
  * **Anchor Text Mismatch:** Link claims to be `https://paypal.com/signin`, but destination points to `http://evil-phish.xyz`.
  * **Punycode / Homoglyph Spoofing:** Internationalized domain encoding (`xn--...`) mimicking legitimate Latin brand names.
  * **Direct IP Addresses:** Links pointing directly to numeric IPv4/IPv6 addresses (e.g. `http://185.220.101.5/login`).
  * **High-Risk Burner TLDs:** Disposable extensions heavily abused by phishing kits (`.xyz`, `.top`, `.click`, `.loan`, `.work`, `.fit`, `.gq`, etc.).
  * **Open Redirectors:** Cloaked redirectors (`bit.ly`, `tinyurl.com`, search engine redirect parameters).
* External links in emails route through the **Link Gate**, which displays an interstitial warning screen explaining specific risk findings before allowing navigation. Suspicious links are also visually highlighted with a wavy red underline in the email viewer.

---

## Local AI Multi-Agent Intelligence System

MailData features three autonomous local AI agents operating against your local Ollama models (**Gemma 2 9B** or **Qwen 2.5 7B**). They can run individually, grouped in an offline pipeline, or as a continuous background daemon.

### Agent 1: Thread Insights & Conversation Summarizer (`ThreadInsightsAgent`)
* Scans multi-turn conversation chains across your `.mbox` archives.
* Synthesizes complex multi-party discussions into concise 2–3 sentence summaries.
* Extracts **Key Takeaways** (outcomes, decisions, status updates) and **Action Items** (pending tasks, responsible parties).
* Classifies conversation tone (`collaborative`, `formal`, `contentious`, `informational`, `urgent`).
* Stores results in the `thread_summaries` DuckDB table, displayed directly on conversation timelines and the **Thread Insights Dashboard** (`/intelligence/threads`).

### Agent 2: Granular Categorization & Grouping (`CategorizationAgent`)
* Automatically classifies emails and groupings with strict rules:
  * **`work` vs. `legal` (Strictly Separated):**
    * `legal`: Immigration legal counsel (e.g. Mahdilaw), attorneys, court notices, retainer agreements, affidavits, contracts, and NDAs.
    * `work`: General employment, client projects, corporate scheduling, and AV production (GES, PSAV).
  * **`banking` vs. `finance` (Strictly Separated):**
    * `banking`: Retail bank accounts, debit cards, ATM alerts, checking/savings statements (TD, RBC, BMO, CIBC, Scotiabank, Chase).
    * `finance`: Cryptocurrency/Bitcoin transactions, tax returns (CRA/IRS), accounting audits, stock portfolios, and wealth management.
  * **Additional Categories:** `personal`, `receipts`, `newsletters`, `marketing_sales`, `subscriptions`, `education`, `security`, and `scam_fraud`.

### Agent 3: Comprehensive Threat Hunter (`ThreatHuntingAgent`)
* Deep security audit scanning `.mbox` files for all threat categories:
  * Credential phishing, deceptive login links, fake account suspensions.
  * Extortion, sextortion, webcam recording claims, and Bitcoin ransom demands.
  * Fake Geek Squad, Norton, and McAfee tech support renewal invoices with phone numbers.
  * **Tesseract OCR on Image Attachments:** Extracts text from graphic-only invoice attachments to defeat image-based spam filters.
  * 419 advance-fee & consignment box fraud.
  * Work-from-home cashier check cashing scams.
  * CEO fraud and urgent gift card / wire transfer impersonation.
* Records findings in the `threat_findings` DuckDB table, accessible on the **Threat Intelligence Dashboard** (`/intelligence/threats`).

---

## Database Structure (`databases/`)

All database files are stored in the dedicated **`databases/`** directory:

```text
databases/
├── emails.duckdb         # Main columnar store (40,000+ indexed emails, threads, embeddings)
├── chat_history.db       # SQLite store for assistant chat logs
├── private_vault.duckdb  # Secure local vault store
└── private_auth.db       # Local authentication & token store
```

### Main Tables in `databases/emails.duckdb`:
* **`emails`**: Columnar email records:
  * `id VARCHAR PRIMARY KEY`
  * `mbox_source VARCHAR` (Points to single `.mbox` in `MailBoxData/`)
  * `date VARCHAR`, `sender VARCHAR`, `recipient VARCHAR`, `subject VARCHAR`
  * `body VARCHAR` (Raw text)
  * `clean_body VARCHAR` (Stripped of repeated reply quotes and signatures)
  * `message_id VARCHAR`, `in_reply_to VARCHAR`, `thread_id VARCHAR`, `thread_depth INTEGER`
  * `btc_wallets VARCHAR[]` (Cryptographically verified addresses: Base58Check / Bech32 / EVM)
  * `category VARCHAR`, `is_archived BOOLEAN`, `is_suspicious BOOLEAN`
  * `scam_type VARCHAR`, `scam_confidence FLOAT`, `scam_analysis VARCHAR`
* **`thread_summaries`**: AI-generated conversation insights:
  * `thread_id VARCHAR PRIMARY KEY`, `subject VARCHAR`, `email_count INTEGER`
  * `first_date VARCHAR`, `last_date VARCHAR`, `participants VARCHAR[]`
  * `summary VARCHAR`, `key_insights VARCHAR`, `action_items VARCHAR[]`, `sentiment VARCHAR`
* **`threat_findings`**: Detailed security threat audit log:
  * `id VARCHAR PRIMARY KEY`, `email_id VARCHAR`, `threat_type VARCHAR`
  * `risk_level VARCHAR` (`CRITICAL`, `HIGH`, `MEDIUM`, `LOW`), `confidence FLOAT`
  * `indicators VARCHAR[]`, `summary VARCHAR`, `scanned_at TIMESTAMP`
* **`email_embeddings`**: High-dimensional vector store:
  * `email_id VARCHAR REFERENCES emails(id)`
  * `embedding FLOAT[768]` (Native array vector for cosine similarity)
  * `model VARCHAR`
* **`email_whitelist`**: Persistent sender shield:
  * `id VARCHAR PRIMARY KEY`, `pattern VARCHAR`, `type VARCHAR`, `category VARCHAR`, `notes VARCHAR`
* **`accounts`**: IMAP account credentials and sync telemetry.

---

## Quick Start & Installation

### Option A: Automated Setup (Recommended)

```bash
chmod +x install.sh
./install.sh
```

The script automatically:
1. Validates Python >= 3.11.
2. Configures a virtual environment using `uv` (if installed) or standard `venv`.
3. Installs all required packages from `requirements.txt`.
4. Creates your `.env` configuration file from `.env.example`.
5. Connects to Ollama and ensures `embeddinggemma-2` and `gemma2:9b` models are ready.
6. Initializes `databases/emails.duckdb` schema and seeds default whitelist rules.

---

### Option B: Manual Installation

#### 1. Set Up Virtual Environment

Using **uv** (recommended):
```bash
uv venv .venv
source .venv/bin/activate
uv pip install -r requirements.txt
```

Using standard **pip**:
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

#### 2. Configure Environment (`.env`)

```bash
cp .env.example .env
```

Edit `.env` to configure your settings:
```ini
# Database Path
DUCKDB_PATH=databases/emails.duckdb

# Local Ollama AI Settings
OLLAMA_HOST=http://localhost:11434
LOCAL_EMBEDDING_MODEL=embeddinggemma-2
LOCAL_CLASSIFIER_MODEL=gemma2:9b

# Optional: Cloud Gemini API Key for Fallback Embeddings
GEMINI_API_KEY=your_gemini_api_key

# Web Server
FLASK_HOST=127.0.0.1
FLASK_PORT=5000
FLASK_DEBUG=True

# IMAP Account Credentials
ICLOUD_USER=your_username@icloud.com
ICLOUD_PASS=xxxx-xxxx-xxxx-xxxx

GMAIL_USER=your_username@gmail.com
GMAIL_PASS=xxxx-xxxx-xxxx-xxxx

HOTMAIL_USER=your_username@hotmail.com
HOTMAIL_PASS=your_password
```

#### 3. Pull Local Ollama Models

Ensure Ollama is running (`ollama serve`), then pull the models:
```bash
# 768-dimensional Vector Embeddings Model (740M)
ollama pull embeddinggemma-2

# Threat Hunting & Intelligence Classifier (9B)
ollama pull gemma2:9b

# Optional Fallback Model (7B)
ollama pull qwen2.5:7b
```

---

## Web Interface & Navigation

Start the web application:

```bash
python run_web.py
```
*Or with uv:*
```bash
uv run run_web.py
```

Access the interface in your browser at:
```text
http://127.0.0.1:5000
```

### Web Navigation Sitemap:
* **Home (`/`):** MailData landing page featuring the platform architecture banner and quick navigation.
* **Dashboard (`/dashboard`):** Global metrics, indexed email counts, accounts, and recent mail.
* **Mailboxes (`/mailboxes`):** Inspect storage by account, year, and date with clean mailbox names, disk sizes, and date coverage (`YYYY-MM-DD -> YYYY-MM-DD`). Includes a metadata popup icon (`<i class="fa-solid fa-circle-info"></i>`) for on-disk file statistics and checksums.
* **Emails Browser (`/emails`):** Wide-layout table with natural text wrapping and zero scrollbars. Features:
  * Filter by Category (`work`, `legal`, `banking`, `finance`, etc.), Search query, Date, Mailbox, or Crypto Wallets.
  * Status tabs for All vs. Threats.
  * **View Button (`<i class="fa-regular fa-envelope-open"></i> View`):** Opens full message viewer.
  * **Info Button (`<i class="fa-solid fa-circle-info"></i>`):** Opens full RFC 2822 header and mbox metadata popup modal.
* **Email Detail (`/emails/<id>`):**
  * Clean text view by default with collapsible quoted reply history.
  * Formatted HTML view in an isolated sandbox with zero script execution.
  * **Privacy Guard Banner:** Reports blocked tracking pixels with a one-click *"Load Remote Images"* toggle button.
  * **Conversation Thread Timeline:** Displays conversation chains with depth hierarchy and the **AI Thread Summary & Key Takeaways** card.
  * **Attachment Panel:** Download or preview attachments with polyglot filtering and SVG script sanitization.
* **Thread Insights (`/intelligence/threads`):** Dedicated dashboard displaying all AI-synthesized conversation thread summaries, key decisions, action items, and sentiment.
* **Threat Intelligence (`/intelligence/threats`):** Displays all security threats identified by the Threat Hunting Agent with risk ratings and specific indicators.
* **Crypto Intelligence (`/intelligence`):** Cryptographically verified cryptocurrency wallet addresses and extortion analysis.
* **Timeline (`/timeline`):** Hierarchical drill-down explorer (`Year > Month > Day`) across archives.
* **Categories (`/categories`):** Visual distribution of all categories with AI reclassification tools.
* **Search (`/search`):** Natural language semantic search and keyword query matching.
* **Whitelist (`/whitelist`):** Manage domain (`*@domain.com`) and exact email rules to prevent false alarms.
* **Accounts (`/accounts`):** IMAP connection setup, OAuth 2.0 Device Flow authorization, and synchronization.
* **AI Rescan Modal:** Select and trigger any combination of the three local AI agents with real-time SSE progress drawer tracking.

---

## CLI Reference Guide

MailData provides flexible CLI tools for offline batch operations, automation scripts, and background processing.

### 1. Offline AI Agent Pipeline (`scripts/run_ai_agents.py`)

Run the three local AI agents offline from your terminal without opening the web interface:

```bash
# Run all 3 agents (Threat Hunting, Categorization, Thread Insights)
python scripts/run_ai_agents.py --all --limit 50

# Run specific agents
python scripts/run_ai_agents.py --threats --limit 100
python scripts/run_ai_agents.py --categorize --limit 100
python scripts/run_ai_agents.py --threads --limit 25

# Specify Ollama model and fallback
python scripts/run_ai_agents.py --all --model gemma2:9b --fallback-model qwen2.5:7b

# Run continuously as an offline background daemon (scans every 5 minutes)
python scripts/run_ai_agents.py --all --continuous --interval 300
```

#### CLI Flags for `run_ai_agents.py`:
| Flag | Description | Default |
| :--- | :--- | :--- |
| `--all` | Run all three agents sequentially | `True` if no agent specified |
| `--threats` | Run Threat Hunting Agent (phishing, extortion, fake invoices, OCR) | `False` |
| `--categorize` | Run Categorization Agent (strictly separates Work/Legal & Banking/Finance) | `False` |
| `--threads` | Run Thread Insights & Summarizer Agent | `False` |
| `--limit <int>` | Maximum emails/threads to process per agent | `50` |
| `--model <str>` | Preferred Ollama model | `gemma2:9b` |
| `--fallback-model <str>` | Fallback Ollama model | `qwen2.5:7b` |
| `--continuous` | Run continuously in a loop | `False` |
| `--interval <int>` | Sleep interval in seconds between cycles in continuous mode | `300` |

---

### 2. Unified CLI (`maildata`)

```bash
# Start the web interface
maildata web

# Display database statistics and category breakdown
maildata stats

# Rescan unclassified emails using local Gemma 2 9B model
maildata ai-rescan --mode unprocessed --limit 100 --model gemma2:9b

# Re-evaluate flagged threats to clear false positives
maildata ai-rescan --mode suspicious --limit 50

# Authorize Microsoft / Hotmail account via OAuth 2.0 Device Flow
maildata oauth

# Priority Smart Archival to single-mbox with AI scan & server purge
maildata archive --account hotmail_binholz_hotmail_com --limit 25

# Ingest mbox archives into PostgreSQL
maildata postgres --dir ./MailBoxData --dbname maildata
```

---

### 3. Batch Ingestion & IMAP Sync (`mbox2db.py`)

```bash
# Display database statistics and top mail sources
python mbox2db.py --stats

# Generate 768-dimensional vector embeddings for unindexed emails (batch of 500)
python mbox2db.py --index-vectors 500

# Trigger IMAP sync for a specific account
python mbox2db.py --sync-account icloud

# Dry-run smart archival and server cleanup
python mbox2db.py --smart-archive icloud_newaeon_mac_com --dry-run

# Execute smart archival and purge items older than 12 months
python mbox2db.py --smart-archive icloud_newaeon_mac_com --older-than 12

# Prune duplicate emails across archives
python mbox2db.py --deduplicate
```

---

### 4. PostgreSQL Migration (`mbox2postgres.py`)

Migrate mbox files or partitioned `MailBoxData/` directory trees into a PostgreSQL database with automated schema creation and indexing:

```bash
# Ingest entire MailBoxData archive into PostgreSQL:
python mbox2postgres.py --dir ./MailBoxData --dbname maildata --create-schema

# Ingest a single mbox file:
python mbox2postgres.py --mbox ./my_mail.mbox --dbname maildata

# With full PostgreSQL connection string:
python mbox2postgres.py --url postgresql://postgres:password@localhost:5432/maildata --dir ./MailBoxData
```

---

## License

This software is released under the **BSD 3-Clause License**.  
See the full text in [LICENCE.md](LICENCE.md).

```text
Copyright (c) 2025-2026, A. K. Holz <salamcast@gmail.com>
All rights reserved.
```
