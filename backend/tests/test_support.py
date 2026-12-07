import base64


TINY_PNG_B64 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\x0bIDATx\x9cc`\x00\x02\x00"
    b"\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")


def test_support_ticket_create_and_my_list(client, auth_headers):
    """Kullanıcı özellik isteği, yardım talebi ve görselli hata raporu gönderebilmeli."""
    res_feat = client.post(
        "/api/support/tickets",
        json={
            "category": "feature_request",
            "subject": "Özellik İsteği",
            "message": "Antrenman geçmişine CSV dışa aktarma eklensin.",
            "metadata": {"platform": "android", "app_version": "1.0.0"},
        },
        headers=auth_headers,
    )
    assert res_feat.status_code == 200
    data_feat = res_feat.json()
    assert data_feat["success"] is True
    assert data_feat["ticket"]["category"] == "feature_request"
    assert data_feat["ticket"]["status"] == "open"

    res_bug = client.post(
        "/api/support/tickets",
        json={
            "category": "bug_report",
            "subject": "Hata Raporu",
            "message": "RPE seçerken klavye açılınca ekran kayıyor.",
            "metadata": {"platform": "ios", "frequency": "Evet, bazen oluyor"},
            "attachment_data": f"data:image/png;base64,{TINY_PNG_B64}",
            "attachment_name": "bug.png",
        },
        headers=auth_headers,
    )
    assert res_bug.status_code == 200
    assert res_bug.json()["ticket"]["category"] == "bug_report"

    res_my = client.get("/api/support/tickets/my", headers=auth_headers)
    assert res_my.status_code == 200
    my_tickets = res_my.json()["tickets"]
    assert len(my_tickets) >= 2
    assert any(t["has_attachment"] is True for t in my_tickets)


def test_support_ticket_validation_errors(client, auth_headers):
    """Geçersiz kategori veya boş mesaj 400 dönmeli."""
    bad_cat = client.post(
        "/api/support/tickets",
        json={"category": "unknown", "message": "Merhaba"},
        headers=auth_headers,
    )
    assert bad_cat.status_code == 400

    empty_msg = client.post(
        "/api/support/tickets",
        json={"category": "help", "message": "   "},
        headers=auth_headers,
    )
    assert empty_msg.status_code == 400

    bad_attach = client.post(
        "/api/support/tickets",
        json={
            "category": "bug_report",
            "message": "Hata var",
            "attachment_data": "data:text/html;base64,PHNjcmlwdD4=",
        },
        headers=auth_headers,
    )
    assert bad_attach.status_code == 400


def test_admin_support_tickets_lifecycle(client, auth_headers, admin_headers):
    """Admin tüm destek taleplerini listeleyip güncelleyebilmeli ve silebilmeli; normal kullanıcı erişememeli."""
    created = client.post(
        "/api/support/tickets",
        json={"category": "help", "message": "Şifre sıfırlama kodu gelmedi."},
        headers=auth_headers,
    )
    assert created.status_code == 200
    ticket_id = created.json()["ticket"]["id"]

    # Normal kullanıcı admin ucuna erişemez
    forbidden = client.get("/api/admin/support-tickets", headers=auth_headers)
    assert forbidden.status_code == 403

    # Admin listeler & filtreler
    listed = client.get("/api/admin/support-tickets?category=help", headers=admin_headers)
    assert listed.status_code == 200
    body = listed.json()
    assert any(t["id"] == ticket_id for t in body["tickets"])
    assert body["counts"]["total"] >= 1

    # Admin durum ve not günceller
    updated = client.patch(
        f"/api/admin/support-tickets/{ticket_id}",
        json={"status": "resolved", "admin_note": "SMTP kontrol edildi, kullanıcıya dönüldü."},
        headers=admin_headers,
    )
    assert updated.status_code == 200
    assert updated.json()["ticket"]["status"] == "resolved"
    assert "SMTP kontrol" in updated.json()["ticket"]["admin_note"]

    # Admin siler
    deleted = client.delete(
        f"/api/admin/support-tickets/{ticket_id}",
        headers=admin_headers,
    )
    assert deleted.status_code == 200
    assert deleted.json()["success"] is True


def test_get_admin_support_email_strips_quotes_and_falls_back(monkeypatch):
    """ADMIN_SUPPORT_EMAIL tırnak/boşlukları temizlemeli, boşsa SMTP yedeğine dönmelidir."""
    import core.config as cfg

    monkeypatch.setenv("ADMIN_SUPPORT_EMAIL", '  "custom_admin@gmail.com"  ')
    assert cfg.get_admin_support_email() == "custom_admin@gmail.com"

    monkeypatch.setenv("ADMIN_SUPPORT_EMAIL", "   ")
    expected_fallback = cfg.SMTP_USER or cfg.SMTP_FROM
    assert cfg.get_admin_support_email() == expected_fallback

