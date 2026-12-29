# -*- coding: utf-8 -*-
"""v465：P1a raw 归档清单（p1a_raw_archive_manifest.json）与 seal 绑定回归。

覆盖：
* build 同目录写出 manifest（逐 raw 路径 sha256/bytes、Merkle root、canonical hash、
  ledger/trace 绑定、事务/回执计数、不含 raw body）；
* Merkle root 独立按文档算法重算（含奇数末叶晋级、空树、顺序无关）；
* 篡改 manifest / ledger / raw、缺失 raw（含失败尝试的 raw）均被
  ``verify_archive_manifest`` 检出，且不依赖 verify_ledger 的 success-only raw 检查；
* report_audit：VERSION>=465 强制 ``p1a.raw_archive_manifest`` 且要求其进入
  generation manifest/seal；VERSION=464/446 旧夹具兼容跳过；
* report_delivery.finalize_generation_snapshot 在只读 generation 快照中冻结并签发该工件。

测试全部使用临时目录/合成数据，不读写真实 reports_* 产物。
"""
from __future__ import annotations

import copy
import datetime as dt
import gzip
import hashlib
import json
import pathlib
from types import SimpleNamespace

import pytest

import atlas
import audit_oracle_returns as AOR
import calendar_provenance as cp
import claims as claims_mod
import distribution_oracle as DO
import p1a_raw_receipts as PR
import p1a_trace
import report_audit
import report_contract as C
import report_delivery
import report_seal
import report_verify
from stats import delivery_fixture as fx
from stats import test_v465_calendar_provenance as CAL

DAY = fx.DAY


# ---------------------------------------------------------------------------
# 小工具 + 文档算法的独立参考实现（故意不调用 PR.archive_merkle_root）
# ---------------------------------------------------------------------------

def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canon(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _merkle_root_ref(entries: list[dict]) -> str:
    leaves = sorted((e["raw_response_path"], e["sha256"]) for e in entries)
    if not leaves:
        return _sha(b"")
    level = [_sha(_canon(["iia-p1a-raw-leaf/1", path, sha])) for path, sha in leaves]
    while len(level) > 1:
        nxt = [_sha(_canon(["iia-p1a-raw-node/1", level[i], level[i + 1]]))
               for i in range(0, len(level) - 1, 2)]
        if len(level) % 2:
            nxt.append(level[-1])
        level = nxt
    return level[0]


def _recanon_manifest(obj: dict) -> dict:
    obj = copy.deepcopy(obj)
    obj["canonical_payload_sha256"] = _sha(_canon(
        {k: v for k, v in obj.items() if k != "canonical_payload_sha256"}))
    return obj


def _recanon_ledger(obj: dict) -> dict:
    obj = copy.deepcopy(obj)
    obj["canonical_payload_sha256"] = _sha(_canon(
        {k: v for k, v in obj.items() if k != "canonical_payload_sha256"}))
    return obj


def _write_json(path: pathlib.Path, obj) -> None:
    C.set_readonly(path, False)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _number_manifest(inputs: dict, result: dict) -> dict:
    metrics = {}
    for metric in DO.METRICS:
        rows = result["history"][metric]
        if not rows:
            metrics[metric] = {"date": None, "counts": [], "denom": 0, "zones": [],
                               "median": None, "median_pct": None}
            continue
        last = rows[-1]
        denom = last["denom"]
        metrics[metric] = {
            "date": last["date"],
            "counts": list(last["zones"]),
            "denom": denom,
            "zones": [round(z / denom, 6) for z in last["zones"]],
            "median": last["median"], "median_pct": last["median_pct"],
        }
    latest = result.get("latest") or {}
    indices = []
    for ix in inputs["indices"]:
        key = f"{ix['area']}:{ix['code']}"
        recs = {}
        for m, rec in (latest.get(key) or {}).items():
            recs[m] = {"date": rec["date"], "pct": round(rec["pct"], 6), "zone": rec["zone"]}
        indices.append({"area": ix["area"], "code": ix["code"],
                        "name": ix.get("name", ""), "metrics": recs})
    return {"feature": "功能一", "date": result["date"],
            "end_by_metric": result["end_by_metric"], "metrics": metrics,
            "indices": indices}


def _write_v464_oracle_artifacts(root: pathlib.Path) -> dict:
    """为临时 465 夹具补齐 v464 已强制的分布/收益/财务 oracle 产物（合成，极小）。

    返回合成 c6 行（供 results 的第二个指数使用），让其它审计块也能在 VERSION=465
    的临时夹具上真实通过，而不是靠桩跳过。
    """
    # ---- 分布 oracle：单指数 260 个交易日原始 PE/PB/PS 序列 ----
    dates = [(dt.date(2024, 1, 1) + dt.timedelta(days=i)).isoformat() for i in range(260)]
    vals = {
        "PE": [5.0 + ((i * 7) % 31) * 0.4 for i in range(len(dates))],
        "PB": [1.0 + ((i * 5) % 19) * 0.15 for i in range(len(dates))],
        "PS": [0.5 + ((i * 3) % 23) * 0.08 for i in range(len(dates))],
    }
    info = SimpleNamespace(area="cn", code="000300", name="合成分布指数")
    inputs = DO.build_inputs([(info, dates, None, None, vals)], axis_source="cn_union",
                             universe=[info], failures=[])
    result = DO.recompute(inputs, include_latest=True)
    dist = root / "reports_distribution" / DAY
    DO.write_inputs(dist / "distribution_oracle_inputs.json.gz", inputs)
    _write_json(dist / "history_manifest.json",
                {"feature": "功能一", "date": result["date"],
                 "end_by_metric": result["end_by_metric"], "history": result["history"]})
    _write_json(dist / "number_manifest.json", _number_manifest(inputs, result))
    # 真实格式工件：使独立审计能对 CSV/Markdown/HTML 的原始只数、配平与口径说明
    # 做同源对账（不是用一句话占位冒充完整分布报告）。
    import distribution as _dist

    def _prod_rows(oracle_rows):
        out_rows = []
        for rr in oracle_rows:
            den = rr["denom"]
            zz = rr["zones"]
            rec = {"日期": rr["date"], "计入指数数": den,
                   "中位数": rr["median"], "中位分位": rr["median_pct"]}
            for z, count, ratio in zip(_dist.ZONES, zz, [x / den for x in zz]):
                rec[z + "只数"] = count
                rec[z] = ratio
            out_rows.append(rec)
        return out_rows

    rows_by_metric = {m: _prod_rows(result["history"][m]) for m in DO.METRICS}
    all_rows = [r["日期"] for rows in rows_by_metric.values() for r in rows]
    report_meta = {
        "total": 1, "loaded": 1, "failures": [],
        "start": min(all_rows) if all_rows else "", "end": result["date"],
        "end_by_metric": result["end_by_metric"],
        "params": {"window": DO.WINDOW}, "conservative_data_end_by_area": {},
        "counts_by_area": {}, "window_by_area": {}, "fallback_indices": [],
        "metric_gaps": [], "target_unconfirmed": [],
    }
    for m in DO.METRICS:
        _dist.write_csv(dist / f"distribution_{m}.csv", rows_by_metric[m])
    _dist.write_report(dist, rows_by_metric, report_meta, "all")

    # ---- returns/c6 oracle：无 c4/c5 行；仅一个含 c6 的行 ----
    fin_points = [
        {"period": "2026-03-31", "reportDate": "2026-04-30", "visible_from": "2026-04-30",
         "reportType": "first_quarterly_report", "np_ttm": 100.0, "equity": 1000.0,
         "revenue_ttm": 200.0},
        {"period": "2026-06-30", "reportDate": "2026-08-25", "visible_from": "2026-08-25",
         "reportType": "interim_report", "np_ttm": 120.0, "equity": 1100.0,
         "revenue_ttm": 220.0},
    ]
    c6_entry = {"area": "cn", "code": "000905", "as_of": "2026-12-18",
                "low_metrics": ["PE", "PB", "PS"], "fin_points": fin_points}
    c6 = AOR.recompute_c6_index(c6_entry)
    ret_inputs = {
        "schema": AOR.RETURN_INPUT_SCHEMA,
        "params": {"low_zone": 0.20, "zone_gate_low": 0.20, "zone_gate_high": 0.80,
                   "warmup": 100, "current_window": 100.0, "max_quarters": 12,
                   "trade_cost": 0.001, "min_low_metrics": 2},
        "indices": {},
    }
    c6_inputs = {"schema": AOR.C6_INPUT_SCHEMA, "indices": {"cn:000905": c6_entry}}
    scr = root / "reports_screen" / DAY
    with gzip.open(scr / "return_oracle_inputs.json.gz", "wb") as fh:
        fh.write(json.dumps(ret_inputs, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    with gzip.open(scr / "c6_oracle_inputs.json.gz", "wb") as fh:
        fh.write(json.dumps(c6_inputs, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return c6


def _make_repo(tmp_path: pathlib.Path, monkeypatch, *, version: int = 465,
               with_archive_manifest: bool = True) -> dict:
    """构造可完整审计的最小临时仓库（VERSION 可调，raw 归档在 root/.iia_traces 下）。"""
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(tmp_path / f"anchor-ledger-{version}.jsonl"))
    fixture = fx.build_repo(tmp_path / "repo", issue=False, anchor=False)
    root, out, scr = fixture["root"], fixture["out"], fixture["scr"]
    (root / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    for name in ("build_info.json", ".atlas_meta.json"):
        p = out / name
        obj = json.loads(p.read_text(encoding="utf-8"))
        obj["version"] = str(version)
        p.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    # ---- 在 VERSION>=464 也成立的最小 results：无 selected / 无 c4-c5 / 一行带合成 c6 ----
    c6 = _write_v464_oracle_artifacts(root)
    rj = scr / "results.json"
    results = json.loads(rj.read_text(encoding="utf-8"))
    r1, r2 = results["rows"]
    r1.update({"status": "rejected", "fail_reason": "", "note": "",
               "c4": {}, "c5": {}, "c6": {}, "c4_metrics": [], "c5_metrics": [],
               "low_metrics": [], "a_speed": 0.0, "candidate_source_status": "A+B"})
    for k in ("etf", "etfs", "etf_decision", "size_max_proven", "size_max_label",
              "current_pcts", "current_values"):
        r2[k] = copy.deepcopy(r1[k])
    r2.update({"status": "rejected", "fail_reason": "", "note": "",
               "c4": {}, "c5": {}, "c6": c6, "low_metrics": list(c6.get("metrics") or []),
               "c4_metrics": [], "c5_metrics": [], "a_speed": 0.0,
               "candidate_source_status": "A+B"})
    results["counts"].update({"selected": 0, "rejected": 2, "unjudged": 0, "judged": 2})
    rj.write_text(json.dumps(results, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    # claims / CSV / Markdown / 合并 HTML 与新的 0 入选 2 否决计数同步
    (scr / "selected.csv").write_text("区域,指数/ETF/规模\n", encoding="utf-8-sig")
    (scr / "rejected.csv").write_text(
        "区域,代码,名称,否决原因,说明\ncn,000300,沪深300,,\ncn,000905,中证500,,\n",
        encoding="utf-8-sig")
    (scr / "report.md").write_text(
        "# 选指报告 2026-12-19\n\n- 本次 2 只：判定 2（入选 0 / 否决 2）、资料不全 0。\n",
        encoding="utf-8")
    screen_html = (
        "<html><body><div class='claim-summary'>"
        "<span data-claim='counts.total' data-claim-value='2'>2</span>"
        "<span data-claim='counts.selected' data-claim-value='0'>0</span>"
        "<span data-claim='counts.rejected' data-claim-value='2'>2</span>"
        "<span data-claim='counts.unjudged' data-claim-value='0'>0</span>"
        "</div></body></html>")
    # 使用上面按新口径实际生成并封入夹具的分布 HTML（内嵌 JSON 不改写、不夹带脚本）。
    _dist_report = next((root / "reports_distribution" / DAY).glob("估值分布_*.html"))
    dist_html = _dist_report.read_text(encoding="utf-8")
    dist_html = atlas._strip_embedded_date_line(dist_html, "dist")
    html = (
        "<!doctype html><html><head><meta charset='utf-8'></head><body>"
        "<script type='application/json' id='doc-scr'>" + json.dumps(screen_html).replace("</", "<\\/") + "</script>"
        "<script type='application/json' id='doc-dist'>" + json.dumps(dist_html).replace("</", "<\\/") + "</script>"
        "</body></html>")
    (out / "估值分布与选指报告_2026-12-19.html").write_text(html, encoding="utf-8")
    cl = claims_mod.claims_from_results(results, version=str(version),
                                         report_date=fx.ISO, build_id=fx.BID)
    (out / "claims.json").write_text(json.dumps(cl, ensure_ascii=False, indent=1) + "\n",
                                      encoding="utf-8")
    report_seal.build_key_values(root, out, day=DAY, scr_dir=scr)

    # ---- 官方日历（真实 730 天日历，source_urls 指向下面的离线官方页面形状来源）----
    calendar_urls = [
        "https://calendar-fixture.invalid/sse/closed/",
        "https://calendar-fixture.invalid/szse/notice.html",
        "https://calendar-fixture.invalid/gov/content.htm",
    ]
    _cal_src = pathlib.Path(__file__).resolve().parents[1] / "market_calendar.json"
    cal_obj = json.loads(_cal_src.read_text(encoding="utf-8"))
    cal_obj["markets"]["cn"]["source_urls"] = list(calendar_urls)
    cal_bytes = (json.dumps(cal_obj, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    (root / "market_calendar.json").write_bytes(cal_bytes)
    cal_sha = _sha(cal_bytes)
    sr_path = out / "source_receipts.json"
    sr = json.loads(sr_path.read_text(encoding="utf-8"))
    cal_hits = 0
    for r in sr["receipts"]:
        if r.get("domain") == "official_calendar":
            r["raw_response_sha256"] = cal_sha
            if isinstance(r.get("raw_response_hashes"), list):
                r["raw_response_hashes"] = [cal_sha]
            cal_hits += 1
    assert cal_hits == 1
    sr["canonical_payload_sha256"] = _sha(
        _canon({k: v for k, v in sr.items() if k != "canonical_payload_sha256"}))
    sr_path.write_text(json.dumps(sr, ensure_ascii=False) + "\n", encoding="utf-8")

    # ---- candidate B 缓存 raw hash（让 P1a 覆盖完整） ----
    b_body = b'{"code":1,"data":[{"marker":"CANDIDATE-B-RAW"}]}'
    cdir = root / "cache" / "candidate_b"
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "cn.json").write_text(
        json.dumps({"raw_sha256": {"sse_fund_list": _sha(b_body)}}, ensure_ascii=False),
        encoding="utf-8")

    # ---- 合成 trace/raw 归档 ----
    trace_dir = root / ".iia_traces" / "v465-live"
    (trace_dir / "raw").mkdir(parents=True, exist_ok=True)

    txns: list[dict] = []
    clock = {"i": 0}

    def add_tx(txn_id: str, source: str, url_path: str, input_key: str, body: bytes, *,
               http_status: int = 200, business_status: str = "ok", error_type: str = "",
               wire_sha: str | None = None, endpoint: str | None = None) -> None:
        rel = f"raw/{txn_id}.bin"
        (trace_dir / rel).write_bytes(body)
        stored_sha = _sha(body)
        i = clock["i"]
        clock["i"] += 1
        txns.append({
            "txn_id": txn_id,
            "started_at": f"2026-12-19T09:00:{i:02d}.000Z",
            "ended_at": f"2026-12-19T09:00:{i:02d}.500Z",
            "source": source, "url_path": url_path,
            "endpoint": endpoint or ("https://example.invalid" + url_path), "method": "GET",
            "input_key": input_key, "http_status": http_status,
            "business_status": business_status, "error_type": error_type,
            "raw_path": rel, "raw_response_sha256": wire_sha or stored_sha,
            "raw_stored_sha256": stored_sha, "raw_response_bytes": len(body),
            "raw_redacted": bool(wire_sha and wire_sha != stored_sha),
            "request_fingerprint_sha256": _sha(f"fingerprint:{txn_id}".encode()),
            "attempt_index": 1, "is_retry": False, "rate_limit_headers": {},
            "pagination_complete": True, "parser_version": "p1a-trace/1",
        })

    add_tx("tx-etf", "lixinger_fund", "/api/cn/fund/candlestick", "510300",
           b'{"code":1,"data":[{"marker":"UNIQUE-RAW-BODY-MARKER"}]}')
    add_tx("tx-fund-300", "lixinger_index", "/api/cn/index/fundamental", "000300",
           b'{"code":1,"data":[{"fund":300}]}')
    # 脱敏/改写场景：wire hash 与落盘 raw_stored_sha256 不同；manifest 必须以后者为准
    add_tx("tx-fund-905", "lixinger_index", "/api/cn/index/fundamental", "000905",
           b'{"code":1,"data":[{"fund":905,"stored":"yes"}]}', wire_sha="d" * 64)
    add_tx("tx-fs-905", "lixinger_fs", "/api/cn/index/fs/hybrid", "000905",
           b'{"code":1,"data":[{"fs":905}]}')
    add_tx("tx-track-300", "lixinger_tracking", "/api/cn/index/tracking-fund", "000300",
           b'{"code":1,"data":[{"track":300}]}')
    add_tx("tx-track-905", "lixinger_tracking", "/api/cn/index/tracking-fund", "000905",
           b'{"code":1,"data":[{"track":905}]}')
    add_tx("tx-universe", "lixinger_meta", "/api/cn/index", "cn",
           b'{"code":1,"data":[{"universe":"cn"}]}')
    add_tx("tx-cand-b", "candidate_b_sse", "/commonSoaQuery.do", "page", b_body)
    add_tx("tx-failed", "lixinger_index", "/api/cn/index/fundamental", "000300",
           b'{"error":"busy"}', http_status=503, business_status="http_503",
           error_type="HTTPError")

    # ---- v470 B2：真实可校验的日历 provenance（官方页面形状 raw + trace 绑定）----
    cal_arc = trace_dir / "calendar_sources"
    (cal_arc / "raw").mkdir(parents=True, exist_ok=True)
    cal_pages = [
        ("sse_annual_closures", "sse_annual_schedule", calendar_urls[0],
         "/sse/closed/", CAL.sse_html().encode("utf-8")),
        ("szse_closure_notice", "szse_closure_notice", calendar_urls[1],
         "/szse/notice.html", CAL.szse_html().encode("utf-8")),
        ("govcn_holiday_notice", "state_council_holiday_notice", calendar_urls[2],
         "/gov/content.htm", CAL.gov_html().encode("utf-8")),
    ]
    cal_capture_sources = []
    for role, kind, url, url_path, raw in cal_pages:
        sha = _sha(raw)
        name = f"{role}-{sha[:16]}.bin"
        (cal_arc / "raw" / name).write_bytes(raw)
        cal_capture_sources.append({
            "role": role, "kind": kind, "url": url,
            "fetch": {
                "ok": True, "http_status": 200, "final_url": url,
                "content_type": "text/html", "content_encoding": "",
                "http_headers": {}, "wire_bytes": len(raw), "raw_sha256": sha,
                "decoded_bytes": len(raw), "decoded_sha256": sha,
                "text_error": None, "error": None,
            },
            "raw_file": {"name": name, "sha256": sha, "bytes": len(raw)},
            "text_file": None,
        })
        add_tx(f"tx-cal-{role}", "unknown", url_path, "", raw, endpoint=url)
    cal_capture = {
        "schema": cp.CAPTURE_SCHEMA, "captured_at": cp._utc_now(), "area": "cn",
        "calendar_path": cp._calendar_label(root / "market_calendar.json"),
        "calendar_file_sha256": cal_sha, "source_urls": list(calendar_urls),
        "trace_dir": None, "archive_dir": str(cal_arc), "sources": cal_capture_sources,
    }
    (cal_arc / cp.CAPTURE_FILENAME).write_text(
        json.dumps(cal_capture, ensure_ascii=False, indent=1), encoding="utf-8")
    cal_report = cp.build_calendar_provenance(
        calendar_path=root / "market_calendar.json",
        report_path=out / cp.REPORT_FILENAME,
        archive_dir=cal_arc, capture=cal_capture)
    assert cal_report["verification"]["verified"] is True, cal_report["verification"]

    (trace_dir / "transactions-1.jsonl").write_text(
        "\n".join(json.dumps(t, ensure_ascii=False) for t in txns) + "\n", encoding="utf-8")
    # v470 M3：真实 finalize，使索引 canonical hash 可从日志重算核对。
    trace_index = p1a_trace.finalize_trace(trace_dir)

    ledger = PR.build(root, out, DAY, trace_dir)
    assert ledger["coverage"]["p1a_complete"] is True, ledger.get("coverage")
    manifest_path = out / PR.ARCHIVE_MANIFEST_NAME
    if not with_archive_manifest:
        if manifest_path.exists():
            manifest_path.unlink()
    manifest = (json.loads(manifest_path.read_text(encoding="utf-8"))
                if manifest_path.is_file() else None)
    return {"root": root, "out": out, "scr": scr, "trace_dir": trace_dir,
            "ledger": ledger, "manifest": manifest, "trace_index": trace_index}


def _audit_checks(repo: dict) -> dict:
    report_delivery.build_manifest(repo["root"], repo["out"], day=DAY)
    rep = report_audit.audit(repo["root"], repo["out"])
    repo["audit"] = rep
    return rep


def _failing(rep: dict) -> dict[str, dict]:
    return {c["id"]: c for c in rep["checks"] if not c.get("ok")}


# ---------------------------------------------------------------------------
# 1) build 写 manifest + 独立重算
# ---------------------------------------------------------------------------

def test_v465_archive_manifest_build_and_independent_verification(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, monkeypatch)
    root, out, ledger, manifest = repo["root"], repo["out"], repo["ledger"], repo["manifest"]
    assert manifest is not None and manifest["schema"] == PR.ARCHIVE_SCHEMA
    assert manifest["archive_rel"] == ledger["archive_rel"] == ".iia_traces/v465-live"
    assert manifest["hash_alg"] == "sha256"
    assert manifest["entry_count"] == len(manifest["entries"]) == ledger["receipt_count"]
    assert manifest["receipt_count"] == ledger["receipt_count"] == 13
    assert manifest["transaction_count"] == ledger["transaction_count"] == 12
    assert manifest["ledger_canonical_payload_sha256"] == ledger["canonical_payload_sha256"]
    assert manifest["trace_canonical_hash"] == ledger["trace_canonical_hash"] == \
        repo["trace_index"]["canonical_hash"]
    assert manifest["merkle"]["algorithm"] == PR.ARCHIVE_MERKLE_ALGORITHM
    assert manifest["merkle"]["root"] == manifest["merkle_root"]
    assert manifest["merkle"]["leaf_count"] == len(ledger["receipts"])

    # manifest canonical_payload_sha256 自校验
    assert manifest["canonical_payload_sha256"] == _sha(_canon(
        {k: v for k, v in manifest.items() if k != "canonical_payload_sha256"}))
    # raw body 不进入 manifest
    raw_text = (out / PR.ARCHIVE_MANIFEST_NAME).read_text(encoding="utf-8")
    assert "UNIQUE-RAW-BODY-MARKER" not in raw_text
    assert "base64" not in raw_text and "raw_body" not in raw_text

    # entries 按路径升序、逐文件字节数正确、sha256 以 raw_stored_sha256 为准
    paths = [e["raw_response_path"] for e in manifest["entries"]]
    assert paths == sorted(paths) and len(paths) == len(set(paths))
    assert all(set(e) == {"raw_response_path", "sha256", "bytes"} for e in manifest["entries"])
    archive = root / ledger["archive_rel"]
    receipts_by_path = {r["raw_response_path"]: r for r in ledger["receipts"]}
    for e in manifest["entries"]:
        r = receipts_by_path[e["raw_response_path"]]
        data = (archive / e["raw_response_path"]).read_bytes()
        assert e["bytes"] == len(data)
        assert e["sha256"] == _sha(data) == (r.get("raw_stored_sha256") or r["raw_response_sha256"])
    # 脱敏回执（wire hash != stored hash）的 manifest 用 stored hash 而不是 wire hash
    redacted = next(r for r in ledger["receipts"] if r["receipt_id"] == "tx-fund-905")
    assert redacted["raw_response_sha256"] == "d" * 64
    redacted_entry = next(e for e in manifest["entries"]
                          if e["raw_response_path"] == redacted["raw_response_path"])
    assert redacted_entry["sha256"] == redacted["raw_stored_sha256"] != "d" * 64
    # 静态日历没有 raw_stored_sha256，回退 raw_response_sha256
    static = next(r for r in ledger["receipts"] if r["receipt_id"] == "static:official_calendar:cn")
    static_entry = next(e for e in manifest["entries"]
                        if e["raw_response_path"] == static["raw_response_path"])
    assert static_entry["sha256"] == static["raw_response_sha256"] == _sha((root / "market_calendar.json").read_bytes())
    # 失败尝试也进 manifest（失败账本不是“没收到响应”）
    failed = next(r for r in ledger["receipts"] if r["receipt_id"] == "tx-failed")
    assert failed["success"] is False
    assert any(e["raw_response_path"] == failed["raw_response_path"] for e in manifest["entries"])

    # Merkle root 按文档算法用 ledger receipt raw hash 独立重算（不调用 PR 内部函数）
    ledger_entries = [{"raw_response_path": r["raw_response_path"],
                       "sha256": r.get("raw_stored_sha256") or r["raw_response_sha256"]}
                      for r in ledger["receipts"]]
    assert manifest["merkle_root"] == _merkle_root_ref(ledger_entries)
    assert PR.archive_merkle_root(ledger_entries) == manifest["merkle_root"]

    # 干净 ledger/manifest 通过两套验证
    assert PR.verify_ledger(root, ledger, json.loads((out / "source_receipts.json").read_text(encoding="utf-8"))) == []
    assert PR.verify_archive_manifest(root, ledger, manifest) == []
    # 直接指定归档目录（避免依赖环境/父目录搜索）同样通过
    assert PR.verify_archive_manifest(root, ledger, manifest, archive_dir=archive) == []


def test_v465_archive_merkle_spec_empty_single_odd_and_order_invariant():
    entries = [
        {"raw_response_path": "raw/b.bin", "sha256": "b" * 64, "bytes": 2},
        {"raw_response_path": "raw/a.bin", "sha256": "a" * 64, "bytes": 1},
        {"raw_response_path": "raw/c.bin", "sha256": "c" * 64, "bytes": 3},
    ]
    # 空树 = sha256(b"")
    assert PR.archive_merkle_root([]) == _sha(b"")
    assert _merkle_root_ref([]) == _sha(b"")
    # 单叶 = leaf hash；奇数 3 叶第一层末叶原样晋级
    one = entries[:1]
    assert PR.archive_merkle_root(one) == _sha(_canon(["iia-p1a-raw-leaf/1", one[0]["raw_response_path"], one[0]["sha256"]]))
    root3 = _merkle_root_ref(entries)
    assert PR.archive_merkle_root(entries) == root3
    # 顺序无关（内部按 raw_response_path 升序）；与手算两两配对一致
    leaf_a = _sha(_canon(["iia-p1a-raw-leaf/1", "raw/a.bin", "a" * 64]))
    leaf_b = _sha(_canon(["iia-p1a-raw-leaf/1", "raw/b.bin", "b" * 64]))
    leaf_c = _sha(_canon(["iia-p1a-raw-leaf/1", "raw/c.bin", "c" * 64]))
    n_ab = _sha(_canon(["iia-p1a-raw-node/1", leaf_a, leaf_b]))
    assert root3 == _sha(_canon(["iia-p1a-raw-node/1", n_ab, leaf_c]))
    assert PR.archive_merkle_root(list(reversed(entries))) == root3
    # 任一叶/路径变化都会改变 root
    changed = [dict(e) for e in entries]
    changed[0]["sha256"] = "e" * 64
    assert PR.archive_merkle_root(changed) != root3
    renamed = [dict(e) for e in entries]
    renamed[0]["raw_response_path"] = "raw/z.bin"
    assert PR.archive_merkle_root(renamed) != root3


# ---------------------------------------------------------------------------
# 2) 篡改/缺失的负向用例
# ---------------------------------------------------------------------------

def test_v465_archive_manifest_detects_manifest_tamper(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, monkeypatch)
    root, ledger, manifest = repo["root"], repo["ledger"], repo["manifest"]
    assert PR.verify_archive_manifest(root, ledger, manifest) == []

    # 2a) 改 entries[0].bytes 但不重算 canonical hash → canonical hash mismatch
    bad = copy.deepcopy(manifest)
    bad["entries"][0]["bytes"] += 1
    errs = PR.verify_archive_manifest(root, ledger, bad)
    assert "archive_manifest_canonical_hash_mismatch" in errs
    # 2b) 改 entries[0].bytes 并重算 canonical hash → entries_mismatch（实际落盘字节不一致）
    bad = _recanon_manifest(bad)
    errs = PR.verify_archive_manifest(root, ledger, bad)
    assert "archive_manifest_canonical_hash_mismatch" not in errs
    assert "archive_manifest_entries_mismatch" in errs
    # 2c) 改 entries[0].sha256 + root 并重算 canonical hash → 条目与 ledger 不符 + root 不符
    bad = copy.deepcopy(manifest)
    bad["entries"][0]["sha256"] = "e" * 64
    bad["merkle"]["root"] = bad["merkle_root"] = PR.archive_merkle_root(bad["entries"])
    bad = _recanon_manifest(bad)
    errs = PR.verify_archive_manifest(root, ledger, bad)
    assert "archive_manifest_entries_mismatch" in errs
    assert "archive_manifest_merkle_root_mismatch" in errs
    # 2d) 只改 merkle root（含 merkle.root 都改并重算 canonical hash）→ 重算 root 不符
    bad = copy.deepcopy(manifest)
    bad["merkle_root"] = bad["merkle"]["root"] = "0" * 64
    bad = _recanon_manifest(bad)
    errs = PR.verify_archive_manifest(root, ledger, bad)
    assert "archive_manifest_merkle_root_mismatch" in errs
    # 2e) 改 schema / canonical hash 缺失
    bad = copy.deepcopy(manifest)
    bad["schema"] = "other"
    assert PR.verify_archive_manifest(root, ledger, bad) == ["archive_manifest_schema_mismatch"]
    bad = copy.deepcopy(manifest)
    bad["canonical_payload_sha256"] = "0" * 64
    assert "archive_manifest_canonical_hash_mismatch" in PR.verify_archive_manifest(root, ledger, bad)


def test_v465_archive_manifest_detects_ledger_tamper(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, monkeypatch)
    root, ledger, manifest = repo["root"], repo["ledger"], repo["manifest"]
    # 3a) 改 ledger 字段但不重算 ledger canonical hash → ledger hash mismatch + binding mismatch
    bad = copy.deepcopy(ledger)
    bad["trace_canonical_hash"] = "e" * 64
    errs = PR.verify_archive_manifest(root, bad, manifest)
    assert "ledger_canonical_hash_mismatch" in errs
    assert "archive_manifest_ledger_binding_mismatch" in errs
    assert "archive_manifest_trace_hash_mismatch" in errs
    # 3b) 改 ledger 中失败尝试的 raw_stored_sha256 并重算 ledger canonical hash：
    #     verify_ledger 只查 success raw（仍通过），archive manifest 必须独立检出。
    bad = copy.deepcopy(ledger)
    failed = next(r for r in bad["receipts"] if r["receipt_id"] == "tx-failed")
    failed["raw_stored_sha256"] = "e" * 64
    bad = _recanon_ledger(bad)
    assert PR.verify_ledger(root, bad, json.loads((repo["out"] / "source_receipts.json").read_text(encoding="utf-8"))) == []
    errs = PR.verify_archive_manifest(root, bad, manifest)
    assert "archive_manifest_ledger_binding_mismatch" in errs
    assert "archive_manifest_merkle_root_mismatch" in errs
    assert any("archive_raw_hash_mismatch" in e for e in errs)
    assert any("archive_manifest_entries_mismatch" in e for e in errs)
    # 3c) 改 success receipt raw hash 并重算 ledger hash → both 两套验证都拒绝
    bad = copy.deepcopy(ledger)
    etf = next(r for r in bad["receipts"] if r["receipt_id"] == "tx-etf")
    etf["raw_stored_sha256"] = "f" * 64
    bad = _recanon_ledger(bad)
    assert PR.verify_ledger(root, bad, json.loads((repo["out"] / "source_receipts.json").read_text(encoding="utf-8")))
    errs = PR.verify_archive_manifest(root, bad, manifest)
    assert any("archive_raw_hash_mismatch" in e for e in errs)
    assert "archive_manifest_merkle_root_mismatch" in errs
    # 3d) 改 trace hash/count 并重算 ledger hash → binding/计数/trace 拒绝
    bad = copy.deepcopy(ledger)
    bad["trace_canonical_hash"] = "1" * 64
    bad["transaction_count"] = 999
    bad["receipt_count"] = 999
    bad = _recanon_ledger(bad)
    errs = PR.verify_archive_manifest(root, bad, manifest)
    assert "archive_manifest_trace_hash_mismatch" in errs
    assert "archive_manifest_transaction_count_mismatch" in errs
    assert "archive_manifest_receipt_count_mismatch" in errs


def test_v465_archive_manifest_detects_raw_tamper_and_missing(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, monkeypatch)
    root, ledger, manifest, archive = repo["root"], repo["ledger"], repo["manifest"], repo["trace_dir"]
    src = json.loads((repo["out"] / "source_receipts.json").read_text(encoding="utf-8"))

    # 4a) 改 raw 文件内容（等长）→ raw hash mismatch
    target = archive / next(r for r in ledger["receipts"] if r["receipt_id"] == "tx-etf")["raw_response_path"]
    original = target.read_bytes()
    target.write_bytes(b"X" * len(original))
    errs = PR.verify_archive_manifest(root, ledger, manifest)
    assert any(e.startswith("archive_raw_hash_mismatch:") for e in errs)
    assert PR.verify_ledger(root, ledger, src)  # 现有 ledger 检查同样拒绝
    target.write_bytes(original)
    assert PR.verify_archive_manifest(root, ledger, manifest) == []

    # 4b) 删 success raw → raw missing（verify_ledger 也拒绝）
    target.unlink()
    errs = PR.verify_archive_manifest(root, ledger, manifest)
    assert any(e.startswith("archive_raw_missing:") for e in errs)
    assert any(e == "raw_body_missing:tx-etf" for e in PR.verify_ledger(root, ledger, src))
    target.write_bytes(original)
    assert PR.verify_archive_manifest(root, ledger, manifest) == []

    # 4c) 删失败尝试的 raw → verify_ledger 只看 success raw 仍通过；archive manifest 必须独立拒绝
    failed = next(r for r in ledger["receipts"] if r["receipt_id"] == "tx-failed")
    ftarget = archive / failed["raw_response_path"]
    foriginal = ftarget.read_bytes()
    ftarget.unlink()
    assert PR.verify_ledger(root, ledger, src) == []
    errs = PR.verify_archive_manifest(root, ledger, manifest)
    assert any(e.startswith("archive_raw_missing:") and failed["raw_response_path"] in e for e in errs)
    assert "archive_manifest_entries_mismatch" not in errs  # 逐项仍对得上，只是文件缺失
    ftarget.write_bytes(foriginal)
    assert PR.verify_archive_manifest(root, ledger, manifest) == []

    # 4d) 删整个归档目录 → archive_missing（且不抛异常）
    import shutil
    shutil.rmtree(archive)
    errs = PR.verify_archive_manifest(root, ledger, manifest)
    assert "archive_missing" in errs
    assert manifest["merkle_root"] == _merkle_root_ref([
        {"raw_response_path": r["raw_response_path"],
         "sha256": r.get("raw_stored_sha256") or r["raw_response_sha256"]}
        for r in ledger["receipts"]])


# ---------------------------------------------------------------------------
# 3) report_audit / seal / finalize 集成
# ---------------------------------------------------------------------------

def test_v465_audit_passes_and_seal_binds_archive_manifest(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, monkeypatch)
    rep = _audit_checks(repo)
    assert rep["passed"] is True, [(c["id"], c.get("bad") or c.get("error")) for c in rep["checks"] if not c.get("ok")]
    assert rep["seal_issued"] is True
    by_id = {c["id"]: c for c in rep["checks"]}
    assert by_id["p1a.raw_receipts"]["ok"] is True
    assert by_id["p1a.raw_archive_manifest"]["ok"] is True
    assert by_id["p1a.raw_archive_manifest"].get("skipped") is not True
    # v470 B2：v465 的日历 provenance 必须真实通过（不可 skipped），账本 verified 为真。
    assert by_id["calendar.provenance"]["ok"] is True
    assert by_id["calendar.provenance"].get("skipped") is not True
    assert rep["coverage"]["calendar_provenance"]["verified"] is True
    assert repo["ledger"]["calendar_provenance"]["verified"] is True
    assert by_id["oracle.c6_p1a_raw_bind"]["ok"] is True
    cov = rep["coverage"]["raw_archive_manifest"]
    assert cov["schema"] == PR.ARCHIVE_SCHEMA
    assert cov["entry_count"] == 13
    assert cov["merkle_root"] == repo["manifest"]["merkle_root"]

    out = repo["out"]
    gen = json.loads((out / "generation_manifest.json").read_text(encoding="utf-8"))
    seal = json.loads((out / "seal.json").read_text(encoding="utf-8"))
    role = "atlas/" + PR.ARCHIVE_MANIFEST_NAME
    gen_entry = next(a for a in gen["artifacts"] if a["role"] == role)
    seal_entry = next(a for a in seal["artifacts"] if a["role"] == role)
    for entry in (gen_entry, seal_entry):
        assert entry["path"] == f"reports_atlas/{DAY}/{PR.ARCHIVE_MANIFEST_NAME}"
        assert entry["bytes"] == (out / PR.ARCHIVE_MANIFEST_NAME).stat().st_size
        assert entry["sha256"] == C.sha256_file(out / PR.ARCHIVE_MANIFEST_NAME)
    # seal 的输入根摘要包含新工件角色（替换其 sha 即应改变根摘要）
    assert gen["input_snapshot_root_sha256"] == C.snapshot_root_sha256(
        gen["report"], gen["embedded"], gen["artifacts"])
    altered = copy.deepcopy(gen["artifacts"])
    next(a for a in altered if a["role"] == role)["sha256"] = "0" * 64
    assert C.snapshot_root_sha256(gen["report"], gen["embedded"], altered) != gen["input_snapshot_root_sha256"]
    # 完整 verify 重放也通过（会重新执行 p1a.raw_archive_manifest）
    detail = report_verify.verify_detail(repo["root"], out)
    assert detail["integrity_ok"] is True, detail["errors"]
    assert any(c["id"] == "p1a.raw_archive_manifest" and c["ok"] for c in detail["checks"])


def test_v465_audit_rejects_tampered_archive_manifest_even_with_consistent_seal_hashes(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, monkeypatch)
    out, root = repo["out"], repo["root"]
    manifest_path = out / PR.ARCHIVE_MANIFEST_NAME
    bad = json.loads(manifest_path.read_text(encoding="utf-8"))
    bad["entries"][0]["sha256"] = "e" * 64
    bad["merkle"]["root"] = bad["merkle_root"] = _merkle_root_ref(bad["entries"])
    bad = _recanon_manifest(bad)
    _write_json(manifest_path, bad)
    # 重建 generation manifest：工件哈希/快照根摘要都按篡改后的文件重新计算，
    # 仅靠哈希闭包抓不到，必须由 p1a.raw_archive_manifest 语义检查拒绝。
    rep = _audit_checks(repo)
    failed = _failing(rep)
    assert rep["passed"] is False and rep["seal_issued"] is False
    assert "p1a.raw_archive_manifest" in failed, failed.keys()
    assert "archive_manifest_entries_mismatch" in failed["p1a.raw_archive_manifest"]["bad"]
    assert "archive_manifest_merkle_root_mismatch" in failed["p1a.raw_archive_manifest"]["bad"]
    assert "p1a.raw_receipts" not in failed
    assert not (out / "seal.json").exists()

    # 再测 manifest 文件被删除但 generation manifest 仍要求其角色：语义检查给出 artifact missing
    repo2 = _make_repo(tmp_path / "m2", monkeypatch)
    report_delivery.build_manifest(repo2["root"], repo2["out"], day=DAY)
    missing_path = repo2["out"] / PR.ARCHIVE_MANIFEST_NAME
    C.set_readonly(missing_path, False)
    missing_path.unlink()
    rep2 = report_audit.audit(repo2["root"], repo2["out"])
    assert rep2["passed"] is False
    assert "p1a.raw_archive_manifest" in _failing(rep2)


def test_v465_audit_requires_manifest_but_legacy_versions_skip(tmp_path, monkeypatch):
    # VERSION=465 且缺 archive manifest 工件 → p1a.raw_archive_manifest 强制失败
    repo465 = _make_repo(tmp_path / "r465", monkeypatch, version=465, with_archive_manifest=False)
    assert repo465["manifest"] is None
    rep465 = _audit_checks(repo465)
    assert rep465["passed"] is False and rep465["seal_issued"] is False
    failed465 = _failing(rep465)
    assert "p1a.raw_archive_manifest" in failed465
    assert "p1a.raw_receipts" not in failed465
    assert any("artifact_missing" in e for e in failed465["p1a.raw_archive_manifest"]["bad"])
    assert not (repo465["out"] / "seal.json").exists()

    # VERSION=464（真实 v464 报告同形：无 archive manifest）→ 跳过且 p1a.raw_receipts 仍通过
    repo464 = _make_repo(tmp_path / "r464", monkeypatch, version=464, with_archive_manifest=False)
    rep464 = _audit_checks(repo464)
    assert rep464["passed"] is True, [(c["id"], c.get("bad") or c.get("error")) for c in rep464["checks"] if not c.get("ok")]
    by464 = {c["id"]: c for c in rep464["checks"]}
    assert by464["p1a.raw_receipts"]["ok"] is True
    assert by464["p1a.raw_archive_manifest"]["ok"] is True
    assert by464["p1a.raw_archive_manifest"].get("skipped") is True
    gen464 = json.loads((repo464["out"] / "generation_manifest.json").read_text(encoding="utf-8"))
    assert "atlas/" + PR.ARCHIVE_MANIFEST_NAME not in {a["role"] for a in gen464["artifacts"]}
    assert (repo464["out"] / "seal.json").is_file()

    # VERSION=446 旧交付夹具（无 p1a raw ledger）→ 维持原行为，不因新检查回归
    legacy = fx.build_repo(tmp_path / "r446", anchor=False)
    assert legacy["audit"]["passed"] is True, [(c["id"], c.get("bad") or c.get("error")) for c in legacy["audit"]["checks"] if not c.get("ok")]
    by446 = {c["id"]: c for c in legacy["audit"]["checks"]}
    assert by446["p1a.raw_archive_manifest"].get("skipped") is True
    assert "p1a.raw_receipts" not in by446


def test_v465_finalize_generation_snapshot_freezes_and_seals_archive_manifest(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, monkeypatch)
    root, out, trace_dir = repo["root"], repo["out"], repo["trace_dir"]
    # 走正式默认路径：从只读快照子进程运行独立审计器（非 in-process）
    monkeypatch.delenv("IIA_AUDIT_INPROCESS", raising=False)
    # v470 M3：快照必须自带被 ledger.archive_rel 引用的 trace raw 归档；审计/复核不依赖
    # live 的 .iia_traces，也不依赖 IIA_P1A_TRACE_DIR。
    monkeypatch.delenv("IIA_P1A_TRACE_DIR", raising=False)
    live_raw = (trace_dir / "raw" / "tx-etf.bin").read_bytes()
    seen: dict = {}
    real_freeze = report_delivery.freeze_generation

    def spy_freeze(r, o, m):
        snap = real_freeze(r, o, m)
        sp = snap / "reports_atlas" / DAY / PR.ARCHIVE_MANIFEST_NAME
        seen["snap_manifest"] = sp.read_bytes() if sp.is_file() else None
        snap_raw = snap / ".iia_traces" / "v465-live" / "raw" / "tx-etf.bin"
        seen["snap_raw"] = snap_raw.read_bytes() if snap_raw.is_file() else None
        seen["snap_trace_index"] = (snap / ".iia_traces" / "v465-live" / "p1a_transactions.json").is_file()
        seen["snapshot"] = pathlib.Path(snap)
        return snap

    monkeypatch.setattr(report_delivery, "freeze_generation", spy_freeze)
    res = report_delivery.finalize_generation_snapshot(root, out, day=DAY)
    assert res["passed"] is True, [(c["id"], c.get("bad") or c.get("error")) for c in (res.get("audit") or {}).get("checks", []) if not c.get("ok")]
    assert res["snapshot"]["frozen"] is True
    original = (out / PR.ARCHIVE_MANIFEST_NAME).read_bytes()
    # 冻结的只读快照确实包含 archive manifest 且逐字节一致（发布前快照根已清理）
    assert seen.get("snap_manifest") == original
    assert seen.get("snap_raw") == live_raw
    assert seen.get("snap_trace_index") is True
    assert not seen["snapshot"].exists()

    seal = json.loads((out / "seal.json").read_text(encoding="utf-8"))
    role = "atlas/" + PR.ARCHIVE_MANIFEST_NAME
    entry = next(a for a in seal["artifacts"] if a["role"] == role)
    assert entry["sha256"] == _sha(original)
    assert entry["bytes"] == len(original)
    gen = json.loads((out / "generation_manifest.json").read_text(encoding="utf-8"))
    assert role in {a["role"] for a in gen["artifacts"]}
    # 发布后的 live 通过完整 verify（重放含 p1a.raw_archive_manifest）
    detail = report_verify.verify_detail(root, out)
    assert detail["integrity_ok"] is True, detail["errors"]
    assert any(c["id"] == "p1a.raw_archive_manifest" and c["ok"] for c in detail["checks"])
    # 再篡改 live 的 archive manifest 字节 → verify 拒绝
    C.set_readonly(out / PR.ARCHIVE_MANIFEST_NAME, False)
    (out / PR.ARCHIVE_MANIFEST_NAME).write_bytes(original + b" ")
    detail2 = report_verify.verify_detail(root, out)
    assert detail2["integrity_ok"] is False


# ---------------------------------------------------------------------------
# v470 复审修复回归（B1/B2/M3/H2 的审计级正负断言）
# ---------------------------------------------------------------------------

def _append_trace_txn(trace_dir: pathlib.Path, txn_id: str, *, payload: dict, body: bytes) -> dict:
    """给合成 trace 追加一条成功的 index_fs 原始事务并重新 finalize 索引。"""
    rel = f"raw/{txn_id}.bin"
    (trace_dir / rel).write_bytes(body)
    sha = _sha(body)
    rec = {
        "txn_id": txn_id, "started_at": "2026-12-19T09:10:00.000Z",
        "ended_at": "2026-12-19T09:10:00.500Z", "process_id": 1, "thread_id": 1,
        "attempt_index": 1, "is_retry": False, "source": "lixinger_fs", "input_key": "000905",
        "method": "POST", "endpoint": "https://open.lixinger.com/api/cn/index/fs/non_financial",
        "url_path": "/api/cn/index/fs/non_financial", "query_redacted": "",
        "request_payload_redacted": payload,
        "request_fingerprint_sha256": _sha(("fp:" + txn_id).encode()),
        "http_status": 200, "business_status": "ok", "error_type": "",
        "raw_path": rel, "raw_response_sha256": sha, "raw_stored_sha256": sha,
        "raw_response_bytes": len(body), "raw_redacted": False,
        "raw_decoded_sha256": sha, "rate_limit_headers": {},
        "pagination_complete": True, "parser_version": "p1a-trace/1",
        "unit_currency": "", "page": None,
    }
    with (trace_dir / "transactions-1.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return p1a_trace.finalize_trace(trace_dir)


def test_v470_missing_or_invalid_version_fails_closed(tmp_path, monkeypatch):
    """B1：删/坏 VERSION 不得让 _ver=0 关闭 raw/归档/日历/oracle 门禁。"""
    repo = _make_repo(tmp_path, monkeypatch)
    root, out, trace_dir = repo["root"], repo["out"], repo["trace_dir"]
    rep = _audit_checks(repo)
    assert rep["passed"] is True
    rec = next(r for r in repo["ledger"]["receipts"] if r["receipt_id"] == "tx-etf")
    tp = trace_dir / rec["raw_response_path"]
    tp.write_bytes(tp.read_bytes() + b" ")

    ver = root / "VERSION"
    orig_ver = ver.read_bytes()
    ver.unlink()
    checks2, _ctx = report_audit.run_checks(root, out)
    by2 = {c["id"]: c for c in checks2}
    assert by2["version.match"]["ok"] is False
    assert by2["p1a.raw_receipts"]["ok"] is False
    assert by2["p1a.raw_archive_manifest"]["ok"] is False
    assert by2["p1a.raw_archive_manifest"].get("skipped") is not True
    assert "calendar.provenance" in by2 and by2["calendar.provenance"].get("skipped") is not True
    assert "oracle.c6_p1a_raw_bind" in by2 and by2["oracle.c6_p1a_raw_bind"].get("ok") is True

    d2 = report_verify.verify_detail(root, out)
    assert d2["ok"] is False and d2["integrity_ok"] is False
    assert any("缺少 VERSION" in e for e in d2["errors"])
    assert d2["version_drift_only"] is False and d2["content_integrity_ok"] is False

    # 非法 VERSION（非整数）同样不得被当作“缺文件即通过”，门禁也不得降级。
    ver.write_text("not-a-version\n", encoding="utf-8")
    checks3, _ctx = report_audit.run_checks(root, out)
    by3 = {c["id"]: c for c in checks3}
    assert by3["version.match"]["ok"] is False
    assert by3["p1a.raw_receipts"]["ok"] is False
    assert by3["p1a.raw_archive_manifest"]["ok"] is False
    d3 = report_verify.verify_detail(root, out)
    assert d3["ok"] is False
    assert any("VERSION" in e and ("非法" in e or "缺少" in e) for e in d3["errors"])
    ver.write_bytes(orig_ver)


def test_v470_calendar_provenance_mandatory_at_465(tmp_path, monkeypatch):
    """B2：v>=465 缺日历报告（即使清单不含该角色）或账本 verified=False 都必须失败。"""
    repo = _make_repo(tmp_path, monkeypatch)
    root, out, trace_dir = repo["root"], repo["out"], repo["trace_dir"]
    rep = _audit_checks(repo)
    assert rep["passed"] is True
    cal_path = out / cp.REPORT_FILENAME
    orig_cal = cal_path.read_bytes()

    # 2a) 直接删工件并重建清单（不再列出该角色）：不能 skipped ok。
    C.set_readonly(cal_path, False)
    cal_path.unlink()
    rep2 = _audit_checks(repo)
    failed2 = _failing(rep2)
    assert rep2["passed"] is False and rep2["seal_issued"] is False
    assert "calendar.provenance" in failed2
    assert "calendar_provenance_report_missing" in failed2["calendar.provenance"]["bad"]

    # 2b) 报告恢复但账本 calendar_provenance.verified=False（自洽重哈希 ledger/manifest）：
    cal_path.write_bytes(orig_cal)
    led = copy.deepcopy(repo["ledger"])
    led["calendar_provenance"]["verified"] = False
    led = _recanon_ledger(led)
    am = PR.build_archive_manifest(led, trace_dir)
    _write_json(out / "p1a_raw_receipts.json", led)
    _write_json(out / PR.ARCHIVE_MANIFEST_NAME, am)
    rep3 = _audit_checks(repo)
    failed3 = _failing(rep3)
    assert rep3["passed"] is False
    assert "calendar.provenance" in failed3
    assert "calendar_provenance_ledger_not_verified" in failed3["calendar.provenance"]["bad"]


def test_v470_trace_canonical_hash_recomputed_from_index_and_logs(tmp_path, monkeypatch):
    """M3：trace_canonical_hash 不再只信索引自报，索引/日志重算不一致即审计失败。"""
    repo = _make_repo(tmp_path, monkeypatch)
    root, out, trace_dir = repo["root"], repo["out"], repo["trace_dir"]
    rep = _audit_checks(repo)
    assert rep["passed"] is True

    # 3a) 自洽伪造 ledger + archive manifest 的 trace hash（原先两套 verify 自比会放行）。
    bad = copy.deepcopy(repo["ledger"])
    bad["trace_canonical_hash"] = "1" * 64
    bad = _recanon_ledger(bad)
    bad_am = PR.build_archive_manifest(bad, trace_dir)
    _write_json(out / "p1a_raw_receipts.json", bad)
    _write_json(out / PR.ARCHIVE_MANIFEST_NAME, bad_am)
    rep2 = _audit_checks(repo)
    failed2 = _failing(rep2)
    assert rep2["passed"] is False
    assert "p1a.raw_archive_manifest" in failed2
    bads = failed2["p1a.raw_archive_manifest"]["bad"]
    assert "trace_canonical_hash_mismatch:index" in bads
    assert "trace_canonical_hash_mismatch:logs" in bads

    # 3b) 改 transaction 日志但不改 ledger/index：日志重算与索引/ledger 不符。
    repo_b = _make_repo(tmp_path / "b", monkeypatch)
    log = repo_b["trace_dir"] / "transactions-1.jsonl"
    lines = log.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    first["source"] = "tampered"
    lines[0] = json.dumps(first, ensure_ascii=False)
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    repb = _audit_checks(repo_b)
    failedb = _failing(repb)
    assert repb["passed"] is False
    assert "p1a.raw_archive_manifest" in failedb
    badsb = failedb["p1a.raw_archive_manifest"]["bad"]
    assert "trace_canonical_hash_mismatch:logs" in badsb
    assert "trace_index_logs_mismatch" in badsb


def test_v470_c6_p1a_binding_audit_positive_and_negative(tmp_path, monkeypatch):
    """H2/C6 审计级：绑定真实同查询回执可过审；无 raw/伪造 hash/无证据 no_data 均失败。"""
    repo = _make_repo(tmp_path, monkeypatch)
    root, out, scr, trace_dir = repo["root"], repo["out"], repo["scr"], repo["trace_dir"]
    c6_path = scr / "c6_oracle_inputs.json.gz"
    with gzip.open(c6_path, "rt", encoding="utf-8") as fh:
        c6_inputs = json.load(fh)
    entry = c6_inputs["indices"]["cn:000905"]
    gap_iso = "2025-09-30"
    gap_url = "https://open.lixinger.com/api/cn/index/fs/non_financial"
    rows = [{"standardDate": gap_iso, "reportDate": "2025-10-28",
             "reportType": "third_quarterly_report"}]
    obj = {"code": 1, "message": "ok", "data": rows}
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    raw_sha = _sha(raw)
    payload = {"stockCodes": ["000905"], "startDate": "2025-07-01",
               "endDate": gap_iso, "metricsList": list(AOR.GAP_QUERY_METRICS)}
    _append_trace_txn(trace_dir, "tx-fs-gap-905", payload=payload, body=raw)
    entry["gap_request"] = {"fs_table_type": "non_financial",
                            "metrics": list(AOR.GAP_QUERY_METRICS), "url": gap_url}
    entry["gap_observations"] = {gap_iso: {"outcome": "rows", "raw_rows": len(rows),
                                            "raw_sha256": raw_sha, "rows": rows}}
    with gzip.open(c6_path, "wt", encoding="utf-8") as fh:
        json.dump(c6_inputs, fh, ensure_ascii=False, separators=(",", ":"))
    repo["ledger"] = PR.build(root, out, DAY, trace_dir)
    assert repo["ledger"]["coverage"]["p1a_complete"] is True

    rep = _audit_checks(repo)
    assert rep["passed"] is True, [(c["id"], c.get("bad") or c.get("error"))
                                   for c in rep["checks"] if not c.get("ok")]
    by_id = {c["id"]: c for c in rep["checks"]}
    assert by_id["oracle.c6.financial"]["ok"] is True
    assert by_id["oracle.c6_p1a_raw_bind"]["ok"] is True
    cov = rep["coverage"]["c6_p1a_raw_binding"]
    assert cov["available"] is True and cov["ok"] is True
    assert cov["checked"] >= 1 and cov["bound"] == cov["checked"]
    assert cov["skipped"] == []

    # C6 负例 1：同查询 rows 观察但 evidence hash 与 P1a raw 不匹配 → 绑定失败。
    C.set_readonly(c6_path, False)
    entry["gap_observations"][gap_iso]["raw_sha256"] = "0" * 64
    with gzip.open(c6_path, "wt", encoding="utf-8") as fh:
        json.dump(c6_inputs, fh, ensure_ascii=False, separators=(",", ":"))
    rep2 = _audit_checks(repo)
    failed2 = _failing(rep2)
    assert rep2["passed"] is False and rep2["seal_issued"] is False
    assert "oracle.c6_p1a_raw_bind" in failed2
    assert "oracle.c6.financial" not in failed2  # 该观察不影响最新两期比较，失败只来自绑定

    # C6 负例 2：no_data/E 观察没有 raw_sha、也没有 NoData 原始回执 → 必须失败不得 skipped。
    C.set_readonly(c6_path, False)
    entry["gap_observations"] = {gap_iso: {"outcome": "no_data", "raw_sha256": "",
                                            "raw_rows": 0}}
    with gzip.open(c6_path, "wt", encoding="utf-8") as fh:
        json.dump(c6_inputs, fh, ensure_ascii=False, separators=(",", ":"))
    rep3 = _audit_checks(repo)
    failed3 = _failing(rep3)
    assert rep3["passed"] is False
    assert "oracle.c6_p1a_raw_bind" in failed3
    assert "oracle.c6.financial" not in failed3
    assert any("no_data" in str(x) for x in failed3["oracle.c6_p1a_raw_bind"].get("bad", []))
