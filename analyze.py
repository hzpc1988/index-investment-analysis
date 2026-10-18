#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""analyze.py —— 分析入口（唯一 CLI 契约，方案 §0.2）

    python3 analyze.py 沪深300
    python3 analyze.py 000300 --out reports/
    python3 analyze.py 沪深300 --synthetic      # 无 token 时验证链路（报告须标注合成）
    python3 analyze.py 沪深300 --offline        # 只用已落盘缓存

本文件是 `run.py` 的薄包装：参数名与行为完全转发，不重复实现任何逻辑。
保留它是因为方案 §0.2 把 `python3 analyze.py <指数>` 定为跨对话调用契约，
换掉这条命令会让所有历史对话里的指令失效。

退出码：
  0 成功 / 1 运行失败 / 2 参数或指数名无法识别
"""

from __future__ import annotations

import sys

import run as _run

#: 对外暴露的版本标记（由 VERSION 文件决定，非硬编码）
VERSION = _run._read_version()


def main() -> int:
    return _run.main(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
