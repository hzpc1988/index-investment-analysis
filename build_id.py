# -*- coding: utf-8 -*-
"""内容寻址 build_id：代码 + 文档 + 目标数据日 + cache 指纹。

报告目录不强制改名，但所有产物共享同一个 build_id。
"""
from __future__ import annotations

import hashlib
import json

import version_consistency


def compute(targets: dict | None, cache_fp: str, params_hash: str = "") -> str:
    payload = {
        "version": (version_consistency.BASE / "VERSION").read_text(encoding="utf-8").strip(),
        "code": version_consistency.code_hash(),
        "docs": version_consistency.docs_hash() or "",
        "targets": {k: str(v) for k, v in sorted((targets or {}).items())},
        "cache": cache_fp,
        "params": params_hash,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:12]
