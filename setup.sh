#!/usr/bin/env bash
# 新终端一条命令就绪（v55）
#
#   curl -fsSL https://gitee.com/rising-of-the-dragon/index-investment-analysis/raw/main/setup.sh | bash
#
# 只做一件事：把仓库拉到本地，然后交给 bootstrap.py 跑预检。
# 为什么还要这个脚本：bootstrap.py 是 python，而用户记不住也懒得敲
# 「python3 bootstrap.py」；curl 一行是唯一不需要先有仓库的入口。
#
# 口径都写在 架构论证方案.md §4.3 L9，本脚本只是那节的落地，不另立规矩。
set -u

REPO="index-investment-analysis"
HTTPS="https://gitee.com/rising-of-the-dragon/${REPO}.git"
DEST="${INDEX_SKILL_DIR:-$HOME/$REPO}"

say() { printf '%s\n' "$*"; }

# ① 已经有仓库：只对齐，不重克隆
if [ -d "$DEST/.git" ]; then
  say "① 已存在 $DEST，对齐远端…"
  git -C "$DEST" pull --rebase --autostash >/dev/null 2>&1 \
    && say "  ✓ 已是最新" || say "  ⚠️ 对齐未完成（离线或本地有改动），继续用现有版本"
else
  say "① 克隆到 $DEST …"
  if ! git clone --depth 1 "$HTTPS" "$DEST" >/dev/null 2>&1; then
    say "  ✗ 克隆失败：检查网络，或目录 $DEST 是否被占用"
    say "    也可指定别处：INDEX_SKILL_DIR=/path/to/dir bash setup.sh"
    exit 1
  fi
  say "  ✓ 完成"
fi

# ② 交给 bootstrap.py（依赖检查 + hooks + preflight）
cd "$DEST" || exit 1
if command -v python3 >/dev/null 2>&1; then
  python3 bootstrap.py
  rc=$?
else
  say "② 没找到 python3，无法自检。装好后再跑：cd $DEST && python3 bootstrap.py"
  exit 1
fi

# ③ 说清「token 从哪来」——这是唯一跨终端拿不到的本地文件
say ""
say "③ 凭据（只有这一步需要你动手，且只需做一次）"
if [ -s "$HOME/.lixinger_tokens" ] || [ -s "$HOME/.lixinger_token" ]; then
  say "  ✓ 本机已有 token 文件"
else
  say "  本机还没有。登录理杏仁 → 用户中心 / 个人设置 → Token → 新建并复制，然后："
  say "    echo '<复制的token>' >> ~/.lixinger_tokens && chmod 600 ~/.lixinger_tokens"
  say "  （建两颗更稳：失效时能自动换，不用你管）"
fi

say ""
say "就绪。以后直接敲指数名即可，例如：  cd $DEST && ./zhisu 沪深300"
exit $rc
