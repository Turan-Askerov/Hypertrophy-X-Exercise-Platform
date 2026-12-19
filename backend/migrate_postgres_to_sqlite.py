#!/usr/bin/env python3
"""Hypertrophy-X PostgreSQL -> SQLite tüm 16 tablo senkronizasyon betiği (Pragmatik 3NF)."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    import psycopg
except ImportError:
    raise SystemExit("psycopg required")

USER_COLUMNS = (
    "username", "email", "password_hash", "password_salt", "role",
    "is_admin", "is_active", "password_changed_at", "email_changed_at",
    "created_at", "updated_at",
)
ATHLETE_PROFILE_COLUMNS = (
    "nickname", "age", "gender", "height", "weight", "target_weight",
    "fitness_level", "goal", "days_per_week", "session_time_mins",
    "stagnation_detected", "created_at", "updated_at",
)
USER_AVATAR_COLUMNS = ("avatar_data", "updated_at")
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
PROFILE_COLUMNS = (
    "target_muscles_json", "doms_daily_json", "gym_equipment_json", "injuries_json",
    "rpe_checkins_json", "created_at", "updated_at",
)
WORKOUT_COLUMNS = (
    "date", "session_type", "notes", "gym_id", "gym_name", "duration_seconds",
    "rest_time_seconds", "entry_mode", "total_volume", "exercises", "created_at",
)
NUTRITION_LOG_COLUMNS = (
    "log_date", "calories", "protein", "carbs", "fat", "notes", "created_at", "updated_at",
)
BODY_MEASUREMENT_COLUMNS = (
    "recorded_date", "weight_kg", "height_cm", "bmi", "created_at", "updated_at",
)
AI_CHAT_SESSION_COLUMNS = (
    "title", "provider", "model", "is_pinned", "created_at", "updated_at",
)
AI_CHAT_MESSAGE_COLUMNS = (
    "session_id", "role", "content", "structured_payload", "created_at",
)
AI_MEMORY_SETTINGS_COLUMNS = (
    "memory_enabled", "personal_profile_notes", "coach_instructions",
    "explanation_level", "coach_tone", "athlete_profile_json",
    "analysis_range", "include_health", "include_nutrition", "updated_at",
)
AI_MEMORY_COLUMNS = (
    "user_id", "category", "exercise_name", "muscle_group", "summary",
    "effective_from", "source", "source_session_id", "status",
    "created_at", "updated_at",
)
AI_DAILY_USAGE_COLUMNS = ("message_count", "updated_at")
SUPPORT_TICKET_COLUMNS = (
    "user_id", "username", "user_email", "category", "subject", "message",
    "metadata_json", "attachment_data", "attachment_name",
    "status", "admin_note", "email_sent", "created_at", "updated_at",
)

# FK bağımlılık sırasıyla tüm 16 tablonun tanımı: (table, pk/key cols, data cols)
SYNC_TABLE_SPECS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("users", ("id",), USER_COLUMNS),
    ("athlete_profiles", ("user_id",), ATHLETE_PROFILE_COLUMNS),
    ("user_avatars", ("user_id",), USER_AVATAR_COLUMNS),
    ("admin_roles", ("user_id",), ADMIN_ROLE_COLUMNS),
    ("training_programs", ("id", "user_id"), TRAINING_PROGRAM_COLUMNS),
    ("user_preferences", ("user_id",), USER_PREFERENCES_COLUMNS),
    ("expert_profiles", ("user_id",), PROFILE_COLUMNS),
    ("workouts", ("id", "user_id"), WORKOUT_COLUMNS),
    ("nutrition_logs", ("id", "user_id"), NUTRITION_LOG_COLUMNS),
    ("body_measurement_logs", ("id", "user_id"), BODY_MEASUREMENT_COLUMNS),
    ("ai_chat_sessions", ("id", "user_id"), AI_CHAT_SESSION_COLUMNS),
    ("ai_chat_messages", ("id",), AI_CHAT_MESSAGE_COLUMNS),
    ("ai_coach_memory_settings", ("user_id",), AI_MEMORY_SETTINGS_COLUMNS),
    ("ai_coach_memories", ("id",), AI_MEMORY_COLUMNS),
    ("ai_coach_daily_usage", ("user_id", "usage_date"), AI_DAILY_USAGE_COLUMNS),
    ("support_tickets", ("id",), SUPPORT_TICKET_COLUMNS),
)


def _adapt_for_sqlite(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _pg_table_exists(pg_cur, table: str) -> bool:
    pg_cur.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = %s",
        (table,),
    )
    return pg_cur.fetchone() is not None


def _sqlite_table_exists(sl_cur, table: str) -> bool:
    return (
        sl_cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        is not None
    )


def pull_postgres_to_sqlite(
    database_url: str,
    sqlite_path: Path,
) -> tuple[dict[str, int], dict[str, int]]:
    """PostgreSQL'deki tüm 16 tabloyu FK sırasıyla yerel SQLite'a idempotent çeker."""
    source_rows: dict[str, list[tuple[Any, ...]]] = {}
    source_totals: dict[str, int] = {}
    added_counts: dict[str, int] = {}

    with psycopg.connect(database_url, connect_timeout=15) as pg_conn:
        with pg_conn.cursor() as pg_cur:
            for table, key_cols, data_cols in SYNC_TABLE_SPECS:
                if not _pg_table_exists(pg_cur, table):
                    source_rows[table] = []
                    source_totals[table] = 0
                    continue
                all_cols = key_cols + data_cols
                pg_cur.execute(f"SELECT {', '.join(all_cols)} FROM {table}")
                rows = [tuple(_adapt_for_sqlite(v) for v in row) for row in pg_cur.fetchall()]
                source_rows[table] = rows
                source_totals[table] = len(rows)

    sl_conn = sqlite3.connect(str(sqlite_path))
    sl_conn.execute("PRAGMA foreign_keys = ON")
    sl_cur = sl_conn.cursor()
    try:
        for table, key_cols, data_cols in SYNC_TABLE_SPECS:
            rows = source_rows.get(table, [])
            if not _sqlite_table_exists(sl_cur, table) or not rows:
                added_counts[table] = 0
                continue
            all_cols = key_cols + data_cols
            placeholders = ", ".join(["?"] * len(all_cols))
            col_sql = ", ".join(all_cols)
            added = 0
            for row in rows:
                sl_cur.execute(
                    f"INSERT OR IGNORE INTO {table} ({col_sql}) VALUES ({placeholders})",
                    row,
                )
                if sl_cur.rowcount and sl_cur.rowcount > 0:
                    added += int(sl_cur.rowcount)
            added_counts[table] = added
        sl_conn.commit()
    finally:
        sl_conn.close()

    return source_totals, added_counts


def main() -> None:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        print("DATABASE_URL must be set")
        return

    sqlite_path = Path("hypertrophy.db")
    source_totals, added_counts = pull_postgres_to_sqlite(database_url, sqlite_path)
    for table, _, _ in SYNC_TABLE_SPECS:
        print(
            f"  [{table:26s}] Bulut: {source_totals.get(table, 0)} | "
            f"Yerel SQLite'a eklenen: +{added_counts.get(table, 0)}"
        )


if __name__ == "__main__":
    main()
