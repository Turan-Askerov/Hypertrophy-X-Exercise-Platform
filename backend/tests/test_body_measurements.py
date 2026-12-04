"""Vücut ölçüm geçmişi (kilo, boy, BMI) API ve servis testleri."""
from core.database import get_db


def test_body_measurement_history_tracking_and_upsert(client, auth_headers):
    # 1. İlk boy/kilo kaydını oluştur
    res1 = client.post(
        "/api/user",
        headers=auth_headers,
        json={"height": 180, "weight": 82.4},
    )
    assert res1.status_code == 200
    assert res1.json()["weight"] == 82.4

    # 2. Ölçüm geçmişi uç noktasından log ve BMI hesaplamasını doğrula
    hist1 = client.get("/api/user/body-measurements?days=365", headers=auth_headers)
    assert hist1.status_code == 200
    payload1 = hist1.json()
    assert len(payload1["logs"]) == 1
    assert payload1["logs"][0]["weight_kg"] == 82.4
    assert payload1["logs"][0]["height_cm"] == 180.0
    assert payload1["logs"][0]["bmi"] == 25.4
    assert payload1["current_bmi"] == 25.4
    assert payload1["last_recorded_at"] is not None

    # 3. Aynı gün içinde kilo güncellenirse yeni satır eklenmemeli (daily upsert)
    res2 = client.post(
        "/api/user",
        headers=auth_headers,
        json={"height": 180, "weight": 81.0},
    )
    assert res2.status_code == 200

    hist2 = client.get("/api/user/body-measurements?days=365", headers=auth_headers)
    assert hist2.status_code == 200
    payload2 = hist2.json()
    assert len(payload2["logs"]) == 1
    assert payload2["logs"][0]["weight_kg"] == 81.0
    assert payload2["logs"][0]["bmi"] == 25.0

    # 4. Geçmiş günlere manuel kayıt ekleyip zaman filtresini doğrula
    user_id = res2.json()["id"]
    conn = get_db()
    conn.execute(
        """
        INSERT INTO body_measurement_logs (user_id, recorded_date, weight_kg, height_cm, bmi)
        VALUES (?, '2026-06-15', 84.5, 180, 26.1)
        """,
        (user_id,),
    )
    conn.commit()
    conn.close()

    # Ölçüm dışındaki bir alanı (goal) güncellemek log sayısını değiştirmemeli
    res3 = client.post(
        "/api/user",
        headers=auth_headers,
        json={"goal": "bulk"},
    )
    assert res3.status_code == 200

    hist3 = client.get("/api/user/body-measurements?days=365", headers=auth_headers)
    assert hist3.status_code == 200
    assert len(hist3.json()["logs"]) == 2
