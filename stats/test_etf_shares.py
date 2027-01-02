# -*- coding: utf-8 -*-
"""etf_shares 离线单测：只解析官方 SSE/SZSE 响应，不联网。"""
import datetime as dt
import json
import pathlib
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import force_rmtree

import etf_shares

TARGET = "2026-12-16"
#: 避免 autouse 的离线断网补丁影响重试逻辑单测。
_ORIGINAL_HTTP_GET_JSON = etf_shares._http_get_json


@pytest.fixture(autouse=True)
def _offline_and_isolated(monkeypatch):
    # ci_check 用 `-p no:tmpdir` 跑全量，不能依赖 pytest 的 tmp_path/tmpdir 插件。
    td = pathlib.Path(tempfile.mkdtemp(prefix="iia-etf-shares-"))
    monkeypatch.setattr(etf_shares, "CACHE_DIR", td / "etf_shares")
    etf_shares.clear_memory_cache()

    def no_network(*args, **kwargs):  # noqa: ARG001
        raise AssertionError("离线单测意外触发真实网络请求")

    monkeypatch.setattr(etf_shares, "_http_get_json", no_network)
    try:
        yield
    finally:
        etf_shares.clear_memory_cache()
        force_rmtree(td)


# ---------------------------------------------------------------------------
# 样例（形状按官方接口实测响应缩写）
# ---------------------------------------------------------------------------
def _sse_row(code="510010", date=TARGET, vol="12652.44", name="治理ETF"):
    return {"SEC_CODE": code, "STAT_DATE": date, "TOT_VOL": vol,
            "SEC_NAME": name, "ETF_TYPE": "单市"}


def _szse_row(code="159001", dqgm="<a href='javascript:void(0);'>2,192.58</a>",
              name="<a href='http://fund.szse.cn/x?code=159001'><u>货币ETF</u></a>",
              jjlb="ETF"):
    return {
        "sys_key": f"<a href='http://fund.szse.cn/x?code={code}'><u>{code}</u></a>",
        "jjjcurl": name,
        "jjlb": jjlb,
        "tzlb": "货币市场基金",
        "ssrq": "2015-01-01",
        "dqgm": dqgm,
        "glrmc": "某基金管理有限公司",
        "zxjjjz": "查看",
    }


SZSE_COLS_DQGM = ("当前规模<br>（万份）<span class='tip'><span class='tipTxt'>"
                  "该字段T日晚间更新的T日规模仅供参考</span></span><br>（2026-12-16）")


def _szse_block(rows, page=1, pagecount=2, dqgm=("2026-12-16",),
                subname="2026-12-17"):
    dqgm_col = (SZSE_COLS_DQGM if dqgm == ("2026-12-16",)
                else "当前规模<br>（万份）<br>（" + dqgm[0] + "）")
    return [{
        "metadata": {
            "catalogid": "1000_lf", "name": "基金列表", "subname": subname,
            "pagesize": 20, "pageno": page, "pagecount": pagecount,
            "recordcount": pagecount * 20,
            "cols": {"sys_key": "基金代码", "jjjcurl": "基金简称", "dqgm": dqgm_col},
        },
        "data": rows,
        "error": None,
    }]


def _sse_mapping():
    return etf_shares._parse_sse_rows([_sse_row()], TARGET)


def _szse_mapping():
    return etf_shares._parse_szse_list_rows([_szse_row()], TARGET)


# ---------------------------------------------------------------------------
# 上交所：STAT_DATE 过滤与万份换算
# ---------------------------------------------------------------------------
def test_parse_sse_filters_stat_date_and_converts_wan():
    rows = [
        _sse_row(),                                        # 目标日、普通数字
        _sse_row(code="510500", vol="1,234.56"),           # 千分位逗号
        _sse_row(code="510800", vol="123.5"),              # 数值型
        _sse_row(code="510300", date="2026-12-15", vol="999.00"),  # 旧日必须丢
        _sse_row(code="588000", date="2026-12-17", vol="999.00"),  # 未来日必须丢
        _sse_row(code="510600", date="", vol="1.0"),       # 缺日期
        _sse_row(code="510700", vol="--"),                 # 占位符
        _sse_row(code="510900", vol="-1"),                 # 负数不可信
        _sse_row(code="159915", vol="5.0"),                # 非沪市代码
        _sse_row(code="bad", vol="5.0"),
    ]
    out = etf_shares._parse_sse_rows(rows, TARGET)

    assert set(out) == {"510010", "510500", "510800"}
    r = out["510010"]
    assert r["code"] == "510010"
    assert r["shares"] == 126524400.0              # 12652.44 万份 = 126,524,400 份
    assert r["raw_value"] == 12652.44
    assert r["raw_tot_vol_wan"] == "12652.44"
    assert r["shares_date"] == TARGET
    assert r["shares_source"] == "SSE"
    assert r["raw_unit"] == "万份"
    assert r["name"] == "治理ETF"

    assert out["510500"]["shares"] == 12345600.0
    assert out["510500"]["raw_value"] == 1234.56
    assert out["510500"]["raw_tot_vol_wan"] == "1,234.56"
    assert out["510800"]["shares"] == 1235000.0
    assert out["510800"]["raw_value"] == 123.5


def test_fetch_sse_uses_official_endpoint_and_pagehelp_rows(monkeypatch):
    calls = {}

    def fake_get_json(url, *, headers=None, source=""):  # noqa: ARG001
        calls["url"] = url
        calls["headers"] = headers
        # result 为空时允许走 pageHelp.data 备用行数组。
        return {"result": [], "pageHelp": {"data": [_sse_row(date="2026-12-15")]}}

    monkeypatch.setattr(etf_shares, "_http_get_json", fake_get_json)
    # 备用数组里也只有旧日：必须返回空，不能冒充目标日。
    assert etf_shares.fetch_sse_shares(TARGET) == {}
    params = urllib.parse.parse_qs(urllib.parse.urlsplit(calls["url"]).query)
    assert urllib.parse.urlsplit(calls["url"]).netloc == "query.sse.com.cn"
    assert params["sqlId"] == ["COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L"]
    assert params["STAT_DATE"] == [TARGET]
    assert params["isPagination"] == ["true"]
    assert params["pageHelp.pageSize"] == ["10000"]
    assert calls["headers"]["Referer"] == "https://www.sse.com.cn/"
    assert calls["headers"]["User-Agent"] == "Mozilla/5.0"

    def fake_pagehelp(url, *, headers=None, source=""):  # noqa: ARG001
        return {"pageHelp": {"data": [_sse_row(vol="1,000.00")]}}

    monkeypatch.setattr(etf_shares, "_http_get_json", fake_pagehelp)
    out = etf_shares.fetch_sse_shares(dt.date(2026, 12, 16))
    assert set(out) == {"510010"}
    assert out["510010"]["shares"] == 10000000.0


def test_sse_target_day_empty_not_replaced_by_other_day(monkeypatch):
    monkeypatch.setattr(etf_shares, "_http_get_json", lambda *a, **k: {
        "result": [_sse_row(code="510300", date="2026-12-15")],
        "pageHelp": {"data": []},
    })
    assert etf_shares.fetch_sse_shares(TARGET) == {}


def test_sse_malformed_payload_raises_diagnostic(monkeypatch):
    monkeypatch.setattr(etf_shares, "_http_get_json", lambda *a, **k: {"oops": 1})
    with pytest.raises(etf_shares.SharesFetchError):
        etf_shares.fetch_sse_shares(TARGET)


# ---------------------------------------------------------------------------
# 深交所：真实份额日取 cols.dqgm，不取 subname；分页、HTML 与单位
# ---------------------------------------------------------------------------
def test_szse_list_date_comes_from_cols_dqgm_not_subname():
    md = {"subname": "2026-12-17", "cols": {"dqgm": SZSE_COLS_DQGM}}
    assert etf_shares._szse_list_date(md) == "2026-12-16"
    assert etf_shares._szse_list_date(md) != md["subname"]
    # 只有抓取日、没有份额日期 -> 无法确认，不得回退用 subname。
    assert etf_shares._szse_list_date(
        {"subname": "2026-12-16", "cols": {"dqgm": "当前规模（万份）"}}) is None
    # 多个不同日期不明确 -> 拒绝。
    assert etf_shares._szse_list_date(
        {"cols": {"dqgm": "当前规模（万份，2026-12-15 / 2026-12-16）"}}) is None
    assert etf_shares._szse_list_date({"cols": {"dqgm": "当前规模（万份，2026-12-16）"}}) == TARGET


def test_szse_list_pages_html_cleanup_and_unit(monkeypatch):
    pages = {
        1: _szse_block([_szse_row()], page=1, pagecount=2),
        2: _szse_block([
            _szse_row(code="159915", dqgm="<a href='javascript:void(0);'>6,265,445.49</a>",
                      name="<a href='x'><u>创业板ETF易方达</u></a>"),
            _szse_row(code="510300", dqgm="9,999.00"),       # 非深市代码，丢弃
            _szse_row(code="159999", dqgm="--"),             # 无有效规模，丢弃
        ], page=2, pagecount=2),
    }
    calls = []

    def fake_get_json(url, *, headers=None, source=""):  # noqa: ARG001
        parts = urllib.parse.urlsplit(url)
        q = urllib.parse.parse_qs(parts.query)
        calls.append((parts.netloc, q, headers))
        return pages[int(q["PAGENO"][0])]

    monkeypatch.setattr(etf_shares, "_http_get_json", fake_get_json)
    out = etf_shares.fetch_szse_list_shares(TARGET)

    assert len(calls) == 2
    assert [c[1]["PAGENO"][0] for c in calls] == ["1", "2"]
    for netloc, q, headers in calls:
        assert netloc == "fund.szse.cn"
        assert q["SHOWTYPE"] == ["JSON"]
        assert q["CATALOGID"] == ["1000_lf"]
        assert q["TABKEY"] == ["tab1"]
        assert q["selectJjlb"] == ["ETF"]
        assert headers["Referer"] == "https://fund.szse.cn/"
        assert headers["User-Agent"] == "Mozilla/5.0"

    assert set(out) == {"159001", "159915"}
    first = out["159001"]
    assert first["code"] == "159001"
    assert first["shares"] == 21925800.0              # 2,192.58 万份 -> 份
    assert first["raw_value"] == 2192.58
    assert first["raw_unit"] == "万份"
    assert first["shares_date"] == TARGET              # dqgm 日，不是 subname 12-17
    assert first["shares_source"] == "SZSE"
    assert first["name"] == "货币ETF"
    assert "2,192.58" in first["raw_dqgm"] and "<a" in first["raw_dqgm"]

    second = out["159915"]
    assert second["shares"] == 62654454900.0
    assert second["raw_value"] == 6265445.49
    assert second["name"] == "创业板ETF易方达"
    assert second["shares_date"] == TARGET


def test_szse_list_date_mismatch_returns_empty_without_reading_more_pages(monkeypatch):
    calls = []

    def fake_get_json(url, *, headers=None, source=""):  # noqa: ARG001
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        calls.append(q)
        # subname 恰好等于目标日也不能用；dqgm 的份额实际日是 12-17。
        return _szse_block([_szse_row(dqgm="1,000.00")], page=1, pagecount=40,
                           dqgm=("2026-12-17",), subname=TARGET)

    monkeypatch.setattr(etf_shares, "_http_get_json", fake_get_json)
    assert etf_shares.fetch_szse_list_shares(TARGET) == {}
    assert len(calls) == 1

    # dqgm 没有日期（只有 subname）是结构异常，必须可诊断而不是拿旧行。
    monkeypatch.setattr(etf_shares, "_http_get_json", lambda *a, **k: [{
        "metadata": {"subname": "2026-12-16", "pagecount": 1, "cols": {"dqgm": "当前规模（万份）"}},
        "data": [_szse_row()],
    }])
    with pytest.raises(etf_shares.SharesFetchError):
        etf_shares.fetch_szse_list_shares(TARGET)


# ---------------------------------------------------------------------------
# 深交所逐基金历史：<= target 的最大日期，且必须等于 target
# ---------------------------------------------------------------------------
def _history_row(date, size="5,027.35", code="159001", name="货币ETF易方达"):
    return {"size_date": date, "fund_code": code,
            "security_short_name": name, "current_size": size}


def test_szse_history_picks_latest_not_after_target_and_requires_target_day():
    rows = [
        _history_row("2026-12-17", "9,999.00"),   # 未来日
        _history_row("2026-12-15", "5,027.35"),   # <= target 的次新日
        _history_row("2026-12-16", "4,626.86"),   # <= target 的最大日
        _history_row("2026-12-14", "4,999.99"),
    ]
    rec = etf_shares._parse_szse_history_rows(rows, "159001", TARGET)
    assert rec is not None
    assert rec["shares_date"] == TARGET
    assert rec["shares"] == 46268600.0
    assert rec["raw_value"] == 4626.86
    assert rec["raw_unit"] == "万份"
    assert rec["shares_source"] == "SZSE"
    assert rec["code"] == "159001"
    assert rec["name"] == "货币ETF易方达"

    # 目标日没有披露：即使有旧日也不能冒充。
    no_target = [_history_row("2026-12-15", "5,027.35"), _history_row("2026-12-16")]
    assert etf_shares._parse_szse_history_rows(no_target, "159001", "2026-12-17") is None
    # 目标日那行数值无效 -> 跳过，选到旧日，仍不得返回旧日。
    invalid_target = [_history_row("2026-12-16", "--"), _history_row("2026-12-15")]
    assert etf_shares._parse_szse_history_rows(invalid_target, "159001", TARGET) is None
    # 行内基金代码不符 -> 不接受。
    assert etf_shares._parse_szse_history_rows(
        [_history_row(TARGET, code="159915")], "159001", TARGET) is None
    assert etf_shares._parse_szse_history_rows([], "159001", TARGET) is None


def test_fetch_szse_history_official_query_and_returns_none_for_old_day(monkeypatch):
    calls = {}

    def fake_get_json(url, *, headers=None, source=""):  # noqa: ARG001
        calls["url"] = url
        calls["headers"] = headers
        return [{"metadata": {"pagecount": 1}, "data": [
            _history_row("2026-12-16", "4,626.86"),
            _history_row("2026-12-15", "5,027.35"),
        ]}]

    monkeypatch.setattr(etf_shares, "_http_get_json", fake_get_json)
    rec = etf_shares.fetch_szse_history_shares("159001", TARGET)
    assert rec is not None and rec["shares"] == 46268600.0
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls["url"]).query)
    assert urllib.parse.urlsplit(calls["url"]).netloc == "fund.szse.cn"
    assert query["SHOWTYPE"] == ["JSON"]
    assert query["CATALOGID"] == ["fund_jjgm"]
    assert query["TABKEY"] == ["tab1"]
    assert query["loading"] == ["first"]
    assert query["txtDm"] == ["159001"]        # 仅请求当前 code
    assert calls["headers"]["Referer"] == "https://fund.szse.cn/"
    assert calls["headers"]["User-Agent"] == "Mozilla/5.0"

    # 次日尚未披露：接口只到 12-16，目标 12-17 必须 None。
    monkeypatch.setattr(etf_shares, "_http_get_json", lambda *a, **k: [{"data": [
        _history_row("2026-12-16", "4,626.86"), _history_row("2026-12-15")]}])
    assert etf_shares.fetch_szse_history_shares("159001", "2026-12-17") is None


# ---------------------------------------------------------------------------
# 缓存完整性、原子写入与失败不缓存
# ---------------------------------------------------------------------------
def test_complete_load_writes_cache_and_reuses_memory_and_disk(monkeypatch):
    calls = {"sse": 0, "szse": 0, "targets": []}

    def sse_fetcher(target):
        calls["sse"] += 1
        calls["targets"].append(target)
        return _sse_mapping()

    def szse_fetcher(target):
        calls["szse"] += 1
        calls["targets"].append(target)
        return _szse_mapping()

    first = etf_shares.load_official_shares(TARGET, sse_fetcher=sse_fetcher, szse_fetcher=szse_fetcher)
    assert set(first) == {"510010", "159001"}
    assert first["510010"]["shares_source"] == "SSE"
    assert first["159001"]["shares_source"] == "SZSE"
    assert calls == {"sse": 1, "szse": 1, "targets": [TARGET, TARGET]}

    path = etf_shares.CACHE_DIR / f"{TARGET}.json"
    assert path.is_file()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["schema_version"] == etf_shares.CACHE_SCHEMA
    assert saved["target"] == TARGET
    assert isinstance(saved["saved_at"], str) and saved["saved_at"]
    assert saved["sources"]["SSE"]["ok"] is True
    assert saved["sources"]["SSE"]["rows"] == 1
    assert saved["sources"]["SZSE"]["ok"] is True
    assert saved["sources"]["SZSE"]["rows"] == 1
    assert saved["rows"]["510010"]["shares"] == 126524400.0
    assert saved["rows"]["159001"]["shares_date"] == TARGET
    assert not list(path.parent.glob("*.tmp"))

    # 进程内完整缓存命中：不再取数。
    second = etf_shares.load_official_shares(TARGET, sse_fetcher=sse_fetcher, szse_fetcher=szse_fetcher)
    assert second == first
    assert calls["sse"] == 1 and calls["szse"] == 1

    # 返回副本：调用方修改不得污染内存缓存。
    first["510010"]["shares"] = -1.0
    third = etf_shares.load_official_shares(TARGET, sse_fetcher=sse_fetcher, szse_fetcher=szse_fetcher)
    assert third["510010"]["shares"] == 126524400.0
    assert calls["sse"] == 1 and calls["szse"] == 1

    # 清掉内存后应复用磁盘完整缓存（仍不调用 fetcher）。
    etf_shares.clear_memory_cache()
    fourth = etf_shares.load_official_shares(TARGET, sse_fetcher=sse_fetcher, szse_fetcher=szse_fetcher)
    assert fourth == second
    assert calls["sse"] == 1 and calls["szse"] == 1


def test_source_failure_raises_and_does_not_write_cache_or_memory():
    def good_sse(target):  # noqa: ARG001
        return _sse_mapping()

    def bad_szse(target):  # noqa: ARG001
        raise RuntimeError("模拟网络失败")

    with pytest.raises(etf_shares.SharesFetchError) as excinfo:
        etf_shares.load_official_shares(TARGET, sse_fetcher=good_sse, szse_fetcher=bad_szse)
    message = str(excinfo.value)
    assert "SZSE" in message and "模拟网络失败" in message and TARGET in message
    assert not (etf_shares.CACHE_DIR / f"{TARGET}.json").exists()
    if etf_shares.CACHE_DIR.exists():
        assert not list(etf_shares.CACHE_DIR.glob("*.tmp"))

    # 失败没有留下内存/磁盘“缓存”，下一次同参应重新取数并成功落完整缓存。
    calls = {"sse": 0}

    def counting_sse(target):  # noqa: ARG001
        calls["sse"] += 1
        return _sse_mapping()

    result = etf_shares.load_official_shares(
        TARGET, sse_fetcher=counting_sse, szse_fetcher=lambda t: _szse_mapping())
    assert set(result) == {"510010", "159001"}
    assert calls["sse"] == 1
    assert (etf_shares.CACHE_DIR / f"{TARGET}.json").is_file()


def test_incomplete_source_is_returned_but_never_cached(monkeypatch):
    calls = {"sse": 0, "szse": 0}

    def sse_only(target):  # noqa: ARG001
        calls["sse"] += 1
        return _sse_mapping()

    def empty_szse(target):  # noqa: ARG001
        calls["szse"] += 1
        return {}

    path = etf_shares.CACHE_DIR / f"{TARGET}.json"
    result = etf_shares.load_official_shares(TARGET, sse_fetcher=sse_only, szse_fetcher=empty_szse)
    assert set(result) == {"510010"}
    assert not path.exists()
    assert calls == {"sse": 1, "szse": 1}
    # 不完整结果不进内存：再次调用必须重新取数，而不是把残缺映射当完整缓存。
    again = etf_shares.load_official_shares(TARGET, sse_fetcher=sse_only, szse_fetcher=empty_szse)
    assert again == result
    assert calls == {"sse": 2, "szse": 2}

    # 两所都成功但都为空：合法返回空，同样不落盘。
    empty = etf_shares.load_official_shares(
        TARGET, sse_fetcher=lambda t: {}, szse_fetcher=lambda t: {})
    assert empty == {}
    assert not path.exists()


def test_wrong_date_or_source_record_is_rejected_not_cached():
    bad = _sse_mapping()
    bad["510010"]["shares_date"] = "2026-12-15"
    path = etf_shares.CACHE_DIR / f"{TARGET}.json"
    with pytest.raises(etf_shares.SharesFetchError):
        etf_shares.load_official_shares(
            TARGET, sse_fetcher=lambda t: bad, szse_fetcher=lambda t: _szse_mapping())
    assert not path.exists()

    bad_source = _sse_mapping()
    bad_source["510010"]["shares_source"] = "SZSE"
    with pytest.raises(etf_shares.SharesFetchError):
        etf_shares.load_official_shares(
            TARGET, sse_fetcher=lambda t: bad_source, szse_fetcher=lambda t: _szse_mapping())
    assert not path.exists()

    # 注入结果不是映射也应是可诊断的 SharesFetchError。
    with pytest.raises(etf_shares.SharesFetchError):
        etf_shares.load_official_shares(
            TARGET, sse_fetcher=lambda t: [1, 2], szse_fetcher=lambda t: _szse_mapping())
    assert not path.exists()


@pytest.mark.parametrize("kind", ["one_source", "corrupt_json", "wrong_target", "rows_date"])
def test_incomplete_or_corrupt_disk_cache_is_ignored_and_refetched(kind):
    path = etf_shares.CACHE_DIR / f"{TARGET}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "corrupt_json":
        path.write_text("{not json", encoding="utf-8")
    else:
        payload = {
            "schema_version": etf_shares.CACHE_SCHEMA, "target": TARGET,
            "saved_at": "2026-12-17T09:00:00+08:00",
            "sources": {
                "SSE": {"ok": True, "rows": 1, "shares_date": TARGET},
                "SZSE": {"ok": True, "rows": 1, "shares_date": TARGET},
            },
            "rows": {**_sse_mapping(), **_szse_mapping()},
        }
        if kind == "one_source":
            payload["sources"].pop("SZSE")
            payload["rows"] = _sse_mapping()
        elif kind == "wrong_target":
            payload["target"] = "2026-12-15"
        elif kind == "rows_date":
            payload["rows"]["510010"]["shares_date"] = "2026-12-15"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    calls = {"n": 0}

    def sse(target):  # noqa: ARG001
        calls["n"] += 1
        return _sse_mapping()

    out = etf_shares.load_official_shares(TARGET, sse_fetcher=sse, szse_fetcher=lambda t: _szse_mapping())
    assert calls["n"] == 1                         # 坏缓存未被复用，确实重新取数
    assert set(out) == {"510010", "159001"}
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["target"] == TARGET and saved["sources"]["SZSE"]["ok"] is True
    assert saved["rows"]["510010"]["shares_date"] == TARGET
    assert not list(path.parent.glob("*.tmp"))


# ---------------------------------------------------------------------------
# get_shares：公开 API、来源/代码限制、历史回退与副本隔离
# ---------------------------------------------------------------------------
def test_get_shares_public_api_and_invalid_codes(monkeypatch):
    fetches = {"sse": 0, "szse": 0}

    def sse(target):  # noqa: ARG001
        fetches["sse"] += 1
        return _sse_mapping()

    def szse(target):  # noqa: ARG001
        fetches["szse"] += 1
        return _szse_mapping()

    etf_shares.load_official_shares(TARGET, sse_fetcher=sse, szse_fetcher=szse)
    # 让历史回退在缺失代码时也不联网；无效代码不应触达它。
    history_calls = []

    def history(code, target):  # noqa: ARG001
        history_calls.append(code)
        return None

    monkeypatch.setattr(etf_shares, "fetch_szse_history_shares", history)
    sse_rec = etf_shares.get_shares("510010", dt.date(2026, 12, 16))
    assert sse_rec == _sse_mapping()["510010"]
    szse_rec = etf_shares.get_shares("159001", TARGET)
    assert szse_rec == _szse_mapping()["159001"]
    assert fetches == {"sse": 1, "szse": 1}

    # 返回值是副本。
    sse_rec["shares"] = -1.0
    assert etf_shares.get_shares("510010", TARGET)["shares"] == 126524400.0

    for bad in ("510010.SH", "900001", "abc", "", None, "51001", "5100100"):
        assert etf_shares.get_shares(bad, TARGET) is None
    assert fetches == {"sse": 1, "szse": 1}
    assert history_calls == []

    # 432/789 等非沪深官方代码直接 None，不触达历史接口。
    for non_official in ("900001", "200001", "430001", "789001"):
        assert etf_shares.get_shares(non_official, TARGET) is None
    assert history_calls == []

    with pytest.raises(ValueError):
        etf_shares.get_shares("510010", "2026/12/16")


def test_get_shares_szse_falls_back_to_history_only_for_szse(monkeypatch):
    # 模拟历史目标日：最新列表日期不符，load 只返回 SSE 的当日归档行。
    monkeypatch.setattr(etf_shares, "load_official_shares", lambda target: _sse_mapping())
    hist_calls = []

    def history(code, target):
        hist_calls.append((code, target))
        if code == "159001":
            return _szse_mapping()["159001"]
        return None

    monkeypatch.setattr(etf_shares, "fetch_szse_history_shares", history)
    rec = etf_shares.get_shares("159001", TARGET)
    assert rec is not None and rec["shares_source"] == "SZSE"
    assert rec["shares_date"] == TARGET
    assert hist_calls == [("159001", TARGET)]

    # 历史接口没有目标日（回退函数返回 None）时，不得用旧日冒充。
    assert etf_shares.get_shares("159915", TARGET) is None
    assert hist_calls[-1] == ("159915", TARGET)

    # 上交所代码缺失时不调用深交所历史接口。
    hist_calls.clear()
    assert etf_shares.get_shares("510300", TARGET) is None
    assert hist_calls == []

    # 显式关闭回退时也不调用历史接口。
    hist_calls.clear()
    assert etf_shares.get_shares("159001", TARGET, allow_history=False) is None
    assert hist_calls == []


def test_get_shares_rejects_wrong_source_mapping(monkeypatch):
    bad = _sse_mapping()
    bad["510010"] = dict(bad["510010"], shares_source="SZSE")
    monkeypatch.setattr(etf_shares, "load_official_shares", lambda target: bad)
    hist_calls = []
    monkeypatch.setattr(etf_shares, "fetch_szse_history_shares",
                        lambda code, target: hist_calls.append(code))
    assert etf_shares.get_shares("510010", TARGET) is None
    assert hist_calls == []


# ---------------------------------------------------------------------------
# 线程安全：并发 load 只触发一次完整取数
# ---------------------------------------------------------------------------
def test_load_is_thread_safe_and_fetches_once():
    count_lock = threading.Lock()
    calls = {"sse": 0, "szse": 0}

    def slow_sse(target):  # noqa: ARG001
        with count_lock:
            calls["sse"] += 1
        time.sleep(0.05)
        return _sse_mapping()

    def slow_szse(target):  # noqa: ARG001
        with count_lock:
            calls["szse"] += 1
        time.sleep(0.05)
        return _szse_mapping()

    def worker(_):
        return etf_shares.load_official_shares(
            TARGET, sse_fetcher=slow_sse, szse_fetcher=slow_szse)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(worker, range(6)))
    assert calls == {"sse": 1, "szse": 1}
    assert all(r == results[0] for r in results)
    assert set(results[0]) == {"510010", "159001"}
    assert (etf_shares.CACHE_DIR / f"{TARGET}.json").is_file()


# ---------------------------------------------------------------------------
# 网络层：小重试、退避、可诊断；只允许官方域名
# ---------------------------------------------------------------------------
class _FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._body


def test_http_retries_twice_with_backoff_then_succeeds(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append((req, timeout))
        if len(calls) < 3:
            raise urllib.error.URLError("temporary network error")
        return _FakeResponse(json.dumps({"ok": True}).encode("utf-8"))

    sleeps = []
    monkeypatch.setattr(etf_shares.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(etf_shares.time, "sleep", sleeps.append)
    payload = _ORIGINAL_HTTP_GET_JSON(
        etf_shares.SSE_URL, headers={"Referer": etf_shares.SSE_REFERER}, source="重试测试")
    assert payload == {"ok": True}
    assert len(calls) == 3
    assert sleeps == [etf_shares.BACKOFF_SECONDS, etf_shares.BACKOFF_SECONDS * 2]
    req, timeout = calls[0]
    assert req.full_url == etf_shares.SSE_URL
    assert req.get_header("User-agent") == "Mozilla/5.0"
    assert req.get_header("Referer") == "https://www.sse.com.cn/"
    assert timeout == etf_shares.TIMEOUT_SECONDS


def test_http_failure_after_retries_is_diagnostic(monkeypatch):
    calls = []

    def always_fail(req, timeout=None):  # noqa: ARG001
        calls.append(1)
        raise urllib.error.URLError("still down")

    sleeps = []
    monkeypatch.setattr(etf_shares.urllib.request, "urlopen", always_fail)
    monkeypatch.setattr(etf_shares.time, "sleep", sleeps.append)
    with pytest.raises(etf_shares.SharesFetchError) as excinfo:
        _ORIGINAL_HTTP_GET_JSON(etf_shares.SSE_URL, source="诊断测试")
    message = str(excinfo.value)
    assert len(calls) == 3
    assert len(sleeps) == 2                              # 最多 3 次尝试、2 次退避
    assert "诊断测试" in message and "URLError" in message and "still down" in message
    assert "3/3" in message


def test_module_uses_only_official_sse_szse_sources_and_stdlib():
    source = pathlib.Path(etf_shares.__file__).read_text(encoding="utf-8")
    lowered = source.lower()
    # 禁止任何非官方行情/规模来源；仅允许两个交易所官方接口（含上交所 Referer）。
    for banned in ("tencent", "eastmoney", "qq.com", "gtimg", "push2", "东财", "腾讯"):
        assert banned not in lowered
    hosts = set(re.findall(r"https://([^/\s\"']+)", source))
    assert hosts <= {"query.sse.com.cn", "www.sse.com.cn", "fund.szse.cn"}
    assert urllib.parse.urlsplit(etf_shares.SSE_URL).netloc == "query.sse.com.cn"
    assert urllib.parse.urlsplit(etf_shares.SZSE_URL).netloc == "fund.szse.cn"
    # 标准库 urllib；不引入第三方 HTTP/HTML 依赖。
    assert not re.search(r"(?m)^\s*(?:import|from)\s+(?:requests|httpx|bs4|lxml|pandas)\b", source)
    assert "token" not in lowered
