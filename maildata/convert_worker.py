"""
Converts attachments to Markdown, one request per line on stdin, one JSON answer per line on stdout.

Started by maildata.mail_markdown.Converter, never by hand. It runs apart from MailData because the
files come from strangers: a file that hangs it or uses too much memory ends only this process.

    PDF                      pdftotext (Poppler), which keeps Arabic and other right-to-left text in order;
                             MarkItDown if Poppler is missing
    .odt .ods .odp           read here: MarkItDown has no converter for them
    .doc .ppt .rtf           LibreOffice makes .docx or .pptx of them first, if it is installed
    .zip                     a list of what it holds; nothing is unpacked
    .ics .vcf                their text, as it is
    anything else            MarkItDown, with its plug-ins off. Audio is never sent to a speech service:
                             MailData doesn't send audio here, and doesn't install the transcription extra
"""

import json
import os
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import zipfile
from typing import Any, Dict, List

MEMORY_LIMIT = 3 * 1024**3
MEMBER_LIMIT = 32 * 1024 * 1024
TABLE_ROWS = 500
TABLE_COLUMNS = 60
TOOL_SECONDS = 100
AS_TEXT = {".ics": "ics", ".vcs": "ics", ".vcf": "vcard"}
OFFICE_ZIPS = {".docx", ".docm", ".dotx", ".xlsx", ".xlsm", ".xltx", ".pptx", ".pptm", ".potx", ".ppsx"}
LIBREOFFICE = {".doc": "docx", ".dot": "docx", ".rtf": "docx", ".wpd": "docx", ".wps": "docx",
               ".ppt": "pptx", ".pps": "pptx", ".pot": "pptx"}

_markitdown = None


def _md():
    global _markitdown
    if _markitdown is None:
        from markitdown import MarkItDown

        _markitdown = MarkItDown(enable_plugins=False)
    return _markitdown


def _markitdown_convert(path: str, name: str) -> Dict[str, Any]:
    from markitdown import StreamInfo, UnsupportedFormatException

    ext = os.path.splitext(name)[1].lower()
    try:
        result = _md().convert_local(path, stream_info=StreamInfo(extension=ext or None, filename=name))
    except UnsupportedFormatException:
        return {"markdown": None, "converter": None, "note": "no converter for this kind of file"}
    from importlib.metadata import version

    return {"markdown": result.markdown, "converter": f"markitdown {version('markitdown')}", "note": None}


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------
def pdf(path: str, name: str) -> Dict[str, Any]:
    tool = shutil.which("pdftotext")
    if not tool:
        answer = _markitdown_convert(path, name)
        answer["note"] = "read without Poppler: right-to-left text may be out of order"
        return answer
    run = subprocess.run([tool, "-enc", "UTF-8", "-q", path, "-"], capture_output=True, timeout=TOOL_SECONDS)
    if run.returncode != 0:
        return {"markdown": None, "converter": "pdftotext", "note": "could not be read: damaged or locked with a password"}
    pages = [p.strip() for p in run.stdout.decode("utf-8", "replace").split("\f")]
    text = "\n\n---\n\n".join(p for p in pages if p)
    note = None if text.strip() else "no text found: it may be a scan"
    return {"markdown": text, "converter": "pdftotext", "note": note}


# ---------------------------------------------------------------------------
# OpenDocument
# ---------------------------------------------------------------------------
NS = {
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
}


def _q(prefix: str, tag: str) -> str:
    return f"{{{NS[prefix]}}}{tag}"


def _inline(el) -> str:
    """The text of a paragraph, with its spaces, tabs and line breaks."""
    out: List[str] = [el.text or ""]
    for child in el:
        if child.tag == _q("text", "s"):
            out.append(" " * min(int(child.get(_q("text", "c"), "1") or 1), 100))
        elif child.tag == _q("text", "tab"):
            out.append("\t")
        elif child.tag == _q("text", "line-break"):
            out.append("  \n")
        elif child.tag in (_q("text", "note"), _q("office", "annotation")):
            pass
        else:
            out.append(_inline(child))
        out.append(child.tail or "")
    return "".join(out)


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _table(el) -> List[str]:
    rows: List[List[str]] = []
    for row in el.iter(_q("table", "table-row")):
        repeat = min(int(row.get(_q("table", "number-rows-repeated"), "1") or 1), TABLE_ROWS)
        cells: List[str] = []
        for cell in row:
            if cell.tag not in (_q("table", "table-cell"), _q("table", "covered-table-cell")):
                continue
            span = min(int(cell.get(_q("table", "number-columns-repeated"), "1") or 1), TABLE_COLUMNS)
            text = _cell(" ".join(_inline(p) for p in cell.iter(_q("text", "p"))))
            cells.extend([text] * span)
            if len(cells) >= TABLE_COLUMNS:
                break
        while cells and not cells[-1]:
            cells.pop()
        rows.extend([cells[:TABLE_COLUMNS]] * repeat)
        if len(rows) >= TABLE_ROWS:
            break
    while rows and not rows[-1]:
        rows.pop()
    if not rows:
        return []
    width = max(len(r) for r in rows) or 1
    rows = [r + [""] * (width - len(r)) for r in rows[:TABLE_ROWS]]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * width]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return lines


def _blocks(el, out: List[str], depth: int = 0) -> None:
    for child in el:
        tag = child.tag
        if tag == _q("text", "h"):
            level = min(max(int(child.get(_q("text", "outline-level"), "1") or 1), 1), 6)
            text = " ".join(_inline(child).split())
            if text:
                out.append(f"{'#' * level} {text}")
        elif tag == _q("text", "p"):
            text = _inline(child).strip()
            if text:
                out.append(text)
        elif tag == _q("text", "list"):
            for item in child.findall(_q("text", "list-item")):
                inner: List[str] = []
                _blocks(item, inner, depth + 1)
                if inner:
                    out.append("  " * depth + "- " + inner[0].lstrip("- ").replace("\n", " "))
                    out.extend(inner[1:])
        elif tag == _q("table", "table"):
            name = child.get(_q("table", "name"))
            if el.tag == _q("office", "spreadsheet") and name:
                out.append(f"## {name}")
            lines = _table(child)
            if lines:
                out.append("\n".join(lines))
        elif tag == _q("draw", "page"):
            out.append(f"## {child.get(_q('draw', 'name')) or 'Slide'}")
            _blocks(child, out, depth)
        elif tag in (_q("office", "annotation"), _q("text", "tracked-changes"), _q("text", "sequence-decls")):
            continue
        else:
            _blocks(child, out, depth)


def opendocument(path: str, name: str) -> Dict[str, Any]:
    from defusedxml import ElementTree

    with zipfile.ZipFile(path) as z:
        info = z.getinfo("content.xml")
        if info.file_size > MEMBER_LIMIT:
            return {"markdown": None, "converter": None, "note": "too large to read"}
        root = ElementTree.fromstring(z.read(info))
    body = root.find(_q("office", "body"))
    out: List[str] = []
    if body is not None:
        _blocks(body, out)
    return {"markdown": "\n\n".join(out), "converter": "maildata (OpenDocument)", "note": None}


# ---------------------------------------------------------------------------
# Older Office files, through LibreOffice
# ---------------------------------------------------------------------------
def through_libreoffice(path: str, name: str, target: str) -> Dict[str, Any]:
    tool = shutil.which("soffice") or shutil.which("libreoffice")
    if not tool:
        return {"markdown": None, "converter": None, "note": "an older Office file: needs LibreOffice to convert"}
    with tempfile.TemporaryDirectory(prefix="lo-") as tmp:
        try:
            subprocess.run(
                [tool, "--headless", "--norestore", "--nolockcheck", "--nodefault",
                 f"-env:UserInstallation=file://{tmp}/profile", "--convert-to", target, "--outdir", tmp, path],
                capture_output=True, timeout=TOOL_SECONDS, cwd=tmp,
            )
        except subprocess.TimeoutExpired:
            return {"markdown": None, "converter": "libreoffice", "note": "LibreOffice took too long"}
        made = [f for f in os.listdir(tmp) if f.endswith(f".{target}")]
        if not made:
            return {"markdown": None, "converter": "libreoffice", "note": "could not be read: damaged or locked"}
        answer = _markitdown_convert(os.path.join(tmp, made[0]), f"converted.{target}")
    answer["converter"] = f"libreoffice, {answer['converter']}" if answer.get("converter") else "libreoffice"
    return answer


# ---------------------------------------------------------------------------
# Zip
# ---------------------------------------------------------------------------
def zip_listing(path: str, name: str) -> Dict[str, Any]:
    with zipfile.ZipFile(path) as z:
        entries = [i for i in z.infolist() if not i.is_dir()]
    lines = ["| File | Size |", "| --- | ---: |"]
    lines += [f"| {_cell(i.filename)} | {i.file_size:,} |" for i in entries[:1000]]
    if len(entries) > 1000:
        lines.append(f"\n{len(entries) - 1000:,} more files are not listed.")
    return {"markdown": f"This archive holds {len(entries):,} files.\n\n" + "\n".join(lines),
            "converter": "maildata (zip listing)", "note": "listed, not unpacked"}


def as_text(path: str, kind: str) -> Dict[str, Any]:
    """A calendar entry or contact card: its text, which says what, when and where, as it is."""
    with open(path, "rb") as f:
        text = f.read(MEMBER_LIMIT).decode("utf-8", "replace").replace("\r\n", "\n")
    return {"markdown": f"```{kind}\n{text.strip()}\n```", "converter": "maildata (text)", "note": None}


def convert(request: Dict[str, Any]) -> Dict[str, Any]:
    path, name = request["path"], request.get("name") or os.path.basename(request["path"])
    ext = os.path.splitext(name)[1].lower()
    if ext == ".pdf" or request.get("content_type") == "application/pdf":
        return pdf(path, name)
    if ext in (".odt", ".ods", ".odp", ".ott", ".ots", ".otp"):
        return opendocument(path, name)
    if ext in LIBREOFFICE:
        return through_libreoffice(path, name, LIBREOFFICE[ext])
    if ext == ".zip":
        return zip_listing(path, name)
    if ext in AS_TEXT:
        return as_text(path, AS_TEXT[ext])
    if ext in OFFICE_ZIPS and not zipfile.is_zipfile(path):
        return {"markdown": None, "converter": None, "note": "could not be read: damaged"}
    answer = _markitdown_convert(path, name)
    if answer.get("markdown") and _unreadable(answer["markdown"]):
        return {"markdown": None, "converter": answer.get("converter"), "note": "no readable text found"}
    return answer


def _unreadable(text: str) -> bool:
    """True for what is mostly control characters or replacement marks: a binary file read as text."""
    sample = text[:20000]
    bad = sum(1 for c in sample if c == "\ufffd" or (ord(c) < 32 and c not in "\n\r\t\f"))
    return bad > len(sample) * 0.05


def _limit() -> None:
    for kind, value in ((resource.RLIMIT_AS, MEMORY_LIMIT), (resource.RLIMIT_FSIZE, 1024**3)):
        try:
            resource.setrlimit(kind, (value, value))
        except (ValueError, OSError):
            pass


def main() -> None:
    _limit()
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)  # whatever the libraries print must not mix with the answers
    sys.stdout = sys.stderr
    import warnings

    warnings.filterwarnings("ignore")
    for line in sys.stdin:
        try:
            answer = convert(json.loads(line))
        except zipfile.BadZipFile:
            answer = {"markdown": None, "converter": None, "note": "could not be read: damaged"}
        except MemoryError:
            answer = {"markdown": None, "converter": None, "note": "used too much memory"}
        except Exception as exc:
            answer = {"markdown": None, "converter": None, "note": f"could not be read: {type(exc).__name__}"}
        if isinstance(answer.get("markdown"), str):
            answer["markdown"] = re.sub(r"\x00", "", answer["markdown"])
        answers.write(json.dumps(answer, ensure_ascii=False) + "\n")
        answers.flush()


if __name__ == "__main__":
    main()
