from email.message import EmailMessage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from maildata.parser import (
    clean_body_from_message,
    decode_mime_header,
    extract_crypto_wallets,
    extract_email_addresses,
    parse_date_iso,
    parse_email_message,
    strip_replies,
)


def test_decode_mime_header_base64_utf8():
    assert decode_mime_header("=?UTF-8?B?SMOpbGxvIFdvcmxk?=") == "Héllo World"


def test_decode_mime_header_empty():
    assert decode_mime_header(None) == ""
    assert decode_mime_header("") == ""


def test_parse_date_iso_with_timezone_label():
    assert parse_date_iso("Mon, 3 Feb 2025 14:05:09 -0500 (EST)") == "2025-02-03 14:05:09"


def test_parse_date_iso_unparseable_falls_back_to_input():
    assert parse_date_iso("  not a date  ") == "not a date"
    assert parse_date_iso(None) == ""


def test_extract_email_addresses_lowercases_and_handles_lists():
    found = extract_email_addresses('"Jane Doe" <Jane@Example.COM>, bob@example.org')
    assert found == ["jane@example.com", "bob@example.org"]


def test_extract_email_addresses_unknown_placeholder():
    assert extract_email_addresses(None) == ["unknown@email_address.uea"]
    assert extract_email_addresses("no address here") == ["unknown@email_address.uea"]


def test_strip_replies_removes_quoted_lines():
    text = "Sounds good.\n> earlier message\n  > nested quote\nThanks"
    assert strip_replies(text) == "Sounds good.\nThanks"


def test_extract_crypto_wallets_validates_checksums():
    # Genesis block address (valid Base58Check) and BIP-173 example (valid bech32)
    genesis = "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"
    bech32 = "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4"
    eth = "0x" + "ab" * 20
    text = f"Pay {genesis} or {bech32} or {eth}. Not a wallet: 1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNb"
    assert extract_crypto_wallets(text) == sorted([genesis, bech32, eth])


def test_extract_crypto_wallets_empty():
    assert extract_crypto_wallets("") == []


def test_clean_body_prefers_plain_text_and_skips_attachments():
    msg = MIMEMultipart("mixed")
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText("Plain body\n> quoted", "plain"))
    alt.attach(MIMEText("<p>HTML body</p>", "html"))
    msg.attach(alt)
    attachment = MIMEText("secret attachment text", "plain")
    attachment.add_header("Content-Disposition", "attachment", filename="notes.txt")
    msg.attach(attachment)

    assert clean_body_from_message(msg) == "Plain body"


def test_clean_body_converts_html_only_message():
    msg = EmailMessage()
    msg.set_content("<html><body>\n<p>Hello</p>\n<p>World</p>\n</body></html>", subtype="html")
    assert clean_body_from_message(msg) == "Hello\nWorld"


def test_parse_email_message_builds_record():
    msg = EmailMessage()
    msg["From"] = "Alice <ALICE@example.com>"
    msg["To"] = "bob@example.org"
    msg["Subject"] = "=?UTF-8?Q?Caf=C3=A9_plans?="
    msg["Date"] = "Tue, 4 Mar 2025 09:00:00 +0000"
    msg.set_content("See you there.\n")

    record = parse_email_message(msg, "MailBoxData/test.mbox", "email-1")

    assert record["id"] == "email-1"
    assert record["mbox_source"] == "MailBoxData/test.mbox"
    assert record["sender"] == "alice@example.com"
    assert record["recipient"] == "bob@example.org"
    assert record["subject"] == "Café plans"
    assert record["date"] == "2025-03-04 09:00:00"
    assert record["body"] == "See you there."
    assert record["btc_wallets"] == []
    assert record["ai_processed"] is False
