"""AI Koç kalıcı hafıza ve Kişisel Zeka ayarları uçtan uca HTTP API testleri."""


def _register_other_user(client) -> dict:
    username = "other_memory_user"
    password = "OtherPassword123!"
    reg_res = client.post(
        "/api/auth/register",
        json={
            "username": username,
            "password": password,
            "email": "other_mem@example.com",
        },
    )
    if reg_res.status_code == 200:
        data = reg_res.json()
        if data.get("token") and data.get("test_code"):
            client.post(
                "/api/auth/register/confirm",
                json={"token": data["token"], "code": data["test_code"]},
            )
    login_res = client.post("/api/auth/login", json={"username": username, "password": password})
    token = login_res.json()["token"]
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def test_ai_memory_settings_crud_sync_conflict_and_isolation(client, auth_headers):
    # 1. Başlangıçta hafıza açık, liste boş olmalı; anlatım dili sade, tavır destekleyici olmalı
    init_res = client.get("/api/expert-data/ai-memory", headers=auth_headers)
    assert init_res.status_code == 200
    init_data = init_res.json()
    assert init_data["settings"]["memory_enabled"] is True
    assert init_data["settings"]["personal_profile_notes"] == ""
    assert init_data["settings"]["coach_instructions"] == ""
    assert init_data["settings"]["explanation_level"] == "simple"
    assert init_data["settings"]["coach_tone"] == "supportive"
    assert init_data["settings"]["analysis_range"] == "3months"
    assert init_data["settings"]["include_health"] is True
    assert init_data["settings"]["include_nutrition"] is True
    assert init_data["settings"]["athlete_profile"] == {
        "training_time": "",
        "session_duration": "",
        "sleep_tempo": "",
        "training_styles": [],
    }
    assert init_data["memories"] == []

    # 2. Kişisel profil notu, özel koç talimatları, koç üslubu, veri/aralık tercihleri ve sporcu kartını kaydet
    put_res = client.put(
        "/api/expert-data/ai-memory/settings",
        headers=auth_headers,
        json={
            "memory_enabled": True,
            "personal_profile_notes": "Sabah 07:00 antrenman, maksimum 55 dk.",
            "coach_instructions": "Önce kısa özet ver sonra tablo çıkar.",
            "explanation_level": "balanced",
            "coach_tone": "disciplined",
            "analysis_range": "yearly",
            "include_health": False,
            "include_nutrition": False,
            "athlete_profile": {
                "training_time": "Sabah",
                "session_duration": "60 dk",
                "sleep_tempo": "Düzenli (7-9 sa)",
                "training_styles": ["Dengeli (8-12)", "Serbest Ağırlık"],
            },
        },
    )
    assert put_res.status_code == 200
    saved_settings = put_res.json()["settings"]
    assert saved_settings["personal_profile_notes"] == "Sabah 07:00 antrenman, maksimum 55 dk."
    assert saved_settings["coach_instructions"] == "Önce kısa özet ver sonra tablo çıkar."
    assert saved_settings["explanation_level"] == "balanced"
    assert saved_settings["coach_tone"] == "disciplined"
    assert saved_settings["analysis_range"] == "yearly"
    assert saved_settings["include_health"] is False
    assert saved_settings["include_nutrition"] is False
    assert saved_settings["athlete_profile"]["training_time"] == "Sabah"
    assert saved_settings["athlete_profile"]["training_styles"] == ["Dengeli (8-12)", "Serbest Ağırlık"]

    # Sonraki GET isteğinde kalıcı olarak korunmalı
    get_after_put = client.get("/api/expert-data/ai-memory", headers=auth_headers).json()["settings"]
    assert get_after_put["explanation_level"] == "balanced"
    assert get_after_put["coach_tone"] == "disciplined"
    assert get_after_put["analysis_range"] == "yearly"
    assert get_after_put["include_health"] is False
    assert get_after_put["include_nutrition"] is False
    assert get_after_put["athlete_profile"]["session_duration"] == "60 dk"

    # 3. Manuel hafıza kaydı ekle ve düzenle
    create_res = client.post(
        "/api/expert-data/ai-memory/items",
        headers=auth_headers,
        json={
            "category": "preference",
            "muscle_group": "Yan Omuz",
            "summary": "Cable Lateral Raise tercih edilir.",
        },
    )
    assert create_res.status_code == 200
    manual_mem = create_res.json()["memory"]
    assert manual_mem["source"] == "manual"
    assert manual_mem["category"] == "preference"

    patch_res = client.patch(
        f"/api/expert-data/ai-memory/items/{manual_mem['id']}",
        headers=auth_headers,
        json={"summary": "Cable Lateral Raise tek kol 12-15 tekrar tercih edilir."},
    )
    assert patch_res.status_code == 200
    assert "tek kol" in patch_res.json()["memory"]["summary"]

    # 4. Otomatik sync: 50 kg -> 30 kg form sıfırlama ekle
    sync1 = client.post(
        "/api/expert-data/ai-memory/sync",
        headers=auth_headers,
        json={
            "session_id": "chat-sync-1",
            "operations": [
                {
                    "action": "upsert",
                    "category": "form_reset",
                    "exercise_name": "Lat Pulldown",
                    "muscle_group": "Sırt",
                    "effective_from": "2026-12-07",
                    "summary": "Form düzeltildi: 50 kg yerine kontrollü 30 kg baz alındı.",
                }
            ],
        },
    )
    assert sync1.status_code == 200
    s1_data = sync1.json()
    assert len(s1_data["applied"]) == 1
    assert s1_data["applied"][0]["action"] == "created"
    reset_id = s1_data["applied"][0]["memory"]["id"]

    # 5. Çakışma testi: Aynı hareket + form_reset tekrar gelirse yeni satır açmayıp güncellemeli
    sync2 = client.post(
        "/api/expert-data/ai-memory/sync",
        headers=auth_headers,
        json={
            "session_id": "chat-sync-2",
            "operations": [
                {
                    "action": "upsert",
                    "category": "form_reset",
                    "exercise_name": "lat pulldown",
                    "muscle_group": "Sırt",
                    "effective_from": "2026-12-08",
                    "summary": "Güncel baz: temiz formla 35 kg'a çıkıldı.",
                }
            ],
        },
    )
    assert sync2.status_code == 200
    s2_data = sync2.json()
    assert len(s2_data["applied"]) == 1
    assert s2_data["applied"][0]["action"] == "updated"
    assert s2_data["applied"][0]["memory"]["id"] == reset_id
    assert len(s2_data["memories"]) == 2

    # 6. Kullanıcı izolasyonu (başka kullanıcı bu hafızaya erişemez)
    other_headers = _register_other_user(client)
    assert client.patch(
        f"/api/expert-data/ai-memory/items/{reset_id}",
        headers=other_headers,
        json={"summary": "Hack"},
    ).status_code == 404
    assert client.delete(
        f"/api/expert-data/ai-memory/items/{reset_id}",
        headers=other_headers,
    ).status_code == 404

    # 7. Hafıza kapatılınca sync otomatik işlem uygulamamalı
    disable_res = client.put(
        "/api/expert-data/ai-memory/settings",
        headers=auth_headers,
        json={"memory_enabled": False},
    )
    assert disable_res.status_code == 200
    assert disable_res.json()["settings"]["memory_enabled"] is False

    sync_disabled = client.post(
        "/api/expert-data/ai-memory/sync",
        headers=auth_headers,
        json={
            "operations": [
                {"action": "upsert", "category": "preference", "summary": "Eklenmemeli"}
            ]
        },
    )
    assert sync_disabled.status_code == 200
    assert sync_disabled.json()["applied"] == []

    # 8. Hafızayı tekrar aç ve archive + single delete + clear all test et
    client.put(
        "/api/expert-data/ai-memory/settings",
        headers=auth_headers,
        json={"memory_enabled": True},
    )
    archive_res = client.post(
        "/api/expert-data/ai-memory/sync",
        headers=auth_headers,
        json={"operations": [{"action": "archive", "target_id": reset_id}]},
    )
    assert archive_res.status_code == 200
    assert archive_res.json()["applied"][0]["action"] == "archived"
    assert len(archive_res.json()["memories"]) == 1

    del_one = client.delete(f"/api/expert-data/ai-memory/items/{manual_mem['id']}", headers=auth_headers)
    assert del_one.status_code == 200

    clear_res = client.delete("/api/expert-data/ai-memory/items", headers=auth_headers)
    assert clear_res.status_code == 200
    after_clear = client.get("/api/expert-data/ai-memory", headers=auth_headers).json()["memories"]
    assert after_clear == []
