"""Kullanıcı CRUD ve profil yönetim servisleri (Pragmatik 3NF)."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Union
from fastapi import HTTPException

from core.database import PostgreSQLIntegrityError, get_db
from core.security import _hash_password

_ALLOWED_PREF_COLUMNS = frozenset({
    "pr_targets_json",
    "custom_session_types_json",
    "exercise_preferences_json",
    "equipment_preferences_json",
    "notifications_json",
    "extra_json",
})

_KNOWN_DASHBOARD_PREF_KEYS = frozenset({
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
})


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if isinstance(raw, type(default)):
        return raw
    if not raw:
        return default
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(default)) else default
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


# ── Hafif Auth Sorguları (yalnızca `users` tablosu, ~250 B) ──

def get_auth_user_by_id(user_id: int, conn=None) -> Optional[dict]:
    own_conn = conn is None
    db = get_db() if own_conn else conn
    try:
        row = db.execute(
            """
            SELECT id, username, email, password_hash, password_salt, role,
                   is_admin, is_active,
                   COALESCE(password_changed_at, created_at) as password_changed_at,
                   COALESCE(email_changed_at, created_at) as email_changed_at,
                   created_at, updated_at
            FROM users
            WHERE id = ?
            """,
            (user_id,),
        ).fetchone()
    finally:
        if own_conn:
            db.close()
    return dict(row) if row else None


def get_auth_user_by_username(username: str) -> Optional[dict]:
    conn = get_db()
    try:
        row = conn.execute(
            """
            SELECT id, username, email, password_hash, password_salt, role,
                   is_admin, is_active,
                   COALESCE(password_changed_at, created_at) as password_changed_at,
                   COALESCE(email_changed_at, created_at) as email_changed_at,
                   created_at, updated_at
            FROM users
            WHERE username = ? OR LOWER(username) = LOWER(?)
            """,
            (username, username),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


# ── Normalleştirilmiş Alt Tablo Yardımcıları ──

def load_user_preferences_row(conn, user_id: int) -> Optional[dict]:
    row = conn.execute(
        """
        SELECT user_id, active_program_source, pr_targets_json,
               custom_session_types_json, exercise_preferences_json,
               equipment_preferences_json, notifications_json,
               extra_json, schema_version, updated_at
        FROM user_preferences
        WHERE user_id = ?
        """,
        (user_id,),
    ).fetchone()
    return dict(row) if row else None


def _load_training_programs_by_source(conn, user_id: int) -> dict[str, dict]:
    rows = conn.execute(
        """
        SELECT id, source, is_active, is_disabled, weeks_json, meta_json, created_at, updated_at
        FROM training_programs
        WHERE user_id = ?
        """,
        (user_id,),
    ).fetchall()
    result: dict[str, dict] = {}
    for r in rows:
        d = dict(r)
        result[str(d["source"])] = d
    return result


def load_custom_split_json(conn, user_id: int) -> str:
    row = conn.execute(
        "SELECT weeks_json FROM training_programs WHERE user_id = ? AND source = 'custom'",
        (user_id,),
    ).fetchone()
    if not row:
        return "[]"
    raw = dict(row).get("weeks_json")
    return str(raw) if raw else "[]"


def save_custom_split(
    conn,
    user_id: int,
    program_list_or_json: Any,
    updated_at_iso: Optional[str] = None,
) -> str:
    if isinstance(program_list_or_json, str):
        program_json = program_list_or_json
    else:
        program_json = json.dumps(program_list_or_json, ensure_ascii=False)
    now_iso = updated_at_iso or datetime.now().astimezone().isoformat()

    existing = conn.execute(
        "SELECT meta_json, is_active FROM training_programs WHERE user_id = ? AND source = 'custom'",
        (user_id,),
    ).fetchone()
    if existing:
        existing_d = dict(existing)
        meta = _safe_json_loads(existing_d.get("meta_json"), {})
        if updated_at_iso is not None or not meta.get("updated_at"):
            meta["updated_at"] = now_iso
        conn.execute(
            """
            UPDATE training_programs
            SET weeks_json = ?, meta_json = ?, updated_at = ?
            WHERE user_id = ? AND source = 'custom'
            """,
            (program_json, json.dumps(meta, ensure_ascii=False), now_iso, user_id),
        )
    else:
        meta = {"updated_at": now_iso}
        conn.execute(
            """
            INSERT INTO training_programs (
                user_id, source, is_active, is_disabled, weeks_json, meta_json, created_at, updated_at
            ) VALUES (?, 'custom', 0, 0, ?, ?, ?, ?)
            """,
            (user_id, program_json, json.dumps(meta, ensure_ascii=False), now_iso, now_iso),
        )
    return program_json


def _reconstruct_expert_recommendation(prog_row: Optional[dict]) -> Optional[dict]:
    if not prog_row:
        return None
    meta = _safe_json_loads(prog_row.get("meta_json"), {})
    weeks = _safe_json_loads(prog_row.get("weeks_json"), [])
    if not meta and not weeks:
        return None
    rec = dict(meta)
    rec["weeks"] = weeks
    return rec


def load_expert_recommendation(conn, user_id: int) -> Optional[dict]:
    row = conn.execute(
        """
        SELECT weeks_json, meta_json, is_disabled
        FROM training_programs
        WHERE user_id = ? AND source = 'expert'
        """,
        (user_id,),
    ).fetchone()
    return _reconstruct_expert_recommendation(dict(row) if row else None)


def save_expert_recommendation_row(
    conn,
    user_id: int,
    recommendation: Optional[dict],
    *,
    is_disabled: Optional[bool] = None,
) -> None:
    now_iso = datetime.now().astimezone().isoformat()
    existing = conn.execute(
        "SELECT is_active, is_disabled, weeks_json, meta_json FROM training_programs WHERE user_id = ? AND source = 'expert'",
        (user_id,),
    ).fetchone()
    existing_d = dict(existing) if existing else {}

    if recommendation is not None:
        weeks = recommendation.get("weeks") if isinstance(recommendation.get("weeks"), list) else []
        meta = {k: v for k, v in recommendation.items() if k != "weeks"}
        weeks_json = json.dumps(weeks, ensure_ascii=False)
        meta_json = json.dumps(meta, ensure_ascii=False)
        updated_at = str(recommendation.get("generated_at") or now_iso)
    else:
        weeks_json = str(existing_d.get("weeks_json") or "[]")
        meta_json = str(existing_d.get("meta_json") or "{}")
        updated_at = now_iso

    disabled_val = (
        (1 if is_disabled else 0)
        if is_disabled is not None
        else int(existing_d.get("is_disabled") or 0)
    )
    active_val = 0 if disabled_val else int(existing_d.get("is_active") or 0)

    conn.execute(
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
        (user_id, active_val, disabled_val, weeks_json, meta_json, updated_at, updated_at),
    )


def update_user_preference_field(conn, user_id: int, column_name: str, value_obj: Any) -> None:
    if column_name not in _ALLOWED_PREF_COLUMNS:
        raise ValueError(f"Desteklenmeyen tercih sütunu: {column_name}")
    serialized = value_obj if isinstance(value_obj, str) else json.dumps(value_obj, ensure_ascii=False)
    conn.execute(
        f"""
        INSERT INTO user_preferences (user_id, {column_name}, updated_at)
        VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(user_id) DO UPDATE SET
            {column_name} = excluded.{column_name},
            updated_at = CURRENT_TIMESTAMP
        """,
        (user_id, serialized),
    )


def assemble_dashboard_preferences(
    conn,
    user_id: int,
    *,
    pref_row: Optional[dict] = None,
    programs_by_source: Optional[dict[str, dict]] = None,
) -> dict:
    p_row = pref_row if pref_row is not None else load_user_preferences_row(conn, user_id)
    progs = programs_by_source if programs_by_source is not None else _load_training_programs_by_source(conn, user_id)

    prefs: dict[str, Any] = {}
    if p_row:
        extra = _safe_json_loads(p_row.get("extra_json"), {})
        prefs.update(extra)
        prefs["schema_version"] = max(1, int(p_row.get("schema_version") or 1))
        prefs["pr_targets"] = _safe_json_loads(p_row.get("pr_targets_json"), {})

        active_source = str(p_row.get("active_program_source") or "").strip()
        if active_source:
            prefs["active_program_source"] = active_source

        prefs["custom_session_types"] = _safe_json_loads(
            p_row.get("custom_session_types_json"), []
        )

        ex_prefs = _safe_json_loads(p_row.get("exercise_preferences_json"), {})
        if ex_prefs:
            prefs["exercise_preferences"] = ex_prefs

        eq_prefs = _safe_json_loads(p_row.get("equipment_preferences_json"), {})
        if eq_prefs:
            prefs["equipment_preferences"] = eq_prefs

        notif = _safe_json_loads(p_row.get("notifications_json"), {})
        if notif:
            prefs["notifications"] = notif
    else:
        prefs["schema_version"] = 1
        prefs["pr_targets"] = {}

    custom_prog = progs.get("custom")
    if custom_prog:
        custom_meta = _safe_json_loads(custom_prog.get("meta_json"), {})
        custom_updated_at = str(custom_meta.get("updated_at") or "")
        if custom_updated_at:
            prefs["custom_program_updated_at"] = custom_updated_at

    expert_prog = progs.get("expert")
    if expert_prog:
        reconstructed = _reconstruct_expert_recommendation(expert_prog)
        if reconstructed:
            prefs["expert_recommendation"] = reconstructed
        if bool(expert_prog.get("is_disabled")):
            prefs["expert_program_disabled"] = True
        elif "expert_recommendation" in prefs:
            prefs["expert_program_disabled"] = False

    return prefs


def save_dashboard_preferences_dict(conn, user_id: int, prefs: dict) -> dict:
    if not isinstance(prefs, dict):
        return {}

    existing_pref = load_user_preferences_row(conn, user_id) or {}
    active_source = (
        str(prefs.get("active_program_source") or "").strip()
        if "active_program_source" in prefs
        else str(existing_pref.get("active_program_source") or "").strip()
    )
    pr_targets = (
        prefs["pr_targets"]
        if isinstance(prefs.get("pr_targets"), dict)
        else _safe_json_loads(existing_pref.get("pr_targets_json"), {})
    )
    if "custom_session_types" in prefs:
        cst = normalize_custom_session_types(prefs.get("custom_session_types"))
    else:
        cst = _safe_json_loads(existing_pref.get("custom_session_types_json"), [])
    ex_prefs = (
        prefs["exercise_preferences"]
        if isinstance(prefs.get("exercise_preferences"), dict)
        else _safe_json_loads(existing_pref.get("exercise_preferences_json"), {})
    )
    eq_prefs = (
        prefs["equipment_preferences"]
        if isinstance(prefs.get("equipment_preferences"), dict)
        else _safe_json_loads(existing_pref.get("equipment_preferences_json"), {})
    )
    notifications = (
        prefs["notifications"]
        if isinstance(prefs.get("notifications"), dict)
        else _safe_json_loads(existing_pref.get("notifications_json"), {})
    )
    extra = {k: v for k, v in prefs.items() if k not in _KNOWN_DASHBOARD_PREF_KEYS}
    schema_version = max(
        1,
        int(prefs.get("schema_version") or existing_pref.get("schema_version") or 1),
    )

    conn.execute(
        """
        INSERT INTO user_preferences (
            user_id, active_program_source, pr_targets_json,
            custom_session_types_json, exercise_preferences_json,
            equipment_preferences_json, notifications_json,
            extra_json, schema_version, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(user_id) DO UPDATE SET
            active_program_source = excluded.active_program_source,
            pr_targets_json = excluded.pr_targets_json,
            custom_session_types_json = excluded.custom_session_types_json,
            exercise_preferences_json = excluded.exercise_preferences_json,
            equipment_preferences_json = excluded.equipment_preferences_json,
            notifications_json = excluded.notifications_json,
            extra_json = excluded.extra_json,
            schema_version = excluded.schema_version,
            updated_at = CURRENT_TIMESTAMP
        """,
        (
            user_id,
            active_source,
            json.dumps(pr_targets, ensure_ascii=False),
            json.dumps(cst, ensure_ascii=False),
            json.dumps(ex_prefs, ensure_ascii=False),
            json.dumps(eq_prefs, ensure_ascii=False),
            json.dumps(notifications, ensure_ascii=False),
            json.dumps(extra, ensure_ascii=False),
            schema_version,
        ),
    )

    if "expert_recommendation" in prefs or "expert_program_disabled" in prefs:
        rec = prefs.get("expert_recommendation") if isinstance(prefs.get("expert_recommendation"), dict) else None
        is_disabled = bool(prefs["expert_program_disabled"]) if "expert_program_disabled" in prefs else None
        save_expert_recommendation_row(conn, user_id, rec, is_disabled=is_disabled)

    if "custom_program_updated_at" in prefs and prefs["custom_program_updated_at"]:
        existing_custom = conn.execute(
            "SELECT weeks_json FROM training_programs WHERE user_id = ? AND source = 'custom'",
            (user_id,),
        ).fetchone()
        weeks_raw = dict(existing_custom).get("weeks_json") if existing_custom else "[]"
        save_custom_split(conn, user_id, weeks_raw, updated_at_iso=str(prefs["custom_program_updated_at"]))

    if active_source in ("custom", "expert"):
        conn.execute(
            "UPDATE training_programs SET is_active = CASE WHEN source = ? AND is_disabled = 0 THEN 1 ELSE 0 END WHERE user_id = ?",
            (active_source, user_id),
        )

    return assemble_dashboard_preferences(conn, user_id)


def load_daily_nutrition_dict(conn, user_id: int) -> dict[str, dict]:
    rows = conn.execute(
        """
        SELECT log_date, calories, protein, carbs, fat, notes, updated_at
        FROM nutrition_logs
        WHERE user_id = ?
        ORDER BY log_date ASC
        """,
        (user_id,),
    ).fetchall()
    result: dict[str, dict] = {}
    for r in rows:
        d = dict(r)
        result[str(d["log_date"])] = {
            "calories": d["calories"],
            "protein": d["protein"],
            "carbs": d["carbs"],
            "fat": d["fat"],
            "notes": d.get("notes") or "",
            "updated_at": str(d.get("updated_at") or ""),
        }
    return result


def upsert_user_avatar(conn, user_id: int, avatar_data: str) -> None:
    clean = str(avatar_data or "").strip()
    if not clean:
        conn.execute("DELETE FROM user_avatars WHERE user_id = ?", (user_id,))
        return
    conn.execute(
        """
        INSERT INTO user_avatars (user_id, avatar_data, updated_at)
        VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(user_id) DO UPDATE SET
            avatar_data = excluded.avatar_data,
            updated_at = CURRENT_TIMESTAMP
        """,
        (user_id, clean),
    )


def _assemble_full_user(
    db,
    base_row: dict,
    *,
    include_avatar: bool = True,
    include_nutrition: bool = True,
) -> dict:
    user_id = int(base_row["id"])
    programs = _load_training_programs_by_source(db, user_id)
    custom_prog = programs.get("custom")
    prefs = assemble_dashboard_preferences(db, user_id, programs_by_source=programs)

    d = dict(base_row)
    d["custom_split"] = str(custom_prog.get("weeks_json") or "[]") if custom_prog else "[]"
    d["dashboard_preferences"] = json.dumps(prefs, ensure_ascii=False)
    d["daily_nutrition"] = (
        json.dumps(load_daily_nutrition_dict(db, user_id), ensure_ascii=False)
        if include_nutrition
        else "{}"
    )

    if include_avatar:
        av_row = db.execute(
            "SELECT avatar_data FROM user_avatars WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        d["avatar_url"] = str(dict(av_row).get("avatar_data") or "") if av_row else ""
    else:
        d["avatar_url"] = ""

    # Admin kullanıcılar için sporcu metrikleri None döndürülür (API sözleşmesi)
    if d.get("role") == "admin" or d.get("is_admin"):
        d["age"] = None
        d["height"] = None
        d["weight"] = None
        d["target_weight"] = None
        d["fitness_level"] = None
        d["goal"] = None
    return d


def get_user_by_username(username: str, *, include_avatar: bool = True, include_nutrition: bool = True):
    conn = get_db()
    try:
        row = conn.execute(
            """
            SELECT u.id, u.username, u.email,
                   COALESCE(ap.nickname, '') as nickname,
                   u.password_hash, u.password_salt, u.role, u.is_active, u.is_admin,
                   u.created_at, u.updated_at,
                   COALESCE(u.password_changed_at, u.created_at) as password_changed_at,
                   COALESCE(u.email_changed_at, u.created_at) as email_changed_at,
                   COALESCE(ap.age, 0) as age,
                   COALESCE(ap.gender, 'male') as gender,
                   COALESCE(ap.height, 170.0) as height,
                   COALESCE(ap.weight, 70.0) as weight,
                   ap.target_weight as target_weight,
                   COALESCE(ap.fitness_level, 'Beginner') as fitness_level,
                   COALESCE(ap.goal, 'bulk') as goal,
                   COALESCE(ap.days_per_week, 4) as days_per_week,
                   COALESCE(ap.session_time_mins, 60) as session_time_mins,
                   COALESCE(ap.stagnation_detected, 0) as stagnation_detected,
                   ar.role_title as admin_role_title,
                   ar.permissions_json as admin_permissions
            FROM users u
            LEFT JOIN athlete_profiles ap ON u.id = ap.user_id
            LEFT JOIN admin_roles ar ON u.id = ar.user_id
            WHERE u.username = ? OR LOWER(u.username) = LOWER(?)
            """,
            (username, username),
        ).fetchone()
        if not row:
            return None
        return _assemble_full_user(
            conn,
            dict(row),
            include_avatar=include_avatar,
            include_nutrition=include_nutrition,
        )
    finally:
        conn.close()


def get_user_by_id(
    user_id: int,
    *,
    include_avatar: bool = True,
    include_nutrition: bool = True,
    conn=None,
):
    own_conn = conn is None
    db = get_db() if own_conn else conn
    try:
        row = db.execute(
            """
            SELECT u.id, u.username, u.email,
                   COALESCE(ap.nickname, '') as nickname,
                   u.password_hash, u.password_salt, u.role, u.is_active, u.is_admin,
                   u.created_at, u.updated_at,
                   COALESCE(u.password_changed_at, u.created_at) as password_changed_at,
                   COALESCE(u.email_changed_at, u.created_at) as email_changed_at,
                   COALESCE(ap.age, 0) as age,
                   COALESCE(ap.gender, 'male') as gender,
                   COALESCE(ap.height, 170.0) as height,
                   COALESCE(ap.weight, 70.0) as weight,
                   ap.target_weight as target_weight,
                   COALESCE(ap.fitness_level, 'Beginner') as fitness_level,
                   COALESCE(ap.goal, 'bulk') as goal,
                   COALESCE(ap.days_per_week, 4) as days_per_week,
                   COALESCE(ap.session_time_mins, 60) as session_time_mins,
                   COALESCE(ap.stagnation_detected, 0) as stagnation_detected,
                   ar.role_title as admin_role_title,
                   ar.permissions_json as admin_permissions
            FROM users u
            LEFT JOIN athlete_profiles ap ON u.id = ap.user_id
            LEFT JOIN admin_roles ar ON u.id = ar.user_id
            WHERE u.id = ?
            """,
            (user_id,),
        ).fetchone()
        if not row:
            return None
        return _assemble_full_user(
            db,
            dict(row),
            include_avatar=include_avatar,
            include_nutrition=include_nutrition,
        )
    finally:
        if own_conn:
            db.close()


def get_user_by_email_or_username(identifier: str):
    conn = get_db()
    val = str(identifier or "").strip()
    if not val:
        conn.close()
        return None
    try:
        row = conn.execute(
            """
            SELECT id, username, email, password_hash, password_salt, role, is_active, is_admin
            FROM users
            WHERE LOWER(username) = LOWER(?) OR (email != '' AND LOWER(email) = LOWER(?))
            """,
            (val, val),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def create_user(username: str, password: str, email: str = ""):
    clean_username = str(username or "").strip()
    clean_email = str(email or "").strip().lower()

    if len(clean_username) < 2:
        raise HTTPException(status_code=400, detail="Kullanıcı adı en az 2 karakter olmalı")
    if not clean_email or "@" not in clean_email or "." not in clean_email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Geçerli bir e-posta adresi girilmesi zorunludur.")
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="Şifre en az 6 karakter olmalı")

    conn = get_db()
    try:
        existing = conn.execute(
            """
            SELECT id FROM users
            WHERE LOWER(username) = LOWER(?)
               OR (email != '' AND LOWER(email) = ?)
            LIMIT 1
            """,
            (clean_username, clean_email),
        ).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="Bu kullanıcı adı veya e-posta adresi zaten kullanılıyor")

        h = _hash_password(password)
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO users (
                username, email, password_hash, password_salt, role, is_active, is_admin,
                password_changed_at, email_changed_at
            ) VALUES (?, ?, ?, '', 'athlete', 1, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """,
            (clean_username, clean_email, h),
        )
        new_id = getattr(cur, "lastrowid", None)
        if not new_id:
            u_row = conn.execute("SELECT id FROM users WHERE username = ?", (clean_username,)).fetchone()
            if u_row:
                new_id = u_row["id"] if isinstance(u_row, dict) else u_row[0]
        if new_id:
            cur.execute(
                """
                INSERT OR IGNORE INTO athlete_profiles (
                    user_id, age, gender, height, weight, fitness_level, goal, days_per_week, session_time_mins
                ) VALUES (?, 0, 'male', 170.0, 70.0, 'Beginner', 'bulk', 4, 60)
                """,
                (new_id,),
            )
        conn.commit()
        return {"message": "Hesap oluşturuldu", "username": clean_username, "email": clean_email}
    except (sqlite3.IntegrityError, PostgreSQLIntegrityError):
        conn.rollback()
        raise HTTPException(status_code=409, detail="Bu kullanıcı adı veya e-posta zaten kullanılıyor")
    finally:
        conn.close()


def compute_bmi(weight_kg, height_cm) -> float | None:
    try:
        w = float(weight_kg) if weight_kg is not None else 0.0
        h = float(height_cm) if height_cm is not None else 0.0
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    return round(w / ((h / 100.0) ** 2), 1)


def _num_changed(a, b) -> bool:
    if a is None and b is None:
        return False
    if a is None or b is None:
        return True
    try:
        return abs(float(a) - float(b)) > 1e-6
    except (TypeError, ValueError):
        return a != b


def record_body_measurement_log(
    conn,
    user_id: int,
    weight_kg: float,
    height_cm: float | None = None,
    recorded_date: str | None = None,
):
    date_str = str(recorded_date or "").strip() or datetime.now(timezone.utc).date().isoformat()
    w_val = round(float(weight_kg), 2)
    h_val = round(float(height_cm), 2) if height_cm is not None and float(height_cm) > 0 else None
    bmi_val = compute_bmi(w_val, h_val)

    conn.execute(
        """
        INSERT INTO body_measurement_logs (user_id, recorded_date, weight_kg, height_cm, bmi)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(user_id, recorded_date) DO UPDATE SET
            weight_kg = excluded.weight_kg,
            height_cm = excluded.height_cm,
            bmi = excluded.bmi,
            updated_at = CURRENT_TIMESTAMP
        """,
        (user_id, date_str, w_val, h_val, bmi_val),
    )


def list_body_measurements(user_id: int, days: int = 365) -> dict:
    clamped_days = max(30, min(730, int(days or 365)))
    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=clamped_days)).date().isoformat()

    user_info = get_user_by_id(user_id, include_avatar=False, include_nutrition=False)
    if not user_info:
        raise HTTPException(status_code=404, detail="Kullanıcı bulunamadı")

    current_weight = user_info.get("weight")
    current_height = user_info.get("height")
    current_bmi = compute_bmi(current_weight, current_height)

    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT id, recorded_date, weight_kg, height_cm, bmi, updated_at
            FROM body_measurement_logs
            WHERE user_id = ? AND recorded_date >= ?
            ORDER BY recorded_date ASC, id ASC
            """,
            (user_id, cutoff_date),
        ).fetchall()
        latest_row = conn.execute(
            """
            SELECT recorded_date, updated_at
            FROM body_measurement_logs
            WHERE user_id = ?
            ORDER BY recorded_date DESC, id DESC
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
    finally:
        conn.close()

    logs = []
    for r in rows:
        item = dict(r)
        logs.append(
            {
                "id": int(item["id"]),
                "recorded_date": str(item["recorded_date"]),
                "weight_kg": round(float(item["weight_kg"]), 2),
                "height_cm": (
                    round(float(item["height_cm"]), 2)
                    if item.get("height_cm") is not None
                    else None
                ),
                "bmi": (
                    round(float(item["bmi"]), 1)
                    if item.get("bmi") is not None
                    else compute_bmi(item.get("weight_kg"), item.get("height_cm") or current_height)
                ),
                "updated_at": str(item.get("updated_at") or item["recorded_date"]),
            }
        )

    if latest_row is None:
        raw_ts = str(user_info.get("updated_at") or user_info.get("created_at") or "").strip()
        last_recorded_at = raw_ts or None
        if current_weight is not None and float(current_weight) > 0:
            baseline_date = (
                raw_ts[:10]
                if len(raw_ts) >= 10 and raw_ts[4] == "-" and raw_ts[7] == "-"
                else datetime.now(timezone.utc).date().isoformat()
            )
            logs.append(
                {
                    "id": 0,
                    "recorded_date": baseline_date,
                    "weight_kg": round(float(current_weight), 2),
                    "height_cm": (
                        round(float(current_height), 2)
                        if current_height is not None and float(current_height) > 0
                        else None
                    ),
                    "bmi": current_bmi,
                    "updated_at": raw_ts or baseline_date,
                }
            )
    else:
        latest_dict = dict(latest_row)
        last_recorded_at = str(latest_dict.get("updated_at") or latest_dict.get("recorded_date"))

    return {
        "logs": logs,
        "last_recorded_at": last_recorded_at,
        "current_weight": round(float(current_weight), 2) if current_weight else None,
        "current_height": round(float(current_height), 2) if current_height else None,
        "current_bmi": current_bmi,
    }


def update_user_profile(data: dict, user_ref: Union[int, str]):
    conn = get_db()
    try:
        if isinstance(user_ref, int) and not isinstance(user_ref, bool):
            user_row = conn.execute(
                "SELECT id, username, role, is_admin FROM users WHERE id=?",
                (user_ref,),
            ).fetchone()
        else:
            user_row = conn.execute(
                "SELECT id, username, role, is_admin FROM users WHERE username=? OR LOWER(username)=LOWER(?)",
                (str(user_ref), str(user_ref)),
            ).fetchone()
        if not user_row:
            return None
        user_dict = dict(user_row)
        user_id = int(user_dict["id"])
        is_admin = bool(user_dict.get("is_admin") or user_dict.get("role") == "admin")
        if is_admin:
            return get_user_by_id(user_id)

        prev_measure_row = conn.execute(
            "SELECT height, weight FROM athlete_profiles WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        prev_measure = dict(prev_measure_row) if prev_measure_row else {}
        prev_height = prev_measure.get("height")
        prev_weight = prev_measure.get("weight")

        athlete_allowed = (
            "nickname", "age", "gender", "height", "weight",
            "target_weight", "fitness_level", "goal", "days_per_week",
            "session_time_mins", "stagnation_detected",
        )
        athlete_fields: list[str] = []
        athlete_values: list[Any] = []
        changed = False

        # 1) Biyometrik / sporcu alanları -> yalnızca athlete_profiles
        for key in athlete_allowed:
            val = data.get(key)
            if val is None:
                continue
            athlete_fields.append(f"{key}=?")
            if key == "target_weight":
                num_val = float(val)
                athlete_values.append(None if num_val <= 0 else round(num_val, 2))
            else:
                athlete_values.append(val)

        if athlete_fields:
            ap_exists = conn.execute(
                "SELECT user_id FROM athlete_profiles WHERE user_id=?", (user_id,)
            ).fetchone()
            if ap_exists:
                conn.execute(
                    f"UPDATE athlete_profiles SET {', '.join(athlete_fields)}, updated_at=CURRENT_TIMESTAMP WHERE user_id=?",
                    athlete_values + [user_id],
                )
            else:
                col_names = [f.split("=")[0] for f in athlete_fields]
                placeholders = ", ".join(["?"] * len(athlete_values))
                conn.execute(
                    f"INSERT INTO athlete_profiles (user_id, {', '.join(col_names)}) VALUES (?, {placeholders})",
                    [user_id] + athlete_values,
                )
            changed = True

        # 2) E-posta -> yalnızca users
        if data.get("email") is not None:
            conn.execute(
                "UPDATE users SET email = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (data["email"], user_id),
            )
            changed = True

        # 3) Avatar -> yalnızca user_avatars
        if "avatar_url" in data and data["avatar_url"] is not None:
            upsert_user_avatar(conn, user_id, str(data["avatar_url"]))
            changed = True

        # 4) dashboard_preferences -> user_preferences + training_programs
        if data.get("dashboard_preferences") is not None:
            raw_prefs = str(data["dashboard_preferences"])
            if len(raw_prefs.encode("utf-8")) > 32 * 1024:
                raise HTTPException(
                    status_code=400,
                    detail="dashboard_preferences boyutu 32KB sınırını aşamaz",
                )
            try:
                parsed_prefs = json.loads(raw_prefs)
            except (TypeError, ValueError, json.JSONDecodeError):
                raise HTTPException(
                    status_code=400,
                    detail="dashboard_preferences geçerli bir JSON nesnesi olmalıdır",
                )
            if not isinstance(parsed_prefs, dict):
                raise HTTPException(
                    status_code=400,
                    detail="dashboard_preferences geçerli bir JSON nesnesi olmalıdır",
                )
            save_dashboard_preferences_dict(conn, user_id, parsed_prefs)
            changed = True

        if changed:
            next_height = data["height"] if data.get("height") is not None else prev_height
            next_weight = data["weight"] if data.get("weight") is not None else prev_weight
            has_existing_log = conn.execute(
                "SELECT 1 FROM body_measurement_logs WHERE user_id = ? LIMIT 1",
                (user_id,),
            ).fetchone()
            if next_weight is not None and float(next_weight) > 0 and (
                not has_existing_log
                or _num_changed(prev_weight, next_weight)
                or _num_changed(prev_height, next_height)
            ):
                record_body_measurement_log(
                    conn,
                    user_id,
                    float(next_weight),
                    float(next_height) if next_height is not None else None,
                )
            conn.commit()
    finally:
        conn.close()
    return get_user_by_id(user_id)


MAX_CUSTOM_SESSION_TYPES = 30
MAX_CUSTOM_SESSION_TYPE_LENGTH = 48
_RESERVED_BUILTIN_SESSION_TYPES = frozenset({
    "push",
    "pull",
    "legs",
    "upper",
    "üst vücut",
    "ust vucut",
    "lower",
    "alt vücut",
    "alt vucut",
    "full body",
    "tam vücut",
    "tam vucut",
    "arms",
    "core",
    "rotatorlar",
    "kardiyo",
    "diğer",
    "diger",
    "custom",
})


def normalize_custom_session_types(raw_types, strict: bool = False) -> list[str]:
    if not isinstance(raw_types, list):
        return []
    if strict and len(raw_types) > MAX_CUSTOM_SESSION_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"En fazla {MAX_CUSTOM_SESSION_TYPES} özel seans türü kaydedilebilir.",
        )

    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in raw_types:
        label = " ".join(str(raw or "").split())
        if not label:
            continue
        if len(label) > MAX_CUSTOM_SESSION_TYPE_LENGTH:
            if strict:
                raise HTTPException(
                    status_code=400,
                    detail=f"Özel seans adı en fazla {MAX_CUSTOM_SESSION_TYPE_LENGTH} karakter olabilir.",
                )
            continue
        key = label.lower()
        if key in _RESERVED_BUILTIN_SESSION_TYPES or key in seen:
            continue
        seen.add(key)
        cleaned.append(label)
        if len(cleaned) >= MAX_CUSTOM_SESSION_TYPES:
            break
    return cleaned


def parse_dashboard_preferences(raw_preferences) -> dict:
    if isinstance(raw_preferences, dict):
        preferences = dict(raw_preferences)
    else:
        try:
            preferences = json.loads(raw_preferences or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            preferences = {}

    if not isinstance(preferences, dict):
        preferences = {}
    if not isinstance(preferences.get("pr_targets"), dict):
        preferences["pr_targets"] = {}
    if "custom_session_types" in preferences:
        preferences["custom_session_types"] = normalize_custom_session_types(
            preferences.get("custom_session_types")
        )
    preferences.setdefault("schema_version", 1)
    return preferences


def update_custom_session_types(user_id: int, raw_types: list[str]):
    cleaned = normalize_custom_session_types(raw_types, strict=True)
    conn = get_db()
    try:
        exists = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
        if not exists:
            return None
        update_user_preference_field(conn, user_id, "custom_session_types_json", cleaned)
        conn.commit()
    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    result = get_user_by_id(user_id)
    if result:
        result.pop("password_hash", None)
        result.pop("password_salt", None)
    return result
