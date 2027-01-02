# -*- coding: utf-8 -*-
"""交付/审计共享核心（v500）：atlas 与 single 共用同一份快照/只读/清理协议。

只保留与报告类型无关的基础设施；配置文件、清单与审计 profile 仍由各自模块负责。
"""
from __future__ import annotations

import pathlib
import shutil
from typing import Iterable

import report_contract as C

#: 临时快照中不复制、必须由审计/发布阶段新生成的封签类文件。
SNAPSHOT_EXCLUDE = frozenset({
    C.SEAL_NAME, C.AUDIT_NAME, C.AUDIT_FAILURE_NAME, C.DELIVERY_STATE_NAME,
    C.ANCHOR_RECEIPT_NAME, C.BUILDING_NAME, "seal.json.tmp", "audit_report.json.tmp",
    "delivery_state.json.tmp", "anchor_receipt.json.tmp",
})


def generations_root(root: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(root).resolve().parent / ".iia_generations"


def make_readonly_tree(path: pathlib.Path) -> None:
    for p in sorted(pathlib.Path(path).rglob("*"), reverse=True):
        if p.is_file() and not C.is_link_like(p):
            C.set_readonly(p, True)


def remove_tree_force(path: pathlib.Path) -> None:
    """Windows 只读文件也能清理的目录删除（仅用于已退役的临时快照）。"""
    path = pathlib.Path(path)
    try:
        for p in path.rglob("*"):
            if p.is_file():
                try:
                    C.set_readonly(p, False)
                except OSError:
                    pass
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=True)


def snapshot_ignore_patterns(extra: Iterable[str] = ()) -> list[str]:
    return sorted(set(SNAPSHOT_EXCLUDE) | set(extra))
