from maildata.threading_engine import (
    clean_email_body,
    generate_fallback_message_id,
    normalize_subject,
)


def test_clean_body_splits_on_wrote_header():
    raw = "Thanks, see you Friday.\n\nOn Mon, Mar 3, 2025 at 9:00 AM Bob <bob@example.org> wrote:\n> Are we on?"
    clean, quoted = clean_email_body(raw)
    assert clean == "Thanks, see you Friday."
    assert quoted.startswith("On Mon, Mar 3, 2025")
    assert "> Are we on?" in quoted


def test_clean_body_splits_on_original_message_marker():
    raw = "Approved.\r\n\r\n-----Original Message-----\r\nFrom: someone\r\nPlease approve."
    clean, quoted = clean_email_body(raw)
    assert clean == "Approved."
    assert quoted.startswith("-----Original Message-----")


def test_clean_body_moves_trailing_quotes_to_history():
    raw = "Sure thing.\n> can you send it?\n> thanks"
    clean, quoted = clean_email_body(raw)
    assert clean == "Sure thing."
    assert quoted == "> can you send it?\n> thanks"


def test_clean_body_strips_mobile_signature():
    clean, _ = clean_email_body("On my way.\n\nSent from my iPhone")
    assert clean == "On my way."


def test_clean_body_strips_dash_dash_signature():
    clean, _ = clean_email_body("Body text\n--\nJane Doe\nACME Corp")
    assert clean == "Body text"


def test_clean_body_handles_empty_and_non_string():
    assert clean_email_body("") == ("", "")
    assert clean_email_body(None) == ("", "")


def test_normalize_subject_strips_prefixes_and_tags():
    assert normalize_subject("Re: [Showtech] Work Schedule Friday") == "work schedule friday"
    assert normalize_subject("RE: Fwd: FW:  Budget   (EXTERNAL) review") == "budget review"
    assert normalize_subject("AW: SV: Hallo") == "hallo"


def test_normalize_subject_empty():
    assert normalize_subject("") == "no_subject"
    assert normalize_subject("Re: [tag]") == "no_subject"


def test_fallback_message_id_is_deterministic():
    a = generate_fallback_message_id("a@example.com", "2025-01-01", "Hi", "body")
    b = generate_fallback_message_id("a@example.com", "2025-01-01", "Hi", "body")
    c = generate_fallback_message_id("a@example.com", "2025-01-02", "Hi", "body")
    assert a == b
    assert a != c
    assert a.startswith("gen_") and a.endswith("@maildata.local")
