# -*- coding: utf-8 -*-
"""功能一逐指数数据集缓存：签名、往返、损坏回退。"""
from __future__ import annotations

import datetime as dt

from stats import distribution_cache


def test_roundtrip_and_signature(tmp_path, monkeypatch):
    monkeypatch.setattr(distribution_cache, "CACHE_DIR", tmp_path)
    value = ([dt.date(2026, 12, 4)], {"PE": [0.2]}, {"PE": [True]}, {"PE": [10.0]})
    sig = distribution_cache.signature("cn", "000001", "2000-01-01", ["PE"], "2026-12-04")
    assert distribution_cache.load("cn", "000001", sig) is None
    distribution_cache.save("cn", "000001", sig, value)
    assert distribution_cache.load("cn", "000001", sig) == value
    assert distribution_cache.load("cn", "000001", "wrong") is None


def test_corrupt_cache_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(distribution_cache, "CACHE_DIR", tmp_path)
    p = tmp_path / "cn_000001.pkl.gz"
    p.write_bytes(b"not gzip")
    assert distribution_cache.load("cn", "000001", "sig") is None
