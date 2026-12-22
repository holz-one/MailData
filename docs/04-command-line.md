# Command line

MailData provides flexible CLI tools for offline batch operations, automation scripts, and background processing.

## Offline AI Agent Pipeline (`scripts/run_ai_agents.py`)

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

### CLI Flags for `run_ai_agents.py`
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

## Unified CLI (`maildata`)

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

# True/false categories per email from rules and the local AI (see 07-categories.md)
maildata categories run --limit 50 --dry-run
```

## Old Mailbox Loader (`scripts/mbox2db.py`)

An old tool that the `maildata` command has mostly replaced. Read [Old mailbox loader](12-old-mailbox-loader.md) before using it.

## PostgreSQL Migration (`mbox2postgres.py`)

Migrate mbox files or partitioned `MailBoxData/` directory trees into a PostgreSQL database with automated schema creation and indexing:

```bash
# Ingest entire MailBoxData archive into PostgreSQL:
python mbox2postgres.py --dir ./MailBoxData --dbname maildata --create-schema

# Ingest a single mbox file:
python mbox2postgres.py --mbox ./my_mail.mbox --dbname maildata

# With full PostgreSQL connection string:
python mbox2postgres.py --url postgresql://postgres:password@localhost:5432/maildata --dir ./MailBoxData
```
