from fastapi.testclient import TestClient

import newsletter.reader as reader
import newsletter.review as review
from newsletter.auth import SESSION_COOKIE, create_login_token
from newsletter.config import get_settings


def _client(monkeypatch) -> TestClient:
    monkeypatch.setattr(review, "init_pool", lambda *args, **kwargs: None)
    monkeypatch.setattr(review, "start_scheduler", lambda: None)
    monkeypatch.setattr(review, "shutdown_scheduler", lambda: None)
    monkeypatch.setattr(review, "close_pools", lambda: None)
    monkeypatch.setattr(get_settings(), "session_secret", "test-secret")
    monkeypatch.setattr(get_settings(), "listmonk_list_id", None)
    monkeypatch.setattr(get_settings(), "listmonk_api_token", "")
    return TestClient(review.app)


def test_login_verify_sets_session_and_opens_account(monkeypatch) -> None:
    token = create_login_token("Reader@Example.com", "test-secret", ttl_minutes=15)
    with _client(monkeypatch) as client:
        response = client.get(f"/login/verify?token={token}", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/account"
        cookie = response.cookies.get(SESSION_COOKIE)
        assert cookie

        account = client.get("/account")
        assert account.status_code == 200
        assert "reader@example.com" in account.text


def test_login_verify_rejects_a_bad_token(monkeypatch) -> None:
    with _client(monkeypatch) as client:
        response = client.get("/login/verify?token=not-a-token")
        assert response.status_code == 400
        assert SESSION_COOKIE not in response.cookies


def test_account_requires_a_session(monkeypatch) -> None:
    with _client(monkeypatch) as client:
        response = client.get("/account", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/login"


def test_logout_clears_the_cookie(monkeypatch) -> None:
    token = create_login_token("reader@example.com", "test-secret", ttl_minutes=15)
    with _client(monkeypatch) as client:
        client.get(f"/login/verify?token={token}", follow_redirects=False)
        assert client.get("/account").status_code == 200
        response = client.post("/logout", follow_redirects=False)
        assert response.status_code == 303
        assert client.get("/account", follow_redirects=False).status_code == 303


def test_login_post_hides_whether_an_address_is_subscribed(monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "smtp_host", "smtp.example.com")
    monkeypatch.setattr(reader, "subscriber", lambda email: None)
    with _client(monkeypatch) as client:
        response = client.post("/login", data={"email": "nobody@example.com"})
        assert response.status_code == 200
        assert "If that address can receive mail" in response.text


def test_login_post_sends_a_link_to_a_subscriber(monkeypatch) -> None:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(get_settings(), "smtp_host", "smtp.example.com")
    monkeypatch.setattr(reader, "subscriber", lambda email: {"status": "enabled"})
    monkeypatch.setattr(
        reader,
        "send_login_email",
        lambda settings, *, to_email, link: sent.append((to_email, link)),
    )
    with _client(monkeypatch) as client:
        response = client.post("/login", data={"email": "reader@example.com"})
        assert response.status_code == 200
        assert "If that address can receive mail" in response.text
        assert sent and sent[0][0] == "reader@example.com"
        assert "/login/verify?token=" in sent[0][1]
