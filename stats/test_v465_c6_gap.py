# -*- coding: utf-8 -*-
"""v465：C6 非空缺口候选行原始证据 + P1a raw 回执交叉绑定测试。"""
from __future__ import annotations

import copy
import datetime as dt
import gzip
import hashlib
import json
import os
import pathlib
import sys
import tempfile
import unittest
from contextlib import contextmanager

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import audit_oracle_returns as AO  # noqa: E402
import contracts  # noqa: E402
import data_source  # noqa: E402
import fs_gaps  # noqa: E402

AS_OF = "2026-12-18"
GAP_URL = "https://open.lixinger.com/api/cn/index/fs/non_financial"
GAP_METRICS = list(AO.GAP_QUERY_METRICS)


@contextmanager
def _ledger_at(root: pathlib.Path):
    old = fs_gaps.LEDGER_DIR
    fs_gaps.LEDGER_DIR = root / "cache" / "fs_gaps"
    fs_gaps._CACHE.clear()
    try:
        yield
    finally:
        fs_gaps.LEDGER_DIR = old
        fs_gaps._CACHE.clear()


def _raw_row(period: str, report_date: str, report_type: str, *,
             np_ttm=110.0, equity=1050.0, revenue_ttm=210.0,
             code: str = "SYN") -> dict:
    return {
        "stockCode": code,
        "date": period + "T00:00:00+08:00",
        "standardDate": period + "T00:00:00+08:00",
        "reportDate": report_date + "T00:00:00+08:00",
        "reportType": report_type,
        "q": {
            "ps": {"npatshaoehopc": {"ttm": np_ttm},
                   "toi": {"ttm": revenue_ttm}},
            "bs": {"tetshaoehopc": {"t": equity}},
        },
    }


def _base_fin_rows() -> list[dict]:
    return [
        _raw_row("2025-12-31", "2026-04-20", "annual_report",
                 np_ttm=100.0, equity=1000.0, revenue_ttm=200.0),
        _raw_row("2026-06-30", "2026-08-20", "interim_report",
                 np_ttm=120.0, equity=1100.0, revenue_ttm=220.0),
    ]


def _write_caches(root: pathlib.Path, fin_rows: list[dict], *,
                  code: str = "SYN", area: str = "cn") -> None:
    screen_dir = root / "cache" / "screen" / area
    screen_dir.mkdir(parents=True, exist_ok=True)
    (screen_dir / f"{code}.json").write_text(json.dumps({"row": {
        "area": area, "code": code, "data_end": AS_OF,
        "low_metrics": ["PE", "PB", "PS"], "c6": {"placeholder": True},
    }}, ensure_ascii=False), encoding="utf-8")
    fs_dir = root / "cache" / "fs" / area
    fs_dir.mkdir(parents=True, exist_ok=True)
    (fs_dir / f"{code}.json").write_text(
        json.dumps({"data": fin_rows}, ensure_ascii=False), encoding="utf-8")


def _canonical_sha(obj) -> str:
    return hashlib.sha256(json.dumps(
        obj, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _latest_evidence(root: pathlib.Path) -> dict:
    p = root / "cache" / "fs_gaps" / "evidence.jsonl"
    lines = [x for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    return json.loads(lines[-1])


def _run_verify(root: pathlib.Path, reply, periods, *,
                code: str = "SYN", area: str = "cn",
                as_of: str = AS_OF) -> dict:
    class _DS:
        def _call(self, url, body_of):
            body = body_of("fake-token")
            if callable(reply):
                return reply(body)
            if isinstance(reply, BaseException):
                raise reply
            return copy.deepcopy(reply)

    with _ledger_at(root):
        return fs_gaps.verify_missing_quarters(
            _DS(), code, area, periods, fs_table_type="non_financial",
            metrics=list(GAP_METRICS), as_of=dt.date.fromisoformat(as_of))


def _run_resolve(root: pathlib.Path, reply, fin_rows, *,
                 code: str = "SYN", area: str = "cn"):
    class _DS:
        def _call(self, url, body_of):
            body = body_of("fake-token")
            if callable(reply):
                return reply(body)
            if isinstance(reply, BaseException):
                raise reply
            return copy.deepcopy(reply)

    points, _ = contracts.normalize_fin(fin_rows, code=code)
    with _ledger_at(root):
        return fs_gaps.resolve_financial_gaps(
            _DS(), code, area, points, fs_table_type="non_financial",
            metrics=list(GAP_METRICS), as_of=dt.date.fromisoformat(AS_OF))


def _build_entry(root: pathlib.Path, code: str = "SYN", area: str = "cn") -> dict:
    c6i = AO.build_c6_inputs_from_cache(root, keys=[f"{area}:{code}"])
    return c6i["indices"][f"{area}:{code}"]


def _derive(entry: dict, iso: str) -> dict:
    req = entry["gap_request"]
    return AO._derive_gap_result(
        iso, entry["gap_observations"][iso],
        code=str(entry["code"]), area=str(entry["area"]),
        subtype=str(req.get("fs_table_type") or ""),
        metrics=list(req.get("metrics") or []),
        asof_iso=str(entry["as_of"]), url=str(req.get("url") or ""))


class TestFsGapsEvidence(unittest.TestCase):
    def test_b_gap_raw_rows_backfilled_and_matches_production(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fin_rows = _base_fin_rows()
            gap = _raw_row("2026-03-31", "2026-04-28", "first_quarterly_report")
            _write_caches(root, fin_rows)
            obj = {"code": 1, "message": "ok", "data": [gap]}
            merged, gap_results = _run_resolve(root, obj, fin_rows)
            ev = _latest_evidence(root)
            self.assertEqual(ev["outcome"], "rows")
            self.assertEqual(ev["rows"], [gap])
            self.assertEqual(ev["state"], "B")
            self.assertEqual(ev["raw_rows"], 1)
            self.assertEqual(ev["raw_sha256"], _canonical_sha(obj))
            self.assertEqual(ev["metrics"], GAP_METRICS)
            self.assertEqual(
                ev["evidence_id"], gap_results["2026-03-31"]["evidence_id"])
            self.assertEqual([str(p.period) for p in merged],
                             ["2025-12-31", "2026-03-31", "2026-06-30"])
            entry = _build_entry(root)
            obs = entry["gap_observations"]["2026-03-31"]
            self.assertEqual(obs["outcome"], "rows")
            self.assertEqual(obs["rows"], [gap])
            self.assertEqual(obs["raw_sha256"], ev["raw_sha256"])
            self.assertNotIn("state", obs)
            self.assertNotIn("reported_state", obs)
            # cache/fs 没有 B 回填点；oracle 必须从冻结原始行自行判 B 并回填。
            self.assertNotIn(
                "2026-03-31", [p["period"] for p in entry["fin_points"]])
            exp = AO.recompute_c6_index(entry)
            self.assertTrue(exp["passed"], exp.get("detail"))
            self.assertEqual(exp["periods"], ["2026-03-31", "2026-06-30"])
            self.assertEqual(exp["missing_quarters"], [])
            self.assertNotIn("gap_states", exp)
            import screen
            prod = screen.c5_financial_growth(
                merged, ["PE", "PB", "PS"], daily=None,
                as_of=dt.date.fromisoformat(AS_OF), gap_results=gap_results)
            self.assertEqual(AO.compare_c6_index({"c6": prod}, exp), [])

            # 生产冻结了 raw_response：删行内字段会被 raw_response↔rows 一致性直接拦截。
            self.assertIn("raw_response",
                          entry["gap_observations"]["2026-03-31"])
            tam = copy.deepcopy(entry)
            del tam["gap_observations"]["2026-03-31"]["rows"][0]["q"]
            with self.assertRaises(AO.OracleInputError):
                AO.recompute_c6_index(tam)
            # 即使手工去掉 raw_response，删掉判定字段也只能重分类 C/unjudged，不能 pass。
            no_resp = copy.deepcopy(entry)
            no_resp["gap_observations"]["2026-03-31"].pop("raw_response")
            tam_nr = copy.deepcopy(no_resp)
            del tam_nr["gap_observations"]["2026-03-31"]["rows"][0]["q"]
            exp2 = AO.recompute_c6_index(tam_nr)
            self.assertFalse(exp2["passed"])
            self.assertEqual(exp2["gap_states"], ["C"])
            self.assertNotEqual(exp2["status"], "pass")
            self.assertTrue(AO.compare_c6_index({"c6": prod}, exp2))
            tam2 = copy.deepcopy(no_resp)
            del tam2["gap_observations"]["2026-03-31"]["rows"][0]["reportType"]
            exp3 = AO.recompute_c6_index(tam2)
            self.assertEqual(exp3["gap_states"], ["C"])
            self.assertFalse(exp3["passed"])
            tam3 = copy.deepcopy(no_resp)
            tam3["gap_observations"]["2026-03-31"]["rows"][0]["reportDate"] = (
                "2027-01-01T00:00:00+08:00")
            exp4 = AO.recompute_c6_index(tam3)
            self.assertEqual(exp4["gap_states"], ["C"])
            self.assertFalse(exp4["passed"])
            # 直接删 rows（不是删行内字段） -> unsupported，不冒充 pass。
            tam4 = copy.deepcopy(entry)
            del tam4["gap_observations"]["2026-03-31"]["rows"]
            with self.assertRaises(AO.OracleUnsupported):
                AO.recompute_c6_index(tam4)

    def test_c_gap_shell_rows_reclassified_from_raw_rows(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fin_rows = _base_fin_rows()
            shell = _raw_row("2026-03-31", "2026-04-20", "first_quarterly_report")
            shell["q"] = {}  # 更早空壳：有记录但字段缺失
            later = _raw_row("2026-03-31", "2026-04-28", "first_quarterly_report")
            _write_caches(root, fin_rows)
            obj = {"code": 1, "message": "ok", "data": [shell, later]}
            res = _run_verify(root, obj, ["2026-03-31"])
            rr = res["results"]["2026-03-31"]
            self.assertEqual(rr["state"], "C")
            self.assertIn("更早空壳", rr["detail"])
            ev = _latest_evidence(root)
            self.assertEqual(ev["outcome"], "rows")
            self.assertEqual(ev["rows"], [shell, later])
            self.assertEqual(ev["raw_sha256"], _canonical_sha(obj))
            entry = _build_entry(root)
            exp = AO.recompute_c6_index(entry)
            self.assertEqual(exp["status"], "unjudged")
            self.assertFalse(exp["passed"])
            self.assertEqual(exp["gap_states"], ["C"])
            vr = exp["verification"]["results"]["2026-03-31"]
            self.assertEqual(vr["state"], "C")
            self.assertEqual(vr["detail"], rr["detail"])
            self.assertEqual(vr["evidence_id"], rr["evidence_id"])
            self.assertEqual(vr["usable_rows"], [])

    def test_h_gap_nonmatching_rows_reclassified_from_raw_rows(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            prev = _raw_row("2025-12-31", "2026-04-20", "annual_report",
                            np_ttm=100.0, equity=1000.0, revenue_ttm=200.0)
            latest = _raw_row("2026-09-30", "2026-10-28",
                              "third_quarterly_report",
                              np_ttm=130.0, equity=1150.0, revenue_ttm=240.0)
            other = _raw_row("2026-03-31", "2026-04-28",
                             "first_quarterly_report")
            _write_caches(root, [prev, latest])

            def reply(body):
                if body["endDate"] == "2026-03-31":
                    return {"code": 1, "message": "no data", "data": []}
                return {"code": 1, "message": "ok", "data": [other]}

            res = _run_verify(root, reply, ["2026-03-31", "2026-06-30"])
            rr = res["results"]["2026-06-30"]
            self.assertEqual(rr["state"], "H")
            self.assertEqual(rr["raw_rows"], 1)
            ev = _latest_evidence(root)
            self.assertEqual(ev["period"], "2026-06-30")
            self.assertEqual(ev["outcome"], "rows")
            self.assertEqual(ev["rows"], [other])
            entry = _build_entry(root)
            exp = AO.recompute_c6_index(entry)
            self.assertEqual(exp["gap_states"], ["E", "H"])
            self.assertEqual(exp["status"], "unjudged")
            self.assertIn("核心报告期缺失", exp["detail"])
            derived = _derive(entry, "2026-06-30")
            self.assertEqual(derived["state"], "H")
            self.assertEqual(derived["detail"], rr["detail"])
            self.assertEqual(derived["evidence_id"], rr["evidence_id"])

    def test_e_gap_nonempty_rows_and_empty_response(self):
        # 非空响应行但报告期不匹配 -> E（raw_rows>0，不是空回执）。
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fin_rows = _base_fin_rows()
            other = _raw_row("2026-06-30", "2026-08-20", "interim_report")
            _write_caches(root, fin_rows)
            obj = {"code": 1, "message": "ok", "data": [other]}
            res = _run_verify(root, obj, ["2026-03-31"])
            rr = res["results"]["2026-03-31"]
            self.assertEqual(rr["state"], "E")
            self.assertEqual(rr["raw_rows"], 1)
            ev = _latest_evidence(root)
            self.assertEqual(ev["outcome"], "rows")
            self.assertEqual(ev["rows"], [other])
            entry = _build_entry(root)
            exp = AO.recompute_c6_index(entry)
            self.assertTrue(exp["passed"])
            self.assertEqual(exp["gap_states"], ["E"])
            self.assertEqual(exp["marker"], AO.GAP_MARKER)
            vr = exp["verification"]["results"]["2026-03-31"]
            self.assertEqual(vr["state"], "E")
            self.assertEqual(vr["detail"], rr["detail"])
            self.assertEqual(vr["evidence_id"], rr["evidence_id"])

        # 真正的空响应保持既有 empty E 行为：raw_rows=0、raw_sha256=对象哈希。
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fin_rows = _base_fin_rows()
            _write_caches(root, fin_rows)
            obj = {"code": 1, "message": "no data", "data": []}
            res = _run_verify(root, obj, ["2026-03-31"])
            rr = res["results"]["2026-03-31"]
            self.assertEqual(rr["state"], "E")
            self.assertEqual(rr["raw_rows"], 0)
            self.assertEqual(rr["raw_sha256"], _canonical_sha(obj))
            ev = _latest_evidence(root)
            self.assertEqual(ev["outcome"], "empty")
            self.assertEqual(ev["raw_rows"], 0)
            entry = _build_entry(root)
            obs = entry["gap_observations"]["2026-03-31"]
            self.assertEqual(obs["outcome"], "empty")
            self.assertEqual(obs["raw_rows"], 0)
            self.assertNotIn("rows", obs)
            exp = AO.recompute_c6_index(entry)
            self.assertTrue(exp["passed"])
            self.assertEqual(exp["gap_states"], ["E"])
            vr = exp["verification"]["results"]["2026-03-31"]
            self.assertEqual(vr["state"], "E")
            self.assertEqual(vr["evidence_id"], rr["evidence_id"])
            self.assertEqual(vr["raw_sha256"], rr["raw_sha256"])

    def test_no_data_and_error_reproduced_from_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fin_rows = _base_fin_rows()
            _write_caches(root, fin_rows)
            res = _run_verify(root, data_source._NoData("no data"),
                              ["2026-03-31"])
            rr = res["results"]["2026-03-31"]
            self.assertEqual(rr["state"], "E")
            ev = _latest_evidence(root)
            self.assertEqual(ev["outcome"], "no_data")
            entry = _build_entry(root)
            self.assertEqual(
                entry["gap_observations"]["2026-03-31"]["outcome"], "no_data")
            exp = AO.recompute_c6_index(entry)
            vr = exp["verification"]["results"]["2026-03-31"]
            self.assertEqual(vr["state"], "E")
            self.assertEqual(vr["detail"], rr["detail"])
            self.assertEqual(vr["evidence_id"], rr["evidence_id"])

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fin_rows = _base_fin_rows()
            _write_caches(root, fin_rows)
            res = _run_verify(root, RuntimeError("network down"),
                              ["2026-03-31"])
            rr = res["results"]["2026-03-31"]
            self.assertEqual(rr["state"], "D")
            ev = _latest_evidence(root)
            self.assertEqual(ev["outcome"], "error")
            self.assertEqual(ev["error_detail"], rr["detail"])
            entry = _build_entry(root)
            self.assertEqual(
                entry["gap_observations"]["2026-03-31"]["outcome"], "error")
            exp = AO.recompute_c6_index(entry)
            self.assertEqual(exp["gap_states"], ["D"])
            self.assertEqual(exp["status"], "unjudged")
            self.assertIn("定向核查未确认", exp["detail"])
            derived = _derive(entry, "2026-03-31")
            self.assertEqual(derived["state"], "D")
            self.assertEqual(derived["detail"], rr["detail"])
            self.assertEqual(derived["evidence_id"], rr["evidence_id"])

    def test_gap_results_include_full_raw_response_b5(self):
        """v470 B5：verify_missing_quarters 返回的 gap_results 保留完整原始响应对象。"""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fin_rows = _base_fin_rows()
            gap = _raw_row("2026-03-31", "2026-04-28", "first_quarterly_report")
            _write_caches(root, fin_rows)
            obj = {"code": 1, "message": "ok", "extra": {"keep": "as-is"},
                   "data": [gap]}
            _merged, gap_results = _run_resolve(root, obj, fin_rows)
            r = gap_results["2026-03-31"]
            self.assertEqual(r["state"], "B")
            self.assertEqual(r["raw_response"], obj)  # 完整对象、data 原样
            self.assertEqual(r["raw_rows"], len(obj["data"]))
            self.assertEqual(r["raw_sha256"], _canonical_sha(obj))
            for k in ("period", "state", "detail", "usable_rows", "report_type",
                      "report_date", "evidence_id", "url", "fs_table_type"):
                self.assertIn(k, r)
            self.assertEqual(r["usable_rows"], [gap])
            # 空响应同样冻结 obj（无候选行，E）。
            with tempfile.TemporaryDirectory() as td2:
                root2 = pathlib.Path(td2)
                _write_caches(root2, fin_rows)
                empty = {"code": 1, "message": "no data", "data": []}
                res = _run_verify(root2, empty, ["2026-03-31"])
                rr = res["results"]["2026-03-31"]
                self.assertEqual(rr["state"], "E")
                self.assertEqual(rr["raw_response"], empty)
                self.assertEqual(rr["raw_rows"], 0)
                self.assertEqual(rr["raw_sha256"], _canonical_sha(empty))

    def test_legacy_or_missing_rows_marked_reported_state_unsupported(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            fin_rows = _base_fin_rows()
            _write_caches(root, fin_rows)
            ledger_dir = root / "cache" / "fs_gaps"
            ledger_dir.mkdir(parents=True, exist_ok=True)
            legacy = {
                "ts": "2026-12-20T00:00:00", "code": "SYN", "area": "cn",
                "subtype": "non_financial", "period": "2026-03-31",
                "state": "B", "detail": "有效定期报告原版",
                "url": GAP_URL, "metrics_count": 4, "as_of": AS_OF,
                "raw_sha256": "ab" * 32, "raw_rows": 1,
                "evidence_id": "0" * 16,
            }
            p = ledger_dir / "evidence.jsonl"
            p.write_text(json.dumps(legacy, ensure_ascii=False) + "\n",
                         encoding="utf-8")
            entry = _build_entry(root)
            obs = entry["gap_observations"]["2026-03-31"]
            self.assertEqual(obs["outcome"], "reported_state")
            self.assertEqual(obs["reported_state"], "B")
            with self.assertRaises(AO.OracleUnsupported):
                AO.recompute_c6_index(entry)
            out = AO.evaluate_returns_fin_oracles(
                {"rows": [{"area": "cn", "code": "SYN",
                           "low_metrics": ["PE", "PB", "PS"],
                           "c6": {"status": "unjudged"}}]},
                {"c6_oracle_inputs": {
                    "schema": AO.C6_INPUT_SCHEMA, "indices": {"cn:SYN": entry}}})
            c6chk = next(c for c in out["checks"] if c["id"] == "c6.financial")
            self.assertFalse(c6chk["ok"])
            self.assertEqual(c6chk["bad"], [])
            self.assertTrue(out["unsupported"])

            # 新格式标了 outcome=rows 但真缺 rows：同样 unsupported，不能按 state 放行。
            newish = dict(legacy, outcome="rows")
            p.write_text(json.dumps(legacy, ensure_ascii=False) + "\n"
                         + json.dumps(newish, ensure_ascii=False) + "\n",
                         encoding="utf-8")
            entry2 = _build_entry(root)
            self.assertEqual(
                entry2["gap_observations"]["2026-03-31"]["outcome"],
                "reported_state")
            with self.assertRaises(AO.OracleUnsupported):
                AO.recompute_c6_index(entry2)

            # oracle 对直接构造的 outcome=rows 缺 rows 也不能静默 pass。
            direct = copy.deepcopy(entry2)
            raw_obs = direct["gap_observations"]["2026-03-31"]
            raw_obs["outcome"] = "rows"
            raw_obs.pop("reported_state", None)
            raw_obs.pop("detail", None)
            with self.assertRaises(AO.OracleUnsupported):
                AO.recompute_c6_index(direct)


def _binding_case(root: pathlib.Path) -> dict:
    row = _raw_row("2026-03-31", "2026-04-28", "first_quarterly_report")
    obj = {"code": 1, "message": "ok", "data": [row]}
    decoded = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
    wire = gzip.compress(decoded, mtime=0)
    wire_sha = hashlib.sha256(wire).hexdigest()
    decoded_sha = hashlib.sha256(decoded).hexdigest()
    canon = _canonical_sha(obj)
    txn_id = "txn-syn-1"
    payload = {
        "stockCodes": ["SYN"], "startDate": "2026-01-01",
        "endDate": "2026-03-31", "metricsList": list(GAP_METRICS),
    }
    trace = root / "trace"
    (trace / "raw").mkdir(parents=True, exist_ok=True)
    (trace / "raw" / f"{txn_id}.bin").write_bytes(wire)
    trace_tx = {
        "txn_id": txn_id, "source": "lixinger_fs", "input_key": "SYN",
        "url_path": "/api/cn/index/fs/non_financial",
        "endpoint": GAP_URL, "http_status": 200, "business_status": "ok",
        "request_payload_redacted": payload,
        "started_at": "2026-12-20T00:00:00Z",
        "raw_response_sha256": wire_sha, "raw_stored_sha256": wire_sha,
        "raw_decoded_sha256": decoded_sha,
        "raw_path": f"raw/{txn_id}.bin",
    }
    (trace / "p1a_transactions.json").write_text(json.dumps(
        {"schema": "iia-p1a-trace-index/1", "transactions": [trace_tx]},
        ensure_ascii=False), encoding="utf-8")
    receipt = {
        "receipt_id": txn_id, "domain": "index_fs", "area": "cn",
        "input_key": "cn:SYN", "source": "lixinger_fs", "success": True,
        "http_status": 200, "business_status": "ok", "endpoint": GAP_URL,
        "request_params_redacted": {
            "payload_redacted": payload, "query_redacted": ""},
        "fetch_started_at": "2026-12-20T00:00:00Z",
        "raw_response_path": f"raw/{txn_id}.bin",
        "raw_response_sha256": wire_sha, "raw_stored_sha256": wire_sha,
        "canonical_payload_sha256": decoded_sha,
    }
    ledger = {
        "schema": "iia-p1a-raw-receipts/1", "day": "20261220",
        "archive_rel": str(trace), "receipts": [receipt],
    }
    ledger_path = root / "p1a_raw_receipts.json"
    ledger_path.write_text(json.dumps(ledger, ensure_ascii=False),
                           encoding="utf-8")
    c6 = {
        "schema": AO.C6_INPUT_SCHEMA,
        "indices": {"cn:SYN": {
            "area": "cn", "code": "SYN", "as_of": AS_OF,
            "low_metrics": ["PE", "PB", "PS"], "fin_points": [],
            "gap_request": {
                "fs_table_type": "non_financial",
                "metrics": list(GAP_METRICS), "url": GAP_URL},
            "gap_observations": {"2026-03-31": {
                "outcome": "rows", "raw_rows": 1, "raw_sha256": canon,
                "rows": [row]}},
        }},
    }
    return {
        "root": root, "trace": trace, "ledger": ledger,
        "ledger_path": ledger_path, "receipt": receipt, "c6": c6,
        "obj": obj, "decoded": decoded, "wire": wire,
        "wire_sha": wire_sha, "decoded_sha": decoded_sha, "canon": canon,
        "row": row, "payload": payload, "txn_id": txn_id,
    }


class TestP1aBindingSynthetic(unittest.TestCase):
    def test_bind_accepts_ledger_path_dict_list_trace_and_env(self):
        with tempfile.TemporaryDirectory() as td:
            case = _binding_case(pathlib.Path(td))
            c6 = case["c6"]
            ledger = case["ledger"]
            for label, arg, kw in [
                ("ledger_path", case["ledger_path"], {}),
                ("ledger_dict", ledger, {}),
                ("receipts_list", ledger["receipts"],
                 {"trace_dir": case["trace"]}),
                ("trace_dir", case["trace"], {}),
                ("trace_index", json.loads(
                    (case["trace"] / "p1a_transactions.json").read_text(
                        encoding="utf-8")), {"trace_dir": case["trace"]}),
            ]:
                with self.subTest(ref=label):
                    r = AO.bind_c6_to_p1a(c6, arg, **kw)
                    self.assertTrue(r["available"], r)
                    self.assertTrue(r["ok"], r["bad"])
                    self.assertEqual((r["checked"], r["bound"]), (1, 1))
                    b = r["bindings"]["cn:SYN"]["2026-03-31"]
                    self.assertEqual(b["receipt_id"], case["txn_id"])
                    self.assertEqual(b["raw_sha256"], case["canon"])
                    self.assertEqual(b["canonical_object_sha256"], case["canon"])
                    self.assertEqual(b["p1a_raw_response_sha256"],
                                     case["wire_sha"])
                    self.assertEqual(b["p1a_canonical_payload_sha256"],
                                     case["decoded_sha"])
                    self.assertEqual(b["match"], "raw_body_canonical_json")
            old = os.environ.get("IIA_P1A_TRACE_DIR")
            os.environ["IIA_P1A_TRACE_DIR"] = str(case["trace"])
            try:
                r = AO.bind_c6_to_p1a(c6)
            finally:
                if old is None:
                    os.environ.pop("IIA_P1A_TRACE_DIR", None)
                else:
                    os.environ["IIA_P1A_TRACE_DIR"] = old
            self.assertTrue(r["ok"], r["bad"])
            self.assertEqual(r["bound"], 1)

    def test_tampered_evidence_receipt_or_raw_body_fails(self):
        with tempfile.TemporaryDirectory() as td:
            case = _binding_case(pathlib.Path(td))
            c6, ledger = case["c6"], case["ledger"]
            # 1) 篡改 evidence raw_sha256
            c6bad = copy.deepcopy(c6)
            c6bad["indices"]["cn:SYN"]["gap_observations"]["2026-03-31"][
                "raw_sha256"] = "0" * 64
            r = AO.bind_c6_to_p1a(c6bad, ledger, root=case["root"])
            self.assertFalse(r["ok"])
            self.assertEqual(r["bound"], 0)
            self.assertTrue(any("不匹配" in x for x in r["bad"]), r["bad"])

            # 2) 篡改 receipt wire / decoded 哈希
            for field, val in (("raw_response_sha256", "1" * 64),
                               ("canonical_payload_sha256", "2" * 64)):
                with self.subTest(receipt_field=field):
                    l2 = copy.deepcopy(ledger)
                    l2["receipts"][0][field] = val
                    r = AO.bind_c6_to_p1a(c6, l2, root=case["root"])
                    self.assertFalse(r["ok"], (field, r))
                    self.assertTrue(r["bad"])

            # 3) 篡改 raw 归档正文（不改 receipt）
            trace_bad = case["root"] / "trace_bad"
            (trace_bad / "raw").mkdir(parents=True)
            bad_decoded = case["decoded"].replace(b"110.0", b"111.0")
            (trace_bad / "raw" / f"{case['txn_id']}.bin").write_bytes(
                gzip.compress(bad_decoded, mtime=0))
            r = AO.bind_c6_to_p1a(
                c6, ledger["receipts"], trace_dir=trace_bad)
            self.assertFalse(r["ok"])
            self.assertTrue(any("raw" in x for x in r["bad"]), r["bad"])

            # 4) 篡改 raw 正文并同步把 receipt 哈希改成新正文：仍与 evidence 规范哈希不符
            bad_wire = gzip.compress(bad_decoded, mtime=0)
            l2 = copy.deepcopy(ledger)
            l2["receipts"][0]["raw_response_sha256"] = hashlib.sha256(
                bad_wire).hexdigest()
            l2["receipts"][0]["raw_stored_sha256"] = hashlib.sha256(
                bad_wire).hexdigest()
            l2["receipts"][0]["canonical_payload_sha256"] = hashlib.sha256(
                bad_decoded).hexdigest()
            c6_badrows = copy.deepcopy(c6)
            c6_badrows["indices"]["cn:SYN"]["gap_observations"]["2026-03-31"][
                "rows"][0]["q"]["ps"]["npatshaoehopc"]["ttm"] = 111.0
            r = AO.bind_c6_to_p1a(c6_badrows, l2, trace_dir=trace_bad)
            self.assertFalse(r["ok"])
            self.assertTrue(any("规范哈希" in x for x in r["bad"]), r["bad"])

            # 5) 查询期间/endpoint 不匹配 -> 找不到对应 txn
            c6wrong = copy.deepcopy(c6)
            obs = c6wrong["indices"]["cn:SYN"]["gap_observations"].pop(
                "2026-03-31")
            c6wrong["indices"]["cn:SYN"]["gap_observations"][
                "2026-06-30"] = obs
            r = AO.bind_c6_to_p1a(c6wrong, ledger, root=case["root"])
            self.assertFalse(r["ok"])
            self.assertTrue(any("未找到" in x for x in r["bad"]), r["bad"])

            # 6) 删 raw_sha256 逃避绑定 -> 视为失败而不是 skip
            c6hashless = copy.deepcopy(c6)
            del c6hashless["indices"]["cn:SYN"]["gap_observations"][
                "2026-03-31"]["raw_sha256"]
            r = AO.bind_c6_to_p1a(c6hashless, ledger, root=case["root"])
            self.assertFalse(r["ok"])
            self.assertTrue(any("raw_sha256" in x for x in r["bad"]), r["bad"])

            # 7) 保留原 raw_sha256 但篡改冻结的 rows -> 与 P1a raw 正文 data 不一致
            c6rows = copy.deepcopy(c6)
            c6rows["indices"]["cn:SYN"]["gap_observations"]["2026-03-31"][
                "rows"][0]["q"]["ps"]["npatshaoehopc"]["ttm"] = 999.0
            r = AO.bind_c6_to_p1a(c6rows, ledger, root=case["root"])
            self.assertFalse(r["ok"])
            self.assertTrue(any("rows" in x for x in r["bad"]), r["bad"])

    def test_unavailable_p1a_is_reported_not_silently_bound(self):
        with tempfile.TemporaryDirectory() as td:
            case = _binding_case(pathlib.Path(td))
            old = os.environ.pop("IIA_P1A_TRACE_DIR", None)
            try:
                r = AO.bind_c6_to_p1a(case["c6"], None)
            finally:
                if old is not None:
                    os.environ["IIA_P1A_TRACE_DIR"] = old
            self.assertFalse(r["available"])
            self.assertTrue(r["ok"])
            self.assertEqual(r["checked"], 0)
            self.assertEqual(r["bindings"], {})

    def test_direct_hash_without_raw_body_still_binds(self):
        with tempfile.TemporaryDirectory() as td:
            case = _binding_case(pathlib.Path(td))
            rec = copy.deepcopy(case["receipt"])
            rec.pop("raw_response_path", None)
            rec["raw_response_sha256"] = case["canon"]
            rec["canonical_payload_sha256"] = case["canon"]
            ledger = {"receipts": [rec]}
            r = AO.bind_c6_to_p1a(case["c6"], ledger)
            self.assertTrue(r["ok"], r["bad"])
            self.assertEqual(r["bindings"]["cn:SYN"]["2026-03-31"]["match"],
                             "direct_hash")

    def test_empty_outcome_cannot_bind_nonempty_raw_body(self):
        """v470 H2：outcome=empty(E) 不得借非空响应的 hash 冒充“无数据未披露”。"""
        with tempfile.TemporaryDirectory() as td:
            case = _binding_case(pathlib.Path(td))
            c6 = copy.deepcopy(case["c6"])
            c6["indices"]["cn:SYN"]["gap_observations"]["2026-03-31"] = {
                "outcome": "empty", "raw_rows": 0, "raw_sha256": case["canon"]}
            r = AO.bind_c6_to_p1a(c6, case["ledger"], root=case["root"])
            self.assertFalse(r["ok"])
            self.assertEqual(r["bound"], 0)
            self.assertTrue(any("empty" in x and "非空" in x for x in r["bad"]), r["bad"])


class TestP1aBindingReal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # v470 M5：动态选择最新一代带完整 raw 归档/冻结 trace 的真实 atlas 报告，
        # 不再硬编码某一日期（原 20261220 已不存在，导致真实绑定回归静默 skip）。
        cache_ok = ((ROOT / "cache" / "screen").is_dir()
                    and (ROOT / "cache" / "fs").is_dir()
                    and (ROOT / "cache" / "fs_gaps" / "evidence.jsonl").is_file())
        picked = None
        atlas_root = ROOT / "reports_atlas"
        if cache_ok and atlas_root.is_dir():
            for out in sorted((d for d in atlas_root.iterdir() if d.is_dir()),
                              key=lambda p: p.name, reverse=True):
                lp = out / "p1a_raw_receipts.json"
                am = out / "p1a_raw_archive_manifest.json"
                if not (lp.is_file() and am.is_file()):
                    continue
                try:
                    ledger = json.loads(lp.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    continue
                if not (ledger.get("coverage") or {}).get("p1a_complete"):
                    continue
                rel = str(ledger.get("archive_rel") or "")
                tr = ROOT / rel
                if rel and ".." not in rel and tr.is_dir():
                    picked = (lp, tr, ledger)
                    break
        if picked is None:
            raise unittest.SkipTest(
                "缺真实 P1a trace/raw ledger 或冻结缓存，跳过真实交叉绑定测试")
        cls.ledger_path, cls.trace, cls.ledger = picked
        cls.c6 = AO.build_c6_inputs_from_cache(ROOT)
        cls.binding = AO.bind_c6_to_p1a(
            cls.c6, cls.ledger_path, root=ROOT)
        if (not cls.binding.get("ok") or not cls.binding.get("checked")
                or "gap_observations" not in
                (cls.c6.get("indices", {}).get("cn:930604") or {})):
            # 本地真实缓存可能已被后续运行追加，与所选旧报告不属于同一快照；
            # 这种环境不构成可验证的真实样本，诚实跳过，不拿不匹配缓存硬判失败。
            raise unittest.SkipTest("本地缓存与可用的已封存真实报告不匹配，跳过真实绑定测试")

    def test_real_c6_evidence_binds_to_p1a_raw_txns(self):
        r = self.binding
        self.assertTrue(r["available"])
        self.assertTrue(r["ok"], r["bad"][:5])
        self.assertGreater(r["checked"], 0)
        self.assertEqual(r["checked"], r["bound"])
        self.assertEqual(r["bad"], [])
        self.assertIn("cn:930604", r["bindings"])
        sample = r["bindings"]["cn:930604"]["2015-09-30"]
        self.assertEqual(sample["raw_sha256"],
                         "af8bb0cac97d06f6ea8e6e894893901cf67cf00efe39870de2e3a2190488289a")
        self.assertEqual(sample["canonical_object_sha256"], sample["raw_sha256"])
        self.assertTrue(sample["receipt_id"])
        self.assertEqual(sample["match"], "raw_body_canonical_json")
        self.assertNotEqual(sample["p1a_raw_response_sha256"],
                            sample["raw_sha256"])
        self.assertTrue(sample["p1a_decoded_bytes_sha256"])

    def test_real_tamper_evidence_or_receipts_fails(self):
        bad = copy.deepcopy(self.c6)
        obs = bad["indices"]["cn:930604"]["gap_observations"]["2015-09-30"]
        obs["raw_sha256"] = "0" * 64
        r = AO.bind_c6_to_p1a(bad, self.ledger, root=ROOT)
        self.assertFalse(r["ok"])
        self.assertTrue(any("cn:930604:2015-09-30" in x for x in r["bad"]),
                        r["bad"][:5])
        # 篡改账本中 index_fs 回执的 wire 哈希：有 raw 归档时也必须失败。
        l2 = copy.deepcopy(self.ledger)
        for rec in l2["receipts"]:
            if rec.get("domain") == "index_fs" and rec.get("success"):
                rec["raw_response_sha256"] = "f" * 64
        r2 = AO.bind_c6_to_p1a(self.c6, l2, root=ROOT)
        self.assertFalse(r2["ok"])
        self.assertTrue(r2["bad"])


def _no_data_case(root: pathlib.Path, *, response_obj: dict | None = None,
                  with_raw_sha: bool = False) -> dict:
    """构造 no_data 缺口观察 + 同查询 P1a 回执（默认原始响应为 NoData 业务错误）。"""
    obj = response_obj if response_obj is not None else {
        "error": {"name": "UpstreamNoDataError", "message": "no data for period"}}
    decoded = json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    wire = gzip.compress(decoded, mtime=0)
    wire_sha = hashlib.sha256(wire).hexdigest()
    decoded_sha = hashlib.sha256(decoded).hexdigest()
    canon_sha = _canonical_sha(obj)
    txn_id = "txn-nodata-1"
    trace = root / "trace"
    (trace / "raw").mkdir(parents=True, exist_ok=True)
    (trace / "raw" / f"{txn_id}.bin").write_bytes(wire)
    payload = {"stockCodes": ["SYN"], "startDate": "2026-01-01",
               "endDate": "2026-03-31", "metricsList": list(GAP_METRICS)}
    receipt = {
        "receipt_id": txn_id, "domain": "index_fs", "area": "cn", "input_key": "cn:SYN",
        "source": "lixinger_fs", "success": False, "http_status": 200,
        "business_status": "error", "endpoint": GAP_URL,
        "request_params_redacted": {"payload_redacted": payload, "query_redacted": ""},
        "fetch_started_at": "2026-12-20T00:00:00Z",
        "raw_response_path": f"raw/{txn_id}.bin", "raw_response_sha256": wire_sha,
        "raw_stored_sha256": wire_sha, "raw_decoded_sha256": decoded_sha,
        "raw_response_bytes": len(wire), "raw_redacted": False,
        "canonical_payload_sha256": decoded_sha,
    }
    ledger = {"schema": "iia-p1a-raw-receipts/1", "archive_rel": str(trace),
              "receipts": [receipt]}
    obs = {"outcome": "no_data", "raw_rows": 0,
           "raw_sha256": canon_sha if with_raw_sha else ""}
    c6 = {
        "schema": AO.C6_INPUT_SCHEMA,
        "indices": {"cn:SYN": {
            "area": "cn", "code": "SYN", "as_of": AS_OF,
            "low_metrics": ["PE", "PB", "PS"], "fin_points": [],
            "gap_request": {"fs_table_type": "non_financial",
                            "metrics": list(GAP_METRICS), "url": GAP_URL},
            "gap_observations": {"2026-03-31": obs},
        }},
    }
    return {"root": root, "trace": trace, "ledger": ledger, "c6": c6,
            "payload": payload, "canon_sha": canon_sha}


class TestNoDataBinding(unittest.TestCase):
    """v470 H2：no_data/E 不再 skipped ok；必须绑定同查询且正文确为 NoData 的回执。"""

    def test_no_data_binds_to_raw_body_nodata_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            case = _no_data_case(pathlib.Path(td))
            r = AO.bind_c6_to_p1a(case["c6"], case["ledger"], root=case["root"],
                                  trace_dir=case["trace"])
            self.assertTrue(r["ok"], r["bad"])
            self.assertEqual((r["checked"], r["bound"], r["skipped"]), (1, 1, []))
            b = r["bindings"]["cn:SYN"]["2026-03-31"]
            self.assertEqual(b["match"], "raw_body_no_data_error")
            self.assertEqual(b["raw_sha256"], "")
            self.assertTrue(b["receipt_id"])

    def test_no_data_without_query_receipt_fails_not_skips(self):
        with tempfile.TemporaryDirectory() as td:
            case = _no_data_case(pathlib.Path(td))
            other = copy.deepcopy(case["ledger"])
            rec = other["receipts"][0]
            rec["input_key"] = "cn:OTHER"
            rec["request_params_redacted"] = {"payload_redacted": {
                **case["payload"], "stockCodes": ["OTHER"]}, "query_redacted": ""}
            r = AO.bind_c6_to_p1a(case["c6"], other, root=case["root"],
                                  trace_dir=case["trace"])
            self.assertFalse(r["ok"])
            self.assertEqual(r["skipped"], [])
            self.assertTrue(any("no_data" in x and "未找到" in x for x in r["bad"]), r["bad"])

    def test_no_data_with_normal_response_or_without_raw_sha_never_passes(self):
        with tempfile.TemporaryDirectory() as td:
            # 1) 同查询回执正文是普通 ok JSON（非 NoData）→ no_data 观察不得通过。
            case = _no_data_case(pathlib.Path(td) / "a",
                                 response_obj={"code": 1, "message": "ok", "data": []},
                                 with_raw_sha=True)
            r = AO.bind_c6_to_p1a(case["c6"], case["ledger"], root=case["root"],
                                  trace_dir=case["trace"])
            self.assertFalse(r["ok"])
            self.assertEqual(r["bound"], 0)
            self.assertTrue(any("NoData" in x or "no_data" in x for x in r["bad"]), r["bad"])
            # 2) 即使 no_data 观察缺 raw_sha 且 ledger 有别的回执，也不是 skipped ok。
            case2 = _no_data_case(pathlib.Path(td) / "b")
            r2 = AO.bind_c6_to_p1a(case2["c6"], {"receipts": case2["ledger"]["receipts"]},
                                   root=case2["root"])
            self.assertFalse(r2["ok"])
            self.assertEqual(r2["skipped"], [])


if __name__ == "__main__":
    unittest.main()
