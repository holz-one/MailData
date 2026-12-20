"""The text of an email as the AI tools and the search index get it: its Markdown without quoted replies, then its attachments'."""

from typing import Dict, Iterable, List


def attachment_text(con, ids: Iterable[str], each: int = 1500) -> Dict[str, str]:
    """{email id: the names of its attachments, with the start of the text of those that could be converted}"""
    found: Dict[str, List[str]] = {}
    ids = sorted(set(ids))
    for n in range(0, len(ids), 500):
        part = ids[n:n + 500]
        for email_id, name, text in con.execute(
                f"SELECT email_id, name, substr(markdown, 1, {int(each)}) FROM email_attachments "
                f"WHERE email_id IN ({','.join('?' * len(part))}) ORDER BY email_id, name", part).fetchall():
            found.setdefault(email_id, []).append(f"[Attachment: {name}]" + (f"\n{text.strip()}" if text and text.strip() else ""))
    return {k: "\n\n".join(v) for k, v in found.items()}


def join_text(body: str, attachments: str, limit: int) -> str:
    """Body and attachments in at most limit characters: the attachments may take a third, or whatever the body leaves free."""
    body, attachments = (body or "").strip(), (attachments or "").strip()
    if not attachments:
        return body[:limit]
    attachments = attachments[:max(limit // 3, limit - len(body) - 2)]
    return f"{body[:limit - len(attachments) - 2]}\n\n{attachments}".strip()


def attachment_names(text: str) -> List[str]:
    """The names in what attachment_text() gives for one email."""
    return [line[len("[Attachment: "):-1] for line in text.splitlines() if line.startswith("[Attachment: ") and line.endswith("]")]
