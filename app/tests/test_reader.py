from fastapi.testclient import TestClient

import newsletter.reader as reader
import newsletter.review as review
import newsletter.signup as signup
from newsletter.auth import SESSION_COOKIE, create_login_code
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


def test_login_code_sets_session_and_opens_account(monkeypatch) -> None:
    code, token = create_login_code("Reader@Example.com", "test-secret", ttl_minutes=10)
    with _client(monkeypatch) as client:
        response = client.post(
            "/login/code",
            data={"token": token, "code": code, "email": "reader@example.com"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/account"
        cookie = response.cookies.get(SESSION_COOKIE)
        assert cookie

        account = client.get("/account")
        assert account.status_code == 200
        assert "reader@example.com" in account.text


def test_login_code_rejects_a_bad_code(monkeypatch) -> None:
    code, token = create_login_code("reader@example.com", "test-secret", ttl_minutes=10)
    bad = "000000" if code != "000000" else "111111"
    with _client(monkeypatch) as client:
        response = client.post(
            "/login/code",
            data={"token": token, "code": bad, "email": "reader@example.com"},
        )
        assert response.status_code == 400
        assert SESSION_COOKIE not in response.cookies


def test_account_requires_a_session(monkeypatch) -> None:
    with _client(monkeypatch) as client:
        response = client.get("/account", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/login"


def test_unsubscribed_account_offers_double_optin_resubscription(monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "listmonk_list_id", 1)
    monkeypatch.setattr(
        reader,
        "subscriber",
        lambda email: {
            "status": "disabled",
            "lists": [
                {"id": 1, "subscription_status": "confirmed"}
            ],
        },
    )
    code, token = create_login_code("reader@example.com", "test-secret", ttl_minutes=10)
    with _client(monkeypatch) as client:
        client.post(
            "/login/code",
            data={"token": token, "code": code, "email": "reader@example.com"},
            follow_redirects=False,
        )

        response = client.get("/account")

    assert response.status_code == 200
    assert "Unsubscribed" in response.text
    assert "Subscribe again" in response.text
    assert "fresh confirmation link" in response.text


def test_account_unsubscribe_uses_authenticated_website_action(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(
        reader,
        "unsubscribe",
        lambda email: calls.append(email) or True,
    )
    code, token = create_login_code("reader@example.com", "test-secret", ttl_minutes=10)
    with _client(monkeypatch) as client:
        client.post(
            "/login/code",
            data={"token": token, "code": code, "email": "reader@example.com"},
            follow_redirects=False,
        )

        response = client.post("/account/unsubscribe", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/account?notice=unsubscribed"
    assert calls == ["reader@example.com"]


def test_logout_clears_the_cookie(monkeypatch) -> None:
    code, token = create_login_code("reader@example.com", "test-secret", ttl_minutes=10)
    with _client(monkeypatch) as client:
        client.post(
            "/login/code",
            data={"token": token, "code": code, "email": "reader@example.com"},
            follow_redirects=False,
        )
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
        assert "We sent a six-digit code" in response.text


def test_login_post_sends_a_code_to_a_subscriber(monkeypatch) -> None:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(get_settings(), "smtp_host", "smtp.example.com")
    monkeypatch.setattr(reader, "subscriber", lambda email: {"status": "enabled"})
    monkeypatch.setattr(
        reader,
        "send_login_code",
        lambda settings, *, to_email, code: sent.append((to_email, code)),
    )
    with _client(monkeypatch) as client:
        response = client.post("/login", data={"email": "reader@example.com"})
        assert response.status_code == 200
        assert "We sent a six-digit code" in response.text
        assert sent and sent[0][0] == "reader@example.com"
        assert len(sent[0][1]) == 6 and sent[0][1].isdigit()
        assert 'name="token"' in response.text


def test_login_post_reports_lookup_failure_without_leaking_address(
    monkeypatch, caplog
) -> None:
    monkeypatch.setattr(get_settings(), "smtp_host", "smtp.example.com")
    monkeypatch.setattr(
        reader,
        "subscriber",
        lambda email: (_ for _ in ()).throw(
            signup.SignupUnavailable("Subscriber lookup failed.")
        ),
    )
    with _client(monkeypatch) as client:
        response = client.post("/login", data={"email": "reader@example.com"})

    assert response.status_code == 503
    assert "Sign-in is temporarily unavailable" in response.text
    assert "reader@example.com" not in caplog.text
