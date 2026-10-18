#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""analyze.py —— 分析入口（唯一 CLI 契约）

**当前状态：P0 未开工，本脚本会如实拒绝执行**，不会伪造报告。
它的存在是为了固定跨对话调用契约，让「输入指数名 → 出报告」这件事有确定入口。

契约（与 架构论证方案.md §0.2 / manifest.cli 一致）：
  python3 analyze.py 沪深300
  python3 analyze.py 000300 --out report.html

实现阶段（P0，见方案 §七）：
  1. data_source：理杏仁 cn/index 取点位 + PE/PB/PS（36 次/2 秒，单次 ≤10 年）
  2. precompute：全量落 Parquet
  3. stats：percentile（已实现）/ calendar / stats_hold / attribution / fundamentals
  4. report：单文件 HTML（8 段固定版面）

退出码：3 = 未实现（明确区分于「跑失败」）
"""
from __future__ import annotations

import argparse
import sys

VERSION = "P0 未实现"


def main():
    ap = argparse.ArgumentParser(description="指数投资分析（当前未实现）")
    ap.add_argument("index", nargs="?", help="指数名称 / 简称 / 代码")
    ap.add_argument("--out", default="report.html")
    ap.add_argument("--no-fetch", action="store_true", help="只用本地缓存")
    args = ap.parse_args()

    print(f"analyze.py  {VERSION}")
    if not args.index:
        ap.print_help()
        return 0

    print(f"\n收到标的：{args.index}")
    print("状态：**分析引擎尚未实现**（架构论证方案.md §七 P0–P7 全部未开工）。")
    print("现在能做的：")
    print("  python3 selfcheck.py           # 校验方案与已有统计模块")
    print("  python3 -m engine.test_stats   # 分位/五档回归")
    print("\n不能做的：给出该指数的分位、持有期统计、归因、报告。")
    print("详见 manifest.json 的 pending 字段。")
    return 3


if __name__ == "__main__":
    sys.exit(main())
