# Mail as Markdown

Every message also gets Markdown and JSON, in the folder of its attachments, on your computer or in the
Warehouse, and the tables are filled from them:

```
.../2024/03/05/msg_111721_713cb5f1bc.mbox                         the message, byte for byte, as before
.../2024/03/05/msg_111721_713cb5f1bc/msg_111721_713cb5f1bc.md     its text as Markdown, without quoted replies
.../2024/03/05/msg_111721_713cb5f1bc/msg_111721_713cb5f1bc.json   sender, recipients, date, ids, thread, attachments
.../2024/03/05/msg_111721_713cb5f1bc/invoice.pdf                  an attachment, as sent
.../2024/03/05/msg_111721_713cb5f1bc/invoice.md                   the attachment as Markdown
```

* **The message:** from its HTML if it has any, as that keeps links, lists and tables; else its text. Scripts,
  styles, pictures from the internet (tracking pixels) and `javascript:` links are left out, and tables that only lay
  out a newsletter become plain text. Quoted replies are left out; a forwarded message (`Fwd:`) is kept whole.
* **Its metadata** (`.json`): the addresses, date, Message-ID, In-Reply-To and References, List-Id, the mailbox's
  SHA-256, and for each attachment its type, size, SHA-256, Markdown file and what became of it.
* **Attachments** become `name.md`, or `name (2).md` when two would clash, with
  [MarkItDown](https://github.com/microsoft/markitdown) for Word, Excel, PowerPoint, Outlook, HTML, CSV and text;
  `pdftotext` (Poppler) for PDFs, as it keeps Arabic and other right-to-left text in order; LibreOffice for older
  `.doc` and `.ppt` files; and MailData itself for OpenDocument files, attached mail, calendar entries and zip listings.
  Pictures, audio and video are not converted: MarkItDown would send audio to a speech service. Scanned PDFs have no text.
* Attachments are converted in a separate process, with a limit of 2 minutes and 3 GB each, as they come from strangers.
  Install the converters with `pip install 'maildata[markdown]'`, and `poppler-utils` and LibreOffice with your system's
  package manager. Without MarkItDown, messages still get their Markdown and JSON, and attachments are listed only.
  MarkItDown doesn't run on RISC-V, such as the Orange Pi RV2: convert on another machine.
* **Silver tables:** `emails.body` holds the message's Markdown, and `clean_body` the same without signatures and
  link addresses, for search and the AI agents. `email_attachments` lists every attachment with its Markdown.

New mail gets all of this when it is saved. For mail stored before, wherever it is:

```bash
maildata markdown --dry-run                              # how many mailboxes are to do
maildata markdown --limit 100 --to-folder ~/md-sample    # 100 messages into a local folder, to look at first
maildata markdown --account me@example.com --year 2024
maildata markdown                                        # everything; run it again to go on where it stopped
```

It only adds files: the mailboxes and attachments in the Warehouse stay as they are. `--no-silver` leaves the
tables alone, and `--force` converts again what was done before.
