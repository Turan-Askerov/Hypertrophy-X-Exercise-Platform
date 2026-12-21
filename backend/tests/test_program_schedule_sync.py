from program_schedule_sync import (
    format_session_focus,
    format_session_title,
    is_focus_compatible,
    is_rest_day,
    reconcile_week,
)


def test_format_session_title_day_suffix_and_body_titles():
    assert format_session_title("Push") == "Push Day"
    assert format_session_title("Pull") == "Pull Day"
    assert format_session_title("Legs") == "Legs Day"
    assert format_session_title("Upper") == "Upper Body Day"
    assert format_session_title("Üst Vücut") == "Upper Body Day"
    assert format_session_title("Lower") == "Lower Body Day"
    assert format_session_title("Alt Vücut") == "Lower Body Day"
    assert format_session_title("Full Body") == "Full Body Day"
    assert format_session_title("Omuz") == "Omuz Day"
    assert format_session_title("Kol") == "Kol Day"
    assert format_session_title("Arms") == "Arms Day"
    assert format_session_title("Kardiyo") == "Kardiyo Günü"
    assert format_session_title("Push Day") == "Push Day"


def test_is_focus_compatible_rejects_mismatched_muscles():
    assert is_focus_compatible("Push", "Latissimus, Üst Sırt, Biceps") is False
    assert is_focus_compatible("Omuz Day", "Latissimus, Üst Sırt, Biceps") is False
    assert is_focus_compatible("Push", "Chest") is True
    assert format_session_focus("Push", "Latissimus, Üst Sırt, Biceps") == "Göğüs, Ön Omuz, Triceps"
    assert format_session_focus("Omuz Day", "Latissimus, Üst Sırt, Biceps") == "Ön, Yan ve Arka Omuz"


def test_reconcile_week_heals_stale_focus_and_does_not_leak_previous_slot_focus():
    days = [
        {"day": "Pazartesi", "type": "Pull Day", "focus": "Latissimus, Üst Sırt, Biceps", "isRest": False},
        {"day": "Salı", "type": "Push", "focus": "Latissimus, Üst Sırt, Biceps", "isRest": False},
        {"day": "Çarşamba", "type": "Legs", "focus": "Quadriceps, Hamstring, Gluteus, Calf", "isRest": False},
        {"day": "Perşembe", "type": "Dinlenme", "focus": "Toparlanma", "isRest": True},
        {"day": "Cuma", "type": "Upper", "focus": "Göğüs, Sırt, Omuz, Kollar", "isRest": False},
        {"day": "Cumartesi", "type": "Lower", "focus": "Quadriceps, Hamstring, Gluteus, Calf", "isRest": False},
        {"day": "Pazar", "type": "Dinlenme", "focus": "Toparlanma", "isRest": True},
    ]
    actuals = {
        0: {"id": 101, "date": "2026-12-07", "session_type": "Omuz", "exercises": []},
    }

    reconciled, changed = reconcile_week(days, actuals, today_index=1)
    assert changed is True
    assert reconciled[0]["type"] == "Omuz Day"
    assert reconciled[0]["focus"] == "Ön, Yan ve Arka Omuz"
    assert reconciled[1]["focus"] == "Göğüs, Ön Omuz, Triceps"
    assert sum(1 for d in reconciled if is_rest_day(d)) == 2
    assert is_rest_day(reconciled[3]) is True
    assert is_rest_day(reconciled[6]) is True


def test_reconcile_week_conserves_rest_days_when_working_out_on_rest_day():
    days = [
        {"day": "Pazartesi", "type": "Push Day", "focus": "Göğüs, Ön Omuz, Triceps", "isRest": False},
        {"day": "Salı", "type": "Pull Day", "focus": "Latissimus, Üst Sırt, Biceps", "isRest": False},
        {"day": "Çarşamba", "type": "Legs Day", "focus": "Quadriceps, Hamstring, Gluteus, Calf", "isRest": False},
        {"day": "Perşembe", "type": "Dinlenme", "focus": "Toparlanma", "isRest": True},
        {"day": "Cuma", "type": "Arms Day", "focus": "Biceps, Triceps, Ön Kol", "isRest": False},
        {"day": "Cumartesi", "type": "Upper", "focus": "Göğüs, Sırt, Omuz, Kollar", "isRest": False},
        {"day": "Pazar", "type": "Dinlenme", "focus": "Toparlanma", "isRest": True},
    ]
    # Kullanıcı planlı dinlenme günü olan Perşembe'de (index 3) Omuz çalışıyor
    actuals = {
        3: {"id": 202, "date": "2026-12-10", "session_type": "Omuz", "exercises": []},
    }

    reconciled, changed = reconcile_week(days, actuals, today_index=4)
    assert changed is True
    assert reconciled[3]["type"] == "Omuz Day"
    assert is_rest_day(reconciled[3]) is False
    # Haftalık toplam dinlenme günü sayısı (2) korunmalı!
    # Priority 1 dinlenmeyi Cuma'ya (4) taşır; Priority 2 kaçırılan Pzt/Sal seanslarını
    # Cuma (4) ve Pazar (6) dinlenme slotlarıyla takas ederek 2 dinlenmeyi Pzt/Sal'da korur.
    assert sum(1 for d in reconciled if is_rest_day(d)) == 2
    assert is_rest_day(reconciled[0]) is True
    assert is_rest_day(reconciled[1]) is True
