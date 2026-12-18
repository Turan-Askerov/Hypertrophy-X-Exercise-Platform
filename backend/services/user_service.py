"""Kullanıcı CRUD ve profil yönetim servisleri."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Union
from fastapi import HTTPException

from core.database import PostgreSQLIntegrityError, get_db
from core.security import _hash_password


def get_user_by_username(username: str):
    conn = get_db()
    row = conn.execute("""
        SELECT u.id, u.username, COALESCE(u.email, ap.email, '') as email,
               COALESCE(NULLIF(u.nickname, ''), NULLIF(ap.nickname, ''), '') as nickname,
               COALESCE(NULLIF(u.avatar_url, ''), NULLIF(ap.avatar_url, ''), '') as avatar_url,
               u.password_hash, u.password_salt, u.role, u.is_active, u.is_admin, u.created_at, u.updated_at,
               COALESCE(u.password_changed_at, u.created_at) as password_changed_at,
               COALESCE(u.email_changed_at, u.created_at) as email_changed_at,
               COALESCE(ap.age, u.age) as age,
               COALESCE(ap.gender, u.gender) as gender,
               COALESCE(ap.height, u.height) as height,
               COALESCE(ap.weight, u.weight) as weight,
               COALESCE(ap.target_weight, u.target_weight) as target_weight,
               COALESCE(ap.fitness_level, u.fitness_level) as fitness_level,
               COALESCE(ap.goal, u.goal) as goal,
               COALESCE(ap.days_per_week, u.days_per_week) as days_per_week,
               COALESCE(ap.session_time_mins, u.session_time_mins) as session_time_mins,
               COALESCE(ap.stagnation_detected, u.stagnation_detected) as stagnation_detected,
               COALESCE(NULLIF(u.custom_split, '[]'), NULLIF(ap.custom_split, '[]'), '[]') as custom_split,
               COALESCE(NULLIF(u.dashboard_preferences, '{}'), NULLIF(ap.dashboard_preferences, '{}'), '{}') as dashboard_preferences,
               COALESCE(NULLIF(u.daily_nutrition, '{}'), NULLIF(ap.daily_nutrition, '{}'), '{}') as daily_nutrition,
               ar.role_title as admin_role_title, ar.permissions_json as admin_permissions
        FROM users u
        LEFT JOIN athlete_profiles ap ON u.id = ap.user_id
        LEFT JOIN admin_roles ar ON u.id = ar.user_id
        WHERE u.username = ? OR LOWER(u.username) = LOWER(?)
    """, (username, username)).fetchone()
    conn.close()
    if row:
        d = dict(row)
        if d.get("role") == "admin" or d.get("is_admin"):
            d["age"] = None
            d["height"] = None
            d["weight"] = None
            d["target_weight"] = None
            d["fitness_level"] = None
            d["goal"] = None
        return d
    return None


def get_user_by_id(user_id: int, *, include_avatar: bool = True, conn=None):
    own_conn = conn is None
    db = get_db() if own_conn else conn
    avatar_expr = (
        "COALESCE(NULLIF(u.avatar_url, ''), NULLIF(ap.avatar_url, ''), '') as avatar_url"
        if include_avatar
        else "'' as avatar_url"
    )
    try:
        row = db.execute(f"""
            SELECT u.id, u.username, COALESCE(u.email, ap.email, '') as email,
                   COALESCE(NULLIF(u.nickname, ''), NULLIF(ap.nickname, ''), '') as nickname,
                   {avatar_expr},
                   u.password_hash, u.password_salt, u.role, u.is_active, u.is_admin, u.created_at, u.updated_at,
                   COALESCE(u.password_changed_at, u.created_at) as password_changed_at,
                   COALESCE(u.email_changed_at, u.created_at) as email_changed_at,
                   COALESCE(ap.age, u.age) as age,
                   COALESCE(ap.gender, u.gender) as gender,
                   COALESCE(ap.height, u.height) as height,
                   COALESCE(ap.weight, u.weight) as weight,
                   COALESCE(ap.target_weight, u.target_weight) as target_weight,
                   COALESCE(ap.fitness_level, u.fitness_level) as fitness_level,
                   COALESCE(ap.goal, u.goal) as goal,
                   COALESCE(ap.days_per_week, u.days_per_week) as days_per_week,
                   COALESCE(ap.session_time_mins, u.session_time_mins) as session_time_mins,
                   COALESCE(ap.stagnation_detected, u.stagnation_detected) as stagnation_detected,
                   COALESCE(NULLIF(u.custom_split, '[]'), NULLIF(ap.custom_split, '[]'), '[]') as custom_split,
                   COALESCE(NULLIF(u.dashboard_preferences, '{{}}'), NULLIF(ap.dashboard_preferences, '{{}}'), '{{}}') as dashboard_preferences,
                   COALESCE(NULLIF(u.daily_nutrition, '{{}}'), NULLIF(ap.daily_nutrition, '{{}}'), '{{}}') as daily_nutrition,
                   ar.role_title as admin_role_title, ar.permissions_json as admin_permissions
            FROM users u
            LEFT JOIN athlete_profiles ap ON u.id = ap.user_id
            LEFT JOIN admin_roles ar ON u.id = ar.user_id
            WHERE u.id = ?
        """, (user_id,)).fetchone()
    finally:
        if own_conn:
            db.close()
    if row:
        d = dict(row)
        if d.get("role") == "admin" or d.get("is_admin"):
            d["age"] = None
            d["height"] = None
            d["weight"] = None
            d["target_weight"] = None
            d["fitness_level"] = None
            d["goal"] = None
        return d
    return None


def get_user_by_email_or_username(identifier: str):
    conn = get_db()
    val = str(identifier or "").strip()
    if not val:
        conn.close()
        return None
    row = conn.execute("""
        SELECT u.id, u.username, COALESCE(u.email, ap.email, '') as email, u.password_hash, u.password_salt, u.role, u.is_active, u.is_admin
        FROM users u
        LEFT JOIN athlete_profiles ap ON u.id = ap.user_id
        WHERE LOWER(u.username) = LOWER(?) OR (u.email IS NOT NULL AND u.email != '' AND LOWER(u.email) = LOWER(?))
    """, (val, val)).fetchone()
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
    # E-posta veya kullanıcı adı çakışması kontrolü
    existing = conn.execute(
        """
        SELECT u.id FROM users u
        LEFT JOIN athlete_profiles ap ON u.id = ap.user_id
        WHERE LOWER(u.username) = LOWER(?)
           OR (u.email IS NOT NULL AND u.email != '' AND LOWER(u.email) = ?)
           OR (ap.email IS NOT NULL AND ap.email != '' AND LOWER(ap.email) = ?)
        LIMIT 1
        """,
        (clean_username, clean_email, clean_email),
    ).fetchone()
    if existing:
        conn.close()
        raise HTTPException(status_code=409, detail="Bu kullanıcı adı veya e-posta adresi zaten kullanılıyor")

    h = _hash_password(password)
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO users (username, password_hash, password_salt, role, is_active, email, password_changed_at, email_changed_at) VALUES (?, ?, '', 'athlete', 1, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (clean_username, h, clean_email)
        )
        new_id = getattr(cur, "lastrowid", None)
        if not new_id:
            u_row = conn.execute("SELECT id FROM users WHERE username = ?", (clean_username,)).fetchone()
            if u_row:
                new_id = u_row["id"] if isinstance(u_row, dict) else u_row[0]
        if new_id:
            cur.execute(
                "INSERT OR IGNORE INTO athlete_profiles (user_id, age, gender, height, weight, fitness_level, goal, days_per_week, session_time_mins, email) VALUES (?, 0, 'male', 170.0, 70.0, 'Beginner', 'bulk', 4, 60, ?)",
                (new_id, clean_email)
            )
        conn.commit()
        return {"message": "Hesap oluşturuldu", "username": clean_username, "email": clean_email}
    except (sqlite3.IntegrityError, PostgreSQLIntegrityError):
        conn.close()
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

    existing = conn.execute(
        "SELECT id FROM body_measurement_logs WHERE user_id = ? AND recorded_date = ?",
        (user_id, date_str),
    ).fetchone()
    if existing:
        row_id = dict(existing)["id"]
        conn.execute(
            """
            UPDATE body_measurement_logs
            SET weight_kg = ?, height_cm = ?, bmi = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (w_val, h_val, bmi_val, row_id),
        )
    else:
        conn.execute(
            """
            INSERT INTO body_measurement_logs (user_id, recorded_date, weight_kg, height_cm, bmi)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, date_str, w_val, h_val, bmi_val),
        )


def list_body_measurements(user_id: int, days: int = 365) -> dict:
    clamped_days = max(30, min(730, int(days or 365)))
    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=clamped_days)).date().isoformat()

    user_info = get_user_by_id(user_id)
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
        conn.close()
        return None
    user_dict = dict(user_row)
    user_id = user_dict["id"]
    is_admin = bool(user_dict.get("is_admin") or user_dict.get("role") == "admin")
    if is_admin:
        conn.close()
        return get_user_by_id(user_id)

    prev_measure_row = conn.execute(
        """
        SELECT COALESCE(ap.height, u.height) as height,
               COALESCE(ap.weight, u.weight) as weight
        FROM users u
        LEFT JOIN athlete_profiles ap ON u.id = ap.user_id
        WHERE u.id = ?
        """,
        (user_id,),
    ).fetchone()
    prev_measure = dict(prev_measure_row) if prev_measure_row else {}
    prev_height = prev_measure.get("height")
    prev_weight = prev_measure.get("weight")

    fields = []
    values = []
    allowed = [
        'nickname', 'avatar_url', 'age', 'gender', 'height', 'weight',
        'target_weight', 'fitness_level', 'goal', 'days_per_week',
        'session_time_mins', 'stagnation_detected', 'email', 'dashboard_preferences',
    ]
    for key, val in data.items():
        if key in allowed and val is not None:
            if key == "dashboard_preferences":
                raw_prefs = str(val)
                if len(raw_prefs.encode("utf-8")) > 32 * 1024:
                    conn.close()
                    raise HTTPException(
                        status_code=400,
                        detail="dashboard_preferences boyutu 32KB sınırını aşamaz",
                    )
                try:
                    parsed_prefs = json.loads(raw_prefs)
                except (TypeError, ValueError, json.JSONDecodeError):
                    conn.close()
                    raise HTTPException(
                        status_code=400,
                        detail="dashboard_preferences geçerli bir JSON nesnesi olmalıdır",
                    )
                if not isinstance(parsed_prefs, dict):
                    conn.close()
                    raise HTTPException(
                        status_code=400,
                        detail="dashboard_preferences geçerli bir JSON nesnesi olmalıdır",
                    )
                fields.append(f"{key}=?")
                values.append(json.dumps(parsed_prefs, ensure_ascii=False))
            elif key == "target_weight":
                fields.append(f"{key}=?")
                num_val = float(val)
                values.append(None if num_val <= 0 else round(num_val, 2))
            else:
                fields.append(f"{key}=?")
                values.append(val)
    if fields:
        cur = conn.cursor()
        ap_exists = conn.execute("SELECT user_id FROM athlete_profiles WHERE user_id=?", (user_id,)).fetchone()
        if ap_exists:
            cur.execute(f"UPDATE athlete_profiles SET {', '.join(fields)}, updated_at=CURRENT_TIMESTAMP WHERE user_id=?", values + [user_id])
        else:
            col_names = [f.split('=')[0] for f in fields]
            placeholders = ', '.join(['?'] * len(values))
            cur.execute(f"INSERT INTO athlete_profiles (user_id, {', '.join(col_names)}) VALUES (?, {placeholders})", [user_id] + values)
        # Geriye dönük uyumluluk için users tablosunu da değişmez id üzerinden güncelle
        cur.execute(f"UPDATE users SET {', '.join(fields)}, updated_at=CURRENT_TIMESTAMP WHERE id=?", values + [user_id])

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
        row = conn.execute(
            """
            SELECT COALESCE(
                NULLIF(u.dashboard_preferences, '{}'),
                NULLIF(ap.dashboard_preferences, '{}'),
                '{}'
            ) as dashboard_preferences
            FROM users u
            LEFT JOIN athlete_profiles ap ON u.id = ap.user_id
            WHERE u.id = ?
            """,
            (user_id,),
        ).fetchone()
        if not row:
            return None

        preferences = parse_dashboard_preferences(dict(row).get("dashboard_preferences", "{}"))
        preferences["custom_session_types"] = cleaned
        preferences["schema_version"] = max(1, int(preferences.get("schema_version") or 1))
        pref_json = json.dumps(preferences, ensure_ascii=False)

        cur = conn.cursor()
        cur.execute(
            "UPDATE users SET dashboard_preferences = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (pref_json, user_id),
        )
        ap_exists = conn.execute(
            "SELECT user_id FROM athlete_profiles WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if ap_exists:
            cur.execute(
                "UPDATE athlete_profiles SET dashboard_preferences = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
                (pref_json, user_id),
            )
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
