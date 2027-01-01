#!/usr/bin/env bash
# E2E テスト: 専用の Compose プロジェクトを起動し、tests/e2e/ を流して、コンテナとデータを片付ける。
# 普段のプロジェクト（workorder-impl）のコンテナとデータには触らない。
# 使用法: bash scripts/e2e_test.sh   （ポートを変えるときは WO_PORT=18000 を付ける）
set -euo pipefail
cd "$(dirname "$0")/.."

export WO_PORT="${WO_PORT:-8000}" SCHEDULE_INTERVAL_SEC="${SCHEDULE_INTERVAL_SEC:-5}"
export BACKEND_URL="http://localhost:${WO_PORT}"
# 手元の .env に設定があっても、テストからは Building OS と外部の通知先につながない
export INTAKE_POINTS="" BUILDING_OS_URL="http://localhost:5000" NOTIFY_ADAPTER=email
export WO_AUTH=off WO_AUTH_ISSUER=""
compose() { docker compose -p workorder-e2e "$@"; }

trap 'compose down -v' EXIT
compose up -d --build --wait --wait-timeout 120
uv run pytest tests/e2e/ -v --tb=short
