# -*- coding: utf-8 -*-
"""v487 语义 build_id：输出规则 + 目标日 + 数据指纹 + 候选 B 内容身份。

不再包含版本号、代码/文档全量哈希、测试或性能实现。触发词不参与身份。
报告目录不强制改名，但所有产物共享同一个 build_id。
"""
from __future__ import annotations

import pathlib

import version_consistency
import report_identity


def compute(targets: dict | None, cache_fp: str, params_hash: str = "", *,
            root: pathlib.Path | str | None = None,
            focus: str = "all", date_mode: str = "latest",
            target_confirmed: bool = True,
            include_candidate_b: bool = True) -> str:
    """返回语义 build_id；``params_hash`` 仅为旧调用点兼容保留。"""
    _ = params_hash
    root_p = pathlib.Path(root) if root is not None else version_consistency.BASE
    identity = report_identity.build_identity(
        root_p, targets, cache_fp, focus=focus, date_mode=date_mode,
        target_confirmed=target_confirmed, include_candidate_b=include_candidate_b)
    return report_identity.identity_build_id(identity)
