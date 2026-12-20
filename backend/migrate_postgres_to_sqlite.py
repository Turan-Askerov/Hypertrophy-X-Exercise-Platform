#!/usr/bin/env python3
"""Hypertrophy-X PostgreSQL -> SQLite 16-tablolu kullanıcı adı eşlemeli çift yönlü aktarım."""
from __future__ import annotations

import json
import os
import re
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

# FK bağımlılık sırasıyla tüm 16 tablo tanımı: (table, key cols, data cols)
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


_ISO_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")


def _comparable(value: Any) -> Any:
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


def _inc(summary: dict[str, dict[str, int]], table: str, action: str) -> None:
    if table not in summary:
        summary[table] = {"inserted": 0, "updated": 0, "unchanged": 0, "skipped_orphan": 0}
    summary[table][action] = summary[table].get(action, 0) + 1


def read_postgres_snapshot(database_url: str) -> dict[str, list[dict[str, Any]]]:
    """PostgreSQL'deki tüm 16 tabloyu sözlük listesi olarak okur."""
    snap: dict[str, list[dict[str, Any]]] = {}
    with psycopg.connect(database_url, connect_timeout=15) as pg_conn:
        with pg_conn.cursor() as pg_cur:
            for table, key_cols, data_cols in SYNC_TABLE_SPECS:
                if not _pg_table_exists(pg_cur, table):
                    snap[table] = []
                    continue
                all_cols = key_cols + data_cols
                pg_cur.execute(f"SELECT {', '.join(all_cols)} FROM {table}")
                snap[table] = [
                    {col: _adapt_for_sqlite(val) for col, val in zip(all_cols, row)}
                    for row in pg_cur.fetchall()
                ]
    return snap


def _merge_one_to_one_user_table(
    sl_cur: sqlite3.Cursor,
    summary: dict[str, dict[str, int]],
    table: str,
    rows: list[dict[str, Any]],
    user_id_map: dict[int, int],
    columns: tuple[str, ...],
    compare_columns: tuple[str, ...],
) -> None:
    if not _sqlite_table_exists(sl_cur, table):
        return
    for row in rows:
        src_uid = int(row["user_id"])
        tgt_uid = user_id_map.get(src_uid)
        if tgt_uid is None:
            _inc(summary, table, "skipped_orphan")
            continue
        existing = sl_cur.execute(
            f"SELECT {', '.join(columns)} FROM {table} WHERE user_id = ?",
            (tgt_uid,),
        ).fetchone()
        if not existing:
            all_cols = ("user_id",) + columns
            sl_cur.execute(
                f"INSERT INTO {table} ({', '.join(all_cols)}) VALUES ({', '.join(['?'] * len(all_cols))})",
                (tgt_uid,) + tuple(row.get(c) for c in columns),
            )
            _inc(summary, table, "inserted")
            continue
        tgt = dict(zip(columns, existing))
        if all(_comparable(tgt.get(c)) == _comparable(row.get(c)) for c in compare_columns):
            _inc(summary, table, "unchanged")
            continue
        assignments = ", ".join(f"{c} = ?" for c in columns)
        sl_cur.execute(
            f"UPDATE {table} SET {assignments} WHERE user_id = ?",
            tuple(row.get(c) for c in columns) + (tgt_uid,),
        )
        _inc(summary, table, "updated")


def merge_pg_snapshot_into_sqlite(
    pg_snap: dict[str, list[dict[str, Any]]],
    sqlite_path: Path,
) -> tuple[dict[str, dict[str, int]], dict[str, int], dict[str, int], dict[str, str]]:
    """PostgreSQL snapshot'ını username -> sqlite user_id eşlemesiyle SQLite'a idempotent birleştirir."""
    from migrate_sqlite_to_postgres import build_table_details

    summary: dict[str, dict[str, int]] = {
        table: {"inserted": 0, "updated": 0, "unchanged": 0, "skipped_orphan": 0}
        for table, _, _ in SYNC_TABLE_SPECS
    }
    source_totals = {table: len(pg_snap.get(table, [])) for table, _, _ in SYNC_TABLE_SPECS}
    details = build_table_details(pg_snap)
    user_id_map: dict[int, int] = {}

    sl_conn = sqlite3.connect(str(sqlite_path))
    sl_conn.row_factory = sqlite3.Row
    sl_conn.execute("PRAGMA foreign_keys = ON")
    sl_cur = sl_conn.cursor()

    try:
        # 1) users — username üzerinden eşleme (farklı ID'lerde bile çakışma olmaz: ör. tur 10 <-> 11)
        for row in pg_snap.get("users", []):
            src_uid = int(row["id"])
            username = str(row["username"])
            existing = sl_cur.execute(
                f"SELECT id, {', '.join(USER_COLUMNS)} FROM users WHERE username = ?",
                (username,),
            ).fetchone()
            if not existing:
                sl_cur.execute(
                    f"INSERT INTO users ({', '.join(USER_COLUMNS)}) VALUES ({', '.join(['?'] * len(USER_COLUMNS))})",
                    tuple(row.get(c) for c in USER_COLUMNS),
                )
                user_id_map[src_uid] = int(sl_cur.lastrowid)
                _inc(summary, "users", "inserted")
                continue
            tgt = dict(existing)
            tgt_uid = int(tgt["id"])
            user_id_map[src_uid] = tgt_uid
            cmp_cols = tuple(c for c in USER_COLUMNS if c not in {"created_at", "updated_at"})
            if all(_comparable(tgt.get(c)) == _comparable(row.get(c)) for c in cmp_cols):
                _inc(summary, "users", "unchanged")
                continue
            update_cols = [c for c in USER_COLUMNS if c != "username"]
            assignments = ", ".join(f"{c} = ?" for c in update_cols)
            sl_cur.execute(
                f"UPDATE users SET {assignments} WHERE id = ?",
                tuple(row.get(c) for c in update_cols) + (tgt_uid,),
            )
            _inc(summary, "users", "updated")

        # 2) 1:1 user_id tabloları
        _merge_one_to_one_user_table(
            sl_cur, summary, "athlete_profiles", pg_snap.get("athlete_profiles", []),
            user_id_map, ATHLETE_PROFILE_COLUMNS,
            tuple(c for c in ATHLETE_PROFILE_COLUMNS if c not in {"created_at", "updated_at"}),
        )
        _merge_one_to_one_user_table(
            sl_cur, summary, "user_avatars", pg_snap.get("user_avatars", []),
            user_id_map, USER_AVATAR_COLUMNS, ("avatar_data",),
        )
        _merge_one_to_one_user_table(
            sl_cur, summary, "admin_roles", pg_snap.get("admin_roles", []),
            user_id_map, ADMIN_ROLE_COLUMNS, ("role_title", "permissions_json", "last_login"),
        )
        _merge_one_to_one_user_table(
            sl_cur, summary, "user_preferences", pg_snap.get("user_preferences", []),
            user_id_map, USER_PREFERENCES_COLUMNS,
            tuple(c for c in USER_PREFERENCES_COLUMNS if c != "updated_at"),
        )
        _merge_one_to_one_user_table(
            sl_cur, summary, "expert_profiles", pg_snap.get("expert_profiles", []),
            user_id_map, PROFILE_COLUMNS,
            tuple(c for c in PROFILE_COLUMNS if c not in {"created_at", "updated_at"}),
        )

        # 3) training_programs — UNIQUE(user_id, source)
        if _sqlite_table_exists(sl_cur, "training_programs"):
            for row in pg_snap.get("training_programs", []):
                tgt_uid = user_id_map.get(int(row["user_id"]))
                if tgt_uid is None:
                    _inc(summary, "training_programs", "skipped_orphan")
                    continue
                existing = sl_cur.execute(
                    "SELECT id, is_active, is_disabled, weeks_json, meta_json FROM training_programs WHERE user_id = ? AND source = ?",
                    (tgt_uid, row["source"]),
                ).fetchone()
                if not existing:
                    cols = ("user_id",) + TRAINING_PROGRAM_COLUMNS
                    sl_cur.execute(
                        f"INSERT INTO training_programs ({', '.join(cols)}) VALUES ({', '.join(['?'] * len(cols))})",
                        (tgt_uid,) + tuple(row.get(c) for c in TRAINING_PROGRAM_COLUMNS),
                    )
                    _inc(summary, "training_programs", "inserted")
                    continue
                tgt = dict(existing)
                if all(_comparable(tgt.get(c)) == _comparable(row.get(c)) for c in ("is_active", "is_disabled", "weeks_json", "meta_json")):
                    _inc(summary, "training_programs", "unchanged")
                    continue
                sl_cur.execute(
                    "UPDATE training_programs SET is_active = ?, is_disabled = ?, weeks_json = ?, meta_json = ?, updated_at = ? WHERE id = ?",
                    (row["is_active"], row["is_disabled"], row["weeks_json"], row["meta_json"], row["updated_at"], tgt["id"]),
                )
                _inc(summary, "training_programs", "updated")

        # 4) workouts — doğal eşleme (user_id, date, session_type, total_volume, exercises)
        if _sqlite_table_exists(sl_cur, "workouts"):
            for row in pg_snap.get("workouts", []):
                tgt_uid = user_id_map.get(int(row["user_id"]))
                if tgt_uid is None:
                    _inc(summary, "workouts", "skipped_orphan")
                    continue
                same_id = sl_cur.execute(
                    "SELECT id, user_id, date, session_type, total_volume, exercises FROM workouts WHERE id = ?",
                    (int(row["id"]),),
                ).fetchone()
                matched_id: int | None = None
                if same_id and int(same_id["user_id"]) == tgt_uid and str(same_id["date"]) == str(row["date"]) and str(same_id["session_type"]) == str(row["session_type"]):
                    matched_id = int(same_id["id"])
                else:
                    alt = sl_cur.execute(
                        "SELECT id FROM workouts WHERE user_id = ? AND date = ? AND session_type = ? AND exercises = ? LIMIT 1",
                        (tgt_uid, row["date"], row["session_type"], row["exercises"]),
                    ).fetchone()
                    if alt:
                        matched_id = int(alt["id"])
                if matched_id is None:
                    cols = ("user_id",) + WORKOUT_COLUMNS
                    sl_cur.execute(
                        f"INSERT INTO workouts ({', '.join(cols)}) VALUES ({', '.join(['?'] * len(cols))})",
                        (tgt_uid,) + tuple(row.get(c) for c in WORKOUT_COLUMNS),
                    )
                    _inc(summary, "workouts", "inserted")
                    continue
                tgt_row = dict(
                    sl_cur.execute(
                        f"SELECT {', '.join(WORKOUT_COLUMNS)} FROM workouts WHERE id = ?",
                        (matched_id,),
                    ).fetchone()
                )
                cmp_cols = tuple(c for c in WORKOUT_COLUMNS if c != "created_at")
                if all(_comparable(tgt_row.get(c)) == _comparable(row.get(c)) for c in cmp_cols):
                    _inc(summary, "workouts", "unchanged")
                    continue
                assignments = ", ".join(f"{c} = ?" for c in WORKOUT_COLUMNS)
                sl_cur.execute(
                    f"UPDATE workouts SET {assignments} WHERE id = ?",
                    tuple(row.get(c) for c in WORKOUT_COLUMNS) + (matched_id,),
                )
                _inc(summary, "workouts", "updated")

        # 5) nutrition_logs — UNIQUE(user_id, log_date)
        if _sqlite_table_exists(sl_cur, "nutrition_logs"):
            for row in pg_snap.get("nutrition_logs", []):
                tgt_uid = user_id_map.get(int(row["user_id"]))
                if tgt_uid is None:
                    _inc(summary, "nutrition_logs", "skipped_orphan")
                    continue
                existing = sl_cur.execute(
                    "SELECT id, calories, protein, carbs, fat, notes FROM nutrition_logs WHERE user_id = ? AND log_date = ?",
                    (tgt_uid, row["log_date"]),
                ).fetchone()
                if not existing:
                    cols = ("user_id",) + NUTRITION_LOG_COLUMNS
                    sl_cur.execute(
                        f"INSERT INTO nutrition_logs ({', '.join(cols)}) VALUES ({', '.join(['?'] * len(cols))})",
                        (tgt_uid,) + tuple(row.get(c) for c in NUTRITION_LOG_COLUMNS),
                    )
                    _inc(summary, "nutrition_logs", "inserted")
                    continue
                tgt = dict(existing)
                if all(_comparable(tgt.get(c)) == _comparable(row.get(c)) for c in ("calories", "protein", "carbs", "fat", "notes")):
                    _inc(summary, "nutrition_logs", "unchanged")
                    continue
                sl_cur.execute(
                    "UPDATE nutrition_logs SET calories = ?, protein = ?, carbs = ?, fat = ?, notes = ?, updated_at = ? WHERE id = ?",
                    (row["calories"], row["protein"], row["carbs"], row["fat"], row["notes"], row["updated_at"], tgt["id"]),
                )
                _inc(summary, "nutrition_logs", "updated")

        # 6) body_measurement_logs — UNIQUE(user_id, recorded_date)
        if _sqlite_table_exists(sl_cur, "body_measurement_logs"):
            for row in pg_snap.get("body_measurement_logs", []):
                tgt_uid = user_id_map.get(int(row["user_id"]))
                if tgt_uid is None:
                    _inc(summary, "body_measurement_logs", "skipped_orphan")
                    continue
                existing = sl_cur.execute(
                    "SELECT id, weight_kg, height_cm, bmi FROM body_measurement_logs WHERE user_id = ? AND recorded_date = ?",
                    (tgt_uid, row["recorded_date"]),
                ).fetchone()
                if not existing:
                    cols = ("user_id",) + BODY_MEASUREMENT_COLUMNS
                    sl_cur.execute(
                        f"INSERT INTO body_measurement_logs ({', '.join(cols)}) VALUES ({', '.join(['?'] * len(cols))})",
                        (tgt_uid,) + tuple(row.get(c) for c in BODY_MEASUREMENT_COLUMNS),
                    )
                    _inc(summary, "body_measurement_logs", "inserted")
                    continue
                tgt = dict(existing)
                if all(_comparable(tgt.get(c)) == _comparable(row.get(c)) for c in ("weight_kg", "height_cm", "bmi")):
                    _inc(summary, "body_measurement_logs", "unchanged")
                    continue
                sl_cur.execute(
                    "UPDATE body_measurement_logs SET weight_kg = ?, height_cm = ?, bmi = ?, updated_at = ? WHERE id = ?",
                    (row["weight_kg"], row["height_cm"], row["bmi"], row["updated_at"], tgt["id"]),
                )
                _inc(summary, "body_measurement_logs", "updated")

        # 7) ai_chat_sessions — TEXT PK
        valid_session_ids: set[str] = set()
        if _sqlite_table_exists(sl_cur, "ai_chat_sessions"):
            valid_session_ids.update(
                str(r[0]) for r in sl_cur.execute("SELECT id FROM ai_chat_sessions").fetchall()
            )
            for row in pg_snap.get("ai_chat_sessions", []):
                tgt_uid = user_id_map.get(int(row["user_id"]))
                if tgt_uid is None:
                    _inc(summary, "ai_chat_sessions", "skipped_orphan")
                    continue
                sid = str(row["id"])
                existing = sl_cur.execute(
                    "SELECT user_id, title, provider, model, is_pinned FROM ai_chat_sessions WHERE id = ?",
                    (sid,),
                ).fetchone()
                if not existing:
                    cols = ("id", "user_id") + AI_CHAT_SESSION_COLUMNS
                    sl_cur.execute(
                        f"INSERT INTO ai_chat_sessions ({', '.join(cols)}) VALUES ({', '.join(['?'] * len(cols))})",
                        (sid, tgt_uid) + tuple(row.get(c) for c in AI_CHAT_SESSION_COLUMNS),
                    )
                    _inc(summary, "ai_chat_sessions", "inserted")
                else:
                    tgt = dict(existing)
                    if int(tgt["user_id"]) == tgt_uid and all(
                        _comparable(tgt.get(c)) == _comparable(row.get(c))
                        for c in ("title", "provider", "model", "is_pinned")
                    ):
                        _inc(summary, "ai_chat_sessions", "unchanged")
                    else:
                        sl_cur.execute(
                            "UPDATE ai_chat_sessions SET user_id = ?, title = ?, provider = ?, model = ?, is_pinned = ?, updated_at = ? WHERE id = ?",
                            (tgt_uid, row["title"], row["provider"], row["model"], row["is_pinned"], row["updated_at"], sid),
                        )
                        _inc(summary, "ai_chat_sessions", "updated")
                valid_session_ids.add(sid)

        # 8) ai_chat_messages — dedupe by (session_id, role, content)
        if _sqlite_table_exists(sl_cur, "ai_chat_messages"):
            for row in pg_snap.get("ai_chat_messages", []):
                if str(row["session_id"]) not in valid_session_ids:
                    _inc(summary, "ai_chat_messages", "skipped_orphan")
                    continue
                exists = sl_cur.execute(
                    "SELECT id FROM ai_chat_messages WHERE session_id = ? AND role = ? AND content = ? LIMIT 1",
                    (row["session_id"], row["role"], row["content"]),
                ).fetchone()
                if exists:
                    _inc(summary, "ai_chat_messages", "unchanged")
                    continue
                sl_cur.execute(
                    f"INSERT INTO ai_chat_messages ({', '.join(AI_CHAT_MESSAGE_COLUMNS)}) VALUES ({', '.join(['?'] * len(AI_CHAT_MESSAGE_COLUMNS))})",
                    tuple(row.get(c) for c in AI_CHAT_MESSAGE_COLUMNS),
                )
                _inc(summary, "ai_chat_messages", "inserted")

        # 9) ai_coach_memory_settings — smart non-empty merge
        if _sqlite_table_exists(sl_cur, "ai_coach_memory_settings"):
            for row in pg_snap.get("ai_coach_memory_settings", []):
                tgt_uid = user_id_map.get(int(row["user_id"]))
                if tgt_uid is None:
                    _inc(summary, "ai_coach_memory_settings", "skipped_orphan")
                    continue
                existing = sl_cur.execute(
                    f"SELECT {', '.join(AI_MEMORY_SETTINGS_COLUMNS)} FROM ai_coach_memory_settings WHERE user_id = ?",
                    (tgt_uid,),
                ).fetchone()
                if not existing:
                    cols = ("user_id",) + AI_MEMORY_SETTINGS_COLUMNS
                    sl_cur.execute(
                        f"INSERT INTO ai_coach_memory_settings ({', '.join(cols)}) VALUES ({', '.join(['?'] * len(cols))})",
                        (tgt_uid,) + tuple(row.get(c) for c in AI_MEMORY_SETTINGS_COLUMNS),
                    )
                    _inc(summary, "ai_coach_memory_settings", "inserted")
                    continue
                tgt = dict(existing)
                merged = dict(tgt)
                changed = False
                for col in ("personal_profile_notes", "coach_instructions"):
                    if not str(tgt.get(col) or "").strip() and str(row.get(col) or "").strip():
                        merged[col] = row[col]
                        changed = True
                if str(tgt.get("athlete_profile_json") or "{}").strip() in ("", "{}") and str(row.get("athlete_profile_json") or "{}").strip() not in ("", "{}"):
                    merged["athlete_profile_json"] = row["athlete_profile_json"]
                    changed = True
                if not changed:
                    _inc(summary, "ai_coach_memory_settings", "unchanged")
                    continue
                assignments = ", ".join(f"{c} = ?" for c in AI_MEMORY_SETTINGS_COLUMNS)
                sl_cur.execute(
                    f"UPDATE ai_coach_memory_settings SET {assignments} WHERE user_id = ?",
                    tuple(merged[c] for c in AI_MEMORY_SETTINGS_COLUMNS) + (tgt_uid,),
                )
                _inc(summary, "ai_coach_memory_settings", "updated")

        # 10) ai_coach_memories — TEXT PK + validated source_session_id
        if _sqlite_table_exists(sl_cur, "ai_coach_memories"):
            for row in pg_snap.get("ai_coach_memories", []):
                tgt_uid = user_id_map.get(int(row["user_id"]))
                if tgt_uid is None:
                    _inc(summary, "ai_coach_memories", "skipped_orphan")
                    continue
                mid = str(row["id"])
                raw_sid = str(row.get("source_session_id") or "").strip()
                valid_sid = raw_sid if raw_sid and raw_sid in valid_session_ids else None
                existing = sl_cur.execute(
                    "SELECT user_id, summary, status, source_session_id FROM ai_coach_memories WHERE id = ?",
                    (mid,),
                ).fetchone()
                if not existing:
                    sl_cur.execute(
                        """
                        INSERT INTO ai_coach_memories (
                            id, user_id, category, exercise_name, muscle_group, summary,
                            effective_from, source, source_session_id, status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            mid, tgt_uid, row["category"], row["exercise_name"],
                            row["muscle_group"], row["summary"], row["effective_from"],
                            row["source"], valid_sid, row["status"],
                            row["created_at"], row["updated_at"],
                        ),
                    )
                    _inc(summary, "ai_coach_memories", "inserted")
                else:
                    tgt = dict(existing)
                    if int(tgt["user_id"]) == tgt_uid and tgt["summary"] == row["summary"] and tgt["status"] == row["status"] and tgt["source_session_id"] == valid_sid:
                        _inc(summary, "ai_coach_memories", "unchanged")
                    else:
                        sl_cur.execute(
                            """
                            UPDATE ai_coach_memories
                            SET user_id = ?, category = ?, exercise_name = ?, muscle_group = ?,
                                summary = ?, effective_from = ?, source = ?, source_session_id = ?,
                                status = ?, updated_at = ?
                            WHERE id = ?
                            """,
                            (
                                tgt_uid, row["category"], row["exercise_name"], row["muscle_group"],
                                row["summary"], row["effective_from"], row["source"], valid_sid,
                                row["status"], row["updated_at"], mid,
                            ),
                        )
                        _inc(summary, "ai_coach_memories", "updated")

        # 11) ai_coach_daily_usage — composite PK (user_id, usage_date)
        if _sqlite_table_exists(sl_cur, "ai_coach_daily_usage"):
            for row in pg_snap.get("ai_coach_daily_usage", []):
                tgt_uid = user_id_map.get(int(row["user_id"]))
                if tgt_uid is None:
                    _inc(summary, "ai_coach_daily_usage", "skipped_orphan")
                    continue
                usage_date = str(row["usage_date"])
                src_cnt = int(row.get("message_count") or 0)
                existing = sl_cur.execute(
                    "SELECT message_count FROM ai_coach_daily_usage WHERE user_id = ? AND usage_date = ?",
                    (tgt_uid, usage_date),
                ).fetchone()
                if not existing:
                    sl_cur.execute(
                        "INSERT INTO ai_coach_daily_usage (user_id, usage_date, message_count, updated_at) VALUES (?, ?, ?, ?)",
                        (tgt_uid, usage_date, src_cnt, row["updated_at"]),
                    )
                    _inc(summary, "ai_coach_daily_usage", "inserted")
                elif src_cnt > int(existing["message_count"] or 0):
                    sl_cur.execute(
                        "UPDATE ai_coach_daily_usage SET message_count = ?, updated_at = ? WHERE user_id = ? AND usage_date = ?",
                        (src_cnt, row["updated_at"], tgt_uid, usage_date),
                    )
                    _inc(summary, "ai_coach_daily_usage", "updated")
                else:
                    _inc(summary, "ai_coach_daily_usage", "unchanged")

        # 12) support_tickets — dedupe by (user_id, category, subject, message)
        if _sqlite_table_exists(sl_cur, "support_tickets"):
            for row in pg_snap.get("support_tickets", []):
                tgt_uid = user_id_map.get(int(row["user_id"]))
                if tgt_uid is None:
                    _inc(summary, "support_tickets", "skipped_orphan")
                    continue
                exists = sl_cur.execute(
                    "SELECT id FROM support_tickets WHERE user_id = ? AND category = ? AND subject = ? AND message = ? LIMIT 1",
                    (tgt_uid, row["category"], row["subject"], row["message"]),
                ).fetchone()
                if exists:
                    _inc(summary, "support_tickets", "unchanged")
                    continue
                sl_cur.execute(
                    f"INSERT INTO support_tickets ({', '.join(SUPPORT_TICKET_COLUMNS)}) VALUES ({', '.join(['?'] * len(SUPPORT_TICKET_COLUMNS))})",
                    (tgt_uid,) + tuple(row.get(c) for c in SUPPORT_TICKET_COLUMNS[1:]),
                )
                _inc(summary, "support_tickets", "inserted")

        sl_conn.commit()

        target_totals: dict[str, int] = {}
        for table, _, _ in SYNC_TABLE_SPECS:
            if _sqlite_table_exists(sl_cur, table):
                target_totals[table] = int(
                    sl_cur.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                )
            else:
                target_totals[table] = 0
    finally:
        sl_conn.close()

    return summary, source_totals, target_totals, details


def pull_postgres_to_sqlite_detailed(
    database_url: str,
    sqlite_path: Path,
) -> tuple[dict[str, dict[str, int]], dict[str, int], dict[str, int], dict[str, str]]:
    """PostgreSQL'deki tüm 16 tabloyu okuyup detaylı özetle SQLite'a birleştirir."""
    pg_snap = read_postgres_snapshot(database_url)
    return merge_pg_snapshot_into_sqlite(pg_snap, sqlite_path)


def pull_postgres_to_sqlite(
    database_url: str,
    sqlite_path: Path,
) -> tuple[dict[str, int], dict[str, int]]:
    """Geriye uyumlu imza: (source_totals, added_counts) döndürür."""
    summary, source_totals, _target_totals, _details = pull_postgres_to_sqlite_detailed(
        database_url, sqlite_path
    )
    added_counts = {tbl: st.get("inserted", 0) for tbl, st in summary.items()}
    return source_totals, added_counts


def main() -> None:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        print("DATABASE_URL must be set")
        return

    sqlite_path = Path("hypertrophy.db")
    summary, source_totals, target_totals, details = pull_postgres_to_sqlite_detailed(
        database_url, sqlite_path
    )
    for table, _, _ in SYNC_TABLE_SPECS:
        st = summary.get(table, {"inserted": 0, "updated": 0, "unchanged": 0, "skipped_orphan": 0})
        print(
            f"  [{table:24s}] +{st['inserted']} eklendi, ~{st['updated']} güncellendi, "
            f"={st['unchanged']} eşleşti | Bulut: {source_totals.get(table, 0)} -> "
            f"SQLite: {target_totals.get(table, 0)} | {details.get(table, '')}"
        )


if __name__ == "__main__":
    main()
