#!/usr/bin/env bash
# STS — 新版前端（React + FastAPI）启动脚本
# 用法：./run_web.sh
# 可选：STS_PORT=8601 ./run_web.sh
#
# 与 run.sh（Streamlit 版）并存：两者读写同一份 data/ 账本，
# 但请只开一个，避免两个界面同时写 CSV。
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
  echo "❌ 未找到虚拟环境 .venv，请先运行：./install.sh"
  exit 1
fi

PORT="${STS_PORT:-8600}"

if [ ! -f "web/dist/index.html" ]; then
  echo "⚠️ 前端尚未构建，正在尝试构建…"
  if command -v pnpm >/dev/null 2>&1; then
    (cd web && pnpm install --frozen-lockfile 2>/dev/null || pnpm install && pnpm build)
  else
    echo "❌ 未找到 pnpm。请先安装 pnpm，或在 web/ 下执行 pnpm build。"
    exit 1
  fi
fi

if command -v lsof >/dev/null 2>&1 && lsof -nP -iTCP:"${PORT}" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "⚠️ 端口 ${PORT} 已被占用：http://127.0.0.1:${PORT}"
  echo "   先停止旧进程：kill \$(lsof -tiTCP:${PORT} -sTCP:LISTEN)"
  exit 1
fi

echo "🚀 STS 启动中：http://127.0.0.1:${PORT}"
echo "   接口文档：http://127.0.0.1:${PORT}/api/docs"
echo "   按 Ctrl+C 停止"
echo

STS_API_PORT="$PORT" exec .venv/bin/python -m sts.api
