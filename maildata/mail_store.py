"""
The one way mail gets into MailData, and off the mail server.

Every button and command that fetches mail uses save_messages(), so an email is kept the same way whoever
asked for it and whichever database is used: its mailbox, attachments, Markdown and JSON under MailBoxData
(on this computer, or in the Warehouse with DuckLake), and its rows in the tables, linked to its conversation.

archive_uids() also takes mail off the server, but only to the server's Trash, and only after the saved copy
was read back and is the same message. Starred mail stays where it is.
"""

import email
import email.utils
import hashlib
import imaplib
import logging
import re
import ssl
from dataclasses import dataclass, field
from email.message import Message
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from maildata import config
from maildata.db import get_db, init_db, upsert

logger = logging.getLogger("maildata.mail_store")

GROUP = 25  # messages saved, checked and removed together
Progress = Optional[Callable[[int, int, str], None]]


@dataclass
class Fetched:
    """A message as the mail server sent it."""
    raw: bytes
    account: Dict[str, Any] = field(default_factory=dict)
    folder: str = ""
    flags: Sequence[str] = ()
    uid: str = ""


@dataclass
class Kept:
    """What became of it. error is empty when it is safely stored."""
    email_id: str = ""
    mbox_source: str = ""
    new: bool = False
    error: str = ""


# ---------------------------------------------------------------------------
# Comparing copies
# ---------------------------------------------------------------------------
def _without_from_line(data: bytes) -> bytes:
    return data.partition(b"\n")[2] if data.startswith(b"From ") else data


def _shape(data: bytes) -> list:
    """Each part's headers, without spaces, and its decoded content, without the '>' a mailbox puts before 'From '."""
    parts = []
    for part in email.message_from_bytes(data).walk():
        headers = [(k.lower(), re.sub(r"\s+", "", str(v))) for k, v in part.raw_items()]
        content = None
        if not part.is_multipart():
            content = (part.get_payload(decode=True) or b"").replace(b"\r\n", b"\n").rstrip(b"\n")
            content = re.sub(rb"(?m)^>(>*From )", rb"\1", content)
        parts.append((headers, content))
    return parts


def same_message(stored: Optional[bytes], raw: bytes) -> bool:
    """
    Whether a stored mailbox holds exactly this message. Copies may differ in how header lines are wrapped,
    in line ends, and in the mailbox format's own marks, but in no header, word or attachment.
    """
    if not stored or not raw.strip():
        return False
    stored = _without_from_line(stored)
    if stored.strip(b"\r\n") == raw.strip(b"\r\n"):
        return True
    try:
        return _shape(stored) == _shape(raw)
    except Exception:  # mail too broken to take apart: only an exact copy counts
        return False


def read_stored(mbox_source: str) -> Optional[bytes]:
    """The copy that counts: in the Warehouse when the database is shared, otherwise on this computer."""
    from maildata.warehouse_import import find_local, read_warehouse_mailbox

    if config.DATABASE == "ducklake":
        return read_warehouse_mailbox(mbox_source, timeout=60)
    file = find_local(mbox_source)
    return file.read_bytes() if file else None


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------
def clean_id(value: Any) -> str:
    """A Message-ID without the < > and spaces around or inside it."""
    return re.sub(r"[\s<>]", "", str(value or ""))


def message_id_of(msg: Message, raw: bytes) -> str:
    return clean_id(msg.get("Message-ID")) or f"gen_{hashlib.sha256(raw).hexdigest()[:24]}"


def reference_ids(msg: Message) -> List[str]:
    return list(dict.fromkeys(clean_id(i) for i in re.findall(r"<[^<>]+>", str(msg.get("References") or "")) if clean_id(i)))


def message_row(raw: bytes, msg: Message, username: str) -> Dict[str, Any]:
    """The emails row of a message."""
    from maildata.migrator import resolve_account_folder, resolve_date_path
    from maildata.parser import parse_email_message
    from maildata.scam_detector import heuristic_scam_score
    from maildata.threading_engine import clean_email_body

    row = parse_email_message(msg, "", "")
    message_id = message_id_of(msg, raw)
    folder = resolve_account_folder(recipient=row["recipient"], sender=row["sender"], mbox_source=username, msg=msg)
    year, month, day, time = resolve_date_path(row["date"])
    source = f"MailBoxData/{folder}/{year}/{month}/{day}/msg_{time}_{hashlib.sha256(raw).hexdigest()[:10]}.mbox"
    clean = clean_email_body(row["body"])[0]
    scam = heuristic_scam_score(row["subject"], clean, row["sender"])
    return {
        **row,
        "id": hashlib.sha256(f"{source}:{message_id}".encode()).hexdigest()[:32],
        "mbox_source": source,
        "subject": row["subject"] or "(No Subject)",
        "clean_body": clean,
        "is_archived": True,
        "is_suspicious": bool(scam.get("is_suspicious")),
        "scam_type": scam.get("scam_type"),
        "scam_confidence": float(scam.get("confidence") or 0.0),
        "scam_analysis": scam.get("reason") if scam.get("is_suspicious") else None,
        "message_id": message_id,
        "in_reply_to": next(iter(re.findall(r"<([^<>\s]+)>", str(msg.get("In-Reply-To") or ""))), None),
        "reference_ids": reference_ids(msg),
        "thread_id": None,  # link_threads() fills these
        "thread_depth": 0,
    }


def stored_copies(con, message_ids: Iterable[str]) -> Dict[str, List[tuple]]:
    """{Message-ID: [(email id, mbox_source)]} of these messages that are in the database."""
    found: Dict[str, List[tuple]] = {}
    ids = sorted({i for i in message_ids if i})
    for n in range(0, len(ids), 500):
        part = ids[n:n + 500]
        marks = ",".join("?" * len(part) * 2)
        for mid, email_id, source in con.execute(
                f"SELECT message_id, id, mbox_source FROM emails WHERE message_id IN ({marks}) AND mbox_source LIKE 'MailBoxData/%' ORDER BY id",
                [*part, *(f"<{i}>" for i in part)]).fetchall():
            found.setdefault(clean_id(mid), []).append((email_id, source))
    return found


def save_messages(messages: Sequence[Fetched], label: Optional[str] = None) -> List[Kept]:
    """
    Keeps these messages, and returns what became of each, in the same order. A message that is stored already
    is not stored again. Nothing is reported as kept unless its file could be read back and its row is there.

    label is an extra tag for the older single category column. The categories come from the rules at once,
    and from the AI when `maildata categories run` or categorize() is next used.
    """
    from maildata.categories import apply_rules_to_new, record_state, state_row
    from maildata.migrator import write_single_email_mbox
    from maildata.threading_engine import link_threads
    from maildata.warehouse_import import local_file, prepare_local, share_new_mail

    results = [Kept() for _ in messages]
    if not messages:
        return results
    init_db()
    con = get_db()
    try:
        parsed = []
        for message, kept in zip(messages, results):
            try:
                msg = email.message_from_bytes(message.raw)
                parsed.append((message, kept, msg, message_id_of(msg, message.raw)))
            except Exception as exc:
                kept.error = f"could not be read: {exc}"
        known = stored_copies(con, [p[3] for p in parsed])

        rows: Dict[str, Dict[str, Any]] = {}
        states = []
        for message, kept, msg, message_id in parsed:
            try:
                same = next(((i, s) for i, s in known.get(message_id, []) if s in (r["mbox_source"] for r in rows.values())
                             or same_message(read_stored(s), message.raw)), None)
                if same:
                    kept.email_id, kept.mbox_source = same
                else:
                    row = message_row(message.raw, msg, message.account.get("username", ""))
                    row["category"] = label
                    file = local_file(row["mbox_source"])
                    write_single_email_mbox(file, message.raw, row["sender"], str(msg.get("Date") or ""))
                    if not same_message(file.read_bytes(), message.raw):
                        raise OSError("the file is not complete")
                    kept.email_id, kept.mbox_source, kept.new = row["id"], row["mbox_source"], True
                    rows[row["id"]] = row
                    known.setdefault(message_id, []).append((row["id"], row["mbox_source"]))
                if message.folder:
                    states.append(state_row(kept.email_id, message.account.get("id") or message.account.get("username", ""),
                                            message.folder, list(message.flags)))
            except Exception as exc:
                kept.error = f"could not be saved: {exc}"

        new = [k.mbox_source for k in results if k.new and not k.error]
        try:
            upsert(con, "emails", list(rows.values()))
            record_state(con, states)
            if rows:
                link_threads(con)
                apply_rules_to_new(con, list(rows))
            present = set()
            ids = sorted({k.email_id for k in results if k.email_id})
            for n in range(0, len(ids), 500):
                part = ids[n:n + 500]
                present |= {r[0] for r in con.execute(f"SELECT id FROM emails WHERE id IN ({','.join('?' * len(part))})", part).fetchall()}
        except Exception as exc:
            for kept in results:
                kept.error = kept.error or f"could not be added to the database: {exc}"
            return results
        for kept in results:
            if not kept.error and kept.email_id not in present:
                kept.error = "is missing from the database"

        if new and config.DATABASE == "ducklake":
            problem = share_new_mail(new)
            if "not in the Warehouse" in problem:
                logger.warning("%s", problem)
        elif new:
            for source, reason in prepare_local(new, con).get("errors", {}).items():
                logger.warning("%s: %s", source, reason)
    finally:
        con.close()
    return results


def index_new(ids: Sequence[str]) -> int:
    """Makes the new emails findable by meaning. Never stops an import: what is missed can be indexed later."""
    from maildata.embeddings import index_emails

    try:
        return index_emails(ids=list(ids)) if ids else 0
    except Exception as exc:
        logger.warning("Not indexed for search yet: %s", exc)
        return 0


# ---------------------------------------------------------------------------
# Taking mail off the server
# ---------------------------------------------------------------------------
def _fetch(client, uid: str) -> tuple:
    """(message, flags) without marking it as read."""
    from maildata.categories import fetch_flags

    status, data = client.client.uid("FETCH", uid, "(UID FLAGS BODY.PEEK[])")
    raw = next((p[1] for p in data or [] if isinstance(p, tuple)), None)
    if status != "OK" or not raw:
        raise OSError("the server did not send the message")
    return raw, fetch_flags(data)


def new_totals() -> Dict[str, Any]:
    return {"saved": 0, "already_stored": 0, "moved_to_trash": 0, "starred_left": 0, "other_category_left": 0,
            "failed": 0, "new_ids": [], "files": [], "problems": []}


def archive_uids(
    client,
    account: Dict[str, Any],
    folder: str,
    uids: Sequence[str],
    remove: bool = False,
    only_categories: Optional[Sequence[str]] = None,
    label: Optional[str] = None,
    wanted: Optional[Callable[[Message], bool]] = None,
    progress: Progress = None,
    totals: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Saves these messages of one folder. With remove, each is then moved to the server's Trash, once the stored copy
    is confirmed to be the same message: not if it is starred, and with only_categories, only if it is in one of them.
    wanted can leave messages out by looking at them.
    """
    from maildata.categories import categories_of, categorize

    totals = totals if totals is not None else new_totals()
    select = client.client.select(f'"{folder}"', readonly=not remove)
    if select[0] != "OK":
        select = client.client.select(folder, readonly=not remove)
    if select[0] != "OK":
        totals["problems"].append(f"could not open {folder}")
        return totals
    in_trash = remove and folder == client.trash_folder()

    uids = [str(u) for u in uids]
    for start in range(0, len(uids), GROUP):
        group: List[Fetched] = []
        for uid in uids[start:start + GROUP]:
            try:
                raw, flags = _fetch(client, uid)
                if wanted is None or wanted(email.message_from_bytes(raw)):
                    group.append(Fetched(raw, account, folder, flags, uid))
            except (imaplib.IMAP4.abort, ConnectionError, ssl.SSLError):
                raise
            except Exception as exc:
                totals["failed"] += 1
                logger.warning("Not archived, left on the server (%s, UID %s): %s", folder, uid, exc)
        kept = save_messages(group, label)
        new_ids = [k.email_id for k in kept if k.new and not k.error]
        totals["new_ids"] += new_ids
        totals["files"] += [k.mbox_source for k in kept if k.new and not k.error]
        totals["saved"] += len(new_ids)
        totals["already_stored"] += sum(1 for k in kept if not k.new and not k.error)

        if only_categories and remove:
            categorize(ids=[k.email_id for k in kept if not k.error])  # only those the AI has not done yet
        groups = categories_of([k.email_id for k in kept if k.email_id]) if only_categories and remove else {}
        leaving = []
        for message, result in zip(group, kept):
            if result.error:
                totals["failed"] += 1
                logger.warning("Left on the server (%s, UID %s): %s", folder, message.uid, result.error)
            elif not remove or in_trash:
                continue
            elif "\\Flagged" in message.flags:
                totals["starred_left"] += 1
            elif only_categories and not set(only_categories) & set(groups.get(result.email_id, ())):
                totals["other_category_left"] += 1
            elif not same_message(_read_quietly(result.mbox_source), message.raw):
                totals["failed"] += 1
                logger.warning("Left on the server (%s, UID %s): its saved copy could not be confirmed", folder, message.uid)
            else:
                leaving.append(message.uid)
        if leaving:
            try:
                moved = client.move_to_trash(leaving)
                totals["moved_to_trash"] += moved
                if moved < len(leaving):
                    totals["problems"].append(f"the server did not confirm moving {len(leaving) - moved} message(s) to Trash")
            except (imaplib.IMAP4.abort, ConnectionError, ssl.SSLError):
                raise
            except Exception as exc:
                totals["problems"].append(str(exc))
        if progress:
            done = min(start + GROUP, len(uids))
            progress(done, len(uids), f"{folder}: {done:,} of {len(uids):,}")
    return totals


def pick(
    client,
    folder: str,
    uids: Sequence[str],
    remove: bool = False,
    only_categories: Optional[Sequence[str]] = None,
    limit: Optional[int] = None,
    only_stored: bool = False,
) -> List[str]:
    """
    Those of these messages in the open folder that there is something to do for, the first ones up to limit:
    not stored yet, or stored and allowed to go to Trash. So mail that has to stay is not looked at on every run.
    """
    from maildata.categories import categories_of

    remove = remove and folder != client.trash_folder()
    starred = set()
    if remove:
        status, found = client.client.uid("SEARCH", None, "FLAGGED")
        if status != "OK":
            raise OSError(f"could not see which messages in {folder} are starred")
        starred = set((found[0] or b"").decode().split()) if found else set()
    chosen: List[str] = []
    for start in range(0, len(uids), 500):
        part = list(uids[start:start + 500])
        ids = client.message_ids(part)
        con = get_db(read_only=True)
        try:
            known = stored_copies(con, ids.values())
            groups = categories_of([i for copies in known.values() for i, _ in copies], con) if remove and only_categories else {}
        finally:
            con.close()
        for uid in part:
            copies = known.get(ids.get(uid, ""), [])
            if not copies:
                take = not only_stored
            else:
                take = remove and uid not in starred and (
                    not only_categories or any(set(only_categories) & set(groups.get(i, ())) for i, _ in copies))
            if take:
                chosen.append(uid)
                if limit and len(chosen) >= limit:
                    return chosen
    return chosen


def clean_categories(value: Any) -> List[str]:
    """Category names from a form or the command line. Raises ValueError for one that doesn't exist."""
    from maildata.categories import CATEGORIES

    names = value.split(",") if isinstance(value, str) else list(value or [])
    names = [str(n).strip().lower() for n in names if str(n).strip()]
    if unknown := [n for n in names if n not in CATEGORIES]:
        raise ValueError(f"Not a category: {', '.join(unknown)}. Choose from: {', '.join(CATEGORIES)}")
    return list(dict.fromkeys(names))


def _read_quietly(mbox_source: str) -> Optional[bytes]:
    try:
        return read_stored(mbox_source)
    except Exception:
        return None


def summary_text(totals: Dict[str, Any], remove: bool) -> str:
    text = f"Saved {totals['saved']:,} new email(s); {totals['already_stored']:,} were already stored."
    if remove:
        text += f" Moved {totals['moved_to_trash']:,} to the server's Trash."
        if totals["starred_left"]:
            text += f" {totals['starred_left']:,} starred left in place."
        if totals["other_category_left"]:
            text += f" {totals['other_category_left']:,} in other categories left in place."
    if totals["failed"]:
        text += f" {totals['failed']:,} could not be saved or confirmed, and were left on the server."
    if totals["problems"]:
        text += " Problems: " + "; ".join(dict.fromkeys(totals["problems"])) + "."
    return text


def sort_new(ids: Sequence[str], progress_callback: Progress = None, model: Optional[str] = None) -> Dict[str, Any]:
    """Asks the AI for the categories of these emails. Never stops an import: what is missed is done by the next run."""
    from maildata.categories import categorize

    try:
        result = categorize(ids=list(ids), progress=progress_callback, model=model) if ids else {"categorized": 0}
        return {"success": True, "message": f"Sorted {result['categorized']:,} new email(s) into categories.", **result}
    except Exception as exc:
        logger.warning("Not sorted by the AI yet: %s", exc)
        return {"success": False, "message": f"Not sorted by the AI yet: {exc}"}


def finish(totals: Dict[str, Any], sort: bool = True, progress: Progress = None, model: Optional[str] = None) -> str:
    """After archiving: sorts and indexes the new mail, and says whether all of it is in the Warehouse."""
    from maildata.warehouse_import import share_new_mail

    if sort:
        sort_new(totals["new_ids"], progress, model)
    index_new(totals["new_ids"])
    return share_new_mail(totals["files"])  # sends only what an earlier try could not
