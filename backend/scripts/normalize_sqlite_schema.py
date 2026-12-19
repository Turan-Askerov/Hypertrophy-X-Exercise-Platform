#!/usr/bin/env python3
"""Idempotent Hypertrophy-X SQLite schema normalizer (Pragmatic 3NF).

Transforms a legacy SQLite database (with 18 duplicated columns across `users`
and `athlete_profiles`, embedded Base64 avatars, monolithic
`dashboard_preferences`, and JSON-dict `daily_nutrition`) into the clean
normalized schema inside a single atomic transaction:
  - `users` (12 columns: auth & identity core only)
  - `athlete_profiles` (14 columns including user_id PK: biometrics & training)
  - `user_avatars` (media isolation)
  - `training_programs` (`custom` and `expert` programs)
  - `user_preferences` (lightweight UI/training preference JSONs)
  - `nutrition_logs` (row-per-day time series, UNIQUE(user_id, log_date))
  - `workouts` (ON DELETE CASCADE + idx_workouts_user_date)
  - `ai_coach_memories` (FK source_session_id ON DELETE SET NULL)
  - Removes duplicate indexes & orphan rows safely.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
DEFAULT_SQLITE_PATH = BACKEND_DIR / "hypertrophy.db"

LEGACY_USER_DUPLICATES = {"custom_split", "daily_nutrition", "avatar_url", "age", "dashboard_preferences"}
KNOWN_PREF_KEYS = {
    "active_program_source",
    "pr_targets",
    "custom_session_types",
    "exercise_preferences",
    "equipment_preferences",
    "notifications",
    "schema_version",
    "expert_recommendation",
    "expert_program_disabled",
    "custom_program_updated_at",
}


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        is not None
    )


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    if not table_exists(conn, table):
        return set()
    return {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}


def _parse_json(raw: Any, default: Any) -> Any:
    if isinstance(raw, type(default)):
        return raw
    if not raw:
        return default
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(default)) else default
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _parse_ts_sort_key(value: Any) -> str:
    return str(value or "").strip().replace("T", " ").replace("Z", "")


def _merge_nutrition_dicts(users_raw: Any, ap_raw: Any) -> dict[str, dict[str, Any]]:
    """Merge date-keyed nutrition dicts; latest updated_at wins per date."""
    merged: dict[str, dict[str, Any]] = {}
    for source in (_parse_json(ap_raw, {}), _parse_json(users_raw, {})):
        for day_key, entry in source.items():
            if not isinstance(entry, dict):
                continue
            clean_day = str(day_key or "").strip()[:10]
            if not clean_day:
                continue
            prev = merged.get(clean_day)
            if prev is None or _parse_ts_sort_key(entry.get("updated_at")) >= _parse_ts_sort_key(
                prev.get("updated_at")
            ):
                merged[clean_day] = entry
    return merged


def _ensure_new_tables(cur: sqlite3.Cursor) -> None:
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS user_avatars (
            user_id INTEGER PRIMARY KEY,
            avatar_data TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS training_programs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            source TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 0,
            is_disabled INTEGER NOT NULL DEFAULT 0,
            weeks_json TEXT NOT NULL DEFAULT '[]',
            meta_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(user_id, source),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS user_preferences (
            user_id INTEGER PRIMARY KEY,
            active_program_source TEXT NOT NULL DEFAULT '',
            pr_targets_json TEXT NOT NULL DEFAULT '{}',
            custom_session_types_json TEXT NOT NULL DEFAULT '[]',
            exercise_preferences_json TEXT NOT NULL DEFAULT '{}',
            equipment_preferences_json TEXT NOT NULL DEFAULT '{}',
            notifications_json TEXT NOT NULL DEFAULT '{}',
            extra_json TEXT NOT NULL DEFAULT '{}',
            schema_version INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS nutrition_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            log_date TEXT NOT NULL,
            calories REAL NOT NULL DEFAULT 0,
            protein REAL NOT NULL DEFAULT 0,
            carbs REAL NOT NULL DEFAULT 0,
            fat REAL NOT NULL DEFAULT 0,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(user_id, log_date),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_workouts_user_date
            ON workouts (user_id, date DESC);

        CREATE INDEX IF NOT EXISTS idx_users_email_lower
            ON users (LOWER(email)) WHERE email != '';

        DROP INDEX IF EXISTS idx_body_measurement_logs_user_date;
        DROP INDEX IF EXISTS idx_pending_registrations_token;
        """
    )


def _needs_rebuild(conn: sqlite3.Connection) -> bool:
    u_cols = table_columns(conn, "users")
    if u_cols & LEGACY_USER_DUPLICATES:
        return True
    ap_cols = table_columns(conn, "athlete_profiles")
    if ap_cols & {"email", "avatar_url", "custom_split", "dashboard_preferences", "daily_nutrition"}:
        return True
    for req_tbl in ("user_avatars", "training_programs", "user_preferences", "nutrition_logs"):
        if not table_exists(conn, req_tbl):
            return True
    return False


def _print_counts(conn: sqlite3.Connection, label: str) -> dict[str, int]:
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    counts: dict[str, int] = {}
    print(f"\n[{label}] Tablo sayımları ({len(tables)} tablo):")
    for tbl in tables:
        cnt = int(conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0])
        counts[tbl] = cnt
        print(f"  {tbl:28s}: {cnt}")
    return counts


def normalize_sqlite_db(sqlite_path: Path, *, backup: bool = True) -> dict[str, Any]:
    sqlite_path = sqlite_path.expanduser().resolve()
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"SQLite dosyası bulunamadı: {sqlite_path}")

    conn = sqlite3.connect(str(sqlite_path))
    conn.row_factory = sqlite3.Row
    stats: dict[str, Any] = {
        "already_normalized": False,
        "backup_path": None,
        "migrated_avatars": 0,
        "migrated_nutrition_logs": 0,
        "migrated_programs": 0,
        "migrated_preferences": 0,
        "deleted_orphan_body_logs": 0,
        "nullified_memory_session_refs": 0,
    }

    try:
        needs_full = _needs_rebuild(conn)
        if not needs_full:
            conn.execute("PRAGMA foreign_keys = ON")
            cur = conn.cursor()
            _ensure_new_tables(cur)
            conn.commit()
            fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if fk_issues:
                raise RuntimeError(f"Foreign key ihlalleri bulundu: {fk_issues}")
            if integrity != "ok":
                raise RuntimeError(f"Integrity check başarısız: {integrity}")
            stats["already_normalized"] = True
            print("Veritabanı zaten normalize edilmiş durumda (idempotent çıkış).")
            _print_counts(conn, "MEVCUT")
            return stats

        before_counts = _print_counts(conn, "ÖNCE")
        conn.close()

        if backup:
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup_path = sqlite_path.with_name(f"{sqlite_path.name}.bak-{ts}")
            shutil.copy2(sqlite_path, backup_path)
            stats["backup_path"] = str(backup_path)
            print(f"\nYedek oluşturuldu: {backup_path}")

        conn = sqlite3.connect(str(sqlite_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = OFF")
        cur = conn.cursor()

        # SQLite schema rebuild must run cleanly inside a single transaction
        cur.execute("BEGIN")
        try:
            u_cols = table_columns(conn, "users")
            ap_cols = table_columns(conn, "athlete_profiles")
            has_ap = table_exists(conn, "athlete_profiles")

            # Read all legacy users + athlete_profiles before rebuilding
            users_rows = [dict(r) for r in cur.execute("SELECT * FROM users ORDER BY id").fetchall()]
            ap_by_uid: dict[int, dict[str, Any]] = {}
            if has_ap:
                for r in cur.execute("SELECT * FROM athlete_profiles").fetchall():
                    d = dict(r)
                    ap_by_uid[int(d["user_id"])] = d

            # 1) Create new tables (without dropping old ones yet)
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_avatars (
                    user_id INTEGER PRIMARY KEY,
                    avatar_data TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS training_programs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 0,
                    is_disabled INTEGER NOT NULL DEFAULT 0,
                    weeks_json TEXT NOT NULL DEFAULT '[]',
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                    UNIQUE(user_id, source),
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_preferences (
                    user_id INTEGER PRIMARY KEY,
                    active_program_source TEXT NOT NULL DEFAULT '',
                    pr_targets_json TEXT NOT NULL DEFAULT '{}',
                    custom_session_types_json TEXT NOT NULL DEFAULT '[]',
                    exercise_preferences_json TEXT NOT NULL DEFAULT '{}',
                    equipment_preferences_json TEXT NOT NULL DEFAULT '{}',
                    notifications_json TEXT NOT NULL DEFAULT '{}',
                    extra_json TEXT NOT NULL DEFAULT '{}',
                    schema_version INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS nutrition_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    log_date TEXT NOT NULL,
                    calories REAL NOT NULL DEFAULT 0,
                    protein REAL NOT NULL DEFAULT 0,
                    carbs REAL NOT NULL DEFAULT 0,
                    fat REAL NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                    UNIQUE(user_id, log_date),
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
                """
            )

            # 2-5) Migrate embedded media, nutrition, programs, and preferences
            for u in users_rows:
                uid = int(u["id"])
                ap = ap_by_uid.get(uid, {})
                updated_at = str(u.get("updated_at") or u.get("created_at") or datetime.now().isoformat())

                # Avatars
                avatar = str(u.get("avatar_url") or ap.get("avatar_url") or "").strip()
                if avatar:
                    cur.execute(
                        """
                        INSERT INTO user_avatars (user_id, avatar_data, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(user_id) DO UPDATE SET
                            avatar_data = excluded.avatar_data,
                            updated_at = excluded.updated_at
                        """,
                        (uid, avatar, updated_at),
                    )
                    stats["migrated_avatars"] += 1

                # Nutrition logs (merge users & athlete_profiles by latest updated_at)
                merged_nutri = _merge_nutrition_dicts(
                    u.get("daily_nutrition") if "daily_nutrition" in u_cols else None,
                    ap.get("daily_nutrition") if "daily_nutrition" in ap_cols else None,
                )
                for log_date, entry in sorted(merged_nutri.items()):
                    entry_updated = str(entry.get("updated_at") or updated_at)
                    calories = float(entry.get("calories") or 0)
                    protein = float(entry.get("protein") or 0)
                    carbs = float(entry.get("carbs") or 0)
                    fat = float(entry.get("fat") or 0)
                    notes = str(entry.get("notes") or "")
                    cur.execute(
                        """
                        INSERT INTO nutrition_logs (
                            user_id, log_date, calories, protein, carbs, fat, notes, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(user_id, log_date) DO UPDATE SET
                            calories = excluded.calories,
                            protein = excluded.protein,
                            carbs = excluded.carbs,
                            fat = excluded.fat,
                            notes = excluded.notes,
                            updated_at = excluded.updated_at
                        """,
                        (uid, log_date, calories, protein, carbs, fat, notes, entry_updated, entry_updated),
                    )
                    stats["migrated_nutrition_logs"] += 1

                # Preferences & programs
                prefs_u = _parse_json(u.get("dashboard_preferences"), {})
                prefs_ap = _parse_json(ap.get("dashboard_preferences"), {})
                prefs = prefs_u if prefs_u else prefs_ap

                active_source = str(prefs.get("active_program_source") or "").strip()
                expert_disabled = bool(prefs.get("expert_program_disabled", False))

                # Custom split -> training_programs (source='custom')
                custom_raw = u.get("custom_split") if "custom_split" in u_cols else None
                if (not custom_raw or custom_raw == "[]") and "custom_split" in ap_cols:
                    custom_raw = ap.get("custom_split")
                custom_weeks = _parse_json(custom_raw, [])
                custom_updated = str(prefs.get("custom_program_updated_at") or "")
                if custom_weeks or custom_updated:
                    meta = {"updated_at": custom_updated} if custom_updated else {}
                    cur.execute(
                        """
                        INSERT INTO training_programs (
                            user_id, source, is_active, is_disabled, weeks_json, meta_json, created_at, updated_at
                        ) VALUES (?, 'custom', ?, 0, ?, ?, ?, ?)
                        ON CONFLICT(user_id, source) DO UPDATE SET
                            is_active = excluded.is_active,
                            weeks_json = excluded.weeks_json,
                            meta_json = excluded.meta_json,
                            updated_at = excluded.updated_at
                        """,
                        (
                            uid,
                            1 if active_source == "custom" else 0,
                            json.dumps(custom_weeks, ensure_ascii=False),
                            json.dumps(meta, ensure_ascii=False),
                            custom_updated or updated_at,
                            custom_updated or updated_at,
                        ),
                    )
                    stats["migrated_programs"] += 1

                # Expert recommendation -> training_programs (source='expert')
                expert_rec = prefs.get("expert_recommendation")
                if isinstance(expert_rec, dict) and expert_rec:
                    weeks = expert_rec.get("weeks") if isinstance(expert_rec.get("weeks"), list) else []
                    meta = {k: v for k, v in expert_rec.items() if k != "weeks"}
                    exp_updated = str(expert_rec.get("generated_at") or updated_at)
                    cur.execute(
                        """
                        INSERT INTO training_programs (
                            user_id, source, is_active, is_disabled, weeks_json, meta_json, created_at, updated_at
                        ) VALUES (?, 'expert', ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(user_id, source) DO UPDATE SET
                            is_active = excluded.is_active,
                            is_disabled = excluded.is_disabled,
                            weeks_json = excluded.weeks_json,
                            meta_json = excluded.meta_json,
                            updated_at = excluded.updated_at
                        """,
                        (
                            uid,
                            1 if active_source == "expert" and not expert_disabled else 0,
                            1 if expert_disabled else 0,
                            json.dumps(weeks, ensure_ascii=False),
                            json.dumps(meta, ensure_ascii=False),
                            exp_updated,
                            exp_updated,
                        ),
                    )
                    stats["migrated_programs"] += 1
                elif expert_disabled:
                    cur.execute(
                        """
                        INSERT INTO training_programs (
                            user_id, source, is_active, is_disabled, weeks_json, meta_json, created_at, updated_at
                        ) VALUES (?, 'expert', 0, 1, '[]', '{}', ?, ?)
                        ON CONFLICT(user_id, source) DO UPDATE SET
                            is_disabled = 1,
                            is_active = 0
                        """,
                        (uid, updated_at, updated_at),
                    )

                # Remaining lightweight preferences -> user_preferences
                if prefs:
                    extra = {k: v for k, v in prefs.items() if k not in KNOWN_PREF_KEYS}
                    cur.execute(
                        """
                        INSERT INTO user_preferences (
                            user_id, active_program_source, pr_targets_json,
                            custom_session_types_json, exercise_preferences_json,
                            equipment_preferences_json, notifications_json,
                            extra_json, schema_version, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(user_id) DO UPDATE SET
                            active_program_source = excluded.active_program_source,
                            pr_targets_json = excluded.pr_targets_json,
                            custom_session_types_json = excluded.custom_session_types_json,
                            exercise_preferences_json = excluded.exercise_preferences_json,
                            equipment_preferences_json = excluded.equipment_preferences_json,
                            notifications_json = excluded.notifications_json,
                            extra_json = excluded.extra_json,
                            schema_version = excluded.schema_version,
                            updated_at = excluded.updated_at
                        """,
                        (
                            uid,
                            active_source,
                            json.dumps(prefs.get("pr_targets") if isinstance(prefs.get("pr_targets"), dict) else {}, ensure_ascii=False),
                            json.dumps(prefs.get("custom_session_types") if isinstance(prefs.get("custom_session_types"), list) else [], ensure_ascii=False),
                            json.dumps(prefs.get("exercise_preferences") if isinstance(prefs.get("exercise_preferences"), dict) else {}, ensure_ascii=False),
                            json.dumps(prefs.get("equipment_preferences") if isinstance(prefs.get("equipment_preferences"), dict) else {}, ensure_ascii=False),
                            json.dumps(prefs.get("notifications") if isinstance(prefs.get("notifications"), dict) else {}, ensure_ascii=False),
                            json.dumps(extra, ensure_ascii=False),
                            max(1, int(prefs.get("schema_version") or 1)),
                            updated_at,
                        ),
                    )
                    stats["migrated_preferences"] += 1

            # 6) Clean orphan rows & bad FK references
            if table_exists(conn, "body_measurement_logs"):
                cur.execute("DELETE FROM body_measurement_logs WHERE user_id NOT IN (SELECT id FROM users)")
                stats["deleted_orphan_body_logs"] = cur.rowcount

            if table_exists(conn, "ai_coach_memories") and table_exists(conn, "ai_chat_sessions"):
                cur.execute(
                    """
                    UPDATE ai_coach_memories
                    SET source_session_id = NULL
                    WHERE source_session_id IS NOT NULL
                      AND (source_session_id = '' OR source_session_id NOT IN (SELECT id FROM ai_chat_sessions))
                    """
                )
                stats["nullified_memory_session_refs"] = cur.rowcount

            # 7a) Rebuild users (12 columns)
            cur.execute(
                """
                CREATE TABLE users_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    email TEXT NOT NULL DEFAULT '',
                    password_hash TEXT NOT NULL DEFAULT '',
                    password_salt TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL DEFAULT 'athlete',
                    is_admin INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    password_changed_at TEXT DEFAULT NULL,
                    email_changed_at TEXT DEFAULT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
                """
            )
            for u in users_rows:
                uid = int(u["id"])
                ap = ap_by_uid.get(uid, {})
                email = str(u.get("email") or ap.get("email") or "")
                is_admin = int(u.get("is_admin") or 0)
                role = str(u.get("role") or ("admin" if is_admin else "athlete"))
                is_active = 1 if u.get("is_active") is None else int(u.get("is_active"))
                cur.execute(
                    """
                    INSERT INTO users_new (
                        id, username, email, password_hash, password_salt, role,
                        is_admin, is_active, password_changed_at, email_changed_at,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        uid,
                        u["username"],
                        email,
                        u.get("password_hash") or "",
                        u.get("password_salt") or "",
                        role,
                        is_admin,
                        is_active,
                        u.get("password_changed_at"),
                        u.get("email_changed_at"),
                        u.get("created_at") or datetime.now().isoformat(),
                        u.get("updated_at") or u.get("created_at") or datetime.now().isoformat(),
                    ),
                )
            cur.execute("DROP TABLE users")
            cur.execute("ALTER TABLE users_new RENAME TO users")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_users_email_lower ON users (LOWER(email)) WHERE email != ''")

            # 7b) Rebuild athlete_profiles (14 columns incl. user_id PK)
            cur.execute(
                """
                CREATE TABLE athlete_profiles_new (
                    user_id INTEGER PRIMARY KEY,
                    nickname TEXT NOT NULL DEFAULT '',
                    age INTEGER NOT NULL DEFAULT 0,
                    gender TEXT NOT NULL DEFAULT 'male',
                    height REAL NOT NULL DEFAULT 170.0,
                    weight REAL NOT NULL DEFAULT 70.0,
                    target_weight REAL DEFAULT NULL,
                    fitness_level TEXT NOT NULL DEFAULT 'Beginner',
                    goal TEXT NOT NULL DEFAULT 'bulk',
                    days_per_week INTEGER NOT NULL DEFAULT 4,
                    session_time_mins INTEGER NOT NULL DEFAULT 60,
                    stagnation_detected INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
                """
            )
            for u in users_rows:
                uid = int(u["id"])
                is_admin = int(u.get("is_admin") or 0)
                if uid not in ap_by_uid and is_admin == 1:
                    continue
                ap = ap_by_uid.get(uid, {})
                nickname = str(ap.get("nickname") or u.get("nickname") or "")
                age = int(ap.get("age") if ap.get("age") is not None else (u.get("age") or 0))
                gender = str(ap.get("gender") or u.get("gender") or "male")
                height = float(ap.get("height") if ap.get("height") is not None else (u.get("height") or 170.0))
                weight = float(ap.get("weight") if ap.get("weight") is not None else (u.get("weight") or 70.0))
                tw = ap.get("target_weight") if ap.get("target_weight") is not None else u.get("target_weight")
                target_weight = float(tw) if tw is not None else None
                fitness_level = str(ap.get("fitness_level") or u.get("fitness_level") or "Beginner")
                goal = str(ap.get("goal") or u.get("goal") or "bulk")
                days_per_week = int(ap.get("days_per_week") if ap.get("days_per_week") is not None else (u.get("days_per_week") or 4))
                session_time_mins = int(ap.get("session_time_mins") if ap.get("session_time_mins") is not None else (u.get("session_time_mins") or 60))
                stagnation = int(ap.get("stagnation_detected") if ap.get("stagnation_detected") is not None else (u.get("stagnation_detected") or 0))
                created_at = str(ap.get("created_at") or u.get("created_at") or datetime.now().isoformat())
                updated_at = str(ap.get("updated_at") or u.get("updated_at") or created_at)
                cur.execute(
                    """
                    INSERT INTO athlete_profiles_new (
                        user_id, nickname, age, gender, height, weight, target_weight,
                        fitness_level, goal, days_per_week, session_time_mins,
                        stagnation_detected, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        uid,
                        nickname,
                        age,
                        gender,
                        height,
                        weight,
                        target_weight,
                        fitness_level,
                        goal,
                        days_per_week,
                        session_time_mins,
                        stagnation,
                        created_at,
                        updated_at,
                    ),
                )
            if has_ap:
                cur.execute("DROP TABLE athlete_profiles")
            cur.execute("ALTER TABLE athlete_profiles_new RENAME TO athlete_profiles")

            # 7c) Rebuild workouts with ON DELETE CASCADE + idx_workouts_user_date
            if table_exists(conn, "workouts"):
                w_cols = table_columns(conn, "workouts")
                cur.execute(
                    """
                    CREATE TABLE workouts_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL,
                        date TEXT NOT NULL,
                        session_type TEXT NOT NULL,
                        notes TEXT DEFAULT '',
                        gym_id TEXT DEFAULT NULL,
                        gym_name TEXT DEFAULT '',
                        duration_seconds INTEGER NOT NULL DEFAULT 0,
                        rest_time_seconds INTEGER NOT NULL DEFAULT 0,
                        entry_mode TEXT NOT NULL DEFAULT 'live',
                        total_volume REAL NOT NULL DEFAULT 0,
                        exercises TEXT NOT NULL DEFAULT '[]',
                        created_at TEXT NOT NULL DEFAULT (datetime('now')),
                        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                    )
                    """
                )
                sel_gym_id = "gym_id" if "gym_id" in w_cols else "NULL"
                sel_gym_name = "COALESCE(gym_name, '')" if "gym_name" in w_cols else "''"
                sel_dur = "COALESCE(duration_seconds, 0)" if "duration_seconds" in w_cols else "0"
                sel_rest = "COALESCE(rest_time_seconds, 0)" if "rest_time_seconds" in w_cols else "0"
                sel_mode = "COALESCE(entry_mode, 'live')" if "entry_mode" in w_cols else "'live'"
                cur.execute(
                    f"""
                    INSERT INTO workouts_new (
                        id, user_id, date, session_type, notes, gym_id, gym_name,
                        duration_seconds, rest_time_seconds, entry_mode,
                        total_volume, exercises, created_at
                    )
                    SELECT id, user_id, date, session_type, notes, {sel_gym_id}, {sel_gym_name},
                           {sel_dur}, {sel_rest}, {sel_mode},
                           total_volume, exercises, created_at
                    FROM workouts
                    ORDER BY id
                    """
                )
                cur.execute("DROP TABLE workouts")
                cur.execute("ALTER TABLE workouts_new RENAME TO workouts")
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_workouts_user_date ON workouts (user_id, date DESC)"
                )

            # 7d) Rebuild ai_coach_memories with FK source_session_id ON DELETE SET NULL
            if table_exists(conn, "ai_coach_memories"):
                cur.execute(
                    """
                    CREATE TABLE ai_coach_memories_new (
                        id TEXT PRIMARY KEY,
                        user_id INTEGER NOT NULL,
                        category TEXT NOT NULL DEFAULT 'preference',
                        exercise_name TEXT NOT NULL DEFAULT '',
                        muscle_group TEXT NOT NULL DEFAULT '',
                        summary TEXT NOT NULL,
                        effective_from TEXT NOT NULL DEFAULT '',
                        source TEXT NOT NULL DEFAULT 'auto',
                        source_session_id TEXT DEFAULT NULL,
                        status TEXT NOT NULL DEFAULT 'active',
                        created_at TEXT NOT NULL DEFAULT (datetime('now')),
                        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                        FOREIGN KEY (source_session_id) REFERENCES ai_chat_sessions(id) ON DELETE SET NULL
                    )
                    """
                )
                cur.execute(
                    """
                    INSERT INTO ai_coach_memories_new (
                        id, user_id, category, exercise_name, muscle_group, summary,
                        effective_from, source, source_session_id, status, created_at, updated_at
                    )
                    SELECT id, user_id, category, exercise_name, muscle_group, summary,
                           effective_from, source, source_session_id, status, created_at, updated_at
                    FROM ai_coach_memories
                    """
                )
                cur.execute("DROP TABLE ai_coach_memories")
                cur.execute("ALTER TABLE ai_coach_memories_new RENAME TO ai_coach_memories")
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_ai_coach_memories_user_status ON ai_coach_memories (user_id, status, updated_at DESC)"
                )

            # 8) Drop redundant duplicate indexes
            cur.execute("DROP INDEX IF EXISTS idx_body_measurement_logs_user_date")
            cur.execute("DROP INDEX IF EXISTS idx_pending_registrations_token")

            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise

        conn.execute("PRAGMA foreign_keys = ON")
        fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_issues:
            raise RuntimeError(f"Normalizasyon sonrası foreign key ihlalleri: {[tuple(x) for x in fk_issues]}")
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"Normalizasyon sonrası integrity_check başarısız: {integrity}")

        # Reclaim freed TOAST/page space inside SQLite file
        conn.execute("VACUUM")
        after_counts = _print_counts(conn, "SONRA")
        stats["before_counts"] = before_counts
        stats["after_counts"] = after_counts
        print("\nDönüşüm özeti:")
        for k in (
            "migrated_avatars",
            "migrated_nutrition_logs",
            "migrated_programs",
            "migrated_preferences",
            "deleted_orphan_body_logs",
            "nullified_memory_session_refs",
        ):
            print(f"  {k}: {stats[k]}")
        print("PRAGMA foreign_key_check: 0 ihlal | PRAGMA integrity_check: ok")
        return stats
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Hypertrophy-X SQLite normalizasyon aracı (Pragmatik 3NF)")
    parser.add_argument("--sqlite-path", default=str(DEFAULT_SQLITE_PATH))
    parser.add_argument("--no-backup", action="store_true")
    args = parser.parse_args()
    normalize_sqlite_db(Path(args.sqlite_path), backup=not args.no_backup)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
