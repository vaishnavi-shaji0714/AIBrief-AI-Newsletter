from newsletter.auth import (
    create_login_token,
    create_session_token,
    verify_login_token,
    verify_session_token,
)


def test_session_token_round_trip() -> None:
    token = create_session_token("Reader@Example.com", "secret", ttl_days=30)
    assert verify_session_token(token, "secret", ttl_days=30) == "reader@example.com"


def test_login_token_is_not_a_session_token() -> None:
    token = create_login_token("reader@example.com", "secret", ttl_minutes=15)
    assert verify_session_token(token, "secret", ttl_days=30) is None


def test_tampered_token_is_rejected() -> None:
    token = create_session_token("reader@example.com", "secret", ttl_days=30)
    tampered = token[:-1] + ("a" if token[-1] != "a" else "b")
    assert verify_session_token(tampered, "secret", ttl_days=30) is None


def test_wrong_secret_is_rejected() -> None:
    token = create_session_token("reader@example.com", "secret", ttl_days=30)
    assert verify_session_token(token, "other", ttl_days=30) is None


def test_expired_token_is_rejected(monkeypatch) -> None:
    token = create_login_token("reader@example.com", "secret", ttl_minutes=15)
    monkeypatch.setattr("newsletter.auth.time.time", lambda: 2_000_000_000)
    assert verify_login_token(token, "secret", ttl_minutes=15) is None
