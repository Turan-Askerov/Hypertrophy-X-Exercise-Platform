#!/usr/bin/env python3
"""Hypertrophy-X v4.2 SQLite -> Neon PostgreSQL silmeden tam birleştirme aracı (Pragmatik 3NF).

Kurallar:
- Kaynak SQLite veritabanı salt-okunur açılır ve asla değiştirilmez.
- Neon'da yalnız bulunan kayıtlar silinmez veya değiştirilmez.
- Tüm 16 veri tablosu (`users`, `athlete_profiles`, `user_avatars`, `admin_roles`,
  `training_programs`, `user_preferences`, `expert_profiles`, `workouts`,
  `nutrition_logs`, `body_measurement_logs`, `ai_chat_sessions`, `ai_chat_messages`,
  `ai_coach_memory_settings`, `ai_coach_memories`, `ai_coach_daily_usage`,
  `support_tickets`) username -> user_id eşlemesiyle idempotent olarak birleştirilir.
- Expand-safe çalışır: eski PostgreSQL sütunlarına dokunmaz ve DROP COLUMN çalıştırmaz.
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable

try:
    import psycopg
except ImportError as exc:
    raise SystemExit("psycopg yüklü değil. Önce: pip install -r requirements.txt") from exc

from postgres_schema import POSTGRES_SCHEMA_STATEMENTS

USER_COLUMNS = (
    "username", "email", "password_hash", "password_salt", "role",
    "is_admin", "is_active", "password_changed_at", "email_changed_at",
    "created_at", "updated_at",
)
ATHLETE_COLUMNS = (
    "nickname", "age", "gender", "height", "weight", "target_weight",
    "fitness_level", "goal", "days_per_week", "session_time_mins",
    "stagnation_detected", "created_at", "updated_at",
)
ADMIN_ROLE_COLUMNS = (
    "role_title", "permissions_json", "last_login", "created_at", "updated_at",
)
TRAINING_PROGRAM_COLUMNS = (
    "source", "is_active", "is_disabled", "weeks_json", "meta_json", "created_at", "updated_at",
)
USER_PREFERENCES_COLUMNS = (
    "active_program_source", "pr_targets_json", "custom_session_types_json",
    "exercise_preferences_json", "equipment_preferences_json", "notifications_json",
    "extra_json", "schema_version", "updated_at",
)
WORKOUT_COLUMNS = (
    "date", "session_type", "notes", "gym_id", "gym_name", "duration_seconds",
    "rest_time_seconds", "entry_mode", "total_volume", "exercises", "created_at",
)
PROFILE_COLUMNS = (
    "target_muscles_json", "doms_daily_json", "gym_equipment_json", "injuries_json",
    "rpe_checkins_json", "created_at", "updated_at",
)
NUTRITION_COLUMNS = (
    "log_date", "calories", "protein", "carbs", "fat", "notes", "created_at", "updated_at",
)
BODY_LOG_COLUMNS = (
    "recorded_date", "weight_kg", "height_cm", "bmi", "created_at", "updated_at",
)
AI_SESSION_COLUMNS = (
    "id", "title", "provider", "model", "is_pinned", "created_at", "updated_at",
)
AI_MESSAGE_COLUMNS = (
    "session_id", "role", "content", "structured_payload", "created_at",
)
AI_MEMORY_SETTINGS_COLUMNS = (
    "memory_enabled", "personal_profile_notes", "coach_instructions",
    "explanation_level", "coach_tone", "athlete_profile_json",
    "analysis_range", "include_health", "include_nutrition", "updated_at",
)
AI_MEMORY_COLUMNS = (
    "id", "category", "exercise_name", "muscle_group", "summary",
    "effective_from", "source", "source_session_id", "status",
    "created_at", "updated_at",
)
AI_DAILY_USAGE_COLUMNS = (
    "usage_date", "message_count", "updated_at",
)
SUPPORT_TICKET_COLUMNS = (
    "username", "user_email", "category", "subject", "message",
    "metadata_json", "attachment_data", "attachment_name",
    "status", "admin_note", "email_sent", "created_at", "updated_at",
)

USER_COMPARE_COLUMNS = tuple(c for c in USER_COLUMNS if c not in {"created_at", "updated_at"})
ATHLETE_COMPARE_COLUMNS = tuple(c for c in ATHLETE_COLUMNS if c not in {"created_at", "updated_at"})
PROFILE_COMPARE_COLUMNS = tuple(c for c in PROFILE_COLUMNS if c not in {"created_at", "updated_at"})
WORKOUT_COMPARE_COLUMNS = tuple(c for c in WORKOUT_COLUMNS if c != "created_at")

DEFAULTS: dict[str, Any] = {
    "email": "", "password_hash": "", "password_salt": "", "role": "athlete",
    "is_admin": 0, "is_active": 1, "password_changed_at": None, "email_changed_at": None,
    "nickname": "", "age": 0, "gender": "male", "height": 170.0, "weight": 70.0,
    "target_weight": None, "fitness_level": "Beginner", "goal": "bulk",
    "days_per_week": 4, "session_time_mins": 60, "stagnation_detected": 0,
    "role_title": "Sistem Yöneticisi", "permissions_json": '["all"]', "last_login": None,
    "is_active_prog": 0, "is_disabled": 0, "weeks_json": "[]", "meta_json": "{}",
    "active_program_source": "", "pr_targets_json": "{}", "custom_session_types_json": "[]",
    "exercise_preferences_json": "{}", "equipment_preferences_json": "{}",
    "notifications_json": "{}", "extra_json": "{}", "schema_version": 1,
    "notes": "", "gym_id": None, "gym_name": "", "duration_seconds": 0,
    "rest_time_seconds": 0, "entry_mode": "live", "total_volume": 0.0, "exercises": "[]",
    "target_muscles_json": "{}", "doms_daily_json": "{}", "gym_equipment_json": "[]",
    "injuries_json": "[]", "rpe_checkins_json": "[]",
    "calories": 0.0, "protein": 0.0, "carbs": 0.0, "fat": 0.0,
    "height_cm": None, "bmi": None,
    "title": "Yeni Antrenman Analizi", "provider": "gemini",
    "model": "gemini-3.5-flash-lite", "is_pinned": 0, "structured_payload": None,
    "memory_enabled": 1, "personal_profile_notes": "", "coach_instructions": "",
    "explanation_level": "simple", "coach_tone": "supportive",
    "athlete_profile_json": "{}", "analysis_range": "3months",
    "include_health": 1, "include_nutrition": 1,
    "category": "preference", "exercise_name": "", "muscle_group": "",
    "effective_from": "", "source": "auto", "source_session_id": None, "status": "active",
    "message_count": 0,
    "username": "", "user_email": "", "subject": "", "message": "",
    "metadata_json": "{}", "attachment_data": None, "attachment_name": "",
    "admin_note": "", "email_sent": 0,
}

SEQUENCE_TABLES = (
    "users",
    "workouts",
    "training_programs",
    "nutrition_logs",
    "body_measurement_logs",
    "ai_chat_messages",
    "support_tickets",
    "pending_registrations",
    "password_resets",
    "security_verifications",
)


def load_local_environment() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(Path(__file__).with_name(".env"), override=False)


def parse_args() -> argparse.Namespace:
    load_local_environment()
    parser = argparse.ArgumentParser(description="Hypertrophy-X verisini Neon'a silmeden birleştirir.")
    parser.add_argument(
        "--sqlite-path",
        default=str(Path(__file__).with_name("hypertrophy.db")),
        help="Korunacak SQLite dosyası (varsayılan: backend/hypertrophy.db)",
    )
    parser.add_argument(
        "--database-url",
        default=os.getenv("DATABASE_URL", ""),
        help="PostgreSQL bağlantı adresi (direct / non-pooled önerilir)",
    )
    parser.add_argument(
        "--migration-key",
        default="hypertrophy-x-v4.1",
        help="Aynı SQLite kaynağı için sabit eşleme anahtarı",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Yalnız kaynak sayımlarını denetler; Neon'a yazmaz.",
    )
    return parser.parse_args()


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        is not None
    )


def sqlite_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}


def read_rows(
    conn: sqlite3.Connection,
    table: str,
    required: set[str],
    columns: tuple[str, ...],
) -> list[dict[str, Any]]:
    if not table_exists(conn, table):
        return []
    available = sqlite_columns(conn, table)
    missing_required = required - available
    if missing_required:
        raise RuntimeError(
            f"SQLite {table} tablosunda zorunlu alanlar eksik: {', '.join(sorted(missing_required))}"
        )
    selected = sorted(required | (set(columns) & available))
    order_column = "id" if "id" in available else ("user_id" if "user_id" in available else selected[0])
    rows = conn.execute(
        f'SELECT {", ".join(selected)} FROM "{table}" ORDER BY {order_column}'
    ).fetchall()
    normalized: list[dict[str, Any]] = []
    for row in rows:
        value = dict(row)
        for column in columns:
            if value.get(column) is None and column in DEFAULTS:
                value[column] = DEFAULTS[column]
        normalized.append(value)
    return normalized


_ISO_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")


def comparable(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, str) and _ISO_TS_RE.match(value):
        norm = value.replace(" ", "T", 1)
        if norm.endswith("+00:00"):
            norm = norm[:-6] + "Z"
        return norm
    return value


def values_equal(target: dict[str, Any], source: dict[str, Any], columns: Iterable[str]) -> bool:
    return all(comparable(target.get(column)) == comparable(source.get(column)) for column in columns)


def create_mapping_tables(cursor) -> None:
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS sqlite_workout_migration_map (
            migration_key TEXT NOT NULL,
            source_workout_id BIGINT NOT NULL,
            target_workout_id BIGINT NOT NULL REFERENCES workouts(id) ON DELETE CASCADE,
            PRIMARY KEY (migration_key, source_workout_id)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS sqlite_ai_message_migration_map (
            migration_key TEXT NOT NULL,
            source_message_id BIGINT NOT NULL,
            target_message_id BIGINT NOT NULL REFERENCES ai_chat_messages(id) ON DELETE CASCADE,
            PRIMARY KEY (migration_key, source_message_id)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS sqlite_support_ticket_migration_map (
            migration_key TEXT NOT NULL,
            source_ticket_id BIGINT NOT NULL,
            target_ticket_id BIGINT NOT NULL REFERENCES support_tickets(id) ON DELETE CASCADE,
            PRIMARY KEY (migration_key, source_ticket_id)
        )
        """
    )


def create_mapping_table(cursor) -> None:
    create_mapping_tables(cursor)


def insert_row(cursor, table: str, columns: tuple[str, ...], values: tuple[Any, ...]) -> int:
    placeholders = ", ".join(["%s"] * len(columns))
    cursor.execute(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders}) RETURNING id",
        values,
    )
    return int(cursor.fetchone()[0])


def upsert_user(cursor, row: dict[str, Any]) -> tuple[int, str]:
    cursor.execute(
        f"SELECT id, {', '.join(USER_COLUMNS)} FROM users WHERE username = %s",
        (row["username"],),
    )
    existing = cursor.fetchone()
    if not existing:
        return insert_row(cursor, "users", USER_COLUMNS, tuple(row[c] for c in USER_COLUMNS)), "inserted"
    target = dict(zip(("id",) + USER_COLUMNS, existing))
    if values_equal(target, row, USER_COMPARE_COLUMNS):
        return int(target["id"]), "unchanged"
    update_cols = [c for c in USER_COLUMNS if c != "username"]
    assignments = ", ".join(f"{c} = %s" for c in update_cols)
    cursor.execute(
        f"UPDATE users SET {assignments} WHERE id = %s",
        tuple(row[c] for c in update_cols) + (target["id"],),
    )
    return int(target["id"]), "updated"


def upsert_athlete_profile(cursor, target_user_id: int, row: dict[str, Any]) -> str:
    cursor.execute(
        f"SELECT {', '.join(ATHLETE_COLUMNS)} FROM athlete_profiles WHERE user_id = %s",
        (target_user_id,),
    )
    existing = cursor.fetchone()
    if not existing:
        cols = ("user_id",) + ATHLETE_COLUMNS
        placeholders = ", ".join(["%s"] * len(cols))
        cursor.execute(
            f"INSERT INTO athlete_profiles ({', '.join(cols)}) VALUES ({placeholders})",
            (target_user_id,) + tuple(row.get(c, DEFAULTS.get(c)) for c in ATHLETE_COLUMNS),
        )
        return "inserted"
    target = dict(zip(ATHLETE_COLUMNS, existing))
    if values_equal(target, row, ATHLETE_COMPARE_COLUMNS):
        return "unchanged"
    assignments = ", ".join(f"{c} = %s" for c in ATHLETE_COLUMNS)
    cursor.execute(
        f"UPDATE athlete_profiles SET {assignments} WHERE user_id = %s",
        tuple(row.get(c, DEFAULTS.get(c)) for c in ATHLETE_COLUMNS) + (target_user_id,),
    )
    return "updated"


def upsert_user_avatar(cursor, target_user_id: int, row: dict[str, Any]) -> str:
    avatar_data = str(row.get("avatar_data") or "").strip()
    if not avatar_data:
        return "unchanged"
    cursor.execute("SELECT avatar_data FROM user_avatars WHERE user_id = %s", (target_user_id,))
    existing = cursor.fetchone()
    if not existing:
        cursor.execute(
            "INSERT INTO user_avatars (user_id, avatar_data, updated_at) VALUES (%s, %s, %s)",
            (target_user_id, avatar_data, row.get("updated_at")),
        )
        return "inserted"
    if existing[0] == avatar_data:
        return "unchanged"
    cursor.execute(
        "UPDATE user_avatars SET avatar_data = %s, updated_at = %s WHERE user_id = %s",
        (avatar_data, row.get("updated_at"), target_user_id),
    )
    return "updated"


def upsert_admin_role(cursor, target_user_id: int, row: dict[str, Any]) -> str:
    cursor.execute(
        f"SELECT {', '.join(ADMIN_ROLE_COLUMNS)} FROM admin_roles WHERE user_id = %s",
        (target_user_id,),
    )
    existing = cursor.fetchone()
    if not existing:
        cols = ("user_id",) + ADMIN_ROLE_COLUMNS
        cursor.execute(
            f"INSERT INTO admin_roles ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
            (target_user_id,) + tuple(row.get(c, DEFAULTS.get(c)) for c in ADMIN_ROLE_COLUMNS),
        )
        return "inserted"
    target = dict(zip(ADMIN_ROLE_COLUMNS, existing))
    cmp_cols = ("role_title", "permissions_json", "last_login")
    if values_equal(target, row, cmp_cols):
        return "unchanged"
    assignments = ", ".join(f"{c} = %s" for c in ADMIN_ROLE_COLUMNS)
    cursor.execute(
        f"UPDATE admin_roles SET {assignments} WHERE user_id = %s",
        tuple(row.get(c, DEFAULTS.get(c)) for c in ADMIN_ROLE_COLUMNS) + (target_user_id,),
    )
    return "updated"


def upsert_training_program(cursor, target_user_id: int, row: dict[str, Any]) -> str:
    source = str(row["source"])
    cursor.execute(
        "SELECT id, is_active, is_disabled, weeks_json, meta_json FROM training_programs WHERE user_id = %s AND source = %s",
        (target_user_id, source),
    )
    existing = cursor.fetchone()
    if not existing:
        cols = ("user_id",) + TRAINING_PROGRAM_COLUMNS
        cursor.execute(
            f"INSERT INTO training_programs ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
            (target_user_id,) + tuple(row.get(c, DEFAULTS.get(c)) for c in TRAINING_PROGRAM_COLUMNS),
        )
        return "inserted"
    target = dict(zip(("id", "is_active", "is_disabled", "weeks_json", "meta_json"), existing))
    if values_equal(target, row, ("is_active", "is_disabled", "weeks_json", "meta_json")):
        return "unchanged"
    cursor.execute(
        """
        UPDATE training_programs
        SET is_active = %s, is_disabled = %s, weeks_json = %s, meta_json = %s, updated_at = %s
        WHERE id = %s
        """,
        (
            row["is_active"], row["is_disabled"], row["weeks_json"],
            row["meta_json"], row["updated_at"], target["id"],
        ),
    )
    return "updated"


def upsert_user_preferences(cursor, target_user_id: int, row: dict[str, Any]) -> str:
    cursor.execute(
        f"SELECT {', '.join(USER_PREFERENCES_COLUMNS)} FROM user_preferences WHERE user_id = %s",
        (target_user_id,),
    )
    existing = cursor.fetchone()
    if not existing:
        cols = ("user_id",) + USER_PREFERENCES_COLUMNS
        cursor.execute(
            f"INSERT INTO user_preferences ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
            (target_user_id,) + tuple(row.get(c, DEFAULTS.get(c)) for c in USER_PREFERENCES_COLUMNS),
        )
        return "inserted"
    target = dict(zip(USER_PREFERENCES_COLUMNS, existing))
    cmp_cols = tuple(c for c in USER_PREFERENCES_COLUMNS if c != "updated_at")
    if values_equal(target, row, cmp_cols):
        return "unchanged"
    assignments = ", ".join(f"{c} = %s" for c in USER_PREFERENCES_COLUMNS)
    cursor.execute(
        f"UPDATE user_preferences SET {assignments} WHERE user_id = %s",
        tuple(row.get(c, DEFAULTS.get(c)) for c in USER_PREFERENCES_COLUMNS) + (target_user_id,),
    )
    return "updated"


def upsert_profile(cursor, target_user_id: int, row: dict[str, Any]) -> str:
    cursor.execute(
        f"SELECT {', '.join(PROFILE_COLUMNS)} FROM expert_profiles WHERE user_id = %s",
        (target_user_id,),
    )
    existing = cursor.fetchone()
    if not existing:
        cols = ("user_id",) + PROFILE_COLUMNS
        cursor.execute(
            f"INSERT INTO expert_profiles ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
            (target_user_id,) + tuple(row[c] for c in PROFILE_COLUMNS),
        )
        return "inserted"
    target = dict(zip(PROFILE_COLUMNS, existing))
    if values_equal(target, row, PROFILE_COMPARE_COLUMNS):
        return "unchanged"
    assignments = ", ".join(f"{c} = %s" for c in PROFILE_COLUMNS)
    cursor.execute(
        f"UPDATE expert_profiles SET {assignments} WHERE user_id = %s",
        tuple(row[c] for c in PROFILE_COLUMNS) + (target_user_id,),
    )
    return "updated"


def workout_matches(cursor, target_workout_id: int, target_user_id: int, row: dict[str, Any]) -> bool:
    cursor.execute(
        f"SELECT user_id, {', '.join(WORKOUT_COLUMNS)} FROM workouts WHERE id = %s",
        (target_workout_id,),
    )
    existing = cursor.fetchone()
    if not existing:
        return False
    target = dict(zip(("user_id",) + WORKOUT_COLUMNS, existing))
    return int(target["user_id"]) == target_user_id and values_equal(target, row, WORKOUT_COMPARE_COLUMNS)


def update_workout(cursor, target_workout_id: int, target_user_id: int, row: dict[str, Any]) -> None:
    assignments = ", ".join(["user_id = %s"] + [f"{c} = %s" for c in WORKOUT_COLUMNS])
    cursor.execute(
        f"UPDATE workouts SET {assignments} WHERE id = %s",
        (target_user_id,) + tuple(row[c] for c in WORKOUT_COLUMNS) + (target_workout_id,),
    )


def map_workout(cursor, migration_key: str, source_workout_id: int, target_workout_id: int) -> None:
    cursor.execute(
        "INSERT INTO sqlite_workout_migration_map (migration_key, source_workout_id, target_workout_id) "
        "VALUES (%s, %s, %s) ON CONFLICT (migration_key, source_workout_id) DO NOTHING",
        (migration_key, source_workout_id, target_workout_id),
    )


def merge_workout(
    cursor,
    migration_key: str,
    source_workout_id: int,
    target_user_id: int,
    row: dict[str, Any],
) -> str:
    cursor.execute(
        "SELECT target_workout_id FROM sqlite_workout_migration_map "
        "WHERE migration_key = %s AND source_workout_id = %s",
        (migration_key, source_workout_id),
    )
    mapped = cursor.fetchone()
    if mapped:
        target_workout_id = int(mapped[0])
        if workout_matches(cursor, target_workout_id, target_user_id, row):
            return "unchanged"
        update_workout(cursor, target_workout_id, target_user_id, row)
        return "updated"

    cursor.execute("SELECT user_id FROM workouts WHERE id = %s", (source_workout_id,))
    same_id = cursor.fetchone()
    if same_id and int(same_id[0]) == target_user_id:
        if workout_matches(cursor, source_workout_id, target_user_id, row):
            map_workout(cursor, migration_key, source_workout_id, source_workout_id)
            return "unchanged"
        update_workout(cursor, source_workout_id, target_user_id, row)
        map_workout(cursor, migration_key, source_workout_id, source_workout_id)
        return "updated"

    target_workout_id = insert_row(
        cursor,
        "workouts",
        ("user_id",) + WORKOUT_COLUMNS,
        (target_user_id,) + tuple(row[c] for c in WORKOUT_COLUMNS),
    )
    map_workout(cursor, migration_key, source_workout_id, target_workout_id)
    return "inserted"


def upsert_nutrition_log(cursor, target_user_id: int, row: dict[str, Any]) -> str:
    log_date = str(row["log_date"])
    cursor.execute(
        "SELECT id, calories, protein, carbs, fat, notes FROM nutrition_logs WHERE user_id = %s AND log_date = %s",
        (target_user_id, log_date),
    )
    existing = cursor.fetchone()
    if not existing:
        cols = ("user_id",) + NUTRITION_COLUMNS
        cursor.execute(
            f"INSERT INTO nutrition_logs ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
            (target_user_id,) + tuple(row.get(c, DEFAULTS.get(c)) for c in NUTRITION_COLUMNS),
        )
        return "inserted"
    target = dict(zip(("id", "calories", "protein", "carbs", "fat", "notes"), existing))
    if values_equal(target, row, ("calories", "protein", "carbs", "fat", "notes")):
        return "unchanged"
    cursor.execute(
        """
        UPDATE nutrition_logs
        SET calories = %s, protein = %s, carbs = %s, fat = %s, notes = %s, updated_at = %s
        WHERE id = %s
        """,
        (row["calories"], row["protein"], row["carbs"], row["fat"], row["notes"], row["updated_at"], target["id"]),
    )
    return "updated"


def upsert_body_log(cursor, target_user_id: int, row: dict[str, Any]) -> str:
    recorded_date = str(row["recorded_date"])
    cursor.execute(
        "SELECT id, weight_kg, height_cm, bmi FROM body_measurement_logs WHERE user_id = %s AND recorded_date = %s",
        (target_user_id, recorded_date),
    )
    existing = cursor.fetchone()
    if not existing:
        cols = ("user_id",) + BODY_LOG_COLUMNS
        cursor.execute(
            f"INSERT INTO body_measurement_logs ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
            (target_user_id,) + tuple(row.get(c, DEFAULTS.get(c)) for c in BODY_LOG_COLUMNS),
        )
        return "inserted"
    target = dict(zip(("id", "weight_kg", "height_cm", "bmi"), existing))
    if values_equal(target, row, ("weight_kg", "height_cm", "bmi")):
        return "unchanged"
    cursor.execute(
        "UPDATE body_measurement_logs SET weight_kg = %s, height_cm = %s, bmi = %s, updated_at = %s WHERE id = %s",
        (row["weight_kg"], row["height_cm"], row["bmi"], row["updated_at"], target["id"]),
    )
    return "updated"


def upsert_ai_session(cursor, target_user_id: int, row: dict[str, Any]) -> str:
    sid = str(row["id"])
    cursor.execute(
        "SELECT user_id, title, provider, model, is_pinned FROM ai_chat_sessions WHERE id = %s",
        (sid,),
    )
    existing = cursor.fetchone()
    if not existing:
        cols = ("id", "user_id", "title", "provider", "model", "is_pinned", "created_at", "updated_at")
        cursor.execute(
            f"INSERT INTO ai_chat_sessions ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
            (sid, target_user_id, row["title"], row["provider"], row["model"], row["is_pinned"], row["created_at"], row["updated_at"]),
        )
        return "inserted"
    target = dict(zip(("user_id", "title", "provider", "model", "is_pinned"), existing))
    if int(target["user_id"]) == target_user_id and values_equal(target, row, ("title", "provider", "model", "is_pinned")):
        return "unchanged"
    cursor.execute(
        "UPDATE ai_chat_sessions SET user_id = %s, title = %s, provider = %s, model = %s, is_pinned = %s, updated_at = %s WHERE id = %s",
        (target_user_id, row["title"], row["provider"], row["model"], row["is_pinned"], row["updated_at"], sid),
    )
    return "updated"


def merge_ai_message(cursor, migration_key: str, source_msg_id: int, row: dict[str, Any]) -> str:
    cursor.execute(
        "SELECT target_message_id FROM sqlite_ai_message_migration_map "
        "WHERE migration_key = %s AND source_message_id = %s",
        (migration_key, source_msg_id),
    )
    mapped = cursor.fetchone()
    if mapped:
        return "unchanged"

    # Check if an identical message already exists in target session (prevents dupes even without map)
    cursor.execute(
        "SELECT id FROM ai_chat_messages WHERE session_id = %s AND role = %s AND content = %s LIMIT 1",
        (row["session_id"], row["role"], row["content"]),
    )
    same_msg = cursor.fetchone()
    if same_msg:
        target_msg_id = int(same_msg[0])
        cursor.execute(
            "INSERT INTO sqlite_ai_message_migration_map (migration_key, source_message_id, target_message_id) "
            "VALUES (%s, %s, %s) ON CONFLICT (migration_key, source_message_id) DO NOTHING",
            (migration_key, source_msg_id, target_msg_id),
        )
        return "unchanged"

    target_msg_id = insert_row(
        cursor,
        "ai_chat_messages",
        AI_MESSAGE_COLUMNS,
        tuple(row.get(c, DEFAULTS.get(c)) for c in AI_MESSAGE_COLUMNS),
    )
    cursor.execute(
        "INSERT INTO sqlite_ai_message_migration_map (migration_key, source_message_id, target_message_id) "
        "VALUES (%s, %s, %s) ON CONFLICT (migration_key, source_message_id) DO NOTHING",
        (migration_key, source_msg_id, target_msg_id),
    )
    return "inserted"


def smart_merge_ai_memory_settings(cursor, target_user_id: int, row: dict[str, Any]) -> str:
    """Neon'daki boş alanları SQLite'taki dolu kişisel not ve ayarlarla doldurur."""
    cursor.execute(
        f"SELECT {', '.join(AI_MEMORY_SETTINGS_COLUMNS)} FROM ai_coach_memory_settings WHERE user_id = %s",
        (target_user_id,),
    )
    existing = cursor.fetchone()
    if not existing:
        cols = ("user_id",) + AI_MEMORY_SETTINGS_COLUMNS
        cursor.execute(
            f"INSERT INTO ai_coach_memory_settings ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
            (target_user_id,) + tuple(row.get(c, DEFAULTS.get(c)) for c in AI_MEMORY_SETTINGS_COLUMNS),
        )
        return "inserted"

    target = dict(zip(AI_MEMORY_SETTINGS_COLUMNS, existing))
    merged = dict(target)
    changed = False

    # Metin ve JSON alanlarında yalnızca Neon boşsa SQLite değerini al
    for text_col in ("personal_profile_notes", "coach_instructions"):
        t_val = str(target.get(text_col) or "").strip()
        s_val = str(row.get(text_col) or "").strip()
        if not t_val and s_val:
            merged[text_col] = row[text_col]
            changed = True

    t_ap = str(target.get("athlete_profile_json") or "{}").strip()
    s_ap = str(row.get("athlete_profile_json") or "{}").strip()
    if t_ap in ("", "{}") and s_ap not in ("", "{}"):
        merged["athlete_profile_json"] = row["athlete_profile_json"]
        changed = True

    if not changed:
        return "unchanged"

    assignments = ", ".join(f"{c} = %s" for c in AI_MEMORY_SETTINGS_COLUMNS)
    cursor.execute(
        f"UPDATE ai_coach_memory_settings SET {assignments} WHERE user_id = %s",
        tuple(merged[c] for c in AI_MEMORY_SETTINGS_COLUMNS) + (target_user_id,),
    )
    return "updated"


def upsert_ai_memory(
    cursor,
    target_user_id: int,
    row: dict[str, Any],
    valid_session_ids: set[str],
) -> str:
    mid = str(row["id"])
    raw_sid = str(row.get("source_session_id") or "").strip()
    source_session_id = raw_sid if raw_sid and raw_sid in valid_session_ids else None

    cursor.execute(
        "SELECT user_id, category, exercise_name, muscle_group, summary, status, source_session_id "
        "FROM ai_coach_memories WHERE id = %s",
        (mid,),
    )
    existing = cursor.fetchone()
    if not existing:
        cols = ("user_id",) + AI_MEMORY_COLUMNS
        vals = (
            target_user_id,
            mid,
            row["category"],
            row["exercise_name"],
            row["muscle_group"],
            row["summary"],
            row["effective_from"],
            row["source"],
            source_session_id,
            row["status"],
            row["created_at"],
            row["updated_at"],
        )
        cursor.execute(
            f"INSERT INTO ai_coach_memories ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
            vals,
        )
        return "inserted"
    target = dict(zip(("user_id", "category", "exercise_name", "muscle_group", "summary", "status", "source_session_id"), existing))
    if (
        int(target["user_id"]) == target_user_id
        and target["summary"] == row["summary"]
        and target["status"] == row["status"]
        and target["source_session_id"] == source_session_id
    ):
        return "unchanged"
    cursor.execute(
        """
        UPDATE ai_coach_memories
        SET user_id = %s, category = %s, exercise_name = %s, muscle_group = %s,
            summary = %s, effective_from = %s, source = %s, source_session_id = %s,
            status = %s, updated_at = %s
        WHERE id = %s
        """,
        (
            target_user_id, row["category"], row["exercise_name"], row["muscle_group"],
            row["summary"], row["effective_from"], row["source"], source_session_id,
            row["status"], row["updated_at"], mid,
        ),
    )
    return "updated"


def upsert_ai_daily_usage(cursor, target_user_id: int, row: dict[str, Any]) -> str:
    usage_date = str(row["usage_date"])
    src_count = int(row.get("message_count") or 0)
    cursor.execute(
        "SELECT message_count FROM ai_coach_daily_usage WHERE user_id = %s AND usage_date = %s",
        (target_user_id, usage_date),
    )
    existing = cursor.fetchone()
    if not existing:
        cursor.execute(
            "INSERT INTO ai_coach_daily_usage (user_id, usage_date, message_count, updated_at) VALUES (%s, %s, %s, %s)",
            (target_user_id, usage_date, src_count, row["updated_at"]),
        )
        return "inserted"
    tgt_count = int(existing[0] or 0)
    if src_count <= tgt_count:
        return "unchanged"
    cursor.execute(
        "UPDATE ai_coach_daily_usage SET message_count = %s, updated_at = %s WHERE user_id = %s AND usage_date = %s",
        (src_count, row["updated_at"], target_user_id, usage_date),
    )
    return "updated"


def merge_support_ticket(
    cursor,
    migration_key: str,
    source_ticket_id: int,
    target_user_id: int,
    row: dict[str, Any],
) -> str:
    cursor.execute(
        "SELECT target_ticket_id FROM sqlite_support_ticket_migration_map "
        "WHERE migration_key = %s AND source_ticket_id = %s",
        (migration_key, source_ticket_id),
    )
    if cursor.fetchone():
        return "unchanged"

    cursor.execute(
        "SELECT id FROM support_tickets WHERE user_id = %s AND category = %s AND subject = %s AND message = %s LIMIT 1",
        (target_user_id, row["category"], row["subject"], row["message"]),
    )
    existing = cursor.fetchone()
    if existing:
        target_ticket_id = int(existing[0])
        cursor.execute(
            "INSERT INTO sqlite_support_ticket_migration_map (migration_key, source_ticket_id, target_ticket_id) "
            "VALUES (%s, %s, %s) ON CONFLICT (migration_key, source_ticket_id) DO NOTHING",
            (migration_key, source_ticket_id, target_ticket_id),
        )
        return "unchanged"

    target_ticket_id = insert_row(
        cursor,
        "support_tickets",
        ("user_id",) + SUPPORT_TICKET_COLUMNS,
        (target_user_id,) + tuple(row.get(c, DEFAULTS.get(c)) for c in SUPPORT_TICKET_COLUMNS),
    )
    cursor.execute(
        "INSERT INTO sqlite_support_ticket_migration_map (migration_key, source_ticket_id, target_ticket_id) "
        "VALUES (%s, %s, %s) ON CONFLICT (migration_key, source_ticket_id) DO NOTHING",
        (migration_key, source_ticket_id, target_ticket_id),
    )
    return "inserted"


def sync_postgres_sequences(cursor) -> None:
    for table in SEQUENCE_TABLES:
        cursor.execute("SELECT pg_get_serial_sequence(%s, 'id')", (table,))
        seq_row = cursor.fetchone()
        if not seq_row or not seq_row[0]:
            continue
        seq_name = seq_row[0]
        cursor.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}")
        max_id = int(cursor.fetchone()[0] or 0)
        if max_id > 0:
            cursor.execute("SELECT setval(%s, %s, true)", (seq_name, max_id))


def increment(summary: dict[str, dict[str, int]], group: str, action: str) -> None:
    if group not in summary:
        summary[group] = {"inserted": 0, "updated": 0, "unchanged": 0, "skipped_orphan": 0}
    summary[group][action] = summary[group].get(action, 0) + 1


def read_sqlite_snapshot(sqlite_path: Path) -> dict[str, list[dict[str, Any]]]:
    source = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    try:
        return {
            "users": read_rows(source, "users", {"id", "username"}, USER_COLUMNS),
            "athlete_profiles": read_rows(source, "athlete_profiles", {"user_id"}, ATHLETE_COLUMNS),
            "user_avatars": read_rows(source, "user_avatars", {"user_id", "avatar_data"}, ("updated_at",)),
            "admin_roles": read_rows(source, "admin_roles", {"user_id"}, ADMIN_ROLE_COLUMNS),
            "training_programs": read_rows(source, "training_programs", {"id", "user_id", "source"}, TRAINING_PROGRAM_COLUMNS),
            "user_preferences": read_rows(source, "user_preferences", {"user_id"}, USER_PREFERENCES_COLUMNS),
            "expert_profiles": read_rows(source, "expert_profiles", {"user_id"}, PROFILE_COLUMNS),
            "workouts": read_rows(source, "workouts", {"id", "user_id"}, WORKOUT_COLUMNS),
            "nutrition_logs": read_rows(source, "nutrition_logs", {"id", "user_id", "log_date"}, NUTRITION_COLUMNS),
            "body_measurement_logs": read_rows(source, "body_measurement_logs", {"id", "user_id", "recorded_date"}, BODY_LOG_COLUMNS),
            "ai_chat_sessions": read_rows(source, "ai_chat_sessions", {"id", "user_id"}, AI_SESSION_COLUMNS),
            "ai_chat_messages": read_rows(source, "ai_chat_messages", {"id", "session_id", "role", "content"}, AI_MESSAGE_COLUMNS),
            "ai_coach_memory_settings": read_rows(source, "ai_coach_memory_settings", {"user_id"}, AI_MEMORY_SETTINGS_COLUMNS),
            "ai_coach_memories": read_rows(source, "ai_coach_memories", {"id", "user_id", "summary"}, AI_MEMORY_COLUMNS),
            "ai_coach_daily_usage": read_rows(source, "ai_coach_daily_usage", {"user_id", "usage_date"}, AI_DAILY_USAGE_COLUMNS),
            "support_tickets": read_rows(source, "support_tickets", {"id", "user_id", "category", "message"}, SUPPORT_TICKET_COLUMNS),
        }
    finally:
        source.close()


def build_table_details(snap: dict[str, list[dict[str, Any]]]) -> dict[str, str]:
    """Her tablo için hassas veri (parola/hash/e-posta) içermeyen eşleştirme özeti üretir."""
    details: dict[str, str] = {}

    users = snap.get("users", [])
    usernames = [str(r.get("username") or "").strip() for r in users if r.get("username")]
    if usernames:
        sample = ", ".join(usernames[:5])
        suffix = f" +{len(usernames) - 5}" if len(usernames) > 5 else ""
        details["users"] = f"{len(users)} hesap ({sample}{suffix})"
    else:
        details["users"] = "0 hesap"

    athletes = snap.get("athlete_profiles", [])
    goals = sorted({str(r.get("goal") or "").strip() for r in athletes if r.get("goal")})
    goal_txt = f" — hedefler: {', '.join(goals[:4])}" if goals else ""
    details["athlete_profiles"] = f"{len(athletes)} sporcu profili{goal_txt}"

    avatars = snap.get("user_avatars", [])
    details["user_avatars"] = f"{len(avatars)} profil fotoğrafı"

    admins = snap.get("admin_roles", [])
    roles = sorted({str(r.get("role_title") or "").strip() for r in admins if r.get("role_title")})
    details["admin_roles"] = f"{len(admins)} yönetici rolü" + (f" ({', '.join(roles[:2])})" if roles else "")

    progs = snap.get("training_programs", [])
    custom_cnt = sum(1 for r in progs if str(r.get("source")) == "custom")
    expert_cnt = sum(1 for r in progs if str(r.get("source")) == "expert")
    details["training_programs"] = f"{len(progs)} program ({custom_cnt} custom + {expert_cnt} expert)"

    prefs = snap.get("user_preferences", [])
    details["user_preferences"] = f"{len(prefs)} kullanıcı tercihi (PR, bildirim, egzersiz/ekipman)"

    experts = snap.get("expert_profiles", [])
    details["expert_profiles"] = f"{len(experts)} uzman profili (DOMS, ekipman, sakatlık)"

    workouts = snap.get("workouts", [])
    w_dates = sorted(str(r.get("date") or "")[:10] for r in workouts if r.get("date"))
    details["workouts"] = (
        f"{len(workouts)} seans ({w_dates[0]} .. {w_dates[-1]})"
        if w_dates
        else "0 seans"
    )

    nutri = snap.get("nutrition_logs", [])
    n_dates = sorted(str(r.get("log_date") or "")[:10] for r in nutri if r.get("log_date"))
    details["nutrition_logs"] = (
        f"{len(nutri)} günlük beslenme ({n_dates[0]} .. {n_dates[-1]})"
        if n_dates
        else "0 günlük beslenme"
    )

    body = snap.get("body_measurement_logs", [])
    b_dates = sorted(str(r.get("recorded_date") or "")[:10] for r in body if r.get("recorded_date"))
    details["body_measurement_logs"] = (
        f"{len(body)} vücut ölçümü ({b_dates[0]} .. {b_dates[-1]})"
        if b_dates
        else "0 vücut ölçümü"
    )

    sessions = snap.get("ai_chat_sessions", [])
    titles = [str(r.get("title") or "").strip()[:26] for r in sessions if r.get("title")]
    if titles:
        sample = ", ".join(titles[:2])
        suffix = f" +{len(titles) - 2}" if len(titles) > 2 else ""
        details["ai_chat_sessions"] = f"{len(sessions)} sohbet ({sample}{suffix})"
    else:
        details["ai_chat_sessions"] = "0 sohbet"

    msgs = snap.get("ai_chat_messages", [])
    msg_sessions = len({str(r.get("session_id") or "") for r in msgs if r.get("session_id")})
    details["ai_chat_messages"] = f"{len(msgs)} mesaj / {msg_sessions} sohbet" if msgs else "0 mesaj"

    mem_settings = snap.get("ai_coach_memory_settings", [])
    note_chars = sum(len(str(r.get("personal_profile_notes") or "")) for r in mem_settings)
    details["ai_coach_memory_settings"] = (
        f"{len(mem_settings)} kullanıcı ayarı (kişisel not: {note_chars} karakter)"
        if mem_settings
        else "0 kullanıcı ayarı"
    )

    memories = snap.get("ai_coach_memories", [])
    cats = sorted({str(r.get("category") or "") for r in memories if r.get("category")})
    details["ai_coach_memories"] = (
        f"{len(memories)} aktif hafıza ({', '.join(cats[:3])})"
        if memories
        else "0 hafıza kaydı"
    )

    usage = snap.get("ai_coach_daily_usage", [])
    details["ai_coach_daily_usage"] = f"{len(usage)} günlük AI kota kaydı"

    tickets = snap.get("support_tickets", [])
    status_counts: dict[str, int] = {}
    for r in tickets:
        st = str(r.get("status") or "open")
        status_counts[st] = status_counts.get(st, 0) + 1
    st_txt = ", ".join(f"{k}:{v}" for k, v in sorted(status_counts.items()))
    details["support_tickets"] = (
        f"{len(tickets)} destek talebi ({st_txt})" if tickets else "0 destek talebi"
    )

    return details


def merge_sqlite_to_postgres(
    sqlite_path: Path,
    database_url: str,
    migration_key: str = "hypertrophy-x-v4.1",
) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    snap = read_sqlite_snapshot(sqlite_path)
    user_id_map: dict[int, int] = {}
    summary: dict[str, dict[str, int]] = {}
    valid_session_ids: set[str] = set()

    with psycopg.connect(database_url, connect_timeout=15) as target:
        with target.cursor() as cursor:
            # Expand-safe: eski sütun/indeks DROP ifadelerini atlar
            for statement in POSTGRES_SCHEMA_STATEMENTS:
                upper = statement.upper()
                if "DROP COLUMN" in upper or "DROP INDEX" in upper:
                    continue
                cursor.execute(statement)
            create_mapping_tables(cursor)

            # 1) users
            for row in snap["users"]:
                tgt_uid, action = upsert_user(cursor, row)
                user_id_map[int(row["id"])] = tgt_uid
                increment(summary, "users", action)

            # Helper for user-scoped tables
            def _run_user_table(group: str, fn):
                for r in snap[group]:
                    src_uid = int(r["user_id"])
                    if src_uid not in user_id_map:
                        increment(summary, group, "skipped_orphan")
                        continue
                    increment(summary, group, fn(cursor, user_id_map[src_uid], r))

            _run_user_table("athlete_profiles", upsert_athlete_profile)
            _run_user_table("user_avatars", upsert_user_avatar)
            _run_user_table("admin_roles", upsert_admin_role)
            _run_user_table("training_programs", upsert_training_program)
            _run_user_table("user_preferences", upsert_user_preferences)
            _run_user_table("expert_profiles", upsert_profile)

            for r in snap["workouts"]:
                src_uid = int(r["user_id"])
                if src_uid not in user_id_map:
                    increment(summary, "workouts", "skipped_orphan")
                    continue
                increment(summary, "workouts", merge_workout(cursor, migration_key, int(r["id"]), user_id_map[src_uid], r))

            _run_user_table("nutrition_logs", upsert_nutrition_log)
            _run_user_table("body_measurement_logs", upsert_body_log)

            # AI sessions first (messages & memories depend on them)
            cursor.execute("SELECT id FROM ai_chat_sessions")
            valid_session_ids.update(str(r[0]) for r in cursor.fetchall())
            for r in snap["ai_chat_sessions"]:
                src_uid = int(r["user_id"])
                if src_uid not in user_id_map:
                    increment(summary, "ai_chat_sessions", "skipped_orphan")
                    continue
                increment(summary, "ai_chat_sessions", upsert_ai_session(cursor, user_id_map[src_uid], r))
                valid_session_ids.add(str(r["id"]))

            for r in snap["ai_chat_messages"]:
                if str(r["session_id"]) not in valid_session_ids:
                    increment(summary, "ai_chat_messages", "skipped_orphan")
                    continue
                increment(summary, "ai_chat_messages", merge_ai_message(cursor, migration_key, int(r["id"]), r))

            _run_user_table("ai_coach_memory_settings", smart_merge_ai_memory_settings)
            _run_user_table(
                "ai_coach_memories",
                lambda cur, uid, r: upsert_ai_memory(cur, uid, r, valid_session_ids),
            )
            _run_user_table("ai_coach_daily_usage", upsert_ai_daily_usage)

            for r in snap["support_tickets"]:
                src_uid = int(r["user_id"])
                if src_uid not in user_id_map:
                    increment(summary, "support_tickets", "skipped_orphan")
                    continue
                increment(
                    summary,
                    "support_tickets",
                    merge_support_ticket(cursor, migration_key, int(r["id"]), user_id_map[src_uid], r),
                )

            sync_postgres_sequences(cursor)

            totals: dict[str, int] = {}
            for tbl in (
                "users", "athlete_profiles", "user_avatars", "admin_roles",
                "training_programs", "user_preferences", "expert_profiles",
                "workouts", "nutrition_logs", "body_measurement_logs",
                "ai_chat_sessions", "ai_chat_messages", "ai_coach_memory_settings",
                "ai_coach_memories", "ai_coach_daily_usage", "support_tickets",
            ):
                cursor.execute(f"SELECT COUNT(*) FROM {tbl}")
                totals[tbl] = int(cursor.fetchone()[0])

    return summary, totals


def main() -> int:
    args = parse_args()
    sqlite_path = Path(args.sqlite_path).expanduser().resolve()
    if not sqlite_path.is_file():
        raise SystemExit(f"SQLite dosyası bulunamadı: {sqlite_path}")

    snap = read_sqlite_snapshot(sqlite_path)
    print(f"Kaynak denetlendi ({sqlite_path}):")
    for tbl, rows in snap.items():
        print(f"  {tbl:28s}: {len(rows)}")

    if args.dry_run:
        print("Dry-run tamamlandı: Neon PostgreSQL'e hiçbir veri yazılmadı.")
        return 0

    if not args.database_url:
        raise SystemExit("DATABASE_URL veya --database-url verilmelidir.")
    if not args.database_url.startswith(("postgres://", "postgresql://")):
        raise SystemExit("DATABASE_URL PostgreSQL bağlantı adresi olmalıdır.")

    summary, totals = merge_sqlite_to_postgres(
        sqlite_path=sqlite_path,
        database_url=args.database_url,
        migration_key=args.migration_key,
    )
    print("\nBirleştirme başarıyla tamamlandı. Hiçbir Neon kaydı silinmedi.")
    for tbl in totals:
        st = summary.get(tbl, {"inserted": 0, "updated": 0, "unchanged": 0, "skipped_orphan": 0})
        print(
            f"  {tbl:28s}: +{st['inserted']} eklendi, ~{st['updated']} güncellendi, "
            f"={st['unchanged']} değişmedi, skip={st['skipped_orphan']} | toplam={totals[tbl]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
