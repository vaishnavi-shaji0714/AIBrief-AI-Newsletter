from newsletter.auth import (
    create_login_code,
    create_session_token,
    verify_login_code,
    verify_session_token,
)


def test_session_token_round_trip() -> None:
    token = create_session_token("Reader@Example.com", "secret", ttl_days=30)
    assert verify_session_token(token, "secret", ttl_days=30) == "reader@example.com"


def test_login_code_round_trip() -> None:
    code, token = create_login_code("Reader@Example.com", "secret", ttl_minutes=10)
    assert len(code) == 6 and code.isdigit()
    assert verify_login_code(token, code, "secret", ttl_minutes=10) == "reader@example.com"


def test_login_code_is_not_a_session_token() -> None:
    _, token = create_login_code("reader@example.com", "secret", ttl_minutes=10)
    assert verify_session_token(token, "secret", ttl_days=30) is None


def test_wrong_login_code_is_rejected() -> None:
    code, token = create_login_code("reader@example.com", "secret", ttl_minutes=10)
    bad = "000000" if code != "000000" else "111111"
    assert verify_login_code(token, bad, "secret", ttl_minutes=10) is None


def test_tampered_token_is_rejected() -> None:
    token = create_session_token("reader@example.com", "secret", ttl_days=30)
    tampered = token[:-1] + ("a" if token[-1] != "a" else "b")
    assert verify_session_token(tampered, "secret", ttl_days=30) is None


def test_wrong_secret_is_rejected() -> None:
    token = create_session_token("reader@example.com", "secret", ttl_days=30)
    assert verify_session_token(token, "other", ttl_days=30) is None


def test_expired_code_is_rejected(monkeypatch) -> None:
    code, token = create_login_code("reader@example.com", "secret", ttl_minutes=10)
    monkeypatch.setattr("newsletter.auth.time.time", lambda: 2_000_000_000)
    assert verify_login_code(token, code, "secret", ttl_minutes=10) is None
