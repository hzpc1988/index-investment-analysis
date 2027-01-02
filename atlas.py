# -*- coding: utf-8 -*-
"""统一入口：功能一（估值分布）+ 功能二（选指）。

所有触发词都走同一入口：先跑全市场筛选，再跑全指数估值分布，
最后生成一个合并页面 reports_atlas/<日期>/估值分布与选指报告_<日期>.html（两个页签）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import build_id
import report_identity
import hashlib
import html
import json
import os
import pathlib
import re
import sys
import time

BASE = pathlib.Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from triggers import ALL as TRIGGERS

import hk_official_calendar as hk_official

# v471: targets used by the most recent _main_impl attempt, for automatic
# previous-trading-day fallback when the newest day is not fully updated.
_LAST_ATTEMPT_TARGETS: dict[str, dt.date] = {}
_AUTO_ATTEMPT_TRACE_DIR: pathlib.Path | None = None


def _parse(argv: list[str] | None) -> tuple[str, pathlib.Path, int, bool, str]:
    raw = list(sys.argv[1:] if argv is None else argv)
    trigger = raw[0] if raw and raw[0] in TRIGGERS else "选指"
    if raw and raw[0] in TRIGGERS:
        raw = raw[1:]
    ap = argparse.ArgumentParser(description="功能一+功能二统一入口")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default="")
    ap.add_argument("--refresh", action="store_true", help="强制重算，不使用数据指纹快路径")
    ap.add_argument("--data-end", default="", metavar="YYYY-MM-DD",
                    help="显式确认的数据截止日（历史快照/收盘后数据源尚未更新时使用；不接受未来日）")
    ns = ap.parse_args(raw)
    out = pathlib.Path(ns.out or (BASE / "reports_atlas" / f"{dt.date.today():%Y%m%d}"))
    data_end = str(ns.data_end or "").strip()
    if data_end:
        try:
            _de = dt.date.fromisoformat(data_end)
        except ValueError as _exc:
            raise SystemExit(f"--data-end 非法日期：{data_end}（需 YYYY-MM-DD）") from _exc
        if _de > dt.date.today():
            raise SystemExit(f"--data-end 不得晚于今天：{data_end}")
        data_end = _de.isoformat()
    return trigger, out, ns.workers, ns.refresh, data_end


def _cache_fingerprint() -> str:
    """数据快照指纹：主缓存按路径/大小/mtime；ETF 指标缓存按有效数据体+TTL 状态。"""
    h = hashlib.sha256()
    roots = [BASE / "cache" / "fundamental", BASE / "cache" / "raw_fundamental",
             BASE / "cache" / "tracking", BASE / "cache" / "fs",
             BASE / "cache" / "etf", BASE / "cache" / "constituents",
             BASE / "cache" / "universe"]
    for root in roots:
        if not root.exists():
            continue
        for f in sorted(root.rglob("*")):
            if not f.is_file() or f.suffix in (".tmp", ".pyc"):
                continue
            st = f.stat()
            h.update((f.relative_to(BASE).as_posix() + "|" +
                      str(st.st_size) + "|" + str(st.st_mtime_ns)).encode())
    # M-04/低15：ETF 主指标缓存只认当前版本目录（etf_data.CACHE.name），旧版本孤儿隔离。
    # 以数据体（忽略 saved 时间戳噪声）与 TTL 到期状态为准，内容/TTL 变化都会失效。
    try:
        import etf_data as _etf_mod
        _etf_ver_dir = _etf_mod.CACHE.name
    except Exception:  # noqa: BLE001
        _etf_ver_dir = "v394"
    etf_root = BASE / "cache" / "etf_metrics" / _etf_ver_dir
    if etf_root.exists():
        now = dt.datetime.now()
        for f in sorted(etf_root.rglob("*")):
            if not f.is_file() or f.suffix in (".tmp", ".pyc"):
                continue
            rel = f.relative_to(BASE).as_posix()
            try:
                obj = json.loads(f.read_text(encoding="utf-8"))
                data = obj.get("data") if isinstance(obj, dict) else obj
                body = hashlib.sha256(json.dumps(
                    data, sort_keys=True, ensure_ascii=False,
                    separators=(",", ":")).encode()).hexdigest()
                saved = None
                if isinstance(obj, dict) and obj.get("saved"):
                    try:
                        saved = dt.datetime.fromisoformat(str(obj["saved"]))
                    except ValueError:
                        saved = None
                ttl = dt.timedelta(seconds=60) if "_intraday_" in f.name else dt.timedelta(hours=12)
                expired = bool(saved is None or now - saved >= ttl)
                st = f.stat()
                h.update(f"{rel}|etf|body:{body}|expired:{expired}|mtime:{st.st_mtime_ns}".encode())
            except Exception:  # noqa: BLE001
                st = f.stat()
                h.update(f"{rel}|etf|raw:{st.st_size}|{st.st_mtime_ns}".encode())
    return h.hexdigest()


def _previous_trading_day_before(area: str, base: dt.date) -> dt.date | None:
    """Calendar-correct previous trading day strictly before *base*."""
    try:
        import etf_data
        probe_day = base - dt.timedelta(days=1)
        if probe_day < dt.date(2000, 1, 1):
            return None
        d = etf_data.resolve_target_date(area, probe_day)
        return d if isinstance(d, dt.date) and d < base else None
    except Exception:  # noqa: BLE001
        return None


def _etf_metrics_expired(targets: dict | None = None) -> bool:
    """R4/低15：只看当前版本目录、当前目标日期的 ETF 指标缓存 TTL；旧版本/旧日期隔离。"""
    try:
        import etf_data as _etf_mod
        _etf_ver_dir = _etf_mod.CACHE.name
    except Exception:  # noqa: BLE001
        _etf_ver_dir = "v394"
    root = BASE / "cache" / "etf_metrics" / _etf_ver_dir
    if not root.exists():
        return False
    now = dt.datetime.now().astimezone()
    records: list[tuple[str, bool]] = []
    for f in root.rglob("*.json"):
        try:
            obj = json.loads(f.read_text(encoding="utf-8"))
            saved = dt.datetime.fromisoformat(str(obj.get("saved") or ""))
            if saved.tzinfo is None:
                saved = saved.replace(tzinfo=now.tzinfo)
        except Exception:  # noqa: BLE001
            continue
        ttl = dt.timedelta(seconds=60) if "_intraday_" in f.name else dt.timedelta(hours=12)
        as_of = f.stem.rsplit("_", 1)[-1]
        records.append((as_of, now - saved >= ttl))
    if not records:
        return False
    if targets:
        relevant = {str(v)[:10] for v in targets.values() if v}
    else:
        relevant = {max(a for a, _exp in records)}
    return any(exp for as_of, exp in records if as_of in relevant)


def _reuse_screen_rc(scr_dir: pathlib.Path) -> int | None:
    """M-03：复用分支从已校验 results.counts 重算 0/3/4（与 screen.main 同口径）。"""
    try:
        obj = json.loads((scr_dir / "results.json").read_text(encoding="utf-8"))
        counts = obj.get("counts")
        rows = obj.get("rows")
        if not isinstance(counts, dict):
            return None
        total = int(counts.get("total") or 0)
        if total <= 0:
            return None
        if "unjudged" in counts:
            unjudged = int(counts.get("unjudged") or 0)
        else:
            unjudged = max(0, total - int(counts.get("selected") or 0)
                           - int(counts.get("rejected") or 0)
                           - int(counts.get("size_unknown") or 0))
        if isinstance(rows, list) and rows and total != len(rows):
            return None
        return 3 if unjudged else 0
    except Exception:  # noqa: BLE001
        return None


def _dated_report(dir_path: pathlib.Path, prefix: str) -> pathlib.Path:
    raw = dir_path.name
    if len(raw) == 8 and raw.isdigit():
        d = f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
    else:
        d = dt.date.today().isoformat()
    return dir_path / f"{prefix}_{d}.html"


def _meta_path(out: pathlib.Path) -> pathlib.Path:
    return out / ".atlas_meta.json"


def _cache_can_reuse(out: pathlib.Path, scr_dir: pathlib.Path,
                     dist_dir: pathlib.Path, trigger: str,
                     build_id: str | None = None,
                     targets: dict | None = None,
                     identity: dict | None = None,
                     cache_fp: str | None = None) -> bool:
    """v487 语义复用：触发词只路由，不参与比较；只认封签有效 + 语义身份一致。

    不再接受 legacy 三 HTML（未封存）复用，也不在复用路径重写任何已封存文件。
    """
    import json as _json
    mf = _meta_path(out)
    if not mf.exists():
        return False
    try:
        meta = _json.loads(mf.read_text(encoding="utf-8"))
        _ = trigger  # 触发词只负责路由
        if identity is None:
            identity = report_identity.with_build_id(report_identity.build_identity(
                BASE, targets, cache_fp if cache_fp is not None else _cache_fingerprint()))
        stored_identity = meta.get("reuse_identity")
        if not isinstance(stored_identity, dict) or not report_identity.identities_match(
                stored_identity, identity):
            if os.environ.get("IIA_DEBUG_REUSE"):
                print("DBG reuse: identity mismatch", file=sys.stderr)
            return False
        _ = build_id  # build_id 是构建标签，不是复用身份（见 report_identity.identities_match）
        cur_fp = cache_fp if cache_fp is not None else _cache_fingerprint()
        if meta.get("fingerprint") != cur_fp:
            if os.environ.get("IIA_DEBUG_REUSE"):
                print("DBG reuse: fingerprint", meta.get("fingerprint"), cur_fp, file=sys.stderr)
            return False
        if _etf_metrics_expired(targets):
            if os.environ.get("IIA_DEBUG_REUSE"):
                print("DBG reuse: etf expired", file=sys.stderr)
            return False
        if not (scr_dir / "results.json").exists():
            if os.environ.get("IIA_DEBUG_REUSE"):
                print("DBG reuse: no results", file=sys.stderr)
            return False
        try:
            import report_verify
            vd = report_verify.verify_sealed_light(BASE, out, online_anchor=False)
            if os.environ.get("IIA_DEBUG_REUSE"):
                print("DBG reuse: seal", vd.get("ok"), vd.get("integrity_ok"),
                      (vd.get("errors") or [])[:4], file=sys.stderr)
            return bool(vd.get("ok") and vd.get("integrity_ok"))
        except Exception:  # noqa: BLE001
            return False
    except Exception:  # noqa: BLE001
        return False


def _targets_ok(out: pathlib.Path, targets: dict | None) -> bool:
    """报告是否已按本次各市场最新交易日（或指定历史交易日）生成。"""
    if not targets:
        return True
    try:
        meta = json.loads(_meta_path(out).read_text(encoding="utf-8"))
        known = meta.get("latest_trading_day_by_area") or {}
        if known:
            return all(str(targets.get(a)) == str(known.get(a, "")) for a in targets)
        ends = meta.get("conservative_data_end_by_area") or {}
        for area, target in targets.items():
            if str(target) > str(ends.get(area, "")):
                return False
        return True
    except Exception:
        return True


def _write_meta(out: pathlib.Path, scr_dir: pathlib.Path, dist_dir: pathlib.Path,
                trigger: str, build_id: str = "", cache_fp: str | None = None,
                target_unconfirmed: list[str] | None = None,
                reuse_identity: dict | None = None,
                focus: str | None = None) -> None:
    import json as _json
    out.mkdir(parents=True, exist_ok=True)
    counts: dict = {}
    try:
        _r = _json.loads((scr_dir / "results.json").read_text(encoding="utf-8"))
        counts = _r.get("counts") or {}
    except Exception:  # noqa: BLE001
        pass
    meta = {
        "version": (BASE / "VERSION").read_text(encoding="utf-8").strip(),
        "build_id": build_id,
        "trigger": trigger,
        **({"focus": focus} if focus is not None else {}),
        **({"reuse_identity": reuse_identity} if reuse_identity is not None else {}),
        "fingerprint": cache_fp if cache_fp is not None else _cache_fingerprint(),
        "screen": str(scr_dir),
        "distribution": str(dist_dir),
        "saved": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "counts": counts,
        "params_hash": _r.get("params_hash") if "_r" in locals() else "",
        "conservative_data_end_by_area": counts.get("conservative_data_end_by_area") or {},
        "latest_trading_day_by_area": counts.get("latest_trading_day_by_area") or {},
        "counts_by_area": counts.get("counts_by_area") or {},
        "target_unconfirmed": list(target_unconfirmed or []),
        "target_confirmed": not bool(target_unconfirmed),
    }
    try:
        _dm = json.loads((dist_dir / "number_manifest.json").read_text(encoding="utf-8"))
        meta["latest_stats_day"] = _dm.get("latest_stats_day")
        meta["stats_day_by_metric"] = _dm.get("stats_day_by_metric") or {}
        meta["stats_day_status"] = _dm.get("stats_day_status")
        meta["date_mode"] = _dm.get("date_mode") or "latest"
    except Exception:  # noqa: BLE001
        pass
    tmp = _meta_path(out).with_name(".atlas_meta.json.tmp")
    tmp.write_text(_json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_meta_path(out))


def _mark_unconfirmed_outputs(out: pathlib.Path,
                              unconfirmed: list[str]) -> None:
    """N2/N3：复用旧报告时也把本次未确认状态写入 meta/build_info（机器可读）。"""
    for name in (".atlas_meta.json", "build_info.json"):
        p = out / name
        if not p.is_file():
            continue
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            obj["target_unconfirmed"] = list(unconfirmed or [])
            obj["target_confirmed"] = not bool(unconfirmed)
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            tmp.replace(p)
        except Exception:  # noqa: BLE001
            continue


def _strip_embedded_date_line(html_text: str, kind: str) -> str:
    """内嵌到合并页时去掉子报告顶部重复日期句；独立子报告文件不改写。"""
    if kind == "screen":
        return re.sub(
            r"(<h1>\s*选指报告\s*</h1>)\s*<p\s+class=['\"]sub['\"]>[^<]*</p>",
            r"\1", html_text, count=1, flags=re.S)
    return re.sub(
        r"(<h1>\s*估值分布\s*</h1>)\s*<p>[^<]*</p>",
        r"\1", html_text, count=1, flags=re.S)


def _write_combined(out: pathlib.Path, trigger: str,
                    scr_dir: pathlib.Path, dist_dir: pathlib.Path,
                    build_id: str = "",
                    target_unconfirmed: list[str] | None = None) -> None:
    """单文件合并页：两份报告以 srcdoc 内嵌，不依赖相对路径。"""
    import html as _html

    scr_report = _dated_report(scr_dir, "选指报告")
    dist_report = _dated_report(dist_dir, "估值分布")
    # R-07：合并页不得用“报告缺失”占位或旧报告静默顶替；缺任一本次子报告直接拒绝。
    _missing = []
    for _p in (scr_report, dist_report):
        try:
            if not _p.is_file() or _p.stat().st_size <= 0:
                _missing.append(str(_p))
        except OSError:
            _missing.append(str(_p))
    if _missing:
        raise FileNotFoundError("子报告缺失或为空，拒绝生成合并页：" + "；".join(_missing))
    scr_html = scr_report.read_text(encoding="utf-8")
    dist_html = dist_report.read_text(encoding="utf-8")
    # 单文件内嵌两份文档，但用 JSON 文本保存，激活页签才注入 iframe，避免首屏解析两份 DOM。
    # 合并页父页头已含唯一日期行；内嵌子报告时去掉各自顶部的重复日期句。
    # 独立子报告文件不改写，单跑时仍保留自己的日期句。
    scr_embed = _strip_embedded_date_line(scr_html, "screen")
    dist_embed = _strip_embedded_date_line(dist_html, "dist")
    scr_json = json.dumps(scr_embed, ensure_ascii=False).replace("</", "<\\/")
    dist_json = json.dumps(dist_embed, ensure_ascii=False).replace("</", "<\\/")
    counts = {}
    _results_obj = {}
    _dist_meta = {}
    try:
        _results_obj = json.loads((scr_dir / "results.json").read_text(encoding="utf-8"))
        counts = _results_obj.get("counts") or {}
    except Exception:  # noqa: BLE001
        pass
    try:
        _dist_meta = json.loads((dist_dir / "number_manifest.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    _scr_ends = counts.get("conservative_data_end_by_area") or {}
    _dist_ends = _dist_meta.get("conservative_data_end_by_area") or {}
    _scr_days = counts.get("latest_trading_day_by_area") or {}
    _dist_days = _dist_meta.get("latest_trading_day_by_area") or {}
    if _scr_days and _dist_days and _scr_days != _dist_days:
        raise ValueError(
            "两份子报告最新交易日不一致，拒绝合并：" +
            "；".join(f"{a}: screen={_scr_days.get(a)} distribution={_dist_days.get(a)}"
                      for a in sorted(set(_scr_days) | set(_dist_days))
                      if _scr_days.get(a) != _dist_days.get(a)))
    _unconf = sorted(set(target_unconfirmed or [])
                     | set(_results_obj.get("target_unconfirmed") or []))
    _date_text = ""
    if _scr_days or _scr_ends:
        import valuation_window as _vw
        _labels = {"cn": "A股", "hk": "港股", "us": "美股"}
        _wb = _dist_meta.get("window_by_area") or {}
        _area_counts = counts.get("counts_by_area") or {}
        _mode = _dist_meta.get("date_mode") or "latest"
        _shown = _scr_days or _scr_ends
        _date_text = " · ".join(
            _vw.area_date_fact(_labels.get(a, a), _area_counts.get(a, "—"),
                               _shown[a], _wb.get(a), unconfirmed=(a in _unconf),
                               mode=_mode)
            for a in ("cn", "hk", "us") if a in _shown)
        _stats_day = _dist_meta.get("latest_stats_day")
        if _stats_day:
            _date_text += f"；全市场估值分布最新统计日：{_stats_day}"
    selected = counts.get("selected", "—")
    total = counts.get("total", "—")
    cutoff = counts.get("data_cutoff", "—")
    tbl = _html.escape(str(total))
    sel = _html.escape(str(selected))
    cut = _html.escape(str(cutoff))
    report_date = _html.escape(dt.date.today().isoformat())
    scr_link = _html.escape(scr_report.resolve().as_uri(), quote=True)
    dist_link = _html.escape(dist_report.resolve().as_uri(), quote=True)
    h = f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="build-id" content="{build_id}">
<title>估值分布与选指报告 {report_date}</title>
<style>
:root{{--paper:#f5f1e7;--ink:#1d2b24;--muted:#6d786e;--line:#dcd3c1;--green:#24583a;--card:#fffdf8}}
*{{box-sizing:border-box}}
html,body{{margin:0;background:var(--paper);color:var(--ink)}}
body{{font:13px/1.45 -apple-system,BlinkMacSystemFont,"Microsoft YaHei",sans-serif}}
.wrap{{max-width:1600px;margin:0 auto;padding:16px 18px 28px}}
.hero{{display:flex;justify-content:space-between;align-items:flex-end;gap:20px;flex-wrap:wrap;
  padding:6px 2px 12px;border-bottom:1px solid var(--line)}}
.eyebrow{{font-size:10px;letter-spacing:.18em;color:#8a7550;font-weight:800;margin-bottom:3px}}
h1{{font-family:"Songti SC","Noto Serif CJK SC","SimSun",serif;font-size:30px;line-height:1.05;margin:0;letter-spacing:-.5px}}
h1 .date{{font:inherit;color:inherit;letter-spacing:inherit;white-space:nowrap}}
.hero .sub{{color:var(--muted);font-size:11px;margin-top:4px}}
.stats{{display:flex;gap:7px;flex-wrap:wrap}}
.stat{{background:var(--card);border:1px solid var(--line);border-radius:9px;padding:6px 10px;
  font-size:10px;color:var(--muted);line-height:1.2}}
.stat b{{display:block;color:var(--ink);font-size:17px;line-height:1.1;margin-top:2px;
  font-variant-numeric:tabular-nums}}
.toolbar{{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin:10px 0}}
.tabs{{display:flex;gap:5px;background:#eee8db;border:1px solid var(--line);border-radius:999px;padding:3px}}
.tab{{border:0;background:transparent;color:#5f6d62;border-radius:999px;padding:5px 14px;
  font-size:11.5px;cursor:pointer}}
.tab.on{{background:var(--green);color:#fff;box-shadow:0 3px 10px rgba(30,55,38,.16)}}
.open-links{{display:flex;gap:12px;font-size:10.5px}}
.open-links a{{color:var(--green);text-decoration:none;border-bottom:1px dotted #9eb3a3}}
.frame-wrap{{position:relative;background:#fff;border:1px solid var(--line);border-radius:12px;
  overflow:hidden;box-shadow:0 10px 28px rgba(55,45,20,.06)}}
iframe{{display:none;width:100%;height:calc(100vh - 220px);min-height:720px;border:0;background:#fff}}
iframe.on{{display:block}}
/* v380: 颜色/焦点/动效，仅视觉，不改布局 */
:root{{--muted:#5f6a61}}
::selection{{background:#e3eadb;color:#17291e}}
button:focus-visible,a:focus-visible{{outline:2px solid #24583a;outline-offset:2px}}
@media(prefers-reduced-motion:reduce){{*,*::before,*::after{{animation-duration:.01ms!important;transition-duration:.01ms!important;scroll-behavior:auto!important}}}}
.note{{font-size:10px;color:var(--muted);margin:7px 2px 0}}
@media(max-width:800px){{h1{{font-size:24px}}iframe{{height:calc(100vh - 250px);min-height:560px}}}}
</style></head><body><div class="wrap">
<div class="hero"><div>
  <h1>估值分布与选指报告</h1>
  {f'<p class="sub">{_html.escape(_date_text)}。</p>' if _date_text else ''}
</div></div>
<div class="toolbar">
  <div class="tabs"><button class="tab on" onclick="showTab('dist',this)">估值分布</button>
  <button class="tab" onclick="showTab('scr',this)">选指报告</button></div>
</div>
<div class="frame-wrap">
  <iframe id="scr" loading="lazy"></iframe>
  <iframe id="dist" class="on" loading="lazy"></iframe>
</div>
<script type="application/json" id="doc-scr">{scr_json}</script>
<script type="application/json" id="doc-dist">{dist_json}</script>
<script>
function loadTab(id){{
  const f=document.getElementById(id);
  if(f && !f.getAttribute("srcdoc")){{
    const raw=document.getElementById("doc-"+id);
    if(raw) f.srcdoc=JSON.parse(raw.textContent);
  }}
}}
function showTab(id,btn){{
  loadTab(id);
  document.querySelectorAll('iframe').forEach(x=>x.classList.remove('on'));
  document.querySelectorAll('.tab').forEach(x=>x.classList.remove('on'));
  document.getElementById(id).classList.add('on'); btn.classList.add('on');
}}
requestAnimationFrame(()=>{{loadTab('dist');}});
window.addEventListener('beforeprint',()=>{{loadTab('dist');loadTab('scr');}});
</script></div></body></html>'''
    out.mkdir(parents=True, exist_ok=True)
    report_file = _dated_report(out, "估值分布与选指报告")
    _tmp = report_file.with_name(report_file.name + ".tmp")
    _tmp.write_text(h, encoding="utf-8")
    _tmp.replace(report_file)
    (out / "README.txt").write_text(
        "估值分布与选指报告（唯一报告）: " + str(report_file) + "\n",
        encoding="utf-8")


def _fresh_file(p: pathlib.Path, started_ns: int) -> bool:
    """文件存在、非空，且 mtime 不早于本次运行开始（5ms 容差）。"""
    try:
        st = p.stat()
    except OSError:
        return False
    return st.st_size > 0 and st.st_mtime_ns + 5_000_000 >= started_ns


def _read_json_file(p: pathlib.Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _screen_run_problems(scr_dir: pathlib.Path, bid: str, started_ns: int) -> list[str]:
    """R-07：校验本次选指产物（results.json/日期化报告/build_id/mtime）。"""
    problems: list[str] = []
    results = scr_dir / "results.json"
    report = _dated_report(scr_dir, "选指报告")
    info = scr_dir / "build_info.json"
    for label, p in (("选指 results.json", results), ("选指报告", report),
                     ("选指 build_info.json", info)):
        if not p.is_file():
            problems.append(f"缺少{label}：{p}")
        elif not _fresh_file(p, started_ns):
            problems.append(f"{label}不是本次运行生成（为空或 mtime 早于本次启动）：{p}")
    if results.is_file():
        obj = _read_json_file(results)
        if not isinstance(obj, dict):
            problems.append(f"选指 results.json 无法解析：{results}")
        else:
            if bid and str(obj.get("build_id") or "") != bid:
                problems.append(f"选指 results.json build_id 不匹配本次运行"
                                f"（{obj.get('build_id')!r} != {bid!r}）")
            counts = obj.get("counts")
            rows = obj.get("rows")
            if not isinstance(counts, dict) or not isinstance(rows, list) or not rows:
                problems.append("选指 results.json 缺少完整 counts/rows")
            elif counts.get("total") != len(rows):
                problems.append("选指 results.json 的 rows 数量与 counts.total 不一致")
    if info.is_file():
        obj = _read_json_file(info)
        if not isinstance(obj, dict):
            problems.append(f"选指 build_info.json 无法解析：{info}")
        elif bid and str(obj.get("build_id") or "") != bid:
            problems.append("选指 build_info.json build_id 不匹配本次运行")
    return problems


def _distribution_run_problems(dist_dir: pathlib.Path, bid: str, started_ns: int) -> list[str]:
    """R-07：校验本次估值分布产物（日期化报告/build_info/mtime）。"""
    problems: list[str] = []
    report = _dated_report(dist_dir, "估值分布")
    info = dist_dir / "build_info.json"
    for label, p in (("估值分布报告", report), ("估值分布 build_info.json", info)):
        if not p.is_file():
            problems.append(f"缺少{label}：{p}")
        elif not _fresh_file(p, started_ns):
            problems.append(f"{label}不是本次运行生成（为空或 mtime 早于本次启动）：{p}")
    if info.is_file():
        obj = _read_json_file(info)
        if not isinstance(obj, dict):
            problems.append(f"估值分布 build_info.json 无法解析：{info}")
        elif bid and str(obj.get("build_id") or "") != bid:
            problems.append("估值分布 build_info.json build_id 不匹配本次运行")
    return problems


def _run_parallel(scr_dir: pathlib.Path, dist_dir: pathlib.Path,
                  workers: int, focus: str, resume: bool = False) -> tuple[int, int]:
    """两个子进程并行；各自写自己的报告目录，互不覆盖。"""
    import subprocess
    env = os.environ.copy()
    env["IIA_ATLAS_CHILD"] = "1"
    # v385：子进程只做业务，不各自并发清理；由 atlas 顶层壳在开始前/结束后统一清理。
    env["IIA_NO_AUTO_CLEANUP"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["IIA_CACHE_MIRROR"] = "0"
    py = sys.executable
    screen_cmd = [py, "screen.py", "--screen-only", "--workers", str(workers),
                  "--out", str(scr_dir)]
    if resume:
        screen_cmd.append("--resume")
    dist_cmd = [py, "distribution.py", "--distribution-only", "--workers", str(workers),
                "--out", str(dist_dir), "--focus", focus]
    p1 = subprocess.Popen(screen_cmd, cwd=str(BASE), env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace")
    p2 = subprocess.Popen(dist_cmd, cwd=str(BASE), env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace")
    out1, _ = p1.communicate()
    out2, _ = p2.communicate()
    if out1:
        print(out1, end="", flush=True)
    if out2:
        print(out2, end="", flush=True)
    return p1.returncode, p2.returncode


_LAST_GUARD = None


def _main_impl(argv: list[str] | None = None) -> int:
    global _LAST_ATTEMPT_TARGETS
    trigger, out, workers, refresh, data_end = _parse(argv)
    # R-07：本次运行起始时间；用于校验子报告确实由本次运行重新生成。
    started_ns = time.time_ns()
    _phase_clock = [time.perf_counter()]

    def _phase(name: str) -> None:
        _now = time.perf_counter()
        print(f"⏱ {name}: {_now - _phase_clock[0]:.1f}s", flush=True)
        _phase_clock[0] = _now

    date = f"{dt.date.today():%Y%m%d}"
    scr_dir = BASE / "reports_screen" / date
    dist_dir = BASE / "reports_distribution" / date
    import snapshot
    targets = None
    # v464 P1a-raw：环境已指定 trace 目录时安装逐请求 HTTP 事务记录器。
    # 子进程（screen/distribution）继承环境变量并在导入 config 时自动安装。
    try:
        import p1a_trace
        p1a_trace.install_from_env()
    except Exception:  # noqa: BLE001
        pass
    try:
        _explicit_end = dt.date.fromisoformat(data_end) if data_end else None
        targets = (snapshot.detect_targets(end=_explicit_end)
                   if _explicit_end is not None else snapshot.detect_targets())
    except hk_official.HKCalendarUncovered as e:
        print(f"❌ 港股官方日历未覆盖，停止生成：{e}", file=sys.stderr, flush=True)
        return 1
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ 目标日探测失败：{type(e).__name__}: {e}", flush=True)
    _phase("目标日探测")
    _unconfirmed = (sorted(getattr(snapshot, "LAST_PROBE_UNCONFIRMED", set()))
                    if targets is not None else [])
    _LAST_ATTEMPT_TARGETS = dict(targets or {})
    _focus = report_identity.focus_for_trigger(trigger)
    _date_mode = "historical" if data_end else "latest"
    _target_confirmed = not bool(_unconfirmed)
    _cache_fp = _cache_fingerprint()
    _identity = report_identity.with_build_id(report_identity.build_identity(
        BASE, targets, _cache_fp, focus=_focus, date_mode=_date_mode,
        target_confirmed=_target_confirmed))
    _bid = _identity["build_id"]
    # 数据快照未变且报告已覆盖目标日时，才复用。
    # N4/R1：未确认最新时禁用旧报告复用，强制重算子报告并传播告警，防止旧
    # child build_info/HTML 仍标 target_confirmed=True。
    if (not refresh and not _unconfirmed
            and _cache_can_reuse(out, scr_dir, dist_dir, trigger, build_id=_bid,
                                 targets=targets, identity=_identity, cache_fp=_cache_fp)
            and _targets_ok(out, targets)):
        _reuse_rc = _reuse_screen_rc(scr_dir)
        if _reuse_rc is not None:
            _phase("复用判断（命中：封签有效、语义身份一致）")
            print(f"合并报告：{_dated_report(out, '估值分布与选指报告')}"
                  f"（数据快照与输出规则未变，复用；focus={_focus}；触发词仅路由）")
            # 复用也传播 screen 的真实状态：有未判定→3（资料不全单列，不再按比例拒发）。
            return _reuse_rc
        print("⚠️ 缓存 results 校验失败，重新生成。", flush=True)
    _phase("复用判断（未命中：需要重建）")
    # v487：只有确认需要重算后才创建本轮 P1a trace 副本；复用命中不复制
    # 14k+ 文件/数十 MB trace，也不产生任何写入。
    _ensure_attempt_trace()
    try:
        import p1a_trace as _p1a_trace_mod
        _p1a_trace_mod.install_from_env()
    except Exception:  # noqa: BLE001
        pass
    # v487：候选 B 刷新移到复用判断之后；同日已验证快照默认跳过刷新。
    _td_s = os.environ.get("IIA_P1A_TRACE_DIR", "").strip()
    if _td_s:
        import candidate_b
        _cn_target = targets.get("cn") if targets else dt.date.today()
        _same_day_cb = candidate_b.same_day_verified("cn", _cn_target)
        if _same_day_cb and not refresh:
            print(f"候选B：目标日 {_cn_target} 已有同日已核验快照，跳过刷新（不重抓）。",
                  flush=True)
        else:
            print("候选B目录刷新（纳入本次 P1a raw 回执）…", flush=True)
            try:
                candidate_b.refresh_cn(timeout=10, deadline_seconds=180)
            except Exception as _cb_exc:  # noqa: BLE001
                print(f"⚠️ 候选B刷新失败：{type(_cb_exc).__name__}: {_cb_exc}",
                      file=sys.stderr)
                if _same_day_cb:
                    print("沿用同日已核验快照；缺失 raw 回执仅按同日同快照哈希合法复用，"
                          "如实标 reused=true/fresh=false。", flush=True)
                else:
                    print("❌ 候选B刷新失败且无同日已核验快照；在快照预取/重计算前停止（rc=4）。",
                          file=sys.stderr, flush=True)
                    _phase("候选B（失败快速退出）")
                    return 4
        _phase("候选B")
        try:
            import historical_archive_reuse as _HAR
            _cb_missing, _cb_cov = _HAR.preflight_candidate_b_raw_coverage(
                BASE, pathlib.Path(_td_s), date)
            if _cb_missing:
                print(f"❌ 候选B raw 回执不完整（缺 {len(_cb_missing)} 条，且不在同日同快照"
                      "可复用范围）；在快照预取/重计算前停止（rc=4）。",
                      file=sys.stderr, flush=True)
                _phase("候选B raw 预检（失败快速退出）")
                return 4
            print(f"候选B raw 预检：{_cb_cov.get('covered')}/{_cb_cov.get('required')} 可覆盖"
                  f"（同日同快照复用 {_cb_cov.get('same_snapshot_matched', 0)} 条）。",
                  flush=True)
        except Exception as _pre_exc:  # noqa: BLE001
            print(f"⚠️ 候选B raw 预检异常（继续由独立审计把关）："
                  f"{type(_pre_exc).__name__}: {_pre_exc}", file=sys.stderr)
        _phase("候选B raw 预检")
        _identity = report_identity.with_build_id(report_identity.build_identity(
            BASE, targets, _cache_fp, focus=_focus, date_mode=_date_mode,
            target_confirmed=_target_confirmed))
        _bid = _identity["build_id"]
    out.mkdir(parents=True, exist_ok=True)
    print(f"=== 单快照预取（{date}）===", flush=True)
    # v446：真正要重算时才进入暂存/回滚保护；旧 seal 先失效，新代失败可恢复。
    import report_delivery
    global _LAST_GUARD
    _guard = report_delivery.begin_build(BASE, out)
    _LAST_GUARD = _guard
    _old_bid = os.environ.get("IIA_BUILD_ID")
    os.environ["IIA_BUILD_ID"] = _bid
    _old_end = os.environ.get("IIA_DATA_END")
    _old_area_ends = {a: os.environ.get(f"IIA_DATA_END_{a.upper()}") for a in ("cn", "hk", "us")}
    _old_auto = os.environ.get("IIA_TARGETS_FROM_AUTO")
    _old_unconfirmed = os.environ.get("IIA_TARGETS_UNCONFIRMED")
    _old_date_mode = os.environ.get("IIA_DATE_MODE")

    def _restore_env() -> None:
        if _old_end is None:
            os.environ.pop("IIA_DATA_END", None)
        else:
            os.environ["IIA_DATA_END"] = _old_end
        for _ra, _rv in _old_area_ends.items():
            if _rv is None:
                os.environ.pop(f"IIA_DATA_END_{_ra.upper()}", None)
            else:
                os.environ[f"IIA_DATA_END_{_ra.upper()}"] = _rv
        if _old_bid is None:
            os.environ.pop("IIA_BUILD_ID", None)
        else:
            os.environ["IIA_BUILD_ID"] = _old_bid
        if _old_auto is None:
            os.environ.pop("IIA_TARGETS_FROM_AUTO", None)
        else:
            os.environ["IIA_TARGETS_FROM_AUTO"] = _old_auto
        if _old_unconfirmed is None:
            os.environ.pop("IIA_TARGETS_UNCONFIRMED", None)
        else:
            os.environ["IIA_TARGETS_UNCONFIRMED"] = _old_unconfirmed
        if _old_date_mode is None:
            os.environ.pop("IIA_DATE_MODE", None)
        else:
            os.environ["IIA_DATE_MODE"] = _old_date_mode

    # 日期口径：显式 --data-end 叫“指定历史交易日”；自动探索叫“最新交易日”。
    os.environ["IIA_DATE_MODE"] = "historical" if data_end else "latest"

    if targets:
        os.environ["IIA_DATA_END"] = max(targets.values()).isoformat()
        for _a, _d in targets.items():
            os.environ[f"IIA_DATA_END_{_a.upper()}"] = _d.isoformat()
        # H-01：这些目标是 atlas 自动探测所得，不是用户显式历史快照；
        # screen 据此仍执行收尾实时规模校验（不按 req<today 跳过）。
        os.environ["IIA_TARGETS_FROM_AUTO"] = "1"
        # N3：未确认最新状态传给子报告/合并页/meta，不能只留终端。
        if _unconfirmed:
            os.environ["IIA_TARGETS_UNCONFIRMED"] = ",".join(_unconfirmed)
        else:
            os.environ.pop("IIA_TARGETS_UNCONFIRMED", None)
    # v299：预取阶段关闭镜像双写。主缓存已足够 screen/distribution 复用，
    # 镜像可由 cache_gc 的离线回落路径替代；否则每只指数要序列化/写两份全量。
    _prev_mirror = os.environ.get("IIA_CACHE_MIRROR")
    os.environ["IIA_CACHE_MIRROR"] = "0"
    try:
        snapshot.warm_daily(workers, targets=targets)
    except Exception as e:  # noqa: BLE001
        print(f"❌ 指数池不完整或快照预取失败：{type(e).__name__}: {e}", file=sys.stderr)
        _restore_env()
        _guard.abort()
        return 1
    finally:
        if _prev_mirror is None:
            os.environ.pop("IIA_CACHE_MIRROR", None)
        else:
            os.environ["IIA_CACHE_MIRROR"] = _prev_mirror
    # M-04：warm_daily 可能改写主缓存；_bid 必须在预热后重算并同步给子进程，
    # 避免首次运行 meta 指纹是预热后值而 build_id 仍是预热前派生值。
    _run_fp = _cache_fingerprint()
    _phase("快照预取")
    _identity = report_identity.with_build_id(report_identity.build_identity(
        BASE, targets, _run_fp, focus=_focus, date_mode=_date_mode,
        target_confirmed=_target_confirmed))
    _bid = _identity["build_id"]
    os.environ["IIA_BUILD_ID"] = _bid
    focus = _focus
    if os.environ.get("IIA_ATLAS_SEQUENTIAL") == "1":
        print(f"=== 功能二：选指数（{date}）===", flush=True)
        import screen
        _old_child = os.environ.get("IIA_ATLAS_CHILD")
        os.environ["IIA_ATLAS_CHILD"] = "1"
        os.environ["IIA_CACHE_MIRROR"] = "0"
        try:
            _scr_args = ["--workers", str(workers), "--out", str(scr_dir)]
            if not refresh:
                _scr_args.append("--resume")
            rc1 = screen.main(_scr_args)
        finally:
            if _old_child is None:
                os.environ.pop("IIA_ATLAS_CHILD", None)
            else:
                os.environ["IIA_ATLAS_CHILD"] = _old_child
        if rc1 not in (0, 3, 4):
            print(f"❌ 选指失败，退出码 {rc1}", file=sys.stderr)
            _restore_env()
            _guard.abort()
            return rc1
        # R-07：rc=4 只表示中止（如费用必需数据取不到）
        # （未写报告）。先校验本次选指产物，缺失则不跑 distribution、不写合并页。
        _scr_problems = _screen_run_problems(scr_dir, _bid, started_ns)
        if _scr_problems:
            print("❌ 本次选指报告缺失或不是本次生成，不写合并页：" +
                  "；".join(_scr_problems), file=sys.stderr)
            _restore_env()
            _guard.abort()
            return rc1 if rc1 == 4 else 1
        print(f"=== 功能一：全指数估值分布（{date}）===", flush=True)
        import distribution
        _old_child = os.environ.get("IIA_ATLAS_CHILD")
        os.environ["IIA_ATLAS_CHILD"] = "1"
        try:
            rc2 = distribution.main(["--out", str(dist_dir), "--focus", focus,
                                     "--workers", str(workers)])
        finally:
            if _old_child is None:
                os.environ.pop("IIA_ATLAS_CHILD", None)
            else:
                os.environ["IIA_ATLAS_CHILD"] = _old_child
        if rc2 != 0:
            print(f"❌ 估值分布失败，退出码 {rc2}", file=sys.stderr)
            _restore_env()
            _guard.abort()
            return rc2
    else:
        print(f"=== 功能二 + 功能一并行（{date}）===", flush=True)
        rc1, rc2 = _run_parallel(scr_dir, dist_dir, workers, focus, resume=not refresh)
        # R-07：screen rc=4 不再直接视为成功；写合并页前必须校验本次产物。
        if rc1 not in (0, 3, 4) or rc2 != 0:
            print(f"❌ 子任务失败：screen={rc1} distribution={rc2}", file=sys.stderr)
            _restore_env()
            _guard.abort()
            return rc1 if rc1 not in (0, 3, 4) else rc2
    _phase("选指 + 估值分布子任务")
    _artifact_problems = (_screen_run_problems(scr_dir, _bid, started_ns) +
                          _distribution_run_problems(dist_dir, _bid, started_ns))
    if _artifact_problems:
        print("❌ 本次子报告校验失败（缺失/旧报告/build_id 不匹配），不生成合并页：" +
              "；".join(_artifact_problems), file=sys.stderr)
        _restore_env()
        _guard.abort()
        return rc1 if rc1 == 4 else 1
    # v471：未判定不是否决，也不再按比例拒发。screen 有未判定时返回3；只有中止才返回4。
    if rc1 == 4:
        print("❌ 选指中止（必需数据取不到）；不生成/签发合并报告。", file=sys.stderr, flush=True)
        _restore_env()
        _guard.abort()
        return 4
    # R6：父 meta/build_info/合并页与子报告统一使用预热后固定、传给子进程的
    # _run_fp/_bid；若子进程运行期间又改了 ETF 缓存，磁盘当前指纹与 meta 不符，
    # 下次复用会整体失效重算，而不是静默拼接不同 build_id 的产物。
    # v487：子进程运行期间可能写入 ETF 指标缓存；复用身份使用运行结束后的最终
    # 数据指纹，保证下一次同日运行能稳定命中复用；build_id 仍固定为子报告
    # 使用的 _bid，保持交付包内部一致。
    _final_fp = _cache_fingerprint()
    _reuse_identity = report_identity.build_identity(
        BASE, targets, _final_fp, focus=_focus, date_mode=_date_mode,
        target_confirmed=_target_confirmed)
    _write_combined(out, trigger, scr_dir, dist_dir, build_id=_bid,
                    target_unconfirmed=_unconfirmed)
    _write_meta(out, scr_dir, dist_dir, trigger, build_id=_bid, cache_fp=_final_fp,
                target_unconfirmed=_unconfirmed, reuse_identity=_reuse_identity,
                focus=_focus)
    _restore_env()
    try:
        (out / "build_info.json").write_text(json.dumps({
            "build_id": _bid,
            "version": (BASE / "VERSION").read_text(encoding="utf-8").strip(),
            "targets": {k: str(v) for k, v in (targets or {}).items()},
            "cache_fingerprint": _final_fp,
            "focus": _focus,
            "date_mode": _date_mode,
            "reuse_identity": _reuse_identity,
            "target_unconfirmed": list(_unconfirmed),
            "target_confirmed": not bool(_unconfirmed),
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        }, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    except Exception:
        pass
    # 对用户只交付唯一合并报告；两份子报告只作为本次合并的临时中间产物。
    for _child in (_dated_report(scr_dir, "选指报告"), _dated_report(dist_dir, "估值分布")):
        try:
            _child.unlink()
        except OSError:
            pass
    _phase("合并与元数据")
    # P0b（v446）：生产器只冻结清单/关键值；独立审计器签发 seal，发布器锚定。
    try:
        import report_seal
        # v452：claims 快照随 screen 生成在 reports_screen/<day>/，交付清单要求
        # 合并包根（reports_atlas/<day>/claims.json）持有同一份字节。
        _src_claims = scr_dir / "claims.json"
        if _src_claims.is_file():
            (out / "claims.json").write_bytes(_src_claims.read_bytes())
        try:
            import source_receipts
            source_receipts.build_and_write(BASE, out, date)
        except Exception as _sr_exc:  # noqa: BLE001
            print(f"⚠️ P1a 源回执账本生成失败：{type(_sr_exc).__name__}: {_sr_exc}", file=sys.stderr)
        try:
            _td = os.environ.get("IIA_P1A_TRACE_DIR", "").strip()
            if _td:
                import p1a_trace
                import p1a_raw_receipts
                import calendar_provenance
                try:
                    calendar_provenance.capture_calendar_sources(
                        trace_dir=pathlib.Path(_td), timeout=20.0,
                        calendar_path=BASE / "market_calendar.json",
                        archive_dir=out / "calendar_sources",
                        reuse_scope={"report_key": f"atlas/{date}"})
                    calendar_provenance.build_calendar_provenance(
                        calendar_path=BASE / "market_calendar.json",
                        report_path=out / "calendar_provenance_report.json",
                        trace_dir=pathlib.Path(_td),
                        archive_dir=out / "calendar_sources")
                except Exception as _cal_exc:  # noqa: BLE001
                    print(f"⚠️ 官方日历来源抓取/重建失败：{type(_cal_exc).__name__}: {_cal_exc}", file=sys.stderr)
                    raise
                p1a_trace.finalize_trace(pathlib.Path(_td))
                _p1a_raw = p1a_raw_receipts.build(BASE, out, date, pathlib.Path(_td))
                # v470: stop capturing after the raw ledger is frozen; anchor
                # HTTP calls belong to delivery, not to the archived trace.
                p1a_trace.uninstall()
                print(f"P1a-raw：{_p1a_raw.get('success_receipts')} 成功回执 / {_p1a_raw.get('failed_attempts')} 失败尝试；"
                      f"p1a_complete={(_p1a_raw.get('coverage') or {}).get('p1a_complete')}", flush=True)
        except Exception as _p1a_exc:  # noqa: BLE001
            print(f"⚠️ P1a-raw 原始回执账本生成失败：{type(_p1a_exc).__name__}: {_p1a_exc}", file=sys.stderr)
        report_seal.build_key_values(BASE, out, day=date, scr_dir=scr_dir)
        _fin = report_delivery.finalize_generation_snapshot(BASE, out, day=date, guard=_guard)
        if not _fin.get("passed"):
            _audit = _fin.get("audit") or {}
            _failed_checks = [c for c in _audit.get("checks", []) if not c.get("ok")]
            print("❌ 独立只读交付审计失败（未签发 seal）：" + "；".join(
                c.get("id", "?") for c in _failed_checks),
                file=sys.stderr)
            for _fc in _failed_checks[:6]:
                _detail = _fc.get("bad") or _fc.get("error") or _fc
                print(f"   ↳ {_fc.get('id', '?')}: "
                      f"{json.dumps(_detail, ensure_ascii=False)[:1800]}", file=sys.stderr)
            _failure_archive = _fin.get("failure_archive") or {}
            if _failure_archive.get("ok"):
                print("🗂 失败审计已独立留档（无效报告，不参与交付/verify/清理）："
                      f"{_failure_archive.get('path')}", file=sys.stderr)
            else:
                print("⚠️ 失败审计留档未完成：" +
                      str(_failure_archive.get("error") or "未生成归档"), file=sys.stderr)
            _guard.abort()
            return 1
        if _fin.get("rolled_back"):
            # v461：锚定未成功，新代已移出 live；恢复旧 current 并保留其锚回执。
            try:
                _guard.abort()
            finally:
                _LAST_GUARD = None
            print("❌ 外部锚定未完成/降级：已回滚到旧 current，新代未交付（旧报告/回执保留）。",
                  file=sys.stderr)
            return 1
        _guard.commit()
        _LAST_GUARD = None
        if _fin.get("delivery_state") != "sealed_anchored":
            print("⚠️ 报告仅 sealed_unanchored（自洽、未由合格外部锚锚定）；"
                  "不得宣称已锚定/防回滚。", flush=True)
    except Exception as _seal_exc:  # noqa: BLE001
        try:
            _guard.abort()
        except Exception:  # noqa: BLE001
            pass
        _LAST_GUARD = None
        print(f"❌ 最终报告独立审计/封存失败：{type(_seal_exc).__name__}: {_seal_exc}", file=sys.stderr)
        return 1
    _phase("P1a raw/独立审计/封签/锚定")
    print(f"合并报告：{_dated_report(out, '估值分布与选指报告')}")
    # R-07：有完整报告但 screen 返回 3/4（未判定/中止状态）时必须向调用方传播，不得返回 0。
    return rc1 if rc1 in (3, 4) else 0


def main(argv: list[str] | None = None) -> int:
    """CLI/main 入口壳：异常时回滚尚未签发的暂存代，绝不留下半成品 PASS。"""
    global _LAST_GUARD
    _LAST_GUARD = None
    raw = list(argv if argv is not None else sys.argv[1:])
    explicit_data_end = any(a == "--data-end" or a.startswith("--data-end=") for a in raw)
    work = list(raw)
    attempts = 0
    try:
        while True:
            rc = _main_impl(work)
            if rc != 4 or explicit_data_end or attempts >= 12:
                return rc
            # v471：先看是否已有“最近完整交易日”的有效已签发报告（例如
            # 2026-12-18）。有则直接复用它并如实返回其未判定状态，不再用
            # 不完整的最新日覆盖，也不必重算历史日。
            _out = _out_from_raw(raw)
            _old = _existing_valid_report(_out)
            if _old is not None:
                _cut, _uj, _seq = _old
                print(f"✅ 最新日数据尚未完整更新；按规则使用最近完整交易日 "
                      f"{_cut} 的已签发报告（anchor_seq={_seq}，未判定 {_uj}）；"
                      f"本次不覆盖、不重签。", flush=True)
                return 3 if _uj else 0
            # v471：只有发生中止（rc=4）才按交易日历回退上一交易日；
            # 上一日仍不完整则继续回退，直到最近一个完整更新的交易日。
            _tg = dict(_LAST_ATTEMPT_TARGETS or {})
            _base = max(_tg.values()) if _tg else dt.date.today()
            _prev = _previous_trading_day_before("cn", _base)
            if _prev is None:
                return rc
            print(f"⚠️ 目标日 {_base} 运行中止（rc=4，必需数据未取到）；"
                  f"按规则回退到上一交易日 {_prev} 重算（旧报告在回退期间保持）。",
                  flush=True)
            work = list(raw) + ["--data-end", _prev.isoformat()]
            attempts += 1
    except Exception:
        if _LAST_GUARD is not None:
            try:
                _LAST_GUARD.abort()
            except Exception:  # noqa: BLE001
                pass
        _LAST_GUARD = None
        raise
    finally:
        _finish_auto_attempt_trace()


def _out_from_raw(raw: list[str]) -> pathlib.Path:
    out_s = ""
    for i, a in enumerate(raw):
        if a == "--out" and i + 1 < len(raw):
            out_s = raw[i + 1]
        elif a.startswith("--out="):
            out_s = a.split("=", 1)[1]
    return pathlib.Path(out_s).resolve() if out_s else (BASE / "reports_atlas" / f"{dt.date.today():%Y%m%d}").resolve()


def _existing_valid_report(out: pathlib.Path) -> tuple[str, int, int] | None:
    """Return (data_cutoff, unjudged, anchor_seq) for a still-valid sealed report."""
    try:
        if not (out / "seal.json").is_file():
            return None
        import report_verify
        # v487：回退复用只做轻量验封（封签/哈希/签名/锚），不重放历史 oracle。
        v = report_verify.verify_sealed_light(BASE, out, online_anchor=False)
        _valid = bool(v.get("ok") and v.get("integrity_ok"))
        if not _valid and not (v.get("version_drift_only") and v.get("content_integrity_ok")):
            return None
        seal = json.loads((out / "seal.json").read_text(encoding="utf-8"))
        c = seal.get("counts") if isinstance(seal.get("counts"), dict) else {}
        cutoff = str(c.get("data_cutoff") or "")
        if not cutoff or int(c.get("total") or 0) <= 0:
            return None
        ds = json.loads((out / "delivery_state.json").read_text(encoding="utf-8"))
        return cutoff, int(c.get("unjudged") or 0), int(ds.get("anchor_seq") or 0)
    except Exception:  # noqa: BLE001
        return None


def _cleanup_auto_attempt_trace() -> None:
    global _AUTO_ATTEMPT_TRACE_DIR
    td = _AUTO_ATTEMPT_TRACE_DIR
    _AUTO_ATTEMPT_TRACE_DIR = None
    if td is not None:
        import shutil
        import stat

        def _onerror(func, path, _exc):
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
            func(path)

        try:
            shutil.rmtree(td, onerror=_onerror)
        except FileNotFoundError:
            pass
        except Exception as exc:  # noqa: BLE001
            print(f"⚠️ 未封存自动 trace 清理失败：{td} → {type(exc).__name__}: {exc}",
                  file=sys.stderr, flush=True)
            raise
        try:
            os.environ.pop("IIA_P1A_TRACE_DIR", None)
        except Exception:  # noqa: BLE001
            pass


def _auto_attempt_trace_is_referenced(td: pathlib.Path) -> bool:
    """只把封存报告/历史复用授权实际引用的 trace 视为保留根。"""
    marker = ".iia_traces/" + td.name
    roots = [BASE / "historical_archive_reuse_authorization.json"]
    for d in (BASE / "reports_atlas", BASE / "reports_single"):
        try:
            roots.extend(sorted(d.rglob("*.json")))
        except OSError:
            pass
    try:
        roots.extend(sorted((BASE / "docs").glob("*archive_provenance.json")))
    except OSError:
        pass
    for p in roots:
        try:
            if marker in p.read_text(encoding="utf-8", errors="ignore"):
                return True
        except OSError:
            continue
    return False


def _finish_auto_attempt_trace() -> None:
    """未封存/失败的本次自动 trace 不留；已封存报告引用的 trace 保留。"""
    global _AUTO_ATTEMPT_TRACE_DIR
    td = _AUTO_ATTEMPT_TRACE_DIR
    if td is None:
        return
    if not _auto_attempt_trace_is_referenced(td):
        _cleanup_auto_attempt_trace()
        return
    _AUTO_ATTEMPT_TRACE_DIR = None
    try:
        os.environ.pop("IIA_P1A_TRACE_DIR", None)
    except Exception:  # noqa: BLE001
        pass


def _ensure_attempt_trace() -> None:
    """当前任务使用独立工作留痕；不复制历史 atlas-live 基线。"""
    global _AUTO_ATTEMPT_TRACE_DIR
    if os.environ.get("IIA_P1A_TRACE_DIR", "").strip():
        return
    # 只有经 atlas._cli 启动的真实命令行运行才自动建 trace；测试/库调用直接走
    # main/_main_impl 时保持无 trace（不触发候选 B 在线刷新，也不写盘）。
    if os.environ.get("IIA_ATLAS_CLI_ATTEMPT", "0").strip() != "1":
        return
    try:
        _td = BASE / ".iia_traces" / f"atlas-attempt-{dt.datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}"
        _td.mkdir(parents=True, exist_ok=True)
        _AUTO_ATTEMPT_TRACE_DIR = _td
        os.environ["IIA_P1A_TRACE_DIR"] = str(_td)
    except Exception as _td_exc:  # noqa: BLE001
        print(f"⚠️ 无法创建本次 P1a 工作留痕目录：{type(_td_exc).__name__}: {_td_exc}",
              file=sys.stderr)


def _cli() -> int:
    """命令行入口壳：v487 起不自动清理、不跑封签后 hygiene；清理只由显式维护命令执行。"""
    import iia_cleanup
    _old_cli = os.environ.get("IIA_ATLAS_CLI_ATTEMPT")
    os.environ["IIA_ATLAS_CLI_ATTEMPT"] = "1"
    try:
        try:
            return iia_cleanup.run_guarded_cli("atlas", main)
        except Exception as exc:  # noqa: BLE001 - 缺 token 直接给短错误，不甩 traceback
            import config
            if isinstance(exc, config.TokenMissing):
                print(f"❌ {exc}", file=sys.stderr)
                return 1
            raise
    finally:
        if _old_cli is None:
            os.environ.pop("IIA_ATLAS_CLI_ATTEMPT", None)
        else:
            os.environ["IIA_ATLAS_CLI_ATTEMPT"] = _old_cli


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(_cli())
