#!/usr/bin/env bash
# STS — Smarter Trade System 一键安装脚本
# 用法：./install.sh
# 可选：PYTHON_BIN=/path/to/python3.14 ./install.sh
# 默认优先使用 Homebrew 的 Python，其次才是 PATH 里的 python3。
set -euo pipefail

cd "$(dirname "$0")"

if [ -z "${PYTHON_BIN:-}" ]; then
  for candidate in \
    /opt/homebrew/bin/python3.14 \
    /opt/homebrew/bin/python3.13 \
    /opt/homebrew/bin/python3.12 \
    /opt/homebrew/bin/python3 \
    /usr/local/bin/python3.14 \
    /usr/local/bin/python3.13 \
    /usr/local/bin/python3.12 \
    /usr/local/bin/python3 \
    python3.14 python3.13 python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      PYTHON_BIN="$candidate"
      break
    fi
  done
fi

if [ -z "${PYTHON_BIN:-}" ] || ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "❌ 未找到 Python 3.10+"
  echo "   macOS 推荐：brew install python@3.14"
  echo "   或指定：PYTHON_BIN=/path/to/python3.14 ./install.sh"
  exit 1
fi

"$PYTHON_BIN" - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit(
        f"❌ 当前 Python 版本为 {sys.version.split()[0]}，需要 3.10 或更高版本。\n"
        "   macOS 推荐：brew install python@3.14"
    )
print(f"✅ 使用 Python {sys.version.split()[0]}（{sys.executable}）")
PY

if [ -d .venv ]; then
  # 检查现有 .venv 与所选 Python 是否兼容，不兼容则重建
  if ! .venv/bin/python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>/dev/null; then
    echo "♻️  现有 .venv 不可用，重新创建 ..."
    rm -rf .venv
  fi
fi

if [ ! -d .venv ]; then
  echo "📦 创建虚拟环境 .venv ..."
  "$PYTHON_BIN" -m venv .venv
fi

echo "📦 安装依赖（首次安装可能需要几分钟）..."
.venv/bin/python -m pip install -U pip
.venv/bin/python -m pip install -r requirements.txt

echo
echo "✅ 安装完成。启动：./run.sh"
