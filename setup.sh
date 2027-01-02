#!/usr/bin/env bash
# 新终端一条命令就绪（v56）
#
#   curl -fsSL https://gitee.com/rising-of-the-dragon/index-investment-analysis/raw/main/setup.sh | bash
#
# 这个文件**只做一件事**：发现 Python，并把 install.py 与 remote_sync.py 下载到临时目录，
# 再交给 install.py --dest "$Dest" 执行。为什么不在 shell 里实现安装逻辑：v55 我在
# setup.sh 里写了一份 clone，另一处又写了一份，两处迟早走偏——而走偏的那一份用户看不见。
# 现在安装逻辑只有一处（install.py），本脚本只做引导与清理临时文件。
#
# 想装到别处：INDEX_SKILL_DIR=/path/to/dir bash setup.sh
# 口径：指数投资分析Skill方案.md §4.3 L9。
set -u

REPO="index-investment-analysis"
RAW="https://gitee.com/rising-of-the-dragon/${REPO}/raw/main"
TMPDIR="$(mktemp -d -t ix_install.XXXXXX)" || { echo "✗ 无法创建临时目录"; exit 1; }

cleanup() {
  if [ -n "${TMPDIR:-}" ] && [ -d "$TMPDIR" ]; then
    rm -rf -- "$TMPDIR"
  fi
}
trap cleanup EXIT HUP INT TERM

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

fetch() {
  url="$1"; out="$2"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL "$url" -o "$out"
  elif command -v wget >/dev/null 2>&1; then
    wget -qO "$out" "$url"
  else
    echo "✗ 既没有 curl 也没有 wget"
    return 1
  fi
}

Dest="${INDEX_SKILL_DIR:-}"
if [ -z "$Dest" ]; then
  dsh="${HOME:-}/Documents/deepseek-harness/default-workspace"
  if [ -d "$dsh" ]; then
    Dest="$dsh/index-investment-analysis"
  else
    Dest="${HOME:-.}/index-investment-analysis"
  fi
fi

echo "↓ 取 install.py 与 remote_sync.py"
fetch "${RAW}/install.py" "$TMPDIR/install.py" || { echo "✗ 下载 install.py 失败（网络或仓库不可达）"; exit 1; }
fetch "${RAW}/remote_sync.py" "$TMPDIR/remote_sync.py" || { echo "✗ 下载 remote_sync.py 失败"; exit 1; }

PYTHONPATH="$TMPDIR${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
"$PY" "$TMPDIR/install.py" --dest "$Dest"
rc=$?
exit $rc
