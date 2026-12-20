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
- [DuckLake Analytical Lakehouse & Warehouse](#ducklake-analytical-lakehouse--warehouse)
- [Database Structure (`databases/`)](#database-structure-databases)
- [Quick Start & Installation](#quick-start--installation)
- [Web Interface & Navigation](#web-interface--navigation)
  - [Dual-Row Mailboxes Overview (`/mailboxes`)](#dual-row-mailboxes-overview-mailboxes)
  - [Live Server Email Browser (`/server-browser`)](#live-server-email-browser-server-browser)
  - [DuckLake Lakehouse Dashboard (`/lakehouse`)](#ducklake-lakehouse-dashboard-lakehouse)
  - [Web Navigation Sitemap](#web-navigation-sitemap)
- [CLI Reference Guide](#cli-reference-guide)
  - [Offline AI Agent Pipeline (`run_ai_agents.py`)](#1-offline-ai-agent-pipeline-scriptsrun_ai_agentspy)
  - [Unified CLI (`maildata`)](#2-unified-cli-maildata)
  - [Old Mailbox Loader (`scripts/mbox2db.py`)](#3-old-mailbox-loader-scriptsmbox2dbpy)
  - [PostgreSQL Migration (`mbox2postgres.py`)](#4-postgresql-migration-mbox2postgrespy)
- [License](#license)

---

## Key Architecture & Capabilities

### 1. Single-Email Archival Tree (`MailBoxData/`)
* Deconstructs monolithic `.mbox` archives into granular, individual single-message `.mbox` files.
* Organized strictly by primary account identity and hierarchical date paths:
  ```text
  MailBoxData/
  └── me@example.com/
      └── [year]/[month]/[day]/
          ├── msg_[time]_[hash].mbox     the email, byte for byte
          └── msg_[time]_[hash]/         its attachments, and all of it as Markdown and JSON
  ```
* The files are the same on your computer (DuckDB) and in the Warehouse (DuckLake), so moving there is only a copy.
  Folders of older versions (`me_AT_example_com`) still work; `maildata markdown` moves them to their new place.
* Safe unlinking: original monolithic files are preserved until individual message extraction and database synchronization are committed.

### 2. Conversation Threading & Chain Linking Engine
* New mail joins its conversation when it is saved: the one of the message it answers (`In-Reply-To`, then `References`), also when that one arrives later.
* Without those headers, a `Re:` or `Fwd:` joins an earlier email with the same subject, from the half year before, that shares a person with it. Alerts and ads that only have the same subject stay apart.
* `maildata threads` links mail stored by older versions; `--all` links everything again, and `--dry-run` only says how much would change.
* Calculates chronological reply depth (`thread_depth`), constructing complete parent-child conversation trees.
* Provides interactive conversation timelines in the web UI with direct branch navigation between replies.

### 3. Repeated & Quoted Text Stripping
* Detects and strips reply headers (`On ... wrote:`, `-----Original Message-----`, forwarded blocks, lines starting with `>`, and mobile signatures) into `clean_body`.
* Single-email views display the clean body by default, with an expandable collapsible toggle (*"Show Quoted / Repeated Thread History"*) to view original raw context on demand.

### 4. Semantic Vector Similarity Search
* Natural language vector search using DuckDB's native `array_cosine_similarity` on 768-dimensional embeddings.
* Uses local **[embeddinggemma-2](https://ollama.com/library/embeddinggemma-2)** via Ollama. Google's **Gemini API** is only used if `EMBEDDING_PROVIDER=gemini` asks for it, as it is sent the text of your mail.
* Attachments that could be converted are searched too. New mail is indexed when it is saved; `maildata index` does the rest, and `--rebuild` moves everything to one model.

### 5. Multi-Account IMAP Sync & Modern Auth (OAuth 2.0)
* Live bidirectional IMAP synchronization with SSL and modern security:
  * **iCloud / .Mac / .Me** (`imap.mail.me.com:993`) via App-Specific Passwords.
  * **Google Gmail** (`imap.gmail.com:993`) via App Passwords.
  * **Hotmail / Outlook** (`outlook.office365.com:993`) via **Modern Authentication (OAuth 2.0 / SASL XOAUTH2)** RFC 8628 Device Flow with automatic offline token refresh.
* Granular folder selection (`INBOX`, `Junk`, `Archive`, etc.) with UID tracking.

### 6. Archival Job Queue & Live Progress Monitor
* Thread-safe sequential `JobQueue` ensuring non-blocking background task execution and preventing DuckDB write-lock contention.
* Real-time progress monitoring via Server-Sent Events (SSE) with a slide-over drawer and navbar pulse badge.

### 7. Saving Mail and Emptying the Mail Server
* Live external IMAP mailbox browser directly in the web UI (`/server-browser`).
* Dual-row mailbox display distinguishing local on-disk storage (`MailBoxData/...`) from live server mailboxes.
* Checkbox-based selective and bulk archival into single-mbox files and DuckDB indexing.
* **One way for every button and command** (`maildata/mail_store.py`): mail that is stored already is not stored again. New mail gets its files, Markdown, attachments, categories, conversation and search index.
* **Move to Trash, never erase.** An email leaves its folder only after the saved copy (in the Warehouse with DuckLake) was read back and is the same message. Starred mail stays, and you can choose which categories may leave. A server without a Trash folder keeps everything.
* **Reverse Order Sorting:** 1-click toggle to list oldest emails first, prioritizing older messages for review and archival.

### 8. DuckLake Analytical Lakehouse & Warehouse Storage
* **Remote Lakehouse Architecture:** Integrates directly with remote DuckLake nodes (Orange Pi RV2, `https://ducklake.lab.holz.one`, project `maildata`).
* **Columnar Parquet Engine:** Streams archived structured email metadata into category-partitioned DuckLake Parquet tables (`marketing_sales`, `work`, `finance`, etc.) with automated small-batch inlining and Parquet buffer flushing.
* **Warehouse Raw Storage:** Stores exact, byte-for-byte `.mbox` archives in the DuckLake Warehouse as `[email]/YYYY/MM/DD/msg_*.mbox`, with each message's attachments extracted into a folder named after the file, and the message, its metadata and its attachments as Markdown and JSON beside them (see [Mail as Markdown](#mail-as-markdown)).
* **Selective Move & Local Reclaim:** Select emails by age threshold (older than 3m, 6m, 1y, 2y), category, or individual checkboxes in the UI to upload to DuckLake and safely delete local `.mbox` files to free disk space.
* **Interactive SQL Query Console:** Vectorized DuckDB SQL console executing live queries on the remote lakehouse with CSV export.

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
* **Excluded by Default:** Excluded from the default `--all` pipeline to prevent unnecessary LLM workload; triggered on-demand via `--threads` or the web modal.
* **Marketing & Advertising Excluded:** Automatically filters out promotional emails, newsletters, marketing campaigns, and subscription notifications (`marketing_sales`, `newsletters`, `subscriptions`, `spam`), ensuring LLM compute is dedicated exclusively to meaningful interpersonal correspondence.

### Agent 2: Granular Categorization & Grouping (`CategorizationAgent`)
* Sorts emails into the 14 [categories](#categories), with your rules first and then the local AI.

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

### Agent 4: Autonomous Bulk & Targeted Archival Agent (`ArchivalAgent`)
* Connects directly to configured external mail servers (iCloud, Hotmail, Gmail) via secure SSL IMAP & OAuth 2.0.
* **Bulk Archival:** Ingests live server messages, converts them into the hierarchical single-mbox tree (`MailBoxData/[account]/YYYY/MM/DD/msg_*.mbox`), and indexes them into DuckDB with `is_archived = True`.
* **Chronological Prioritization:** Sorts messages numerically ascending by sequence ID so older emails are processed and archived first.
* **Age-Based Archival Filtering:** Automatically selects and archives messages older than **1, 3, 6, or 12 months**.
* **Domain & Sender Archival:** Targets high-volume notification domains (e.g. **LinkedIn**, **Uber**, **Amazon**, **Facebook**, **Twitter / X**, **GitHub**).
* **Move to Trash:** Once saved and checked, emails are moved to the mail server's Trash. Starred ones stay, and `categories` limits it to the ones you choose.
* **DuckDB Archival Audit Trail:** Persists complete run statistics and criteria to the `archival_runs` table.
* **Multi-Surface Control:** Run interactively via the web **Server Email Browser** (`/server-browser`) with background `JobQueue` SSE progress, or headless via CLI (`scripts/run_ai_agents.py --archive`).

---

## DuckLake Analytical Lakehouse & Warehouse

MailData features native zero-dependency integration with the remote **Orange Pi RV2 DuckLake Analytical Lakehouse and Warehouse** service (`https://ducklake.lab.holz.one`), scoped to project partition `maildata`.

### Lakehouse Architecture & Capabilities
* **Category-Partitioned Parquet Tables (`<category>.parquet`):** Structured email metadata (IDs, senders, recipients, dates, categorized classifications, clean bodies, security flags) is vectorized into high-speed columnar Parquet files organized by email category (e.g., `marketing_sales.parquet`, `work.parquet`, `finance.parquet`). This enables partition-level querying and isolated lifecycle management. With `MAILDATA_DATABASE=ducklake` the emails are in DuckLake already, so archiving only marks them as archived and makes no copies.
* **Warehouse Raw File Storage:** Backups of raw single-message and folder `.mbox` files are stored byte-for-byte in the project's Warehouse folder as `[email]/[year]/[month]/[day]/msg_*.mbox`. Attachments are extracted next to them, in `msg_*/`.
* **Local Disk Reclaim ("Move" Mode):** Users can optionally select "Move & Delete Local Files" during archival. Successfully committed items are persisted on DuckLake, and the local `.mbox` files are safely removed from disk to reclaim local drive capacity.
* **Vectorized DuckDB SQL Analytics:** The **DuckDB SQL Console** tab in the web UI allows direct analytical queries against DuckLake compute engine with execution timing in milliseconds and one-click CSV export:
  ```sql
  -- Emails per category
  SELECT category, COUNT(*) as cnt FROM silver.mailboxdata.emails GROUP BY category;

  -- Archived emails per month
  SELECT date[:7] as month, COUNT(*) as cnt
  FROM silver.mailboxdata.emails WHERE is_archived
  GROUP BY month ORDER BY month DESC;
  ```
* **Selection-Based Archival:**
  * **Email Browser Checkboxes (`/emails`):** Select individual or page-wide emails with checkboxes and click **"Archive to DuckLake"** in the floating batch toolbar.
  * **Age Threshold Filter (`/lakehouse`):** Archive emails older than 3 months, 6 months, 1 year, or 2 years in one click.
  * **Category Filter (`/lakehouse`):** Target specific categories (e.g. `marketing_sales`, `newsletters`).
* **Access:** Create an application API key in DuckLakeHouse (Settings > Application API keys) and put it in `.env` as `DUCKLAKE_API_KEY`.
* **Python SDK (`ducklake_client.py`):** Standard-library zero-dependency client providing `write_table()`, `read_table()`, `upload_warehouse_file()`, `read_warehouse_file()`, `query()`, `flush_inlined()`, and `compact()`.

### Importing mailboxes into the Warehouse

```bash
maildata warehouse-import --dry-run                          # count files and attachments only
maildata warehouse-import --account me@example.com --year 2024
maildata warehouse-import                                    # everything
```

```
/srv/Warehouse/MailBoxData/me@example.com/2024/03/05/msg_111721_713cb5f1bc.mbox         # the message, byte for byte
/srv/Warehouse/MailBoxData/me@example.com/2024/03/05/msg_111721_713cb5f1bc/invoice.pdf  # its attachments
/srv/Warehouse/MailBoxData/me@example.com/2024/03/05/msg_111721_713cb5f1bc/invoice.md   # and the rest: see below
```

* Safe to interrupt: run it again to continue. A file counts as imported once the server returns a matching SHA-256.
* Exact copies of a message are left out, except those the local database refers to. `--all-copies` imports them too.
* `--delete-local` moves instead of copying. MailData then reads those messages from the Warehouse, which holds the only copy, so back it up.
* The DuckLakeHouse server must give the folder to this project, in its `server.yaml`:
  ```yaml
  storage:
    project_folders:
      maildata: [MailBoxData]
  ```
  The import stops before sending anything if it doesn't.

### Mail as Markdown

Every message also gets Markdown and JSON, in the folder of its attachments, on your computer or in the
Warehouse, and the tables are filled from them:

```
.../2024/03/05/msg_111721_713cb5f1bc.mbox                         the message, byte for byte, as before
.../2024/03/05/msg_111721_713cb5f1bc/msg_111721_713cb5f1bc.md     its text as Markdown, without quoted replies
.../2024/03/05/msg_111721_713cb5f1bc/msg_111721_713cb5f1bc.json   sender, recipients, date, ids, thread, attachments
.../2024/03/05/msg_111721_713cb5f1bc/invoice.pdf                  an attachment, as sent
.../2024/03/05/msg_111721_713cb5f1bc/invoice.md                   the attachment as Markdown
```

* **The message:** from its HTML if it has any, as that keeps links, lists and tables; else its text. Scripts,
  styles, pictures from the internet (tracking pixels) and `javascript:` links are left out, and tables that only lay
  out a newsletter become plain text. Quoted replies are left out; a forwarded message (`Fwd:`) is kept whole.
* **Its metadata** (`.json`): the addresses, date, Message-ID, In-Reply-To and References, List-Id, the mailbox's
  SHA-256, and for each attachment its type, size, SHA-256, Markdown file and what became of it.
* **Attachments** become `name.md`, or `name (2).md` when two would clash, with
  [MarkItDown](https://github.com/microsoft/markitdown) for Word, Excel, PowerPoint, Outlook, HTML, CSV and text;
  `pdftotext` (Poppler) for PDFs, as it keeps Arabic and other right-to-left text in order; LibreOffice for older
  `.doc` and `.ppt` files; and MailData itself for OpenDocument files, attached mail, calendar entries and zip listings.
  Pictures, audio and video are not converted: MarkItDown would send audio to a speech service. Scanned PDFs have no text.
* Attachments are converted in a separate process, with a limit of 2 minutes and 3 GB each, as they come from strangers.
  Install the converters with `pip install 'maildata[markdown]'`, and `poppler-utils` and LibreOffice with your system's
  package manager. Without MarkItDown, messages still get their Markdown and JSON, and attachments are listed only.
  MarkItDown doesn't run on RISC-V, such as the Orange Pi RV2: convert on another machine.
* **Silver tables:** `emails.body` holds the message's Markdown, and `clean_body` the same without signatures and
  link addresses, for search and the AI agents. `email_attachments` lists every attachment with its Markdown.

New mail gets all of this when it is saved. For mail stored before, wherever it is:

```bash
maildata markdown --dry-run                              # how many mailboxes are to do
maildata markdown --limit 100 --to-folder ~/md-sample    # 100 messages into a local folder, to look at first
maildata markdown --account me@example.com --year 2024
maildata markdown                                        # everything; run it again to go on where it stopped
```

It only adds files: the mailboxes and attachments in the Warehouse stay as they are. `--no-silver` leaves the
tables alone, and `--force` converts again what was done before.

### Categories

`email_categories` has one row per email and a true/false column for each category. Several can be true at once.

| Column | Means |
|---|---|
| `work` | your job or business: employer, colleagues, clients, projects |
| `bank` | bank accounts and cards: statements, transfers, alerts |
| `finance` | taxes, investments, crypto, loans, insurance, credit, pensions |
| `marketing` | promotional mail sent in bulk: company newsletters, ads, announcements |
| `sales` | selling something now: sales, discounts, quotes, a salesperson's pitch |
| `receipts` | proof of a purchase: order confirmations, receipts, paid invoices, shipping |
| `school` | school, college or university |
| `family` | family members and family matters |
| `services` | services you have an account with: utilities, phone, apps, government, health, password resets |
| `starred_flagged` | starred or flagged on the mail server; empty if the server no longer has the message |
| `spam` | unwanted bulk mail |
| `scams` | phishing, fraud, fake invoices, extortion |
| `jobs` | job alerts, applications, recruiters, interviews |
| `subscription` | recurring subscriptions and memberships, and mailing lists you joined |

* **Rules come first.** An address or domain that always turns a category on, when it is the sender or a recipient.
  A domain includes its subdomains. The older whitelist rules count too (`personal` there means `family`),
  except those for your own accounts: nearly all mail is addressed to one of them.
* **Then the local AI** (Ollama: `LOCAL_CLASSIFIER_MODEL`, or `gemma2:9b`, with `qwen2.5:7b` if that fails) decides
  every category but `starred_flagged`, from the sender, recipient, subject, the first 2,000 characters of the
  Markdown and the attachments' text, and their names. A rule's category stays on whatever the AI says. `by_rule` and `by_ai` record
  which said what, so changing a rule needs no AI.
* **"Not" rules**, such as `not-work`, stop the AI from turning a category on for mail from an address or domain, or for
  mail you sent to it. Use them for bulk senders, with another rule for where their mail does belong.
  Where rules disagree, one that turns a category on wins, except that one address beats its whole domain.
* **`work` is asked about twice.** The AI says yes to it too easily, so a second, stricter question has to confirm it.
* **Starred and folders** come from the mail server, as the stored mail doesn't record them: archiving records
  each message's folder and flags in `email_server_state`, and `maildata categories flags` asks the servers, read-only,
  about the mail stored before. A message in a Junk folder is pointed out to the AI.

```bash
maildata categories add-rule work example.com        # and: add-rule school example.edu, add-rule family name@example.net
maildata categories rules                            # list them; remove-rule RULE_ID
maildata categories flags                            # starred and folders from the mail servers, read-only
maildata categories add-rule not-work news.example    # the AI can't turn work on for this sender; another rule still can
maildata categories recheck work                     # ask the AI again, more strictly, where it alone said work
maildata categories run --limit 50 --dry-run         # what it would decide for 50 emails, without saving
maildata categories run                              # everything not done; run it again to go on where it stopped
maildata categories run --parallel 4                 # about twice as fast, if Ollama runs with OLLAMA_NUM_PARALLEL=4
maildata categories stats
```

```sql
SELECT e.date, e.sender, e.subject FROM emails e JOIN email_categories c ON c.email_id = e.id
WHERE c.receipts AND NOT c.scams ORDER BY e.date DESC;
```

The app's category pages, filters and tags use these. New mail gets the rules' categories at once, and the AI's when the
archiving is done. The older single `category` column is still filled, and your own tags are kept in it.

---

## One User or More: DuckDB and DuckLake

`MAILDATA_DATABASE` in `.env` chooses the database. Everything in the app works with both.

| | `duckdb` (default) | `ducklake` |
|---|---|---|
| For | one user on one computer | any number of users and computers |
| Where | `databases/emails.duckdb` | project `mailboxdata` in DuckLakeHouse, over https |
| Mail files | `MailBoxData/` | newly synced mail is also sent to the Warehouse, so everyone can open it |

```bash
maildata move-to-ducklake        # import all mail, copy the database, compare it by checksum, then switch
maildata database                # show which database is used
maildata database use duckdb     # go back to the local file, which is never deleted
```

* Stop the web app before `move-to-ducklake`, and start it again afterwards.
* Each further user needs MailData with `MAILDATA_DATABASE=ducklake`, `DUCKLAKE_BASE_URL` and an own `DUCKLAKE_API_KEY`.
* All users share the same mail, tags and whitelist. There are no private mailboxes.
* Changes made in DuckLake are not copied back to the local file.
* If new mail can't be sent to the Warehouse, it stays safe in the local `MailBoxData/` and is sent the next time mail is fetched, or with `maildata warehouse-import`.
* In code, get a connection from `get_db()`, and write with `upsert()` and `update_rows()` from `maildata/db.py`. DuckLake has no primary keys, `INSERT OR REPLACE`, temporary tables or transactions across calls.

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

### Main Tables

The tables are the same in DuckDB and DuckLake: the same columns, in the same order and of the same types
(`TABLES` in `maildata/db.py`). An older database gets the columns it lacks when the app starts.

* **`emails`**: Columnar email records:
  * `id VARCHAR PRIMARY KEY`
  * `mbox_source VARCHAR` (Points to single `.mbox` in `MailBoxData/`)
  * `date VARCHAR`, `sender VARCHAR`, `recipient VARCHAR`, `subject VARCHAR`
  * `body VARCHAR` (Raw text)
  * `clean_body VARCHAR` (Stripped of repeated reply quotes and signatures)
  * `message_id VARCHAR`, `in_reply_to VARCHAR`, `thread_id VARCHAR`, `thread_depth INTEGER`, `reference_ids VARCHAR[]`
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
  * `embedding FLOAT[]` (768 numbers; only vectors of the same model are compared)
  * `model VARCHAR`
* **`email_whitelist`**: Persistent sender shield:
  * `id VARCHAR PRIMARY KEY`, `pattern VARCHAR`, `type VARCHAR`, `category VARCHAR`, `notes VARCHAR`
* **`archival_runs`**: Complete audit trail for automated and manual archival runs:
  * `run_id VARCHAR PRIMARY KEY`, `account_id VARCHAR`, `filter_type VARCHAR`, `criteria VARCHAR`
  * `scanned_count INTEGER`, `archived_count INTEGER`, `deleted_server_count INTEGER`
  * `by_folder VARCHAR`, `by_domain VARCHAR`, `started_at TIMESTAMP`, `completed_at TIMESTAMP`, `status VARCHAR`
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
MAILDATA_DATABASE=duckdb             # or ducklake

# Local Ollama AI Settings
OLLAMA_HOST=http://localhost:11434
LOCAL_EMBEDDING_MODEL=embeddinggemma-2
LOCAL_CLASSIFIER_MODEL=gemma2:9b

# Optional: Gemini API key. Only used with EMBEDDING_PROVIDER=gemini, as it sends the text of your mail to Google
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

### Dual-Row Mailboxes Overview (`/mailboxes`)

The **Mailboxes** page organizes email storage per account using a distinct two-row architecture:

* **Top Row (Local Archive):**
  * Displays the canonical on-disk storage path: `MailBoxData/[account]` (e.g. `MailBoxData/newaeon_AT_mac_com`).
  * Indexed email count stored locally in DuckDB.
  * Local disk consumption formatted in MB / GB.
  * Local date coverage range (`Earliest → Latest`).
  * **Info Icon (`(i)`):** Opens the metadata modal with storage details, file paths, and indexing status.
  * **Browse Button:** Opens the local **Emails Browser** (`/emails`) filtered to that mailbox.

* **Second Row (On Server):**
  * Displays live remote IMAP connection info: `<i class="fa-solid fa-server"></i> Server: username (host)`.
  * Real-time remote message count on the mail server.
  * Disk size indicated as `-` (remote storage).
  * Remote date coverage range: `Oldest → Present`.
  * **Browse Button:** Directly opens the live **Server Email Browser** (`/server-browser?account_id=...`).

---

### Live Server Email Browser (`/server-browser`)

The **Server Email Browser** provides a zero-latency, direct IMAP interface for browsing, selectively archiving, and cleaning up messages from remote mailboxes:

* **Account Switcher:** Seamlessly toggle between configured accounts (iCloud, Hotmail, Gmail) with automatic live reconnect.
* **Live Folder Tabs:** View messages by server folder (`INBOX`, `Junk`, `Sent`, `Archive`, `Drafts`, etc.) with message count badges and unread indicator dots.
* **Reverse Order Sorting (Oldest First):**
  * **Toolbar Toggle Button:** 1-click **`Reverse Order (Oldest First)`** toggle in the top action bar to prioritize older emails so they can be saved first.
  * **Clickable Date Header:** Sort toggle on the **Date** column header with directional indicators (`Date (Oldest)` $\uparrow$ vs `Date (Newest)` $\downarrow$).
  * **Persistent Sort State:** Order parameter (`order=asc` / `order=desc`) is preserved across folder switching, subject search, domain filtering, age selection, and pagination.
* **Selective Checkboxes & Sticky Bulk Bar:**
  * Individual checkbox per email plus a master "Select All" toggle in the table header.
  * Floating action bar displays dynamic selection count (`Selected: N emails`) and the choice to move them to Trash once saved.
* **Quick Domain Presets:** 1-click filter badges to immediately isolate high-volume notifications:
  * **LinkedIn** (`linkedin.com`)
  * **Uber** (`uber.com`)
  * **Amazon** (`amazon.com`)
  * **Facebook** (`facebookmail.com`)
  * **Twitter / X** (`x.com`)
  * **GitHub** (`github.com`)
* **Age Filtering:** Quick dropdown to filter emails older than **1, 3, 6, or 12 months**.
* **Save & Move to Trash:** Saved emails are moved to the mail server's Trash after their copy is checked. Starred ones stay. Untick it to only save.
* **Automatic List Refresh:** The list reloads a few seconds after a job is done.
* **Autonomous Archival Agent Modal:** Launch the background **Archival Agent** directly from the UI with age thresholds, domain filters, dry-run previews, and real-time SSE progress monitoring in the slide-over job drawer.

---

### Web Navigation Sitemap:
* **Home (`/`):** MailData landing page featuring the platform architecture banner and quick navigation.
* **Dashboard (`/dashboard`):** Global metrics, indexed email counts, accounts, and recent mail.
* **Mailboxes (`/mailboxes`):** Inspect storage by account, year, and date with clean mailbox paths (`MailBoxData/[account]`), disk sizes, and date coverage. Includes:
  * **Top Row (Local Archive):** Displays mailbox on-disk path (`MailBoxData/newaeon_AT_mac_com`), email count, disk size, and on-disk metadata popup icon beside the browse button.
  * **Second Row (On Server):** Indicates live status on remote mail server (`Server: username (host)`), live email count, disk size (`-`), date coverage (`Oldest → Present`), and a **Browse** button opening the live Server Email Browser.
* **Server Email Browser (`/server-browser`):** Browse live external IMAP mailboxes:
  * **Reverse Order Button:** 1-click toggle to sort and display oldest emails first (`Oldest First`), enabling older messages to be reviewed and archived first, along with a clickable sort toggle on the Date table header.
  * **Folder View:** Toggle between `INBOX`, `Junk`, `Sent`, `Archive`, `Drafts` with message count badges.
  * **Checkbox Selection:** Select individual emails or "Select All" for bulk archival.
  * **Quick Domain Filters:** 1-click filters for `linkedin.com`, `uber.com`, `amazon.com`, `facebookmail.com`, `x.com`, etc.
  * **Age Filtering:** Filter messages older than 1, 3, 6, or 12 months.
  * **Save & Move to Trash:** Save the selected emails, and move them to the mail server's Trash if you want.
  * **Archival Agent Modal:** Launch the background Archival Agent with custom filters and real-time job drawer progress.
* **Emails Browser (`/emails`):** Wide-layout table with natural text wrapping and zero scrollbars. Features:
  * Checkbox column with master "Select All" header toggle and floating batch selection toolbar.
  * **Archive to DuckLake:** 1-click batch archival of selected emails directly to the remote DuckLake Lakehouse with optional raw `.mbox` upload and local file deletion. Messages that are already archived are skipped, even if their category has changed since, so archiving twice doesn't repeat them.
  * **Conversations:** one row for each conversation, with the number of emails in it.
  * Filter by Category, Search query, Date, Mailbox, or Crypto Wallets.
  * Status tabs for All vs. Threats.
  * **View Button (`<i class="fa-regular fa-envelope-open"></i> View`):** Opens full message viewer.
  * **Info Button (`<i class="fa-solid fa-circle-info"></i>`):** Opens full RFC 2822 header and mbox metadata popup modal.
* **DuckLake Lakehouse (`/lakehouse`):** Dedicated analytical lakehouse and storage partition manager:
  * **Cluster Status:** Displays real-time connection state (`https://ducklake.lab.holz.one`), DuckDB engine version, and available storage space.
  * **Archived Emails Browser:** Filter and search through emails archived in DuckLake with detail inspector modal.
  * **Archive & Move Hub:** Bulk transfer emails and `.mbox` files by age threshold (older than 3m, 6m, 1y, 2y), category, or mailbox source, with optional local `.mbox` deletion.
  * **Warehouse Explorer:** Browse exact RFC 822 `.mbox` raw files stored in the DuckLake warehouse with raw line preview and deletion capabilities.
  * **DuckDB SQL Query Console:** Vectorized analytical SQL editor executing live queries against the archived emails with preset queries and CSV export.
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
* **AI Rescan Modal:** Select and trigger any combination of the local AI agents with real-time SSE progress drawer tracking.

---

## CLI Reference Guide

MailData provides flexible CLI tools for offline batch operations, automation scripts, and background processing.

### 1. Offline AI Agent Pipeline (`scripts/run_ai_agents.py`)

Run the local AI agents offline from your terminal without opening the web interface:

```bash
# Run primary local AI agents (threats, categorizer) without a limit across ./MailBoxData (threads/insights excluded by default)
python scripts/run_ai_agents.py --all

# Run Thread Insights specifically (summarizes multi-turn threads, automatically excludes marketing & ads)
python scripts/run_ai_agents.py --threads --limit 25

# Run all agents including Thread Insights
python scripts/run_ai_agents.py --all --threads

# Run specific agents
python scripts/run_ai_agents.py --threats --limit 100
python scripts/run_ai_agents.py --categorize --limit 100

# Run Archival Agent: Bulk archive messages older than 3 months
python scripts/run_ai_agents.py --archive --months 3

# Run Archival Agent on specific account and folders
python scripts/run_ai_agents.py --archive --account icloud_newaeon_mac_com --folders INBOX,Junk

# Run Archival Agent: Archive by domain/email (LinkedIn, Uber, Amazon)
python scripts/run_ai_agents.py --archive --domains linkedin.com,uber.com,amazon.com

# Archive older than 12 months without deleting from server
python scripts/run_ai_agents.py --archive --months 12 --no-delete-server

# Run Archival Agent in Dry-Run mode (preview counts without downloading or deleting)
python scripts/run_ai_agents.py --archive --months 6 --dry-run

# Specify Ollama model and fallback
python scripts/run_ai_agents.py --all --model gemma2:9b --fallback-model qwen2.5:7b

# Run continuously as an offline background daemon (scans every 5 minutes)
python scripts/run_ai_agents.py --all --continuous --interval 300
```

#### CLI Flags for `run_ai_agents.py`:
| Flag | Description | Default |
| :--- | :--- | :--- |
| `--all` | Runs primary local AI agents (threats, categorizer) on `./MailBoxData` without a limit (threads/insights excluded by default) | `False` |
| `--threats` | Executes Threat Hunting Agent (scans mbox files with OCR) | `False` |
| `--categorize` | Sorts emails into the categories | `False` |
| `--threads` | Executes Thread Insights & Summarizer Agent (excludes marketing, promotional, and subscription emails) | `False` |
| `--archive` | Executes Archival Agent (Bulk, Age, or Domain/Email) | `False` |
| `--months <int>` | Filter messages older than 1, 3, 6, or 12 months | `None` |
| `--domains <list>` | Comma-separated domains to archive (`linkedin.com,uber.com`) | `None` |
| `--folders <list>` | Comma-separated server folders to scan (`INBOX,Junk,Archive`) | `None` |
| `--account <str>` | Target account ID to archive (`all` for all accounts) | `all` |
| `--dry-run` | Preview match counts without downloading or deleting | `False` |
| `--no-delete-server` | Only save; move nothing to the mail server's Trash | `False` |
| `--limit <int>` | Maximum items to process per agent (default: no limit for `--all`, 50 for individual agents; 0 for unlimited) | `None` / `50` |
| `--model <str>` | Preferred local Ollama model | `gemma2:9b` |
| `--fallback-model <str>` | Secondary Ollama model if preferred is unavailable | `qwen2.5:7b` |
| `--continuous` | Runs pipeline in a persistent background daemon loop | `False` |
| `--interval <int>` | Seconds between cycles in continuous mode | `300` |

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

# Save mail, then move it to the mail server's Trash; --no-delete only saves, --categories marketing,spam limits what is moved
maildata archive --account hotmail_binholz_hotmail_com --limit 25

# Ingest mbox archives into PostgreSQL
maildata postgres --dir ./MailBoxData --dbname maildata

# True/false categories per email from rules and the local AI (see Categories above)
maildata categories run --limit 50 --dry-run
```

---

### 3. Old Mailbox Loader (`scripts/mbox2db.py`)

An old tool that the `maildata` command has mostly replaced. Read [scripts/mbox2db.md](scripts/mbox2db.md) before using it.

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
