#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ ! -x .venv/bin/python ]; then
  if command -v python3 >/dev/null 2>&1; then
    python3 -m venv .venv
  elif command -v python >/dev/null 2>&1; then
    python -m venv .venv
  else
    echo "未找到 Python 3。请先安装 Python 3.11 或更高版本。" >&2
    exit 1
  fi
fi

if ! .venv/bin/python -c 'import fastapi, uvicorn, openai' >/dev/null 2>&1; then
  .venv/bin/python -m pip install -r requirements.txt
fi

if [ ! -f .env ]; then
  cp .env.example .env
  echo "未找到 .env，已从 .env.example 创建（默认 Mock 模式）。"
  echo "需要真实 AI 时请编辑 .env：FAS_AI_MODE=live 和 FAS_AI_API_KEY=<你的 DeepSeek API key>。"
fi

PORT="${PORT:-8000}"
echo "首页：      http://127.0.0.1:${PORT}"
echo "AI Mission：http://127.0.0.1:${PORT}/mission"
exec .venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port "$PORT"
