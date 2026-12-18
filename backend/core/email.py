"""Şifre sıfırlama ve e-posta bildirim yardımcıları."""
import base64
import html
import logging
import smtplib
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from core.config import (
    APP_ENV,
    SMTP_FROM,
    SMTP_HOST,
    SMTP_PASS,
    SMTP_PORT,
    SMTP_USER,
    get_admin_support_email,
)

logger = logging.getLogger("hypertrophy-x")


def mask_email(email: str) -> str:
    """E-posta adresini gizleyerek döndürür (örn: t***v@gmail.com)."""
    if not email or "@" not in email:
        return email or ""
    name, domain = email.split("@", 1)
    if len(name) <= 2:
        masked_name = name[0] + "*"
    else:
        masked_name = name[0] + "*" * (len(name) - 2) + name[-1]
    return f"{masked_name}@{domain}"


def send_security_code_email(
    to_email: str, username: str, code: str, action_type: str = "password_reset"
) -> bool:
    action_configs = {
        "registration": {
            "subject": f"Hypertrophy-X Hesap Doğrulama Kodu: {code}",
            "header": "HESAP DOĞRULAMA",
            "message": "Hypertrophy-X'e hoş geldiniz! Hesabınızı güvenle oluşturmak ve e-posta adresinizi doğrulamak için aşağıdaki 6 haneli güvenlik kodunu girin:",
        },
        "email_update": {
            "subject": f"Hypertrophy-X E-posta Değişikliği Doğrulama Kodu: {code}",
            "header": "E-POSTA DEĞİŞİKLİĞİ DOĞRULAMA",
            "message": "Hesabınızın e-posta adresini güncellemek için bir talepte bulundunuz. Aşağıdaki 6 haneli tek kullanımlık güvenlik kodunu kullanarak işlemi tamamlayabilirsiniz:",
        },
        "password_change": {
            "subject": f"Hypertrophy-X Şifre Değişikliği Onay Kodu: {code}",
            "header": "ŞİFRE DEĞİŞİKLİĞİ ONAYI",
            "message": "Hesabınızın şifresini değiştirmek için bir talepte bulundunuz. Güvenliğiniz için bu işlemi onaylamak üzere aşağıdaki 6 haneli güvenlik kodunu girin:",
        },
        "password_reset": {
            "subject": f"Hypertrophy-X Şifre Sıfırlama Kodu: {code}",
            "header": "ŞİFRE SIFIRLAMA",
            "message": "Hesabınız için şifre sıfırlama talebinde bulundunuz. Aşağıdaki 6 haneli tek kullanımlık doğrulama kodunu kullanarak yeni şifrenizi belirleyebilirsiniz:",
        },
        "delete_account": {
            "subject": f"Hypertrophy-X Hesap Silme Onay Kodu: {code}",
            "header": "HESAP SİLME ONAYI",
            "message": "Hypertrophy-X hesabınızı kalıcı olarak silmek için bir talepte bulundunuz. Hesabınızı ve tüm antrenman verilerinizi kalıcı olarak silmek için aşağıdaki 6 haneli güvenlik kodunu girin:",
        },
    }

    cfg = action_configs.get(action_type, action_configs["password_reset"])
    subject = cfg["subject"]
    header_text = cfg["header"]
    body_message = cfg["message"]

    html_content = f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="margin:0;padding:24px;background:#0b0f19;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#f1f5f9;">
  <div style="max-width:480px;margin:0 auto;background:#141b2d;border-radius:16px;padding:32px 24px;border:1px solid rgba(99,102,241,0.25);box-shadow:0 12px 40px rgba(0,0,0,0.5);">
    <div style="text-align:center;margin-bottom:24px;">
      <div style="display:inline-block;background:linear-gradient(135deg,#6366f1,#8b5cf6);color:#fff;font-weight:900;font-size:18px;padding:8px 14px;border-radius:10px;margin-bottom:12px;">HX</div>
      <h2 style="margin:0;font-size:20px;font-weight:800;color:#ffffff;letter-spacing:-0.5px;">Hypertrophy-X</h2>
      <div style="font-size:12px;color:#38bdf8;font-weight:600;margin-top:2px;">{header_text}</div>
    </div>
    <p style="font-size:14px;line-height:1.6;color:#cbd5e1;margin:0 0 16px;">
      Merhaba <strong>{username}</strong>,<br>
      {body_message}
    </p>
    <div style="background:rgba(99,102,241,0.12);border:2px dashed rgba(99,102,241,0.5);border-radius:12px;text-align:center;padding:18px 10px;margin:24px 0;">
      <div style="font-size:11px;font-weight:700;letter-spacing:1px;color:#94a3b8;margin-bottom:6px;text-transform:uppercase;">Güvenlik Kodunuz</div>
      <div style="font-size:28px;font-weight:900;letter-spacing:6px;padding-left:6px;line-height:1.2;white-space:nowrap;word-break:keep-all;color:#38bdf8;font-family:'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace;">{code}</div>
      <div style="font-size:11.5px;color:#94a3b8;margin-top:6px;">⏱️ Bu kod <strong>5 dakika</strong> boyunca geçerlidir.</div>
    </div>
    <p style="font-size:12px;line-height:1.5;color:#94a3b8;margin:0 0 20px;">
      Eğer bu işlemi siz başlatmadıysanız lütfen bu e-postayı dikkate almayınız. Bilgileriniz siz bu kodu girmedikçe değişmeyecektir.
    </p>
    <div style="border-top:1px solid rgba(148,163,184,0.15);padding-top:16px;text-align:center;font-size:11px;color:#64748b;">
      Hypertrophy-X Akıllı Egzersiz Platformu
    </div>
  </div>
</body>
</html>"""
    plain_content = (
        f"Merhaba {username},\n\n{body_message}\n\nDoğrulama kodunuz: {code}\n"
        "Bu kod 5 dakika boyunca geçerlidir.\n\nHypertrophy-X Ekibi"
    )

    if APP_ENV != "production":
        logger.info(
            f"🔑 [GÜVENLİK KODU - {action_type.upper()}] Kullanıcı: {username} | E-posta: {to_email} | KOD: {code}"
        )
    else:
        logger.info(
            f"🔑 [GÜVENLİK KODU - {action_type.upper()}] Kullanıcı: {username}"
        )

    if not SMTP_USER or not SMTP_PASS:
        if APP_ENV == "production":
            logger.error(
                f"Production ortamında SMTP_USER veya SMTP_PASS tanımlı değil; "
                f"güvenlik kodu e-postası gönderilemedi ({action_type} / {username})."
            )
            return False
        logger.info(
            "SMTP_USER veya SMTP_PASS tanımlı olmadığı için e-posta gönderimi simüle edildi (Kod konsola yazıldı)."
        )
        return True

    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = f"Hypertrophy-X <{SMTP_FROM}>"
        msg["To"] = to_email
        msg.attach(MIMEText(plain_content, "plain", "utf-8"))
        msg.attach(MIMEText(html_content, "html", "utf-8"))
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASS)
            server.sendmail(SMTP_FROM, [to_email], msg.as_string())
        logger.info(f"Güvenlik onay e-postası başarıyla gönderildi: {to_email}")
        return True
    except Exception as exc:
        logger.error(f"E-posta gönderiminde hata: {exc}")
        return False


def send_password_reset_email(to_email: str, username: str, code: str) -> bool:
    """Geriye dönük uyumluluk: Şifre sıfırlama e-postası gönderir."""
    return send_security_code_email(to_email, username, code, action_type="password_reset")


_SUPPORT_CATEGORY_META = {
    "bug_report": ("HATA RAPORU", "#FB7185"),
    "feature_request": ("ÖZELLİK İSTEĞİ", "#FBBF24"),
    "help": ("YARDIM TALEBİ", "#34D399"),
}


def send_support_ticket_email(
    ticket_id: int,
    category: str,
    username: str,
    user_email: str,
    message: str,
    metadata: dict | None = None,
    attachment_data: str | None = None,
    attachment_name: str | None = None,
) -> bool:
    """Kullanıcı geri bildirimini veya hata raporunu Reply-To ile admin e-postasına gönderir."""
    cat_label, cat_color = _SUPPORT_CATEGORY_META.get(
        category, ("DESTEK BİLDİRİMİ", "#C084FC")
    )
    clean_username = str(username or "Bilinmeyen Kullanıcı").strip()
    clean_email = str(user_email or "").strip()
    clean_message = str(message or "").strip()
    target_email = get_admin_support_email() or SMTP_FROM

    subject = f"[{cat_label}] #{ticket_id} · @{clean_username}"

    meta_items: list[tuple[str, str]] = []
    if isinstance(metadata, dict):
        for k, v in metadata.items():
            if v is not None and str(v).strip() != "":
                meta_items.append((str(k), str(v)))

    meta_html_rows = "".join(
        f"""
        <tr>
          <td style="padding:6px 10px;border-bottom:1px solid rgba(148,163,184,0.12);color:#94a3b8;font-size:12px;font-weight:700;width:40%;">{html.escape(k)}</td>
          <td style="padding:6px 10px;border-bottom:1px solid rgba(148,163,184,0.12);color:#f8fafc;font-size:12px;">{html.escape(v)}</td>
        </tr>
        """
        for k, v in meta_items
    )
    meta_section_html = (
        f"""
        <div style="margin-top:18px;">
          <div style="font-size:11px;font-weight:800;letter-spacing:0.8px;color:#94a3b8;margin-bottom:8px;">TEKNİK DETAYLAR</div>
          <table style="width:100%;border-collapse:collapse;background:#0c101c;border-radius:10px;overflow:hidden;border:1px solid rgba(255,255,255,0.08);">
            {meta_html_rows}
          </table>
        </div>
        """
        if meta_html_rows
        else ""
    )

    escaped_msg_html = html.escape(clean_message).replace("\n", "<br>")
    reply_hint = (
        f'<a href="mailto:{html.escape(clean_email)}" style="color:#38bdf8;text-decoration:none;font-weight:700;">{html.escape(clean_email)}</a>'
        if clean_email
        else '<span style="color:#64748b;">E-posta tanımlı değil</span>'
    )

    html_content = f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="margin:0;padding:24px;background:#080b14;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#f8fafc;">
  <div style="max-width:560px;margin:0 auto;background:#101524;border-radius:16px;padding:28px 24px;border:1px solid rgba(192,132,252,0.28);">
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:18px;">
      <span style="display:inline-block;padding:4px 10px;border-radius:999px;font-size:11px;font-weight:800;letter-spacing:0.6px;background:rgba(139,92,246,0.14);color:{cat_color};border:1px solid {cat_color};">{html.escape(cat_label)}</span>
      <span style="font-size:12px;color:#94a3b8;font-weight:700;">Talep #{ticket_id}</span>
    </div>
    <h2 style="margin:0 0 6px;font-size:19px;font-weight:800;color:#ffffff;">@{html.escape(clean_username)} tarafından yeni mesaj</h2>
    <p style="margin:0 0 18px;font-size:13px;color:#94a3b8;">Yanıtlamak için doğrudan bu e-postayı yanıtlayabilirsiniz · {reply_hint}</p>
    <div style="background:#0c101c;border:1px solid rgba(255,255,255,0.08);border-radius:12px;padding:16px;font-size:14px;line-height:1.6;color:#f1f5f9;">
      {escaped_msg_html}
    </div>
    {meta_section_html}
    <div style="border-top:1px solid rgba(148,163,184,0.15);margin-top:22px;padding-top:14px;font-size:11.5px;color:#64748b;text-align:center;">
      Hypertrophy-X Destek &amp; Geri Bildirim Sistemi
    </div>
  </div>
</body>
</html>"""

    plain_meta = "\n".join(f"- {k}: {v}" for k, v in meta_items)
    plain_content = (
        f"[{cat_label}] Talep #{ticket_id}\n"
        f"Kullanıcı: @{clean_username} ({clean_email or 'E-posta yok'})\n\n"
        f"Mesaj:\n{clean_message}\n"
        + (f"\nDetaylar:\n{plain_meta}\n" if plain_meta else "")
    )

    logger.info(
        f"📩 [DESTEK TALEBİ #{ticket_id} - {cat_label}] Kullanıcı: @{clean_username} | Hedef: {target_email} | Gönderen: {SMTP_FROM}"
    )

    if APP_ENV == "test" or not SMTP_USER or not SMTP_PASS or not target_email:
        logger.info(
            "Destek e-postası test modunda veya SMTP/ADMIN_SUPPORT_EMAIL eksik olduğu için simüle edildi."
        )
        return True

    try:
        outer = MIMEMultipart("mixed")
        outer["Subject"] = subject
        outer["From"] = f"Hypertrophy-X Destek <{SMTP_FROM}>"
        outer["To"] = target_email
        if clean_email and "@" in clean_email:
            outer["Reply-To"] = clean_email

        body_part = MIMEMultipart("alternative")
        body_part.attach(MIMEText(plain_content, "plain", "utf-8"))
        body_part.attach(MIMEText(html_content, "html", "utf-8"))
        outer.attach(body_part)

        if (
            isinstance(attachment_data, str)
            and attachment_data.startswith("data:image/")
            and ";base64," in attachment_data
        ):
            try:
                header_part, b64_part = attachment_data.split(";base64,", 1)
                subtype = header_part.replace("data:image/", "").split("+", 1)[0].strip().lower()
                if subtype in {"png", "jpeg", "jpg", "webp", "gif"}:
                    if subtype == "jpg":
                        subtype = "jpeg"
                    img_bytes = base64.b64decode(b64_part, validate=True)
                    img_mime = MIMEImage(img_bytes, _subtype=subtype)
                    filename = (attachment_name or f"ticket_{ticket_id}.{subtype}").strip()
                    img_mime.add_header("Content-Disposition", "attachment", filename=filename)
                    outer.attach(img_mime)
            except Exception as attach_exc:
                logger.warning(f"Destek eki eklenemedi (#{ticket_id}): {attach_exc}")

        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=12) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASS)
            server.sendmail(SMTP_FROM, [target_email], outer.as_string())
        logger.info(f"Destek bildirimi e-posta olarak gönderildi (#{ticket_id} -> {target_email})")
        return True
    except Exception as exc:
        logger.error(f"Destek e-postası gönderilirken hata (#{ticket_id}): {exc}")
        return False
