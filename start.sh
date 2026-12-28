#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ -f ".env" ]; then
  set -a
  # shellcheck disable=SC1091
  source ".env"
  set +a
fi

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"

echo "=========================================="
echo " PubMedPulse 文献关键词定时推送台"
echo " 访问地址: http://${HOST}:${PORT}"
echo "=========================================="

exec .venv/bin/python -m uvicorn app.main:app --host "$HOST" --port "$PORT"
