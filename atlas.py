# -*- coding: utf-8 -*-
"""统一入口：功能一（估值分布）+ 功能二（选指）。

所有触发词都走同一入口：先跑全市场筛选，再跑全指数估值分布，
最后生成一个合并页面 reports_atlas/<日期>/估值分布与选指报告_<日期>.html（两个页签）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import build_id
import hashlib
import html
import json
import os
import pathlib
import sys
import time

BASE = pathlib.Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from triggers import ALL as TRIGGERS


def _parse(argv: list[str] | None) -> tuple[str, pathlib.Path, int, bool]:
    raw = list(sys.argv[1:] if argv is None else argv)
    trigger = raw[0] if raw and raw[0] in TRIGGERS else "选指"
    if raw and raw[0] in TRIGGERS:
        raw = raw[1:]
    ap = argparse.ArgumentParser(description="功能一+功能二统一入口")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default="")
    ap.add_argument("--refresh", action="store_true", help="强制重算，不使用数据指纹快路径")
    ns = ap.parse_args(raw)
    out = pathlib.Path(ns.out or (BASE / "reports_atlas" / f"{dt.date.today():%Y%m%d}"))
    return trigger, out, ns.workers, ns.refresh


def _cache_fingerprint() -> str:
    """数据快照指纹：只认缓存文件路径/大小/mtime，不依赖业务数字。"""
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
    return h.hexdigest()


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
                     dist_dir: pathlib.Path, trigger: str) -> bool:
    import json as _json
    mf = _meta_path(out)
    if not mf.exists():
        return False
    try:
        meta = _json.loads(mf.read_text(encoding="utf-8"))
        if meta.get("version") != (BASE / "VERSION").read_text(encoding="utf-8").strip():
            return False
        if meta.get("trigger") != trigger:
            return False
        if meta.get("fingerprint") != _cache_fingerprint():
            return False
        return ((scr_dir / "results.json").exists()
                and _dated_report(dist_dir, "估值分布").exists()
                and _dated_report(scr_dir, "选指报告").exists())
    except Exception:  # noqa: BLE001
        return False


def _targets_ok(out: pathlib.Path, targets: dict | None) -> bool:
    """报告数据截止日是否已覆盖探测目标日。"""
    if not targets:
        return True
    try:
        meta = json.loads(_meta_path(out).read_text(encoding="utf-8"))
        ends = meta.get("data_end_by_area") or {}
        for area, target in targets.items():
            if str(target) > str(ends.get(area, "")):
                return False
        return True
    except Exception:
        return True


def _write_meta(out: pathlib.Path, scr_dir: pathlib.Path, dist_dir: pathlib.Path,
                trigger: str, build_id: str = "") -> None:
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
        "fingerprint": _cache_fingerprint(),
        "screen": str(scr_dir),
        "distribution": str(dist_dir),
        "saved": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "counts": counts,
        "params_hash": _r.get("params_hash") if "_r" in locals() else "",
        "data_end_by_area": counts.get("data_end_by_area") or {},
        "counts_by_area": counts.get("counts_by_area") or {},
    }
    tmp = _meta_path(out).with_name(".atlas_meta.json.tmp")
    tmp.write_text(_json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_meta_path(out))


def _write_combined(out: pathlib.Path, trigger: str,
                    scr_dir: pathlib.Path, dist_dir: pathlib.Path,
                    build_id: str = "") -> None:
    """单文件合并页：两份报告以 srcdoc 内嵌，不依赖相对路径。"""
    import html as _html

    scr_report = _dated_report(scr_dir, "选指报告")
    dist_report = _dated_report(dist_dir, "估值分布")
    scr_html = scr_report.read_text(encoding="utf-8") if scr_report.exists() else "<h1>选指报告缺失</h1>"
    dist_html = dist_report.read_text(encoding="utf-8") if dist_report.exists() else "<h1>估值分布报告缺失</h1>"
    # 单文件内嵌两份文档，但用 JSON 文本保存，激活页签才注入 iframe，避免首屏解析两份 DOM。
    scr_json = json.dumps(scr_html, ensure_ascii=False).replace("</", "<\\/")
    dist_json = json.dumps(dist_html, ensure_ascii=False).replace("</", "<\\/")
    counts = {}
    try:
        counts = json.loads((scr_dir / "results.json").read_text(encoding="utf-8"))["counts"]
    except Exception:  # noqa: BLE001
        pass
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
  <h1>估值分布与选指报告 <span class="date">{report_date}</span></h1>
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
        "选指报告: " + str(scr_report) + "\n估值分布: " + str(dist_report) + "\n",
        encoding="utf-8")


def _run_parallel(scr_dir: pathlib.Path, dist_dir: pathlib.Path,
                  workers: int, focus: str, resume: bool = False) -> tuple[int, int]:
    """两个子进程并行；各自写自己的报告目录，互不覆盖。"""
    import subprocess
    env = os.environ.copy()
    env["IIA_ATLAS_CHILD"] = "1"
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


def main(argv: list[str] | None = None) -> int:
    trigger, out, workers, refresh = _parse(argv)
    date = f"{dt.date.today():%Y%m%d}"
    scr_dir = BASE / "reports_screen" / date
    dist_dir = BASE / "reports_distribution" / date
    out.mkdir(parents=True, exist_ok=True)
    import snapshot
    targets = None
    if not refresh:
        try:
            targets = snapshot.detect_targets()
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ 目标日探测失败：{type(e).__name__}: {e}", flush=True)
    _bid = build_id.compute(targets, _cache_fingerprint())
    # 数据快照未变且报告已覆盖目标日时，才复用。
    if not refresh and _cache_can_reuse(out, scr_dir, dist_dir, trigger) and _targets_ok(out, targets):
        _write_combined(out, trigger, scr_dir, dist_dir, build_id=_bid)
        print(f"合并报告：{_dated_report(out, '估值分布与选指报告')}（数据快照未变，复用）")
        return 0
    print(f"=== 单快照预取（{date}）===", flush=True)
    _old_bid = os.environ.get("IIA_BUILD_ID")
    os.environ["IIA_BUILD_ID"] = _bid
    _old_end = os.environ.get("IIA_DATA_END")
    _old_area_ends = {a: os.environ.get(f"IIA_DATA_END_{a.upper()}") for a in ("cn", "hk", "us")}
    if targets:
        os.environ["IIA_DATA_END"] = max(targets.values()).isoformat()
        for _a, _d in targets.items():
            os.environ[f"IIA_DATA_END_{_a.upper()}"] = _d.isoformat()
    # v299：预取阶段关闭镜像双写。主缓存已足够 screen/distribution 复用，
    # 镜像可由 cache_gc 的离线回落路径替代；否则每只指数要序列化/写两份全量。
    _prev_mirror = os.environ.get("IIA_CACHE_MIRROR")
    os.environ["IIA_CACHE_MIRROR"] = "0"
    try:
        snapshot.warm_daily(workers, targets=targets)
    finally:
        if _prev_mirror is None:
            os.environ.pop("IIA_CACHE_MIRROR", None)
        else:
            os.environ["IIA_CACHE_MIRROR"] = _prev_mirror
    focus = "all"
    if "低估高估" in trigger or "高估低估" in trigger:
        focus = "both"
    elif "低估" in trigger:
        focus = "low"
    elif "高估" in trigger:
        focus = "high"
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
        if rc1 not in (0, 3):
            print(f"❌ 选指失败，退出码 {rc1}", file=sys.stderr)
            return rc1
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
            return rc2
    else:
        print(f"=== 功能二 + 功能一并行（{date}）===", flush=True)
        rc1, rc2 = _run_parallel(scr_dir, dist_dir, workers, focus, resume=not refresh)
        if rc1 not in (0, 3, 4) or rc2 != 0:
            print(f"❌ 子任务失败：screen={rc1} distribution={rc2}", file=sys.stderr)
            return rc1 if rc1 not in (0, 3, 4) else rc2
    _write_combined(out, trigger, scr_dir, dist_dir, build_id=_bid)
    _write_meta(out, scr_dir, dist_dir, trigger, build_id=_bid)
    if _old_end is None:
        os.environ.pop("IIA_DATA_END", None)
    else:
        os.environ["IIA_DATA_END"] = _old_end
    for _a, _v in _old_area_ends.items():
        if _v is None:
            os.environ.pop(f"IIA_DATA_END_{_a.upper()}", None)
        else:
            os.environ[f"IIA_DATA_END_{_a.upper()}"] = _v
    if _old_bid is None:
        os.environ.pop("IIA_BUILD_ID", None)
    else:
        os.environ["IIA_BUILD_ID"] = _old_bid
    try:
        (out / "build_info.json").write_text(json.dumps({
            "build_id": _bid,
            "version": (BASE / "VERSION").read_text(encoding="utf-8").strip(),
            "targets": {k: str(v) for k, v in (targets or {}).items()},
            "cache_fingerprint": _cache_fingerprint(),
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        }, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    except Exception:
        pass
    # 事件触发：只读检查，不删除任何东西；失败不影响本次报告。
    try:
        import hygiene
        _h = hygiene.check(quiet=True)
        if _h.errors:
            print("⚠️ hygiene 检查发现安全风险：" + "；".join(_h.errors[:3]))
    except Exception:
        pass
    print(f"合并报告：{_dated_report(out, '估值分布与选指报告')}")
    print(f"选指报告：{_dated_report(scr_dir, '选指报告')}")
    print(f"估值分布：{_dated_report(dist_dir, '估值分布')}")
    return 0


def _cli() -> int:
    """命令行收尾（v384）：成功或异常结束都强制跑一次本地卫生清理。

    只挂在 __main__，测试直接调用 atlas.main() 不会触发；IIA_NO_AUTO_CLEANUP=1 可显式关闭。
    主流程成功但清理失败 → 非零退出，绝不把部分失败报成完成。
    """
    rc = 1
    try:
        rc = main()
    finally:
        try:
            import iia_cleanup
            res = iia_cleanup.auto_cleanup("atlas")
            iia_cleanup.report_auto(res)
            if not res.get("ok", False) and rc == 0:
                rc = 1
        except Exception as e:  # noqa: BLE001
            print(f"  ✗ 本地清理异常：{type(e).__name__}: {e}")
            if rc == 0:
                rc = 1
    return rc


if __name__ == "__main__":
    raise SystemExit(_cli())
