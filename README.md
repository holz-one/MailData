# MailData

<p align="center">
  <img src="maildata.jpg" alt="MailData - Local AI Email Archiving & Inspection" width="100%">
</p>

MailData archives, searches and inspects your email on your own computer. It saves mail from your mail servers as one
file per message, and shows it safely in a web app.

- **Archive:** fetches mail from iCloud, Gmail and Hotmail/Outlook, and moves it to the server's Trash only after checking the saved copy.
- **Read safely:** blocks scripts, tracking pixels and dangerous attachments, and warns about phishing links.
- **Search:** finds mail by keyword or by meaning, and groups it into conversations.
- **Local AI:** sorts mail into categories, summarizes conversations and looks for scams, with models in [Ollama](https://ollama.com).
- **One user or more:** keeps everything in a DuckDB file, or shares it through a DuckLakeHouse server.

## Quick start

You need Python 3.11 or newer, and [Ollama](https://ollama.com) for the AI features.

```bash
./install.sh             # makes .venv and .env, and gets the AI models
nano .env                # your mail accounts and settings
source .venv/bin/activate
python run_web.py        # then open http://127.0.0.1:5000
```

Common commands:

```bash
maildata stats                                    # what is in the database
maildata archive --account ACCOUNT_ID --no-delete # save mail, and leave it on the server
maildata categories run --limit 50 --dry-run      # try the AI categories without saving
```

## Documentation

| | |
|---|---|
| **Start here** | |
| [01 Installation](docs/01-installation.md) | Automatic and manual setup, `.env`, AI models |
| [02 Features](docs/02-features.md) | What MailData does, and how |
| [03 Web interface](docs/03-web-interface.md) | Every page of the web app |
| [04 Command line](docs/04-command-line.md) | `maildata`, the AI agents, PostgreSQL |
| **In depth** | |
| [05 Security and privacy](docs/05-security.md) | HTML, images, attachments and links |
| [06 AI agents](docs/06-ai-agents.md) | Summaries, categories, threats, archiving |
| [07 Categories](docs/07-categories.md) | The categories, your rules and the AI |
| [08 Mail as Markdown](docs/08-mail-as-markdown.md) | Messages and attachments as Markdown and JSON |
| **Storage** | |
| [09 DuckDB or DuckLake](docs/09-duckdb-or-ducklake.md) | One user or more, and switching between them |
| [10 Lakehouse and Warehouse](docs/10-lakehouse-and-warehouse.md) | Archiving to DuckLake and importing mailboxes |
| [11 Database tables](docs/11-database-tables.md) | Files, tables and columns |
| **Reference** | |
| [12 Old mailbox loader](docs/12-old-mailbox-loader.md) | `scripts/mbox2db.py`, mostly replaced by `maildata` |
| [13 Agent configuration](docs/13-agent-configuration.md) | `GEMINI.md` and skills for AI coding tools |

## License

[BSD 3-Clause](LICENCE.md). Copyright (c) 2025-2026, A. K. Holz <salamcast@gmail.com>
