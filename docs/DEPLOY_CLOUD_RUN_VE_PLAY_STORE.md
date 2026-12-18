# Hypertrophy-X v4.0 — Cloud Run + Neon + Google Play Store Dağıtım Rehberi

Bu rehber, **Hypertrophy-X v4.0** backend servisini **Google Cloud Run (Always Free)** ve **Neon PostgreSQL** üzerinde düşük/sıfır maliyetle yayına almak, mobil uygulamayı **EAS Build** ile derlemek ve **Google Play Console**'a yüklemek için adım adım kontrol listesini içerir.

---

## 1. Maliyet ve Cloud Run Always Free Limitleri

`scripts/deploy-cloud-run.sh` betiği maliyet dostu varsayılanlarla gelir (`--min-instances=0 --max-instances=3 --cpu=1 --memory=512Mi --concurrency=80 --timeout=180`, bölge: `us-central1`).

| Kaynak | Aylık Always Free Limiti (Tier 1 — örn. `us-central1`) |
| --- | --- |
| İstek Sayısı | **2.000.000** istek / ay |
| İşlemci (CPU) | **180.000** vCPU-saniye / ay |
| Bellek (RAM) | **360.000** GiB-saniye / ay |
| Çıkış Trafiği (Egress) | **1 GB** / ay (Kuzey Amerika) |

> **Önemli Not:** Always Free kotası Tier 1 bölgelerde (`us-central1`, `us-east1`, `us-west1`) geçerlidir. `--min-instances=0` sayesinde uygulama kullanılmadığında sıfıra ölçeklenir ve ücret yazmaz.

### Bütçe Alarmı (Şiddetle Önerilir)

1. Google Cloud Console → **Billing → Budgets & alerts** bölümüne gidin.
2. **Create budget** ile iki eşik oluşturun:
   - **$1 / ay** bütçe uyarısı (%50, %90, %100 e-posta bildirimi)
   - **$5 / ay** bütçe uyarısı (%50, %90, %100 e-posta bildirimi)
3. İsterseniz Cloud Build görüntü deposundaki (Artifact Registry) eski container imajlarını temizleme politikası ekleyin.

---

## 2. Adım Adım Manuel Kurulum Kontrol Listesi

### Adım 1 — Neon PostgreSQL Veritabanı
- [ ] [Neon Console](https://console.neon.tech/) üzerinde yeni bir proje ve veritabanı oluşturun (ücretsiz plan başlangıç için yeterlidir).
- [ ] **Connection string** değerini kopyalayın (`postgresql://USER:PASSWORD@HOST/DBNAME?sslmode=require`).
- [ ] `sslmode=require` parametresinin bulunduğunu doğrulayın.
- [ ] Şema tabloları (yeni `ai_coach_daily_usage` tablosu dahil) uygulama ilk açıldığında `init_db()` tarafından otomatik oluşturulur.

### Adım 2 — Google Gemini API Anahtarı (AI Koç Proxy)
- [ ] [Google AI Studio](https://aistudio.google.com/) üzerinden bir Gemini API anahtarı oluşturun.
- [ ] Ücretsiz/kotalı anahtar için Google Cloud bütçe ve kota sınırlarını kontrol edin.
- [ ] Önerilen model: `gemini-2.5-flash-lite` (`AI_COACH_DAILY_LIMIT=20` ile kullanıcı başına günlük ücretsiz limit uygulanır).
- [ ] Bu anahtar asla mobil uygulamaya gömülmez; yalnızca Cloud Run ortam değişkeninde (`GEMINI_API_KEY`) saklanır.

### Adım 3 — SMTP (OTP ve Destek E-postaları)
- [ ] Gmail kullanıyorsanız hesapta **2 Adımlı Doğrulama**yı açın ve **Uygulama Şifresi (App Password)** üretin (16 karakter, boşluksuz).
- [ ] Production ortamında `SMTP_USER` veya `SMTP_PASS` eksikse güvenlik nedeniyle doğrulama kodu gönderimi fail-closed (`False`) döner ve loglara düz metin OTP kodu yazılmaz.

### Adım 4 — `cloudrun.env.yaml` Hazırlama ve Güvenli Anahtarlar
- [ ] Şablonu kopyalayın (ASLA git'e commit etmeyin):
  ```bash
  cp cloudrun.env.example cloudrun.env.yaml
  ```
- [ ] Güçlü bir `JWT_SECRET` üretin (en az 32 karakter):
  ```bash
  python3 -c "import secrets; print(secrets.token_urlsafe(48))"
  ```
- [ ] `cloudrun.env.yaml` içindeki şu alanları doldurun:
  - `APP_ENV: "production"`
  - `ENABLE_HSTS: "true"`
  - `DATABASE_URL` (Neon bağlantı adresi)
  - `JWT_SECRET`
  - `ADMIN_USERNAME` ve `ADMIN_PASSWORD` (en az 12 karakter, güçlü parola)
  - `CORS_ORIGIN` (Cloud Run URL'si; `https://...`, yıldız `*` kullanılamaz)
  - `GEMINI_API_KEY`, `AI_COACH_GEMINI_MODEL`, `AI_COACH_DAILY_LIMIT`
  - `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM`, `ADMIN_SUPPORT_EMAIL`

### Adım 5 — Google Cloud Run'a İlk Dağıtım
- [ ] GCP üzerinde bir proje oluşturun ve billing bağlayın.
- [ ] Gerekli API'leri etkinleştirin:
  ```bash
  gcloud auth login
  gcloud config set project BENIM_GCP_PROJE_ID
  gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com
  ```
- [ ] Deploy betiğini çalıştırın:
  ```bash
  GCP_PROJECT_ID=BENIM_GCP_PROJE_ID ./scripts/deploy-cloud-run.sh
  ```
- [ ] Çıktıdaki `SERVICE_URL` adresini not edin (örn. `https://hypertrophy-x-api-xxxxxx-uc.a.run.app`).
- [ ] İlk deploy sonrasında `cloudrun.env.yaml` içindeki `CORS_ORIGIN` değerini bu kesin `https://...` URL ile güncelleyip tekrar deploy edin.
- [ ] Doğrulama kontrolleri:
  - `GET {SERVICE_URL}/api/health` → `{"status":"ok","db":"ok","version":"4.0"}`
  - `GET {SERVICE_URL}/privacy` → Türkçe Gizlilik Politikası HTML sayfası (`200 OK`)

> **İpucu (Secret Manager):** Üretim güvenliğini daha da artırmak için `DATABASE_URL`, `JWT_SECRET`, `ADMIN_PASSWORD`, `GEMINI_API_KEY` ve `SMTP_PASS` değerlerini Google Secret Manager'a taşıyıp `--set-secrets` ile bağlayabilirsiniz.

### Adım 6 — Mobil Uygulama (`Hypertrophy-X-v4.0-mobile`) `eas.json` Güncelleme
- [ ] Mobil repodaki `eas.json` dosyasında `development`, `preview` ve `production` profillerindeki `env.EXPO_PUBLIC_API_URL` değerini gerçek Cloud Run URL'nizle güncelleyin (sonunda `/` olmadan):
  ```json
  "EXPO_PUBLIC_API_URL": "https://hypertrophy-x-api-xxxxxx-uc.a.run.app"
  ```
- [ ] Cihazda test etmeden önce `npx expo-doctor`, `npx tsc --noEmit` ve `npx expo lint` komutlarını çalıştırın.

### Adım 7 — EAS Build (APK Test ve Play Store AAB)
- [ ] Mobil dizinde EAS girişini yapın:
  ```bash
  npx eas-cli@latest login
  ```
- [ ] Dahili test için **APK** üretin (`preview` profili):
  ```bash
  npx eas-cli@latest build --platform android --profile preview
  ```
- [ ] Google Play Store yayını için **AAB** üretin (`production` profili):
  ```bash
  npx eas-cli@latest build --platform android --profile production
  ```

### Adım 8 — Google Play Console Yayını
- [ ] [Google Play Console](https://play.google.com/console/) üzerinde yeni uygulama oluşturun (`Hypertrophy-X`, paket adı: `com.turanaskerov.hypertrophyx`).
- [ ] **Gizlilik Politikası URL'si** alanına `{SERVICE_URL}/privacy` adresini girin.
- [ ] **Veri Güvenliği (Data Safety)** formunu doldurun:
  - Toplanan veriler: hesap/e-posta, antrenman/fitness, beslenme, vücut ölçümleri, isteğe bağlı sağlık/toparlanma (DOMS/sakatlık) ve destek kayıtları.
  - Veriler aktarım sırasında şifrelenir (HTTPS/TLS).
  - Kullanıcılar uygulama içinden kalıcı hesap ve veri silme talebinde bulunabilir (**Profil / Ayarlar → Hesabı Sil**).
- [ ] İlk önce **Internal Testing (Dahili Test)** kanalına `.aab` dosyasını yükleyip gerçek cihazda giriş, token yenileme, antrenman kaydı, AI Koç streaming ve hesap silme akışlarını doğrulayın.
- [ ] Tüm testler geçtikten sonra Closed Testing / Production sürümüne yükseltin.
