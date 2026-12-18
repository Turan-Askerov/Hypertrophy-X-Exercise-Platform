"""Hypertrophy-X Backend Uygulaması — Modüler Ana Giriş Noktası."""
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, APIRouter, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse

# Merkezi Yapılandırma
from core.config import (
    APP_ENV,
    IS_PRODUCTION,
    CORS_ORIGINS,
    DATABASE_URL,
    DATABASE_BACKEND,
    DB_PATH,
    ADMIN_USERNAME,
    ADMIN_PASSWORD_PLAIN,
    ADMIN_PASSWORD_HASH,
    validate_runtime_configuration,
    log,
)

# Veritabanı
from core.database import get_db, init_db

# Güvenlik, Kimlik Doğrulama ve Middleware'ler
from core.security import (
    RequestLogMiddleware,
    CacheControlMiddleware,
    AuthRateLimitMiddleware,
    SecurityHeadersMiddleware,
    _resolve_current_user,
    _require_admin,
    _hash_password,
    _verify_password,
    _create_access_token,
)

# E-posta
from core.email import mask_email, send_password_reset_email

# Servis Katmanı
from services.workout_service import (
    resolve_exercise_metadata,
    get_workouts_by_user,
    create_workout,
    delete_workout,
    update_workout,
    _iter_workout_exercises,
    _sync_programs_with_real_workouts,
    _parse_dashboard_preferences,
)
from services.user_service import (
    get_user_by_username,
    get_user_by_id,
    create_user,
    update_user_profile,
)
from services.stats_service import (
    calculate_stats,
    generate_split,
    get_personal_records,
    get_top_progress,
)

# Modüler Router'lar
from routers.auth import router as auth_router
from routers.users import router as users_router
from routers.workouts import router as workouts_router
from routers.nutrition import router as nutrition_router
from routers.exercises import router as exercises_router
from routers.admin import router as admin_router
from routers.progress import router as progress_router
from routers.expert import router as expert_router
from routers.support import router as support_router
from routers.ai_coach import router as ai_coach_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_runtime_configuration()
    init_db()
    log.info("Hypertrophy-X v4.0 hazır. Ortam: %s", APP_ENV)
    yield


# FastAPI Uygulaması
app = FastAPI(title="Hypertrophy-X API", version="4.0", lifespan=lifespan)

# Middleware Katmanı
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials="*" not in CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestLogMiddleware)
app.add_middleware(CacheControlMiddleware)
app.add_middleware(AuthRateLimitMiddleware)
log.info("Middleware katmanı aktif: CORS + Cache-Control + İstek Loglama + Güvenlik Başlıkları + Giriş Limiti")

# Router Kayıtları
app.include_router(auth_router)
app.include_router(users_router)
app.include_router(workouts_router)
app.include_router(nutrition_router)
app.include_router(exercises_router)
app.include_router(admin_router)
app.include_router(progress_router)
app.include_router(expert_router)
app.include_router(support_router)
app.include_router(ai_coach_router)


# ═══════════════════════════════════════════════
# SAĞLIK KONTROLÜ — Monitoring için
# ═══════════════════════════════════════════════
@app.get("/api/health")
def health_check():
    try:
        conn = get_db()
        conn.execute("SELECT 1")
        conn.close()
        return {"status": "ok", "db": "ok", "version": "4.0"}
    except Exception as e:
        log.error("Health check DB hatası: %s", e)
        return {"status": "degraded", "db": "error"}


# ═══════════════════════════════════════════════
# GİZLİLİK POLİTİKASI (Google Play Store uyumlu)
# ═══════════════════════════════════════════════
PRIVACY_POLICY_HTML = """<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Hypertrophy-X Gizlilik Politikası</title>
  <style>
    :root { color-scheme: dark; }
    body {
      margin: 0;
      padding: 32px 18px 64px;
      background: #0b0f19;
      color: #e2e8f0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      line-height: 1.65;
    }
    main {
      max-width: 780px;
      margin: 0 auto;
      background: #131a2b;
      border: 1px solid rgba(148, 163, 184, 0.2);
      border-radius: 16px;
      padding: 28px 24px;
    }
    h1 { margin: 0 0 8px; font-size: 26px; color: #f8fafc; }
    h2 { margin: 26px 0 10px; font-size: 18px; color: #38bdf8; }
    p, li { font-size: 14.5px; color: #cbd5e1; }
    ul { padding-left: 20px; }
    .meta { font-size: 13px; color: #94a3b8; margin-bottom: 18px; }
    .note {
      background: rgba(56, 189, 248, 0.08);
      border-left: 3px solid #38bdf8;
      padding: 12px 14px;
      border-radius: 8px;
      margin-top: 16px;
      font-size: 14px;
    }
    footer {
      margin-top: 28px;
      padding-top: 16px;
      border-top: 1px solid rgba(148, 163, 184, 0.18);
      font-size: 13px;
      color: #94a3b8;
    }
  </style>
</head>
<body>
  <main>
    <h1>Hypertrophy-X Gizlilik Politikası</h1>
    <p class="meta">Son güncelleme: 2026 &middot; Hypertrophy-X Antrenman ve Gelişim Platformu</p>
    <p>
      Hypertrophy-X olarak kullanıcılarımızın kişisel verilerinin ve gizliliğinin korunmasına
      büyük önem veriyoruz. Bu politika, mobil uygulamamız ve web servislerimiz kapsamında
      hangi verilerin toplandığını, nasıl saklandığını ve haklarınızı açıklamaktadır.
    </p>

    <h2>1. Toplanan Veriler</h2>
    <ul>
      <li><strong>Hesap Bilgileri:</strong> Kullanıcı adı, takma ad, e-posta adresi, isteğe bağlı profil fotoğrafı ve bcrypt ile şifrelenmiş parola özeti.</li>
      <li><strong>Antrenman Verileri:</strong> Egzersiz kayıtları, set/tekrar/ağırlık bilgileri, süreler, salon tercihleri, antrenman notları ve özel programlar.</li>
      <li><strong>Beslenme ve Vücut Ölçümleri:</strong> Günlük kalori/makro kayıtları, boy, kilo, hedef kilo ve VKİ (BMI) geçmişi.</li>
      <li><strong>Sağlık ve Toparlanma Verileri (İsteğe Bağlı):</strong> Kas ağrısı (DOMS), sakatlık/ağrı bölgeleri, RPE değerlendirmeleri ve benzeri öznel toparlanma bilgileri.</li>
      <li><strong>Destek ve Geri Bildirim:</strong> Uygulama içinden gönderdiğiniz destek talepleri ve isteğe bağlı eklediğiniz ekran görüntüleri.</li>
    </ul>

    <h2>2. Verilerin Saklanması ve Güvenliği</h2>
    <ul>
      <li>Tüm veriler şifrelenmiş bağlantılar (HTTPS/TLS) üzerinden aktarılır ve <strong>Neon PostgreSQL</strong> bulut veritabanında güvenli olarak saklanır.</li>
      <li>Parolalar düz metin olarak asla tutulmaz; yalnızca güçlü tek yönlü <strong>bcrypt</strong> algoritmasıyla özetlenir.</li>
      <li>Oturumlar kısa ömürlü JWT erişim anahtarları ve yenileme anahtarlarıyla korunur.</li>
      <li>Verileriniz üçüncü taraflara satılmaz ve reklam amacıyla paylaşılmaz.</li>
    </ul>

    <h2>3. Yapay Zeka (AI) Koç Özelliği (İsteğe Bağlı)</h2>
    <p>
      AI Koç özelliği tamamen isteğe bağlıdır (opt-in). Bu özelliği kullandığınızda, yalnızca size
      kişiselleştirilmiş antrenman analizi sunabilmek için sohbet mesajlarınız ve izin verdiğiniz
      ölçüde antrenman/profil/beslenme/sağlık bağlamınız işlenir.
    </p>
    <ul>
      <li><strong>Sunucu Varsayılan Servisi:</strong> Yapay zeka istekleri, API anahtarınız cihazda açığa çıkmadan güvenli sunucu proxy'si üzerinden Google Gemini hizmetine iletilir ve günlük kullanım kotası uygulanır.</li>
      <li><strong>Kendi API Anahtarı (BYOK):</strong> Dilerseniz ayarlardan kendi API anahtarınızı ekleyerek doğrudan kendi hesabınızla da kullanabilirsiniz.</li>
      <li>Ayarlar ekranından AI Koç hafızasını, sağlık ve beslenme verisi paylaşımını dilediğiniz zaman kapatabilirsiniz.</li>
    </ul>

    <h2>4. Kalıcı Hesap ve Veri Silme</h2>
    <p>
      Hypertrophy-X hesabınızı ve hesabınıza bağlı tüm verileri (profil, antrenman geçmişi,
      beslenme kayıtları, vücut ölçümleri, AI sohbetleri, hafıza kayıtları ve destek talepleri)
      uygulama içinden <strong>Profil / Ayarlar &rarr; Hesabı Sil</strong> adımlarını takip ederek
      e-posta onay koduyla kalıcı olarak silebilirsiniz. Silinen veriler geri getirilemez.
    </p>

    <div class="note">
      <strong>İletişim:</strong> Gizlilik politikası veya verilerinizle ilgili her türlü soru için
      uygulama içindeki <em>Destek ve Geri Bildirim</em> bölümünden bizimle iletişime geçebilirsiniz.
    </div>

    <footer>
      &copy; Hypertrophy-X. Bu sayfa Google Play Store veri güvenliği ve gizlilik bilgilendirmesi amacıyla yayınlanmaktadır.
    </footer>
  </main>
</body>
</html>"""


@app.get("/privacy", response_class=HTMLResponse)
def privacy_policy():
    return HTMLResponse(content=PRIVACY_POLICY_HTML)


# ═══════════════════════════════════════════════
# STATIC DOSYALAR + SPA CATCH-ALL
# ÖNEMLİ: StaticFiles mount'u her şeyi yakalar. Bu yüzden SPA route'ları
# mount'tan ÖNCE bir APIRouter içine alınıyor — böylece /dashboard,
# /nutrition vb. statik dosya araması yapmadan doğrudan index.html döner.
# API istekleri ve gerçek dosyalar (css/js/img) mount tarafından sunulur.
# ═══════════════════════════════════════════════
STATIC_DIR = Path(__file__).parent / "static"

SPA_PAGES = {
    "dashboard", "workout", "history", "analyze", "progress",
    "nutrition", "profile", "admin", "admin-overview", "admin-users",
    "admin-workouts", "admin-diagnostics", "admin-support", "custom-program", "app",
    "db-management", "db-overview", "db-terminal", "db-migration",
    "db-tables", "db-maintenance", "",
}

spa_router = APIRouter()


@spa_router.get("/")
def spa_root():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/static/{filename}")
@app.get("/{filename}")
def serve_static_file(filename: str):
    file_path = STATIC_DIR / filename
    if file_path.is_file():
        return FileResponse(file_path)
    if filename in SPA_PAGES:
        return FileResponse(STATIC_DIR / "index.html")
    raise HTTPException(status_code=404, detail="İstenen kaynak bulunamadı.")


@app.get("/{path:path}")
def serve_spa(path: str):
    if path.startswith("api/"):
        raise HTTPException(status_code=405, detail="Bu işlem desteklenmiyor.")
    first = path.split("/")[0]
    if first in SPA_PAGES:
        return FileResponse(STATIC_DIR / "index.html")
    raise HTTPException(status_code=404, detail="İstenen kaynak bulunamadı.")


app.include_router(spa_router)