#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""birth_certificate.py —— 每个显示数字的“出生证”。

输入：报告目录下的 display_manifest.json（每个数字 token 的行/列/单位/上下文）
输出：birth_certificates.json

每张证至少包含：
  · 值、单位、所在表/行/列、行标签、列头
  · 所属功能、报告版本、来源 manifest 的 sha
  · 能匹配到 facts.py 的公式；匹配不到则明确标 context-only，不冒充“已证明公式”
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re

import facts

BASE = pathlib.Path(__file__).resolve().parent

#: 列头关键词 → facts.py 指标 key
HEADER_FACT = (
    ("净期望", "hold.net_ev"),
    ("盈亏比", "hold.plr_mean"),
    ("胜率", "hold.win"),
    ("收益率", "hold.ret_mean"),
    ("PE", "valuation.pe"),
    ("PB", "valuation.pb"),
    ("PS", "valuation.ps"),
    ("分位", "valuation.pct"),
    ("XIRR", "backtest.xirr"),
    ("买入持有", "backtest.bh"),
)


def _value_of(raw: str) -> float | None:
    s = str(raw or "").replace(",", "").replace("−", "-")
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s)
    try:
        return float(m.group(0)) if m else None
    except ValueError:
        return None


def _fact_for(header: str | None) -> str | None:
    h = header or ""
    for key, fact in HEADER_FACT:
        if key in h:
            return fact
    return None


def build(feature_dir: pathlib.Path, feature: str) -> dict:
    dm_path = feature_dir / "display_manifest.json"
    if not dm_path.exists():
        raise FileNotFoundError(dm_path)
    dm = json.loads(dm_path.read_text(encoding="utf-8"))
    dm_sha = hashlib.sha256(dm_path.read_bytes()).hexdigest()
    nm = feature_dir / "number_manifest.json"
    nm_sha = hashlib.sha256(nm.read_bytes()).hexdigest() if nm.exists() else None
    version = (BASE / "VERSION").read_text(encoding="utf-8").strip()
    certs = []
    for i, n in enumerate(dm.get("numbers") or []):
        fact_key = _fact_for(n.get("header"))
        certs.append({
            "id": f"{feature}-{i + 1:06d}",
            "feature": feature,
            "version": version,
            "value": _value_of(n.get("raw")),
            "raw": n.get("raw"),
            "unit": n.get("unit"),
            "context": {
                "table": n.get("table"), "row": n.get("row"), "col": n.get("col"),
                "row_label": n.get("row_label"), "header": n.get("header"),
                "kind": n.get("kind"),
            },
            "fact": fact_key,
            "formula": (facts.FACTS[fact_key].formula if fact_key in facts.FACTS
                        else "context-only（仅有列头/单位/来源清单，未匹配事实层公式）"),
            "source_manifests": {"display_sha256": dm_sha, "number_sha256": nm_sha},
        })
    return {
        "feature": feature,
        "version": version,
        "display_sha256": dm_sha,
        "number_sha256": nm_sha,
        "count": len(certs),
        "certs": certs,
    }


def write(feature_dir: pathlib.Path, feature: str) -> pathlib.Path:
    obj = build(feature_dir, feature)
    out = feature_dir / "birth_certificates.json"
    out.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    return out
