# mbox2db.py (old tool)

MailData's first command-line tool. It reads `.mbox` files into the database, and later gained a few
other options. The `maildata` command and the web app have replaced most of it. It is kept for
loading old mailbox files by hand.

Run it from the MailData folder:

```bash
python scripts/mbox2db.py --mail-dir ./mail
```

## What it does

Without other options, it finds every `.mbox` file under `--mail-dir` (default `./mail`), including
Apple Mail's `Name.mbox/mbox` folders, and adds one row per message to the `emails` table.
Messages that were already added from the same file and position are skipped.

It uses the database set in `.env` (`MAILDATA_DATABASE`), so with `ducklake` it writes to the shared database.

## Before you use it

* **It does not send mail to the Warehouse.** It adds database rows only. With DuckLake, other users
  see the messages in lists but can't open the originals or their attachments.
* **`--smart-archive` deletes mail from the mail server** unless you add `--keep-on-server` or `--dry-run`.
* **`--older-than` does nothing.** It is accepted but ignored, so `--smart-archive` also archives and
  deletes newer mail.
* **`--web` is broken.** Use `maildata web`.

## Options and what to use instead

| Option | What it does | Use instead |
|---|---|---|
| `--mail-dir DIR` | Adds the `.mbox` files in a folder to the database | None for loading a folder. `maildata warehouse-import` only sends `MailBoxData/` |
| `--stats` | Shows totals and the top mail sources | `maildata stats` |
| `--sync-account ID` | Fetches up to 50 of the newest inbox messages | Sync in the web app |
| `--smart-archive ID` | Archives up to 50 messages per folder, then deletes them from the server | `maildata archive --account ID` (add `--no-delete` to keep them on the server) |
| `--index-vectors N` | Creates search embeddings for up to N emails (100 if N is left out) | None on the command line |
| `--deduplicate` | Removes duplicate emails from the database | None on the command line |
| `--web` | Broken | `maildata web` |
