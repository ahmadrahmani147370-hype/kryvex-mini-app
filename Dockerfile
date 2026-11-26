# KRYVEX production image (Phase 13)
# Serves the FastAPI backend, Telegram bot webhook, Mini App frontend, and
# mobile admin dashboard from a single container.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ backend/
COPY bot/ bot/
COPY migrations/ migrations/
COPY frontend/ frontend/
COPY admin/ admin/
COPY assets/ assets/
COPY alembic.ini .
COPY docker-entrypoint.sh .

RUN chmod +x docker-entrypoint.sh \
    && adduser --disabled-password --gecos "" --uid 10001 kryvex \
    && chown -R kryvex:kryvex /app

USER kryvex

EXPOSE 8000

ENTRYPOINT ["./docker-entrypoint.sh"]
