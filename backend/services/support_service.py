"""Destek, özellik isteği ve hata bildirimi servis katmanı."""
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core.config import APP_ENV
from core.database import get_db
from core.email import send_support_ticket_email

logger = logging.getLogger("hypertrophy-x")

VALID_SUPPORT_CATEGORIES = {"feature_request", "help", "bug_report"}
VALID_SUPPORT_STATUSES = {"open", "in_progress", "resolved"}
MAX_MESSAGE_LENGTH = 2000
MAX_SUBJECT_LENGTH = 160
MAX_ATTACHMENT_CHARS = 3_000_000
RATE_LIMIT_MAX_TICKETS = 5
RATE_LIMIT_WINDOW_MINUTES = 10


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _parse_metadata(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _serialize_ticket(row: Any, include_attachment: bool = True) -> Dict[str, Any]:
    item = dict(row)
    attachment = item.get("attachment_data")
    has_attachment = bool(attachment)
    return {
        "id": int(item["id"]),
        "user_id": int(item["user_id"]),
        "username": str(item.get("username") or ""),
        "user_email": str(item.get("user_email") or ""),
        "category": str(item.get("category") or "help"),
        "subject": str(item.get("subject") or ""),
        "message": str(item.get("message") or ""),
        "metadata": _parse_metadata(item.get("metadata_json")),
        "has_attachment": has_attachment,
        "attachment_data": attachment if include_attachment else None,
        "attachment_name": str(item.get("attachment_name") or ""),
        "status": str(item.get("status") or "open"),
        "admin_note": str(item.get("admin_note") or ""),
        "email_sent": bool(item.get("email_sent")),
        "created_at": str(item.get("created_at") or ""),
        "updated_at": str(item.get("updated_at") or ""),
    }


def create_support_ticket(
    user: Dict[str, Any],
    category: str,
    message: str,
    subject: Optional[str] = "",
    metadata: Optional[Dict[str, Any]] = None,
    attachment_data: Optional[str] = None,
    attachment_name: Optional[str] = "",
) -> Dict[str, Any]:
    clean_category = str(category or "").strip().lower()
    if clean_category not in VALID_SUPPORT_CATEGORIES:
        raise HTTPException(status_code=400, detail="Geçersiz destek kategorisi.")

    clean_message = str(message or "").strip()
    if not clean_message:
        raise HTTPException(status_code=400, detail="Lütfen mesajınızı yazın.")
    if len(clean_message) > MAX_MESSAGE_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"Mesajınız en fazla {MAX_MESSAGE_LENGTH} karakter olabilir.",
        )

    clean_subject = str(subject or "").strip()[:MAX_SUBJECT_LENGTH]
    clean_attachment: Optional[str] = None
    clean_attachment_name = str(attachment_name or "").strip()[:120]

    if isinstance(attachment_data, str) and attachment_data.strip():
        candidate = attachment_data.strip()
        if len(candidate) > MAX_ATTACHMENT_CHARS:
            raise HTTPException(
                status_code=400,
                detail="Eklenen görsel boyutu çok büyük (maksimum 2 MB).",
            )
        if not candidate.startswith("data:image/"):
            raise HTTPException(
                status_code=400,
                detail="Yalnızca görsel formatında ekler desteklenmektedir.",
            )
        clean_attachment = candidate

    clean_metadata: Dict[str, Any] = {}
    if isinstance(metadata, dict):
        for k, v in list(metadata.items())[:25]:
            key = str(k).strip()[:64]
            if not key or v is None:
                continue
            clean_metadata[key] = str(v).strip()[:400]

    metadata_json = json.dumps(clean_metadata, ensure_ascii=False)
    user_id = int(user["id"])
    username = str(user.get("username") or "").strip()
    user_email = str(user.get("email") or "").strip()
    now_iso = _now_iso()

    conn = get_db()
    try:
        if APP_ENV != "test":
            cutoff_iso = (
                datetime.now(timezone.utc) - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)
            ).replace(microsecond=0).isoformat()
            recent_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM support_tickets WHERE user_id = ? AND created_at >= ?",
                (user_id, cutoff_iso),
            ).fetchone()
            recent_cnt = int(dict(recent_row)["cnt"]) if recent_row else 0
            if recent_cnt >= RATE_LIMIT_MAX_TICKETS:
                raise HTTPException(
                    status_code=429,
                    detail="Çok kısa sürede birden fazla destek talebi gönderdiniz. Lütfen birkaç dakika bekleyin.",
                )

        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO support_tickets (
                user_id, username, user_email, category, subject, message,
                metadata_json, attachment_data, attachment_name, status,
                admin_note, email_sent, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', '', 0, ?, ?)
            """,
            (
                user_id,
                username,
                user_email,
                clean_category,
                clean_subject,
                clean_message,
                metadata_json,
                clean_attachment,
                clean_attachment_name,
                now_iso,
                now_iso,
            ),
        )
        ticket_id = getattr(cur, "lastrowid", None)
        if not ticket_id:
            latest_row = conn.execute(
                "SELECT id FROM support_tickets WHERE user_id = ? ORDER BY id DESC LIMIT 1",
                (user_id,),
            ).fetchone()
            ticket_id = int(dict(latest_row)["id"]) if latest_row else 0
        conn.commit()

        row = conn.execute(
            "SELECT * FROM support_tickets WHERE id = ?",
            (ticket_id,),
        ).fetchone()
        return _serialize_ticket(row, include_attachment=True)
    finally:
        conn.close()


def dispatch_support_ticket_email(ticket: Dict[str, Any]) -> None:
    """FastAPI BackgroundTasks içinde destek e-postasını gönderir ve sonucu kaydeder."""
    try:
        ticket_id = int(ticket["id"])
        sent = send_support_ticket_email(
            ticket_id=ticket_id,
            category=str(ticket.get("category") or "help"),
            username=str(ticket.get("username") or ""),
            user_email=str(ticket.get("user_email") or ""),
            message=str(ticket.get("message") or ""),
            metadata=ticket.get("metadata") if isinstance(ticket.get("metadata"), dict) else {},
            attachment_data=ticket.get("attachment_data"),
            attachment_name=ticket.get("attachment_name"),
        )
        if sent:
            conn = get_db()
            try:
                conn.execute(
                    "UPDATE support_tickets SET email_sent = 1, updated_at = ? WHERE id = ?",
                    (_now_iso(), ticket_id),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception as exc:
        logger.error(f"Arka plan destek e-postası hatası: {exc}")


def list_user_support_tickets(user_id: int, limit: int = 50) -> List[Dict[str, Any]]:
    clamped = max(1, min(100, int(limit or 50)))
    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT id, user_id, username, user_email, category, subject, message,
                   metadata_json, attachment_name, status, admin_note, email_sent,
                   created_at, updated_at,
                   CASE WHEN attachment_data IS NOT NULL AND attachment_data != '' THEN 1 ELSE 0 END AS attachment_data
            FROM support_tickets
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (int(user_id), clamped),
        ).fetchall()
        results: List[Dict[str, Any]] = []
        for row in rows:
            serialized = _serialize_ticket(row, include_attachment=False)
            serialized["has_attachment"] = bool(dict(row).get("attachment_data"))
            results.append(serialized)
        return results
    finally:
        conn.close()


def list_admin_support_tickets(
    status: Optional[str] = None,
    category: Optional[str] = None,
    limit: int = 100,
) -> Dict[str, Any]:
    clamped = max(1, min(200, int(limit or 100)))
    clauses: List[str] = []
    params: List[Any] = []

    if status and status != "all":
        clean_status = status.strip().lower()
        if clean_status not in VALID_SUPPORT_STATUSES:
            raise HTTPException(status_code=400, detail="Geçersiz durum filtresi.")
        clauses.append("status = ?")
        params.append(clean_status)

    if category and category != "all":
        clean_category = category.strip().lower()
        if clean_category not in VALID_SUPPORT_CATEGORIES:
            raise HTTPException(status_code=400, detail="Geçersiz kategori filtresi.")
        clauses.append("category = ?")
        params.append(clean_category)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    conn = get_db()
    try:
        rows = conn.execute(
            f"""
            SELECT * FROM support_tickets
            {where_sql}
            ORDER BY id DESC
            LIMIT ?
            """,
            params + [clamped],
        ).fetchall()

        count_rows = conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM support_tickets GROUP BY status"
        ).fetchall()
        counts = {"total": 0, "open": 0, "in_progress": 0, "resolved": 0}
        for cr in count_rows:
            item = dict(cr)
            st = str(item.get("status") or "")
            cnt = int(item.get("cnt") or 0)
            counts["total"] += cnt
            if st in counts:
                counts[st] = cnt

        return {
            "tickets": [_serialize_ticket(r, include_attachment=True) for r in rows],
            "counts": counts,
        }
    finally:
        conn.close()


def update_admin_support_ticket(
    ticket_id: int,
    status: Optional[str] = None,
    admin_note: Optional[str] = None,
) -> Dict[str, Any]:
    updates: List[str] = []
    params: List[Any] = []

    if status is not None:
        clean_status = str(status).strip().lower()
        if clean_status not in VALID_SUPPORT_STATUSES:
            raise HTTPException(status_code=400, detail="Geçersiz talep durumu.")
        updates.append("status = ?")
        params.append(clean_status)

    if admin_note is not None:
        updates.append("admin_note = ?")
        params.append(str(admin_note).strip()[:1000])

    if not updates:
        raise HTTPException(status_code=400, detail="Güncellenecek alan belirtilmedi.")

    updates.append("updated_at = ?")
    params.append(_now_iso())
    params.append(int(ticket_id))

    conn = get_db()
    try:
        existing = conn.execute(
            "SELECT id FROM support_tickets WHERE id = ?",
            (int(ticket_id),),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Destek talebi bulunamadı.")

        conn.execute(
            f"UPDATE support_tickets SET {', '.join(updates)} WHERE id = ?",
            params,
        )
        conn.commit()
        updated = conn.execute(
            "SELECT * FROM support_tickets WHERE id = ?",
            (int(ticket_id),),
        ).fetchone()
        return _serialize_ticket(updated, include_attachment=True)
    finally:
        conn.close()


def delete_admin_support_ticket(ticket_id: int) -> Dict[str, Any]:
    conn = get_db()
    try:
        existing = conn.execute(
            "SELECT id FROM support_tickets WHERE id = ?",
            (int(ticket_id),),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Destek talebi bulunamadı.")

        conn.execute("DELETE FROM support_tickets WHERE id = ?", (int(ticket_id),))
        conn.commit()
        return {"success": True, "deleted_id": int(ticket_id)}
    finally:
        conn.close()
