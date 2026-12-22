# Categories

`email_categories` has one row per email and a true/false column for each category. Several can be true at once.

| Column | Means |
|---|---|
| `work` | your job or business: employer, colleagues, clients, projects |
| `bank` | bank accounts and cards: statements, transfers, alerts |
| `finance` | taxes, investments, crypto, loans, insurance, credit, pensions |
| `marketing` | promotional mail sent in bulk: company newsletters, ads, announcements |
| `sales` | selling something now: sales, discounts, quotes, a salesperson's pitch |
| `receipts` | proof of a purchase: order confirmations, receipts, paid invoices, shipping |
| `school` | school, college or university |
| `family` | family members and family matters |
| `services` | services you have an account with: utilities, phone, apps, government, health, password resets |
| `starred_flagged` | starred or flagged on the mail server; empty if the server no longer has the message |
| `spam` | unwanted bulk mail |
| `scams` | phishing, fraud, fake invoices, extortion |
| `jobs` | job alerts, applications, recruiters, interviews |
| `subscription` | recurring subscriptions and memberships, and mailing lists you joined |

* **Rules come first.** An address or domain that always turns a category on, when it is the sender or a recipient.
  A domain includes its subdomains. The older whitelist rules count too (`personal` there means `family`),
  except those for your own accounts: nearly all mail is addressed to one of them.
* **Then the local AI** (Ollama: `LOCAL_CLASSIFIER_MODEL`, or `gemma2:9b`, with `qwen2.5:7b` if that fails) decides
  every category but `starred_flagged`, from the sender, recipient, subject, the first 2,000 characters of the
  Markdown and the attachments' text, and their names. A rule's category stays on whatever the AI says. `by_rule` and `by_ai` record
  which said what, so changing a rule needs no AI.
* **"Not" rules**, such as `not-work`, stop the AI from turning a category on for mail from an address or domain, or for
  mail you sent to it. Use them for bulk senders, with another rule for where their mail does belong.
  Where rules disagree, one that turns a category on wins, except that one address beats its whole domain.
* **`work` is asked about twice.** The AI says yes to it too easily, so a second, stricter question has to confirm it.
* **Starred and folders** come from the mail server, as the stored mail doesn't record them: archiving records
  each message's folder and flags in `email_server_state`, and `maildata categories flags` asks the servers, read-only,
  about the mail stored before. A message in a Junk folder is pointed out to the AI.

```bash
maildata categories add-rule work example.com        # and: add-rule school example.edu, add-rule family name@example.net
maildata categories rules                            # list them; remove-rule RULE_ID
maildata categories flags                            # starred and folders from the mail servers, read-only
maildata categories add-rule not-work news.example    # the AI can't turn work on for this sender; another rule still can
maildata categories recheck work                     # ask the AI again, more strictly, where it alone said work
maildata categories run --limit 50 --dry-run         # what it would decide for 50 emails, without saving
maildata categories run                              # everything not done; run it again to go on where it stopped
maildata categories run --parallel 4                 # about twice as fast, if Ollama runs with OLLAMA_NUM_PARALLEL=4
maildata categories stats
```

```sql
SELECT e.date, e.sender, e.subject FROM emails e JOIN email_categories c ON c.email_id = e.id
WHERE c.receipts AND NOT c.scams ORDER BY e.date DESC;
```

The app's category pages, filters and tags use these. New mail gets the rules' categories at once, and the AI's when the
archiving is done. The older single `category` column is still filled, and your own tags are kept in it.
