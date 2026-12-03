#!/usr/bin/env bash
# STS — Smarter Trade System（旧版 Streamlit 界面）
#
# ⚠️ 这是**旧版**界面（Streamlit，端口 8501）。
#    新版 React 界面请用：./run_web.sh  → http://127.0.0.1:8600
#    两套界面读写同一份 data/ 账本，不要同时开着写。
#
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

echo "🚀 STS（旧版 Streamlit）启动中：http://127.0.0.1:${PORT}"
echo "   新版 React 界面在另一个脚本：./run_web.sh → http://127.0.0.1:8600"
echo "   按 Ctrl+C 停止"
echo

exec .venv/bin/python -m streamlit run app.py \
  --server.headless true \
  --server.address 127.0.0.1 \
  --server.port "$PORT" \
  --global.developmentMode false
