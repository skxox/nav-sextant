#!/usr/bin/env bash
# 重启本地后端（改后端代码后必须重启——uvicorn 无 --reload，进程跨会话存活）。
# 用法：bash scripts/restart_backend.sh [端口]
set -e
PORT="${1:-8000}"
pkill -f "uvicorn backend.api.app" 2>/dev/null || true
sleep 1
cd "$(dirname "$0")/.."
nohup uv run uvicorn backend.api.app:app --host 127.0.0.1 --port "$PORT" > .tmp/uvicorn.log 2>&1 &
sleep 3
curl -s -o /dev/null -w "backend :$PORT up (%{http_code})\n" "http://127.0.0.1:$PORT/api/meta"
