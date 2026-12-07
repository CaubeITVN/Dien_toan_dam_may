#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
mkdir -p data/uploads data/raw data/ocr data/processed models/dense cloud_volume

PORT="${PORT:-7860}"

if ! pgrep -f "uvicorn web.app:app" >/dev/null 2>&1; then
  nohup python -m uvicorn web.app:app --host 0.0.0.0 --port "${PORT}" > /tmp/cloud-rag.log 2>&1 < /dev/null &
fi

for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${PORT}/healthz" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

if [ -n "${CODESPACE_NAME:-}" ] && command -v gh >/dev/null 2>&1; then
  gh codespace ports visibility "${PORT}:public" -c "${CODESPACE_NAME}" >/dev/null 2>&1 || true
fi

if [ -n "${CODESPACE_NAME:-}" ] && [ -n "${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-}" ]; then
  BASE_URL="https://${CODESPACE_NAME}-${PORT}.${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN}"
else
  BASE_URL="http://127.0.0.1:${PORT}"
fi

echo "NotebookLM UI: ${BASE_URL}/"
echo "Cloud Monitor: ${BASE_URL}/cloud"
