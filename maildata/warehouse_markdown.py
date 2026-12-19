"""
Markdown and JSON for the mail in the Warehouse, and from them the silver tables.

New mail gets its .md and .json files when it is sent to the Warehouse (warehouse_import). For the
mail already there, add_markdown() reads each mailbox from the Warehouse and adds the new files beside
it: the mailbox and its attachments are never changed. It then sets the message's body in the emails
table to the Markdown, and fills email_attachments.

    maildata markdown --dry-run          how much there is to do
    maildata markdown --limit 50 --to-folder ~/md-sample
                                         converts 50 messages into a local folder, to look at first
    maildata markdown                    all of it; run it again to go on where it stopped
"""

import logging
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

from maildata.config import DATABASES_DIR, get_ducklake_client

logger = logging.getLogger("maildata.warehouse_markdown")

MANIFEST = DATABASES_DIR / "warehouse_markdown.sqlite3"
VERSION = 1  # raise to convert everything again after the conversion changes
SILVER_MARKDOWN = 1024 * 1024
_REMOTE = re.compile(r"^MailBoxData/([^/]+)/(\d{4})/\d{2}/\d{2}/[^/]+\.mbox$")

Progress = Optional[Callable[[int, int, str], None]]


# ---------------------------------------------------------------------------
# Silver
# ---------------------------------------------------------------------------
def local_source(remote_mbox: str) -> str:
    """'MailBoxData/me@example.com/...' -> 'MailBoxData/me_AT_example_com/...', as emails.mbox_source has it."""
    from maildata.migrator import sanitize_folder_name

    _, account, rest = remote_mbox.split("/", 2)
    return f"MailBoxData/{sanitize_folder_name(account)}/{rest}"


def write_silver(con, metas: List[Dict[str, Any]], body: bool) -> Dict[str, int]:
    """
    Fills email_attachments for these converted mailboxes and, with body, sets emails.body (and clean_body)
    to the Markdown. Each meta is what mail_markdown.mailbox_files() returned, plus "mbox_source".
    """
    from maildata.db import update_rows, upsert
    from maildata.threading_engine import clean_email_body

    sources = sorted({m["mbox_source"] for m in metas})
    ids: Dict[str, List[str]] = {}
    for i in range(0, len(sources), 400):
        part = sources[i:i + 400]
        rows = con.execute(
            f"SELECT id, mbox_source FROM emails WHERE mbox_source IN ({', '.join('?' * len(part))})", part
        ).fetchall()
        for email_id, source in rows:
            ids.setdefault(source, []).append(email_id)

    attachments, bodies = [], []
    for meta in metas:
        for email_id in ids.get(meta["mbox_source"], []):
            if body:
                text = meta["body_markdown"]
                bodies.append({"id": email_id, "body": text, "clean_body": clean_email_body(text)[0] or text})
        email_id = next(iter(ids.get(meta["mbox_source"], [])), None)
        when = datetime.fromisoformat(meta["converted_at"]).replace(tzinfo=None)
        for item in meta["attachments"]:
            markdown = meta["attachment_markdown"].get(item["name"])
            if markdown and len(markdown.encode()) > SILVER_MARKDOWN:
                markdown = markdown.encode()[:SILVER_MARKDOWN].decode("utf-8", "ignore")
            attachments.append({
                "id": f"{meta['folder']}/{item['name']}",
                "email_id": email_id,
                "mbox_source": meta["mbox_source"],
                "name": item["name"],
                "content_type": item["content_type"],
                "size_bytes": item["size"],
                "sha256": item["sha256"],
                "markdown_path": f"{meta['folder']}/{item['markdown']}" if item["markdown"] else None,
                "markdown": markdown,
                "converter": item["converter"],
                "note": item["note"],
                "converted_at": when,
            })
    update_rows(con, "emails", bodies)
    upsert(con, "email_attachments", attachments)
    return {"bodies": len(bodies), "attachment_rows": len(attachments), "not_in_database": sum(1 for s in sources if s not in ids)}


# ---------------------------------------------------------------------------
# The mail already in the Warehouse
# ---------------------------------------------------------------------------
class Manifest:
    """The mailboxes done, with the version of the conversion, so that a run goes on where the last one stopped."""

    def __init__(self, path: Optional[Path] = None):
        path = Path(path or MANIFEST)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS done (remote TEXT PRIMARY KEY, version INTEGER, silver INTEGER, at TEXT)")

    def done(self, version: int, silver: bool) -> set:
        sql = "SELECT remote FROM done WHERE version >= ?" + (" AND silver = 1" if silver else "")
        return {r[0] for r in self.db.execute(sql, (version,))}

    def mark(self, remotes: List[str], silver: bool) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.db.executemany(
            "INSERT OR REPLACE INTO done VALUES (?, ?, ?, ?)", [(r, VERSION, int(silver), now) for r in remotes]
        )
        self.db.commit()

    def close(self) -> None:
        self.db.close()


def warehouse_mailboxes(client, account: Optional[str] = None, year: Optional[str] = None) -> List[str]:
    """Every mailbox file under MailBoxData in the Warehouse, optionally of one address and year."""
    found, offset = [], 0
    while True:
        page = client.search_warehouse_files(query="", format_filter="mbox", limit=1000, offset=offset)
        if page.get("status") != "success":
            raise RuntimeError(f"The Warehouse could not be listed: {page.get('error') or page}")
        files = page.get("files") or []
        for f in files:
            path = f.get("relative_path") or ""
            match = _REMOTE.match(path)
            if not match or (account and match[1].lower() != account.lower()) or (year and match[2] != str(year)):
                continue
            found.append(path)
        offset += len(files)
        if not files or offset >= page.get("total_count", 0):
            break
    return sorted(set(found))


def _read(client, remote: str) -> bytes:
    result = client.read_warehouse_file(remote)
    content = result.get("raw_content")
    if not isinstance(content, bytes):
        raise RuntimeError(str(result.get("error") or "no content"))
    return content


def _batches(items: List[str], size: int) -> Iterator[List[str]]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


def add_markdown(
    account: Optional[str] = None,
    year: Optional[str] = None,
    limit: Optional[int] = None,
    dry_run: bool = False,
    force: bool = False,
    silver: bool = True,
    to_folder: Optional[Path] = None,
    progress: Progress = None,
    client=None,
    manifest_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Adds the .md and .json files to the mail already in the Warehouse, and with silver also updates
    the emails and email_attachments tables. With to_folder, the files are written there instead, and
    nothing on the server changes.
    """
    from maildata import warehouse_import as wi
    from maildata.mail_markdown import Converter, mailbox_files

    client = client or get_ducklake_client(timeout=300)
    wi._check_destination(client)
    manifest = Manifest(manifest_path)
    silver = silver and to_folder is None
    try:
        everything = warehouse_mailboxes(client, account, year)
        done = set() if force or to_folder else manifest.done(VERSION, silver)
        waiting = [r for r in everything if r not in done]
        waiting = waiting[:limit] if limit else waiting
        totals: Dict[str, Any] = {
            "mailboxes": 0, "markdown_files": 0, "attachments": 0, "converted": 0, "bytes": 0,
            "bodies": 0, "attachment_rows": 0, "not_in_database": 0, "notes": {},
        }
        errors: Dict[str, str] = {}
        if dry_run:
            return {"status": "success", "dry_run": True, "in_warehouse": len(everything),
                    "already_done": len(everything) - len([r for r in everything if r not in done]),
                    "to_do": len(waiting), "errors": errors,
                    "message": f"{len(waiting):,} of {len(everything):,} mailboxes would get Markdown."}

        con = None
        if silver:
            from maildata.db import get_db, init_db

            init_db()  # makes email_attachments, if it is new
            con = get_db()
        with Converter() as converter, closing(con) if con else _nothing():
            for batch in _batches(waiting, 100):
                members: Dict[str, bytes] = {}
                metas: List[Dict[str, Any]] = []
                for remote in batch:
                    try:
                        data = _read(client, remote)
                        parts = wi.mailbox_attachment_parts(data)
                        files, meta = mailbox_files(remote, data, parts, remote.split("/")[1], converter)
                    except Exception as exc:
                        errors[remote] = f"{type(exc).__name__}: {exc}"
                        continue
                    meta["mbox_source"] = local_source(remote)
                    meta["remote"] = remote
                    members.update(files)
                    metas.append(meta)
                    totals["attachments"] += len(meta["attachments"])
                    totals["converted"] += len(meta["attachment_markdown"])
                    for item in meta["attachments"]:
                        if item["note"]:
                            key = re.sub(r"\(.*", "", item["note"]).strip()
                            totals["notes"][key] = totals["notes"].get(key, 0) + 1

                sent = _store(client, members, metas, to_folder, errors)
                if con is not None and sent:
                    try:
                        for key, value in write_silver(con, sent, body=True).items():
                            totals[key] += value
                    except Exception as exc:
                        for meta in sent:
                            errors[meta["remote"]] = f"Silver tables: {exc}"
                        sent = []
                if to_folder is None:
                    manifest.mark([m["remote"] for m in sent], silver)
                totals["mailboxes"] += len(sent)
                totals["markdown_files"] += sum(1 for name in members if name.endswith((".md", ".json")))
                totals["bytes"] += sum(len(v) for v in members.values())
                if progress:
                    progress(totals["mailboxes"] + len(errors), len(waiting),
                             f"{totals['mailboxes']:,} mailboxes, {totals['converted']:,} attachments converted")
    finally:
        manifest.close()

    totals["notes"] = dict(sorted(totals["notes"].items(), key=lambda kv: -kv[1]))
    where = f"in {to_folder}" if to_folder else "in the Warehouse"
    return {
        "status": "success" if not errors else "partial", "dry_run": False, **totals, "errors": errors,
        "message": (
            f"Added Markdown for {totals['mailboxes']:,} mailboxes {where}, with {totals['converted']:,} of "
            f"{totals['attachments']:,} attachments converted. Bodies set in the emails table: {totals['bodies']:,}. "
            f"Problems: {len(errors):,}."
        ),
    }


class _nothing:
    def __enter__(self):
        return None

    def __exit__(self, *_):
        return False


def _store(client, members: Dict[str, bytes], metas: List[Dict[str, Any]], to_folder: Optional[Path],
           errors: Dict[str, str]) -> List[Dict[str, Any]]:
    """Sends the files, or writes them to to_folder. Returns the metas whose files all arrived intact."""
    import hashlib

    from maildata import warehouse_import as wi

    if not members:
        return []
    if to_folder is not None:
        root = Path(to_folder).expanduser().resolve()
        for name, data in members.items():
            path = (root / name).resolve()
            if root not in path.parents:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return metas
    result = wi._send(client, members)
    good = []
    for meta in metas:
        mine = [n for n in members if n.startswith(meta["folder"] + "/")]
        bad = [n for n in mine if (result["files"].get(n) or {}).get("sha256") != hashlib.sha256(members[n]).hexdigest()]
        if bad:
            errors[meta["remote"]] = f"{Path(bad[0]).name}: {(result.get('errors') or {}).get(bad[0]) or 'checksum does not match'}"
        else:
            good.append(meta)
    return good


def summary_lines(result: Dict[str, Any]) -> List[str]:
    lines = [result["message"]]
    for note, count in (result.get("notes") or {}).items():
        lines.append(f"  {count:>7,}  {note}")
    return lines
