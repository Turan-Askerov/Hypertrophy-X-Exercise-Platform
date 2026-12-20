"""Pragmatik 3NF veritabanı normalizasyon ve regresyon testleri."""
import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path
import sys

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core.database import get_db
from scripts.normalize_sqlite_schema import normalize_sqlite_db
from services.user_service import get_auth_user_by_id, get_user_by_id


def test_users_table_has_no_duplicate_athlete_or_blob_columns(client):
    conn = get_db()
    try:
        fk_on = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        assert fk_on == 1, "SQLite foreign_keys aktif olmalıdır"

        u_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        forbidden = {
            "nickname", "avatar_url", "age", "gender", "height", "weight",
            "target_weight", "fitness_level", "goal", "days_per_week",
            "session_time_mins", "stagnation_detected", "custom_split",
            "dashboard_preferences", "daily_nutrition",
        }
        assert not (u_cols & forbidden), f"users tekrar eden sütun içeriyor: {u_cols & forbidden}"

        ap_cols = {r[1] for r in conn.execute("PRAGMA table_info(athlete_profiles)").fetchall()}
        assert not (ap_cols & {"email", "avatar_url", "custom_split", "dashboard_preferences", "daily_nutrition"})

        idx_names = {r[1] for r in conn.execute("SELECT type, name FROM sqlite_master WHERE type='index'").fetchall()}
        assert "idx_workouts_user_date" in idx_names
        assert "idx_body_measurement_logs_user_date" not in idx_names
        assert "idx_pending_registrations_token" not in idx_names
    finally:
        conn.close()


def test_nutrition_logs_crud_and_conflict_handling(client, auth_headers):
    today = date.today().isoformat()
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    tomorrow = (date.today() + timedelta(days=1)).isoformat()

    # Gelecek gün reddedilir
    bad = client.post(
        "/api/nutrition/log",
        json={"log_date": tomorrow, "protein": 150, "carbs": 200, "fat": 60, "calories": 0},
        headers=auth_headers,
    )
    assert bad.status_code == 400

    # Bugün kayıt -> kalori otomatik hesaplanır (150*4 + 200*4 + 60*9 = 1940)
    r1 = client.post(
        "/api/nutrition/log",
        json={"log_date": today, "protein": 150, "carbs": 200, "fat": 60, "calories": 0, "notes": "ilk"},
        headers=auth_headers,
    )
    assert r1.status_code == 200
    assert r1.json()["log"]["calories"] == 1940

    # Aynı güne tekrar POST -> O(1) UPSERT güncellemesi
    r2 = client.post(
        "/api/nutrition/log",
        json={"log_date": today, "protein": 160, "carbs": 200, "fat": 60, "calories": 0, "notes": "guncel"},
        headers=auth_headers,
    )
    assert r2.status_code == 200
    assert r2.json()["log"]["calories"] == 1980

    # History tek satır olmalı (duplikasyon yok)
    hist = client.get("/api/nutrition/history", headers=auth_headers)
    assert hist.status_code == 200
    assert len(hist.json()["history"]) == 1
    assert hist.json()["history"][0]["notes"] == "guncel"

    # Dün ekle ve bugünü düne taşımaya çalış -> 409 conflict
    assert client.post(
        "/api/nutrition/log",
        json={"log_date": yesterday, "protein": 100, "carbs": 100, "fat": 50, "calories": 1250},
        headers=auth_headers,
    ).status_code == 200
    conflict = client.put(
        "/api/nutrition/log",
        json={"original_date": today, "log_date": yesterday, "protein": 160, "carbs": 200, "fat": 60, "calories": 1980},
        headers=auth_headers,
    )
    assert conflict.status_code == 409

    # Delete
    d_res = client.delete(f"/api/nutrition/log?log_date={yesterday}", headers=auth_headers)
    assert d_res.status_code == 200 and d_res.json()["success"] is True


def test_training_programs_and_user_preferences_isolated(client, auth_headers):
    # PR hedefleri kaydet
    pr_res = client.post(
        "/api/dashboard/preferences/pr-targets",
        json={"pr_targets": {"Bench Press": 110.0}},
        headers=auth_headers,
    )
    assert pr_res.status_code == 200
    assert pr_res.json()["dashboard_preferences"]["pr_targets"]["Bench Press"] == 110.0

    # Özel program kaydet -> pr_targets korunmalı
    week = [
        {"day": f"Gün {i+1}", "type": "Push" if i == 0 else "Dinlenme", "focus": "Göğüs", "isRest": i != 0, "exercises": []}
        for i in range(7)
    ]
    prog_res = client.post("/api/custom-program", json={"program": [week]}, headers=auth_headers)
    assert prog_res.status_code == 200
    prefs = prog_res.json()["dashboard_preferences"]
    assert prefs["pr_targets"]["Bench Press"] == 110.0
    assert "custom_program_updated_at" in prefs

    # Hafif auth lookup yalnızca users alanlarını döndürür; full lookup birleştirir
    me = client.get("/api/user", headers=auth_headers).json()
    light = get_auth_user_by_id(me["id"])
    full = get_user_by_id(me["id"])
    assert light is not None and "dashboard_preferences" not in light and "avatar_url" not in light
    assert full is not None and json.loads(full["dashboard_preferences"])["pr_targets"]["Bench Press"] == 110.0
    assert len(json.loads(full["custom_split"])) == 1


def test_normalize_sqlite_schema_script_migrates_legacy_and_is_idempotent(tmp_path):
    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy_db)
    conn.executescript(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            email TEXT DEFAULT '',
            nickname TEXT DEFAULT '',
            avatar_url TEXT DEFAULT '',
            password_hash TEXT DEFAULT '',
            password_salt TEXT DEFAULT '',
            role TEXT DEFAULT 'athlete',
            is_admin INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1,
            age INTEGER DEFAULT 0,
            gender TEXT DEFAULT 'male',
            height REAL DEFAULT 170.0,
            weight REAL DEFAULT 70.0,
            target_weight REAL DEFAULT NULL,
            fitness_level TEXT DEFAULT 'Beginner',
            goal TEXT DEFAULT 'bulk',
            days_per_week INTEGER DEFAULT 4,
            session_time_mins INTEGER DEFAULT 60,
            stagnation_detected INTEGER DEFAULT 0,
            custom_split TEXT DEFAULT '[]',
            dashboard_preferences TEXT DEFAULT '{}',
            daily_nutrition TEXT DEFAULT '{}',
            password_changed_at TEXT DEFAULT NULL,
            email_changed_at TEXT DEFAULT NULL,
            created_at TEXT DEFAULT '2026-08-01',
            updated_at TEXT DEFAULT '2026-08-10'
        );
        CREATE TABLE athlete_profiles (
            user_id INTEGER PRIMARY KEY,
            email TEXT DEFAULT '',
            nickname TEXT DEFAULT '',
            avatar_url TEXT DEFAULT '',
            age INTEGER DEFAULT 0,
            gender TEXT DEFAULT 'male',
            height REAL DEFAULT 170.0,
            weight REAL DEFAULT 70.0,
            target_weight REAL DEFAULT NULL,
            fitness_level TEXT DEFAULT 'Beginner',
            goal TEXT DEFAULT 'bulk',
            days_per_week INTEGER DEFAULT 4,
            session_time_mins INTEGER DEFAULT 60,
            stagnation_detected INTEGER DEFAULT 0,
            custom_split TEXT DEFAULT '[]',
            dashboard_preferences TEXT DEFAULT '{}',
            daily_nutrition TEXT DEFAULT '{}',
            created_at TEXT DEFAULT '2026-08-01',
            updated_at TEXT DEFAULT '2026-08-09'
        );
        CREATE TABLE workouts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            session_type TEXT NOT NULL,
            notes TEXT DEFAULT '',
            total_volume REAL DEFAULT 0,
            exercises TEXT DEFAULT '[]',
            created_at TEXT DEFAULT '2026-08-02'
        );
        CREATE TABLE body_measurement_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            recorded_date TEXT NOT NULL,
            weight_kg REAL NOT NULL,
            height_cm REAL DEFAULT NULL,
            bmi REAL DEFAULT NULL,
            created_at TEXT DEFAULT '2026-08-02',
            updated_at TEXT DEFAULT '2026-08-02',
            UNIQUE(user_id, recorded_date)
        );
        CREATE INDEX idx_body_measurement_logs_user_date ON body_measurement_logs (user_id, recorded_date);
        CREATE TABLE ai_chat_sessions (
            id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            title TEXT DEFAULT 'Test',
            provider TEXT DEFAULT 'gemini',
            model TEXT DEFAULT 'gemini-3.5-flash-lite',
            is_pinned INTEGER DEFAULT 0,
            created_at TEXT DEFAULT '2026-08-02',
            updated_at TEXT DEFAULT '2026-08-02'
        );
        CREATE TABLE ai_coach_memories (
            id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            category TEXT DEFAULT 'preference',
            exercise_name TEXT DEFAULT '',
            muscle_group TEXT DEFAULT '',
            summary TEXT NOT NULL,
            effective_from TEXT DEFAULT '',
            source TEXT DEFAULT 'auto',
            source_session_id TEXT DEFAULT NULL,
            status TEXT DEFAULT 'active',
            created_at TEXT DEFAULT '2026-08-02',
            updated_at TEXT DEFAULT '2026-08-02'
        );
        CREATE TABLE pending_registrations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            email TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            code TEXT NOT NULL,
            token TEXT NOT NULL UNIQUE,
            expires_at TEXT NOT NULL,
            used INTEGER DEFAULT 0,
            failed_attempts INTEGER DEFAULT 0,
            created_at TEXT DEFAULT '2026-08-02'
        );
        CREATE INDEX idx_pending_registrations_token ON pending_registrations (token);
        """
    )
    prefs = json.dumps({
        "active_program_source": "expert",
        "pr_targets": {"Squat": 140},
        "custom_program_updated_at": "2026-08-08T10:00:00",
        "expert_recommendation": {"name": "PPL", "weeks": [{"days": []}]},
        "expert_program_disabled": False,
    })
    u_nutri = json.dumps({
        "2026-08-01": {"calories": 2500, "protein": 150, "carbs": 300, "fat": 70, "updated_at": "2026-08-01T12:00:00"},
        "2026-08-02": {"calories": 2700, "protein": 160, "carbs": 320, "fat": 75, "updated_at": "2026-08-02T12:00:00"},
    })
    ap_nutri = json.dumps({
        "2026-08-01": {"calories": 2400, "protein": 140, "carbs": 290, "fat": 68, "updated_at": "2026-08-01T09:00:00"},
        "2026-08-03": {"calories": 2600, "protein": 155, "carbs": 310, "fat": 72, "updated_at": "2026-08-03T12:00:00"},
    })
    conn.execute(
        "INSERT INTO users (id, username, email, avatar_url, age, weight, custom_split, dashboard_preferences, daily_nutrition) "
        "VALUES (1, 'ali', 'ali@test.com', 'data:image/png;base64,AAA', 25, 80, '[[]]', ?, ?)",
        (prefs, u_nutri),
    )
    conn.execute(
        "INSERT INTO athlete_profiles (user_id, email, age, weight, custom_split, dashboard_preferences, daily_nutrition) "
        "VALUES (1, 'ali@test.com', 25, 80, '[[]]', ?, ?)",
        (prefs, ap_nutri),
    )
    conn.execute("INSERT INTO body_measurement_logs (user_id, recorded_date, weight_kg) VALUES (1, '2026-08-01', 80.0)")
    conn.execute("INSERT INTO body_measurement_logs (user_id, recorded_date, weight_kg) VALUES (999, '2026-08-01', 75.0)")
    conn.execute("INSERT INTO ai_coach_memories (id, user_id, summary, source_session_id) VALUES ('m1', 1, 'test', 'ghost-session')")
    conn.commit()
    conn.close()

    # İlk çalışma dönüşüm yapar
    res1 = normalize_sqlite_db(legacy_db, backup=False)
    assert res1["already_normalized"] is False
    assert res1["migrated_avatars"] == 1
    assert res1["migrated_nutrition_logs"] == 3  # 08-01 (latest wins: 2500), 08-02, 08-03!
    assert res1["migrated_programs"] == 2
    assert res1["deleted_orphan_body_logs"] == 1
    assert res1["nullified_memory_session_refs"] == 1

    # İkinci çalışma tamamen idempotent olmalı
    res2 = normalize_sqlite_db(legacy_db, backup=False)
    assert res2["already_normalized"] is True

    # Veri doğruluğu kontrolü
    check = sqlite3.connect(legacy_db)
    day1_cal = check.execute("SELECT calories FROM nutrition_logs WHERE user_id = 1 AND log_date = '2026-08-01'").fetchone()[0]
    assert day1_cal == 2500.0
    assert check.execute("SELECT COUNT(*) FROM body_measurement_logs").fetchone()[0] == 1
    assert check.execute("SELECT source_session_id FROM ai_coach_memories WHERE id = 'm1'").fetchone()[0] is None
    check.close()


def test_admin_migration_covers_all_16_tables():
    from migrate_postgres_to_sqlite import SYNC_TABLE_SPECS
    from services.migration_service import ALL_SYNC_TABLES

    expected = {
        "users",
        "athlete_profiles",
        "user_avatars",
        "admin_roles",
        "training_programs",
        "user_preferences",
        "expert_profiles",
        "workouts",
        "nutrition_logs",
        "body_measurement_logs",
        "ai_chat_sessions",
        "ai_chat_messages",
        "ai_coach_memory_settings",
        "ai_coach_memories",
        "ai_coach_daily_usage",
        "support_tickets",
    }
    assert set(ALL_SYNC_TABLES) == expected
    assert len(ALL_SYNC_TABLES) == 16
    assert [spec[0] for spec in SYNC_TABLE_SPECS] == list(ALL_SYNC_TABLES)


def test_admin_migration_dry_run_reports_all_16_tables_with_details(client):
    from models.schemas import AdminMigrateRequest
    from services.migration_service import run_sqlite_to_postgres_migration

    res = run_sqlite_to_postgres_migration(
        AdminMigrateRequest(database_url="postgresql://user:pass@localhost/db", dry_run=True)
    )
    assert res["success"] is True
    assert res["dry_run"] is True
    assert len(res["table_reports"]) == 16
    assert all(r["table"] and r["label"] and r["detail"] for r in res["table_reports"])
    assert any("[TABLE] users (" in line for line in res["logs"])
    assert any("[TABLE] ai_chat_sessions (" in line for line in res["logs"])
    assert any("[TABLE] nutrition_logs (" in line for line in res["logs"])


def test_pull_pg_snapshot_maps_users_by_username_and_is_idempotent(tmp_path):
    from core.database import init_db
    import os
    from migrate_postgres_to_sqlite import merge_pg_snapshot_into_sqlite

    db_path = tmp_path / "target.db"
    prev_db = os.environ.get("DB_PATH")
    os.environ["DB_PATH"] = str(db_path)
    try:
        init_db()
    finally:
        if prev_db is None:
            os.environ.pop("DB_PATH", None)
        else:
            os.environ["DB_PATH"] = prev_db

    # Yerelde 'tur' kullanıcısını id=11 olarak aç
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO users (id, username, email, role, is_admin, is_active) VALUES (11, 'tur', 'tur@test.com', 'athlete', 0, 1)"
    )
    conn.execute("INSERT INTO athlete_profiles (user_id, weight, goal) VALUES (11, 78.0, 'bulk')")
    conn.commit()
    conn.close()

    # Bulutta aynı 'tur' kullanıcısı id=10 olsun!
    pg_snap = {
        "users": [
            {
                "id": 10, "username": "tur", "email": "tur@test.com",
                "password_hash": "", "password_salt": "", "role": "athlete",
                "is_admin": 0, "is_active": 1, "password_changed_at": None,
                "email_changed_at": None, "created_at": "2026-08-01", "updated_at": "2026-08-02",
            }
        ],
        "athlete_profiles": [
            {
                "user_id": 10, "nickname": "Turan", "age": 22, "gender": "male",
                "height": 180.0, "weight": 80.0, "target_weight": 85.0,
                "fitness_level": "Intermediate", "goal": "hypertrophy",
                "days_per_week": 5, "session_time_mins": 75, "stagnation_detected": 0,
                "created_at": "2026-08-01", "updated_at": "2026-08-02",
            }
        ],
        "nutrition_logs": [
            {
                "id": 1, "user_id": 10, "log_date": "2026-12-01",
                "calories": 2600.0, "protein": 160.0, "carbs": 300.0, "fat": 70.0,
                "notes": "bulut", "created_at": "2026-12-01", "updated_at": "2026-12-01",
            }
        ],
        "ai_chat_sessions": [
            {
                "id": "chat-cross-1", "user_id": 10, "title": "Çapraz ID Test",
                "provider": "gemini", "model": "gemini-3.5-flash-lite", "is_pinned": 1,
                "created_at": "2026-12-01", "updated_at": "2026-12-01",
            }
        ],
        "ai_chat_messages": [
            {
                "id": 99, "session_id": "chat-cross-1", "role": "user",
                "content": "Merhaba", "structured_payload": None, "created_at": "2026-12-01",
            }
        ],
        "ai_coach_memories": [
            {
                "id": "mem-cross-1", "user_id": 10, "category": "preference",
                "exercise_name": "Row Machine", "muscle_group": "Sırt",
                "summary": "Row Machine tercih ediyor", "effective_from": "2026-12-01",
                "source": "auto", "source_session_id": "chat-cross-1", "status": "active",
                "created_at": "2026-12-01", "updated_at": "2026-12-01",
            }
        ],
    }

    s1, _src1, tgt1, det1 = merge_pg_snapshot_into_sqlite(pg_snap, db_path)
    assert s1["users"]["inserted"] == 0
    assert s1["athlete_profiles"]["updated"] == 1
    assert s1["nutrition_logs"]["inserted"] == 1
    assert s1["ai_chat_sessions"]["inserted"] == 1
    assert s1["ai_chat_messages"]["inserted"] == 1
    assert s1["ai_coach_memories"]["inserted"] == 1
    assert "tur" in det1["users"]
    assert tgt1["nutrition_logs"] == 1

    # İkinci kez çalıştırıldığında sıfır duplikasyon olmalı
    s2, _src2, tgt2, _det2 = merge_pg_snapshot_into_sqlite(pg_snap, db_path)
    assert s2["users"]["inserted"] == 0
    assert s2["nutrition_logs"]["inserted"] == 0
    assert s2["ai_chat_sessions"]["inserted"] == 0
    assert s2["ai_chat_messages"]["inserted"] == 0
    assert s2["ai_coach_memories"]["inserted"] == 0
    assert tgt2["nutrition_logs"] == 1
    assert tgt2["ai_chat_messages"] == 1

    check = sqlite3.connect(db_path)
    assert check.execute("SELECT user_id FROM nutrition_logs WHERE log_date = '2026-12-01'").fetchone()[0] == 11
    assert check.execute("SELECT user_id FROM ai_coach_memories WHERE id = 'mem-cross-1'").fetchone()[0] == 11
    assert check.execute("PRAGMA foreign_key_check").fetchall() == []
    check.close()


def test_init_db_preserves_admin_password_hash_when_unchanged(client):
    from core.config import ADMIN_USERNAME
    from core.database import init_db

    conn = get_db()
    before_hash = conn.execute(
        "SELECT password_hash FROM users WHERE username = ?", (ADMIN_USERNAME,)
    ).fetchone()[0]
    conn.close()

    init_db()

    conn = get_db()
    after_hash = conn.execute(
        "SELECT password_hash FROM users WHERE username = ?", (ADMIN_USERNAME,)
    ).fetchone()[0]
    conn.close()

    assert before_hash
    assert after_hash == before_hash
