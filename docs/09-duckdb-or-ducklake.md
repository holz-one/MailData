# One user or more: DuckDB and DuckLake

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
