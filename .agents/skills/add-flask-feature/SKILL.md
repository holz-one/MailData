---
name: add-flask-feature
description: Use when adding or modifying Flask routes, JSON APIs, background JobQueue endpoints, or Tailwind/Jinja2 views in MailData (maildata/routes/, maildata/templates/, maildata/__init__.py).
---

# Adding a Flask Route, JobQueue Task, & UI View

Follow this workflow when adding new web pages or API endpoints in MailData.

## 1. Choose or Create the Blueprint
- Place route handlers in the appropriate blueprint under `maildata/routes/`:
  - Core views & `/api/jobs*`: `maildata/routes/main.py` (`main_bp`)
  - Search & vectors: `maildata/routes/search.py` (`search_bp`)
  - IMAP/OAuth accounts: `maildata/routes/accounts.py` (`accounts_bp`)
  - Live IMAP browsing & purge: `maildata/routes/server_browser.py` (`server_browser_bp`)
  - DuckLake & Warehouse UI/SQL: `maildata/routes/lakehouse.py` (`lakehouse_bp`)
- If adding a new blueprint module, register it inside `create_app()` in `maildata/__init__.py`.

## 2. Protect DuckDB Writes with `JobQueue`
- DuckDB (`databases/emails.duckdb`) supports only a single writer.
- **Read-only requests**: Open `con = get_db(read_only=True)` from `maildata/db.py` and always close it in `try/finally`.
- **Long-running or write operations**: Enqueue a worker function through `maildata.job_queue.job_queue` so writes run sequentially without DuckDB lock errors:
  ```python
  from maildata.job_queue import job_queue

  def run_task(progress_callback=None):
      if progress_callback:
          progress_callback(0, total, "Starting task...")
      # ... perform work, calling progress_callback(done, total, step_msg)
      return {"success": True, "message": "Completed task."}

  job_id = job_queue.enqueue(
      name="Human-readable task title",
      func=run_task,
      job_type="custom_task",
  )
  return jsonify({"success": True, "job_id": job_id})
  ```

## 3. Enforce Zero-Trust Rendering in Templates
- Extend `maildata/templates/base.html` and follow existing Tailwind CSS v3 utility conventions (`bg-slate-900`, `border-slate-800`, etc.).
- If adding a top-level page, add the link to the navigation bar in `maildata/templates/base.html` using `url_for('<blueprint>.<func>')`.
- **Never** render raw untrusted email HTML directly inside template DOM (`|safe` on raw message bodies is prohibited). Route HTML previews through `/emails/<id>/html` and sanitize links/images via `maildata/security.py`.
- For background job progress in JS, poll `/api/jobs/<job_id>`, trigger `fetchJobsAndUpdateUI()`, and use `showToast(type, title, message)` from `base.html`.

## 4. Verify with Flask `test_client()`
1. Add tests in `tests/` using `create_app().test_client()` (mock `IMAPSyncClient` or remote HTTP calls when testing offline; see `tests/test_server_browser_archive.py`).
2. Run verification commands:
   ```bash
   pytest -v
   ruff check maildata/ tests/
   ```
