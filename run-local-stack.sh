#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
API_HOST="${API_HOST:-0.0.0.0}"
API_PORT="${API_PORT:-8000}"
WEB_HOST="${WEB_HOST:-0.0.0.0}"
WEB_PORT="${WEB_PORT:-5173}"

if [[ -f "${ROOT_DIR}/.env.local" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${ROOT_DIR}/.env.local"
  set +a
fi

export PROMETHEUS_URL="${PROMETHEUS_URL:-http://10.35.29.108:30002}"
export REMOTE_CONTROL_PLANE_ENABLED="${REMOTE_CONTROL_PLANE_ENABLED:-true}"
export CONTROL_PLANE_HOST="${CONTROL_PLANE_HOST:-10.35.29.108}"
export CONTROL_PLANE_SSH_USER="${CONTROL_PLANE_SSH_USER:-testuser}"
export WORKER_SSH_USER="${WORKER_SSH_USER:-testuser}"
export REMOTE_KUBECONFIG="${REMOTE_KUBECONFIG:-/etc/kubernetes/admin.conf}"
export SCALE_TARGET_WORKER_IP="${SCALE_TARGET_WORKER_IP:-10.35.29.110}"
export PROTECTED_WORKER_IPS="${PROTECTED_WORKER_IPS:-10.35.29.109}"
export CA_STANDBY_WORKERS="${CA_STANDBY_WORKERS:-10.35.29.110}"
export AUTOSCALER_ACTUATOR_ENABLED="${AUTOSCALER_ACTUATOR_ENABLED:-true}"
export CA_RUNNER_ENABLED="${CA_RUNNER_ENABLED:-true}"
export VITE_API_BASE_URL="${VITE_API_BASE_URL:-http://127.0.0.1:${API_PORT}}"
export SMTP_HOST="${SMTP_HOST:-}"
export SMTP_PORT="${SMTP_PORT:-587}"
export SMTP_USE_TLS="${SMTP_USE_TLS:-true}"
export SMTP_FROM="${SMTP_FROM:-}"
export SMTP_USERNAME="${SMTP_USERNAME:-}"
export SMTP_PASSWORD="${SMTP_PASSWORD:-}"

if [[ -z "${CONTROL_PLANE_SSH_OPTIONS:-}" ]]; then
  if [[ -f "${HOME}/.ssh/predictive_autoscaler" ]]; then
    export CONTROL_PLANE_SSH_OPTIONS="-i ${HOME}/.ssh/predictive_autoscaler -o StrictHostKeyChecking=no"
  else
    export CONTROL_PLANE_SSH_OPTIONS="-o StrictHostKeyChecking=no"
  fi
fi

export WORKER_SSH_OPTIONS="${WORKER_SSH_OPTIONS:--o StrictHostKeyChecking=no}"

API_PID=""
WEB_PID=""

cleanup() {
  echo
  echo "[*] Stopping local dashboard stack..."
  if [[ -n "${WEB_PID}" ]] && kill -0 "${WEB_PID}" 2>/dev/null; then
    kill "${WEB_PID}" 2>/dev/null || true
  fi
  if [[ -n "${API_PID}" ]] && kill -0 "${API_PID}" 2>/dev/null; then
    kill "${API_PID}" 2>/dev/null || true
  fi
  wait "${WEB_PID}" 2>/dev/null || true
  wait "${API_PID}" 2>/dev/null || true
}

require_command() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "[!] Missing required command: $1"
    exit 1
  fi
}

require_file() {
  if [[ ! -f "$1" ]]; then
    echo "[!] Missing required file: $1"
    exit 1
  fi
}

trap cleanup EXIT INT TERM

cd "${ROOT_DIR}"

require_command npm
require_file "${ROOT_DIR}/.venv312/bin/uvicorn"

echo "==============================================="
echo "[*] Predictive Autoscaler local stack"
echo "==============================================="
echo "[*] API:        http://127.0.0.1:${API_PORT}"
echo "[*] Web:        http://127.0.0.1:${WEB_PORT}"
echo "[*] Prometheus: ${PROMETHEUS_URL}"
echo "[*] Master:     ${CONTROL_PLANE_SSH_USER}@${CONTROL_PLANE_HOST}"
echo "[*] Worker SSH: ${WORKER_SSH_USER}"
echo "[*] Scale target: ${SCALE_TARGET_WORKER_IP}"
echo "[*] AI actuator enabled: ${AUTOSCALER_ACTUATOR_ENABLED}"
echo "[*] CA runner enabled:   ${CA_RUNNER_ENABLED}"
if [[ -n "${SMTP_HOST}" && -n "${SMTP_FROM}" ]]; then
  echo "[*] SMTP alerts: enabled (${SMTP_FROM} via ${SMTP_HOST}:${SMTP_PORT})"
else
  echo "[*] SMTP alerts: not configured"
fi
echo "==============================================="

echo "[*] Starting API..."
"${ROOT_DIR}/.venv312/bin/uvicorn" app.main:app \
  --app-dir apps/api \
  --host "${API_HOST}" \
  --port "${API_PORT}" &
API_PID="$!"

sleep 3

echo "[*] Starting frontend..."
npm run dev --workspace apps/web -- \
  --host "${WEB_HOST}" \
  --port "${WEB_PORT}" &
WEB_PID="$!"

echo
echo "[*] Dashboard is starting."
echo "[*] Open: http://127.0.0.1:${WEB_PORT}"
echo "[*] Press Ctrl+C to stop both API and frontend."

wait "${API_PID}" "${WEB_PID}"
