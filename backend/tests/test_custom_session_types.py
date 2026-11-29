import json

from core.database import get_db
from tests.test_profile_fields import _create_logged_in_athlete


def test_custom_session_types_persist_preserve_preferences_and_delete(client):
    """Özel seans türleri kaydedilir, workout sonrası ve login sonrası korunur, silinebilir."""
    athlete = _create_logged_in_athlete(client, "custom_sess_user", "customsess@example.com")
    headers = athlete["headers"]

    # 1. Özel seans türleri ekle
    res_add = client.put(
        "/api/user/session-types",
        json={"custom_session_types": ["  Omuz  ", "Ön Kol", "omuz", "Custom", "Diğer"]},
        headers=headers,
    )
    assert res_add.status_code == 200, res_add.text
    prefs = json.loads(res_add.json()["dashboard_preferences"])
    assert prefs["custom_session_types"] == ["Omuz", "Ön Kol"]

    # 2. Aynı isimle antrenman kaydet ve user + login yanıtında özel seans türlerinin korunduğunu doğrula
    workout_res = client.post(
        "/api/workouts",
        json={
            "date": "2026-11-26",
            "session_type": "Omuz",
            "notes": "",
            "duration_seconds": 1800,
            "entry_mode": "live",
            "exercises": [],
        },
        headers=headers,
    )
    assert workout_res.status_code == 200, workout_res.text

    me_res = client.get("/api/user", headers=headers)
    assert me_res.status_code == 200
    assert json.loads(me_res.json()["dashboard_preferences"])["custom_session_types"] == [
        "Omuz",
        "Ön Kol",
    ]

    relogin = client.post(
        "/api/auth/login",
        json={"username": athlete["username"], "password": athlete["password"]},
    )
    assert relogin.status_code == 200
    assert json.loads(relogin.json()["dashboard_preferences"])["custom_session_types"] == [
        "Omuz",
        "Ön Kol",
    ]

    # 3. Diğer dashboard_preferences alanları (pr_targets vb.) korunmalı
    pr_res = client.post(
        "/api/dashboard/preferences/pr-targets",
        json={"pr_targets": {"Bench Press": 100.0}},
        headers=headers,
    )
    assert pr_res.status_code == 200, pr_res.text
    assert pr_res.json()["dashboard_preferences"]["custom_session_types"] == ["Omuz", "Ön Kol"]
    assert pr_res.json()["dashboard_preferences"]["pr_targets"] == {"Bench Press": 100.0}

    # 4. Özel seans türlerinden birini silerken pr_targets da korunmalı
    res_del = client.put(
        "/api/user/session-types",
        json={"custom_session_types": ["Ön Kol"]},
        headers=headers,
    )
    assert res_del.status_code == 200, res_del.text
    prefs_after_del = json.loads(res_del.json()["dashboard_preferences"])
    assert prefs_after_del["custom_session_types"] == ["Ön Kol"]
    assert prefs_after_del["pr_targets"] == {"Bench Press": 100.0}

    # 5. Tamamen boşaltılabilmeli
    res_empty = client.put(
        "/api/user/session-types",
        json={"custom_session_types": []},
        headers=headers,
    )
    assert res_empty.status_code == 200, res_empty.text
    assert json.loads(res_empty.json()["dashboard_preferences"])["custom_session_types"] == []

    # Veritabanında her iki tablo da eşleşmeli
    conn = get_db()
    u_row = conn.execute(
        "SELECT dashboard_preferences FROM users WHERE id = ?", (athlete["id"],)
    ).fetchone()
    ap_row = conn.execute(
        "SELECT dashboard_preferences FROM athlete_profiles WHERE user_id = ?", (athlete["id"],)
    ).fetchone()
    conn.close()
    assert json.loads(u_row["dashboard_preferences"])["custom_session_types"] == []
    assert json.loads(ap_row["dashboard_preferences"])["custom_session_types"] == []


def test_custom_session_types_validation(client):
    """Çok fazla veya çok uzun özel seans türü reddedilir."""
    athlete = _create_logged_in_athlete(client, "custom_sess_val", "customval@example.com")
    headers = athlete["headers"]

    too_many = [f"Seans {i}" for i in range(31)]
    res_count = client.put(
        "/api/user/session-types",
        json={"custom_session_types": too_many},
        headers=headers,
    )
    assert res_count.status_code == 400

    too_long = ["A" * 49]
    res_len = client.put(
        "/api/user/session-types",
        json={"custom_session_types": too_long},
        headers=headers,
    )
    assert res_len.status_code == 400
