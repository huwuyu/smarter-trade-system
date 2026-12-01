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

# 端口被占用时给一句人话，而不是抛 OSError / 页面白屏
if command -v lsof >/dev/null 2>&1 && lsof -nP -iTCP:"${PORT}" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "⚠️ 端口 ${PORT} 已被占用，可能已经有一个 STS 在运行："
  echo "   http://127.0.0.1:${PORT}"
  echo "   先停止旧进程：kill \$(lsof -tiTCP:${PORT} -sTCP:LISTEN)"
  echo "   或换端口启动：STS_PORT=8601 ./run.sh"
  exit 1
fi

echo "🚀 STS 启动中：http://127.0.0.1:${PORT}"
echo "   按 Ctrl+C 停止"
echo

exec .venv/bin/python -m streamlit run app.py \
  --server.headless true \
  --server.address 127.0.0.1 \
  --server.port "$PORT" \
  --global.developmentMode false
