"""
Mail as Markdown and JSON, for the Warehouse and the silver tables.

Beside MailBoxData/<email>/<YYYY>/<MM>/<DD>/msg_X.mbox, the folder msg_X/ holds:

    msg_X.md          the message as Markdown, without quoted replies
    msg_X.json        what is known about it: sender, recipients, dates, ids, attachments
    plan.pdf          each attachment, as sent
    plan.md           the attachment as Markdown, where it can be converted

Attachments are converted in a separate process (maildata.convert_worker), with limits on time and
memory, because they come from strangers and the libraries that read them are large.
"""

import email
import email.policy
import email.utils
import hashlib
import json
import logging
import os
import re
import selectors
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

from bs4 import BeautifulSoup, Comment

from maildata.parser import decode_mime_header

logger = logging.getLogger("maildata.mail_markdown")

FORMAT = "maildata.message/1"
NOT_CONVERTED_YET = "not converted yet"
MAX_MESSAGE_MARKDOWN = 2 * 1024 * 1024
MAX_ATTACHMENT_BYTES = 50 * 1024 * 1024
MAX_ATTACHMENT_MARKDOWN = 5 * 1024 * 1024
CONVERT_SECONDS = 120

PICTURES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".heic", ".heif", ".svg", ".ico", ".emf", ".wmf"}
AUDIO_VIDEO = {".mp3", ".m4a", ".wav", ".ogg", ".oga", ".opus", ".flac", ".aac", ".amr", ".mp4", ".m4v", ".mov",
               ".avi", ".mkv", ".webm", ".3gp", ".wmv", ".mpg", ".mpeg"}
NOT_CONVERTED = {".md": "is Markdown already", ".markdown": "is Markdown already",
                 ".exe": "a program", ".dll": "a program", ".msi": "a program", ".apk": "a program",
                 ".p7s": "a signature", ".asc": "a signature",
                 ".sig": "a signature", ".gpg": "encrypted", ".pgp": "encrypted"}

_FORWARD_SUBJECT = re.compile(r"^\s*(?:\[[^\]]*\]\s*)?(?:fwd?|fw|wg|tr|rv|i)\s*:", re.IGNORECASE)
_REPLY_HEADERS = [
    re.compile(r"(?m)^[ \t>*_]*On\s.{0,300}?\bwrote:[ \t*_]*$", re.IGNORECASE | re.DOTALL),
    re.compile(r"(?m)^[ \t>*_]*-{2,}\s*Original Message\s*-{2,}", re.IGNORECASE),
    re.compile(r"(?m)^[ \t>*_]*From:[ \t*_].+\n(?:.*\n){0,3}?[ \t>*_]*(?:Sent|Date):[ \t*_].+\n(?:.*\n){0,3}?[ \t>*_]*(?:To|Subject):", re.IGNORECASE),
    re.compile(r"(?m)^_{20,}\s*\n+[ \t>*_]*From:", re.IGNORECASE),
]
# Where mail programs put the earlier mail in an HTML reply
_QUOTE_SELECTORS = [
    "div.gmail_quote", "blockquote.gmail_quote", "blockquote[type=cite]", "div.yahoo_quoted",
    "div.moz-cite-prefix", "div#divRplyFwdMsg", "div#appendonsend", "div.OutlookMessageHeader",
    "div#mail-editor-reference-message-container", "div.protonmail_quote", "div.zmail_extra",
]
_SAFE_LINK = re.compile(r"^(?:https?:|mailto:)", re.IGNORECASE)
_INVISIBLE = re.compile("[​‌‍⁠﻿­͏឴឵᠎]")


# ---------------------------------------------------------------------------
# The message
# ---------------------------------------------------------------------------
def body_parts(msg: Message) -> Tuple[List[str], List[str]]:
    """The text and HTML of the message itself: not its attachments, nor messages attached to it."""
    plain: List[str] = []
    html: List[str] = []

    def visit(part: Message) -> None:
        if part.is_multipart():
            if part.get_content_type() == "message/rfc822":
                return
            for sub in part.get_payload():
                visit(sub)
            return
        if part.get_filename() or "attachment" in str(part.get("Content-Disposition", "")).lower():
            return
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            return
        payload = part.get_payload(decode=True) or b""
        charset = part.get_content_charset() or "utf-8"
        try:
            text = payload.decode(charset, errors="replace")
        except LookupError:
            text = payload.decode("utf-8", errors="replace")
        (html if ctype == "text/html" else plain).append(text)

    visit(msg)
    return plain, html


def _is_data_table(table) -> bool:
    """True for a table of data, False for one that only lays out a newsletter."""
    if table.find("table"):
        return False
    rows = table.find_all("tr")
    if table.find("th"):
        return True
    if len(rows) < 2:
        return False
    widths = {len(r.find_all(["td", "th"], recursive=False)) for r in rows}
    if len(widths) != 1 or widths.pop() < 2:
        return False
    cells = [c.get_text(" ", strip=True) for r in rows for c in r.find_all(["td", "th"], recursive=False)]
    return all(len(c) <= 200 for c in cells) and sum(1 for c in cells if c) >= len(cells) / 2


def html_to_markdown(html: str, strip_quotes: bool = True) -> str:
    """Markdown of an HTML mail. Nothing from the internet is kept that a viewer would load by itself."""
    from markdownify import MarkdownConverter

    soup = BeautifulSoup(html, "html.parser")
    for node in soup.find_all(string=lambda s: isinstance(s, Comment)):
        node.extract()
    for tag in soup(["script", "style", "head", "title", "meta", "link", "noscript", "template", "iframe",
                     "object", "embed", "form", "input", "button", "select", "textarea", "svg", "video", "audio"]):
        tag.decompose()
    if strip_quotes:
        for selector in _QUOTE_SELECTORS:
            for tag in soup.select(selector):
                if tag.decomposed:
                    continue
                if tag.get("id") in ("divRplyFwdMsg", "appendonsend"):  # the earlier mail follows it
                    for later in list(tag.find_next_siblings()):
                        later.decompose()
                tag.decompose()
    for img in soup.find_all("img"):
        alt = " ".join((img.get("alt") or "").split())
        img.replace_with(alt if alt and len(alt) < 200 else "")
    for a in soup.find_all("a"):
        href = (a.get("href") or "").strip()
        if not _SAFE_LINK.match(href):
            a.unwrap()
        else:
            a.attrs = {"href": href}
    for table in reversed(soup.find_all("table")):  # the innermost first
        if not _is_data_table(table):
            for cell in table.find_all(["td", "th"]):
                cell.name = "div"
            for tag in table.find_all(["tr", "tbody", "thead", "tfoot", "caption", "colgroup", "col"]):
                tag.unwrap()
            table.name = "div"
    markdown = MarkdownConverter(heading_style="ATX", bullets="-", escape_misc=False, escape_asterisks=False, escape_underscores=False).convert_soup(soup)
    return tidy(markdown)


def tidy(text: str) -> str:
    """Without invisible filler, trailing spaces and runs of empty lines."""
    text = _INVISIBLE.sub("", text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " "))
    lines = [line.rstrip() for line in text.split("\n")]
    out: List[str] = []
    for line in lines:
        if not line.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        out.append(line)
    return "\n".join(out).strip()


def strip_quoted_replies(text: str) -> str:
    """Leaves out the earlier mail that a reply quotes. Kept whole if nothing would be left."""
    cut = len(text)
    for pattern in _REPLY_HEADERS:
        match = pattern.search(text)
        if match:
            cut = min(cut, match.start())
    kept = text[:cut]
    lines = kept.split("\n")
    while lines and (not lines[-1].strip() or lines[-1].lstrip().startswith(">")):
        lines.pop()
    kept = tidy("\n".join(lines))
    return kept if kept else tidy(text)


def is_forward(subject: str) -> bool:
    return bool(_FORWARD_SUBJECT.match(subject or ""))


def message_markdown(msg: Message) -> Tuple[str, str]:
    """
    (The message's text as Markdown, "html", "text" or "none"): from its HTML if it has any, as that keeps
    links, lists and tables. Quoted replies are left out, but a forwarded message is kept whole.
    """
    subject = decode_mime_header(msg.get("Subject", ""))
    strip = not is_forward(subject)
    plain, html = body_parts(msg)
    source, body = "none", ""
    if html:
        try:
            body, source = html_to_markdown("\n".join(html), strip_quotes=strip), "html"
        except Exception as exc:  # a broken page: fall back on its text
            logger.debug("HTML could not be converted: %s", exc)
            body, source = tidy(BeautifulSoup("\n".join(html), "html.parser").get_text("\n")), "html"
    if not body and plain:
        body, source = tidy("\n".join(plain)), "text"
    if strip and body:
        body = strip_quoted_replies(body)
    if len(body.encode()) > MAX_MESSAGE_MARKDOWN:
        body = body.encode()[:MAX_MESSAGE_MARKDOWN].decode("utf-8", "ignore") + "\n\n*(The rest is left out: the message is too long.)*"
    return body, source


def message_document(msg: Message, body: str) -> str:
    """The .md file: the subject as its heading, then the text."""
    heading = " ".join(decode_mime_header(msg.get("Subject", "")).split()) or "(no subject)"
    return f"# {heading}\n\n{body}\n" if body else f"# {heading}\n"


def _addresses(msg: Message, header: str) -> List[Dict[str, str]]:
    values = [decode_mime_header(v) for v in msg.get_all(header, [])]
    return [{"name": name, "address": address.lower()} for name, address in email.utils.getaddresses(values) if address or name]


def _ids(value: Optional[str]) -> List[str]:
    return re.findall(r"<[^<>\s]+>", value or "")


def _date(raw: str) -> Optional[str]:
    try:
        parsed = email.utils.parsedate_to_datetime(re.sub(r"\s*\([^)]*\)\s*$", "", raw.strip()))
    except (TypeError, ValueError, IndexError):
        return None
    return parsed.isoformat() if parsed else None


def message_metadata(msg: Message, account: str, mbox_name: str, data: bytes, source: str, markdown_name: str) -> Dict[str, Any]:
    raw_date = str(msg.get("Date", "") or "")
    subject = decode_mime_header(msg.get("Subject", ""))
    return {
        "format": FORMAT,
        "account": account,
        "mbox": mbox_name,
        "mbox_sha256": hashlib.sha256(data).hexdigest(),
        "mbox_size": len(data),
        "message_id": next(iter(_ids(msg.get("Message-ID"))), None),
        "in_reply_to": next(iter(_ids(msg.get("In-Reply-To"))), None),
        "references": _ids(msg.get("References")),
        "date": _date(raw_date),
        "date_header": raw_date or None,
        "subject": subject,
        "from": _addresses(msg, "From"),
        "sender": _addresses(msg, "Sender"),
        "reply_to": _addresses(msg, "Reply-To"),
        "to": _addresses(msg, "To"),
        "cc": _addresses(msg, "Cc"),
        "bcc": _addresses(msg, "Bcc"),
        "list_id": decode_mime_header(msg.get("List-Id", "")) or None,
        "body": {"file": markdown_name, "from": source, "quoted_replies_removed": source != "none" and not is_forward(subject)},
        "attachments": [],
    }


# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------
def markdown_name(name: str, taken: List[str]) -> str:
    """'plan.pdf' -> 'plan.md', or 'plan (2).md' when that name is taken in the folder."""
    from maildata.warehouse_import import safe_attachment_name

    stem = os.path.splitext(name)[0] if not name.startswith(".") else name
    return safe_attachment_name(f"{stem}.md", taken)


def skip_reason(name: str, content_type: str, size: int) -> Optional[str]:
    """Why an attachment is not converted, or None to try."""
    ext = os.path.splitext(name)[1].lower()
    if ext in PICTURES or content_type.startswith("image/"):
        return "a picture: not converted"
    if ext in AUDIO_VIDEO or content_type.startswith(("audio/", "video/")):
        return "audio or video: not converted"
    if ext in NOT_CONVERTED:
        return f"{NOT_CONVERTED[ext]}: not converted"
    if size > MAX_ATTACHMENT_BYTES:
        return f"larger than {MAX_ATTACHMENT_BYTES // 2**20} MB: not converted"
    if size == 0:
        return "empty"
    return None


class Converter:
    """
    Converts attachments in a worker process that stays open between files. A file that takes too long,
    or uses too much memory, ends the worker; the next file starts a new one.
    """

    # -P: the folder with the attachment in it is never where Python looks for code
    command = [sys.executable, "-P", "-m", "maildata.convert_worker"]

    def __init__(self, seconds: int = CONVERT_SECONDS):
        self.seconds = seconds
        self.proc: Optional[subprocess.Popen] = None
        self.tmp = tempfile.TemporaryDirectory(prefix="maildata-convert-")

    def _start(self) -> subprocess.Popen:
        if self.proc is None or self.proc.poll() is not None:
            package_home = str(Path(__file__).resolve().parent.parent)
            path = os.pathsep.join(p for p in (package_home, os.environ.get("PYTHONPATH")) if p)
            self.proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd=self.tmp.name, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": path},
            )
        return self.proc

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        self.proc = None

    def close(self) -> None:
        self.stop()
        self.tmp.cleanup()

    def __enter__(self) -> "Converter":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def convert(self, name: str, content: bytes, content_type: str = "") -> Dict[str, Any]:
        """{"markdown": str or None, "converter": str or None, "note": str or None}"""
        reason = skip_reason(name, content_type, len(content))
        if reason:
            return {"markdown": None, "converter": None, "note": reason}
        ext = os.path.splitext(name)[1].lower()
        if ext == ".eml" or content_type == "message/rfc822":
            try:
                msg = email.message_from_bytes(content, policy=email.policy.compat32)
                markdown, _ = message_markdown(msg)
                return {"markdown": message_document(msg, markdown), "converter": "maildata", "note": None}
            except Exception as exc:
                return {"markdown": None, "converter": None, "note": f"could not be read: {type(exc).__name__}"}

        suffix = ext if re.fullmatch(r"\.[a-z0-9]{1,8}", ext) else ""
        file = os.path.join(self.tmp.name, f"in{suffix}")
        with open(file, "wb") as out:
            out.write(content)
        try:
            answer = self._ask({"path": file, "name": name, "content_type": content_type})
        finally:
            os.unlink(file)
        markdown = answer.get("markdown")
        if markdown is not None:
            markdown = tidy(markdown)
            if not markdown:
                return {"markdown": None, "converter": answer.get("converter"), "note": "no text found"}
            if len(markdown.encode()) > MAX_ATTACHMENT_MARKDOWN:
                markdown = markdown.encode()[:MAX_ATTACHMENT_MARKDOWN].decode("utf-8", "ignore") + "\n\n*(The rest is left out: too long.)*"
            markdown += "\n"
        return {"markdown": markdown, "converter": answer.get("converter"), "note": answer.get("note")}

    def _ask(self, request: Dict[str, Any]) -> Dict[str, Any]:
        for attempt in range(2):
            proc = self._start()
            try:
                proc.stdin.write((json.dumps(request) + "\n").encode())
                proc.stdin.flush()
            except (BrokenPipeError, OSError):
                self.stop()
                continue
            line = self._read_line(proc)
            if line is None:
                self.stop()
                return {"markdown": None, "note": f"took longer than {self.seconds} s or used too much memory"}
            try:
                return json.loads(line)
            except ValueError:
                self.stop()
        return {"markdown": None, "note": "the converter stopped"}

    def _read_line(self, proc: subprocess.Popen) -> Optional[bytes]:
        deadline = time.monotonic() + self.seconds
        buffer = b""
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ)
            while b"\n" not in buffer:
                left = deadline - time.monotonic()
                if left <= 0 or not sel.select(left):
                    return None
                chunk = os.read(proc.stdout.fileno(), 1 << 20)
                if not chunk:
                    return None
                buffer += chunk
        return buffer.split(b"\n", 1)[0]


# ---------------------------------------------------------------------------
# Everything for one mailbox
# ---------------------------------------------------------------------------
def mailbox_files(
    remote_mbox: str, data: bytes, attachments: List[Tuple[str, bytes, str]], account: str, converter: Optional[Converter]
) -> Tuple[Dict[str, bytes], Dict[str, Any]]:
    """
    The new files for one single-message mailbox, by Warehouse path, and its metadata.

    attachments are (name in the folder, content, content type), as mailbox_attachments() gives them.
    Without a converter, attachments are listed in the metadata but not converted.
    """
    from maildata.warehouse_import import safe_attachment_name

    folder = remote_mbox.removesuffix(".mbox")
    stem = PurePosixPath(folder).name
    msg = email.message_from_bytes(data, policy=email.policy.compat32)
    taken = [name for name, _, _ in attachments]
    md_name = markdown_name(f"{stem}.mbox", taken)
    taken.append(md_name)
    json_name = safe_attachment_name(f"{stem}.json", taken)
    taken.append(json_name)

    body, source = message_markdown(msg)
    meta = message_metadata(msg, account, PurePosixPath(remote_mbox).name, data, source, md_name)
    files: Dict[str, bytes] = {f"{folder}/{md_name}": message_document(msg, body).encode()}
    for name, content, content_type in attachments:
        item: Dict[str, Any] = {
            "name": name, "content_type": content_type, "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(), "markdown": None, "converter": None, "note": None,
        }
        if converter is None:
            item["note"] = NOT_CONVERTED_YET
        else:
            result = converter.convert(name, content, content_type)
            item.update(converter=result["converter"], note=result["note"])
            if result["markdown"]:
                item["markdown"] = markdown_name(name, taken)
                taken.append(item["markdown"])
                files[f"{folder}/{item['markdown']}"] = result["markdown"].encode()
        meta["attachments"].append(item)
    meta["converted_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    files[f"{folder}/{json_name}"] = (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode()
    meta["body_markdown"] = body  # for the silver tables; not in the file, which is beside it
    meta["attachment_markdown"] = {
        item["name"]: files[f"{folder}/{item['markdown']}"].decode() for item in meta["attachments"] if item["markdown"]
    }
    meta["folder"] = folder
    return files, meta
