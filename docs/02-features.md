# Features

## Single-Email Archival Tree (`MailBoxData/`)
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

## Conversation Threading & Chain Linking Engine
* New mail joins its conversation when it is saved: the one of the message it answers (`In-Reply-To`, then `References`), also when that one arrives later.
* Without those headers, a `Re:` or `Fwd:` joins an earlier email with the same subject, from the half year before, that shares a person with it. Alerts and ads that only have the same subject stay apart.
* `maildata threads` links mail stored by older versions; `--all` links everything again, and `--dry-run` only says how much would change.
* Calculates chronological reply depth (`thread_depth`), constructing complete parent-child conversation trees.
* Provides interactive conversation timelines in the web UI with direct branch navigation between replies.

## Repeated & Quoted Text Stripping
* Detects and strips reply headers (`On ... wrote:`, `-----Original Message-----`, forwarded blocks, lines starting with `>`, and mobile signatures) into `clean_body`.
* Single-email views display the clean body by default, with an expandable collapsible toggle (*"Show Quoted / Repeated Thread History"*) to view original raw context on demand.

## Semantic Vector Similarity Search
* Natural language vector search using DuckDB's native `array_cosine_similarity` on 768-dimensional embeddings.
* Uses local **[embeddinggemma-2](https://ollama.com/library/embeddinggemma-2)** via Ollama. Google's **Gemini API** is only used if `EMBEDDING_PROVIDER=gemini` asks for it, as it is sent the text of your mail.
* Attachments that could be converted are searched too. New mail is indexed when it is saved; `maildata index` does the rest, and `--rebuild` moves everything to one model.

## Multi-Account IMAP Sync & Modern Auth (OAuth 2.0)
* Live bidirectional IMAP synchronization with SSL and modern security:
  * **iCloud / .Mac / .Me** (`imap.mail.me.com:993`) via App-Specific Passwords.
  * **Google Gmail** (`imap.gmail.com:993`) via App Passwords.
  * **Hotmail / Outlook** (`outlook.office365.com:993`) via **Modern Authentication (OAuth 2.0 / SASL XOAUTH2)** RFC 8628 Device Flow with automatic offline token refresh.
* Granular folder selection (`INBOX`, `Junk`, `Archive`, etc.) with UID tracking.

## Archival Job Queue & Live Progress Monitor
* Thread-safe sequential `JobQueue` ensuring non-blocking background task execution and preventing DuckDB write-lock contention.
* Real-time progress monitoring via Server-Sent Events (SSE) with a slide-over drawer and navbar pulse badge.

## Saving Mail and Emptying the Mail Server
* Live external IMAP mailbox browser directly in the web UI (`/server-browser`).
* Dual-row mailbox display distinguishing local on-disk storage (`MailBoxData/...`) from live server mailboxes.
* Checkbox-based selective and bulk archival into single-mbox files and DuckDB indexing.
* **One way for every button and command** (`maildata/mail_store.py`): mail that is stored already is not stored again. New mail gets its files, Markdown, attachments, categories, conversation and search index.
* **Move to Trash, never erase.** An email leaves its folder only after the saved copy (in the Warehouse with DuckLake) was read back and is the same message. Starred mail stays, and you can choose which categories may leave. A server without a Trash folder keeps everything.
* **Reverse Order Sorting:** 1-click toggle to list oldest emails first, prioritizing older messages for review and archival.

## DuckLake Analytical Lakehouse & Warehouse Storage
* **Remote Lakehouse Architecture:** Integrates directly with remote DuckLake nodes (Orange Pi RV2, `https://ducklake.lab.holz.one`, project `maildata`).
* **Columnar Parquet Engine:** Streams archived structured email metadata into category-partitioned DuckLake Parquet tables (`marketing_sales`, `work`, `finance`, etc.) with automated small-batch inlining and Parquet buffer flushing.
* **Warehouse Raw Storage:** Stores exact, byte-for-byte `.mbox` archives in the DuckLake Warehouse as `[email]/YYYY/MM/DD/msg_*.mbox`, with each message's attachments extracted into a folder named after the file, and the message, its metadata and its attachments as Markdown and JSON beside them (see [Mail as Markdown](08-mail-as-markdown.md)).
* **Selective Move & Local Reclaim:** Select emails by age threshold (older than 3m, 6m, 1y, 2y), category, or individual checkboxes in the UI to upload to DuckLake and safely delete local `.mbox` files to free disk space.
* **Interactive SQL Query Console:** Vectorized DuckDB SQL console executing live queries on the remote lakehouse with CSV export.
