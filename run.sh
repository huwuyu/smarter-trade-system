#!/usr/bin/env bash
# STS — Smarter Trade System 启动脚本
# 用法：./run.sh
# 可选：STS_PORT=8601 ./run.sh
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
  echo "❌ 未找到虚拟环境 .venv，请先运行：./install.sh"
  exit 1
fi

PORT="${STS_PORT:-8501}"

echo "🚀 STS 启动中：http://127.0.0.1:${PORT}"
echo "   按 Ctrl+C 停止"
echo

exec .venv/bin/python -m streamlit run app.py \
  --server.headless true \
  --server.address 127.0.0.1 \
  --server.port "$PORT" \
  --global.developmentMode false
