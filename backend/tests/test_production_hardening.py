"""Production hardening, refresh token, privacy, OTP redaction ve AI Koç proxy testleri."""
import logging
import os
from datetime import datetime, timezone

import httpx
import pytest

from core import database, email as email_mod, security
from core.config import LOGIN_RATE_LIMIT_MAX
from core.security import AuthRateLimitMiddleware, _create_access_token, _create_refresh_token
from routers import ai_coach


def _extract_bearer_token(headers: dict) -> str:
    return headers["Authorization"].replace("Bearer ", "").strip()


def test_security_headers_middleware_defaults_and_hsts(client, monkeypatch):
    monkeypatch.setattr(security, "ENABLE_HSTS", False)
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.headers.get("X-Content-Type-Options") == "nosniff"
    assert res.headers.get("X-Frame-Options") == "DENY"
    assert res.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert "camera=()" in res.headers.get("Permissions-Policy", "")
    assert "Strict-Transport-Security" not in res.headers

    monkeypatch.setattr(security, "ENABLE_HSTS", True)
    res_hsts = client.get("/api/health")
    assert res_hsts.status_code == 200
    assert (
        res_hsts.headers.get("Strict-Transport-Security")
        == "max-age=31536000; includeSubDomains"
    )


def test_privacy_policy_page_returns_turkish_html(client):
    res = client.get("/privacy")
    assert res.status_code == 200
    assert "text/html" in res.headers.get("content-type", "")
    body = res.text
    assert "Gizlilik Politikası" in body
    assert "Neon PostgreSQL" in body
    assert "AI Koç" in body
    assert "Hesabı Sil" in body
    assert "beslenme" in body.lower()


def test_login_and_refresh_token_lifecycle(client, auth_headers, admin_headers):
    # Admin login refresh_token döndürmeli
    admin_login = client.post(
        "/api/auth/login",
        json={
            "username": os.environ["ADMIN_USERNAME"],
            "password": os.environ["ADMIN_PASSWORD"],
        },
    )
    assert admin_login.status_code == 200
    assert admin_login.json().get("token")
    assert admin_login.json().get("refresh_token")

    # Normal kullanıcı login refresh_token döndürmeli
    athlete_login = client.post(
        "/api/auth/login",
        json={"username": "testathlete", "password": "AthletePassword123!"},
    )
    assert athlete_login.status_code == 200
    access_token = athlete_login.json()["token"]
    refresh_token = athlete_login.json()["refresh_token"]
    assert access_token and refresh_token

    # Geçerli refresh_token yeni token çifti üretmeli
    refresh_res = client.post("/api/auth/refresh", json={"refresh_token": refresh_token})
    assert refresh_res.status_code == 200
    refresh_data = refresh_res.json()
    assert refresh_data.get("token")
    assert refresh_data.get("refresh_token")

    # Yeni access token korumalı uç noktada çalışmalı
    me_res = client.get(
        "/api/user",
        headers={"Authorization": f"Bearer {refresh_data['token']}"},
    )
    assert me_res.status_code == 200

    # Access token refresh endpoint'inde reddedilmeli
    bad_with_access = client.post("/api/auth/refresh", json={"refresh_token": access_token})
    assert bad_with_access.status_code == 401

    # Geçersiz token reddedilmeli
    bad_invalid = client.post("/api/auth/refresh", json={"refresh_token": "not-a-valid-jwt"})
    assert bad_invalid.status_code == 401

    # Refresh token erişim endpoint'inde reddedilmeli
    access_with_refresh = client.get(
        "/api/user",
        headers={"Authorization": f"Bearer {refresh_token}"},
    )
    assert access_with_refresh.status_code == 401

    # Yardımcı doğrulama: doğrudan _decode_token da refresh token'ı reddetmeli
    with pytest.raises(Exception) as exc_info:
        security._decode_token(_create_refresh_token("testathlete", is_admin=False, user_id=2))
    assert getattr(exc_info.value, "status_code", None) == 401

    # _decode_refresh_token access token'ı reddetmeli
    with pytest.raises(Exception) as exc_info_2:
        security._decode_refresh_token(_create_access_token("testathlete", is_admin=False, user_id=2))
    assert getattr(exc_info_2.value, "status_code", None) == 401


def test_production_otp_redaction_and_smtp_fail_closed(monkeypatch, caplog):
    secret_code = "482917"

    # Production + SMTP eksik -> kod loglanmaz ve False döner (fail closed)
    monkeypatch.setattr(email_mod, "APP_ENV", "production")
    monkeypatch.setattr(email_mod, "SMTP_USER", "")
    monkeypatch.setattr(email_mod, "SMTP_PASS", "")

    with caplog.at_level(logging.INFO, logger="hypertrophy-x"):
        caplog.clear()
        sent = email_mod.send_security_code_email(
            "athlete@example.com", "testathlete", secret_code, action_type="registration"
        )
    assert sent is False
    assert secret_code not in caplog.text
    assert "testathlete" in caplog.text

    # Development/test + SMTP eksik -> kod loglanır ve True döner
    monkeypatch.setattr(email_mod, "APP_ENV", "development")
    with caplog.at_level(logging.INFO, logger="hypertrophy-x"):
        caplog.clear()
        sent_dev = email_mod.send_security_code_email(
            "athlete@example.com", "testathlete", secret_code, action_type="registration"
        )
    assert sent_dev is True
    assert secret_code in caplog.text


def test_auth_rate_limit_on_new_protected_paths(client):
    expected_paths = {
        "/api/auth/register/confirm",
        "/api/auth/reset-password",
        "/api/auth/change-password",
        "/api/auth/refresh",
        "/api/user/delete-account/request",
    }
    assert expected_paths.issubset(AuthRateLimitMiddleware.protected_paths)

    for path, payload in (
        ("/api/auth/register/confirm", {"token": "invalid", "code": "000000"}),
        ("/api/auth/reset-password", {"verified_token": "invalid", "new_password": "newpassword123"}),
    ):
        headers = {"X-Forwarded-For": f"198.51.100.{abs(hash(path)) % 200 + 1}"}
        key = f"{path}:{headers['X-Forwarded-For']}"
        try:
            with AuthRateLimitMiddleware._lock:
                AuthRateLimitMiddleware._attempts.pop(key, None)

            for _ in range(LOGIN_RATE_LIMIT_MAX):
                res = client.post(path, json=payload, headers=headers)
                assert res.status_code != 429

            blocked = client.post(path, json=payload, headers=headers)
            assert blocked.status_code == 429
            assert "Retry-After" in blocked.headers
        finally:
            with AuthRateLimitMiddleware._lock:
                AuthRateLimitMiddleware._attempts.pop(key, None)


class _FakeStreamResponse:
    def __init__(self, status_code: int, chunks: list[bytes], body: bytes = b""):
        self.status_code = status_code
        self._chunks = chunks
        self._body = body
        self.closed = False

    async def aread(self) -> bytes:
        return self._body

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk


class _FakeStreamContext:
    def __init__(self, response: _FakeStreamResponse):
        self._response = response
        self.exited = False

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, exc_type, exc, tb):
        self.exited = True
        self._response.closed = True
        return False


class _FakeAsyncClient:
    def __init__(self, response: _FakeStreamResponse):
        self._response = response
        self.ctx = None
        self.closed = False
        self.last_url = None
        self.last_json = None

    def stream(self, method: str, url: str, **kwargs):
        assert method == "POST"
        self.last_url = url
        self.last_json = kwargs.get("json")
        self.ctx = _FakeStreamContext(self._response)
        return self.ctx

    async def aclose(self):
        self.closed = True


def _reset_daily_usage_for_user(client, auth_headers):
    me = client.get("/api/user", headers=auth_headers).json()
    uid = int(me["id"])
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    conn = database.get_db()
    conn.execute("DELETE FROM ai_coach_daily_usage WHERE user_id = ? AND usage_date = ?", (uid, today))
    conn.commit()
    conn.close()
    return uid


def test_ai_coach_status_and_stream_flow(client, auth_headers, monkeypatch, caplog):
    _reset_daily_usage_for_user(client, auth_headers)

    # 1) API key yokken proxy_enabled=False ve /stream -> 503
    monkeypatch.setattr(ai_coach, "GEMINI_API_KEY", "")
    monkeypatch.setattr(ai_coach, "AI_COACH_GEMINI_MODEL", "gemini-2.5-flash-lite")
    monkeypatch.setattr(ai_coach, "AI_COACH_DAILY_LIMIT", 2)

    st = client.get("/api/ai/coach/status", headers=auth_headers)
    assert st.status_code == 200
    assert st.json() == {
        "proxy_enabled": False,
        "provider": "gemini",
        "model": "gemini-2.5-flash-lite",
        "daily_limit": 2,
        "used_today": 0,
        "remaining_today": 2,
    }

    res_503 = client.post(
        "/api/ai/coach/stream",
        headers=auth_headers,
        json={"system_prompt": "Sen bir koçsun", "messages": [{"role": "user", "content": "Merhaba"}]},
    )
    assert res_503.status_code == 503

    # 2) API key + mocked SSE stream -> 200, SSE aktarılır, kota artar
    fake_secret = "AIzaSySecretKeyShouldNeverLeak12345"
    monkeypatch.setattr(ai_coach, "GEMINI_API_KEY", fake_secret)

    sse_chunks = [
        b'data: {"candidates":[{"content":{"parts":[{"text":"Merhaba"}]}}]}\n\n',
        b'data: {"candidates":[{"content":{"parts":[{"text":" sporcu!"}]}}]}\n\n',
    ]
    fake_resp = _FakeStreamResponse(status_code=200, chunks=sse_chunks)
    fake_client = _FakeAsyncClient(fake_resp)
    monkeypatch.setattr(ai_coach, "_create_http_client", lambda: fake_client)

    res_ok = client.post(
        "/api/ai/coach/stream",
        headers=auth_headers,
        json={
            "system_prompt": "Uzman koç",
            "messages": [
                {"role": "user", "content": "Bench press platoyu nasıl kırarım?"},
                {"role": "assistant", "content": "Hacmi kademeli artır."},
                {"role": "user", "content": "RIR kaç olsun?"},
            ],
        },
    )
    assert res_ok.status_code == 200
    assert "text/event-stream" in res_ok.headers.get("content-type", "")
    assert res_ok.headers.get("X-Accel-Buffering") == "no"
    assert "no-cache" in res_ok.headers.get("Cache-Control", "")
    assert b"Merhaba" in res_ok.content
    assert b"sporcu!" in res_ok.content
    assert fake_client.ctx is not None and fake_client.ctx.exited is True
    assert fake_client.closed is True
    assert fake_client.last_json["systemInstruction"]["parts"][0]["text"] == "Uzman koç"
    assert fake_client.last_json["contents"][1]["role"] == "model"

    st_after = client.get("/api/ai/coach/status", headers=auth_headers).json()
    assert st_after["proxy_enabled"] is True
    assert st_after["used_today"] == 1
    assert st_after["remaining_today"] == 1

    # 3) Upstream 403 hata durumunda API anahtarı asla sızmamalı
    err_resp = _FakeStreamResponse(
        status_code=403,
        chunks=[],
        body=f"Invalid key {fake_secret}".encode("utf-8"),
    )
    err_client = _FakeAsyncClient(err_resp)
    monkeypatch.setattr(ai_coach, "_create_http_client", lambda: err_client)

    with caplog.at_level(logging.ERROR, logger="hypertrophy-x"):
        caplog.clear()
        res_err = client.post(
            "/api/ai/coach/stream",
            headers=auth_headers,
            json={"system_prompt": "", "messages": [{"role": "user", "content": "Test"}]},
        )
    assert res_err.status_code == 502
    assert fake_secret not in res_err.text
    assert fake_secret not in caplog.text
    assert err_client.closed is True

    # 4) Limite ulaşan kullanıcı 429 almalı
    monkeypatch.setattr(ai_coach, "AI_COACH_DAILY_LIMIT", 1)
    res_429 = client.post(
        "/api/ai/coach/stream",
        headers=auth_headers,
        json={"system_prompt": "", "messages": [{"role": "user", "content": "İkinci mesaj"}]},
    )
    assert res_429.status_code == 429
    assert "limitine" in res_429.json()["detail"].lower()

    # Yetkisiz erişim engellenmeli
    unauth = client.get("/api/ai/coach/status")
    assert unauth.status_code == 401


def test_ai_coach_stream_falls_back_on_404_model(client, auth_headers, monkeypatch):
    _reset_daily_usage_for_user(client, auth_headers)
    monkeypatch.setattr(ai_coach, "GEMINI_API_KEY", "AIzaSyFallbackTestKey000000")
    monkeypatch.setattr(ai_coach, "AI_COACH_GEMINI_MODEL", "gemini-missing-model")
    monkeypatch.setattr(ai_coach, "AI_COACH_DAILY_LIMIT", 5)

    clients = [
        _FakeAsyncClient(_FakeStreamResponse(status_code=404, chunks=[], body=b'{"error":{"status":"NOT_FOUND","message":"Model not found"}}')),
        _FakeAsyncClient(_FakeStreamResponse(status_code=200, chunks=[b'data: {"candidates":[{"content":{"parts":[{"text":"Yedek ok"}]}}]}\n\n'])),
    ]
    call_idx = {"i": 0}

    def _factory():
        idx = call_idx["i"]
        call_idx["i"] += 1
        return clients[idx]

    monkeypatch.setattr(ai_coach, "_create_http_client", _factory)

    res = client.post(
        "/api/ai/coach/stream",
        headers=auth_headers,
        json={"system_prompt": "", "messages": [{"role": "user", "content": "Merhaba"}]},
    )
    assert res.status_code == 200
    assert b"Yedek ok" in res.content
    assert call_idx["i"] == 2
    assert clients[0].closed is True
    assert clients[1].closed is True
    assert "gemini-missing-model" in (clients[0].last_url or "")
    assert "gemini-3.5-flash-lite" in (clients[1].last_url or "")

    st_after = client.get("/api/ai/coach/status", headers=auth_headers).json()
    assert st_after["used_today"] == 1


def test_ai_coach_stream_maps_api_key_invalid_400_to_502_without_leaking_key(client, auth_headers, monkeypatch, caplog):
    _reset_daily_usage_for_user(client, auth_headers)
    fake_secret = "AIzaSyInvalidKeySecret999999"
    monkeypatch.setattr(ai_coach, "GEMINI_API_KEY", fake_secret)
    monkeypatch.setattr(ai_coach, "AI_COACH_GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setattr(ai_coach, "AI_COACH_DAILY_LIMIT", 5)

    body = (
        f'{{"error":{{"code":400,"message":"API key not valid. Please pass a valid API key. ({fake_secret})",'
        f'"status":"INVALID_ARGUMENT","details":[{{"reason":"API_KEY_INVALID"}}]}}}}'
    ).encode("utf-8")
    err_client = _FakeAsyncClient(_FakeStreamResponse(status_code=400, chunks=[], body=body))
    monkeypatch.setattr(ai_coach, "_create_http_client", lambda: err_client)

    with caplog.at_level(logging.ERROR, logger="hypertrophy-x"):
        caplog.clear()
        res = client.post(
            "/api/ai/coach/stream",
            headers=auth_headers,
            json={"system_prompt": "", "messages": [{"role": "user", "content": "Test"}]},
        )
    assert res.status_code == 502
    assert "API anahtarı geçersiz" in res.json()["detail"]
    assert fake_secret not in res.text
    assert fake_secret not in caplog.text
    assert err_client.closed is True


def test_ai_coach_stream_maps_402_prepay_to_502_without_leaking_key(client, auth_headers, monkeypatch, caplog):
    _reset_daily_usage_for_user(client, auth_headers)
    fake_secret = "AIzaSyPrepayKeySecret888888"
    monkeypatch.setattr(ai_coach, "GEMINI_API_KEY", fake_secret)
    monkeypatch.setattr(ai_coach, "AI_COACH_GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setattr(ai_coach, "AI_COACH_DAILY_LIMIT", 5)

    body = (
        f'{{"error":{{"code":402,"message":"Your prepayment credits are depleted. ({fake_secret})",'
        f'"status":"RESOURCE_EXHAUSTED"}}}}'
    ).encode("utf-8")
    err_client = _FakeAsyncClient(_FakeStreamResponse(status_code=402, chunks=[], body=body))
    monkeypatch.setattr(ai_coach, "_create_http_client", lambda: err_client)

    with caplog.at_level(logging.ERROR, logger="hypertrophy-x"):
        caplog.clear()
        res = client.post(
            "/api/ai/coach/stream",
            headers=auth_headers,
            json={"system_prompt": "", "messages": [{"role": "user", "content": "Test"}]},
        )
    assert res.status_code == 502
    assert "HTTP 402" in res.json()["detail"]
    assert fake_secret not in res.text
    assert fake_secret not in caplog.text
    assert err_client.closed is True


def test_user_profile_dashboard_preferences_validation(client, auth_headers):
    import json

    # Geçerli JSON dict kaydedilmeli
    prefs_payload = json.dumps(
        {
            "notification_prefs": {
                "monthlyReport": True,
                "emailNotifications": False,
            }
        }
    )
    ok_res = client.post(
        "/api/user",
        headers=auth_headers,
        json={"dashboard_preferences": prefs_payload},
    )
    assert ok_res.status_code == 200
    saved = json.loads(ok_res.json().get("dashboard_preferences") or "{}")
    assert saved["notification_prefs"] == {
        "monthlyReport": True,
        "emailNotifications": False,
    }

    # Geçersiz JSON reddedilmeli (400)
    bad_json = client.post(
        "/api/user",
        headers=auth_headers,
        json={"dashboard_preferences": "{not-json"},
    )
    assert bad_json.status_code == 400

    # JSON array (dict olmayan) reddedilmeli (400)
    non_dict = client.post(
        "/api/user",
        headers=auth_headers,
        json={"dashboard_preferences": "[1, 2, 3]"},
    )
    assert non_dict.status_code == 400

    # 32KB üzeri payload reddedilmeli (400)
    oversized = json.dumps({"pad": "x" * (33 * 1024)})
    too_big = client.post(
        "/api/user",
        headers=auth_headers,
        json={"dashboard_preferences": oversized},
    )
    assert too_big.status_code == 400

