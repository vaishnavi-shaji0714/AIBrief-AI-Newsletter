from newsletter.urls import normalize_url


def test_normalize_url_removes_fragment_and_trailing_slash() -> None:
    assert normalize_url("HTTPS://Example.com/Path/#section") == "https://example.com/Path"


def test_normalize_url_keeps_query() -> None:
    assert normalize_url("https://example.com/a?b=1") == "https://example.com/a?b=1"


def test_normalize_url_preserves_root() -> None:
    assert normalize_url("https://example.com") == "https://example.com/"


def test_normalize_url_returns_invalid_input_trimmed() -> None:
    assert normalize_url("  not-a-url  ") == "not-a-url"
