import pytest

from maildata.parser import sanitize_email_html
from maildata.security import inspect_email_links, inspect_url


def test_inspect_url_plain_https_is_safe():
    result = inspect_url("https://www.example.com/page")
    assert result["is_safe"] is True
    assert result["risk_level"] == "LOW"
    assert result["host"] == "www.example.com"


@pytest.mark.parametrize("url", ["javascript:alert(1)", "vbscript:msgbox", "data:text/html,hi", "file:///etc/passwd"])
def test_inspect_url_blocks_dangerous_schemes(url):
    result = inspect_url(url)
    assert result["is_safe"] is False
    assert result["risk_level"] == "HIGH"


def test_inspect_url_empty_is_high_risk():
    assert inspect_url("")["risk_level"] == "HIGH"


def test_inspect_url_mailto_is_safe():
    result = inspect_url("mailto:someone@example.com")
    assert result["is_safe"] is True


def test_inspect_url_direct_ip_is_high_risk():
    result = inspect_url("http://185.220.101.5/login")
    assert result["risk_level"] == "HIGH"
    assert any("Direct IP" in w for w in result["warnings"])


def test_inspect_url_punycode_is_high_risk():
    result = inspect_url("https://xn--pypal-4ve.com/")
    assert result["risk_level"] == "HIGH"
    assert any("Punycode" in w for w in result["warnings"])


def test_inspect_url_burner_tld_is_medium_risk():
    result = inspect_url("https://free-prizes.xyz/claim")
    assert result["risk_level"] == "MEDIUM"
    assert result["is_safe"] is False


def test_inspect_url_shortener_is_medium_risk():
    result = inspect_url("https://bit.ly/abc123")
    assert result["risk_level"] == "MEDIUM"
    assert any("Shortened" in w for w in result["warnings"])


def test_inspect_url_anchor_mismatch_is_high_risk():
    result = inspect_url("https://evil-phish.example.net/signin", anchor_text="https://paypal.com/signin")
    assert result["risk_level"] == "HIGH"
    assert any("Mismatch" in w for w in result["warnings"])


def test_inspect_url_matching_anchor_subdomain_is_safe():
    result = inspect_url("https://www.paypal.com/signin", anchor_text="paypal.com")
    assert result["is_safe"] is True


def test_inspect_email_links_dedupes_and_skips_fragments():
    html = (
        '<a href="https://example.com">one</a>'
        '<a href="https://example.com">dup</a>'
        '<a href="#top">anchor</a>'
        '<a href="http://10.0.0.1/">ip</a>'
    )
    results = inspect_email_links(html)
    assert [r["url"] for r in results] == ["https://example.com", "http://10.0.0.1/"]


def test_sanitize_removes_scripts_handlers_and_js_links():
    html = (
        '<div onclick="steal()">Hi<script>alert(1)</script></div>'
        '<iframe src="https://evil.example"></iframe>'
        '<form action="https://evil.example"><input name="pw"></form>'
        '<a href="javascript:alert(1)">click</a>'
    )
    out, _ = sanitize_email_html(html)
    lowered = out.lower()
    assert "<script" not in lowered
    assert "onclick" not in lowered
    assert "<iframe" not in lowered
    assert "<form" not in lowered
    assert "javascript:" not in lowered


def test_sanitize_strips_css_imports_and_expressions():
    html = '<style>@import url(https://evil.example/x.css); p { width: expression(alert(1)); }</style><p>x</p>'
    out, _ = sanitize_email_html(html)
    assert "@import" not in out
    assert "expression(" not in out


def test_sanitize_blocks_remote_images_by_default():
    html = '<img src="https://tracker.example/pixel.gif"><img src="cid:logo">'
    out, meta = sanitize_email_html(html)
    assert meta["remote_images_count"] == 1
    assert meta["has_remote_images"] is True
    assert 'data-blocked-src="https://tracker.example/pixel.gif"' in out
    assert 'src="cid:logo"' in out


def test_sanitize_allows_remote_images_when_requested():
    html = '<img src="https://tracker.example/pixel.gif">'
    out, meta = sanitize_email_html(html, allow_remote_images=True)
    assert meta["remote_images_count"] == 1
    assert 'src="https://tracker.example/pixel.gif"' in out
    assert "data-blocked-src" not in out


def test_sanitize_routes_links_through_link_gate_and_flags_suspicious():
    html = '<a href="https://example.com/">ok</a><a href="https://login.example.xyz/">paypal.com</a>'
    out, meta = sanitize_email_html(html)
    assert meta["total_links"] == 2
    assert len(meta["suspicious_links"]) == 1
    assert "/security/link-gate?url=https%3A%2F%2Fexample.com%2F" in out
    assert 'rel="noopener noreferrer nofollow"' in out


def test_sanitize_without_link_gate_keeps_original_href():
    out, _ = sanitize_email_html('<a href="https://example.com/">ok</a>', enable_link_gate=False)
    assert 'href="https://example.com/"' in out
