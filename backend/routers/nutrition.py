"""Beslenme takibi API uç noktaları (`nutrition_logs` tablosu)."""
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query

from core.database import get_db
from core.security import _resolve_current_user
from models.schemas import NutritionLogSchema, NutritionLogUpdateSchema

router = APIRouter(prefix="/api/nutrition", tags=["nutrition"])


def _row_to_entry(row) -> dict:
    d = dict(row)
    return {
        "calories": d.get("calories") or 0,
        "protein": d.get("protein") or 0,
        "carbs": d.get("carbs") or 0,
        "fat": d.get("fat") or 0,
        "notes": d.get("notes") or "",
        "updated_at": str(d.get("updated_at") or ""),
    }


@router.get("/today")
def get_today_nutrition(user: dict = Depends(_resolve_current_user)):
    today_str = str(date.today())
    conn = get_db()
    try:
        row = conn.execute(
            """
            SELECT calories, protein, carbs, fat, notes, updated_at
            FROM nutrition_logs
            WHERE user_id = ? AND log_date = ?
            """,
            (user["id"], today_str),
        ).fetchone()
    finally:
        conn.close()
    today_log = (
        _row_to_entry(row)
        if row
        else {"calories": 0, "protein": 0, "carbs": 0, "fat": 0}
    )
    return {"success": True, "log": today_log}


@router.get("/history")
def get_nutrition_history(user: dict = Depends(_resolve_current_user)):
    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT log_date, calories, protein, carbs, fat, notes, updated_at
            FROM nutrition_logs
            WHERE user_id = ?
            ORDER BY log_date DESC
            """,
            (user["id"],),
        ).fetchall()
    finally:
        conn.close()

    history_list = []
    for row in rows:
        d = dict(row)
        item = {"date": str(d["log_date"])}
        item.update(_row_to_entry(d))
        history_list.append(item)
    return {"success": True, "history": history_list}


@router.post("/log")
def save_nutrition_log(
    data: NutritionLogSchema,
    current_user: dict = Depends(_resolve_current_user),
):
    if data.username is not None and data.username != current_user["username"]:
        raise HTTPException(status_code=403, detail="Başkası için kayıt yapılamaz")

    target_date = data.log_date or str(date.today())
    if target_date > str(date.today()):
        raise HTTPException(status_code=400, detail="Gelecek gün için kayıt yapılamaz")

    calories = data.calories
    if calories <= 0:
        calories = (data.protein * 4) + (data.carbs * 4) + (data.fat * 9)

    now_str = str(datetime.now())
    notes = data.notes or ""
    saved_entry = {
        "calories": calories,
        "protein": data.protein,
        "carbs": data.carbs,
        "fat": data.fat,
        "notes": notes,
        "updated_at": now_str,
    }

    conn = get_db()
    try:
        conn.execute(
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
            (
                current_user["id"],
                target_date,
                calories,
                data.protein,
                data.carbs,
                data.fat,
                notes,
                now_str,
                now_str,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "success": True,
        "message": "Beslenme verisi kaydedildi",
        "date": target_date,
        "log": saved_entry,
    }


@router.put("/log")
def update_nutrition_log(
    data: NutritionLogUpdateSchema,
    current_user: dict = Depends(_resolve_current_user),
):
    if data.username is not None and data.username != current_user["username"]:
        raise HTTPException(status_code=403, detail="Başkası için kayıt güncellenemez")

    original_date = str(data.original_date or "")[:10]
    target_date = str(data.log_date or original_date)[:10]
    try:
        original_day = date.fromisoformat(original_date)
        target_day = date.fromisoformat(target_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Kayıt tarihi geçerli bir tarih olmalıdır")
    if target_day > date.today():
        raise HTTPException(status_code=400, detail="Gelecek gün için kayıt güncellenemez")

    calories = data.calories
    if calories <= 0:
        calories = (data.protein * 4) + (data.carbs * 4) + (data.fat * 9)

    now_str = str(datetime.now())
    notes = data.notes or ""
    conn = get_db()
    try:
        existing = conn.execute(
            "SELECT id FROM nutrition_logs WHERE user_id = ? AND log_date = ?",
            (current_user["id"], original_day.isoformat()),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Düzenlenecek beslenme kaydı bulunamadı")

        if target_day.isoformat() != original_day.isoformat():
            conflict = conn.execute(
                "SELECT id FROM nutrition_logs WHERE user_id = ? AND log_date = ?",
                (current_user["id"], target_day.isoformat()),
            ).fetchone()
            if conflict:
                raise HTTPException(
                    status_code=409,
                    detail="Seçilen tarihte zaten bir beslenme kaydı bulunuyor",
                )

        conn.execute(
            """
            UPDATE nutrition_logs
            SET log_date = ?, calories = ?, protein = ?, carbs = ?, fat = ?,
                notes = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                target_day.isoformat(),
                calories,
                data.protein,
                data.carbs,
                data.fat,
                notes,
                now_str,
                dict(existing)["id"],
                current_user["id"],
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {"success": True, "message": "Beslenme kaydı güncellendi", "date": target_day.isoformat()}


@router.delete("/log")
def delete_nutrition_log(
    log_date: str = Query(...),
    user: dict = Depends(_resolve_current_user),
):
    conn = get_db()
    try:
        cur = conn.execute(
            "DELETE FROM nutrition_logs WHERE user_id = ? AND log_date = ?",
            (user["id"], log_date),
        )
        deleted = cur.rowcount or 0
        conn.commit()
    finally:
        conn.close()
    if deleted > 0:
        return {"success": True, "message": "Beslenme kaydı silindi"}
    return {"success": False, "message": "Kayıt bulunamadı"}
