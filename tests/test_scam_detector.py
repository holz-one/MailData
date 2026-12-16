from maildata.scam_detector import heuristic_scam_score


def test_benign_email_is_not_suspicious():
    result = heuristic_scam_score("Lunch on Friday?", "Want to grab lunch at noon?", "friend@example.com")
    assert result["is_suspicious"] is False
    assert result["scam_type"] is None
    assert result["confidence"] == 0.0


def test_result_has_expected_keys():
    result = heuristic_scam_score("hello", "world")
    assert set(result) == {"is_suspicious", "scam_type", "confidence", "reason", "whitelisted_category"}
