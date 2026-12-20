"""Sunucu taraflı AI Koç (Gemini SSE proxy) ve günlük kota yönetimi."""
import json
import logging
from datetime import datetime, timezone
from typing import List, Literal

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from core.config import (
    AI_COACH_DAILY_LIMIT,
    AI_COACH_GEMINI_MODEL,
    GEMINI_API_KEY,
)
from core.database import get_db
from core.security import _resolve_current_user

logger = logging.getLogger("hypertrophy-x")

router = APIRouter(prefix="/api/ai/coach", tags=["ai-coach"])

_GEMINI_STREAM_TIMEOUT = httpx.Timeout(connect=15.0, read=120.0, write=15.0, pool=15.0)
_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"


class AICoachStreamMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=32000)

    @field_validator("content")
    @classmethod
    def _validate_content_not_blank(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Mesaj içeriği boş olamaz")
        return value


class AICoachStreamRequest(BaseModel):
    system_prompt: str = Field(default="", max_length=60000)
    messages: List[AICoachStreamMessage] = Field(min_length=1, max_length=40)


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _get_used_today(user_id: int, usage_date: str) -> int:
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT message_count FROM ai_coach_daily_usage WHERE user_id = ? AND usage_date = ?",
            (int(user_id), usage_date),
        ).fetchone()
        if not row:
            return 0
        return int(row["message_count"] or 0)
    finally:
        conn.close()


def _increment_usage(user_id: int, usage_date: str) -> None:
    conn = get_db()
    try:
        conn.execute(
            """
            INSERT INTO ai_coach_daily_usage (user_id, usage_date, message_count, updated_at)
            VALUES (?, ?, 1, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id, usage_date) DO UPDATE SET
                message_count = ai_coach_daily_usage.message_count + 1,
                updated_at = CURRENT_TIMESTAMP
            """,
            (int(user_id), usage_date),
        )
        conn.commit()
    finally:
        conn.close()


def _sanitize_error_text(text: str, secret: str) -> str:
    cleaned = str(text or "")
    if secret:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned[:500]


def _create_http_client() -> httpx.AsyncClient:
    """Testlerde kolayca mocklanabilmesi için ayrılmış AsyncClient oluşturucu."""
    return httpx.AsyncClient(timeout=_GEMINI_STREAM_TIMEOUT)


def _get_candidate_models() -> List[str]:
    ordered = [
        str(AI_COACH_GEMINI_MODEL or "").strip(),
        "gemini-3.5-flash-lite",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
    ]
    seen = set()
    candidates: List[str] = []
    for item in ordered:
        if item and item not in seen:
            seen.add(item)
            candidates.append(item)
    return candidates


def _build_gemini_payload(data: AICoachStreamRequest) -> dict:
    contents = [
        {
            "role": "model" if msg.role == "assistant" else "user",
            "parts": [{"text": msg.content}],
        }
        for msg in data.messages
    ]
    payload: dict = {
        "contents": contents,
        "generationConfig": {
            "temperature": 0.4,
            "maxOutputTokens": 2800,
        },
    }
    system_text = str(data.system_prompt or "").strip()
    if system_text:
        payload["systemInstruction"] = {"parts": [{"text": system_text}]}
    return payload


def _extract_error_signals(body_text: str) -> tuple[str, str, list[str]]:
    if not body_text:
        return "", "", []
    try:
        parsed = json.loads(body_text)
    except (ValueError, TypeError):
        return "", "", []
    if not isinstance(parsed, dict):
        return "", "", []
    err = parsed.get("error")
    if not isinstance(err, dict):
        return "", "", []
    status = str(err.get("status") or "").strip().lower()
    message = str(err.get("message") or "").strip().lower()
    reasons: list[str] = []
    details = err.get("details")
    if isinstance(details, list):
        for item in details:
            if isinstance(item, dict) and item.get("reason"):
                reasons.append(str(item["reason"]).strip().lower())
    return status, message, reasons


def _map_upstream_error(status_code: int, body_text: str = "", model: str = "") -> HTTPException:
    err_status, err_message, err_reasons = _extract_error_signals(body_text)
    combined = " ".join([err_status, err_message, *err_reasons])

    if (
        status_code in (401, 403)
        or "api_key_invalid" in combined
        or "api key not valid" in combined
        or "permission_denied" in combined
    ):
        return HTTPException(
            status_code=502,
            detail=(
                "Sunucu Gemini API anahtarı geçersiz veya yetkisiz. "
                "Lütfen sunucu GEMINI_API_KEY ayarını kontrol edin veya ayarlardan kendi API anahtarını ekle."
            ),
        )
    if status_code == 404 or "not_found" in err_status:
        return HTTPException(
            status_code=502,
            detail=(
                f"Sunucu yapay zeka modeli bulunamadı ({model}). "
                "Lütfen AI_COACH_GEMINI_MODEL ayarını kontrol edin."
            ),
        )
    if status_code == 402 or "prepayment" in err_message:
        return HTTPException(
            status_code=502,
            detail=(
                "Sunucu Gemini API bakiyesi tükendi veya ön ödeme gerekiyor (HTTP 402). "
                "Lütfen AI Studio faturalandırmasını kontrol edin veya ayarlardan kendi API anahtarını ekle."
            ),
        )
    if status_code == 429 or "resource_exhausted" in err_status:
        return HTTPException(
            status_code=429,
            detail=(
                "Yapay zeka servisi geçici olarak yoğun. "
                "Lütfen biraz sonra tekrar deneyin veya ayarlardan kendi API anahtarını ekle."
            ),
        )
    if status_code == 400 and "failed_precondition" in err_status:
        return HTTPException(
            status_code=502,
            detail=(
                "Sunucu yapay zeka servisi bölge veya hesap kısıtına takıldı (FAILED_PRECONDITION). "
                "Lütfen ayarlardan kendi API anahtarını ekle."
            ),
        )
    if 400 <= status_code < 500:
        return HTTPException(
            status_code=400,
            detail="Yapay zeka isteği işlenemedi. Lütfen mesajını düzenleyip tekrar dene.",
        )
    return HTTPException(
        status_code=502,
        detail="Yapay zeka servisinde geçici bir hata oluştu. Lütfen biraz sonra tekrar dene.",
    )


@router.get("/status")
def get_ai_coach_status(user: dict = Depends(_resolve_current_user)):
    """Varsayılan sunucu AI Koç proxy durumunu ve kullanıcının günlük kotasını döner."""
    usage_date = _today_utc()
    used_today = _get_used_today(int(user["id"]), usage_date)
    daily_limit = int(AI_COACH_DAILY_LIMIT)
    return {
        "proxy_enabled": bool(GEMINI_API_KEY),
        "provider": "gemini",
        "model": AI_COACH_GEMINI_MODEL,
        "daily_limit": daily_limit,
        "used_today": used_today,
        "remaining_today": max(0, daily_limit - used_today),
    }


@router.post("/stream")
async def stream_ai_coach_response(
    data: AICoachStreamRequest = Body(...),
    user: dict = Depends(_resolve_current_user),
):
    """Gemini SSE yanıtını sunucu API anahtarıyla güvenli şekilde aktarır."""
    api_key = str(GEMINI_API_KEY or "").strip()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="Sunucu varsayılan yapay zeka servisi henüz yapılandırılmadı. Ayarlardan kendi API anahtarını ekleyebilirsin.",
        )

    user_id = int(user["id"])
    usage_date = _today_utc()
    daily_limit = int(AI_COACH_DAILY_LIMIT)
    used_today = _get_used_today(user_id, usage_date)
    if used_today >= daily_limit:
        raise HTTPException(
            status_code=429,
            detail=(
                f"Günlük ücretsiz AI Koç limitine ({daily_limit} mesaj) ulaştın. "
                "Yarın tekrar deneyebilir veya ayarlardan kendi API anahtarını ekleyebilirsin."
            ),
        )

    candidates = _get_candidate_models()
    payload = _build_gemini_payload(data)

    client = None
    stream_ctx = None
    upstream = None

    for idx, candidate_model in enumerate(candidates):
        url = f"{_GEMINI_BASE_URL}/{candidate_model}:streamGenerateContent?alt=sse&key={api_key}"
        client = _create_http_client()
        stream_ctx = client.stream(
            "POST",
            url,
            json=payload,
            headers={"Content-Type": "application/json"},
        )
        try:
            upstream = await stream_ctx.__aenter__()
        except httpx.TimeoutException:
            await client.aclose()
            logger.warning("AI Koç upstream zaman aşımı (user_id=%s, model=%s)", user_id, candidate_model)
            raise HTTPException(
                status_code=504,
                detail="Yapay zeka servisi zaman aşımına uğradı. Lütfen tekrar dene.",
            )
        except httpx.HTTPError as exc:
            await client.aclose()
            logger.error(
                "AI Koç upstream bağlantı hatası (user_id=%s, model=%s): %s",
                user_id,
                candidate_model,
                _sanitize_error_text(str(exc), api_key),
            )
            raise HTTPException(
                status_code=502,
                detail="Yapay zeka servisine ulaşılamadı. Lütfen biraz sonra tekrar dene.",
            )

        if upstream.status_code == 200:
            break

        body_text = ""
        try:
            body_bytes = await upstream.aread()
            body_text = body_bytes.decode("utf-8", errors="ignore")
            logger.error(
                "AI Koç upstream HTTP %s (user_id=%s, model=%s): %s",
                upstream.status_code,
                user_id,
                candidate_model,
                _sanitize_error_text(body_text, api_key),
            )
        finally:
            await stream_ctx.__aexit__(None, None, None)
            await client.aclose()

        if upstream.status_code == 404 and idx < len(candidates) - 1:
            logger.warning(
                "AI Koç model=%s 404 döndü, yedek model deneniyor...",
                candidate_model,
            )
            continue

        raise _map_upstream_error(upstream.status_code, body_text, candidate_model)

    if client is None or stream_ctx is None or upstream is None:
        raise HTTPException(
            status_code=502,
            detail="Yapay zeka servisinde geçici bir hata oluştu. Lütfen biraz sonra tekrar dene.",
        )

    _increment_usage(user_id, usage_date)

    async def event_generator():
        try:
            async for chunk in upstream.aiter_bytes():
                if chunk:
                    yield chunk
        except httpx.HTTPError as exc:
            logger.error(
                "AI Koç SSE akış hatası (user_id=%s): %s",
                user_id,
                _sanitize_error_text(str(exc), api_key),
            )
        finally:
            try:
                await stream_ctx.__aexit__(None, None, None)
            finally:
                await client.aclose()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
