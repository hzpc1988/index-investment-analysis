# -*- coding: utf-8 -*-
"""hygiene.py 只读检查测试。"""
from __future__ import annotations

import pathlib
import shutil
import uuid

import pytest

import hygiene

BASE = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture()
def tmp():
    root = BASE / ".test_tmp"
    root.mkdir(exist_ok=True)
    d = root / uuid.uuid4().hex
    d.mkdir()
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _put(root: pathlib.Path, rel: str, size: int = 500) -> pathlib.Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x" * size, encoding="utf-8")
    return p


def test_hygiene_check_only_and_grouping(tmp):
    root = tmp / "repo"
    for day in ("20261202", "20261203"):
        _put(root, f"reports_screen/{day}/选指报告_{day[:4]}-{day[4:6]}-{day[6:]}.html")
        _put(root, f"reports_distribution/{day}/估值分布_{day[:4]}-{day[4:6]}-{day[6:]}.html")
        _put(root, f"reports_atlas/{day}/估值分布与选指报告_{day[:4]}-{day[4:6]}-{day[6:]}.html")
    before = sorted((str(p), p.stat().st_size) for p in root.rglob("*") if p.is_file())
    r = hygiene.check(root, quiet=True)
    after = sorted((str(p), p.stat().st_size) for p in root.rglob("*") if p.is_file())
    assert before == after
    # v461：legacy 三 HTML 只读保留，不进入 complete/old 清理候选。
    assert r.latest_group == ""
    assert r.old_groups == []
    assert r.legacy_groups == ["20261202", "20261203"]
    assert r.exit_code == 0


def test_hygiene_incomplete_group_is_warning(tmp):
    root = tmp / "repo"
    _put(root, "reports_screen/20261203/选指报告_2026-12-03.html")
    r = hygiene.check(root, quiet=True)
    assert not r.complete_groups
    assert any("不完整" in w for w in r.warnings)
    assert r.exit_code == 0


def test_hygiene_sensitive_is_not_removed(tmp):
    root = tmp / "repo"
    _put(root, "holdings.json", 20)
    _put(root, "reports_screen/20261203/选指报告_2026-12-03.html")
    r = hygiene.check(root, quiet=True)
    assert (root / "holdings.json").is_file()
    assert "holdings.json" in r.sensitive
