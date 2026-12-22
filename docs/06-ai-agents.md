# Local AI agents

MailData features three autonomous local AI agents operating against your local Ollama models (**Gemma 2 9B** or **Qwen 2.5 7B**). They can run individually, grouped in an offline pipeline, or as a continuous background daemon.

## Agent 1: Thread Insights & Conversation Summarizer (`ThreadInsightsAgent`)
* Scans multi-turn conversation chains across your `.mbox` archives.
* Synthesizes complex multi-party discussions into concise 2–3 sentence summaries.
* Extracts **Key Takeaways** (outcomes, decisions, status updates) and **Action Items** (pending tasks, responsible parties).
* Classifies conversation tone (`collaborative`, `formal`, `contentious`, `informational`, `urgent`).
* Stores results in the `thread_summaries` DuckDB table, displayed directly on conversation timelines and the **Thread Insights Dashboard** (`/intelligence/threads`).
* **Excluded by Default:** Excluded from the default `--all` pipeline to prevent unnecessary LLM workload; triggered on-demand via `--threads` or the web modal.
* **Marketing & Advertising Excluded:** Automatically filters out promotional emails, newsletters, marketing campaigns, and subscription notifications (`marketing_sales`, `newsletters`, `subscriptions`, `spam`), ensuring LLM compute is dedicated exclusively to meaningful interpersonal correspondence.

## Agent 2: Granular Categorization & Grouping (`CategorizationAgent`)
* Sorts emails into the 14 [categories](07-categories.md), with your rules first and then the local AI.

## Agent 3: Comprehensive Threat Hunter (`ThreatHuntingAgent`)
* Deep security audit scanning `.mbox` files for all threat categories:
  * Credential phishing, deceptive login links, fake account suspensions.
  * Extortion, sextortion, webcam recording claims, and Bitcoin ransom demands.
  * Fake Geek Squad, Norton, and McAfee tech support renewal invoices with phone numbers.
  * **Tesseract OCR on Image Attachments:** Extracts text from graphic-only invoice attachments to defeat image-based spam filters.
  * 419 advance-fee & consignment box fraud.
  * Work-from-home cashier check cashing scams.
  * CEO fraud and urgent gift card / wire transfer impersonation.
* Records findings in the `threat_findings` DuckDB table, accessible on the **Threat Intelligence Dashboard** (`/intelligence/threats`).

## Agent 4: Autonomous Bulk & Targeted Archival Agent (`ArchivalAgent`)
* Connects directly to configured external mail servers (iCloud, Hotmail, Gmail) via secure SSL IMAP & OAuth 2.0.
* **Bulk Archival:** Ingests live server messages, converts them into the hierarchical single-mbox tree (`MailBoxData/[account]/YYYY/MM/DD/msg_*.mbox`), and indexes them into DuckDB with `is_archived = True`.
* **Chronological Prioritization:** Sorts messages numerically ascending by sequence ID so older emails are processed and archived first.
* **Age-Based Archival Filtering:** Automatically selects and archives messages older than **1, 3, 6, or 12 months**.
* **Domain & Sender Archival:** Targets high-volume notification domains (e.g. **LinkedIn**, **Uber**, **Amazon**, **Facebook**, **Twitter / X**, **GitHub**).
* **Move to Trash:** Once saved and checked, emails are moved to the mail server's Trash. Starred ones stay, and `categories` limits it to the ones you choose.
* **DuckDB Archival Audit Trail:** Persists complete run statistics and criteria to the `archival_runs` table.
* **Multi-Surface Control:** Run interactively via the web **Server Email Browser** (`/server-browser`) with background `JobQueue` SSE progress, or headless via CLI (`scripts/run_ai_agents.py --archive`).
