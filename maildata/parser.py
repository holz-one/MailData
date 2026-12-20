import email
import email.header
import email.utils
import hashlib
import mailbox
import re
import warnings
from datetime import datetime
from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning

warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)

# Bitcoin Base58 characters
B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"

# Regex candidates before cryptographic verification
BTC_CANDIDATE_REGEX = r"\b(1[a-km-zA-HJ-NP-Z1-9]{25,34}|3[a-km-zA-HJ-NP-Z1-9]{25,34}|bc1[a-z0-9]{38,59})\b"
ETH_CANDIDATE_REGEX = r"\b(0x[a-fA-F0-9]{40})\b"


def b58decode(s: str) -> bytes | None:
    """Decodes a Base58 string into bytes."""
    n = 0
    for c in s:
        p = B58_ALPHABET.find(c)
        if p == -1:
            return None
        n = n * 58 + p
    res = bytearray()
    while n > 0:
        res.append(n & 0xFF)
        n >>= 8
    res = bytes(reversed(res))
    pad = 0
    for c in s:
        if c == "1":
            pad += 1
        else:
            break
    return b"\x00" * pad + res


def verify_btc_base58check(addr: str) -> bool:
    """Verifies Bitcoin P2PKH (starts with 1) and P2SH (starts with 3) Base58Check checksum."""
    if not (addr.startswith("1") or addr.startswith("3")):
        return False
    raw = b58decode(addr)
    if not raw or len(raw) != 25:
        return False
    payload, checksum = raw[:-4], raw[-4:]
    h = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    return checksum == h


def bech32_polymod(values: list[int]) -> int:
    generator = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    chk = 1
    for value in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ value
        for i in range(5):
            chk ^= generator[i] if ((top >> i) & 1) else 0
    return chk


def bech32_hrp_expand(hrp: str) -> list[int]:
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def verify_bech32(addr: str) -> bool:
    """Verifies Bitcoin SegWit Bech32 and Bech32m checksums (bc1...)."""
    if addr.lower() != addr and addr.upper() != addr:
        return False
    addr = addr.lower()
    pos = addr.rfind("1")
    if pos < 1 or pos + 7 > len(addr) or len(addr) > 90:
        return False
    hrp = addr[:pos]
    if hrp not in ("bc", "tb"):
        return False
    data = [BECH32_CHARSET.find(x) for x in addr[pos + 1 :]]
    if any(x == -1 for x in data):
        return False
    polymod = bech32_polymod(bech32_hrp_expand(hrp) + data)
    return polymod in (1, 0x2BC830A3)


def extract_crypto_wallets(text: str) -> list[str]:
    """
    Extracts and cryptographically validates cryptocurrency addresses from text.
    Eliminates Quoted-Printable artifacts and random strings.
    """
    if not text:
        return []

    valid_wallets = set()

    # 1. Bitcoin addresses
    btc_candidates = re.findall(BTC_CANDIDATE_REGEX, text)
    for cand in btc_candidates:
        cand = cand[0] if isinstance(cand, tuple) else cand
        cand = cand.strip()
        if cand.startswith("bc1"):
            if verify_bech32(cand):
                valid_wallets.add(cand)
        elif cand.startswith("1") or cand.startswith("3"):
            if verify_btc_base58check(cand):
                valid_wallets.add(cand)

    # 2. Ethereum / EVM addresses
    eth_candidates = re.findall(ETH_CANDIDATE_REGEX, text)
    for cand in eth_candidates:
        cand = cand[0] if isinstance(cand, tuple) else cand
        cand = cand.strip()
        # Verify valid 40-char hex
        if len(cand) == 42 and cand.startswith("0x"):
            valid_wallets.add(cand)

    return sorted(list(valid_wallets))


def decode_mime_header(header_val: str | None) -> str:
    """Decodes RFC 2047 MIME encoded headers like '=?UTF-8?B?...?=' to Unicode text."""
    if not header_val:
        return ""
    try:
        decoded_slices = email.header.decode_header(header_val)
        parts = []
        for content, charset in decoded_slices:
            if isinstance(content, bytes):
                encoding = charset or "utf-8"
                try:
                    parts.append(content.decode(encoding, errors="replace"))
                except (LookupError, UnicodeDecodeError):
                    parts.append(content.decode("utf-8", errors="replace"))
            else:
                parts.append(str(content))
        return " ".join("".join(parts).split())
    except Exception:
        return str(header_val)


def clean_html(html: str) -> str:
    """Removes HTML markup and cleans up extra whitespace."""
    if not html:
        return ""
    try:
        soup = BeautifulSoup(html, "html.parser")
        return "\n".join(line.strip() for line in soup.get_text().splitlines() if line.strip())
    except Exception:
        return html


def strip_replies(text: str) -> str:
    """Removes quoted reply lines starting with '>'."""
    lines = [line for line in text.splitlines() if not line.strip().startswith(">")]
    return "\n".join(lines).strip()


def parse_date_iso(raw_date: str | None) -> str:
    """Parses standard email date headers into standardized ISO-8601 string 'YYYY-MM-DD HH:MM:SS'."""
    if not raw_date:
        return ""
    try:
        # Strip timezone labels like '(EDT)' that break parsedate
        clean_date = re.sub(r"\s*\([A-Za-z0-9_-]+\)$", "", raw_date.strip())
        dt = email.utils.parsedate_to_datetime(clean_date)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        # Fallback to simple regex or original string
        return str(raw_date).strip()


def extract_email_addresses(text: str | None) -> list[str]:
    """Extracts email addresses from email headers like 'From', 'To', 'Cc'."""
    if not text:
        return ["unknown@email_address.uea"]
    decoded = decode_mime_header(text)
    addresses = email.utils.getaddresses([decoded])
    found = [addr[1].lower() for addr in addresses if addr[1] and "@" in addr[1]]
    if not found:
        # Fallback regex
        found = re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", decoded)
    return found or ["unknown@email_address.uea"]


def clean_body_from_message(msg: email.message.Message | mailbox.Message) -> str:
    """Extracts plain text content from multipart or single part email messages."""
    plain_parts = []
    html_parts = []

    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            cdisp = str(part.get("Content-Disposition", ""))
            if "attachment" in cdisp:
                continue

            payload = part.get_payload(decode=True)
            if not payload:
                continue

            charset = part.get_content_charset() or "utf-8"
            try:
                decoded_text = payload.decode(charset, errors="replace")
            except (LookupError, UnicodeDecodeError):
                decoded_text = payload.decode("utf-8", errors="replace")

            if ctype == "text/plain":
                plain_parts.append(decoded_text)
            elif ctype == "text/html":
                html_parts.append(decoded_text)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded_text = payload.decode(charset, errors="replace")
            except (LookupError, UnicodeDecodeError):
                decoded_text = payload.decode("utf-8", errors="replace")

            if msg.get_content_type() == "text/html":
                html_parts.append(decoded_text)
            else:
                plain_parts.append(decoded_text)

    # Use plain text if available, otherwise convert HTML
    if plain_parts:
        raw_text = "\n".join(plain_parts)
    elif html_parts:
        raw_text = clean_html("\n".join(html_parts))
    else:
        raw_text = ""

    return strip_replies(raw_text)


def parse_email_message(msg: email.message.Message | mailbox.Message, source_name: str, email_id: str) -> dict:
    """
    Parses a single email message into structured record dictionary ready for DuckDB.
    """
    raw_subject = msg.get("Subject", "")
    subject = decode_mime_header(raw_subject)
    
    senders = extract_email_addresses(msg.get("From"))
    recipients = extract_email_addresses(msg.get("To"))
    sender = senders[0] if senders else "unknown@email_address.uea"
    recipient = recipients[0] if recipients else "unknown@email_address.uea"

    raw_date = msg.get("Date", "")
    date_normalized = parse_date_iso(raw_date)

    try:
        from maildata.mail_markdown import message_markdown

        body = message_markdown(msg)[0]  # Markdown, without quoted replies, as in the Warehouse's .md file
    except ImportError:  # markdownify is missing
        body = clean_body_from_message(msg)

    # Extract validated cryptocurrency wallets
    wallets = extract_crypto_wallets(f"{subject}\n{body}")

    return {
        "id": email_id,
        "mbox_source": source_name,
        "date": date_normalized or raw_date,
        "sender": sender,
        "recipient": recipient,
        "subject": subject,
        "body": body,
        "btc_wallets": wallets,
        "category": None,
        "ai_processed": False,
    }


def format_size(bytes_val: int) -> str:
    """Formats file size into human-readable string."""
    if bytes_val < 1024:
        return f"{bytes_val} B"
    elif bytes_val < 1024 * 1024:
        return f"{bytes_val / 1024:.1f} KB"
    else:
        return f"{bytes_val / (1024 * 1024):.1f} MB"


_MBOX_CACHE: dict[str, mailbox.mbox] = {}


def get_cached_mbox(target_file_path) -> mailbox.mbox:
    """Returns a cached mailbox.mbox handle so table of contents is scanned only once."""
    key = str(target_file_path)
    if key not in _MBOX_CACHE:
        _MBOX_CACHE[key] = mailbox.mbox(key)
    return _MBOX_CACHE[key]


def clear_mbox_cache() -> None:
    """Clears the mailbox handle cache."""
    global _MBOX_CACHE
    _MBOX_CACHE.clear()


def locate_mbox_message(email_id: str, mbox_source: str, mbox_obj: mailbox.mbox | None = None) -> email.message.Message | None:
    """
    Locates the raw email message from its source .mbox file on disk.
    Supports single-email mbox files in MailBoxData/ (instant O(1) access)
    as well as monolithic legacy .mbox files.
    """
    from pathlib import Path
    from maildata.config import BASE_DIR
    from maildata.warehouse_import import find_local, read_warehouse_mailbox, warehouse_path

    if warehouse_path(mbox_source):  # one message in a file, here or in the Warehouse
        file = find_local(mbox_source)
        data = file.read_bytes() if file else read_warehouse_mailbox(mbox_source)
        return mailbox.mboxMessage(email.message_from_bytes(data)) if data else None

    # 1. First check if mbox_source points directly to a single-email mbox file (e.g. MailBoxData/...)
    direct_candidates = [
        BASE_DIR / mbox_source,
        BASE_DIR / "MailBoxData" / mbox_source,
        BASE_DIR / "mail" / mbox_source,
    ]
    for c in direct_candidates:
        if c.is_file() and ("MailBoxData" in str(c) or c.suffix == ".mbox"):
            try:
                single_mbox = mailbox.mbox(str(c))
                if len(single_mbox) == 1:
                    return single_mbox[0]
            except Exception:
                pass

    # 2. Legacy monolithic mbox access using index suffix (e.g. source_0, source_1)
    parts = email_id.rsplit("_", 1)
    idx = int(parts[1]) if (len(parts) == 2 and parts[1].isdigit()) else 0

    if mbox_obj is not None:
        try:
            return mbox_obj[idx]
        except (KeyError, IndexError):
            return None

    candidates = [
        BASE_DIR / "mail" / mbox_source,
        BASE_DIR / mbox_source,
        BASE_DIR / "mail" / f"{mbox_source}.mbox",
        BASE_DIR / "mail" / mbox_source / "mbox",
    ]
    target_file = None
    for c in candidates:
        if c.is_file():
            target_file = c
            break
        elif c.is_dir() and (c / "mbox").is_file():
            target_file = c / "mbox"
            break

    if not target_file:
        return None

    try:
        mbox = get_cached_mbox(target_file)
        return mbox[idx]
    except Exception:
        return None


def extract_attachments(msg: email.message.Message) -> list[dict]:
    """
    Extracts all attachments and media files embedded in the email message.
    """
    attachments = []
    if not msg:
        return attachments

    for idx, part in enumerate(msg.walk()):
        cdisp = str(part.get("Content-Disposition", "")).lower()
        ctype = part.get_content_type().lower()
        if ctype.startswith("multipart/"):
            continue  # a container: its parts are visited on their own
        raw_fname = part.get_filename()
        fname = decode_mime_header(raw_fname) if raw_fname else ""

        # Ignore standard text body parts unless explicitly an attachment
        if not fname and ctype in ["text/plain", "text/html", "multipart/alternative", "multipart/mixed", "multipart/related"]:
            continue

        if not fname:
            # Generate placeholder name for non-text attachments without filename
            if "attachment" in cdisp or not ctype.startswith("text/"):
                ext = ctype.split("/")[-1].split("+")[0]
                fname = f"attachment_{idx}.{ext}"
            else:
                continue

        payload = part.get_payload(decode=True)
        size = len(payload) if payload else 0
        is_viewable = ctype.startswith("image/") or ctype == "application/pdf" or ctype.startswith("text/")

        attachments.append({
            "part_index": idx,
            "filename": fname,
            "content_type": ctype,
            "size_bytes": size,
            "size_display": format_size(size),
            "is_viewable": is_viewable
        })

    return attachments


def get_attachment_by_index(msg: email.message.Message, part_index: int) -> tuple[bytes | None, str, str]:
    """
    Returns (payload_bytes, filename, content_type) for the requested MIME part.
    """
    if not msg:
        return None, "", ""

    for idx, part in enumerate(msg.walk()):
        if idx == part_index:
            raw_fname = part.get_filename() or f"attachment_{idx}"
            fname = decode_mime_header(raw_fname)
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            return payload, fname, ctype

    return None, "", ""


def extract_html_body(msg: email.message.Message | None) -> str | None:
    """Extracts raw HTML body content if present in the email."""
    if not msg:
        return None
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                cdisp = str(part.get("Content-Disposition", "")).lower()
                if "attachment" in cdisp:
                    continue
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    try:
                        return payload.decode(charset, errors="replace")
                    except Exception:
                        return payload.decode("utf-8", errors="replace")
    else:
        if msg.get_content_type() == "text/html":
            payload = msg.get_payload(decode=True)
            if payload:
                charset = msg.get_content_charset() or "utf-8"
                try:
                    return payload.decode(charset, errors="replace")
                except Exception:
                    return payload.decode("utf-8", errors="replace")
    return None


def sanitize_email_html(
    raw_html: str,
    allow_remote_images: bool = False,
    enable_link_gate: bool = True
) -> tuple[str, dict]:
    """
    Sanitizes raw HTML email content for secure rendering.
    - Strips all active scripting, framing, and redirect tags (<script>, <meta>, <base>, <iframe>, <object>, <embed>, <applet>, <form>, <svg>).
    - Strips all inline event handlers (onload, onerror, onclick, onmouseover, onfocus, etc.).
    - Eliminates javascript:, vbscript:, and unauthorized data: URI schemes in links and media.
    - Sanitizes <style> blocks to strip @import, expression(), behavior, -moz-binding, and javascript: URLs.
    - Blocks remote tracking images and web beacons unless allow_remote_images=True.
    - Inspects and routes external hyperlinks through the MailData Anti-Phishing Link Gate.
    - Neutralizes credential-harvesting forms and phishing inputs.
    - Sets rel="noopener noreferrer nofollow" and target="_blank" on all hyperlinks.
    """
    meta: dict = {
        "remote_images_count": 0,
        "has_remote_images": False,
        "suspicious_links": [],
        "total_links": 0,
    }

    if not raw_html:
        return "", meta

    import urllib.parse
    from maildata.security import inspect_url

    try:
        soup = BeautifulSoup(raw_html, "html.parser")
    except Exception:
        return "", meta

    # 1. Completely destroy all active scripting, framing, redirect, and interactive phishing tags
    DANGEROUS_TAGS = [
        "script", "meta", "base", "link", "object", "embed", "iframe",
        "frame", "frameset", "applet", "form", "svg", "canvas", "math",
        "video", "audio", "source", "track"
    ]
    for tag in soup(DANGEROUS_TAGS):
        tag.decompose()

    def clean_css(css_text: str) -> str:
        if not css_text:
            return ""
        css_text = re.sub(r"@import\s+[^;]+;?", "", css_text, flags=re.IGNORECASE)
        css_text = re.sub(r"expression\s*\((?:[^()]+|\([^()]*\))*\)", "", css_text, flags=re.IGNORECASE)
        css_text = re.sub(r"url\s*\(\s*['\"]?\s*javascript:(?:[^()]+|\([^()]*\))*['\"]?\s*\)", "none", css_text, flags=re.IGNORECASE)
        if not allow_remote_images:
            css_text = re.sub(r"url\s*\(\s*['\"]?https?:[^)]*['\"]?\s*\)", "none", css_text, flags=re.IGNORECASE)
        css_text = re.sub(r"behavior\s*:[^;]+;?", "", css_text, flags=re.IGNORECASE)
        css_text = re.sub(r"-moz-binding\s*:[^;]+;?", "", css_text, flags=re.IGNORECASE)
        return css_text

    # 2. Sanitize <style> tags to strip external imports and CSS script execution exploits
    for style_tag in soup("style"):
        if style_tag.string:
            style_tag.string = clean_css(style_tag.string)

    # 3. Strip inline event handlers, style javascript:, and dangerous URI schemes across all remaining tags
    for tag in soup.find_all(True):
        attrs = dict(tag.attrs)
        for attr, val in attrs.items():
            attr_lower = attr.lower()
            # Strip all inline JS event handlers: onclick, onload, onerror, etc.
            if attr_lower.startswith("on"):
                del tag[attr]
            # Strip javascript:, vbscript:, and unauthorized data: schemes
            elif attr_lower in ("href", "src", "action", "data", "poster"):
                if isinstance(val, str):
                    val_clean = val.strip()
                    if re.match(r"^(javascript|vbscript|data(?!\s*:\s*image)):", val_clean, re.IGNORECASE):
                        del tag[attr]
            # Strip HTML5 form submission override attributes
            elif attr_lower in ("formaction", "formmethod", "formtarget"):
                del tag[attr]
            # Strip dangerous CSS expression or javascript: inside inline style attributes
            elif attr_lower == "style":
                if isinstance(val, str):
                    tag[attr] = clean_css(val)

    # 4. Handle Remote Images / Tracking Pixels
    remote_imgs = 0
    for img in soup.find_all("img"):
        src = img.get("src", "").strip()
        if src.lower().startswith(("http://", "https://")):
            remote_imgs += 1
            if not allow_remote_images:
                img["data-blocked-src"] = src
                img["src"] = "data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='80' height='24' viewBox='0 0 80 24' fill='%231e293b'><rect width='80' height='24' rx='4' fill='%230f172a' stroke='%23334155'/><text x='40' y='15' fill='%2394a3b8' font-size='9' font-family='sans-serif' text-anchor='middle'>[Remote Image]</text></svg>"
                img["title"] = "[Remote tracking image blocked for privacy. Load remote images in MailData to view]"

    meta["remote_images_count"] = remote_imgs
    meta["has_remote_images"] = remote_imgs > 0

    # 5. Hyperlink Inspection & Link Gate Routing
    suspicious_links = []
    total_links = 0
    for a in soup.find_all("a"):
        href = a.get("href", "").strip()
        anchor_text = a.get_text().strip()
        a["target"] = "_blank"
        a["rel"] = "noopener noreferrer nofollow"

        if href.lower().startswith(("http://", "https://")):
            total_links += 1
            check = inspect_url(href, anchor_text)
            if not check["is_safe"]:
                suspicious_links.append(check)
                # Apply visual security highlight in email
                existing_style = a.get("style", "")
                a["style"] = existing_style + "; text-decoration: underline wavy #f43f5e !important; color: #f43f5e !important;"
                a["title"] = f"[MailData Warning: {', '.join(check['warnings'])}]"

            if enable_link_gate:
                encoded_url = urllib.parse.quote(href, safe="")
                encoded_text = urllib.parse.quote(anchor_text[:80], safe="")
                a["href"] = f"/security/link-gate?url={encoded_url}&text={encoded_text}"

    meta["total_links"] = total_links
    meta["suspicious_links"] = suspicious_links

    return str(soup), meta

