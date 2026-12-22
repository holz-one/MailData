# DuckLake lakehouse and Warehouse

MailData features native zero-dependency integration with the remote **Orange Pi RV2 DuckLake Analytical Lakehouse and Warehouse** service (`https://ducklake.lab.holz.one`), scoped to project partition `maildata`.

## Lakehouse Architecture & Capabilities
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

## Importing mailboxes into the Warehouse

```bash
maildata warehouse-import --dry-run                          # count files and attachments only
maildata warehouse-import --account me@example.com --year 2024
maildata warehouse-import                                    # everything
```

```
/srv/Warehouse/MailBoxData/me@example.com/2024/03/05/msg_111721_713cb5f1bc.mbox         # the message, byte for byte
/srv/Warehouse/MailBoxData/me@example.com/2024/03/05/msg_111721_713cb5f1bc/invoice.pdf  # its attachments
/srv/Warehouse/MailBoxData/me@example.com/2024/03/05/msg_111721_713cb5f1bc/invoice.md   # and the rest: see 08-mail-as-markdown.md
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
