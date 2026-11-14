# ==============================================================================
# MailData • Email Security, Threat Inspection & Sanitization Engine
# Copyright (c) 2026 A. K. Holz (salamcast@gmail.com)
# BSD-3-Clause License
# ==============================================================================

import io
import re
import urllib.parse
from typing import Tuple, Dict, Any, List, Optional
from bs4 import BeautifulSoup
from PIL import Image

try:
    import pytesseract
    PYTESSERACT_AVAILABLE = True
except ImportError:
    PYTESSERACT_AVAILABLE = False


# High-risk burner / abuse TLDs frequently utilized in credential harvesting campaigns
SUSPICIOUS_TLDS = {
    ".xyz", ".top", ".click", ".loan", ".work", ".fit", ".gq", ".cf", ".ml",
    ".country", ".monster", ".rest", ".quest", ".cam", ".sbs", ".buzz", ".surf",
    ".tk", ".ga", ".cc", ".su", ".pw", ".tokyo", ".icu", ".best"
}

# Open redirectors and URL shorteners used to mask real destinations
REDIRECT_DOMAINS = {
    "bit.ly", "tinyurl.com", "t.co", "ow.ly", "is.gd", "buff.ly", "cutt.ly",
    "rb.gy", "rebrand.ly", "shorturl.at", "tiny.cc", "goo.gl"
}


# ==============================================================================
# 1. Hyperlink Safety & Phishing Inspection
# ==============================================================================

def inspect_url(url: str, anchor_text: str = "") -> Dict[str, Any]:
    """
    Performs deep security analysis of a hyperlink:
    - Detects deceptive display text vs target destination mismatches (credential phishing #1 vector)
    - Detects Punycode / IDN homoglyph domain spoofing (e.g. Cyrillic letters mimicking Latin)
    - Detects raw IP address destinations
    - Detects high-abuse burner TLDs
    - Detects URL shorteners and cloaked redirect services
    - Neutralizes non-HTTP schemes (javascript:, vbscript:, data:, file:)
    """
    url = (url or "").strip()
    warnings: List[str] = []
    risk_level = "LOW"

    if not url:
        return {
            "url": "",
            "host": "",
            "is_safe": False,
            "risk_level": "HIGH",
            "warnings": ["Empty destination URL."]
        }

    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return {
            "url": url,
            "host": "",
            "is_safe": False,
            "risk_level": "HIGH",
            "warnings": ["Malformed or unparseable URL syntax."]
        }

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https", "mailto"):
        return {
            "url": url,
            "host": "",
            "is_safe": False,
            "risk_level": "HIGH",
            "warnings": [f"Disallowed or dangerous URL protocol '{scheme}:'."]
        }

    if scheme == "mailto":
        return {
            "url": url,
            "scheme": "mailto",
            "host": parsed.path,
            "is_safe": True,
            "risk_level": "LOW",
            "warnings": []
        }

    netloc = parsed.netloc.lower()
    host = netloc.split(":")[0].strip()

    # 1. Check raw IP address
    if re.match(r"^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$", host):
        warnings.append(f"Direct IP Address: Destination points directly to an IP address ({host}) rather than a verified domain name.")
        risk_level = "HIGH"

    # 2. Check Punycode / Homoglyph attack
    if "xn--" in host:
        warnings.append(f"Punycode / Homoglyph Spoofing: Domain uses internationalized encoding ({host}) which can imitate legitimate brand names using lookalike Unicode glyphs.")
        risk_level = "HIGH"

    # 3. Check Suspicious / Burner TLDs
    for tld in SUSPICIOUS_TLDS:
        if host.endswith(tld):
            warnings.append(f"High-Risk TLD: Domain uses '{tld}', an extension frequently associated with disposable phishing infrastructure.")
            if risk_level != "HIGH":
                risk_level = "MEDIUM"
            break

    # 4. Check Shorteners and Open Redirectors
    for rd in REDIRECT_DOMAINS:
        if host == rd or host.endswith("." + rd):
            warnings.append(f"Shortened / Cloaked URL: Uses '{rd}' which hides the final destination website.")
            if risk_level != "HIGH":
                risk_level = "MEDIUM"
            break

    # Check search engine / major open redirects (e.g. google.com/url?q=...)
    if any(h in host for h in ("google.", "duckduckgo.", "bing.", "yahoo.")):
        if "url" in parsed.query or "q" in parsed.query or "target" in parsed.query:
            warnings.append(f"Open Redirect: Uses search engine redirector ({host}) to obscure the true target.")
            if risk_level != "HIGH":
                risk_level = "MEDIUM"

    # 5. Check Anchor Text Mismatch (Deceptive Phishing Link)
    clean_anchor = anchor_text.strip()
    if clean_anchor:
        # Search for domain-like text in the anchor (e.g. 'paypal.com', 'chase.com', 'apple.com/support')
        anchor_domain_match = re.search(r"([a-zA-Z0-9-]+\.[a-zA-Z]{2,}(?::[0-9]+)?)", clean_anchor)
        if anchor_domain_match:
            claimed_domain = anchor_domain_match.group(1).lower()
            # If the user is shown a domain, verify that the actual target matches it
            if not (host == claimed_domain or host.endswith("." + claimed_domain) or claimed_domain.endswith("." + host)):
                warnings.append(
                    f"Deceptive Link Mismatch: The visible text displays '{clean_anchor}' (suggesting {claimed_domain}), but the destination points to '{host}'."
                )
                risk_level = "HIGH"

    return {
        "url": url,
        "scheme": scheme,
        "host": host,
        "is_safe": len(warnings) == 0,
        "risk_level": risk_level,
        "warnings": warnings,
        "anchor_text": clean_anchor
    }


def inspect_email_links(html_content: str) -> List[Dict[str, Any]]:
    """Inspects all hyperlinks found in an HTML email body."""
    if not html_content:
        return []

    soup = BeautifulSoup(html_content, "html.parser")
    inspected = []
    seen = set()

    for a in soup.find_all("a"):
        href = a.get("href", "").strip()
        if not href or href.startswith("#") or href in seen:
            continue
        seen.add(href)
        anchor_text = a.get_text().strip()
        inspected.append(inspect_url(href, anchor_text))

    return inspected


# ==============================================================================
# 2. Image Sanitization, EXIF Stripping & Polyglot Neutralization
# ==============================================================================

def sanitize_image_data(image_bytes: bytes, filename: str = "") -> Tuple[bytes, Dict[str, Any]]:
    """
    Validates and sanitizes image binary data:
    - Verifies real image format against magic headers using Pillow
    - Strips EXIF metadata (eliminates GPS, device identifiers, and hidden EXIF payloads)
    - Detects and strips polyglot payloads (appended executables/archives after JPEG EOI or PNG IEND)
    - Returns safe, clean image bytes and inspection report
    """
    report: Dict[str, Any] = {
        "is_valid": False,
        "format": "UNKNOWN",
        "width": 0,
        "height": 0,
        "has_polyglot": False,
        "polyglot_bytes": 0,
        "has_exif": False,
        "stripped_exif": False,
        "warnings": []
    }

    if not image_bytes:
        report["warnings"].append("Empty image payload.")
        return image_bytes, report

    # 1. Open with Pillow to verify valid image structure
    try:
        img = Image.open(io.BytesIO(image_bytes))
        img.verify()
        # Re-open for inspection after verify
        img = Image.open(io.BytesIO(image_bytes))
        fmt = (img.format or "").upper()
        report["format"] = fmt
        report["width"], report["height"] = img.size
        report["is_valid"] = True
    except Exception as e:
        report["warnings"].append(f"Invalid image structure or corrupt headers: {e}")
        return image_bytes, report

    clean_bytes = image_bytes

    # 2. Check and strip polyglot data for JPEG and PNG
    if fmt in ("JPEG", "JPG"):
        # JPEG terminates at End-Of-Image marker \xff\xd9
        eoi_idx = image_bytes.rfind(b"\xff\xd9")
        if eoi_idx != -1 and (eoi_idx + 2) < len(image_bytes):
            extra_len = len(image_bytes) - (eoi_idx + 2)
            report["has_polyglot"] = True
            report["polyglot_bytes"] = extra_len
            report["warnings"].append(f"Polyglot Alert: Detected {extra_len} bytes of trailing non-image data appended after JPEG End-of-Image marker.")
            clean_bytes = image_bytes[: eoi_idx + 2]

    elif fmt == "PNG":
        # PNG terminates at IEND chunk (12 bytes: \x00\x00\x00\x00IEND\xae\x42\x60\x82)
        iend_marker = b"\x00\x00\x00\x00IEND\xae\x42\x60\x82"
        iend_idx = image_bytes.find(iend_marker)
        if iend_idx != -1 and (iend_idx + len(iend_marker)) < len(image_bytes):
            extra_len = len(image_bytes) - (iend_idx + len(iend_marker))
            report["has_polyglot"] = True
            report["polyglot_bytes"] = extra_len
            report["warnings"].append(f"Polyglot Alert: Detected {extra_len} bytes of trailing non-image data appended after PNG IEND chunk.")
            clean_bytes = image_bytes[: iend_idx + len(iend_marker)]

    # 3. Strip EXIF metadata to prevent privacy leaks and EXIF-embedded payloads
    try:
        exif = img.getexif()
        if exif and len(exif) > 0:
            report["has_exif"] = True
            # Re-encode image without EXIF
            out_buf = io.BytesIO()
            # Save format
            save_fmt = "JPEG" if fmt in ("JPEG", "JPG") else fmt
            if save_fmt in ("JPEG", "PNG", "WEBP"):
                img.save(out_buf, format=save_fmt)
                clean_bytes = out_buf.getvalue()
                report["stripped_exif"] = True
    except Exception:
        pass

    return clean_bytes, report


# ==============================================================================
# 3. SVG Attachment Sanitization
# ==============================================================================

def sanitize_svg_data(svg_bytes: bytes) -> Tuple[bytes, Dict[str, Any]]:
    """
    Sanitizes SVG vector image data:
    - Decomposes all <script>, <foreignObject>, <use>, <animate>, <set>
    - Strips all on* event handlers and javascript: URIs
    - Returns clean, safe SVG bytes
    """
    report: Dict[str, Any] = {
        "is_sanitized": True,
        "removed_tags": [],
        "removed_handlers": 0
    }

    try:
        text = svg_bytes.decode("utf-8", errors="replace")
        soup = BeautifulSoup(text, "html.parser")

        DANGEROUS_SVG_TAGS = ["script", "foreignobject", "use", "animate", "set", "handler", "listener"]
        for tag_name in DANGEROUS_SVG_TAGS:
            found = soup(tag_name)
            if found:
                report["removed_tags"].append(tag_name)
                for t in found:
                    t.decompose()

        removed_handlers = 0
        for el in soup.find_all(True):
            attrs = dict(el.attrs)
            for attr, val in attrs.items():
                if attr.lower().startswith("on"):
                    del el[attr]
                    removed_handlers += 1
                elif attr.lower() in ("href", "xlink:href"):
                    if isinstance(val, str) and re.match(r"^\s*javascript:", val, re.IGNORECASE):
                        del el[attr]
                        removed_handlers += 1

        report["removed_handlers"] = removed_handlers
        clean_svg = str(soup).encode("utf-8")
        return clean_svg, report
    except Exception as e:
        report["error"] = str(e)
        return svg_bytes, report


# ==============================================================================
# 4. OCR Extraction for Image-Based Scam Detection
# ==============================================================================

def ocr_image_attachment(image_bytes: bytes, max_chars: int = 1500) -> str:
    """
    Uses Tesseract OCR and Pillow to extract text from an image attachment.
    Enables AI and heuristic scam detection to inspect image-only invoices,
    fake Geek Squad receipts, and extortion graphics.
    """
    if not PYTESSERACT_AVAILABLE or not image_bytes:
        return ""

    try:
        img = Image.open(io.BytesIO(image_bytes))
        # Ensure RGB mode
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")

        # Limit image dimensions for speed
        if img.width > 2000 or img.height > 2000:
            img.thumbnail((2000, 2000))

        text = pytesseract.image_to_string(img)
        clean = " ".join(text.split())
        return clean[:max_chars]
    except Exception:
        return ""
