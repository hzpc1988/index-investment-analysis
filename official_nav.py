# -*- coding: utf-8 -*-
"""基金管理人官网官方单位净值来源（可复用官方证据 + 可选实时官方接口）。

数据边界（最终统一口径）：
* 官方单位净值只认基金管理人官网/官方接口/官方产品页/官方 PCF；托管人官网作为
  可选官方源，**只有真实查到对应日期值才使用**（本模块不伪造托管人观测）。
* 东方财富、同花顺、理杏仁等第三方只作交叉核对，不能冒充官方来源。
* 官方快照保存在 ``official_evidence/etf_20261224/``，由 ``manifest.json`` 记录
  原始 URL、抓取时间、字节数与 sha256；离线可复算、可核验。
* 本模块返回 ≤ target_date 的最新一条官方净值，并保留真实日期与来源；不会把
  PCF 公告日期当作净值日期（华安 PCF 内容日期 D-1 才是净值日期）。

对外主函数：``fetch_official_nav(code, target_date)``。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import re
import urllib.request
from typing import Any

BASE = pathlib.Path(__file__).resolve().parent
EV_DIR = BASE / "official_evidence" / "etf_20261224"
MANIFEST_PATH = EV_DIR / "manifest.json"
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36")
_LIVE_CACHE: dict[tuple[str, str], dict[str, Any]] = {}

#: 托管人官网官方净值适配器登记处：仅为可选补充来源，不要求取得，不因缺它阻塞或标缺失。
#: 只有经过原始响应核验且真实取得的托管人来源才能登记；没有核验值就保持为空。
_CUSTODIAN_ADAPTERS: dict[str, Any] = {}


def clear_cache() -> None:
    _LIVE_CACHE.clear()


def _manifest() -> dict[str, Any]:
    try:
        obj = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _iso(text: Any) -> str | None:
    s = str(text or "").strip()
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    try:
        return dt.date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        return None


def _num(v: Any) -> str | None:
    s = str(v if v is not None else "").strip().replace(",", "")
    try:
        from decimal import Decimal
        d = Decimal(s)
        if not d.is_finite() or d <= 0:
            return None
    except Exception:  # noqa: BLE001
        return None
    return s


# ---------------------------------------------------------------- parsers
def _parse_gfund_json(raw: bytes) -> list[dict[str, str]]:
    obj = json.loads(raw.decode("utf-8-sig"))
    rows = obj.get("data") if isinstance(obj, dict) else None
    out: list[dict[str, str]] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        d = _iso(r.get("NAVDATE"))
        v = _num(r.get("NAVUNIT"))
        if d and v:
            out.append({"date": d, "value": v})
    return out


def _parse_99fund_xml(raw: bytes) -> list[dict[str, str]]:
    text = raw.decode("gbk", "replace")
    dm = re.search(r"<date>(.*?)</date>", text, re.S)
    # 官方 XML 第一组 <value> 为单位净值，第二组为累计净值。
    vm = re.search(r"<value[^>]*>(.*?)</value>", text, re.S)
    if not dm or not vm:
        return []
    dates = [x.strip() for x in dm.group(1).split(",")]
    # 官方 XML 用竖线把单位净值数组与累计净值数组拼在同一个 <value> 里。
    unit_part = vm.group(1).split("|", 1)[0]
    vals = [x.strip() for x in unit_part.split(",")]
    # 个别响应把两个数组拆成两个 <value> 节点；优先取第一个节点的单位净值。
    if len(vals) < len(dates):
        blocks = re.findall(r"<value[^>]*>(.*?)</value>", text, re.S)
        if blocks:
            vals = [x.strip() for x in blocks[0].split("|", 1)[0].split(",")]
    out: list[dict[str, str]] = []
    for d, v in zip(dates, vals):
        di, vv = _iso(d), _num(v)
        if di and vv:
            out.append({"date": di, "value": vv})
    return out


def _parse_thfund_page(raw: bytes) -> list[dict[str, str]]:
    text = raw.decode("utf-8", "replace")
    out: list[dict[str, str]] = []
    for m in re.finditer(
            r"<tr[^>]*>\s*<td[^>]*>\s*(\d{4}-\d{2}-\d{2})\s*</td>\s*"
            r"<td[^>]*>\s*([0-9]+\.[0-9]+)\s*</td>", text, re.S):
        d, v = _iso(m.group(1)), _num(m.group(2))
        if d and v:
            out.append({"date": d, "value": v})
    return out


def _parse_huaan_pcf(raw: bytes) -> list[dict[str, str]]:
    """华安 PCF：``YYYYMMDD 信息内容`` 里的份额净值归属该内容日（非公告日）。"""
    text = raw.decode("gbk", "replace")
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"\s+", " ", text)
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for m in re.finditer(r"(\d{8})\s*信息内容", text):
        d = _iso(m.group(1))
        if not d or d in seen:
            continue
        tail = text[m.end():m.end() + 4000]
        mm = re.search(
            r"基金份额净值\s*\(?\s*单位\s*[:：]\s*元\s*\)?[^0-9\-]{0,80}?([0-9]+\.[0-9]+)",
            tail)
        v = _num(mm.group(1)) if mm else None
        if v:
            seen.add(d)
            out.append({"date": d, "value": v})
    return out


def _parse_archived(entry: dict[str, Any], raw: bytes) -> list[dict[str, str]]:
    name = str(entry.get("file") or "")
    kind = str(entry.get("kind") or "")
    try:
        if "gfund_nav_api" in name:
            return _parse_gfund_json(raw)
        if "99fund_nav_api" in name:
            return _parse_99fund_xml(raw)
        if "thfund_page" in name:
            return _parse_thfund_page(raw)
        if "thfund_official_nav_rows" in name:
            obj = json.loads(raw.decode("utf-8-sig"))
            out: list[dict[str, str]] = []
            for r in obj.get("rows") or []:
                if not isinstance(r, dict):
                    continue
                d, v = _iso(r.get("date")), _num(r.get("value"))
                if d and v:
                    out.append({"date": d, "value": v})
            return out
        if "huaan_pcf_querydate" in name:
            return _parse_huaan_pcf(raw)
    except Exception:  # noqa: BLE001 - 单份坏快照不冒充官方值
        return []
    return []


# ---------------------------------------------------------------- live fetchers
def _http_get(url: str, *, timeout: int = 8, referer: str | None = None) -> bytes:
    headers = {"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _live_gfund(code: str, target: dt.date) -> list[dict[str, str]]:
    start = (target - dt.timedelta(days=8)).strftime("%Y%m%d")
    end = target.strftime("%Y%m%d")
    url = ("https://www.gffunds.com.cn/apistore/JsonService?service=MarketPerformance&method=NAV"
           f"&op=queryNAVByFundcode&fundcode={code}&startdate={start}&enddate={end}"
           "&curpage=1&orderby=NAVDATE_DESC&pagelines=30")
    return _parse_gfund_json(_http_get(url))


def _live_99fund(code: str, target: dt.date) -> list[dict[str, str]]:
    url = ("https://www.99fund.com/cgi-bin/fundproduct/FundProductAction?"
           f"function=AjaxFundNav&fundid={code}")
    return _parse_99fund_xml(_http_get(url))


def _live_thfund(code: str, target: dt.date) -> list[dict[str, str]]:
    return _parse_thfund_page(_http_get(f"https://www.thfund.com.cn/fundinfo/{code}/"))


def _live_huaan(code: str, target: dt.date) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for delta in (1, 2, 3, 4, 0):
        q = (target + dt.timedelta(days=delta)).isoformat()
        try:
            raw = _http_get(f"https://www.huaan.com.cn/etf/{code}/sgshqd.jsp?querydate={q}")
        except Exception:  # noqa: BLE001
            continue
        out.extend(_parse_huaan_pcf(raw))
        if any(x["date"] == target.isoformat() for x in out):
            break
    return out


_LIVE_FETCHERS = {
    "159936": ("广发基金", _live_gfund),
    "159839": ("汇添富基金", _live_99fund),
    "159859": ("天弘基金", _live_thfund),
    "159508": ("华安基金", _live_huaan),
}
_MANAGER_NAMES = {"159936": "广发基金", "159839": "汇添富基金", "159859": "天弘基金", "159508": "华安基金"}


def custodian_status(code: str, target_date: Any) -> dict[str, Any]:
    """托管人官网来源状态：可选补充源，不要求取得；已有真实核验值才返回可用值。"""
    if code in _CUSTODIAN_ADAPTERS:
        try:
            got = _CUSTODIAN_ADAPTERS[code](code, _iso(target_date) or str(target_date)[:10])
            if got:
                return got
        except Exception as exc:  # noqa: BLE001
            return {"state": "optional_error", "optional": True,
                    "reason": f"托管人官网可选适配器异常：{type(exc).__name__}",
                    "code": code,
                    "target_date": _iso(target_date) or str(target_date)[:10]}
    return {
        "state": "optional_not_required",
        "optional": True,
        "reason": "托管人官网为可选补充来源，不要求取得",
        "code": code,
        "target_date": _iso(target_date) or str(target_date)[:10],
    }


def _candidate_from(obs: list[dict[str, str]], target_iso: str) -> dict[str, str] | None:
    usable = [x for x in obs if x.get("date") and x["date"] <= target_iso and x.get("value")]
    if not usable:
        return None
    return max(usable, key=lambda x: x["date"])


def fetch_official_nav(code: str, target_date: Any, *, live: bool = True,
                       timeout: int = 8) -> dict[str, Any]:
    """返回管理人官网官方单位净值（≤ target 的最新日期）及来源状态。

    先尝试官方实时接口（失败/未达目标日再读仓内官方快照）；两者都是官方原始来源
    的观测，分别用 ``access=live|archived_official_snapshot`` 标明。绝不从第三方
    取数，也绝不把更晚日期值或旧日期冒充目标日。
    """
    code_s = str(code or "").strip()
    target_iso = _iso(target_date) or str(target_date or "")[:10]
    try:
        target = dt.date.fromisoformat(target_iso)
    except ValueError:
        target = None
    base: dict[str, Any] = {
        "code": code_s, "target_date": target_iso, "ok": False, "date": None, "value": None,
        "source": "manager_official", "access": None, "manager": _MANAGER_NAMES.get(code_s, ""),
        "source_url": None, "evidence_file": None, "evidence_sha256": None,
        "observations": [], "errors": [],
        "custodian": custodian_status(code_s, target_iso),
    }
    if target is None or code_s not in _MANAGER_NAMES:
        # 未登记管理人官网适配器的代码不是“请求失败”，只是本轮无官方管理人来源；
        # 不把这类未覆盖写成 error，避免在报告缺项原因中制造虚假失败。
        base["unsupported"] = True
        base["note"] = "该代码未登记可核实的管理人官网净值来源"
        return base
    cache_key = (code_s, target_iso)
    if cache_key in _LIVE_CACHE:
        return json.loads(json.dumps(_LIVE_CACHE[cache_key], ensure_ascii=False))

    observations: list[dict[str, Any]] = []
    errors: list[str] = []
    live_ok = False
    if live and code_s in _LIVE_FETCHERS:
        _manager, fetcher = _LIVE_FETCHERS[code_s]
        try:
            got = fetcher(code_s, target)
            if got:
                for x in got:
                    if str(x.get("date") or "") <= target_iso:
                        observations.append({
                            "code": code_s, "date": x["date"], "value": x["value"],
                            "manager": _MANAGER_NAMES[code_s], "access": "live",
                            "source": "manager_official", "source_url": base["source_url"],
                            "evidence_file": None, "evidence_sha256": None,
                        })
                live_ok = bool(observations)
            else:
                errors.append("官方实时接口无 ≤目标日的记录")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"官方实时接口失败：{type(exc).__name__}")

    # 官方归档快照：可复用官方原始响应，不依赖本轮网络是否可达。
    try:
        man = _manifest()
        for ent in man.get("files") or []:
            if not isinstance(ent, dict) or str(ent.get("code") or "") != code_s:
                continue
            kind = str(ent.get("kind") or "")
            if kind not in ("manager_nav_api", "manager_product_page", "manager_pcf",
                            "manager_nav_extract"):
                continue
            p = EV_DIR / str(ent.get("file") or "")
            try:
                raw = p.read_bytes()
            except OSError:
                errors.append(f"官方快照缺失：{ent.get('file')}")
                continue
            if ent.get("sha256") and _sha256(raw) != ent.get("sha256"):
                errors.append(f"官方快照 sha256 不一致：{ent.get('file')}")
                continue
            for x in _parse_archived(ent, raw):
                if str(x.get("date") or "") <= target_iso:
                    observations.append({
                        "code": code_s, "date": x["date"], "value": x["value"],
                        "manager": ent.get("manager") or _MANAGER_NAMES[code_s],
                        "access": "archived_official_snapshot", "source": "manager_official",
                        "source_url": ent.get("source_url"),
                        "evidence_file": "official_evidence/etf_20261224/" + str(ent.get("file") or ""),
                        "evidence_sha256": ent.get("sha256"),
                        "fetched_at": ent.get("fetched_at"),
                    })
    except Exception as exc:  # noqa: BLE001
        errors.append(f"读取官方快照失败：{type(exc).__name__}")

    # 去重：同一日期优先 live，其次归档；value 不同则保留 live 并记冲突（不静默混合）。
    by_date: dict[str, dict[str, Any]] = {}
    for x in observations:
        d = x["date"]
        if d not in by_date:
            by_date[d] = x
            continue
        prev = by_date[d]
        if prev.get("value") != x.get("value"):
            errors.append(f"官方来源同日期值不一致：{d} {prev.get('value')} vs {x.get('value')}")
            if x.get("access") == "live" and prev.get("access") != "live":
                by_date[d] = x
        elif x.get("access") == "live" and prev.get("access") != "live":
            by_date[d] = x
    base["observations"] = sorted(by_date.values(), key=lambda x: x["date"])
    best = _candidate_from(base["observations"], target_iso)
    if best is not None:
        base.update({
            "ok": True, "date": best["date"], "value": best["value"],
            "access": best.get("access"), "manager": best.get("manager") or base["manager"],
            "source_url": best.get("source_url"),
            "evidence_file": best.get("evidence_file"),
            "evidence_sha256": best.get("evidence_sha256"),
        })
    else:
        errors.append("官方来源未返回 ≤目标日的有效单位净值")
    base["errors"] = errors
    if live_ok:
        # 保留“实时可用”信号，便于报告区分本轮联网与归档复用。
        base["live_available"] = True
    _LIVE_CACHE[cache_key] = json.loads(json.dumps(base, ensure_ascii=False))
    return base
