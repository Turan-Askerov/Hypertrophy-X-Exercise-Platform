"""Antrenman (Workout) CRUD, normalizasyon ve takvim senkronizasyon servisleri."""
import json
import re
import unicodedata
from datetime import date, datetime, timedelta

from fastapi import HTTPException

from core.config import DATABASE_BACKEND
from core.database import get_db
from exercise_aliases import EXERCISE_ALIASES
from exercise_catalog import EXERCISE_META_VERSION, EXERCISE_POOL
from program_schedule_sync import (
    clean_non_active_week,
    current_week_actuals,
    is_rest_day,
    reconcile_week,
)
from services.user_service import get_user_by_id, parse_dashboard_preferences


def _normalize_exercise_text(value: object) -> str:
    text = str(value or "").strip().lower()
    text = (
        text.replace("ı", "i")
        .replace("İ", "i")
        .replace("ğ", "g")
        .replace("ü", "u")
        .replace("ş", "s")
        .replace("ö", "o")
        .replace("ç", "c")
    )
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"\s*\(\s*(?:vucut agirligi|agirlikli|bodyweight|weighted)\s*\)", "", text)
    text = text.replace("dumbell", "dumbbell").replace("dumbel", "dumbbell")
    text = text.replace("barfiks", "pull up").replace("pull-up", "pull up")
    text = text.replace("pulldown", "pull down").replace("t bar", "tbar")
    text = text.replace("cross over", "crossover").replace(
        "bulgarian split squad", "bulgarian split squat"
    )
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


EXERCISE_BY_ID = {exercise["id"]: exercise for exercise in EXERCISE_POOL}
EXERCISE_ID_BY_NORMALIZED_NAME = {}
for _pool_exercise in EXERCISE_POOL:
    _n_name = _normalize_exercise_text(_pool_exercise["name"])
    if _n_name not in EXERCISE_ID_BY_NORMALIZED_NAME or not _pool_exercise.get("is_bodyweight"):
        EXERCISE_ID_BY_NORMALIZED_NAME[_n_name] = _pool_exercise["id"]
    EXERCISE_ID_BY_NORMALIZED_NAME[_normalize_exercise_text(_pool_exercise["id"])] = (
        _pool_exercise["id"]
    )


def resolve_exercise_metadata(exercise_id: object = None, exercise_name: object = None):
    """Kayıttan kanonik havuz hareketini çözer; bilinmeyen ad için None döndürür."""
    raw_id = str(exercise_id or "").strip()
    if raw_id in EXERCISE_BY_ID:
        return EXERCISE_BY_ID[raw_id]

    clean_id = re.sub(
        r"\s*\((?:vücut ağırlığı|vucut agirligi|ağırlıklı|agirlikli|bodyweight|weighted)\)",
        "",
        raw_id,
        flags=re.IGNORECASE,
    ).strip()
    if clean_id in EXERCISE_BY_ID:
        return EXERCISE_BY_ID[clean_id]

    for reference in (raw_id, clean_id, exercise_name):
        normalized = _normalize_exercise_text(reference)
        if not normalized:
            continue
        canonical_id = EXERCISE_ID_BY_NORMALIZED_NAME.get(normalized)
        if not canonical_id:
            canonical_id = EXERCISE_ALIASES.get(normalized)
        if canonical_id:
            return EXERCISE_BY_ID.get(canonical_id)
    return None


def _legacy_exercise_key(exercise_id: object = None, exercise_name: object = None) -> str:
    raw_id = str(exercise_id or "").strip()
    if raw_id.lower().startswith("legacy:"):
        suffix = raw_id.split(":", 1)[1].strip()
        return f"legacy:{suffix}" if suffix else ""
    reference = exercise_name or raw_id
    normalized = _normalize_exercise_text(reference)
    return f"legacy:{normalized}" if normalized else ""


def _canonical_exercise_from_entry(entry: dict):
    return resolve_exercise_metadata(
        entry.get("canonical_exercise_id") or entry.get("exercise_id"),
        entry.get("exercise_name") or entry.get("name"),
    )


def _is_already_normalized_entry(raw: object) -> bool:
    if not isinstance(raw, dict):
        return False
    if raw.get("exercise_meta_version") != EXERCISE_META_VERSION:
        return False
    ex_id = raw.get("exercise_id")
    canonical_id = raw.get("canonical_exercise_id")
    if not ex_id or not canonical_id or ex_id != canonical_id:
        return False
    if not raw.get("exercise_name") or not raw.get("muscle_group") or "is_bodyweight" not in raw:
        return False
    return ex_id in EXERCISE_BY_ID


def _normalize_workout_exercises(exercises, *, trust_normalized: bool = False):
    normalized = []
    for raw in exercises or []:
        if trust_normalized and _is_already_normalized_entry(raw):
            normalized.append(raw)
            continue
        entry = dict(raw)
        meta = _canonical_exercise_from_entry(entry)
        if meta:
            entry["exercise_id"] = meta["id"]
            entry["canonical_exercise_id"] = meta["id"]
            entry["exercise_name"] = meta["name"]
            
            # Chin-up özel durumu: Biceps altından eklenmişse Biceps kas grubu korunur
            is_chin_up = meta.get("id", "").startswith("chin-up") or (meta.get("analysis") or {}).get("family") == "chin_up"
            raw_group = str(raw.get("muscle_group") or raw.get("muscle") or "").strip().lower()
            if is_chin_up and raw_group in {"biceps", "pazu"}:
                entry["muscle_group"] = "Biceps"
                entry["primary_muscles"] = ["biceps", "lats"]
                if "analysis" in entry and isinstance(entry["analysis"], dict):
                    entry["analysis"]["primary_muscles"] = ["biceps", "lats"]
            else:
                entry["muscle_group"] = meta["muscle_group"]
                
            entry["is_bodyweight"] = bool(meta["is_bodyweight"])
            entry["exercise_meta_version"] = EXERCISE_META_VERSION
        else:
            entry.setdefault(
                "legacy_exercise_name",
                entry.get("exercise_name") or entry.get("name") or entry.get("exercise_id", ""),
            )
            entry["canonical_exercise_id"] = _legacy_exercise_key(
                entry.get("canonical_exercise_id") or entry.get("exercise_id"),
                entry.get("exercise_name") or entry.get("name"),
            )
            entry.setdefault("exercise_meta_version", 0)
        normalized.append(entry)
    return normalized


def _iter_workout_exercises(workout: dict):
    raw = workout.get("exercises", [])
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = []
    return _normalize_workout_exercises(raw, trust_normalized=True)


_parse_dashboard_preferences = parse_dashboard_preferences


def _schedule_week_index(
    total_weeks: int, start_date: date | datetime | str | None = None
) -> int:
    if total_weeks <= 1 or not start_date:
        return 0
    try:
        if isinstance(start_date, str):
            clean_str = start_date.replace("Z", "+00:00")
            parsed_date = datetime.fromisoformat(clean_str).date()
        elif isinstance(start_date, datetime):
            parsed_date = start_date.date()
        elif isinstance(start_date, date):
            parsed_date = start_date
        else:
            return 0
    except Exception:
        return 0

    today = date.today()
    start_monday = parsed_date - timedelta(days=parsed_date.weekday())
    today_monday = today - timedelta(days=today.weekday())
    elapsed = (today_monday - start_monday).days // 7
    if elapsed < 0:
        return 0
    return elapsed % max(1, total_weeks)


def _read_custom_program(raw_program: object) -> list:
    if isinstance(raw_program, list):
        return raw_program
    try:
        parsed = json.loads(raw_program or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    return parsed if isinstance(parsed, list) else []


def _sync_programs_with_real_workouts(user_id: int, conn=None) -> dict:
    own_conn = conn is None
    db = get_db() if own_conn else conn
    try:
        user_row = db.execute(
            "SELECT id, custom_split, dashboard_preferences, updated_at, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if not user_row:
            return {"changed": False}
        user = dict(user_row)
        custom_program = _read_custom_program(user.get("custom_split", "[]"))
        if not custom_program:
            return {"changed": False}

        today_date = date.today()
        today_index = today_date.weekday()
        week_start_iso = (today_date - timedelta(days=today_index)).isoformat()
        week_end_exclusive = (today_date + timedelta(days=1)).isoformat()

        workout_rows = db.execute(
            "SELECT * FROM workouts WHERE user_id = ? AND date >= ? AND date < ? ORDER BY date DESC",
            (user_id, week_start_iso, week_end_exclusive),
        ).fetchall()
        user_workouts = []
        for w_row in workout_rows:
            workout = dict(w_row)
            workout["exercises"] = _iter_workout_exercises(workout)
            user_workouts.append(workout)

        custom_changed = False
        preferences = _parse_dashboard_preferences(user.get("dashboard_preferences", "{}"))
        custom_date_raw = (
            preferences.get("custom_program_updated_at")
            or user.get("updated_at")
            or user.get("created_at")
        )
        custom_start_date = None
        custom_start_weekday = 0
        if custom_date_raw:
            try:
                c_date_obj = datetime.fromisoformat(str(custom_date_raw).replace("Z", "+00:00"))
                custom_start_date = c_date_obj.date()
                u_week_start = today_date - timedelta(days=today_index)
                if custom_start_date >= u_week_start:
                    custom_start_weekday = c_date_obj.weekday()
            except Exception:
                pass

        custom_actuals = current_week_actuals(user_workouts, today=today_date, min_date=custom_start_date)

        custom_week_index = _schedule_week_index(len(custom_program), custom_start_date)
        for c_idx, c_days in enumerate(custom_program):
            if isinstance(c_days, list) and len(c_days) == 7:
                if c_idx == custom_week_index:
                    reconciled, c_changed = reconcile_week(
                        c_days,
                        custom_actuals,
                        today_index,
                        start_weekday=custom_start_weekday,
                    )
                else:
                    reconciled, c_changed = clean_non_active_week(c_days, c_idx)
                if c_changed:
                    custom_program[c_idx] = reconciled
                    custom_changed = True

        if not custom_changed:
            return {"changed": False}

        c_json = json.dumps(custom_program, ensure_ascii=False)
        db.execute("UPDATE users SET custom_split = ? WHERE id = ?", (c_json, user_id))
        db.execute(
            "UPDATE athlete_profiles SET custom_split = ? WHERE user_id = ?",
            (c_json, user_id),
        )
        db.commit()
    except Exception:
        if db is not None:
            db.rollback()
        raise
    finally:
        if own_conn and db is not None:
            db.close()

    return {
        "changed": True,
        "custom_split": json.dumps(custom_program, ensure_ascii=False),
        "dashboard_preferences": preferences,
    }


def get_workouts_by_user(user_id: int, conn=None):
    own_conn = conn is None
    db = get_db() if own_conn else conn
    try:
        rows = db.execute(
            "SELECT * FROM workouts WHERE user_id = ? ORDER BY date DESC", (user_id,)
        ).fetchall()
    finally:
        if own_conn:
            db.close()
    result = []
    for row in rows:
        workout = dict(row)
        workout["exercises"] = _iter_workout_exercises(workout)
        result.append(workout)
    return result


def create_workout(user_id: int, data: dict) -> dict:
    exercises = _normalize_workout_exercises(data.get("exercises", []))
    total_volume = 0.0
    for ex in exercises:
        for s in ex.get("sets_data", []):
            total_volume += float(s.get("weight_kg", 0)) * int(s.get("reps", 0))

    values = (
        user_id,
        data.get("date", str(date.today())),
        data.get("session_type", "Workout"),
        data.get("notes", ""),
        data.get("gym_id"),
        str(data.get("gym_name") or "")[:80],
        int(data.get("duration_seconds") or 0),
        int(data.get("rest_time_seconds") or 0),
        str(data.get("entry_mode") or "live")[:30],
        total_volume,
        json.dumps(exercises, ensure_ascii=False),
    )
    conn = get_db()
    try:
        if DATABASE_BACKEND == "postgresql":
            row = conn.execute(
                """INSERT INTO workouts (user_id, date, session_type, notes, gym_id, gym_name, duration_seconds, rest_time_seconds, entry_mode, total_volume, exercises)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id""",
                values,
            ).fetchone()
            new_id = row["id"]
        else:
            cur = conn.cursor()
            cur.execute(
                """INSERT INTO workouts (user_id, date, session_type, notes, gym_id, gym_name, duration_seconds, rest_time_seconds, entry_mode, total_volume, exercises)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                values,
            )
            new_id = cur.lastrowid
        conn.commit()
        created_row = conn.execute(
            "SELECT * FROM workouts WHERE id = ? AND user_id = ?",
            (new_id, user_id),
        ).fetchone()
        saved_workout = None
        if created_row:
            saved_workout = dict(created_row)
            saved_workout["exercises"] = exercises
        _sync_programs_with_real_workouts(user_id, conn=conn)
    finally:
        conn.close()
    return {
        "success": True,
        "message": "Antrenman kaydedildi",
        "id": new_id,
        "workout": saved_workout,
    }


def delete_workout(workout_id: int, user_id: int):
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM workouts WHERE id = ? AND user_id = ?", (workout_id, user_id)
    ).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Antrenman bulunamadı")
    conn.execute(
        "DELETE FROM workouts WHERE id = ? AND user_id = ?", (workout_id, user_id)
    )
    conn.commit()
    conn.close()
    return {"success": True, "message": "Antrenman silindi"}


def update_workout(workout_id: int, data: dict, user_id: int) -> dict:
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT * FROM workouts WHERE id = ? AND user_id = ?", (workout_id, user_id)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Antrenman bulunamadı")

        fields, values = [], []
        normalized_exercises = None
        if "date" in data:
            fields.append("date=?")
            values.append(data["date"])
        if "session_type" in data:
            fields.append("session_type=?")
            values.append(data["session_type"])
        if "notes" in data:
            fields.append("notes=?")
            values.append(data["notes"])
        if "gym_id" in data:
            fields.append("gym_id=?")
            values.append(data["gym_id"])
        if "gym_name" in data:
            fields.append("gym_name=?")
            values.append(str(data["gym_name"] or "")[:80])
        if "duration_seconds" in data and data["duration_seconds"] is not None:
            fields.append("duration_seconds=?")
            values.append(int(data["duration_seconds"]))
        if "rest_time_seconds" in data and data["rest_time_seconds"] is not None:
            fields.append("rest_time_seconds=?")
            values.append(int(data["rest_time_seconds"]))
        if "entry_mode" in data and data["entry_mode"] is not None:
            fields.append("entry_mode=?")
            values.append(str(data["entry_mode"])[:30])
        if "exercises" in data and data["exercises"] is not None:
            normalized_exercises = _normalize_workout_exercises(data["exercises"])
            total_vol = 0.0
            for ex in normalized_exercises:
                for s in ex.get("sets_data", []):
                    total_vol += float(s.get("weight_kg", 0)) * int(s.get("reps", 0))
            fields.append("exercises=?")
            values.append(json.dumps(normalized_exercises, ensure_ascii=False))
            fields.append("total_volume=?")
            values.append(total_vol)

        if fields:
            values.extend([workout_id, user_id])
            conn.execute(
                f"UPDATE workouts SET {', '.join(fields)} WHERE id = ? AND user_id = ?",
                values,
            )
            conn.commit()
        updated_row = conn.execute(
            "SELECT * FROM workouts WHERE id = ? AND user_id = ?",
            (workout_id, user_id),
        ).fetchone()
        saved_workout = None
        if updated_row:
            saved_workout = dict(updated_row)
            saved_workout["exercises"] = (
                normalized_exercises
                if normalized_exercises is not None
                else _iter_workout_exercises(saved_workout)
            )
        _sync_programs_with_real_workouts(user_id, conn=conn)
    finally:
        conn.close()
    return {"success": True, "message": "Antrenman güncellendi", "workout": saved_workout}
