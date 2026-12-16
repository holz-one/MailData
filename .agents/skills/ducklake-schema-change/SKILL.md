---
name: ducklake-schema-change
description: Use when changing DuckDB schema/queries in maildata/db.py, modifying DuckLake Parquet category tables or Warehouse file uploads in maildata/ducklake_service.py, or editing /lakehouse APIs.
---

# Modifying DuckDB Schema or DuckLake Archival

Follow this workflow when changing local DuckDB tables (`databases/emails.duckdb`) or remote DuckLake Lakehouse / Warehouse synchronization.

## 1. Local DuckDB Schema Updates (`maildata/db.py`)
- Define or evolve tables inside `init_db(con=None)` using idempotent SQL (`CREATE TABLE IF NOT EXISTS ...`).
- When adding columns to existing tables (`emails`, `accounts`, `email_embeddings`, `email_whitelist`, `thread_summaries`, `threat_findings`, `archival_runs`), query `PRAGMA table_info(<table>)` or wrap `ALTER TABLE ... ADD COLUMN` safely so existing `databases/emails.duckdb` files upgrade without data loss.
- Open connections via `get_db(read_only=...)` and always close them inside `try/finally`.
- Run any mutating migration/backfill sequentially through `maildata.job_queue.job_queue`.

## 2. DuckLake Lakehouse & Warehouse Rules (`maildata/ducklake_service.py`)
- Obtain the client via `get_ducklake_client()` (`maildata/config.py`), targeting `DUCKLAKE_BASE_URL` (`http://192.168.18.15:5000`) and `DUCKLAKE_PROJECT` (`maildata`).
- **Category-Partitioned Parquet Tables**:
  - Group records using `sanitize_category_table(category)` so each category writes to `/srv/DuckLake/maildata/<category>.parquet` (`maildata_<category>`).
  - Never write a monolithic `maildata_emails` table.
  - Cross-category reads in `get_lakehouse_emails()` or SQL presets must query `read_parquet('/srv/DuckLake/maildata/*.parquet')`.
- **Identical Warehouse Hierarchy**:
  - Preserve exact relative paths under `/srv/Warehouse/maildata/`: `MailBoxData/<account>/<YYYY>/<MM>/<DD>/msg_<HHMMSS>_<hash>.mbox`. Never flatten slashes to `__`.
  - Cap `ThreadPoolExecutor` workers to `<= 3` when calling DuckLake file endpoints to avoid exhausting the remote server's PostgreSQL pool (`max_connections=5`).

## 3. Verify Schema & Integration
1. Update or add tests in `tests/test_ducklake_integration.py`.
2. Ensure live remote DuckLake checks verify `get_ducklake_status().get("online")` and call `pytest.skip(...)` cleanly when `192.168.18.15:5000` is unreachable.
3. Run verification commands:
   ```bash
   python -c "from maildata.db import init_db; init_db()"
   pytest tests/test_ducklake_integration.py -v
   ruff check maildata/db.py maildata/ducklake_service.py maildata/routes/lakehouse.py
   ```
