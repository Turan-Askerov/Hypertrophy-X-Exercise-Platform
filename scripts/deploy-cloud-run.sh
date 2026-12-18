#!/usr/bin/env bash
set -euo pipefail

# Hypertrophy-X v4.0 — Google Cloud Run Deploy Betiği
# Always Free katmanı için önerilen bölge: us-central1 (ABD Kuzey Amerika)
# Aylık ücretsiz limitler (us-central1 / Tier 1):
#   - 2.000.000 istek / ay
#   - 180.000 vCPU-saniye / ay
#   - 360.000 GiB-saniye / ay
#   - 1 GB Kuzey Amerika çıkış trafiği (egress) / ay

PROJECT_ID="${GCP_PROJECT_ID:-YOUR_GCP_PROJECT_ID}"
REGION="${GCP_REGION:-us-central1}"
SERVICE_NAME="${CLOUD_RUN_SERVICE:-hypertrophy-x-api}"
ENV_FILE="${CLOUD_RUN_ENV_FILE:-cloudrun.env.yaml}"

if [[ "$PROJECT_ID" == "YOUR_GCP_PROJECT_ID" ]]; then
  echo "HATA: Önce GCP proje ID'nizi ayarlayın:"
  echo "  GCP_PROJECT_ID=benim-proje-id ./scripts/deploy-cloud-run.sh"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

if ! command -v gcloud >/dev/null 2>&1; then
  echo "HATA: gcloud CLI yüklü değil. Kurulum: https://cloud.google.com/sdk/docs/install"
  exit 1
fi

echo "==> GCP projesi seçiliyor: ${PROJECT_ID}"
gcloud config set project "$PROJECT_ID"

DEPLOY_ARGS=(
  run deploy "$SERVICE_NAME"
  --source .
  --region "$REGION"
  --platform managed
  --allow-unauthenticated
  --min-instances=0
  --max-instances=3
  --cpu=1
  --memory=512Mi
  --concurrency=80
  --timeout=180
  --port=8080
)

if [[ -f "$ENV_FILE" ]]; then
  echo "==> Ortam değişkenleri dosyadan yüklenecek: ${ENV_FILE}"
  DEPLOY_ARGS+=(--env-vars-file "$ENV_FILE")
else
  echo "UYARI: ${ENV_FILE} bulunamadı. Ortam değişkenlerini Cloud Run Console üzerinden veya cloudrun.env.yaml oluşturarak ayarlamayı unutmayın."
fi

echo "==> Cloud Run servisi dağıtılıyor: ${SERVICE_NAME} (${REGION})"
gcloud "${DEPLOY_ARGS[@]}"

SERVICE_URL="$(gcloud run services describe "$SERVICE_NAME" --region "$REGION" --format='value(status.url)')"
echo ""
echo "==> Deploy tamamlandı!"
echo "    Servis URL      : ${SERVICE_URL}"
echo "    Sağlık kontrolü : ${SERVICE_URL}/api/health"
echo "    Gizlilik sayfası: ${SERVICE_URL}/privacy"
