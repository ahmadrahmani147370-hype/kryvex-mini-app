#!/usr/bin/env bash
set -euo pipefail

echo "KRYVEX: applying database migrations..."
alembic upgrade head

echo "KRYVEX: seeding default settings, tasks, and official social accounts..."
python -m backend.db.seed

if [[ -n "${ADMIN_USERNAME:-}" && -n "${ADMIN_PASSWORD:-}" ]]; then
  echo "KRYVEX: ensuring admin user exists (idempotent upsert)..."
  python -m backend.db.create_admin
else
  echo "KRYVEX: ADMIN_USERNAME or ADMIN_PASSWORD not set; skipping admin bootstrap."
fi

port="${PORT:-8000}"
echo "KRYVEX: starting API on 0.0.0.0:${port}"
# Render terminates TLS at its proxy, so request.client.host is the proxy's
# address unless the X-Forwarded-For header is honoured. Without this every
# player shared one per-IP auth rate-limit bucket (20/min for everyone).
exec uvicorn backend.main:app --host 0.0.0.0 --port "${port}" \
  --proxy-headers --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-*}"
