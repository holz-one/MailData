"""
Imports local mailboxes, with their attachments extracted, into the DuckLake Warehouse.

The files are the same on this computer and in the Warehouse, so that moving there is only a copy:

    MailBoxData/<email>/<YYYY>/<MM>/<DD>/<file>.mbox
    MailBoxData/<email>/<YYYY>/<MM>/<DD>/<file>/<attachment>, and the Markdown and JSON (see mail_markdown)

In the tables, mbox_source names a mailbox as MailBoxData/<user>_AT_<domain>/<YYYY>/<MM>/<DD>/<file>.mbox,
in both databases. Older versions also had that folder name on this computer: such files are still found.

MailBoxData is a top-level Warehouse folder, /srv/Warehouse/MailBoxData. The server has to be told
that it belongs to this project, with storage.project_folders in its server.yaml.

Files are sent in batches, and each one counts as imported only once the server has
returned a matching SHA-256. A small local database remembers what was imported, so an
interrupted import carries on where it stopped.
"""

import email
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import tarfile
import time
import unicodedata
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from maildata.config import (
    BASE_DIR,
    DATABASE,
    DATABASES_DIR,
    DUCKLAKE_BASE_URL,
    DUCKLAKE_PROJECT,
    get_configured_accounts,
    get_ducklake_client,
)
from maildata.db import get_db
from maildata.migrator import sanitize_folder_name
from maildata.mail_markdown import FORMAT, NOT_CONVERTED_YET, mailbox_files
from maildata.parser import extract_attachments

logger = logging.getLogger("maildata.warehouse_import")

MAIL_ROOT = "MailBoxData"
MANIFEST = DATABASES_DIR / "warehouse_import.sqlite3"
BATCH_BYTES = 32 * 1024 * 1024
BATCH_FILES = 500
MAX_NAME_BYTES = 180

_LOCAL_PATH = re.compile(rf"^{MAIL_ROOT}/([^/]+)/(\d{{4}}/\d{{2}}/\d{{2}}/[^/]+\.mbox)$")

Progress = Optional[Callable[[int, int, str], None]]


class WarehouseImportError(RuntimeError):
    """The server refused or could not be reached, so the import stopped."""


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------
def account_email(folder: str) -> str:
    """'me_AT_example_com' -> 'me@example.com', preferring the exact address of a configured account."""
    for account in get_configured_accounts():
        address = (account.get("username") or "").strip().lower()
        if "@" in address and sanitize_folder_name(address) == folder:
            return address
    user, sep, domain = folder.partition("_AT_")
    return f"{user}@{domain.replace('_', '.')}" if sep else folder


def warehouse_path(mbox_source: str) -> Optional[str]:
    """Where a local mailbox file lives in the Warehouse, or None if it isn't in the MailBoxData layout."""
    match = _LOCAL_PATH.match(str(mbox_source or ""))
    return f"{MAIL_ROOT}/{account_email(match[1])}/{match[2]}" if match else None


def local_file(mbox_source: str) -> Path:
    """Where a mailbox belongs on this computer: the same path as in the Warehouse."""
    return BASE_DIR / (warehouse_path(mbox_source) or str(mbox_source))


def find_local(mbox_source: str) -> Optional[Path]:
    """The mailbox's file on this computer, also if an older version put it there. None if it isn't here."""
    for path in (local_file(mbox_source), BASE_DIR / str(mbox_source)):
        if path.is_file():
            return path
    return None


def safe_attachment_name(name: str, taken: Iterable[str] = ()) -> str:
    """A plain file name for an attachment. The name comes from the sender, so nothing in it is trusted."""
    name = unicodedata.normalize("NFC", str(name)).encode("utf-8", "replace").decode("utf-8")
    name = re.split(r"[/\\]", name)[-1]
    name = "".join("_" if c in '<>:"|?*' else c for c in name if unicodedata.category(c)[0] != "C")
    name = " ".join(name.split()).strip(". ") or "attachment"
    if name.lower().endswith((".tmp", ".part")):  # the Warehouse ignores these as unfinished uploads
        name += "_"

    stem, ext = os.path.splitext(name)
    if len(ext.encode()) > 20:
        stem, ext = name, ""
    stem = stem.encode()[: MAX_NAME_BYTES - len(ext.encode())].decode("utf-8", "ignore").rstrip(". ") or "attachment"

    used = {t.lower() for t in taken}
    candidate, n = f"{stem}{ext}", 2
    while candidate.lower() in used:
        candidate, n = f"{stem} ({n}){ext}", n + 1
    return candidate


# ---------------------------------------------------------------------------
# Reading mail
# ---------------------------------------------------------------------------
def mailbox_attachments(data: bytes) -> List[Tuple[str, bytes]]:
    """(file name, content) for every attachment, inline image and attached message in a single-message mbox."""
    return [(name, content) for name, content, _ in mailbox_attachment_parts(data)]


def mailbox_attachment_parts(data: bytes) -> List[Tuple[str, bytes, str]]:
    """(file name, content, content type) for every attachment of a single-message mbox."""
    message = email.message_from_bytes(data)
    parts = list(message.walk())
    found: List[Tuple[str, bytes, str]] = []
    for info in extract_attachments(message):
        part = parts[info["part_index"]]
        name = info["filename"]
        if part.is_multipart():  # an attached message, for example a forwarded one
            content = b"\n".join(sub.as_bytes() for sub in part.get_payload())
            if part.get_content_type() == "message/rfc822" and not name.lower().endswith(".eml"):
                name = f"{name.removesuffix('.rfc822')}.eml"
        else:
            content = part.get_payload(decode=True) or b""
        if content:
            found.append((safe_attachment_name(name, [n for n, _, _ in found]), content, part.get_content_type()))
    return found


def find_mailboxes(account: Optional[str] = None, year: Optional[str] = None) -> List[str]:
    """The mailboxes on this computer, as mbox_source names them, optionally for one address and year."""
    root = BASE_DIR / MAIL_ROOT
    found = []
    for folder, _, files in os.walk(root):
        for file in files:
            rel = (Path(folder) / file).relative_to(BASE_DIR).as_posix()
            match = _LOCAL_PATH.match(rel)
            if not match or (year and not match[2].startswith(f"{year}/")):
                continue
            if account and account.lower() not in (match[1].lower(), account_email(match[1])):
                continue
            name = sanitize_folder_name(match[1]) if "@" in match[1] else match[1]
            found.append(f"{MAIL_ROOT}/{name}/{match[2]}")
    return sorted(set(found))


def _indexed_sources() -> set:
    """Mailbox files the local database refers to. These are always imported."""
    with closing(get_db(read_only=True)) as con:
        return {r[0] for r in con.execute("SELECT DISTINCT mbox_source FROM emails").fetchall()}


# ---------------------------------------------------------------------------
# What has been imported
# ---------------------------------------------------------------------------
class Manifest:
    def __init__(self, path: Optional[Path] = None, target: Optional[str] = None):
        self.target = target or f"{DUCKLAKE_BASE_URL}/{DUCKLAKE_PROJECT}/{MAIL_ROOT}"
        self.db = sqlite3.connect(path or MANIFEST)
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS content (path TEXT PRIMARY KEY, size INT, mtime INT, sha TEXT);
            CREATE TABLE IF NOT EXISTS imported (target TEXT, path TEXT, size INT, mtime INT, PRIMARY KEY (target, path));
            CREATE TABLE IF NOT EXISTS unsent (target TEXT, path TEXT, PRIMARY KEY (target, path));
            """
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.commit()
        self.db.close()

    @staticmethod
    def _stamp(path: str) -> Tuple[int, int]:
        st = os.stat(find_local(path) or local_file(path))
        return st.st_size, st.st_mtime_ns

    def content_sha(self, path: str) -> str:
        """SHA-256 of the message itself, without the 'From ' line that differs between copies."""
        stamp = self._stamp(path)
        row = self.db.execute("SELECT size, mtime, sha FROM content WHERE path = ?", (path,)).fetchone()
        if row and row[:2] == stamp:
            return row[2]
        data = find_local(path).read_bytes()
        if data.startswith(b"From "):
            data = data.partition(b"\n")[2]
        sha = hashlib.sha256(data).hexdigest()
        self.db.execute("INSERT OR REPLACE INTO content VALUES (?, ?, ?, ?)", (path, *stamp, sha))
        return sha

    def is_imported(self, path: str) -> bool:
        row = self.db.execute(
            "SELECT size, mtime FROM imported WHERE target = ? AND path = ?", (self.target, path)
        ).fetchone()
        return row is not None and row == self._stamp(path)

    def mark_imported(self, path: str, stamp: Tuple[int, int]):
        self.db.execute("INSERT OR REPLACE INTO imported VALUES (?, ?, ?, ?)", (self.target, path, *stamp))

    def add_unsent(self, paths: List[str]):
        self.db.executemany("INSERT OR IGNORE INTO unsent VALUES (?, ?)", [(self.target, p) for p in paths])
        self.db.commit()

    def unsent(self) -> List[str]:
        """Mail that still has to be sent, after forgetting what was sent or no longer exists here."""
        rows = self.db.execute("SELECT path FROM unsent WHERE target = ? ORDER BY path", (self.target,)).fetchall()
        waiting = [p for (p,) in rows if find_local(p) and not self.is_imported(p)]
        done = {p for (p,) in rows} - set(waiting)
        self.db.executemany("DELETE FROM unsent WHERE target = ? AND path = ?", [(self.target, p) for p in done])
        self.db.commit()
        return waiting


def split_duplicates(paths: List[str], manifest: Manifest, progress: Progress = None) -> Tuple[List[str], List[str]]:
    """
    Separates exact copies of a message from the files to import.
    A file the local database refers to is never treated as a copy, so every row keeps its mailbox.
    """
    indexed = _indexed_sources()
    ordered = sorted(paths, key=lambda p: (p not in indexed, p))
    seen, keep, copies = set(), [], []
    for i, path in enumerate(ordered, 1):
        key = (path.split("/")[1], manifest.content_sha(path))
        (copies if key in seen and path not in indexed else keep).append(path)
        seen.add(key)
        if progress and (i % 500 == 0 or i == len(ordered)):
            progress(i, len(ordered), "Looking for exact copies")
    manifest.db.commit()
    return sorted(keep), sorted(copies)


# ---------------------------------------------------------------------------
# Importing
# ---------------------------------------------------------------------------
def _tar(members: Dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _send(client, members: Dict[str, bytes], attempts: int = 3) -> Dict[str, Any]:
    body = _tar(members)
    for attempt in range(1, attempts + 1):
        result = client.upload_warehouse_archive(body)
        if "files" in result:
            return result
        if attempt < attempts:
            time.sleep(2 * attempt)
    reason = str(result.get("error") or result)
    if "404" in reason or "405" in reason:
        reason += ". The DuckLakeHouse server may need updating: it must accept POST /projects/<id>/files."
    raise WarehouseImportError(reason)


def _check_destination(client) -> None:
    """Stops unless the server keeps MailBoxData as this project's own top-level folder."""
    details = client.get_project_details(files_limit=0)
    if "project" not in details:
        created = client.create_project(DUCKLAKE_PROJECT, "MailBoxData", "Mail files and tables of the MailData app")
        details = client.get_project_details(files_limit=0) if created.get("status") == "success" else details
    if "project" not in details:
        raise WarehouseImportError(str(details.get("error") or details))
    if MAIL_ROOT not in (details["project"].get("folders") or []):
        raise WarehouseImportError(
            f"The server at {DUCKLAKE_BASE_URL} does not give the folder {MAIL_ROOT} to project '{DUCKLAKE_PROJECT}'. "
            f"Update DuckLakeHouse, set storage.project_folders to {{{DUCKLAKE_PROJECT}: [{MAIL_ROOT}]}} in its "
            "server.yaml, and restart it."
        )


def prepare(path: str, data: bytes, converter, markdown: bool = True) -> Tuple[Dict[str, bytes], Optional[Dict[str, Any]], List[str], str]:
    """
    Everything kept of one mailbox, as {Warehouse path: content}: the mailbox, its attachments, and
    their Markdown and JSON. Also its metadata, the paths of the attachments as sent, and a problem or "".
    """
    remote, problem = warehouse_path(path), ""
    try:
        attachments = mailbox_attachment_parts(data)
    except Exception as exc:  # malformed mail: still keep the message itself
        attachments, problem = [], f"Attachments could not be read: {exc}"
    folder = remote.removesuffix(".mbox")
    originals = [f"{folder}/{name}" for name, _, _ in attachments]
    files = {remote: data, **{f"{folder}/{name}": content for name, content, _ in attachments}}
    meta = None
    if markdown:
        try:
            extra, meta = mailbox_files(remote, data, attachments, remote.split("/")[1], converter)
            files.update(extra)
            meta["mbox_source"] = path
        except Exception as exc:  # the mail itself is still kept
            logger.warning("No Markdown for %s: %s", path, exc)
    return files, meta, originals, problem


def read_prepared(path: str, data: bytes) -> Optional[Tuple[Dict[str, bytes], Dict[str, Any], List[str], str]]:
    """What prepare() gives, from the files prepare_local() left on this computer. None unless complete and intact."""
    remote = warehouse_path(path)
    folder = remote.removesuffix(".mbox")
    stem = PurePosixPath(folder).name
    try:
        meta = json.loads((BASE_DIR / folder / f"{stem}.json").read_bytes())
        if meta["format"] != FORMAT or meta["mbox_sha256"] != hashlib.sha256(data).hexdigest():
            return None
        files = {remote: data}
        names = [meta["body"]["file"], f"{stem}.json"]
        for item in meta["attachments"]:
            names += [n for n in (item["name"], item["markdown"]) if n]
            if item["note"] == NOT_CONVERTED_YET:
                return None
        if any("/" in n or n in (".", "..") for n in names):
            return None
        for name in names:
            files[f"{folder}/{name}"] = (BASE_DIR / folder / name).read_bytes()
        if any(hashlib.sha256(files[f"{folder}/{i['name']}"]).hexdigest() != i["sha256"] for i in meta["attachments"]):
            return None
        meta["body_markdown"] = files[f"{folder}/{meta['body']['file']}"].decode().partition("\n")[2].strip("\n")
        meta["attachment_markdown"] = {
            i["name"]: files[f"{folder}/{i['markdown']}"].decode() for i in meta["attachments"] if i["markdown"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    meta.update(folder=folder, mbox_source=path)
    return files, meta, [f"{folder}/{i['name']}" for i in meta["attachments"]], ""


def prepare_local(paths: Iterable[str], con=None, body: bool = False, force: bool = False, progress: Progress = None) -> Dict[str, Any]:
    """
    Puts the same files beside each mailbox on this computer as the Warehouse has, and lists its attachments in
    email_attachments. With body, emails.body becomes the Markdown. A mailbox an older version stored under
    another folder name is moved to its place. What was prepared before is left as it is, unless force is set.
    """
    from maildata.db import init_db
    from maildata.warehouse_markdown import write_silver

    paths = list(paths)
    totals: Dict[str, Any] = {"mailboxes": 0, "already_done": 0, "moved": 0, "attachments": 0, "converted": 0, "errors": {}}
    if not paths:
        return totals
    if con is None:
        init_db()
    own = get_db() if con is None else None
    converter, metas = _converter(), []

    def flush():
        if metas:
            write_silver(con or own, metas, body=body)
        metas.clear()

    try:
        for n, path in enumerate(paths, 1):
            try:
                file, place = find_local(path), local_file(path)
                data = file.read_bytes()
                if file != place:
                    place.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(file, place)
                    totals["moved"] += 1
                    _remove_empty_folders(file)
                done = None if force else read_prepared(path, data)
                files, meta, _, problem = done or prepare(path, data, converter)
                if problem:
                    totals["errors"][path] = problem
                if not done:
                    write_files(files)
                totals["already_done" if done else "mailboxes"] += 1
                if meta:
                    metas.append(meta)
                    totals["attachments"] += len(meta["attachments"])
                    totals["converted"] += len(meta["attachment_markdown"])
            except Exception as exc:
                totals["errors"][path] = f"{type(exc).__name__}: {exc}"
            if len(metas) >= 200:
                flush()
            if progress and (n % 50 == 0 or n == len(paths)):
                progress(n, len(paths), f"{totals['converted']:,} attachments converted")
        flush()
    finally:
        if converter:
            converter.close()
        if own:
            own.close()
    return totals


def write_files(files: Dict[str, bytes]) -> None:
    """Writes {Warehouse path: content} under this computer's MailBoxData, each file whole or not at all."""
    root = (BASE_DIR / MAIL_ROOT).resolve()
    for name, data in files.items():
        place = BASE_DIR / name
        if root not in place.resolve().parents:
            raise ValueError(f"Not inside {MAIL_ROOT}: {name}")
        if place.is_file() and place.stat().st_size == len(data) and place.read_bytes() == data:
            continue
        place.parent.mkdir(parents=True, exist_ok=True)
        part = place.with_name(f".{hashlib.sha256(name.encode()).hexdigest()[:12]}.part")
        part.write_bytes(data)
        os.replace(part, place)


def _remove_empty_folders(file: Path) -> None:
    for parent in list(file.parents)[:4]:  # day, month, year, account
        try:
            parent.rmdir()
        except OSError:
            break


def import_files(
    paths: List[str],
    delete_local: bool = False,
    force: bool = False,
    progress: Progress = None,
    manifest: Optional[Manifest] = None,
    client=None,
    markdown: bool = True,
) -> Dict[str, Any]:
    """
    Imports these mailbox files (paths relative to the project folder) and their attachments, with the
    message and its attachments as Markdown and its metadata as JSON (see mail_markdown).

    Files already imported are skipped, unless force or delete_local is set: nothing is deleted
    locally without the server confirming the content in this same run.
    """
    client = client or get_ducklake_client(timeout=300)
    if paths:
        _check_destination(client)
    own_manifest = manifest is None
    manifest = manifest or Manifest()
    totals = {"mailboxes": 0, "attachments": 0, "bytes": 0, "skipped": 0, "deleted_local": 0}
    originals: set = set()
    errors: Dict[str, str] = {}
    # path -> (stamp when read, its file names in the batch)
    pending: Dict[str, Tuple[Tuple[int, int], List[str]]] = {}
    members: Dict[str, bytes] = {}
    metas: Dict[str, Dict[str, Any]] = {}
    converter = _converter() if markdown else None

    def flush():
        if not pending:
            return
        result = _send(client, members)
        sent = []
        for path, (stamp, names) in pending.items():
            bad = [
                n for n in names
                if (result["files"].get(n) or {}).get("sha256") != hashlib.sha256(members[n]).hexdigest()
            ]
            if bad:
                reason = (result.get("errors") or {}).get(bad[0]) or result.get("error") or "checksum does not match"
                errors[path] = f"{PurePosixPath(bad[0]).name}: {reason}"
                continue
            manifest.mark_imported(path, stamp)
            if path in metas:
                sent.append(metas[path])
            totals["mailboxes"] += 1
            totals["attachments"] += sum(1 for n in names if n in originals)
            totals["bytes"] += sum(len(members[n]) for n in names)
            if delete_local and manifest._stamp(path) == stamp:
                _delete_local(path)
                totals["deleted_local"] += 1
        manifest.db.commit()
        if sent:
            _fill_silver(sent)
        pending.clear()
        members.clear()
        metas.clear()
        originals.clear()

    try:
        for i, path in enumerate(paths, 1):
            remote = warehouse_path(path)
            if not remote or not find_local(path):
                errors[path] = "Not found in the MailBoxData/<account>/<year>/<month>/<day>/ layout"
                continue
            if not (force or delete_local) and manifest.is_imported(path):
                totals["skipped"] += 1
                continue
            stamp = manifest._stamp(path)
            data = find_local(path).read_bytes()
            files, meta, names, problem = read_prepared(path, data) or prepare(path, data, converter, markdown)
            originals.update(names)
            if meta:
                metas[path] = meta
            if problem:
                errors[path] = problem
            if len(members) + len(files) > BATCH_FILES or sum(map(len, members.values())) + len(data) > BATCH_BYTES:
                flush()
            members.update(files)
            pending[path] = (stamp, list(files))
            if progress and (i % 100 == 0 or i == len(paths)):
                progress(i, len(paths), f"{totals['mailboxes']:,} mailboxes, {totals['attachments']:,} attachments imported")
        flush()
    finally:
        if converter:
            converter.close()
        if own_manifest:
            manifest.__exit__()
    return {"status": "success" if not errors else "partial", **totals, "errors": errors}


def _converter():
    """A Converter for attachments, or None when MarkItDown isn't installed: messages still get Markdown."""
    from maildata.mail_markdown import Converter

    try:
        import markitdown  # noqa: F401
    except ImportError:
        logger.warning("MarkItDown is not installed, so attachments are not converted: pip install 'maildata[markdown]'")
        return None
    return Converter()


def _fill_silver(metas: List[Dict[str, Any]]) -> None:
    """
    Lists the attachments, and their Markdown, in email_attachments. Never stops an import: the files are
    in the Warehouse, and `maildata markdown --force` can fill the table later.
    """
    from maildata.db import init_db
    from maildata.warehouse_markdown import write_silver

    try:
        init_db()
        with closing(get_db()) as con:
            write_silver(con, metas, body=False)  # the body was stored as Markdown with the mail
    except Exception as exc:
        logger.warning("email_attachments not filled: %s", exc)


def share_new_mail(paths: List[str]) -> str:
    """
    With a shared database, sends mail that was just stored here to the Warehouse, so other users can open it.

    Never raises: the mail is safe locally. What could not be sent is remembered and tried again
    the next time mail is fetched. Returns a sentence for the result shown to the user, or "".
    """
    if DATABASE != "ducklake" or not paths:
        return ""
    try:
        with Manifest() as manifest:
            manifest.add_unsent(paths)
            problem = ""
            try:
                errors = import_files(manifest.unsent(), manifest=manifest)["errors"]
                problem = next(iter(errors.values()), "")
            except Exception as exc:
                problem = str(exc)
            waiting = manifest.unsent()
    except Exception as exc:
        problem, waiting = str(exc), paths
    if waiting:
        logger.warning("%d message(s) not sent to the Warehouse yet: %s", len(waiting), problem)
        return f" {len(waiting)} message(s) are not in the Warehouse yet and will be sent next time: {problem}"
    return " Sent to the Warehouse."


def _delete_local(path: str):
    """Removes an imported mailbox and any date folders left empty, but never MailBoxData itself."""
    file = find_local(path)
    folder = file.with_suffix("")
    if folder.is_dir():
        shutil.rmtree(folder)  # its attachments and Markdown, made from the file and sent with it
    file.unlink()
    for parent in list(file.parents)[:3]:  # day, month, year
        try:
            parent.rmdir()
        except OSError:
            break


def import_mailboxes(
    account: Optional[str] = None,
    year: Optional[str] = None,
    limit: Optional[int] = None,
    all_copies: bool = False,
    dry_run: bool = False,
    force: bool = False,
    delete_local: bool = False,
    progress: Progress = None,
) -> Dict[str, Any]:
    """Finds local mailboxes and imports them; with dry_run, only reports what would be imported."""
    paths = find_mailboxes(account, year)
    with Manifest() as manifest:
        copies: List[str] = []
        if not all_copies:
            # Compared across all mail, so the same copies are left out however the import is divided up
            wanted = set(paths)
            keep, copies = split_duplicates(find_mailboxes(), manifest, progress)
            paths, copies = [p for p in keep if p in wanted], [p for p in copies if p in wanted]
        if not (force or delete_local):
            waiting = [p for p in paths if not manifest.is_imported(p)]
        else:
            waiting = paths
        already = len(paths) - len(waiting)
        waiting = waiting[:limit] if limit else waiting

        if dry_run:
            result: Dict[str, Any] = {"status": "success", "mailboxes": len(waiting), "attachments": 0, "bytes": 0, "errors": {}}
            for i, path in enumerate(waiting, 1):
                data = find_local(path).read_bytes()
                try:
                    attachments = mailbox_attachments(data)
                except Exception as exc:
                    attachments = []
                    result["errors"][path] = f"Attachments could not be read: {exc}"
                result["attachments"] += len(attachments)
                result["bytes"] += len(data) + sum(len(content) for _, content in attachments)
                if progress and (i % 500 == 0 or i == len(waiting)):
                    progress(i, len(waiting), "Reading attachments")
        else:
            result = import_files(waiting, delete_local, force, progress, manifest)
    result.update(dry_run=dry_run, already_imported=already, duplicate_copies=len(copies))
    result["message"] = (
        f"{'Would import' if dry_run else 'Imported'} {result['mailboxes']:,} mailbox file(s) and "
        f"{result['attachments']:,} attachment(s), {result['bytes'] / 1e9:.2f} GB. "
        f"Already imported: {already:,}. Exact copies left out: {len(copies):,}. Problems: {len(result['errors']):,}."
    )
    return result


def read_mailbox(mbox_source: str) -> Optional[bytes]:
    """The mailbox's content, from this computer or else from the Warehouse."""
    file = find_local(mbox_source)
    return file.read_bytes() if file else read_warehouse_mailbox(mbox_source)


def read_warehouse_mailbox(mbox_source: str, timeout: int = 10) -> Optional[bytes]:
    """The mailbox's content from the Warehouse, for mail whose local file was moved there."""
    remote = warehouse_path(mbox_source)
    if not remote:
        return None
    result = get_ducklake_client(timeout=timeout).read_warehouse_file(remote)
    content = result.get("raw_content")
    return content if isinstance(content, bytes) else None
