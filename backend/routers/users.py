"""Kullanıcı profili görüntüleme ve güncelleme API uç noktaları."""
import logging
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Body, Depends, HTTPException

from core.config import ADMIN_USERNAME, DATABASE_BACKEND
from core.database import get_db
from core.email import mask_email, send_security_code_email
from core.security import _resolve_current_user, _verify_password
from models.schemas import (
    CustomSessionTypesRequest,
    DeleteAccountRequest,
    EmailConfirmRequest,
    EmailUpdateRequest,
    RequestDeleteAccountRequest,
    UserProfile,
)
from services.user_service import (
    get_user_by_id,
    list_body_measurements,
    update_custom_session_types,
    update_user_profile,
)
from services.verification_service import (
    create_security_verification,
    verify_security_code,
)

logger = logging.getLogger("hypertrophy-x")

router = APIRouter(prefix="/api/user", tags=["user"])


@router.get("")
@router.get("/")
def get_user(user: dict = Depends(_resolve_current_user)):
    full_user = get_user_by_id(user["id"], include_avatar=True)
    if full_user:
        full_user.pop("password_hash", None)
        full_user.pop("password_salt", None)
        return full_user
    return user


@router.get("/body-measurements")
def get_body_measurements(
    days: int = 365,
    current_user: dict = Depends(_resolve_current_user),
):
    """Kullanıcının geçmiş boy, kilo ve BMI ölçüm kayıtlarını döner."""
    return list_body_measurements(current_user["id"], days=days)


@router.post("")
@router.post("/")
def save_user(
    data: UserProfile = Body(...),
    current_user: dict = Depends(_resolve_current_user),
):
    try:
        # Token'daki kullanıcı sadece KENDİ profilini düzenleyebilir
        if (
            data.username is not None
            and data.username.strip().lower() != current_user["username"].strip().lower()
        ):
            raise HTTPException(status_code=403, detail="Başkasının profili düzenlenemez")

        dump = data.model_dump()
        current_email = str(current_user.get("email") or "").strip().lower()
        new_email = str(dump.get("email") or "").strip().lower()

        # E-posta adresinin sessizce OTP olmadan değiştirilmesini engelle
        if current_email and new_email and new_email != current_email:
            dump.pop("email", None)

        result = update_user_profile(dump, current_user["id"])
        if not result:
            raise HTTPException(status_code=404, detail="Kullanıcı bulunamadı")
        result.pop("password_hash", None)
        result.pop("password_salt", None)
        return result
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception(f"save_user error for user_id={current_user['id']}: {exc}")
        raise HTTPException(status_code=500, detail="Profil güncellenirken hata oluştu")


@router.put("/session-types")
def save_custom_session_types(
    data: CustomSessionTypesRequest = Body(...),
    current_user: dict = Depends(_resolve_current_user),
):
    """Kullanıcının özel seans türlerini dashboard_preferences içinde kalıcı olarak günceller."""
    try:
        result = update_custom_session_types(current_user["id"], data.custom_session_types)
        if not result:
            raise HTTPException(status_code=404, detail="Kullanıcı bulunamadı")
        return result
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception(
            f"save_custom_session_types error for user_id={current_user['id']}: {exc}"
        )
        raise HTTPException(
            status_code=500, detail="Özel seans türleri güncellenirken hata oluştu"
        )


@router.post("/email/request-update")
def request_email_update(
    data: EmailUpdateRequest = Body(...),
    current_user: dict = Depends(_resolve_current_user),
):
    """1. Adım: Kullanıcının yeni e-posta adresine 6 haneli OTP doğrulama kodu gönderir."""
    new_email = str(data.new_email or "").strip().lower()
    if not new_email or "@" not in new_email or "." not in new_email.split("@")[-1]:
        raise HTTPException(
            status_code=400, detail="Lütfen geçerli bir e-posta adresi girin."
        )

    current_email = str(current_user.get("email") or "").strip().lower()
    if current_email == new_email:
        raise HTTPException(
            status_code=400,
            detail="Girdiğiniz e-posta adresi zaten mevcut kayıtlı e-posta adresinizdir.",
        )

    # Başka bir kullanıcı tarafından kullanılıp kullanılmadığını kontrol et
    conn = get_db()
    existing = conn.execute(
        "SELECT id FROM users WHERE LOWER(email) = ? AND id != ?",
        (new_email, current_user["id"]),
    ).fetchone()
    conn.close()
    if existing:
        raise HTTPException(
            status_code=409,
            detail="Bu e-posta adresi başka bir kullanıcı tarafından kullanılmaktadır.",
        )

    return create_security_verification(
        user_id=current_user["id"],
        username=current_user["username"],
        target_email=new_email,
        action="email_update",
        payload=new_email,
    )


@router.post("/email/confirm-update")
def confirm_email_update(
    data: EmailConfirmRequest = Body(...),
    current_user: dict = Depends(_resolve_current_user),
):
    """2. Adım: Yeni e-postaya gönderilen 6 haneli OTP kodunu kontrol eder ve onaylar."""
    record, conn = verify_security_code(
        token=data.token,
        code=data.code,
        action="email_update",
        user_id=current_user["id"],
    )

    new_email = record["payload"]
    changed_at = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE users SET email = ?, email_changed_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (new_email, changed_at, current_user["id"]),
    )
    conn.execute(
        "UPDATE athlete_profiles SET email = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
        (new_email, current_user["id"]),
    )
    conn.execute(
        "UPDATE security_verifications SET used = 1 WHERE id = ?", (record["id"],)
    )
    conn.commit()
    conn.close()

    return {
        "success": True,
        "email": new_email,
        "email_changed_at": changed_at,
        "message": "E-posta adresiniz başarıyla güncellendi!",
    }


@router.post("/delete-account/request")
def request_delete_account(
    data: RequestDeleteAccountRequest = Body(...),
    current_user: dict = Depends(_resolve_current_user),
):
    """Hesap silme işlemi için parola doğrulaması yapıp kullanıcının e-posta adresine 6 haneli OTP kodu gönderir."""
    password = str(data.password or "").strip()
    if not password:
        raise HTTPException(
            status_code=400,
            detail="Hesabınızı silmek için mevcut şifrenizi girmelisiniz.",
        )

    user_id = current_user["id"]
    conn = get_db()
    try:
        user_row = conn.execute(
            "SELECT password_hash, password_salt, is_admin, username, email FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if not user_row:
            raise HTTPException(status_code=404, detail="Kullanıcı bulunamadı.")

        if (
            user_row["is_admin"]
            or current_user.get("is_admin")
            or str(user_row["username"] or "").lower() == ADMIN_USERNAME.lower()
            or str(current_user.get("username") or "").lower() == ADMIN_USERNAME.lower()
        ):
            raise HTTPException(
                status_code=403,
                detail="Sistem yöneticisi (admin) hesabı silinemez.",
            )

        if not _verify_password(password, user_row["password_hash"], user_row["password_salt"]):
            raise HTTPException(
                status_code=401,
                detail="Mevcut şifrenizi hatalı girdiniz.",
            )

        email = user_row["email"]
        if not email:
            prof_row = conn.execute(
                "SELECT email FROM athlete_profiles WHERE user_id = ?", (user_id,)
            ).fetchone()
            if prof_row and prof_row["email"]:
                email = prof_row["email"]

        if not email:
            raise HTTPException(
                status_code=400,
                detail="Kayıtlı e-posta adresiniz bulunamadı. Lütfen önce profilinizden e-posta adresinizi güncelleyin.",
            )
    finally:
        conn.close()

    return create_security_verification(
        user_id=user_id,
        username=user_row["username"],
        target_email=email,
        action="delete_account",
        payload="delete_account",
    )


@router.post("/delete-account")
@router.delete("/me")
def delete_my_account(
    data: DeleteAccountRequest = Body(...),
    current_user: dict = Depends(_resolve_current_user),
):
    """Kullanıcının kendi hesabını ve tüm ilişkili verilerini parola ve e-posta doğrulama kodu ile kalıcı olarak siler."""
    password = str(data.password or "").strip()
    if not password:
        raise HTTPException(
            status_code=400,
            detail="Hesabınızı silmek için mevcut şifrenizi girmelisiniz.",
        )

    user_id = current_user["id"]

    # Doğrulama kodu kontrolü
    if data.token or data.code:
        _v_rec, v_conn = verify_security_code(
            token=data.token or "",
            code=data.code or "",
            action="delete_account",
            user_id=user_id,
        )
        v_conn.close()
    elif data.confirmation:
        if str(data.confirmation).strip() != "HESABIMI KALICI OLARAK SİL":
            raise HTTPException(
                status_code=400,
                detail="Onay metni eşleşmiyor. Lütfen 'HESABIMI KALICI OLARAK SİL' yazın.",
            )
    else:
        raise HTTPException(
            status_code=400,
            detail="Hesabınızı silmek için e-postanıza gönderilen 6 haneli doğrulama kodunu girmelisiniz.",
        )

    user_id = current_user["id"]
    conn = get_db()
    try:
        user_row = conn.execute(
            "SELECT password_hash, password_salt, is_admin, username FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if not user_row:
            raise HTTPException(status_code=404, detail="Kullanıcı bulunamadı.")

        # Admin hesabı silme koruması
        if (
            user_row["is_admin"]
            or current_user.get("is_admin")
            or str(user_row["username"] or "").lower() == ADMIN_USERNAME.lower()
            or str(current_user.get("username") or "").lower() == ADMIN_USERNAME.lower()
        ):
            raise HTTPException(
                status_code=403,
                detail="Sistem yöneticisi (admin) hesabı silinemez.",
            )

        # Mevcut şifreyi doğrula
        if not _verify_password(password, user_row["password_hash"], user_row["password_salt"]):
            raise HTTPException(
                status_code=401,
                detail="Mevcut şifrenizi hatalı girdiniz. Hesap silinemedi.",
            )

        # Uzman sistemi ve ilişkili tabloları kontrol et
        if DATABASE_BACKEND == "postgresql":
            existing_rows = conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            ).fetchall()
            existing_tables = {str(row["tablename"]) for row in existing_rows}
        else:
            existing_rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
            existing_tables = {str(row["name"]) for row in existing_rows}

        if "expert_doms_reports" in existing_tables and "expert_doms_cases" in existing_tables:
            conn.execute(
                "DELETE FROM expert_doms_reports WHERE doms_case_id IN "
                "(SELECT id FROM expert_doms_cases WHERE user_id = ?)",
                (user_id,),
            )

        expert_tables = (
            "expert_preferences",
            "expert_checkins",
            "expert_equipment",
            "expert_constraints",
            "expert_program_versions",
            "expert_doms_cases",
        )
        for tbl in expert_tables:
            if tbl in existing_tables:
                conn.execute(f"DELETE FROM {tbl} WHERE user_id = ?", (user_id,))

        cascade_tables = (
            "password_resets",
            "security_verifications",
            "support_tickets",
            "body_measurement_logs",
            "athlete_profiles",
            "expert_profiles",
            "workouts",
            "admin_roles",
        )
        for tbl in cascade_tables:
            if tbl in existing_tables:
                conn.execute(f"DELETE FROM {tbl} WHERE user_id = ?", (user_id,))

        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.commit()
    except HTTPException:
        conn.rollback()
        raise
    except Exception as exc:
        conn.rollback()
        logger.exception(f"Hesap silinirken beklenmeyen hata: {exc}")
        raise HTTPException(
            status_code=500,
            detail="Hesap silinirken bir sunucu hatası oluştu.",
        )
    finally:
        conn.close()

    return {"success": True, "message": "Hesabınız ve tüm verileriniz başarıyla silindi."}


