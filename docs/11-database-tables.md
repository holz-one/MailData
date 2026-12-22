# Database files and tables

All database files are stored in the dedicated **`databases/`** directory:

```text
databases/
├── emails.duckdb         # Main columnar store (40,000+ indexed emails, threads, embeddings)
├── chat_history.db       # SQLite store for assistant chat logs
├── private_vault.duckdb  # Secure local vault store
└── private_auth.db       # Local authentication & token store
```

## Main Tables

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
