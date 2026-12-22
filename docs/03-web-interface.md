# Web interface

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

## Dual-Row Mailboxes Overview (`/mailboxes`)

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

## Live Server Email Browser (`/server-browser`)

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

## Web Navigation Sitemap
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
