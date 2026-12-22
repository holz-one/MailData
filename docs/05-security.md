# Security and privacy

MailData implements a multi-layered defense-in-depth security model to safely inspect compromised emails (such as those discovered in dark web breach lists):

```text
                               Incoming Email
                                      │
        ┌─────────────────────────────┼─────────────────────────────┐
        ▼                             ▼                             ▼
  [ Link Guard ]             [ Image Privacy Shield ]      [ Attachment Armor ]
 maildata/security.py           maildata/parser.py           maildata/security.py
        │                             │                             │
 • Anchor text mismatch        • Blocks tracking pixels     • OCR extracts text from
 • Punycode / Homoglyph          by default (web beacons)     image-only scam invoices
 • Direct IP addresses         • CSP: img-src 'self' data:  • Polyglot payload strip
 • Burner TLDs (.xyz, .top)    • One-click "Load Remote       (appended EXEs/ZIPs)
 • Interstitial Warning Gate     Images" UI toggle          • EXIF metadata stripping
                                                            • SVG script decomposition
```

## HTML Email Sanitization & Iframe Isolation
* Server-side AST decomposition completely strips `<script>`, `<iframe>`, `<object>`, `<embed>`, `<applet>`, `<meta>` refresh redirects, `<base>` tag hijacking, and interactive phishing `<form>` elements.
* Decomposes all inline event handlers (`onload`, `onerror`, `onclick`, `onmouseover`, etc.) and eliminates `javascript:`, `vbscript:`, and unauthorized `data:` URI schemes.
* Sandboxed iframe viewing uses `sandbox="allow-popups"` (omitting `allow-same-origin`), forcing the rendered email into an opaque null origin (`origin: null`) with zero access to application state, cookies, or parent DOM.
* Enforces strict HTTP response headers:
  ```http
  Content-Security-Policy: default-src 'none'; script-src 'none'; script-src-elem 'none'; script-src-attr 'none'; style-src 'unsafe-inline' https:; img-src 'self' data: cid:; font-src https: data:; frame-ancestors 'self';
  X-Content-Type-Options: nosniff
  X-Frame-Options: SAMEORIGIN
  ```

## Image Privacy Shield & Tracking Pixel Neutralization (Web Beacons)
* Senders frequently embed 1x1 transparent remote images (`<img src="https://tracker.com/pixel.gif?id=...">`) to track email open times, IP addresses, location, and user-agent headers.
* **Default Remote Image Blocking:** MailData blocks all external HTTP/HTTPS images by default, replacing them with a discrete inline placeholder and enforcing `img-src 'self' data: cid:;` in the browser CSP.
* **"Load Remote Images" Toggle:** A Privacy Shield banner reports how many tracking images were blocked, allowing you to load remote images for a specific email on demand with one click.
* **Safe Local Graphics:** Inline MIME attachments (`cid:`) and safe `data:image` graphics are displayed safely since they reside on local disk and make zero external network requests.

## Attachment Armor & Polyglot Neutralization
* **Polyglot Detection & Stripping:** Detects and strips trailing executable binaries or archives appended after image terminators (JPEG `\xFF\xD9` EOI marker or PNG `IEND` chunk) via Pillow.
* **EXIF Metadata Stripping:** Automatically removes GPS coordinates, camera serials, and potential buffer exploit strings embedded in EXIF tags.
* **SVG Vector Sanitization:** Parses `.svg` attachments with BeautifulSoup to strip embedded `<script>`, `<foreignObject>`, and event handlers before previewing.

## Anti-Phishing Link Gate (`/security/link-gate`)
* Inspects hyperlinks across all messages and flags high-risk phishing vectors:
  * **Anchor Text Mismatch:** Link claims to be `https://paypal.com/signin`, but destination points to `http://evil-phish.xyz`.
  * **Punycode / Homoglyph Spoofing:** Internationalized domain encoding (`xn--...`) mimicking legitimate Latin brand names.
  * **Direct IP Addresses:** Links pointing directly to numeric IPv4/IPv6 addresses (e.g. `http://185.220.101.5/login`).
  * **High-Risk Burner TLDs:** Disposable extensions heavily abused by phishing kits (`.xyz`, `.top`, `.click`, `.loan`, `.work`, `.fit`, `.gq`, etc.).
  * **Open Redirectors:** Cloaked redirectors (`bit.ly`, `tinyurl.com`, search engine redirect parameters).
* External links in emails route through the **Link Gate**, which displays an interstitial warning screen explaining specific risk findings before allowing navigation. Suspicious links are also visually highlighted with a wavy red underline in the email viewer.
