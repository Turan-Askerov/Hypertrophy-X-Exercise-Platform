FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080

# Non-root kullanıcı oluştur
RUN groupadd --system appuser && useradd --system --gid appuser --create-home appuser

WORKDIR /app

# Bağımlılıkları önce kur (Docker katman önbelleği için)
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

# Uygulama dosyalarını ve güncel web frontend'i kopyala
COPY backend/ ./backend/
COPY frontend/index.html ./backend/static/index.html

RUN chown -R appuser:appuser /app

USER appuser
WORKDIR /app/backend

EXPOSE 8080

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*'"]
