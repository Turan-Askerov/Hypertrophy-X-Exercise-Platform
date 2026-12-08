import pytest

from services.expert_service import (
    expert_exercise_catalog,
    import_custom_expert_recommendation,
)


def _sample_catalog_items():
    catalog = expert_exercise_catalog()
    assert len(catalog) >= 3
    by_id = {item["id"]: item for item in catalog}
    bench = by_id.get("bench-press") or catalog[0]
    incline = by_id.get("incline-dumbbell-press") or catalog[1]
    row = by_id.get("barbell-row") or catalog[2]
    return bench, incline, row


def test_import_recommendation_validation_errors(client, auth_headers):
    # Empty weeks -> 400
    res_empty_weeks = client.post(
        "/api/expert-data/recommendation/import",
        json={"name": "Boş Program", "duration_weeks": 1, "weeks": []},
        headers=auth_headers,
    )
    assert res_empty_weeks.status_code == 400

    # Missing weeks -> 400
    res_missing_weeks = client.post(
        "/api/expert-data/recommendation/import",
        json={"name": "Haftasız Program", "duration_weeks": 2},
        headers=auth_headers,
    )
    assert res_missing_weeks.status_code == 400

    # Zero total exercises across all weeks -> 400
    res_zero_exercises = client.post(
        "/api/expert-data/recommendation/import",
        json={
            "name": "Egzersizsiz Program",
            "duration_weeks": 2,
            "weeks": [
                {
                    "label": "1. Hafta",
                    "days": [
                        {"day": "Pazartesi", "isRest": True, "exercises": []},
                        {"day": "Salı", "type": "Push", "isRest": False, "exercises": []},
                    ],
                },
                {
                    "label": "2. Hafta",
                    "days": [{"day": "Çarşamba", "type": "Rest Day", "isRest": True}],
                },
            ],
        },
        headers=auth_headers,
    )
    assert res_zero_exercises.status_code == 400

    # Direct service ValueError check
    with pytest.raises(ValueError):
        import_custom_expert_recommendation({"id": 1}, {"name": "Invalid", "weeks": []})


def test_import_recommendation_duration_clamping_and_metadata(client, auth_headers):
    bench, incline, _ = _sample_catalog_items()
    long_name = "A" * 150
    six_weeks = [
        {
            "days": [
                {
                    "day": "Monday",
                    "type": "Push",
                    "focus": "Göğüs",
                    "exercises": [{"id": bench["id"], "name": bench["name"], "sets": 4, "reps": "6-8"}],
                },
                {
                    "day": "Wednesday",
                    "type": "Upper",
                    "exercises": [{"id": incline["id"], "name": incline["name"], "sets": 3, "reps": "10"}],
                },
            ]
        }
        for _ in range(6)
    ]

    res = client.post(
        "/api/expert-data/recommendation/import?include_sessions=false",
        json={
            "name": long_name,
            "duration_weeks": 6,
            "summary": "  4 haftalık hipertrofi döngüsü  ",
            "weeks": six_weeks,
        },
        headers=auth_headers,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["success"] is True
    rec = body["recommendation"]

    assert rec["duration_weeks"] == 4
    assert len(rec["weeks"]) == 4
    assert len(rec["name"]) == 120
    assert rec["source"] == "ai_coach"
    assert rec["summary"] == "4 haftalık hipertrofi döngüsü"
    assert rec["days_per_week"] == 2
    assert rec["generated_at"]
    assert rec["generated_on_display"]
    assert "equipment_source" in rec
    assert "preferred_equipment" in rec
    assert "preferred_exercise_ids" in rec
    assert "avoid_exercise_ids" in rec


def test_import_recommendation_weekday_mapping_positional_fallback_and_rest_fill(client, auth_headers):
    bench, incline, row = _sample_catalog_items()

    payload = {
        "name": "",
        "duration_weeks": 2,
        "source": "ai_coach_chat",
        "weeks": [
            {
                "label": "Başlangıç Haftası",
                "days": [
                    {
                        "day": "Friday",
                        "type": "Pull",
                        "focus": "Sırt",
                        "exercises": [{"id": row["id"], "name": row["name"], "sets": 3, "reps": "8-10"}],
                    },
                    {
                        "day": "Pazartesi",
                        "type": "Push",
                        "focus": "Göğüs",
                        "exercises": [{"id": bench["id"], "name": bench["name"], "sets": 4, "reps": "6-8"}],
                    },
                    {
                        "day": "Salı",
                        "isRest": True,
                    },
                ],
            },
            {
                # Positional fallback (no weekday names)
                "days": [
                    {
                        "type": "Upper",
                        "exercises": [{"id": incline["id"], "name": incline["name"], "sets": 3, "reps": "10-12"}],
                    },
                    {
                        "type": "Dinlenme",
                    },
                ],
            },
        ],
    }

    res = client.post(
        "/api/expert-data/recommendation/import",
        json=payload,
        headers=auth_headers,
    )
    assert res.status_code == 200
    rec = res.json()["recommendation"]
    assert rec["name"] == "AI Koç Antrenman Programı"
    assert rec["source"] == "ai_coach_chat"
    assert rec["duration_weeks"] == 2

    week1_days = rec["weeks"][0]["days"]
    assert len(week1_days) == 7
    assert [d["day"] for d in week1_days] == [
        "Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"
    ]
    assert week1_days[0]["slot_id"] == "week-1-day-1"
    assert week1_days[0]["isRest"] is False
    assert week1_days[0]["exercises"][0]["id"] == bench["id"]

    # Salı explicit rest + Çarşamba/Perşembe/Cumartesi/Pazar auto-filled rest
    for rest_idx in (1, 2, 3, 5, 6):
        assert week1_days[rest_idx]["isRest"] is True
        assert week1_days[rest_idx]["exercises"] == []
        if rest_idx != 1:
            assert week1_days[rest_idx]["type"] == "Rest Day"
            assert week1_days[rest_idx]["focus"] == "Toparlanma"

    assert week1_days[4]["isRest"] is False
    assert week1_days[4]["type"] == "Pull"
    assert week1_days[4]["exercises"][0]["id"] == row["id"]

    week2_days = rec["weeks"][1]["days"]
    assert len(week2_days) == 7
    assert week2_days[0]["isRest"] is False
    assert week2_days[0]["exercises"][0]["id"] == incline["id"]
    for rest_idx in range(1, 7):
        assert week2_days[rest_idx]["isRest"] is True


def test_import_recommendation_catalog_matching_and_clamping(client, auth_headers):
    bench, incline, row = _sample_catalog_items()

    payload = {
        "name": "Katalog Eşleşme Testi",
        "duration_weeks": 1,
        "weeks": [
            {
                "days": [
                    {
                        "day": "Pazartesi",
                        "type": "Full Body",
                        "exercises": [
                            # 1) Exact id with custom display name preserved
                            {"id": bench["id"], "name": "Barbell Flat Bench", "sets": 0, "reps": ""},
                            # 2) canonical_exercise_id match preserves incoming display name
                            {
                                "id": "custom-alias-id",
                                "canonical_exercise_id": row["id"],
                                "name": "Row Alias",
                                "sets": 99,
                                "reps": 12,
                            },
                            # 3) Turkish-lowercase / trimmed name match
                            {
                                "name": f"  {incline['name'].replace('I', 'İ').upper()}  ",
                                "sets": "5",
                                "reps": "8-10",
                            },
                            # 4) Exact id with omitted name -> falls back to catalog display name
                            {
                                "id": bench["id"],
                                "sets": 3,
                                "reps": "8-10",
                            },
                            # 5) Unknown exercise -> clean slug fallback without canonical_exercise_id
                            {
                                "name": "Özel Kablo Çekişi!",
                                "sets": "invalid",
                            },
                        ],
                    }
                ]
            }
        ],
    }

    res = client.post(
        "/api/expert-data/recommendation/import",
        json=payload,
        headers=auth_headers,
    )
    assert res.status_code == 200
    exs = res.json()["recommendation"]["weeks"][0]["days"][0]["exercises"]
    assert len(exs) == 5

    # 1) Exact id, preserves incoming display name for fingerprint parity, sets clamped to 1, reps defaulted
    assert exs[0]["id"] == bench["id"]
    assert exs[0]["exercise_id"] == bench["id"]
    assert exs[0]["canonical_exercise_id"] == bench["id"]
    assert exs[0]["name"] == "Barbell Flat Bench"
    assert exs[0]["exercise_name"] == "Barbell Flat Bench"
    assert exs[0]["sets"] == 1
    assert exs[0]["reps"] == "8-12"

    # 2) canonical_exercise_id, preserves incoming display name, sets clamped to 20, int reps normalized to str
    assert exs[1]["id"] == row["id"]
    assert exs[1]["exercise_id"] == row["id"]
    assert exs[1]["canonical_exercise_id"] == row["id"]
    assert exs[1]["name"] == "Row Alias"
    assert exs[1]["exercise_name"] == "Row Alias"
    assert exs[1]["sets"] == 20
    assert exs[1]["reps"] == "12"

    # 3) Turkish-lowercase/trimmed name match
    assert exs[2]["id"] == incline["id"]
    assert exs[2]["exercise_id"] == incline["id"]
    assert exs[2]["canonical_exercise_id"] == incline["id"]
    assert exs[2]["sets"] == 5
    assert exs[2]["reps"] == "8-10"

    # 4) Omitted name with id -> falls back to catalog name
    assert exs[3]["id"] == bench["id"]
    assert exs[3]["canonical_exercise_id"] == bench["id"]
    assert exs[3]["name"] == bench["name"]
    assert exs[3]["exercise_name"] == bench["name"]

    # 5) Fallback slug without canonical_exercise_id, keeping display name, sets default 3
    assert exs[4]["id"] == "ozel-kablo-cekisi"
    assert exs[4]["exercise_id"] == "ozel-kablo-cekisi"
    assert "canonical_exercise_id" not in exs[4]
    assert exs[4]["name"] == "Özel Kablo Çekişi!"
    assert exs[4]["exercise_name"] == "Özel Kablo Çekişi!"
    assert exs[4]["sets"] == 3
    assert exs[4]["reps"] == "8-12"


def test_import_recommendation_persistence_reorder_and_replace_compatibility(client, auth_headers):
    bench, incline, _ = _sample_catalog_items()

    import_res = client.post(
        "/api/expert-data/recommendation/import?include_sessions=false",
        json={
            "name": "3 Haftalık PPL",
            "duration_weeks": 3,
            "weeks": [
                {
                    "days": [
                        {
                            "day": "Pazartesi",
                            "type": "Push",
                            "focus": "Göğüs, Omuz",
                            "exercises": [{"id": bench["id"], "name": bench["name"], "sets": 3, "reps": "8-12"}],
                        }
                    ]
                },
                {
                    "days": [
                        {
                            "day": "Çarşamba",
                            "type": "Push",
                            "exercises": [{"id": incline["id"], "name": incline["name"], "sets": 3, "reps": "10-12"}],
                        }
                    ]
                },
                {
                    "days": [
                        {
                            "day": "Cuma",
                            "type": "Push",
                            "exercises": [{"id": bench["id"], "name": bench["name"], "sets": 4, "reps": "6-8"}],
                        }
                    ]
                },
            ],
        },
        headers=auth_headers,
    )
    assert import_res.status_code == 200
    rec = import_res.json()["recommendation"]
    assert rec["duration_weeks"] == 3

    # Verify persistence via GET /api/expert-data
    state_res = client.get("/api/expert-data?include_sessions=false", headers=auth_headers)
    assert state_res.status_code == 200
    persisted = state_res.json()["recommendation"]
    assert persisted is not None
    assert persisted["name"] == "3 Haftalık PPL"
    assert persisted["weeks"][0]["days"][0]["exercises"][0]["id"] == bench["id"]

    # Reorder: move Pazartesi (index 0) to Salı (index 1) in week 1
    reordered_weeks = [dict(w) for w in persisted["weeks"]]
    w1_days = list(reordered_weeks[0]["days"])
    w1_days[0], w1_days[1] = w1_days[1], w1_days[0]
    reordered_weeks[0] = {**reordered_weeks[0], "days": w1_days}

    reorder_res = client.put(
        "/api/expert-data/recommendation/reorder",
        json={"weeks": reordered_weeks},
        headers=auth_headers,
    )
    assert reorder_res.status_code == 200
    reordered = reorder_res.json()["recommendation"]
    assert reordered["weeks"][0]["days"][0]["isRest"] is True
    assert reordered["weeks"][0]["days"][1]["isRest"] is False
    assert reordered["weeks"][0]["days"][1]["slot_id"] == "week-1-day-2"
    assert reordered["weeks"][0]["days"][1]["exercises"][0]["id"] == bench["id"]

    # Exercise replace on the moved training slot (week 0, week-1-day-2)
    replace_res = client.put(
        "/api/expert-data/recommendation/exercise-replace",
        json={
            "week_index": 0,
            "slot_id": "week-1-day-2",
            "source_exercise_id": bench["id"],
            "alternative_exercise_id": incline["id"],
        },
        headers=auth_headers,
    )
    assert replace_res.status_code == 200
    replaced_rec = replace_res.json()["recommendation"]
    replaced_ex = replaced_rec["weeks"][0]["days"][1]["exercises"][0]
    assert replaced_ex["id"] == incline["id"]
    assert replaced_ex["exercise_id"] == incline["id"]
    assert replaced_ex["canonical_exercise_id"] == incline["id"]
    assert replaced_ex["name"] == incline["name"]
    assert replaced_ex["exercise_name"] == incline["name"]
