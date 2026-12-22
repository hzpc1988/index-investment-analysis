#!/usr/bin/env bash
# 新终端一条命令就绪（v56）
#
#   curl -fsSL https://gitee.com/rising-of-the-dragon/index-investment-analysis/raw/main/setup.sh | bash
#
# 这个文件**只做一件事**：把 install.py 下载下来交给 python 执行。
# 为什么不在 shell 里实现安装逻辑：v55 我在 setup.sh 里写了一份 clone，
# 又让 bootstrap.py 写了一份，两处迟早走偏——而走偏的那一份用户看不见。
# 现在安装逻辑只有一处（install.py），本脚本只是路标。
#
# 想装到别处：INDEX_SKILL_DIR=/path/to/dir bash setup.sh
# 口径：指数投资分析Skill方案.md §4.3 L9。
set -u

REPO="index-investment-analysis"
RAW="https://gitee.com/rising-of-the-dragon/${REPO}/raw/main"
TMP="$(mktemp -t ix_install.XXXXXX.py)"

cleanup() { rm -f "$TMP"; }
trap cleanup EXIT

PY=""
for cand in python3 python3.13 python3.12 python3.11 python3.10 python3.9 python; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,9) else 1)' >/dev/null 2>&1; then
    PY="$cand"; break
  fi
done
if [ -z "$PY" ]; then
  echo "✗ 没找到可运行的 Python 3.9+。Windows 可用零 Python 的 setup.ps1；Linux/macOS 请先用系统包管理器装 python3（本脚本不擅自改系统环境）。"
  exit 1
fi

echo "↓ 取 install.py"
if command -v curl >/dev/null 2>&1; then
  curl -fsSL "${RAW}/install.py" -o "$TMP" || { echo "✗ 下载失败（网络或仓库不可达）"; exit 1; }
elif command -v wget >/dev/null 2>&1; then
  wget -qO "$TMP" "${RAW}/install.py" || { echo "✗ 下载失败"; exit 1; }
else
  echo "✗ 既没有 curl 也没有 wget"
  exit 1
fi

exec "$PY" "$TMP"
