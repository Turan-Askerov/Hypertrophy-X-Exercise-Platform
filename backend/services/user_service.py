"""Kullanıcı CRUD ve profil yönetim servisleri."""
import json
import sqlite3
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


def get_user_by_id(user_id: int):
    conn = get_db()
    row = conn.execute("""
        SELECT u.id, u.username, COALESCE(u.email, ap.email, '') as email,
               COALESCE(NULLIF(u.nickname, ''), NULLIF(ap.nickname, ''), '') as nickname,
               COALESCE(NULLIF(u.avatar_url, ''), NULLIF(ap.avatar_url, ''), '') as avatar_url,
               u.password_hash, u.password_salt, u.role, u.is_active, u.is_admin, u.created_at, u.updated_at,
               COALESCE(u.password_changed_at, u.created_at) as password_changed_at,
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
        WHERE u.id = ?
    """, (user_id,)).fetchone()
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
            "INSERT INTO users (username, password_hash, password_salt, role, is_active, email, password_changed_at) VALUES (?, ?, '', 'athlete', 1, ?, CURRENT_TIMESTAMP)",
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

    fields = []
    values = []
    allowed = [
        'nickname', 'avatar_url', 'age', 'gender', 'height', 'weight',
        'target_weight', 'fitness_level', 'goal', 'days_per_week',
        'session_time_mins', 'stagnation_detected', 'email',
    ]
    for key, val in data.items():
        if key in allowed and val is not None:
            fields.append(f"{key}=?")
            if key == "target_weight":
                num_val = float(val)
                values.append(None if num_val <= 0 else round(num_val, 2))
            else:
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
