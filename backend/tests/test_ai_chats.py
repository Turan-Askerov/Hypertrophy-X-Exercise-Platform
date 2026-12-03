"""AI Koç sohbet geçmişi (2 tablolu) uçtan uca HTTP API testleri."""
from core.database import get_db


def _register_second_user(client) -> dict:
    username = "other_athlete_ai"
    password = "OtherPassword123!"
    reg_res = client.post(
        "/api/auth/register",
        json={
            "username": username,
            "password": password,
            "email": "other_ai@example.com",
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


def test_ai_chat_full_lifecycle_no_duplication_and_rename_preserved(client, auth_headers):
    # 1. Başlangıçta sohbet listesi boş olmalı
    res_init = client.get("/api/expert-data/ai-chats", headers=auth_headers)
    assert res_init.status_code == 200
    assert res_init.json()["sessions"] == []

    # 2. İlk mesaj çiftini gönder (yeni oturum chat-e2e-1)
    res_post1 = client.post(
        "/api/expert-data/ai-chats/chat-e2e-1/messages",
        headers=auth_headers,
        json={
            "title": "İlk Antrenman Sorusu",
            "provider": "gemini",
            "model": "gemini-3.5-flash-lite",
            "messages": [
                {"role": "user", "content": "Göğüs hacmim nasıl?"},
                {"role": "assistant", "content": "Haftalık 14 set ile MAV bandındasın."},
            ],
        },
    )
    assert res_post1.status_code == 200
    assert res_post1.json()["session"]["message_count"] == 2
    assert res_post1.json()["session"]["title"] == "İlk Antrenman Sorusu"

    # 3. Aynı sohbete takip mesajı gönder — asla 2. sohbet oluşmamalı
    res_post2 = client.post(
        "/api/expert-data/ai-chats/chat-e2e-1/messages",
        headers=auth_headers,
        json={
            "provider": "gemini",
            "model": "gemini-3.5-flash-lite",
            "messages": [
                {"role": "user", "content": "Incline Press ekleyeyim mi?"},
                {"role": "assistant", "content": "Evet, 2 set eklemen yeterli."},
            ],
        },
    )
    assert res_post2.status_code == 200
    assert res_post2.json()["session"]["message_count"] == 4

    list_after_followup = client.get("/api/expert-data/ai-chats", headers=auth_headers).json()["sessions"]
    assert len(list_after_followup) == 1
    assert list_after_followup[0]["id"] == "chat-e2e-1"

    # 4. Sohbet başlığını PATCH ile değiştir — yine tek sohbet kalmalı
    res_rename = client.patch(
        "/api/expert-data/ai-chats/chat-e2e-1",
        headers=auth_headers,
        json={"title": "Göğüs Hacim Analizi"},
    )
    assert res_rename.status_code == 200
    assert res_rename.json()["session"]["title"] == "Göğüs Hacim Analizi"

    list_after_rename = client.get("/api/expert-data/ai-chats", headers=auth_headers).json()["sessions"]
    assert len(list_after_rename) == 1
    assert list_after_rename[0]["title"] == "Göğüs Hacim Analizi"

    # 5. İsim değiştirdikten SONRA farklı bir title gönderilse bile yeniden adlandırılan başlık korunmalı
    res_post_after_rename = client.post(
        "/api/expert-data/ai-chats/chat-e2e-1/messages",
        headers=auth_headers,
        json={
            "title": "Farklı Başlık Denemesi",
            "provider": "gemini",
            "model": "gemini-3.5-flash-lite",
            "messages": [
                {"role": "user", "content": "RIR kaç tutmalıyım?"},
                {
                    "role": "assistant",
                    "content": "1-2 RIR aralığında kal.",
                    "structured_payload": {"type": "metric", "rir_target": "1-2"},
                },
            ],
        },
    )
    assert res_post_after_rename.status_code == 200
    assert res_post_after_rename.json()["session"]["title"] == "Göğüs Hacim Analizi"
    assert res_post_after_rename.json()["session"]["message_count"] == 6

    list_after_post_rename = client.get("/api/expert-data/ai-chats", headers=auth_headers).json()["sessions"]
    assert len(list_after_post_rename) == 1
    assert list_after_post_rename[0]["title"] == "Göğüs Hacim Analizi"

    # 6. İkinci sohbeti oluştur (chat-e2e-2) — listede ilk sırada olur (daha yeni)
    res_second = client.post(
        "/api/expert-data/ai-chats/chat-e2e-2/messages",
        headers=auth_headers,
        json={
            "title": "Deload Kontrolü",
            "messages": [
                {"role": "user", "content": "Deload zamanı mı?"},
                {"role": "assistant", "content": "Henüz gerek yok, devam."},
            ],
        },
    )
    assert res_second.status_code == 200

    # 7. İlk sohbeti sabitle — listede en üste geçmeli
    res_pin = client.patch(
        "/api/expert-data/ai-chats/chat-e2e-1",
        headers=auth_headers,
        json={"is_pinned": True},
    )
    assert res_pin.status_code == 200
    assert res_pin.json()["session"]["is_pinned"] is True

    list_pinned = client.get("/api/expert-data/ai-chats", headers=auth_headers).json()["sessions"]
    assert len(list_pinned) == 2
    assert list_pinned[0]["id"] == "chat-e2e-1"
    assert list_pinned[0]["is_pinned"] is True
    assert list_pinned[1]["id"] == "chat-e2e-2"

    # 8. Detay uç noktasından 6 mesajın sırasını ve structured_payload'ı doğrula
    detail = client.get("/api/expert-data/ai-chats/chat-e2e-1", headers=auth_headers)
    assert detail.status_code == 200
    detail_session = detail.json()["session"]
    assert detail_session["title"] == "Göğüs Hacim Analizi"
    assert len(detail_session["messages"]) == 6
    assert detail_session["messages"][-1]["structured_payload"] == {"type": "metric", "rir_target": "1-2"}

    # 9. Kullanıcı izolasyonu (User B, User A'nın sohbetine erişememeli)
    other_headers = _register_second_user(client)
    assert client.get("/api/expert-data/ai-chats/chat-e2e-1", headers=other_headers).status_code == 404
    assert client.patch("/api/expert-data/ai-chats/chat-e2e-1", headers=other_headers, json={"title": "Hack"}).status_code == 404
    assert client.post(
        "/api/expert-data/ai-chats/chat-e2e-1/messages",
        headers=other_headers,
        json={"messages": [{"role": "user", "content": "Hack"}]},
    ).status_code == 403
    assert client.delete("/api/expert-data/ai-chats/chat-e2e-1", headers=other_headers).status_code == 404

    # 10. Silme & CASCADE mesaj temizliği
    res_del = client.delete("/api/expert-data/ai-chats/chat-e2e-1", headers=auth_headers)
    assert res_del.status_code == 200
    assert res_del.json()["deleted_id"] == "chat-e2e-1"

    remaining = client.get("/api/expert-data/ai-chats", headers=auth_headers).json()["sessions"]
    assert len(remaining) == 1
    assert remaining[0]["id"] == "chat-e2e-2"

    conn = get_db()
    try:
        orphan_msgs = conn.execute(
            "SELECT COUNT(*) AS cnt FROM ai_chat_messages WHERE session_id = ?",
            ("chat-e2e-1",),
        ).fetchone()
        assert int(orphan_msgs["cnt"]) == 0
    finally:
        conn.close()
