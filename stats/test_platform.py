#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v78 平台/回归测试：跨平台崩溃、结论单位、路由、缓存后端、版本、凭据闸门。

这些测试针对的是 2026-10-22 复查确认的缺陷，且**不依赖网络、不依赖 git、
不需要写真实用户目录**（沙箱/Windows 都能跑）。与 `test_stats.py` 的分工：
test_stats 锁统计口径；本文件锁「程序在真实平台上能不能起来、结论单位对不对」。
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import uuid

import pytest

BASE = pathlib.Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))


@pytest.fixture()
def tmp():
    """不用 pytest 的 tmp：DSH/Windows 沙箱会拒绝 mkdtemp 出来的目录。

    改用仓库内 `.test_tmp/<uuid>`（makedirs+写是允许的），跑完清理。
    这样测试在受限沙箱里也能跑——这正是 v78 要证明的「跨平台可验证」。
    """
    root = BASE / ".test_tmp"
    root.mkdir(exist_ok=True)
    d = root / uuid.uuid4().hex
    d.mkdir()
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _py(code: str, *, env_extra: dict | None = None, cwd: pathlib.Path | None = None):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(BASE) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if env_extra:
        env.update(env_extra)
    return subprocess.run([sys.executable, "-c", code], cwd=str(cwd or BASE), env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


# ---------------------------------------------------------------- 1. Python 3.12+ 入口
def test_fresh_interpreter_can_import_run():
    """全新进程 `import run` 必须成功。

    旧实现 stats/tradingcal.py 用 spec_from_file_location("_stdlib_calendar")
    加载 stdlib calendar，未注册 sys.modules；Python 3.12+ 触发
    `KeyError: '_stdlib_calendar'`，`python analyze.py` 在 import 阶段就崩。
    pytest 自己先 import 了 calendar，所以测试一直是绿的——必须用新进程测。
    """
    r = _py("import run; print(run._read_version())")
    assert r.returncode == 0, f"stdout={r.stdout}\nstderr={r.stderr}"


def test_analyze_help_in_fresh_interpreter():
    env = dict(os.environ)
    env["PYTHONPATH"] = str(BASE)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    r = subprocess.run([sys.executable, str(BASE / "analyze.py"), "--help"],
                       cwd=str(BASE), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stderr
    assert "沪深300" in (r.stdout or "") or "usage" in (r.stdout or "")


# ---------------------------------------------------------------- 2. 中文 Windows / 管道编码
def test_utf8_stdio_survives_gbk_console():
    """GBK 控制台 + 管道下，emoji/生僻字不得把程序打崩。

    旧实现有 330 处 emoji 输出、0 处 reconfigure：中文 Windows 上
    `python selfcheck.py | ...` 直接 UnicodeEncodeError；
    而 precommit_check 正是用管道调 selfcheck → 自检永远红。
    """
    r = _py("import config; config.ensure_utf8_stdio(); print('✅ 中文 ✓')",
            env_extra={"PYTHONIOENCODING": "gbk"})
    assert r.returncode == 0, r.stderr
    assert "✅" in r.stdout


def test_subprocess_calls_declare_utf8():
    """闸门里用 `text=True` 捕获子进程输出时必须显式 encoding，否则父进程 GBK 下解码失败。"""
    for name in ("precommit_check.py", "check_no_secret.py"):
        src = (BASE / name).read_text(encoding="utf-8")
        if "text=True" in src:
            assert 'encoding="utf-8"' in src, f"{name}: capture_output=True, text=True 缺少 encoding"


# ---------------------------------------------------------------- 3. 回测结论单位
def test_backtest_verdict_uses_annualized_units():
    """「跑赢/跑输」必须年化 vs 年化。

    旧实现 `r.xirr > r.bh_return`：年化 12.64% 与累计 422.03% 比大小，
    合成样本实际 3/4 跑赢，报告却印「四套口径全部跑输」。
    """
    import report_backtest as rb
    ann = rb.annualized_return(4.2203, 7279)          # 7279 自然日
    assert ann is not None and abs(ann - 0.0865) < 0.001, ann
    assert rb.annualized_return(0.0, 252) == pytest.approx(0.0, abs=1e-12)
    assert rb.annualized_return(None, 252) is None
    assert rb.annualized_return(-2.0, 252) is None       # 非法累计亏损
    src = (BASE / "report_backtest.py").read_text(encoding="utf-8")
    # v146：基准改用“首笔买入日 → 期末”的同起始窗口，不能再用全样本首日
    assert 'bh_same_start' in src, "基准必须使用同起始窗口"
    assert "_ann_bh" in src, "年化换算入口缺失"
    # 只查「真代码行」：注释里会引用旧写法作反面教材，不能把注释当违规。
    code = [ln for ln in src.splitlines() if not ln.lstrip().startswith("#")]
    assert not any("r.xirr > r.bh_return" in ln for ln in code), "旧的一年化/累计直接比较又回来了"


# ---------------------------------------------------------------- 4. 路由：area 必须显式传
def test_area_routing_is_explicit_not_guessed():
    """39/557 个 cn 字母代码（H30184/H11052…）按代码形状会被猜成 hk。

    因此 run.py 必须把清单解析出的 area 传给数据层；代码形状推断只作兜底。
    """
    import config
    assert config.route_of("cn").area == "cn"
    assert config.route_of_code("H30184").area == "hk"     # 猜错的根源
    src = (BASE / "run.py").read_text(encoding="utf-8")
    assert src.count("area=area") >= 4, "数据层取数调用必须带 area"


# ---------------------------------------------------------------- 5. 缓存后端
def test_precompute_reads_json_and_reports_parquet_without_pyarrow(tmp, monkeypatch):
    import config
    import precompute
    monkeypatch.setattr(config, "CACHE_DIR", tmp / "cache")
    d = precompute.partition_dir("cn", "000300")
    d.mkdir(parents=True)
    (d / "fundamental.json").write_text(json.dumps([{"cp": 1}]), encoding="utf-8")
    assert precompute.load("cn", "000300", "fundamental") == [{"cp": 1}]

    if not precompute._HAS_PARQUET:
        (d / "fundamental.parquet").write_bytes(b"PAR1fake")
        # 有 JSON 回落时优先读 JSON（上面已断言），删掉 JSON 后才应明确报缺 pyarrow
        (d / "fundamental.json").unlink()
        with pytest.raises(RuntimeError) as ei:
            precompute.load("cn", "000300", "fundamental")
        assert "pyarrow" in str(ei.value)


# ---------------------------------------------------------------- 6. token 发现
def test_token_json_candidate_is_read(tmp, monkeypatch):
    """`~/.lixinger/token.json`（WorkBuddy 等工具写入）必须被识别。

    旧候选清单漏了它：本机明明有一颗活 token，token_status() 报「未配置」，
    新对话第一步就失败——这是「跨对话做不到」的可复现实例。
    """
    import config
    import token_pool
    p = tmp / "token.json"
    p.write_text(json.dumps({"token": "x" * 36}), encoding="utf-8")
    monkeypatch.delenv(config.TOKEN_ENV, raising=False)
    monkeypatch.setattr(config, "TOKEN_FILE_CANDIDATES", ())
    monkeypatch.setattr(config, "TOKEN_JSON_CANDIDATES", (p,))
    monkeypatch.setattr(token_pool, "MAIN", tmp / "nope")
    assert config.read_token() == "x" * 36


# ---------------------------------------------------------------- 7. 安全：过时公开 vault 入口已清理
def test_obsolete_public_vault_entries_removed():
    """旧 AI 清单和公开密文恢复实现不得回归，运行代码也不得再引用它们。"""
    assert not (BASE / "gitee_vault.py").exists(), "旧公开密文恢复模块又出现了"
    assert not (BASE / ".index-skill.json").exists(), "过时的 Agent 入口清单又出现了"
    for name in ("data_source.py", "install.py"):
        src = (BASE / name).read_text(encoding="utf-8")
        assert "gitee_vault" not in src, f"{name} 仍在引用已删除的 gitee_vault"
    src = (BASE / "keystore.py").read_text(encoding="utf-8")
    assert "import gitee_vault" not in src, "keystore.py 仍在导入已删除的 gitee_vault"


def test_version_hash_ignores_git_metadata():
    """版本锁只覆盖交付文件；提交后 .git/index、refs 变化不得把锁打坏。"""
    import version_consistency as vc
    assert ".git" in vc.EXCLUDE_DIRS


def test_boot_key_fails_closed_without_secret(tmp, monkeypatch):
    """没有 IIA_BOOT_KEY / ~/.lixinger_boot 时必须报错，绝不回落到公开常量。"""
    import keystore
    monkeypatch.delenv(keystore.BOOT_ENV, raising=False)
    monkeypatch.setattr(keystore, "BOOT_FILE", tmp / "nope")
    with pytest.raises(RuntimeError) as ei:
        keystore.boot_key()
    assert "IIA_BOOT_KEY" in str(ei.value)


# ---------------------------------------------------------------- 8. 版本单一真源
def test_version_is_single_source():
    ver = int((BASE / "VERSION").read_text(encoding="utf-8").strip())
    man = json.loads((BASE / "manifest.json").read_text(encoding="utf-8"))
    assert man["version"] == ver, "manifest.version 与 VERSION 不一致"
    skill = (BASE / "SKILL.md").read_text(encoding="utf-8")
    import re
    m = re.search(r"(?m)^version:\s*(\d+)\s*$", skill)
    assert m, "SKILL.md frontmatter 缺少 version"
    assert int(m.group(1)) == ver, f"SKILL.md version={m.group(1)} ≠ VERSION={ver}"


def test_critical_docs_runtime_facts_are_current():
    """关键文档不许停留在旧口径/旧日期：生成块、数值与日期必须随现行代码。"""
    import docs_current

    errors = docs_current.check()
    assert not errors, "\n".join(errors)


def test_version_bump_refreshes_all_release_dates(tmp, monkeypatch):
    """升版必须刷新架构方案首/尾注与论证记录日期；同版本重复同步保持幂等。"""
    import datetime as dt
    import shutil
    import release
    import docs_current
    import version_consistency

    for name in ("VERSION", "manifest.json", "SKILL.md", "指数投资分析Skill方案.md", "论证过程记录.md"):
        shutil.copy2(BASE / name, tmp / name)
    old = int((tmp / "VERSION").read_text(encoding="utf-8").strip())
    new = old + 1
    monkeypatch.setattr(release, "BASE", tmp)
    monkeypatch.setattr(release, "VERSION_FILE", tmp / "VERSION")
    monkeypatch.setattr(release, "MANIFEST", tmp / "manifest.json")
    monkeypatch.setattr(release, "PLAN", tmp / "指数投资分析Skill方案.md")
    monkeypatch.setattr(release, "RECORD", tmp / "论证过程记录.md")
    monkeypatch.setattr(docs_current, "write_all", lambda: None)
    monkeypatch.setattr(version_consistency, "write_lock", lambda: None)

    release.sync_version(new)
    today = dt.date.today().isoformat()
    plan = (tmp / "指数投资分析Skill方案.md").read_text(encoding="utf-8")
    record = (tmp / "论证过程记录.md").read_text(encoding="utf-8")
    plan_lines = plan.splitlines()
    head_at = next((i for i, ln in enumerate(plan_lines[1:], 1)
                    if ln.startswith(">") or ln.startswith("##")), len(plan_lines))
    assert f"**版本 {new}**（{today}）" in plan_lines[:head_at]
    assert f"*版本 **{new}**（{today}）。" in plan.splitlines()[-1]
    assert f"> **版本 {new}**（{today}）" in record
    assert json.loads((tmp / "manifest.json").read_text(encoding="utf-8"))["version"] == new

    snapshot = {name: (tmp / name).read_bytes() for name in
                ("VERSION", "manifest.json", "SKILL.md", "指数投资分析Skill方案.md", "论证过程记录.md")}
    release.sync_version(new)  # 同版本重复同步不得改写任一交付文档的字节
    for name, expected in snapshot.items():
        assert (tmp / name).read_bytes() == expected, name


def test_append_changelog_keeps_latest_entry_intact(tmp, monkeypatch):
    """新条目必须插在旧版本标题之前，不能拆开上一条标题与正文。"""
    import release

    changelog = tmp / "CHANGELOG.md"
    monkeypatch.setattr(release, "CHANGELOG", changelog)
    original = "## v1 · 2026-01-01\n\n旧版本正文。\n\n改动文件：\n- `a.py`\n"
    changelog.write_text(original, encoding="utf-8")
    release.append_changelog(2, "新版本正文", ["b.py"])
    text = changelog.read_text(encoding="utf-8")
    assert text.startswith("## v2 · ")
    assert text.index("新版本正文") < text.index(original)
    assert text.endswith(original), "旧版本标题与正文不得被新条目拆开"


# ---------------------------------------------------------------- 9. 凭据闸门在无 git 时仍工作
def test_secret_scan_works_without_git(tmp, monkeypatch):
    import check_no_secret
    monkeypatch.setattr(check_no_secret, "BASE", tmp)
    (tmp / "leak.py").write_text(
        'token = "12345678-1234-4123-8123-123456789012"\n', encoding="utf-8")
    problems = check_no_secret.check()
    assert problems, "无 git / 小目录回落到遍历后，凭据扫描必须仍能命中"


# ---------------------------------------------------------------- 10. v79：口径与展示

def test_absolute_values_in_header_v93():
    """v93 页头：PE/PB/PS 各一个框（绝对值 + 分位 + 五分区）；口径说明并入必读声明。"""
    import datetime as dt
    import report as report_mod
    d = report_mod.ReportData(
        code="000300", name="沪深300", latest_date=dt.date(2026, 10, 21),
        latest_pct={"PE": 0.35, "PB": 0.28, "PS": 0.31},
        latest_zone={"PE": "中区", "PB": "次低区", "PS": "中区"},
        latest_value={"PE": 12.34, "PB": 1.23, "PS": 1.45, "DYR": 3.21},
        data_through=dt.date(2026, 10, 21))
    html = report_mod.render_header(d)
    for kw in ("PE-TTM", "PB-TTM", "PS-TTM", "12.34 倍", "1.45 倍", "3.21%"):
        assert kw in html, kw
    decl = report_mod.render_declarations(d)
    # v130 用户要求：数据来源/数据截止、扩张窗口说明从必读声明移除
    assert "扩张窗口" not in decl and "数据来源" not in decl
    assert "PERCENTRANK.INC" not in decl


def test_no_rolling_window_claim():
    """实现是扩张窗口（方案原文），不得再写「滚动窗口/滚动分位」。"""
    import config
    assert any("扩张" in x for x in config.DECLARATIONS), "固定声明必须写清扩张窗口"
    src = (BASE / "report.py").read_text(encoding="utf-8")
    assert "滚动窗口" not in src
    # 允许「不是近 100 日滚动分位」这种否定式说明；禁止的是把它当成事实口径
    assert "分位按滚动" not in src and "按滚动分位" not in src


def test_effective_n_windows_counts_occupied_windows():
    """v79：独立窗口数必须按 exit_date 数「真正被占用的不重叠窗口」。"""
    import datetime as dt
    import stats.stats_hold as sh

    def tr(sig, ex):
        return sh.Trade(signal_date=sig, buy_date=sig + dt.timedelta(days=1),
                        exit_date=ex, quarters=1, ret_price=0.0,
                        buy_cp=1.0, exit_cp=1.0)

    # 连续 3 个交易日买入、都持有约 3 个月：只占 1 个不重叠窗口
    trades = [tr(dt.date(2020, 1, 2), dt.date(2020, 4, 2)),
              tr(dt.date(2020, 1, 3), dt.date(2020, 4, 3)),
              tr(dt.date(2020, 1, 6), dt.date(2020, 4, 6))]
    blk = sh.summarize(trades, bootstrap_rounds=50)
    assert blk.n_windows == 1, blk.n_windows

    # 相隔一年的 3 笔：占 3 个窗口
    trades2 = [tr(dt.date(2020, 1, 2), dt.date(2020, 4, 2)),
               tr(dt.date(2021, 1, 4), dt.date(2021, 4, 4)),
               tr(dt.date(2022, 1, 4), dt.date(2022, 4, 4))]
    blk2 = sh.summarize(trades2, bootstrap_rounds=50)
    assert blk2.n_windows == 3, blk2.n_windows
    assert blk2.n_effective >= blk2.n_windows


def test_gitless_install_fallback_wired():
    """没有 git 时安装/更新必须回落到 remote_sync（v79）。"""
    inst = (BASE / "install.py").read_text(encoding="utf-8")
    boot = (BASE / "bootstrap.py").read_text(encoding="utf-8")
    rs = (BASE / "remote_sync.py").read_text(encoding="utf-8")
    assert "def download_to(" in rs
    assert "download_to" in inst and "remote_sync" in inst
    assert "download_to" in boot and "remote_sync" in boot


# ---------------------------------------------------------------- 11. v79：跨平台字节一致性

def test_text_files_use_lf_and_release_preserves_lf():
    """同一版本在不同平台必须产出相同字节（文档指纹/版本号依赖字节）。"""
    for name in ("VERSION", "manifest.json", "SKILL.md", "指数投资分析Skill方案.md", "论证过程记录.md"):
        raw = (BASE / name).read_bytes()
        assert b"\r\n" not in raw, f"{name} 含 CRLF：Windows/Linux 会产出不同指纹"
    ver = (BASE / "VERSION").read_bytes()
    assert ver == str(int(ver)).encode() + b"\n", ver
    rel = (BASE / "release.py").read_text(encoding="utf-8")
    assert 'encoding="utf-8", newline=""' in rel, "release.py 写版本载体必须显式 newline=''"


# ---------------------------------------------------------------- 12. v80：不猜 / 批量 / 缓存血缘

def test_fuzzy_resolution_never_guesses():
    """③/④ 级模糊匹配唯一命中也不许静默认（v80 修 04-industry P0-2）。

    旧实现 `中证100`→中证1000（数字截断）、`银行`→银行AH（行业裸词）；
    现在唯一例外是「候选名 = 输入 + 指数/全收益/净收益」（去尾字，不改变所指）。
    """
    import index_universe as iu
    items = [iu.IndexInfo(area="cn", code="000300", name="沪深300"),
             iu.IndexInfo(area="cn", code="000852", name="中证1000"),
             iu.IndexInfo(area="cn", code="399986", name="中证银行"),
             iu.IndexInfo(area="cn", code="399997", name="中证白酒")]
    uni = iu.Universe(items)
    for raw in ("中证100", "银行", "沪深"):
        try:
            hit, how = uni.resolve(raw)
        except iu.AmbiguousIndex:
            continue
        raise AssertionError(f"「{raw}」被静默解析成 {hit.code} {hit.name}（{how}）")
    hit, _ = uni.resolve("沪深300")
    assert hit.code == "000300"
    hit, _ = uni.resolve("中证白酒指数")      # 去尾字：不改变所指，允许
    assert hit.code == "399997"


def test_cache_meta_and_tamper_detection(tmp, monkeypatch):
    """缓存 sidecar：写入记录 sha256；篡改后必须被检出（v80）。"""
    import config
    import precompute
    monkeypatch.setattr(config, "CACHE_DIR", tmp / "cache")
    r = precompute.save("cn", "000300", "fundamental", [{"cp": 1}, {"cp": 2}])
    assert r.ok
    meta = precompute.read_meta("cn", "000300", "fundamental")
    assert meta and meta["rows"] == 2 and meta["sha256"], meta
    ok, msg = precompute.verify_cache("cn", "000300", "fundamental")
    assert ok is True, msg
    path = precompute._paths("cn", "000300", "fundamental")[0]
    path.write_text("[]", encoding="utf-8")
    ok2, msg2 = precompute.verify_cache("cn", "000300", "fundamental")
    assert ok2 is False and "改动" in msg2, (ok2, msg2)


def test_precompute_cli_help():
    import subprocess
    r = subprocess.run([sys.executable, str(BASE / "precompute.py"), "--help"],
                       cwd=str(BASE), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode == 0
    assert "coverage" in r.stdout and "warmup" in r.stdout


def test_buy_value_range_rendered():
    """买入区间必须能读出「历史估值区间」（v80）。"""
    import report as report_mod
    import stats.stats_hold as sh
    d = report_mod.ReportData(
        buy_window={"PE": (0.19, 0.21)}, buy_window_hits={"PE": 3},
        window_blocks={("PE", 1): sh.IndicatorBlock()},
        latest_pct={"PE": 0.20}, latest_value={"PE": 12.0},
        buy_value_range={"PE": (10.0, 11.0)})
    html = report_mod.render_buy_window(d)
    assert "11.00 倍" in html or "10.00–11.00" in html, html[:500]


def test_technical_status_removed_from_declarations():
    """v93：必读声明只留数据源/口径/固定声明；不再单列「本次数据状态」。"""
    import report as report_mod
    d = report_mod.ReportData(backend="json",
                              cache_status=["fundamental 缓存：2026-10-22 写入，3 行"],
                              token_status={"configured": True, "source": "file"},
                              degraded_note="token 轮换：公开密文恢复已禁用")
    html = report_mod.render_declarations(d)
    assert "数据来源" not in html and "扩张窗口" not in html
    # v166：必读声明整段已按用户要求删除；无指标适用性备注时应为空。
    assert html.strip() == ""
    assert "名义 N" not in html and "历史统计不构成任何投资建议" not in html
    for banned in ("本次数据状态", "缓存：", "token", "以下段落数据不足"):
        assert banned not in html, banned


# ---------------------------------------------------------------- 13. v81：增量缓存 / 权限 / 价格线 / CI

def test_incremental_merge_rows_dedup_and_sorted():
    """增量缓存拼接：新行覆盖旧行、按日期升序、不重复。"""
    import data_source as ds
    old = [{"date": "2026-10-20", "cp": 1}, {"date": "2026-10-21", "cp": 2}]
    new = [{"date": "2026-10-21", "cp": 3}, {"date": "2026-10-22", "cp": 4}]
    merged = ds._merge_daily_rows(old, new)
    assert [r["date"] for r in merged] == ["2026-10-20", "2026-10-21", "2026-10-22"]
    assert merged[1]["cp"] == 3, "新行必须覆盖旧行"
    assert ds._merge_daily_rows([], []) == []


def test_secure_io_harden_never_raises(tmp):
    """权限加固失败（如沙箱/ACL 受限）不得让主流程崩。"""
    import secure_io
    p = tmp / "token.txt"
    p.write_text("x", encoding="utf-8")
    used = secure_io.harden(p)
    assert used in ("chmod", "icacls", "none")
    assert "Windows" in secure_io.describe() or "POSIX" in secure_io.describe()


def test_ci_check_help_and_quick(tmp):
    import subprocess
    h = subprocess.run([sys.executable, str(BASE / "ci_check.py"), "--help"],
                       cwd=str(BASE), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert h.returncode == 0 and "ci_check" in h.stdout
    # 低08：--quick 在隔离副本中跑（先让副本的文档记账/版本锁与副本树自洽），
    # 不依赖真实工作树是否干净。
    copy_dir = _refresh_copy_state(_copy_for_gate(tmp))
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp),
           "PYTHONDONTWRITEBYTECODE": "1"}
    q = subprocess.run([sys.executable, str(copy_dir / "ci_check.py"), "--quick"],
                       cwd=str(copy_dir), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=900)
    assert q.returncode == 0, (q.stdout + q.stderr)[-1200:]


def test_price_range_removed_in_v96():
    """v96：按用户要求删除「点位区间/不是价格预测」整段，只留分位与历史估值区间。"""
    import report as report_mod
    import stats.stats_hold as sh
    d = report_mod.ReportData(
        buy_window={"PE": (0.19, 0.21)}, buy_window_hits={"PE": 3},
        window_blocks={("PE", 1): sh.IndicatorBlock()},
        latest_pct={"PE": 0.20}, latest_value={"PE": 12.0},
        buy_value_range={"PE": (10.0, 11.0)},
        latest_cp=4000.0, buy_price_range={"PE": (3333.3, 3666.7)})
    html = report_mod.render_buy_window(d)
    assert "对应指数点位约" not in html
    assert "不是价格预测" not in html
    assert "10.00–11.00 倍" in html and "按每个落窗交易日取 min–max" in html


# ---------------------------------------------------------------- 14. v82：私有渠道 token / 统一 CLI / 服务端

def test_token_restore_parse_plain_and_json():
    import token_restore as tr
    uuid = "12345678-1234-4123-8123-123456789012"
    assert tr.parse_token(uuid) == uuid
    assert tr.parse_token('{"token": "%s"}' % uuid) == uuid
    assert tr.parse_token('lixinger_tokens=%s' % uuid) == uuid
    assert tr.parse_token("") is None
    assert tr.mask(uuid).startswith("1234")


def test_token_restore_from_file_url(tmp, monkeypatch):
    """私有渠道恢复：IIA_TOKEN_FILE 指向本机私有文件 → 安装到临时 token 池。"""
    import token_restore as tr
    src = tmp / "private_token.txt"
    src.write_text('{"token": "12345678-1234-4123-8123-123456789012"}',
                   encoding="utf-8")
    dest = tmp / "tokens"
    monkeypatch.setattr(tr, "TOKEN_FILE", dest)
    monkeypatch.delenv("LIXINGER_TOKEN", raising=False)
    monkeypatch.setenv(tr.ENV_FILE, str(src))
    monkeypatch.delenv(tr.ENV_URL, raising=False)
    ok, msg = tr.auto_restore()
    assert ok, msg
    assert dest.read_text(encoding="utf-8").strip() == "12345678-1234-4123-8123-123456789012"
    # file:// 来源也可用（测试用；生产只建议 https）
    monkeypatch.delenv(tr.ENV_FILE)
    monkeypatch.setenv(tr.ENV_URL, src.as_uri())
    monkeypatch.setenv(tr.ENV_ALLOW_FILE, "1")
    ok2, msg2 = tr.auto_restore()
    assert ok2, msg2


def test_iia_cli_help_and_version():
    import subprocess
    for args in (["help"], ["version"]):
        r = subprocess.run([sys.executable, "-m", "iia", *args], cwd=str(BASE),
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
        assert r.returncode == 0, (r.stdout + r.stderr)[-500:]
    h = subprocess.run([sys.executable, "-m", "iia", "help"], cwd=str(BASE),
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60)
    assert "sync" in h.stdout and "preflight" in h.stdout


def test_serve_health_and_index():
    """本机服务端（手机/平板纯浏览器路径）：/ 与 /healthz 可用。"""
    import subprocess
    import threading
    import time
    import urllib.request
    import serve

    httpd = serve.ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    port = httpd.server_port
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        time.sleep(0.2)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=10) as r:
            data = json.loads(r.read().decode("utf-8"))
            assert data["ok"] is True
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as r:
            body = r.read().decode("utf-8")
            assert "指数投资分析" in body and "/analyze" in body
    finally:
        httpd.shutdown()
        httpd.server_close()


# ---------------------------------------------------------------- 15. v83：零手动开场

def test_token_restore_export_then_import(tmp, monkeypatch):
    """导出（给私有网盘）→ 导入（新沙箱）闭环。"""
    import token_restore as tr
    tok = "12345678-1234-4123-8123-123456789012"
    src = tmp / "tokens"
    src.write_text(tok + "\n", encoding="utf-8")
    monkeypatch.setattr(tr, "TOKEN_FILE", src)
    monkeypatch.delenv("LIXINGER_TOKEN", raising=False)
    out = tmp / "lixinger_token.txt"
    assert tr.main(["--export", str(out)]) == 0
    assert out.read_text(encoding="utf-8").strip() == tok
    dest = tmp / "newtokens"
    monkeypatch.setattr(tr, "TOKEN_FILE", dest)
    assert tr.main(["--from-file", str(out)]) == 0
    assert dest.read_text(encoding="utf-8").strip() == tok


def test_session_start_help_and_ready_json():
    import os
    import subprocess
    h = subprocess.run([sys.executable, str(BASE / "session_start.py"), "--help"],
                       cwd=str(BASE), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert h.returncode == 0 and "session_start" in h.stdout
    env = dict(os.environ, LIXINGER_TOKEN="x" * 36, IIA_NO_AUTO_CLEANUP="1")
    r = subprocess.run([sys.executable, str(BASE / "session_start.py"),
                        "--no-update", "--no-preflight", "--json"],
                       cwd=str(BASE), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode == 0, (r.stdout + r.stderr)[-800:]
    assert '"ready": true' in r.stdout.lower()


def test_auto_md_documents_platform_limits():
    t = (BASE / "AUTO.md").read_text(encoding="utf-8")
    for kw in ("WorkBuddy", "千问", "session_start.py", "IIA_TOKEN_URL", "仍然需要人的地方"):
        assert kw in t, f"AUTO.md 缺少 {kw}"


def test_workbuddy_contract_is_generated_from_single_sources_and_has_unified_routing():
    """WorkBuddy 说明必须随版本/触发词生成，两类入口不得互相打架。"""
    import docs_current
    import triggers
    t = (BASE / "WORKBUDDY.md").read_text(encoding="utf-8")
    assert f"版本：**v{docs_current._version()}**" in t
    for kw in ("python analyze.py <原词>", "python atlas.py <原词>",
               "python workbuddy_gate.py", "--token-file", "返回0才可继续",
               "token_probe.py --area hk", "功能三未触发"):
        assert kw in t, f"WORKBUDDY.md 缺少 {kw}"
    for old in ("screen.py --screen-only", "distribution.py --distribution-only"):
        assert old not in t, f"WORKBUDDY.md 仍含旧的分叉入口：{old}"
    for word in triggers.FEATURE1_ORDER + triggers.FEATURE2_ORDER:
        assert word in t, f"WORKBUDDY.md 未从 triggers.py 生成触发词：{word}"
    assert "git reset --hard" in t and "不要用" in t


def test_install_registered_thin_skill_covers_both_routes_and_points_to_current_contract(
        tmp, monkeypatch):
    import install
    monkeypatch.setattr(install, "SKILLS_HOME", tmp / "skills")
    target = install.step_register(BASE)
    body = (target / "SKILL.md").read_text(encoding="utf-8")
    ver = (BASE / "VERSION").read_text(encoding="utf-8").strip()
    assert f"version: {ver}" in body
    for kw in ("python atlas.py", "python analyze.py", "WORKBUDDY.md",
               "workbuddy_gate.py", "--token-file", "只有返回0才能继续",
               "不要单独调用 screen.py", "不要反问"):
        assert kw in body, f"注册副本缺少 {kw}"
    assert "功能一 → python distribution.py" not in body
    assert "curl -fsSL" not in body
    assert "这是唯一来源" not in body


def test_install_existing_repo_aligns_via_non_destructive_pull(monkeypatch):
    """完整 install.py 在已有仓库上仍必须对齐，但走保留本地改动的 pull，不得跳过更新。"""
    import install
    seen = []
    monkeypatch.setattr(install, "_git_available", lambda: False)
    monkeypatch.setattr(install, "_pull_via_remote_sync", lambda root: seen.append(root) or True)
    monkeypatch.chdir(BASE)
    root = install.step_repo()
    assert root == BASE and seen == [BASE]


def test_pull_via_remote_sync_does_not_report_failure_as_success(monkeypatch):
    import install
    import remote_sync as rs
    monkeypatch.setattr(rs, "cmd_pull", lambda args: (_ for _ in ()).throw(RuntimeError("BOOM")))
    assert install._pull_via_remote_sync(BASE) is False


def test_remote_sync_redirect_allows_only_gitee_raw_cdn():
    import email.message
    import urllib.error
    import urllib.request
    import remote_sync as rs
    h = rs._SameOriginHTTPSRedirectHandler()
    headers = email.message.Message()
    req = urllib.request.Request("https://gitee.com/rising-of-the-dragon/index-investment-analysis/raw/main/AGENTS.md")
    target = "https://raw.giteeusercontent.com/rising-of-the-dragon/index-investment-analysis/raw/main/AGENTS.md?signature=x"
    ok = h.redirect_request(req, None, 302, "Found", headers, target)
    assert ok.full_url == target
    for bad in ("https://attacker.example/x", "http://raw.giteeusercontent.com/x",
                "https://raw.giteeusercontent.com:8443/x"):
        with pytest.raises(urllib.error.HTTPError):
            h.redirect_request(req, None, 302, "Found", headers, bad)


# ---------------------------------------------------------------- 16. v84：工程化收尾

def test_no_emoji_output_is_ascii_only():
    import os
    import subprocess
    env = dict(os.environ, IIA_NO_EMOJI="1", PYTHONIOENCODING="gbk")
    r = subprocess.run(
        [sys.executable, "-c",
         "import config; config.ensure_utf8_stdio(); print('✅ 中文 ✓')"],
        cwd=str(BASE), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stderr
    assert "[OK]" in r.stdout and "\u2705" not in r.stdout
    assert "中文" in r.stdout, "中文不能被 ASCII 代理吞掉"


def test_metric_notes_disclosed_for_financial_index():
    import report as report_mod
    import stats.stats_hold as sh
    note = ("指标适用性：本指数属金融行业，PS（市销率）不可比——"
            "金融企业营收口径与工商企业不同。")
    d = report_mod.ReportData(area="cn", metric_notes=[note],
                              buy_window={"PS": (0.19, 0.21)},
                              buy_window_hits={"PS": 3},
                              window_blocks={("PS", 1): sh.IndicatorBlock()},
                              latest_pct={"PS": 0.20}, latest_value={"PS": 2.0})
    decl = report_mod.render_declarations(d)
    assert "金融行业" in decl and "PS" in decl
    bw = report_mod.render_buy_window(d)
    assert "不可比" in bw


def test_serve_auth_and_cache_helpers(tmp, monkeypatch):
    import threading
    import time
    import urllib.error
    import urllib.request
    import serve

    # 缓存 helper
    monkeypatch.setattr(serve, "_CACHE_INDEX", tmp / "index.json")
    fake = tmp / "r.html"
    fake.write_text("<html>ok</html>", encoding="utf-8")
    serve._cache_put("q|real|2026-01-01", fake)
    assert serve._cache_get("q|real|2026-01-01") == fake

    # 鉴权
    old = serve._AUTH_TOKEN
    serve._AUTH_TOKEN = "s3cret"
    httpd = serve.ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    port = httpd.server_port
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        time.sleep(0.2)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=10) as r:
            assert r.status == 200
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10)
            raise AssertionError("未带 token 居然通过了")
        except urllib.error.HTTPError as e:
            assert e.code == 401
        req = urllib.request.Request(f"http://127.0.0.1:{port}/",
                                     headers={"X-Auth-Token": "s3cret"})
        with urllib.request.urlopen(req, timeout=10) as r:
            assert r.status == 200
    finally:
        httpd.shutdown()
        httpd.server_close()
        serve._AUTH_TOKEN = old


def test_engineering_files_exist():
    assert (BASE / "requirements-dev.txt").is_file()
    pc = (BASE / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert "ci_check.py --quick" in pc and "ruff" in pc


# ---------------------------------------------------------------- 17. v85：入口自更新

def test_entry_auto_update_wired():
    """直接输入指数名时，安装副本的入口会先静默拉最新（v85）。"""
    src = (BASE / "analyze.py").read_text(encoding="utf-8")
    for kw in ("IIA_SKIP_AUTOUPDATE", ".iia_sync.json", "os.execv", "remote_sync"):
        assert kw in src, f"analyze.py 缺少入口自更新要素：{kw}"
    rs = (BASE / "remote_sync.py").read_text(encoding="utf-8")
    assert "_save_state(sha" in rs, "download_to 必须写同步状态，否则入口无法判断安装副本"


def test_auto_update_skipped_in_dev_copy():
    """开发副本（无 .iia_sync.json）跑 --help 不应触发网络/更新。"""
    import subprocess
    import time
    t0 = time.time()
    r = subprocess.run([sys.executable, str(BASE / "analyze.py"), "--help"],
                       cwd=str(BASE), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0
    assert time.time() - t0 < 30


def test_install_uses_download_to_and_writes_state():
    """全新安装必须写 .iia_sync.json，否则入口自更新（v85）永远不会触发。"""
    src = (BASE / "remote_sync.py").read_text(encoding="utf-8")
    seg = src[src.index("def cmd_install"):src.index("def _contents_get")]
    assert "download_to(dest" in seg, "cmd_install 必须复用 download_to（含写同步状态）"


def test_download_to_writes_state_into_dest():
    """v87：状态文件必须写进安装目标目录，不是源码目录。"""
    src = (BASE / "remote_sync.py").read_text(encoding="utf-8")
    dl = src[src.index("def download_to"):src.index("def cmd_install")]
    assert "_save_state(sha" in dl and "base=dest" in dl


# ---------------------------------------------------------------- 18. v88：文档与版本一致性

def test_docs_sync_help():
    import subprocess
    r = subprocess.run([sys.executable, str(BASE / "docs_sync.py"), "--help"],
                       cwd=str(BASE), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode == 0 and "docs_sync" in r.stdout
    assert "--pull" in r.stdout and "--build" in r.stdout
    import docs_sync as _ds
    assert "指数投资分析Skill方案" in (_ds.__doc__ or "") and "Gitee" in (_ds.__doc__ or "")


def test_docs_sync_pull_writes_and_backs_up(tmp, monkeypatch):
    import docs_sync as ds
    monkeypatch.setattr(ds, "BASE", tmp)
    monkeypatch.setattr(ds, "_fetch",
                        lambda name, **kw: "# new doc **版本 88**".encode("utf-8"))
    (tmp / "指数投资分析Skill方案.md").write_text("# old **版本 77**", encoding="utf-8")
    (tmp / "VERSION").write_text("88\n", encoding="utf-8")
    rc = ds.cmd_pull()
    assert rc == 0
    assert "版本 88" in (tmp / "指数投资分析Skill方案.md").read_text(encoding="utf-8")
    assert (tmp / "指数投资分析Skill方案.md.bak_v88").is_file(), "旧文档必须先备份"


def test_session_start_version_check_flag():
    import subprocess
    env = dict(__import__("os").environ, LIXINGER_TOKEN="x" * 36, IIA_NO_AUTO_CLEANUP="1")
    r = subprocess.run([sys.executable, str(BASE / "session_start.py"),
                        "--no-update", "--no-preflight", "--no-version-check", "--json"],
                       cwd=str(BASE), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode == 0, (r.stdout + r.stderr)[-600:]
    assert "version_check" in r.stdout and "skipped" in r.stdout


# ---------------------------------------------------------------- 19. v89：WorkBuddy 实测断点

def test_token_pool_file_is_read(tmp, monkeypatch):
    """标准池文件 ~/.lixinger_tokens 必须被 config.read_token() 读到（v89）。"""
    import config
    import token_pool
    pool = tmp / ".lixinger_tokens"
    pool.write_text("12345678-1234-4123-8123-123456789012\n", encoding="utf-8")
    monkeypatch.delenv(config.TOKEN_ENV, raising=False)
    monkeypatch.setattr(config, "TOKEN_FILE_CANDIDATES", (pool,))
    monkeypatch.setattr(config, "TOKEN_JSON_CANDIDATES", ())
    monkeypatch.setattr(token_pool, "MAIN", tmp / "nope")
    assert config.read_token() == "12345678-1234-4123-8123-123456789012"


def test_shellhook_restored_and_never_guesses():
    """_shellhook.py 必须存在；指数词转发、非指数词 127、带路径 127（v89 恢复）。"""
    import subprocess
    hook = BASE / "_shellhook.py"
    assert hook.is_file(), "v78 瘦身误删了 _shellhook.py，敲指数词直接跑会失效"

    def rc(*args):
        return subprocess.run([sys.executable, str(hook), *args], cwd=str(BASE),
                              capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=90).returncode

    assert rc("上证50", "--help") == 0
    assert rc("000016", "--help") == 0
    assert rc("hs300", "--help") == 0
    assert rc("gti", "status") == 127
    assert rc("notanindex") == 127
    assert rc("./report.py") == 127
    assert rc("") == 127


def test_selfcheck_passes_in_clean_repo(tmp):
    """v89/低06：在隔离副本用微型 stats 回归真实跑 selfcheck，避免递归重复全量。"""
    import os
    if os.environ.get("IIA_IN_SELFCHECK"):
        pytest.skip("当前已由 selfcheck 调用，跳过以避免递归")
    import subprocess

    copy_dir = _copy_for_gate(tmp)
    stats_dir = copy_dir / "stats"
    for p in list(stats_dir.iterdir()):
        if p.is_file() and (p.name.startswith("test_") or p.name.endswith("_test.py")):
            p.unlink()
    (stats_dir / "test_selfcheck_smoke.py").write_text(
        "def test_smoke():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    home = tmp / "empty_home"
    home.mkdir()
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home),
           "PYTHONDONTWRITEBYTECODE": "1", "IIA_NO_AUTO_CLEANUP": "1"}
    r = subprocess.run([sys.executable, str(copy_dir / "selfcheck.py")],
                       cwd=str(copy_dir), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180)
    out = (r.stdout or "") + (r.stderr or "")
    assert r.returncode == 0, out[-1500:]
    assert "自动发现 1 个测试文件" in out, out[-800:]
    assert "代码回归通过" in out, out[-800:]


# ---------------------------------------------------------------- 20. v90：只读家目录容错

def test_record_success_survives_unwritable_history(tmp, monkeypatch):
    """家目录只读（DSH 沙箱/容器）时，token 历史记录失败不得影响取数/预检。"""
    import token_pool
    bad = tmp / "histdir"
    bad.mkdir()                      # 用目录占住文件路径 → write_text 必失败
    monkeypatch.setattr(token_pool, "HIST", bad)
    # 不应抛异常
    token_pool.record_success("12345678-1234-4123-8123-123456789012")


# ---------------------------------------------------------------- 21. v91：就绪语义

def test_session_start_ready_state_matches_preflight_semantics():
    """preflight 0=全绿 / 2=可跑有提示 / 1=硬缺口；session_start 必须一致。"""
    import session_start
    assert session_start.ready_state("ok", 0) is True
    assert session_start.ready_state("ok", 2) is True    # 可跑，有提示
    assert session_start.ready_state("ok", 1) is False   # 硬缺口
    assert session_start.ready_state("missing", 0) is False
    assert session_start.ready_state("missing", 2) is False


def test_token_status_counts_json_candidate(tmp, monkeypatch):
    import config
    js = tmp / "token.json"
    js.write_text('{"token": "12345678-1234-4123-8123-123456789012"}', encoding="utf-8")
    monkeypatch.delenv(config.TOKEN_ENV, raising=False)
    monkeypatch.setattr(config, "TOKEN_FILE_CANDIDATES", ())
    monkeypatch.setattr(config, "TOKEN_JSON_CANDIDATES", (js,))
    st = config.token_status()
    assert st["configured"] is True
    assert st["source"] == "file" and str(js) in st["files"]


# ---------------------------------------------------------------- 22. v93：报告改版

def test_report_five_chapters_layout():
    """v93：页头（三框）+ 必读声明 + 五章；技术状态/接口解释整段删除。"""
    import datetime as dt
    import report as report_mod
    d = report_mod.ReportData(
        code="931021", name="家电龙头", full_name="中证家电龙头指数", area="cn",
        latest_date=dt.date(2026, 10, 22), data_through=dt.date(2026, 10, 22),
        latest_pct={"PE": 0.193, "PB": 0.0, "PS": 0.259},
        latest_zone={"PE": "低区", "PB": "低区", "PS": "次低区"},
        latest_value={"PE": 14.24, "PB": 2.36, "PS": 1.15, "DYR": 0.04},
        latest_cp=14470.96)
    h = report_mod.build_html(d)
    chapters = ["编制方案及跟踪基金",
                "历史当下买入不同持有期统计",
                "历史估值五分区不同持有期统计",
                "指数涨跌归因"]
    pos = [h.index(x) for x in chapters]
    assert pos == sorted(pos), "五章必须按顺序出现"
    for kw in ("PE-TTM", "PB-TTM", "PS-TTM"):
        assert kw in h, kw
    assert "必读声明" not in h
    for sid in ("sec-scheme", "sec-hold", "sec-zone", "sec-attr", "sec-backtest"):
        assert f"goSec(&#39;{sid}&#39;)" in h, sid
    for banned in ("本次数据状态", "接口无此字段", "成分股清单：数据不足",
                   "以上段落数据不足"):
        assert banned not in h, banned


def test_report_zone_chart_svg():
    """3.1 必须给出「点位 + 分位」叠加图（内联 SVG，无外部依赖）。"""
    import datetime as dt
    import report as report_mod
    dates = [dt.date(2024, 1, 1) + dt.timedelta(days=i) for i in range(10)]
    d = report_mod.ReportData(
        chart_dates=dates, chart_cp=[100 + i for i in range(10)],
        chart_pct={"PE": [i / 10 for i in range(10)],
                   "PB": [i / 10 for i in range(10)],
                   "PS": [i / 10 for i in range(10)]})
    html = report_mod._render_zone_chart(d)
    assert html.count("<svg") == 3
    assert "3.1 各档样本的时间分布" in html and "低区" in html


def test_fund_enrich_parses_public_pages(monkeypatch):
    """跟踪基金补充：规模/费率/跟踪误差/类型从公开页解析（不猜、失败留空）。"""
    import fund_enrich

    jbgk = """净资产规模
0.27亿元（截止至：2026年06月30日）
管理费率
0.50%（每年）
托管费率
0.10%（每年）
销售服务费率
0.00%（每年）"""
    ts = """跟踪指数
年化跟踪误差
同类平均跟踪误差
中证家电龙头指数
1.64%
2.22%
截止至：2026-10-22"""

    def fake_get(url):
        return jbgk if "jbgk" in url else ts

    monkeypatch.setattr(fund_enrich, "_get", fake_get)
    got = fund_enrich.fetch_fund("018646")
    assert got["size"] == 0.27 and got["fee"] == 0.60
    assert got["tracking_error"] == 1.64 and got["date"] == "2026-10-22"
    funds = [{"code": "018646", "name": "某ETF发起式联接基金"}]
    monkeypatch.setattr(fund_enrich, "fetch_fund", lambda code, **kw: got)
    fund_enrich.enrich(funds)
    assert funds[0]["type"] == "ETF联接"


def test_scheme_enrich_parses_csi(monkeypatch, tmp):
    """编制方案补充：基准日/基点/全称/简介取自中证指数官网。"""
    import scheme_enrich

    monkeypatch.setattr(scheme_enrich, "CACHE_DIR", tmp)

    monkeypatch.setattr(scheme_enrich, "_get_json", lambda url: {
        "data": {"indexFullNameCn": "中证家电龙头指数", "indexShortNameCn": "家电龙头",
                 "basicDate": "2004-12-31", "basicIndex": 1000.0,
                 "publishDate": "2017-10-17", "adjFreqCn": "每半年",
                 "indexCnDesc": "选取家用电器相关领域代表性公司。", "indexType": "stock"}})
    got = scheme_enrich.fetch("cn", "931021")
    assert got["full_name"] == "中证家电龙头指数"
    assert got["base_date"] == "2004-12-31" and got["base_point"] == 1000.0
    assert got["description"].startswith("选取家用电器")
    import scheme_pdf
    monkeypatch.setattr(scheme_pdf, "fetch_hsi", lambda code: {
        "base_date": "1964-07-31", "base_point": 100.0,
        "sample_count": 95, "source": "恒生指数官网事实表"})
    hk = scheme_enrich.fetch("hk", "HSI")
    assert hk["base_date"] == "1964-07-31" and hk["sample_count"] == 95


# ---------------------------------------------------------------- 23. v94：同步层跳过日志

def test_remote_sync_skips_logs(tmp, monkeypatch):
    """remote_sync 不读 .gitignore，必须自己跳过 *.log（v93 曾误提交 5 个日志）。"""
    import remote_sync
    monkeypatch.setattr(remote_sync, "BASE", tmp)
    p = tmp / "_v93_real.log"
    p.write_text("x", encoding="utf-8")
    assert remote_sync._skip(p) is True
    q = tmp / "analysis_jdlt.log"
    q.write_text("x", encoding="utf-8")
    assert remote_sync._skip(q) is True
    ok = tmp / "README.md"
    ok.write_text("x", encoding="utf-8")
    assert remote_sync._skip(ok) is False


# ---------------------------------------------------------------- 24. v95：章号/图表口径

def test_chapters_use_chinese_numerals():
    """章号必须用中文一/二/三/四/五，不用阿拉伯数字。"""
    import datetime as dt
    import report as report_mod
    d = report_mod.ReportData(code="000300", name="x", area="cn",
                              latest_date=dt.date(2026, 10, 22))
    h = report_mod.build_html(d)
    for no in ("一", "二", "三", "四"):
        assert f'<span class="sec-no">{no}</span>' in h, no
    assert '<span class="sec-no">1</span>' not in h


def test_zone_chart_has_zone_time_strip_and_basis():
    """3.1 图要有「逐时点分区色带」；3.1.1 表要写清按什么估值分区。"""
    import datetime as dt
    import report as report_mod
    dates = [dt.date(2024, 1, 1) + dt.timedelta(days=i) for i in range(20)]
    d = report_mod.ReportData(chart_dates=dates, chart_cp=[100 + i for i in range(20)],
                              chart_pct={"PE": [i / 20 for i in range(20)],
                                         "PB": [i / 20 for i in range(20)],
                                         "PS": [i / 20 for i in range(20)]},
                              zone_spans={})
    chart = report_mod._render_zone_chart(d)
    assert "<svg" in chart
    assert "下方色带" not in chart, "冗余读图说明已按用户要求删除"
    spans = report_mod._render_zone_spans(d)
    assert spans == "" or "按 PE-TTM" in spans


def test_declarations_explain_nominal_vs_effective_n():
    """名义 N / 有效 N 必须用白话解释，不能只抛术语。"""
    import config
    text = "".join(config.DECLARATIONS)
    for kw in ("多少天", "几次独立", "持有期重叠", "跨度 ÷ 持有期"):
        assert kw in text, kw


# ---------------------------------------------------------------- 25. v96：编制方案补充 + 说明瘦身

def test_scheme_enrich_fills_sample_count_and_weighting(monkeypatch):
    """样本数用中证「指数特征」接口；加权方式取 basic-info，官方为空时用已核实兜底。"""
    import scheme_enrich

    def fake_json(url):
        if "index-feature" in url:
            return {"code": "200", "data": {"indexCode": "931021", "tradeDate": "20261022",
                                            "consNum": 30.0}}
        return {"code": "200", "data": {"indexFullNameCn": "中证家电龙头指数",
                                        "basicDate": "2004-12-31", "basicIndex": 1000.0,
                                        "weightingType": None}}

    monkeypatch.setattr(scheme_enrich, "_get_json", fake_json)
    got = scheme_enrich.fetch("cn", "931021")
    assert got["sample_count"] == 30
    assert got["sample_date"] == "2026-10-22"
    assert "调整市值加权" in got["weighting"]
    assert got["weighting_source"]


def test_buy_window_explanations_trimmed():
    """2.x 说明只留「买入区间 + 历史估值区间（落窗 min–max）」，不再输出点位近似段。"""
    import report as report_mod
    import stats.stats_hold as sh
    d = report_mod.ReportData(
        buy_window={"PE": (0.19, 0.21)}, buy_window_hits={"PE": 66},
        window_blocks={("PE", 1): sh.IndicatorBlock()},
        latest_pct={"PE": 0.193}, latest_value={"PE": 14.24},
        buy_value_range={"PE": (12.33, 21.30)},
        latest_cp=14470.96, buy_price_range={"PE": (12525.1, 21641.8)})
    html = report_mod.render_buy_window(d)
    assert "12.33–21.30 倍" in html and "按每个落窗交易日取 min–max" in html
    assert "相邻交易日买入的持有期窗口高度重叠，不视为独立证据" in html
    assert "不是价格预测" not in html and "盈利变化会同时移动点位区间" not in html
    assert "不是价格触发线" not in html


# ---------------------------------------------------------------- 26. v97：双坐标轴与五色图例

def test_zone_chart_dual_axis_and_five_zone_legend():
    """3.1 单图双轴：点位左轴、分位右轴；五分区颜色图例含次低区/次高区。"""
    import datetime as dt
    import report as report_mod
    dates = [dt.date(2024, 1, 1) + dt.timedelta(days=i) for i in range(30)]
    d = report_mod.ReportData(chart_dates=dates, chart_cp=[100 + i for i in range(30)],
                              chart_pct={"PE": [i / 30 for i in range(30)],
                                         "PB": [i / 30 for i in range(30)],
                                         "PS": [i / 30 for i in range(30)]})
    html = report_mod._render_zone_chart(d)
    assert html.count("<svg") == 3
    for kw in ("点位（左轴）", "估值分位（右轴）", "低区", "次低区", "中区", "次高区", "高区"):
        assert kw in html, kw
    assert "下方色带" not in html, "冗余读图说明已按用户要求删除"


# ---------------------------------------------------------------- 27. v98：页头/标题/表注精简

def test_header_title_has_code_and_trade_card():
    """v98：标题含代码；第一框=交易日/点位/股息率，后三框=PE/PB/PS。"""
    import datetime as dt
    import report as report_mod
    d = report_mod.ReportData(
        code="931021", name="家电龙头", latest_date=dt.date(2026, 10, 22),
        latest_pct={"PE": 0.193, "PB": 0.0, "PS": 0.259},
        latest_zone={"PE": "低区", "PB": "低区", "PS": "次低区"},
        latest_value={"PE": 14.24, "PB": 2.36, "PS": 1.15, "DYR": 0.04},
        latest_cp=14470.96)
    h = report_mod.render_header(d)
    assert "家电龙头 931021 指数投资分析" in h
    assert "最新数据日期" in h and "14470.96" in h and "0.04%" in h
    first = h.index("最新数据日期")
    assert first < h.index("PE-TTM") < h.index("PB-TTM") < h.index("PS-TTM")


def test_buy_window_title_and_body_split():
    """v98：2.x 标题单独一行，正文另起（不再用「——」拼接）。"""
    import report as report_mod
    import stats.stats_hold as sh
    d = report_mod.ReportData(
        buy_window={"PE": (0.19, 0.21)}, buy_window_hits={"PE": 3},
        window_blocks={("PE", 1): sh.IndicatorBlock()},
        latest_pct={"PE": 0.20}, latest_value={"PE": 12.0},
        buy_value_range={"PE": (10.0, 11.0)})
    h = report_mod.render_buy_window(d)
    assert " —— 最新分位" not in h
    assert "<h3>2.1 统计历史按当下PE-TTM估值买入后持有不同期限的胜率和盈亏</h3>" in h
    assert "最新分位 20.0%" in h


def test_correlation_summary_helper():
    """4.1 摘要：按变化率平均相关排序，给出最同步指标。"""
    import report as report_mod
    from stats.correlation import CorrCell
    cells = []
    for m, val in (("PE", 0.80), ("PB", 0.86), ("PS", 0.92)):
        for freq in ("日", "周", "月", "季"):
            cells.append(CorrCell(multiple=m, measure="变化率", freq=freq, r=val))
    d = report_mod.ReportData(corr_cells=cells)
    h = report_mod._corr_summary(d)
    assert "PS-TTM 最同步" in h and "0.92" in h and "0.80" in h


# ---------------------------------------------------------------- 28. v99：4.3 合并表

def test_fin_table_merges_qoq_distribution_and_orders_metrics():
    """4.3：环比分布均值/中位并入主表；顺序=净利润TTM→净资产→营业总收入TTM。"""
    import report as report_mod
    from stats.fundamentals import FinSummary
    rows = [
        FinSummary(field="revenue_ttm", label="营业总收入TTM", quarters=32,
                   latest=1_446_100_000_000, latest_pct=0.84, latest_qoq=-0.7,
                   n_percentile=12, enough_for_percentile=True, note=""),
        FinSummary(field="np_ttm", label="净利润TTM", quarters=32,
                   latest=116_900_000_000, latest_pct=0.81, latest_qoq=-1.2,
                   n_percentile=12, enough_for_percentile=True, note="早期缺 3 期"),
        FinSummary(field="equity", label="净资产", quarters=35,
                   latest=709_500_000_000, latest_pct=0.91, latest_qoq=-5.5,
                   n_percentile=15, enough_for_percentile=True, note=""),
    ]
    d = report_mod.ReportData(
        fin_summary=rows,
        fin_qoq={"np_ttm": {"正基数": {"count": 30, "mean": 1.88, "median": 2.27}},
                 "equity": {"正基数": {"count": 34, "mean": 2.27, "median": 3.72}},
                 "revenue_ttm": {"正基数": {"count": 30, "mean": 1.30, "median": 1.63}}})
    h = report_mod.render_fundamentals(d)
    assert "环比均值" in h and "环比中位" in h
    assert "环比分布（按上期基数符号分组）" not in h
    assert h.index("净利润TTM") < h.index("净资产") < h.index("营业总收入TTM")
    assert "+1.88%" in h and "+2.27%" in h and "+1.30%" in h


# ---------------------------------------------------------------- 29. v100：估值分区进入条件

def test_zone_gate_requires_both_tails_after_warmup():
    """满100日后，须曾≤20% 且曾>80%；温暖机内即使双尾也不分区。"""
    from stats import percentile as P

    # 前 50 天双尾，但还没满 100 日 → 不分区
    early = [None] * 50 + [0.10, 0.90]
    m_early = P.zone_gate_mask(early)
    assert not any(m_early)

    # 第100个交易日（下标99）起才可能分区：.5 / .79 / .81 / .19
    seq = [None] * 99 + [0.50, 0.79, 0.81, 0.19, 0.40]
    m = P.zone_gate_mask(seq)
    assert m[99] is False and m[100] is False and m[101] is False
    assert m[102] is True and m[103] is True
    st = P.zone_gate_status(seq)
    assert st["ready"] is True and st["first_active"] == 102
    assert st["seen_low"] is True and st["seen_high"] is True


def test_backtest_zone_ready_blocks_signals():
    """回测：zone_ready=False 的交易日不得产生买卖。"""
    from stats import backtest as B

    days = []
    for i in range(B.MIN_DAYS + 40):
        days.append({"date": f"2020-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
                     "cp": 100.0 + i,
                     "pe_ttm.mcw": 10.0 + (i % 15),
                     "zone_ready": False})
    r = B.run(days, metric="PE")
    assert r.rows
    assert not r.trades
    assert all(d.action == "空仓" for d in r.rows)


def test_header_shows_not_entered_zone_without_day_count():
    """未进入分区时页头只显示「未进入分区」，不再显示「第N个交易日」。"""
    import report as report_mod

    d = report_mod.ReportData(
        code="000300", name="沪深300", area="cn",
        latest_pct={"PE": 0.50, "PB": 0.40, "PS": 0.30},
        latest_zone={"PE": "", "PB": "", "PS": ""},
        zone_gate={
            "PE": {"ready": False, "seen_low": True, "seen_high": False,
                   "first_active": None, "valid": 120, "active_days": 0},
            "PB": {"ready": False, "seen_low": False, "seen_high": True,
                   "first_active": None, "valid": 120, "active_days": 0},
            "PS": {"ready": False, "seen_low": False, "seen_high": False,
                   "first_active": None, "valid": 120, "active_days": 0},
        })
    h = report_mod.render_header(d)
    assert "未进入分区" in h
    assert "低区" not in h and "中区" not in h
    assert "第 109" not in h and "第 111" not in h
    assert "估值分区进入条件" not in h


def test_zone_banner_shows_rule_but_no_entry_day():
    """第3章横幅保留规则说明，但不展示「已进入（第N个交易日）」。"""
    import report as report_mod

    d = report_mod.ReportData(
        code="000300", name="沪深300", area="cn",
        zone_gate={"PE": {"ready": True, "first_active": 108, "seen_low": True,
                          "seen_high": True, "valid": 300, "active_days": 190},
                   "PB": {"ready": True, "first_active": 110, "seen_low": True,
                          "seen_high": True, "valid": 300, "active_days": 190},
                   "PS": {"ready": True, "first_active": 110, "seen_low": True,
                          "seen_high": True, "valid": 300, "active_days": 190}})
    h = report_mod._zone_gate_banner(d)
    assert "曾≤20%" in h and "曾>80%" in h
    assert "已进入" not in h
    assert "第 109" not in h and "第 111" not in h
    assert "当前" not in h


# ---------------------------------------------------------------- 30. v102：策略交易规则

def test_strategy_action_low_buy_high_sell():
    """§5.1：≤20 买入；>65 卖出；其余持有（端点归左）。"""
    from stats import backtest as B

    assert B.strategy_action(0.0) == "买入"
    assert B.strategy_action(20.0) == "买入"
    assert B.strategy_action(20.01) == "持有"
    assert B.strategy_action(65.0) == "持有"
    assert B.strategy_action(80.0) == "持有"
    assert B.strategy_action(80.01) == "卖出"
    assert B.strategy_action(100.0) == "卖出"


def test_chapter5_headings_and_no_dyr():
    """第五章必须是 5.1 规则 + 5.2/5.3/5.4 三套，且不再出现 DYR。"""
    src = (BASE / "report_backtest.py").read_text(encoding="utf-8")
    assert "5.1 回测规则" in src
    assert '5.{k} {_esc(m)}-TTM 回测' in src
    assert "DYR" not in src.split("def write_csv")[0]


# ---------------------------------------------------------------- 31. v106：功能二

import datetime
import math

def test_criteria_quarter_stats_and_best_pair():
    """条件 3/4：按 N 汇总胜率/盈亏比，找连续 2 季。"""
    from stats import criteria
    from stats.stats_hold import Trade

    def tr(q, ret):
        return Trade(signal_date=datetime.date(2020, 1, 1),
                     buy_date=datetime.date(2020, 1, 2),
                     exit_date=datetime.date(2020, 4, 1),
                     quarters=q, ret_price=math.log1p(ret),
                     buy_cp=1.0, exit_cp=1.0 + ret)

    trades = []
    for q in (1, 2):
        trades += [tr(q, 0.10)] * 8 + [tr(q, -0.05)] * 5
    qs = criteria._quarter_stats(trades)
    assert qs[1].n == 13 and abs(qs[1].win_rate - 8 / 13) < 1e-9
    assert qs[1].loss_n == 5
    assert abs(qs[1].plr - 2.0) < 1e-9
    assert criteria._best_pair(qs, 12) == (1, 2)
    thin = [tr(1, 0.10)] * 8 + [tr(1, -0.05)] * 4 + \
           [tr(2, 0.10)] * 8 + [tr(2, -0.05)] * 4
    qs_thin = criteria._quarter_stats(thin)
    assert qs_thin[1].loss_n == 4
    # 亏损样本只做展示提示，不阻断通过
    assert criteria._best_pair(qs_thin, 12) == (1, 2)

    # 第 2 季不达标 → 无连续
    qs2 = criteria._quarter_stats([tr(1, 0.1), tr(1, 0.1), tr(1, -0.1)])
    assert criteria._best_pair(qs2, 12) is None


def test_criteria_ev_net_of_actual_cost():
    from stats import criteria
    from stats.stats_hold import Trade

    def tr(q, ret):
        return Trade(signal_date=datetime.date(2020, 1, 1),
                     buy_date=datetime.date(2020, 1, 2),
                     exit_date=datetime.date(2020, 4, 1),
                     quarters=q, ret_price=math.log1p(ret),
                     buy_cp=1.0, exit_cp=1.0 + ret)

    trades = []
    for q in (1, 2):
        trades += [tr(q, 0.10)] * 8 + [tr(q, -0.05)] * 5
    # 低费率：净 EV 为正
    qs = criteria._quarter_stats(trades, annual_fee=0.006, trade_cost=0.001)
    assert qs[1].ev_mean_net is not None and qs[1].ev_mean_net > 0
    assert qs[1].ev_med_net is not None and qs[1].ev_med_net > 0
    assert criteria._best_pair(qs, 12) == (1, 2)
    # 费率极高：EV 被成本吃掉，条件不通过
    qs_costly = criteria._quarter_stats(trades, annual_fee=2.0, trade_cost=0.001)
    assert qs_costly[1].ev_mean_net is not None and qs_costly[1].ev_mean_net < 0
    assert criteria._best_pair(qs_costly, 12) is None


def test_criteria_ev_estimable_when_one_side_empty():
    """全胜/全亏也要能算 EV：空集的条件均值不存在，但概率为 0，贡献为 0。"""
    import datetime
    import math
    from stats import criteria
    from stats.stats_hold import Trade

    def tr(q, ret):
        return Trade(signal_date=datetime.date(2020, 1, 1),
                     buy_date=datetime.date(2020, 1, 2),
                     exit_date=datetime.date(2020, 4, 1),
                     quarters=q, ret_price=math.log1p(ret),
                     buy_cp=1.0, exit_cp=1.0 + ret)

    wins_only = [tr(1, 0.10)] * 6
    qs = criteria._quarter_stats(wins_only, annual_fee=0.006, trade_cost=0.001)
    assert qs[1].loss_n == 0
    assert qs[1].ev_mean_net is not None, "全胜期限的 EV 应该可算"
    assert abs(qs[1].ev_mean_net - (0.10 - qs[1].cost)) < 1e-12
    assert qs[1].pl_inf is True

    losses_only = [tr(1, -0.05)] * 6
    qs2 = criteria._quarter_stats(losses_only, annual_fee=0.006, trade_cost=0.001)
    assert qs2[1].win_n == 0
    assert qs2[1].ev_mean_net is not None
    assert abs(qs2[1].ev_mean_net - (-0.05 - qs2[1].cost)) < 1e-12


def test_screen_condition_combinations_after_merge():
    import screen

    assert screen.c4_all_ok(["PE", "PB"], ["PE", "PB"])
    assert not screen.c4_all_ok(["PE", "PB"], ["PE"])
    assert not screen.c4_all_ok(["PE", "PB", "PS"], ["PE", "PB"])

    assert screen.c5_all_ok(["PE", "PB", "PS"])
    assert not screen.c5_all_ok(["PE", "PB"])
    assert not screen.c5_all_ok([])


def test_screen_parse_fee_components():
    import screen

    text = ("<th>管理费率</th><td>0.50%（每年）</td>"
            "<th>托管费率</th><td>0.10%（每年）</td>"
            "<th>销售服务费率</th><td>---（每年）</td>")
    parts = screen._parse_fee_components(text)
    assert parts["管理费率"] == 0.5 and parts["托管费率"] == 0.1
    assert "销售服务费率" not in parts


def test_criteria_current_window_is_percentile_points():
    from stats import criteria

    assert criteria.current_window(0.20) == pytest.approx((0.175, 0.20))
    assert criteria.current_window(0.0) == pytest.approx((0.0, 0.025))
    assert criteria.current_window(0.19) == pytest.approx((0.165, 0.20))


def test_screen_condition3_requires_two_low_metrics():
    import screen

    assert not screen.c3_ok([])
    assert not screen.c3_ok(["PB"])
    assert screen.c3_ok(["PE", "PB"])
    assert screen.c3_ok(["PE", "PB", "PS"])


def test_screen_decides_etf_without_network():
    """条件 2（v399）：核验合格候选后按规模择优；非 L4 大规模不得走规模兜底。"""
    import screen

    # 新契约：候选必须有明确 data_fresh=True 且 trade/shares/nav 日期齐全才做定性。
    fresh = {"data_fresh": True, "trade_date": "2026-12-16",
             "shares_date": "2026-12-16", "nav_date": "2026-12-16"}
    pass_case = [{"code": "1", "size": 2.16, "tier": "L4", **fresh},
                 {"code": "2", "size": 1.18, "tier": "L4", **fresh}]
    r = screen._decide_etf(pass_case)
    assert r["status"] == "pass" and r["etf"]["code"] == "1"

    # R-04：没有 tier / 非 L4 的一律不得按“规模>2亿”兜底 pass。
    legacy = [{"code": "1", "size": 2.16}, {"code": "2", "size": 1.18}]
    assert screen._decide_etf(legacy)["status"] == "unjudged"
    assert screen._decide_etf(legacy)["reason"] == "etf_price_stale"
    non_l4 = [{"code": "1", "size": 10.0, "tier": "L4-unverified", **fresh}]
    assert screen._decide_etf(non_l4)["status"] == "unjudged"
    assert screen._decide_etf(non_l4)["reason"] == "etf_data_incomplete"

    unknown = [{"code": "1", "size": 2.16, "tier": "L4", **fresh},
               {"code": "2", "size": None}]
    # v420：未知候选不阻断已核实合格候选；入选但标记未证实为最大。
    dec_unknown = screen._decide_etf(unknown)
    assert dec_unknown["status"] == "pass"
    assert dec_unknown["size_max_proven"] is False
    assert "未证实" in dec_unknown["size_max_label"]

    only_unknown = [{"code": "1", "size": None, **fresh}]
    assert screen._decide_etf(only_unknown)["status"] == "unjudged"
    assert screen._decide_etf(only_unknown)["reason"] == "etf_data_incomplete"

    small = [{"code": "1", "size": 1.99, **fresh}, {"code": "2", "size": 0.2, **fresh}]
    assert screen._decide_etf(small)["status"] == "reject"
    assert screen._decide_etf(small)["reason"] == "size_below_2yi"

    # 最大候选价格旧 → unjudged（绝不按规模否决），即使它规模很小/自称 L4。
    stale = [{"code": "1", "size": 1.5, "tier": "L4",
              **{**fresh, "data_fresh": False, "trade_date": "2026-12-10"}}]
    assert screen._decide_etf(stale)["status"] == "unjudged"
    assert screen._decide_etf(stale)["reason"] == "etf_price_stale"
    no_size = [{"code": "1", "size": None, "_stale": True}]
    assert screen._decide_etf(no_size)["reason"] == "etf_price_stale"


def test_screen_decide_etf_oracle_path_kept_when_nav_missing():
    """真实 shares_raw_value 存在但目标日 nav 缺失：必须走 oracle 路径并写 oracle 证据。"""
    import screen
    etfs = [{
        "code": "512970", "size": None, "size_yi": None, "shares": 11987600.0,
        "shares_date": "2026-12-22", "shares_raw_value": 1198.76,
        "shares_raw_text": "1198.76", "shares_raw_unit": "万份",
        "nav": None, "nav_raw_value": None, "nav_date": None,
        "trade_date": "2026-12-23", "data_fresh": False,
        "fresh_reason": "ETF数据不完整或日期不符：nav_date=缺失",
        "tier": "L4-unverified",
    }]
    dec = screen._decide_etf(etfs)
    assert dec["status"] == "unjudged" and dec["reason"] == "etf_price_stale"
    assert isinstance(dec.get("oracle"), dict) and dec["oracle"]["decision"] == "unjudged"
    # 独立审计对同一行重算必须通过（oracle 对象不再为 null）。
    import audit_oracle_ext as AOX
    row = {
        "area": "cn", "code": "931000", "name": "测试", "status": "unjudged",
        "fail_reason": "etf_price_stale",
        "etfs": etfs, "etf": etfs[0],
        "etf_decision": {
            "status": "unjudged", "reason": "etf_price_stale",
            "qualified_candidates": [], "unknown_candidates": ["512970"],
            "unknown_count": 1, "size_max_proven": False, "selected_code": None,
            "oracle": dec["oracle"],
        },
    }
    res = AOX.evaluate_etf_full({"rows": [row], "params": {"etf_size_min_yi": 2.0}}, {})
    assert res["ok"] is True, res.get("bad")


def test_screen_fast_pct_matches_feature_one():
    import random
    from stats import percentile
    import screen

    random.seed(7)
    vals = [random.random() for _ in range(500)]
    fast = screen._expanding_pcts(vals)
    old_all = percentile.expanding_percentiles(vals)
    for i in range(0, 500, 37):
        assert fast[i] == old_all[i]


def test_screen_parse_size_from_html_and_fallback_sources():
    import screen

    html = '<a href="x">规模</a>：2.16亿元（2026-09-07）</td>'
    size, date = screen._parse_size_text(html)
    assert size == 2.16 and date == "2026-09-07"
    assert screen._parse_size_text("没有规模字段") == (None, None)


def test_screen_etf_identification_excludes_lof():
    import screen

    assert screen._is_listed_etf({"exchange": "sz", "name": "易方达中证家电龙头ETF"})
    assert screen._is_listed_etf({"exchange": "sh", "name": "某交易型开放式指数证券投资基金"})
    assert not screen._is_listed_etf({"exchange": "sz", "name": "鹏华中证800证券保险指数型证券投资基金（LOF）"})
    assert not screen._is_listed_etf({"exchange": "sh", "name": "某ETF联接基金"})
    assert not screen._is_listed_etf({"exchange": "jj", "name": "某ETF"})


def test_screen_trigger_parser_and_outputs(monkeypatch):
    import tempfile
    import screen
    import json
    monkeypatch.setattr(screen, "RUN_END", None)
    for _k in ("IIA_DATA_END", "IIA_DATA_END_CN", "IIA_DATA_END_HK", "IIA_DATA_END_US"):
        monkeypatch.delenv(_k, raising=False)

    args = screen._parse_args(["选指数", "--codes", "931021", "--limit", "1"])
    assert args.codes == "931021" and args.limit == 1
    # v235：功能二全部触发词都必须能被解析掉
    for word in ("选指", "选基金", "选基", "选ETF", "筛选指数", "筛选基金",
                 "筛选ETF", "可投ETF", "可投指数", "可投基金",
                 "低估指数", "低估ETF", "低估基金", "低估指数基金"):
        assert screen._parse_args([word, "--limit", "1"]).limit == 1

    rows = [
        screen.Row(area="cn", code="931021", name="家电龙头", status="selected",
                   current_pcts={"PE": 0.22, "PB": 0.004, "PS": 0.29},
                   low_metrics=["PB"], c4_metrics=["PB"], c5_metrics=["PB"],
                   c4={"PB": {"best_pair": [4, 5], "clips": 28, "years": 7, "flags": [],
                              "quarters": [{"quarter": 4, "n": 80, "win_rate": 0.875, "plr": 5.27, "loss_n": 10},
                                           {"quarter": 5, "n": 80, "win_rate": 0.838, "plr": 3.72, "loss_n": 9}]}},
                   c5={"PB": {"best_pair": [4, 5], "clips": 45, "years": 7, "flags": [],
                              "quarters": [{"quarter": 4, "n": 784, "win_rate": 0.810, "plr": 3.16, "loss_n": 100},
                                           {"quarter": 5, "n": 735, "win_rate": 0.852, "plr": 2.60, "loss_n": 90}]}},
                   etf={"code": "159025", "name": "家电ETF", "size": 2.16, "size_yi": 2.16,
                        "shares": 1.2e8, "shares_date": "2026-12-15",
                        "nav_date": "2026-12-15", "trade_date": "2026-12-16",
                        "expected_trade_date": "2026-12-16", "data_fresh": True,
                        "tier": "L4", "fee_complete": True,
                        "premium_basis": "official_nav_lagged",
                        "premium_reason": "official_nav"}),
        screen.Row(area="cn", code="000300", name="沪深300", status="rejected",
                   fail_reason="c3_not_low", note="三指标均不在低区"),
        screen.Row(area="cn", code="000001", name="上证指数", status="unjudged",
                   fail_reason="日频取数失败"),
        screen.Row(area="cn", code="000905", name="中证500", status="size_unknown",
                   fail_reason="size_unknown", note="规模未取到"),
    ]
    d = BASE / ".test_screen_out"

    def _no_network(code):
        raise AssertionError(f"报告渲染不得联网: {code}")

    # v399：报告渲染只读冻结结果；旧实时规模函数已删除，fetch/_post 也不得被调用。
    assert not hasattr(screen, "_latest_etf_size")
    assert not hasattr(screen, "_latest_etf_sizes")
    assert not hasattr(screen, "_refresh_etf_sizes")
    monkeypatch.setattr(screen.etf_data, "fetch", _no_network)
    monkeypatch.setattr(screen.etf_data, "_post",
                        lambda path, payload: _no_network(path))
    counts = screen.write_outputs(rows, d)
    assert {k: v for k, v in counts.items()
            if k not in ("data_cutoff", "conservative_data_end_by_area", "counts_by_area",
                         "raw_data_end_by_area", "data_lag_rows",
                         "latest_trading_day_by_area",
                         "date_mode")} == {
        "total": 4, "selected": 1, "rejected": 1,
        "unjudged": 1, "size_unknown": 1, "judged": 2}
    for removed in ("latest_data_date_by_area", "data_end_by_area", "data_end_max_by_area"):
        assert removed not in counts
    assert counts.get("conservative_data_end_by_area") is not None
    assert counts.get("raw_data_end_by_area") is not None
    assert counts.get("data_cutoff")
    assert counts.get("data_lag_rows") == []
    assert sum(counts["counts_by_area"].values()) == counts["total"]
    data = json.loads((d / "results.json").read_text(encoding="utf-8"))
    selected = [r for r in data["rows"] if r["status"] == "selected"]
    assert selected and "a_speed" in selected[0]
    csv_header = (d / "selected.csv").read_text(encoding="utf-8-sig").splitlines()[0]
    assert "A 综合/季" in csv_header
    for label in ("最新正式份额日期", "最新官方净值日期", "最新收盘价日期"):
        assert label in csv_header
    assert "A 综合/季" in (d / "report.md").read_text(encoding="utf-8")
    for name in ("report.md", "selected.csv", "rejected.csv",
                 "unjudged.csv", "size_unknown.csv", "results.json"):
        assert (d / name).is_file(), name
    assert screen._report_path(d).is_file()
    shutil.rmtree(d, ignore_errors=True)

# ---------------------------------------------------------------- 24. 功能一：全指数估值分布

def test_distribution_zone_counts_and_percent_sum():
    import datetime as dt
    import distribution

    d = dt.date(2020, 1, 1)
    # 同一天 6 只指数：0,20 -> 低估；35 -> 次低；65 -> 中；80 -> 次高；100 -> 高估
    counts = {}
    for p in (0.0, 0.20, 0.35, 0.65, 0.80, 1.0):
        distribution.add_counts(
            counts, [d],
            {"PE": [p], "PB": [None], "PS": [None]},
            {"PE": [True], "PB": [False], "PS": [False]})
    rows = distribution.build_rows(counts["PE"])
    assert len(rows) == 1
    assert rows[0]["计入指数数"] == 6
    assert abs(sum(rows[0][z] for z in distribution.ZONES) - 1.0) < 1e-12
    assert abs(rows[0]["低估"] - 2 / 6) < 1e-12
    assert abs(rows[0]["高估"] - 1 / 6) < 1e-12


def test_distribution_expanding_pcts_match_feature_one():
    import distribution
    from stats import percentile

    vals = [1.0, 2.0, 2.0, 0.5, 3.0, 2.5, 4.0, 1.5, 5.0, 2.0, 3.5, 4.5]
    assert distribution._expanding_pcts(vals) == percentile.expanding_percentiles(vals)


def test_distribution_trigger_focus():
    import distribution

    assert distribution._focus_of(["低估指数占比"]) == "low"
    assert distribution._focus_of(["高估指数占比"]) == "high"
    assert distribution._focus_of(["低估高估指数占比"]) == "both"
    assert distribution._focus_of(["全指数估值分布"]) == "all"
    assert distribution._focus_of(["低估占比"]) == "low"
    assert distribution._focus_of(["低估分布"]) == "low"
    assert distribution._focus_of(["高估占比"]) == "high"
    assert distribution._focus_of(["高估分布"]) == "high"

# ---------------------------------------------------------------- 25. v122 审计回归

def test_data_source_trim_rows_respects_request_window():
    import datetime as dt
    import data_source

    rows = [{"date": f"{y}-01-02", "cp": 1.0} for y in range(2015, 2027)]
    out = data_source.DataSource._trim_rows(rows, dt.date(2018, 1, 1), dt.date(2020, 12, 31))
    assert [r["date"] for r in out] == ["2018-01-02", "2019-01-02", "2020-01-02"]


def test_screen_parse_size_real_page_format():
    import screen

    size, date = screen._parse_size_text(
        "<td>净资产规模：<span>1,068.79</span>亿元（截止至：2026-09-30）</td>")
    assert size == 1068.79 and date == "2026-09-30"


def test_fund_enrich_fee_does_not_steal_next_label():
    import fund_enrich

    lines = ["销售服务费率", "---（每年）", "最高认购费率", "1.00%"]
    assert fund_enrich._pct_after(lines, "销售服务费率") is None
    assert fund_enrich._pct_after(["管理费率", "0.50%（每年）"], "管理费率") == 0.5


def test_criteria_window_upper_is_not_capped_at_20(monkeypatch):
    import datetime as dt
    import types
    from stats import criteria

    captured = {}

    def fake_collect(daily, gated, cal, *, zone_index_fn, max_quarters, mask):
        captured["mask"] = mask
        return {}

    monkeypatch.setattr(criteria.stats_hold, "collect_trades", fake_collect)
    n = 30
    daily = [types.SimpleNamespace(date=dt.date(2020, 1, 1) + dt.timedelta(days=i))
             for i in range(n)]
    pcts = [0.19] * n
    pcts[5] = 0.202
    criteria.test_low_zone(daily, pcts, [True] * n,
                           current_pct=0.196, window=(0.186, 0.206), max_quarters=1)
    mask = captured["mask"]
    assert mask(daily[5].date, 0.202) is True


def test_distribution_pct_row_sums_to_100():
    import distribution

    values = [0.123456, 0.234567, 0.345678, 0.098765, 0.197534]
    out = distribution._pct_row(values)
    assert abs(sum(float(x.rstrip("%")) for x in out) - 100.0) < 1e-9


def test_screen_pcts_leading_missing_does_not_discard_metric():
    import types
    import screen

    rows = []
    for i in range(120):
        pe = None if i < 10 else 10.0 + i
        rows.append(types.SimpleNamespace(pe=pe, pb=2.0 + i / 100, ps=3.0 + i / 100))
    pcts, masks, _ = screen._pcts(rows)
    assert any(p is not None for p in pcts["PE"])
    assert pcts["PE"][-1] is not None

def test_distribution_tail_trim_is_disabled_and_keeps_all_rows():
    import distribution

    rows = [{"日期": f"2026-01-{i:02d}", "计入指数数": 500} for i in range(1, 8)]
    rows.append({"日期": "2026-01-08", "计入指数数": 100})
    kept, removed = distribution.trim_incomplete_tail(rows)
    # 末行分母从500骤降到100也原样保留：不再有任何95%阈值/回看窗口删除。
    assert kept == rows and removed == []
    assert "threshold" not in distribution.trim_incomplete_tail.__code__.co_varnames
    assert "lookback" not in distribution.trim_incomplete_tail.__code__.co_varnames

def test_scheme_enrich_offline_uses_cache(tmp):
    import scheme_enrich

    old = scheme_enrich.CACHE_DIR
    scheme_enrich.CACHE_DIR = tmp
    try:
        payload = {"data": {"indexFullNameCn": "沪深300指数",
                            "indexShortNameCn": "沪深300",
                            "basicDate": "2004-12-31", "basicIndex": "1000",
                            "publishDate": "2005-04-08", "indexType": "stock",
                            "adjFreqCn": "每半年"}}
        scheme_enrich._get_json = lambda url: payload
        got = scheme_enrich.fetch("cn", "000300")
        assert got["base_date"] == "2004-12-31" and got["index_type"] == "stock"
        cached = scheme_enrich.fetch("cn", "000300", allow_network=False)
        assert cached.get("base_point") == 1000.0
    finally:
        scheme_enrich.CACHE_DIR = old


def test_scheme_table_has_no_blank_when_official_data_present():
    from report import render_scheme, ReportData
    from index_universe import IndexInfo

    uni = IndexInfo(area="cn", code="000300", name="沪深300", market="a",
                    source="csi", series="size", launch_date="2005-04-08",
                    rebalancing="semi-annually", calculation="grading_weighted")
    d = ReportData(meta={"name": "沪深300指数"}, universe=uni, scheme_extra={
        "full_name": "沪深300指数", "short_name": "沪深300",
        "index_type": "stock", "sample_count": 300, "sample_date": "2026-10-26",
        "base_date": "2004-12-31", "base_point": 1000.0,
        "publish_date": "2005-04-08", "rebalance_cn": "每半年",
    })
    html = render_scheme(d)
    for need in ("股票", "300 只", "2004-12-31", "1000", "中证指数有限公司"):
        assert need in html, need

def test_scheme_enrich_cni_fills_base_and_samples(tmp):
    import scheme_enrich

    old_dir = scheme_enrich.CACHE_DIR
    old_get = scheme_enrich._get_json
    scheme_enrich.CACHE_DIR = tmp
    try:
        def fake(url):
            if "selectIndexByCode" in url:
                return {"data": {"indexfullcname": "中小企业100指数",
                                 "indexname": "中小100", "indextype": "100",
                                 "jr": "2005-06-07"}}
            if "index-intro" in url:
                return {"data": {"jsjj": "简介", "jd": 1000,
                                 "fbrq": "2006-01-24", "typl": 2,
                                 "jsfs": "自由流通市值"}}
            if "sample-detail" in url:
                return {"total": 100}
            return {}
        scheme_enrich._get_json = fake
        got = scheme_enrich.fetch("cn", "399005", source="cni")
        assert got["full_name"] == "中小企业100指数"
        assert got["base_date"] == "2005-06-07"
        assert got["base_point"] == 1000.0
        assert got["sample_count"] == 100
        assert got["index_type"] == "stock"
        assert got["rebalance_cn"] == "每半年"
    finally:
        scheme_enrich.CACHE_DIR = old_dir
        scheme_enrich._get_json = old_get

def test_screen_no_etf_precheck_rejects_before_fundamental(monkeypatch):
    """无场内 ETF 的指数应在取日频前就否决，不浪费配额。"""
    import screen
    from index_universe import IndexInfo

    called = {"fundamental": 0}

    class _DS:
        def fetch_fundamental(self, *a, **k):
            called["fundamental"] += 1
            raise AssertionError("不应取日频")

    monkeypatch.setattr(screen, "_tracking_has_etf", lambda info, ds: False)
    info = IndexInfo(area="hk", code="HSAHP", name="AH溢价", market="hk")
    row = screen.screen_one(info, _DS())
    assert row.status == "rejected" and row.fail_reason == "hk_etf_out_of_scope"
    assert called["fundamental"] == 0


def test_legacy_screen_routes_to_atlas(monkeypatch):
    """v247：旧技能直接调用 screen.py（无触发词）不得只跑功能二。"""
    import atlas
    import screen

    called = {}
    monkeypatch.delenv("IIA_ATLAS_CHILD", raising=False)
    def _fake(argv):
        called["argv"] = argv
        return 0
    monkeypatch.setattr(atlas, "main", _fake)
    assert screen.main([]) == 0
    assert called.get("argv") == ["选指"]


def test_legacy_distribution_routes_to_atlas(monkeypatch):
    """v247：旧技能直接调用 distribution.py（无触发词）也不得漏功能二。"""
    import atlas
    import distribution

    called = {}
    monkeypatch.delenv("IIA_ATLAS_CHILD", raising=False)
    def _fake(argv):
        called["argv"] = argv
        return 0
    monkeypatch.setattr(atlas, "main", _fake)
    assert distribution.main([]) == 0
    assert called.get("argv") == ["估值分布"]


def test_atlas_trigger_union_complete():
    """v247：24 个触发词必须全部进 atlas，不能漏。"""
    import atlas
    import distribution
    import screen

    expected = set(screen.TRIGGERS) | set(distribution.TRIGGERS)
    assert atlas.TRIGGERS == expected
    assert len(atlas.TRIGGERS) == 24


def test_selected_list_sorted_by_a_speed():
    """v250：功能二入选清单必须按 A 降序，不是按名称。"""
    import screen

    rows = [
        screen.Row(area="cn", code="000001", name="慢", status="selected", a_speed=0.01),
        screen.Row(area="cn", code="000002", name="快", status="selected", a_speed=0.05),
        screen.Row(area="cn", code="000003", name="中", status="selected", a_speed=0.03),
    ]
    got = [x["指数/ETF/规模"].splitlines()[0] for x in screen._selected_rows(rows)]
    assert got == ["快 000002", "中 000003", "慢 000001"]


def test_a_speed_uses_mean_and_true_median_only():
    """v259：A=(净期望均值折季 + 样本真实中位折季)/2，净期望中位不入 A。"""
    import screen

    row = screen.Row(
        area="cn", code="TEST", name="测试",
        low_metrics=["PE"],
        c4={"PE": {"best_pair": [1, 2], "quarters": [
            {"quarter": 1, "ev_mean_net": 0.10, "ev_med_net": 10.0, "true_median_net": 0.20},
            {"quarter": 2, "ev_mean_net": 0.20, "ev_med_net": 10.0, "true_median_net": 0.30},
        ]}},
    )
    # 净期望均值折季：0.10 与 sqrt(1.20)-1；真实中位折季：0.20 与 sqrt(1.30)-1
    # 净期望中位故意设成 10.0，若被算入 A，结果会明显偏大
    expected = (0.10 + ((1.20) ** 0.5 - 1)) / 2
    true_med = (0.20 + ((1.30) ** 0.5 - 1)) / 2
    assert screen._a_speed(row) == pytest.approx((expected + true_med) / 2, abs=1e-12)


def test_holdings_chinese_command_aliases():
    """v270：简单汉字命令映射。"""
    import holdings

    for a in ("看持仓", "持仓", "看持有", "持有"):
        assert holdings.normalize_argv([a]) == ["list"], a
    for a in ("加", "添加", "增加", "加入", "增", "+"):
        assert holdings.normalize_argv([a, "金融科技"]) == ["add", "金融科技"], a
    for a in ("减", "删除", "删", "减少", "剔除", "剔"):
        assert holdings.normalize_argv([a, "金融科技"]) == ["remove", "金融科技"], a
    assert holdings.normalize_argv(["加金融科技"]) == ["add", "金融科技"]
    assert holdings.normalize_argv(["关注", "金融科技"]) == ["add", "金融科技", "--state", "watch"]
    assert holdings.normalize_argv(["取消关注", "金融科技"]) == ["unwatch", "金融科技"]
    assert holdings.normalize_argv(["删159851"]) == ["remove", "159851"]


def test_trigger_words_have_one_source():
    """v278：触发词只能有一份定义，避免文档/入口再次走偏。"""
    import atlas
    import distribution
    import screen
    import triggers

    assert atlas.TRIGGERS == triggers.ALL
    assert screen.TRIGGERS == triggers.FEATURE2
    assert distribution.TRIGGERS == triggers.FEATURE1
    assert not (triggers.FEATURE1 & triggers.FEATURE2)


def test_analyze_routes_trigger_to_atlas(monkeypatch):
    """v280：任何入口遇到功能一/二触发词都必须转 atlas。"""
    import sys
    import analyze
    import atlas

    seen: list[list[str]] = []

    def fake_main(argv):
        seen.append(list(argv))
        return 0

    monkeypatch.setattr(atlas, "main", fake_main)
    monkeypatch.setattr(sys, "argv", ["analyze.py", "选基"])
    assert analyze.main() == 0
    assert seen == [["选基"]]


def test_market_data_never_fills_future_values():
    import datetime as dt
    from types import SimpleNamespace
    from stats import market_data

    start = dt.date(2020, 1, 1)
    daily = [SimpleNamespace(date=start + dt.timedelta(days=i),
                             pe=None, pb=None, ps=None) for i in range(150)]
    daily[-1].pe = 10.0
    pcts, masks = market_data.compute(daily)
    assert all(v is None for v in pcts["PE"])
    assert not any(masks["PE"])


def test_condition5_ignores_future_financial_reports():
    import datetime as dt
    from types import SimpleNamespace
    import screen

    def point(period, visible, value):
        return SimpleNamespace(period=period, visible_from=visible,
                               np_ttm=value, equity=value, revenue_ttm=value)

    fin = [
        point(dt.date(2026, 9, 30), dt.date(2026, 10, 30), 100.0),
        point(dt.date(2026, 12, 31), dt.date(2027, 4, 1), 200.0),
    ]
    got = screen.c5_financial_growth(fin, ["PE"], as_of=dt.date(2026, 12, 1))
    assert got["status"] == "unjudged"
    assert "可见日截断" in got["detail"]


# ---------------------------------------------------------------- v298 新缓存 / 快照 / 并行
# 说明：统一用本文件的自定义 tmp fixture（仓库内 .test_tmp/<uuid>），
# 不用 pytest tmp_path——本仓库的 DSH/Windows 沙箱会拒绝 mkdtemp 目录。
# 所有缓存目录都被 monkeypatch 到 tmp，绝不读写仓库真实 cache。

def _v298_day(d, *, pe=None, pb=None, ps=None):
    from types import SimpleNamespace
    return SimpleNamespace(date=d, pe=pe, pb=pb, ps=ps)


def _v298_daily(n=160, *, pb_mode="linear"):
    import datetime as dt
    start = dt.date(2020, 1, 1)
    out = []
    for i in range(n):
        if pb_mode == "linear":
            pb = 1.0 + i * 0.001
        elif pb_mode == "zigzag":
            pb = 1.0 if i % 2 else 3.0
        else:
            pb = None
        out.append(_v298_day(start + dt.timedelta(days=i),
                             pe=10.0 + i * 0.01, pb=pb, ps=2.0 + i * 0.002))
    return out


def _v298_write_raw(raw, last, rows_hash="h1", payload=b"raw"):
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(payload)
    meta = raw.with_name(raw.name + ".meta.json")
    meta.write_text(json.dumps({"last_data_date": last, "rows": 1,
                                "rows_hash": rows_hash}), encoding="utf-8")
    return meta


def test_market_data_cache_hit_miss_and_signature(tmp, monkeypatch):
    """market_data：同数据命中、值/日期变化失效，缓存写到 tmp。"""
    import datetime as dt
    from stats import market_data

    monkeypatch.setattr(market_data, "_CACHE_ROOT", tmp / "pcts")
    orig = market_data.compute
    calls = {"n": 0}

    def counted(daily):
        calls["n"] += 1
        return orig(daily)

    monkeypatch.setattr(market_data, "compute", counted)
    daily = _v298_daily()
    p1, m1 = market_data.cached(daily, "cn_TEST")
    assert calls["n"] == 1
    assert (tmp / "pcts" / "cn_TEST.pkl").is_file()

    p2, m2 = market_data.cached(daily, "cn_TEST")
    assert calls["n"] == 1 and p2 == p1 and m2 == m1  # 命中，不再算

    daily[0].pe = 999.0
    p3, _ = market_data.cached(daily, "cn_TEST")
    assert calls["n"] == 2 and p3["PE"] != p2["PE"]

    daily[5].date = dt.date(2020, 1, 1) + dt.timedelta(days=1000)
    market_data.cached(daily, "cn_TEST")
    assert calls["n"] == 3  # 日期参与签名


def test_market_data_no_key_and_corrupt_cache(tmp, monkeypatch):
    """无 key 不落盘；坏 pickle 必须重算而不是抛错。"""
    from stats import market_data

    monkeypatch.setattr(market_data, "_CACHE_ROOT", tmp / "pcts")
    daily = _v298_daily(20)
    pcts, masks = market_data.cached(daily, None)
    assert set(pcts) == {"PE", "PB", "PS"} and set(masks) == {"PE", "PB", "PS"}
    assert not (tmp / "pcts").exists() or not any((tmp / "pcts").iterdir())

    path = market_data._path("cn_bad")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"not-a-pickle")
    pcts2, _ = market_data.cached(daily, "cn_bad")
    assert pcts2 == pcts
    assert path.is_file()


def test_market_data_missing_days_stay_none_and_no_future_leak():
    """缺失日分位必须是 None；某日分位不得受未来值影响（前缀不变）。"""
    from stats import market_data

    daily = _v298_daily(170, pb_mode="zigzag")
    daily[120].pb = None
    for p in daily:  # PE/PS 整条缺失：必须保持 None，不做任何填充
        p.pe = None
        p.ps = None
    pcts, masks = market_data.compute(daily)
    assert pcts["PB"][120] is None
    assert all(v is None for v in pcts["PB"][:99])
    # PE/PS 全缺失：整条 None，不填充
    assert all(v is None for v in pcts["PE"])
    assert not any(masks["PE"])

    j = 140
    sub_pcts, sub_masks = market_data.compute(daily[:j + 1])
    assert sub_pcts["PB"][j] == pcts["PB"][j]
    assert sub_masks["PB"] == masks["PB"][:j + 1]


def test_daily_cache_roundtrip_and_signature(tmp, monkeypatch):
    """daily_cache：sidecar 的截止日/内容哈希/raw 尺寸任一变化都失效。"""
    import datetime as dt
    import config
    from stats import daily_cache

    monkeypatch.setattr(config, "CACHE_DIR", tmp / "cache")
    raw = tmp / "cache" / "fundamental" / "cn" / "000300.json"
    _v298_write_raw(raw, "2026-12-01", "hash-a")
    daily = [_v298_day(dt.date(2026, 11, 30)), _v298_day(dt.date(2026, 12, 1))]
    start, end = dt.date(2026, 11, 30), dt.date(2026, 12, 1)
    daily_cache.save("cn", "000300", start, end, raw, daily)
    pkl = tmp / "cache" / "derived" / "daily" / "cn_000300.pkl"
    assert pkl.is_file()

    got = daily_cache.load("cn", "000300", start, end, raw)
    assert [p.date for p in got] == [p.date for p in daily]

    _v298_write_raw(raw, "2026-12-01", "hash-b", payload=b"raw")
    assert daily_cache.load("cn", "000300", start, end, raw) is None  # 内容哈希变

    _v298_write_raw(raw, "2026-12-01", "hash-b", payload=b"raw-changed-size")
    assert daily_cache.load("cn", "000300", start, end, raw) is None  # raw 尺寸变

    assert daily_cache.load("cn", "000300", start, end + dt.timedelta(days=1), raw) is None


def test_daily_cache_refuses_mismatched_last_date(tmp, monkeypatch):
    """daily 最后日期与 raw sidecar 截止日不一致时拒绝落盘（并发写保护）。"""
    import datetime as dt
    import config
    from stats import daily_cache

    monkeypatch.setattr(config, "CACHE_DIR", tmp / "cache")
    raw = tmp / "cache" / "fundamental" / "cn" / "000300.json"
    _v298_write_raw(raw, "2026-12-01")
    stale = [_v298_day(dt.date(2026, 11, 30))]  # 比 sidecar 旧
    daily_cache.save("cn", "000300", dt.date(2026, 11, 1),
                     dt.date(2026, 12, 1), raw, stale)
    assert not (tmp / "cache" / "derived" / "daily" / "cn_000300.pkl").exists()
    assert daily_cache.load("cn", "000300", dt.date(2026, 11, 1),
                            dt.date(2026, 12, 1), raw) is None


def test_daily_cache_missing_or_corrupt(tmp, monkeypatch):
    import datetime as dt
    import config
    from stats import daily_cache

    monkeypatch.setattr(config, "CACHE_DIR", tmp / "cache")
    raw = tmp / "cache" / "fundamental" / "cn" / "000300.json"
    assert daily_cache.load("cn", "000300", dt.date(2026, 1, 1),
                            dt.date(2026, 1, 2), raw) is None
    daily_cache.save("cn", "000300", dt.date(2026, 1, 1),
                     dt.date(2026, 1, 2), raw, [])  # 无 raw：静默 no-op
    _v298_write_raw(raw, "2026-01-02")
    daily = [_v298_day(dt.date(2026, 1, 2))]
    daily_cache.save("cn", "000300", dt.date(2026, 1, 1),
                     dt.date(2026, 1, 2), raw, daily)
    pkl = tmp / "cache" / "derived" / "daily" / "cn_000300.pkl"
    pkl.write_bytes(b"broken")
    assert daily_cache.load("cn", "000300", dt.date(2026, 1, 1),
                            dt.date(2026, 1, 2), raw) is None


def test_data_source_meta_sidecar_contracts_with_daily_cache(tmp, monkeypatch):
    """data_source 写 fundamental 时必须写 sidecar；daily_cache 能直接消费它。"""
    import datetime as dt
    import config
    import data_source
    from stats import daily_cache

    monkeypatch.setattr(config, "CACHE_DIR", tmp / "cache")
    monkeypatch.setenv("IIA_CACHE_MIRROR", "0")
    rows = [
        {"date": "2026-11-28", "cp": 1.0, "pe_ttm.mcw": 10.0,
         "pb.mcw": 1.0, "ps_ttm.mcw": 2.0},
        {"date": "2026-11-29", "cp": 1.1, "pe_ttm.mcw": 10.5,
         "pb.mcw": 1.1, "ps_ttm.mcw": 2.1},
        {"date": "2026-11-30", "cp": 1.2, "pe_ttm.mcw": 11.0,
         "pb.mcw": 1.2, "ps_ttm.mcw": 2.2},
    ]
    data_source._write_cache("fundamental", "cn", "000300",
                             {"saved": "2026-12-01T00:00:00", "data": rows})
    raw = data_source._cache_path("fundamental", "cn", "000300")
    assert raw.is_file()
    meta = json.loads((raw.with_name(raw.name + ".meta.json")).read_text(
        encoding="utf-8"))
    assert meta["last_data_date"] == "2026-11-30"
    assert meta["rows"] == 3 and len(meta["rows_hash"]) == 64
    assert not (tmp / "cache" / "cn" / "000300").exists()  # 镜像已关

    daily = [_v298_day(dt.date(2026, 11, 28)), _v298_day(dt.date(2026, 11, 29)),
             _v298_day(dt.date(2026, 11, 30))]
    daily_cache.save("cn", "000300", dt.date(2026, 11, 28),
                     dt.date(2026, 11, 30), raw, daily)
    got = daily_cache.load("cn", "000300", dt.date(2026, 11, 28),
                           dt.date(2026, 11, 30), raw)
    assert [p.date for p in got] == [p.date for p in daily]


def test_criteria_cache_hit_miss_and_invalidation(tmp, monkeypatch):
    """criteria_cache：同输入只算一次；费率/参数/日频任一变化都重算。"""
    import datetime as dt
    import gzip
    import pickle
    import config
    from stats import criteria_cache

    monkeypatch.setattr(config, "CACHE_DIR", tmp / "cache")
    calls = {"n": 0}

    def fake_summary(daily, pcts, masks, current, *, max_quarters,
                     annual_fee, trade_cost, **kwargs):
        calls["n"] += 1
        return {"fee": annual_fee, "kw": dict(kwargs)}

    monkeypatch.setattr(criteria_cache.criteria, "summary_for_screen", fake_summary)
    daily = [_v298_day(dt.date(2026, 11, 1) + dt.timedelta(days=i),
                       pe=10.0 + i, pb=1.0, ps=2.0) for i in range(5)]
    pcts = {m: [0.1] * 5 for m in ("PE", "PB", "PS")}
    masks = {m: [True] * 5 for m in ("PE", "PB", "PS")}
    current = {m: 0.1 for m in ("PE", "PB", "PS")}
    params = {"max_quarters": 8, "trade_cost": 0.001, "rule_version": "v-test"}
    args = ("cn", "TEST", daily, pcts, masks, current)

    got = criteria_cache.get_or_compute(*args, 0.005, params)
    assert got["fee"] == 0.005 and got["kw"] == {}
    assert calls["n"] == 1
    assert criteria_cache.get_or_compute(*args, 0.005, params) is not None
    assert calls["n"] == 1  # 命中
    # 带额外 kwargs 时绕过缓存，不能拿旧结果冒充新输入
    got = criteria_cache.get_or_compute(*args, 0.005, params,
                                        fundamental_lookup={"PE": 1})
    assert got["kw"] == {"fundamental_lookup": {"PE": 1}}
    assert calls["n"] == 2
    pdir = tmp / "cache" / "derived" / "criteria"
    with gzip.open(pdir / "cn_TEST.pkl", "rb") as f:
        sig_before_kw = pickle.load(f)["sig"]
    criteria_cache.get_or_compute(*args, 0.005, params,
                                  fundamental_lookup={"PE": 2})
    assert calls["n"] == 3
    with gzip.open(pdir / "cn_TEST.pkl", "rb") as f:
        assert pickle.load(f)["sig"] == sig_before_kw  # kwargs 调用不覆盖旧缓存
    assert criteria_cache.get_or_compute(*args, 0.005, params) is not None
    assert calls["n"] == 3  # 原无 kwargs 缓存仍命中

    criteria_cache.get_or_compute(*args, 0.006, params)
    assert calls["n"] == 4  # 费率参与签名
    criteria_cache.get_or_compute(*args, 0.006, {**params, "rule_version": "v2"})
    assert calls["n"] == 5  # 参数参与签名
    daily[0].date = daily[0].date + dt.timedelta(days=1)
    criteria_cache.get_or_compute(*args, 0.006, params)
    assert calls["n"] == 6  # 日期参与签名
    daily[0].pe = 123.0
    criteria_cache.get_or_compute(*args, 0.006, params)
    assert calls["n"] == 7  # 日频 pe 参与签名
    daily[0].pb = 1.25
    criteria_cache.get_or_compute(*args, 0.006, params)
    assert calls["n"] == 8  # 日频 pb 参与签名
    daily[0].ps = 2.5
    criteria_cache.get_or_compute(*args, 0.006, params)
    assert calls["n"] == 9  # 日频 ps 参与签名
    # v489 回归：日期、估值不变，只改 cp 或 r_cp 必须重算
    daily[0].cp = 100.0 + 1.0
    criteria_cache.get_or_compute(*args, 0.006, params)
    assert calls["n"] == 10  # 日频 cp 参与签名
    daily[0].r_cp = 100.0 + 2.0
    criteria_cache.get_or_compute(*args, 0.006, params)
    assert calls["n"] == 11  # 日频 r_cp 参与签名
    assert not list(pdir.glob("*.tmp"))
    with gzip.open(pdir / "cn_TEST.pkl", "rb") as f:
        obj = pickle.load(f)
    assert obj.get("version") == criteria_cache.CACHE_VERSION
    # 旧版本缓存即使签名碰巧相同也不得命中。
    obj["version"] = "criteria-cache-v1"
    with gzip.open(pdir / "cn_TEST.pkl", "wb") as f:
        pickle.dump(obj, f, protocol=4)
    criteria_cache.get_or_compute(*args, 0.006, params)
    assert calls["n"] == 12


def test_criteria_cache_corrupt_pickle_recomputes(tmp, monkeypatch):
    import datetime as dt
    import config
    from stats import criteria_cache

    monkeypatch.setattr(config, "CACHE_DIR", tmp / "cache")
    calls = {"n": 0}

    def fake_summary(*a, **k):
        calls["n"] += 1
        return {"ok": True}

    monkeypatch.setattr(criteria_cache.criteria, "summary_for_screen", fake_summary)
    daily = [_v298_day(dt.date(2026, 11, 1))]
    pcts = {m: [0.1] for m in ("PE", "PB", "PS")}
    masks = {m: [True] for m in ("PE", "PB", "PS")}
    current = {m: 0.1 for m in ("PE", "PB", "PS")}
    params = {"max_quarters": 8, "trade_cost": 0.001}
    args = ("cn", "TEST", daily, pcts, masks, current)
    criteria_cache.get_or_compute(*args, 0.005, params)
    pkl = tmp / "cache" / "derived" / "criteria" / "cn_TEST.pkl"
    pkl.write_bytes(b"broken")
    got = criteria_cache.get_or_compute(*args, 0.005, params)
    assert got == {"ok": True} and calls["n"] == 2


def _v298_tree_state(root):
    if not root.exists():
        return {}
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


def test_cache_gc_default_is_read_only(tmp, monkeypatch, capsys):
    """cache_gc：默认只读巡检，一个文件都不删（主缓存/镜像都不动）。"""
    import time
    import config
    import cache_gc

    monkeypatch.setattr(config, "CACHE_DIR", tmp / "cache")
    root = tmp / "cache"
    mirror = root / "cn" / "000001" / "fundamental.json"
    main = root / "fundamental" / "cn" / "000001.json"
    mirror.parent.mkdir(parents=True)
    main.parent.mkdir(parents=True)
    mirror.write_bytes(b"mirror")
    main.write_bytes(b"main")
    os.utime(main, (time.time() + 10, time.time() + 10))

    before = _v298_tree_state(root)
    assert cache_gc.main([]) == 0
    out = capsys.readouterr().out
    assert "只读巡检" in out and "未改动任何文件" in out
    assert _v298_tree_state(root) == before


def test_cache_gc_apply_reclaims_safe_mirror_only(tmp, monkeypatch, capsys):
    """cache_gc --apply：可回收镜像才删；raw 主缓存与无主镜像必须保留。"""
    import time
    import config
    import cache_gc

    monkeypatch.setattr(config, "CACHE_DIR", tmp / "cache")
    root = tmp / "cache"
    safe_mirror = root / "cn" / "000001" / "fundamental.json"
    main = root / "fundamental" / "cn" / "000001.json"
    orphan = root / "cn" / "000002" / "fundamental.json"
    for p in (safe_mirror, main, orphan):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    os.utime(main, (time.time() + 10, time.time() + 10))

    assert cache_gc.main(["--apply", "--keep-derived", "--target-mb", "0"]) == 0
    assert "回收" in capsys.readouterr().out
    assert main.is_file()                     # 主缓存永不删
    assert not safe_mirror.exists()           # 有替代的镜像可回收
    assert orphan.is_file()                   # 唯一副本保留


def test_atlas_dated_report_names():
    import atlas

    p = atlas._dated_report(pathlib.Path("x") / "20261201", "选指报告")
    assert p.name == "选指报告_2026-12-01.html"


def test_atlas_cache_fingerprint_stable_and_mtime_sensitive(tmp, monkeypatch):
    import atlas

    monkeypatch.setattr(atlas, "BASE", tmp)
    f = tmp / "cache" / "fundamental" / "cn" / "000300.json"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"a")
    fp1 = atlas._cache_fingerprint()
    assert fp1 == atlas._cache_fingerprint()
    (tmp / "cache" / "fundamental" / "cn" / "x.tmp").write_bytes(b"ignored")
    assert atlas._cache_fingerprint() == fp1  # .tmp 不参与
    f.write_bytes(b"changed-size")
    assert atlas._cache_fingerprint() != fp1


def test_atlas_cache_can_reuse_requires_full_snapshot(tmp, monkeypatch):
    import atlas
    import report_identity
    import report_verify

    monkeypatch.setattr(atlas, "BASE", tmp)
    monkeypatch.setattr(atlas, "_cache_fingerprint", lambda: "fp-fixed")
    (tmp / "VERSION").write_text("298", encoding="utf-8")
    out = tmp / "atlas"
    scr = tmp / "reports_screen" / "20261201"
    dist = tmp / "reports_distribution" / "20261201"
    out.mkdir(parents=True)
    scr.mkdir(parents=True)
    dist.mkdir(parents=True)
    (scr / "results.json").write_text('{"counts": {}, "params_hash": "p"}',
                                      encoding="utf-8")
    (scr / "选指报告_2026-12-01.html").write_text("s", encoding="utf-8")
    (dist / "估值分布_2026-12-01.html").write_text("d", encoding="utf-8")
    ident = report_identity.with_build_id(report_identity.build_identity(
        tmp, None, "fp-fixed"))
    meta = {"version": "298", "trigger": "选指", "fingerprint": "fp-fixed",
            "build_id": ident["build_id"], "reuse_identity": ident}
    (out / ".atlas_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    # 无有效封签（legacy 三 HTML）绝不复用，即使触发词同义。
    assert not atlas._cache_can_reuse(out, scr, dist, "选指")
    monkeypatch.setattr(report_verify, "verify_sealed_light",
                        lambda *a, **k: {"ok": True, "integrity_ok": True,
                                         "anchor_state": "unanchored",
                                         "delivery_state": "sealed_unanchored"})
    # 触发词只负责路由：选指/选基都可复用同一封存报告。
    assert atlas._cache_can_reuse(out, scr, dist, "选指")
    assert atlas._cache_can_reuse(out, scr, dist, "选基")
    # 文档/非输出代码变化不影响该身份（身份只由语义字段计算）。
    assert ident == report_identity.with_build_id(report_identity.build_identity(
        tmp, None, "fp-fixed"))
    # 旧 meta 无 reuse_identity → 不复用。
    meta_old = {k: v for k, v in meta.items() if k != "reuse_identity"}
    (out / ".atlas_meta.json").write_text(json.dumps(meta_old), encoding="utf-8")
    assert not atlas._cache_can_reuse(out, scr, dist, "选指")
    (out / ".atlas_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    # 指纹/输出模式变化 → 不复用。
    meta["version"] = "297"
    (out / ".atlas_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    assert atlas._cache_can_reuse(out, scr, dist, "选指")  # 版本号不进身份
    meta["version"] = "298"
    meta["fingerprint"] = "other"
    (out / ".atlas_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    assert not atlas._cache_can_reuse(out, scr, dist, "选指")
    meta["fingerprint"] = "fp-fixed"
    ident_both = report_identity.with_build_id(report_identity.build_identity(
        tmp, None, "fp-fixed", focus="both"))
    meta["reuse_identity"] = ident_both
    meta["build_id"] = ident_both["build_id"]
    (out / ".atlas_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    assert not atlas._cache_can_reuse(out, scr, dist, "选指")  # focus 不同 → 不复用
    (dist / "估值分布_2026-12-01.html").unlink()
    assert not atlas._cache_can_reuse(out, scr, dist, "选指")


def test_atlas_write_meta_carries_snapshot_fields(tmp, monkeypatch):
    import atlas

    monkeypatch.setattr(atlas, "BASE", tmp)
    monkeypatch.setattr(atlas, "_cache_fingerprint", lambda: "fp-fixed")
    (tmp / "VERSION").write_text("298", encoding="utf-8")
    out = tmp / "atlas"
    scr = tmp / "reports_screen" / "20261201"
    dist = tmp / "reports_distribution" / "20261201"
    scr.mkdir(parents=True)
    dist.mkdir(parents=True)
    counts = {"total": 557, "selected": 20, "unjudged": 6,
              "data_cutoff": "2026-12-01",
              "conservative_data_end_by_area": {"cn": "2026-12-01"},
              "counts_by_area": {"cn": 520, "hk": 36, "us": 1}}
    (scr / "results.json").write_text(
        json.dumps({"counts": counts, "params_hash": "abc123"}), encoding="utf-8")
    atlas._write_meta(out, scr, dist, "选指")
    meta = json.loads((out / ".atlas_meta.json").read_text(encoding="utf-8"))
    assert meta["version"] == "298" and meta["trigger"] == "选指"
    assert meta["fingerprint"] == "fp-fixed"
    assert meta["counts"] == counts and meta["params_hash"] == "abc123"
    assert meta["conservative_data_end_by_area"] == {"cn": "2026-12-01"}
    assert meta["counts_by_area"]["hk"] == 36
    assert "latest_data_date_by_area" not in meta
    assert "data_end_by_area" not in meta and "data_end_max_by_area" not in meta
    assert not list(out.glob("*.tmp"))


def test_atlas_run_parallel_commands_env_and_resume(tmp, monkeypatch):
    """不启动真实子进程：只验证并行命令、环境与 --resume 传递。"""
    import subprocess
    import atlas

    procs = []

    class FakePopen:
        def __init__(self, cmd, **kw):
            self.cmd = list(cmd)
            self.kw = kw
            self.returncode = 0
            procs.append(self)

        def communicate(self):
            return "", None

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    rc = atlas._run_parallel(tmp / "scr", tmp / "dist", 4, "low", resume=True)
    assert rc == (0, 0) and len(procs) == 2
    screen_cmd, dist_cmd = procs[0].cmd, procs[1].cmd
    assert screen_cmd[1] == "screen.py" and "--screen-only" in screen_cmd
    assert "--resume" in screen_cmd and "--workers" in screen_cmd
    assert dist_cmd[1] == "distribution.py" and "--distribution-only" in dist_cmd
    assert "--resume" not in dist_cmd
    for p in procs:
        assert p.kw["env"]["IIA_ATLAS_CHILD"] == "1"
        assert p.kw["env"]["IIA_CACHE_MIRROR"] == "0"
        assert p.kw["env"]["PYTHONIOENCODING"] == "utf-8"
        assert p.kw["cwd"] == str(atlas.BASE)

    procs.clear()
    atlas._run_parallel(tmp / "scr", tmp / "dist", 2, "all", resume=False)
    assert all("--resume" not in p.cmd for p in procs)


def test_atlas_main_snapshot_reuse_and_parallel_wiring(tmp, monkeypatch):
    """atlas.main：复用快照时不出子进程；重算时先预取再并行/顺序，--refresh 不传 resume。"""
    import atlas
    import snapshot
    import screen
    import distribution

    monkeypatch.setattr(atlas, "BASE", tmp)
    (tmp / "VERSION").write_text("298", encoding="utf-8")
    monkeypatch.setattr(atlas, "_write_combined", lambda *a, **k: None)
    monkeypatch.setattr(atlas, "_write_meta", lambda *a, **k: None)
    import report_seal
    monkeypatch.setattr(report_seal, "build_key_values", lambda *a, **k: None)
    monkeypatch.setattr(report_seal, "write_seal", lambda *a, **k: None)
    import report_audit
    monkeypatch.setattr(report_audit, "audit", lambda *a, **k: {"passed": True, "checks": []})
    # 本测试只验证编排接线；R-07 的产物校验由 test_review_screen.py 单独覆盖。
    monkeypatch.setattr(atlas, "_screen_run_problems", lambda *a, **k: [])
    monkeypatch.setattr(atlas, "_distribution_run_problems", lambda *a, **k: [])
    calls = {}

    def warm(workers=8, targets=None):
        calls["warm"] = workers
        calls["targets"] = targets

    monkeypatch.setattr(snapshot, "warm_daily", warm)
    monkeypatch.setattr(snapshot, "detect_targets",
                        lambda *a, **k: {"cn": __import__("datetime").date.today()})

    monkeypatch.setattr(atlas, "_cache_can_reuse", lambda *a, **k: True)
    monkeypatch.setattr(atlas, "_reuse_screen_rc", lambda *a, **k: 0)
    assert atlas.main(["选指", "--out", str(tmp / "out-reuse")]) == 0
    assert "warm" not in calls  # 命中快照，不应预取

    monkeypatch.setattr(atlas, "_cache_can_reuse", lambda *a, **k: False)
    monkeypatch.setattr(screen, "main",
                        lambda argv: calls.setdefault("screen", list(argv)) and 0)
    monkeypatch.setattr(distribution, "main",
                        lambda argv: calls.setdefault("dist", list(argv)) and 0)
    monkeypatch.setenv("IIA_ATLAS_SEQUENTIAL", "1")
    assert atlas.main(["选指", "--out", str(tmp / "out-seq"), "--workers", "3"]) == 0
    assert calls["warm"] == 3
    assert "--resume" in calls["screen"]
    assert "--focus" in calls["dist"]

    calls.clear()
    seen = {}

    def fake_parallel(scr, dist, workers, focus, resume=False):
        seen.update(workers=workers, focus=focus, resume=resume, scr=scr, dist=dist)
        return (0, 0)

    monkeypatch.setattr(atlas, "_run_parallel", fake_parallel)
    monkeypatch.delenv("IIA_ATLAS_SEQUENTIAL", raising=False)
    assert atlas.main(["低估高估指数占比", "--out", str(tmp / "out-par"),
                       "--workers", "2", "--refresh"]) == 0
    assert calls["warm"] == 2 and seen["resume"] is False
    assert seen["focus"] == "both" and seen["workers"] == 2


def test_snapshot_warm_daily_counts_args_and_isolation(monkeypatch, capsys):
    """snapshot.warm_daily：不联网、逐只按 area 取数、失败不吞、统一截止日。"""
    import datetime as dt
    from types import SimpleNamespace
    import snapshot

    infos = [
        SimpleNamespace(area="cn", code="000300", name="沪深300",
                        launch_date="2005-04-08"),
        SimpleNamespace(area="hk", code="HSI", name="恒生指数",
                        launch_date="1990-01-01"),
    ]
    monkeypatch.setattr(snapshot.index_universe, "get_universe",
                        lambda: SimpleNamespace(items=infos))
    calls = []

    class FakeDS:
        def __init__(self, *a, **k):
            pass

        def fetch_fundamental(self, code, start, end, area=None):
            calls.append((code, start, end, area))
            if code == "HSI":
                raise RuntimeError("boom")
            return SimpleNamespace(ok=True, reason="")

    monkeypatch.setattr(snapshot.data_source, "DataSource", FakeDS)
    monkeypatch.setattr(snapshot, "last_data_date", lambda area, code: None)
    monkeypatch.setattr(snapshot, "detect_targets",
                        lambda *a, **k: {"cn": dt.date.today(), "hk": dt.date.today()})
    got = snapshot.warm_daily(workers=2)
    assert got["total"] == 2 and got["ok"] == 1 and len(got["failed"]) == 1
    assert any(c[0] == "000300" and c[1] == dt.date(2005, 4, 8)
               and c[2] == dt.date.today() and c[3] == "cn" for c in calls)
    assert any(c[0] == "HSI" and c[1] == dt.date(2000, 1, 1) and c[3] == "hk"
               for c in calls)
    out = capsys.readouterr().out
    assert "快照预取：1/2" in out and "失败 1" in out


# ---------------------------------------------------------------- v384：本地卫生强制收尾

def _cleanup_fixture(root, *, cache_mode="ok"):
    """最小仓库夹具：只用于验证 iia_cleanup 的自动收尾，不碰真实 cache。"""
    import json as _json
    root.mkdir(parents=True, exist_ok=True)
    (root / "VERSION").write_text("384", encoding="utf-8")
    (root / "cache_gc.py").write_text(
        "import os,sys\n"
        "print('当前大小：1.0 MB')\n"
        "if os.environ.get('IIA_TEST_CACHE_MODE') == 'warn':\n"
        "    print('清扫完成：1.0 MB -> 0.9 MB（回收 0.1 MB）')\n"
        "    print('  [!] 回收失败 cache/derived/x.pkl：PermissionError denied')\n"
        "else:\n"
        "    print('清扫完成：1.0 MB -> 1.0 MB（回收 0.0 MB）')\n",
        encoding="utf-8")
    payload = {"root": str(root), "latest_group": "20261214",
               "complete_groups": ["20260101", "20261214"],
               "old_groups": ["20260101"], "legacy_groups": [], "obsolete_groups": [],
               "single_groups": [], "single_latest": {}, "single_obsolete_groups": [],
               "warnings": ["报告组不完整：20260102"], "errors": [],
               "exit_code": 0, "cache_mb": 0.0, "temp_dirs": [], "sensitive": [],
               "cleanup_allowed": True, "cleanup_blockers": []}
    (root / "hygiene.py").write_text(
        "import json\nprint(" + repr(_json.dumps(payload, ensure_ascii=False)) + ")\n", encoding="utf-8")
    (root / ".iia_sync.json").write_text(_json.dumps(
        {"files": {"VERSION": "x", "cache_gc.py": "x", "hygiene.py": "x"}}), encoding="utf-8")
    names = {
        "reports_atlas": ["build_info.json", "seal.json", "估值分布与选指报告_{iso}.html"],
        "reports_screen": ["build_info.json", "选指报告_{iso}.html"],
        "reports_distribution": ["build_info.json", "估值分布_{iso}.html"],
    }
    for top, templates in names.items():
        for day in ("20260101", "20260102", "20261214"):
            d = root / top / day
            d.mkdir(parents=True, exist_ok=True)
            iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
            for t in templates:
                (d / t.format(iso=iso)).write_text("<html>" + "有效" * 60 + "</html>", encoding="utf-8")
    for rel, text in {
        "cache/fundamental/cn/000001.json": "{}",
        "cache/derived/criteria/ok.pkl": "x",
        "holdings.json": '{"secret":"do-not-touch"}',
        "_secrets/api_key.txt": "x",
        "_sync_conflicts/20260101_000000/local/precious.txt": "x",
        "old.log": "x",
        "__pycache__/m.pyc": "x",
        ".pytest_tmp/junk": "x",
        "pytest-cache-files-abc/junk": "x",
    }.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


def test_v384_auto_cleanup_force_apply_and_protects_user_data(tmp, monkeypatch, capsys):
    import iia_cleanup
    import report_verify
    repo = _cleanup_fixture(tmp / "repo")
    monkeypatch.setattr(report_verify, "verify_sealed_light",
                        lambda *a, **k: {"ok": True, "integrity_ok": True,
                                         "anchor_state": "unanchored",
                                         "delivery_state": "sealed_unanchored"})
    # 普通调用在 pytest 环境自动跳过（不碰真实仓库）
    assert iia_cleanup.auto_cleanup("atlas", repo=repo)["skipped"] is True
    assert (repo / "old.log").is_file()
    # force=True 才会在夹具上真正执行
    res = iia_cleanup.auto_cleanup("atlas", repo=repo, force=True)
    iia_cleanup.report_auto(res)
    assert res["ok"] is True and res["trigger"] == "atlas"
    assert any("已删除 旧报告组" in s for s in res["summary"])
    assert "本地清理（atlas）：清理完成" in capsys.readouterr().out
    for gone in ("reports_atlas/20260101", "reports_screen/20260101",
                 "old.log", "__pycache__", ".pytest_tmp", "pytest-cache-files-abc"):
        assert not (repo / gone).exists(), gone
    for kept in ("reports_atlas/20261214", "reports_screen/20261214", "reports_distribution/20261214",
                 "reports_atlas/20260102",
                 "cache/fundamental/cn/000001.json", "cache/derived/criteria/ok.pkl",
                 ".iia_sync.json", "holdings.json", "_secrets/api_key.txt",
                 "_sync_conflicts/20260101_000000/local/precious.txt"):
        assert (repo / kept).exists(), kept


def test_v384_auto_cleanup_failure_is_never_reported_as_success(tmp, monkeypatch):
    import iia_cleanup
    repo = _cleanup_fixture(tmp / "repo-warn")
    monkeypatch.setenv("IIA_TEST_CACHE_MODE", "warn")
    res = iia_cleanup.auto_cleanup("atlas", repo=repo, force=True)
    assert res["ok"] is False and res["rc"] == 1
    assert any("cache_gc 警告" in s for s in res["summary"])
    # 显式关闭开关生效
    monkeypatch.setenv("IIA_NO_AUTO_CLEANUP", "1")
    skipped = iia_cleanup.auto_cleanup("analyze", repo=repo)
    assert skipped["skipped"] is True and skipped["reason"] == "IIA_NO_AUTO_CLEANUP"


def test_v385_all_entry_guards_run_pre_post_and_never_change_primary_result(monkeypatch, capsys):
    """v487：分析入口不再自动清理；返回码/异常传播保持原样，清理只由显式维护命令执行。"""
    import importlib
    import sys
    import atlas
    import analyze
    import run
    import screen
    import distribution
    import precompute
    import iia_cleanup
    iia_main = importlib.import_module("iia.__main__")
    calls = []

    def fake_auto(trigger):
        calls.append(trigger)
        return {"ok": True, "skipped": False, "rc": 0, "trigger": trigger,
                "summary": ["清理完成"], "output": ""}

    monkeypatch.setattr(iia_cleanup, "auto_cleanup", fake_auto)
    for mod, name in ((atlas, "atlas"), (analyze, "analyze"), (run, "run"),
                      (screen, "screen"), (distribution, "distribution"),
                      (precompute, "precompute")):
        monkeypatch.setattr(mod, "main", lambda: 0)
        assert mod._cli() == 0, name
        assert calls == [], f"{name} 分析入口不得自动清理"
    monkeypatch.setattr(iia_main, "main", lambda: 0)
    monkeypatch.setattr(sys, "argv", ["iia", "analyze", "沪深300"])
    assert iia_main._cli() == 0
    assert calls == []
    # 主流程原本的非零业务码原样保留
    monkeypatch.setattr(atlas, "main", lambda: 4)
    assert atlas._cli() == 4 and calls == []
    # 主流程异常原样继续抛出

    def boom():
        raise RuntimeError("主流程失败")

    monkeypatch.setattr(atlas, "main", boom)
    import pytest
    with pytest.raises(RuntimeError, match="主流程失败"):
        atlas._cli()
    assert calls == []
    captured = capsys.readouterr()
    assert "清理" not in captured.out and "清理" not in captured.err


# ================================================================ v395 集成门禁回归
# M-14/M-17/M-18/M-20/L-02/L-03：发布自检全量发现、版本锁三路覆盖、UTF-8 与文档口径。
def _copy_for_gate(tmp):
    """复制不含 .git/缓存/报告/临时目录的隔离副本，供门禁行为测试。"""
    import shutil

    dst = tmp / "gate_copy"
    ignore = shutil.ignore_patterns(
        ".git", "cache", "reports", "reports_*", "official_evidence", "__pycache__", ".pytest_tmp",
        ".test_tmp", ".pytest_cache", "_snapshots", "_sync_conflicts", ".iia_traces", "*.pyc", "*.log",
        "指数投资分析Skill方案.html", "论证过程记录.html", "架构论证方案.html")
    shutil.copytree(BASE, dst, ignore=ignore)
    return dst


def _refresh_copy_state(copy_dir):
    """让隔离副本的 manifest.docs_sha256 与 version_lock 对齐副本当前树。

    低08：测试不应要求真实工作树处于已发布干净状态；副本内自洽即可验证门禁行为。
    """
    code = (
        "import json, pathlib, sys; root=pathlib.Path(sys.argv[1]); sys.path.insert(0, str(root)); "
        "import precommit_check as pcc, version_consistency as vc; pcc.BASE=root; vc.BASE=root; "
        "vc.LOCK=root/'version_lock.json'; live=pcc.docs_fingerprint(list(pcc.DOC_FILES)); "
        "mp=root/'manifest.json'; mf=json.loads(mp.read_text(encoding='utf-8')); "
        "mf['docs_sha256']=live; mp.write_text(json.dumps(mf, ensure_ascii=False, indent=2)+'\\n', "
        "encoding='utf-8', newline=''); vc.write_lock()"
    )
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(copy_dir.parent),
           "PYTHONDONTWRITEBYTECODE": "1"}
    r = subprocess.run([sys.executable, "-c", code, str(copy_dir)], cwd=str(copy_dir),
                       env=env, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60)
    assert r.returncode == 0, (r.stdout + r.stderr)[-1200:]
    return copy_dir


def test_v395_quick_and_full_gates_reject_stale_version_lock(tmp):
    """M-18：改受控源文件不更新 version_lock 时，quick 与完整 CI 入口都非零。"""
    copy_dir = _refresh_copy_state(_copy_for_gate(tmp))
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp),
           "PYTHONDONTWRITEBYTECODE": "1"}
    # 篡改源码但不更新锁（release.py 属于受控树）
    with open(copy_dir / "release.py", "a", encoding="utf-8") as f:
        f.write("\n# stale-lock probe: 改源码不更新 version_lock\n")
    q = subprocess.run(
        [sys.executable, str(copy_dir / "ci_check.py"), "--quick"],
        cwd=str(copy_dir), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=900)
    qout = (q.stdout or "") + (q.stderr or "")
    assert q.returncode != 0, qout[-1500:]
    assert "版本/文档/代码锁" in qout and "CI 未通过" in qout, qout[-1500:]
    assert "version_lock" in qout, qout[-1500:]

    # 平台 CI 等价入口：完整 ci_check.main()（仅把慢回归步骤打桩，锁检查照跑）
    c = subprocess.run(
        [sys.executable, "-c",
         "import ci_check; ci_check.step_tests = lambda: True; "
         "raise SystemExit(ci_check.main([]))"],
        cwd=str(copy_dir), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=900)
    cout = (c.stdout or "") + (c.stderr or "")
    assert c.returncode != 0, cout[-1500:]
    assert "版本/文档/代码锁" in cout and "CI 未通过" in cout, cout[-1500:]

    # git hook 的同一判据（precommit_check.version_lock_errors）也拒绝过期锁
    h = subprocess.run(
        [sys.executable, "-c",
         "import precommit_check; errs = precommit_check.version_lock_errors(); "
         "assert errs, 'stale lock should be rejected'; print(errs[0])"],
        cwd=str(copy_dir), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120)
    assert h.returncode == 0, (h.stdout or "") + (h.stderr or "")
    assert h.stdout.strip(), "precommit_check.version_lock_errors() 必须返回具体拒绝原因"
    assert any(k in h.stdout for k in ("version_lock", "代码/文档树", "文档指纹不一致")), h.stdout


def test_v395_ci_workflow_and_precommit_use_full_gate_and_utf8_env(monkeypatch):
    wf = (BASE / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "python ci_check.py" in wf
    assert "python check_no_secret.py" in wf
    assert 'PYTHONUTF8: "1"' in wf and 'PYTHONIOENCODING: "utf-8"' in wf
    # CI 必须跑完整 ci_check（不能退回只跑 compileall/secret/pytest 的旧三步）
    assert "python -m compileall" not in wf
    assert "python -m pytest stats" not in wf
    pc = (BASE / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert "ci_check.py --quick" in pc and "版本锁" in pc
    import ci_check
    called: list[str] = []
    for name in ("step_compile", "step_version", "step_docs_current", "step_secrets",
                 "step_version_lock", "step_tests"):
        monkeypatch.setattr(ci_check, name,
                            lambda n=name: (called.append(n) or True))
    assert ci_check.main(["--quick"]) == 0
    assert "step_version_lock" in called and "step_secrets" in called
    assert "step_tests" not in called


def test_v395_selfcheck_discovers_all_stats_tests_and_guards_recursion(monkeypatch):
    """M-14：selfcheck 的回归必须是自动发现整个 stats/，并给子进程递归标记。"""
    import selfcheck
    on_disk = sorted(p.name for p in (BASE / "stats").iterdir()
                     if p.is_file() and (p.name.startswith("test_") or p.name.endswith("_test.py")))
    assert len(on_disk) >= 5
    assert selfcheck.TEST_TARGET == "stats"
    assert selfcheck.discover_test_files() == on_disk
    assert "test_platform.py" in on_disk and "test_review_platform.py" in on_disk
    captured = {}

    class _R:
        returncode = 0
        stdout = "1 passed"
        stderr = ""

    def fake_run(cmd, **kw):
        captured["cmd"] = list(cmd)
        captured["env"] = dict(kw.get("env") or {})
        return _R()

    monkeypatch.setattr(selfcheck.subprocess, "run", fake_run)
    # 低08：用 monkeypatch 换新列表，测试结束自动恢复原对象，绝不残留假错误/假成功。
    monkeypatch.setattr(selfcheck, "errors", [])
    monkeypatch.setattr(selfcheck, "oks", [])
    monkeypatch.setattr(selfcheck, "warns", [])
    selfcheck.check_stats()
    cmd = captured["cmd"]
    assert "stats" in cmd, cmd
    assert not any(str(part).endswith(".py") for part in cmd[3:]), (
        f"selfcheck 又退回固定单文件清单：{cmd}")
    assert captured["env"].get("IIA_IN_SELFCHECK") == "1"
    assert captured["env"].get("PYTHONUTF8") == "1"
    assert captured["env"].get("PYTHONIOENCODING", "").lower() == "utf-8"
    assert selfcheck.oks and "stats/" in selfcheck.oks[-1]

    class _F:
        returncode = 1
        stdout = "FAILED stats/test_gate_probe.py::test_forced_failure"
        stderr = ""

    monkeypatch.setattr(selfcheck.subprocess, "run", lambda *a, **k: _F())
    monkeypatch.setattr(selfcheck, "errors", [])
    monkeypatch.setattr(selfcheck, "oks", [])
    selfcheck.check_stats()
    joined = "\n".join(selfcheck.errors)
    assert "代码回归失败" in joined and "test_gate_probe.py" in joined, joined


def test_v395_selfcheck_emits_failure_line_on_unexpected_exception(monkeypatch, capsys):
    """selfcheck 崩溃不能静默：顶层异常也必须留下 ✗ 行（配合 release 预检识别）。"""
    import selfcheck

    def boom():
        raise RuntimeError("boom-probe")

    monkeypatch.setattr(selfcheck, "main", boom)
    rc = selfcheck._cli_entry()
    cap = capsys.readouterr()
    combined = (cap.out or "") + (cap.err or "")
    assert rc == 1
    assert any(ln.strip().startswith("✗") and "自检异常终止" in ln
               for ln in combined.splitlines()), combined


def test_v395_docs_readme_states_and_arch_sync_with_implementation():
    """v489：入口文档无占位残留；保留 Skill 方案与论证记录两份主文档。"""
    import docs_current
    readme = (BASE / "README.md").read_text(encoding="utf-8")
    assert "{states}" not in readme
    for label in ("可投候选：全部硬条件通过", "否决：有明确失败原因",
                  "资料不全（未判定）：资料没取全，不构成否决"):
        assert label in readme, label
    plan = (BASE / "指数投资分析Skill方案.md").read_text(encoding="utf-8")
    assert "先说清楚" in plan
    assert "口径规约" not in plan and "业务规则依据" not in plan
    for heading in ("这个技能能做什么", "怎么用、交付什么", "结果怎么读",
                    "运行条件、出错怎么办、安全边界", "依据、验收与版本"):
        assert heading in plan, heading
    assert "选指" in plan and "估值分布" in plan and "单指数" in plan
    assert "仓库不自算" in plan and "不逐点对齐" in plan
    assert "以后专题" in plan and "931454" in plan
    assert "理杏仁 PB" in plan and "美股财务字段未验证" in plan
    assert not (BASE / "数字口径与数字审计.md").exists()
    assert not (BASE / "docs" / "unified_plan_v3.0.md").exists()
    assert not (BASE / "指数投资分析口径规约：定义-判定-应用-验证.md").exists()
    assert not docs_current.critical_doc_errors()
    assert not docs_current.check()
    ci_src = (BASE / "ci_check.py").read_text(encoding="utf-8")
    pc_src = (BASE / "precommit_check.py").read_text(encoding="utf-8")
    assert "四份文档" not in ci_src and "四份文档" not in pc_src
    assert "两份交付文档" in ci_src and "两份交付文档" in pc_src


def test_v395_utf8_env_propagation_and_product_entries(monkeypatch):
    """M-17/M-20：测试环境向子进程传播 UTF-8；产品入口自己切 UTF-8。"""
    assert os.environ.get("PYTHONUTF8") == "1"
    assert os.environ.get("PYTHONIOENCODING", "").lower() == "utf-8"
    import config
    import sync
    called: list[str] = []
    monkeypatch.setattr(config, "ensure_utf8_stdio", lambda: called.append("utf8"))
    monkeypatch.setattr(sys, "argv", ["sync.py", "--check"])

    class _FakeChecker:
        def run(self):
            return [], []

    monkeypatch.setattr(sync, "Checker", _FakeChecker)
    assert sync.main() == 0
    assert called, "sync.main() 入口没有调用 config.ensure_utf8_stdio()"

    # verify_remote 真实子进程：强制 GBK 管道 + 去掉 PYTHONUTF8，仍须输出 ✗ 并返回 4。
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUTF8"}
    env["PYTHONIOENCODING"] = "gbk"
    r = subprocess.run([sys.executable, str(BASE / "verify_remote.py")],
                       cwd=str(BASE), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode == 4, (r.returncode, r.stdout, r.stderr)
    assert "无法核对" in (r.stdout + r.stderr)
    vr_src = (BASE / "verify_remote.py").read_text(encoding="utf-8")
    assert "ensure_utf8_stdio" in vr_src


def _gbk_env(extra=None):
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUTF8"}
    env.update({"PYTHONIOENCODING": "gbk", "PYTHONDONTWRITEBYTECODE": "1",
                "IIA_NO_AUTO_CLEANUP": "1"})
    if extra:
        env.update(extra)
    return env


def test_v395_all_root_cli_entrypoints_enable_utf8_stdio():
    """M-17 扫尾：所有根 CLI 入口都在 __main__/main 路径调用 ensure_utf8_stdio。"""
    missing = []
    for p in sorted(BASE.glob("*.py")):
        src = p.read_text(encoding="utf-8")
        if ('if __name__ == "__main__":' not in src
                and "if __name__ == '__main__':" not in src):
            continue
        if "ensure_utf8_stdio" not in src:
            missing.append(p.name)
    assert not missing, f"根 CLI 入口未启用 UTF-8 stdio：{missing}"
    assert "ensure_utf8_stdio" in (BASE / "iia" / "__main__.py").read_text(encoding="utf-8")
    # build_html.py 是脚本式顶层执行（无 __main__ 守卫），sync.py 以子进程调用它
    assert "ensure_utf8_stdio" in (BASE / "build_html.py").read_text(encoding="utf-8")


def test_v395_direct_cli_commands_survive_gbk_pipe(tmp):
    """M-17：强制 GBK 管道 + 去掉 PYTHONUTF8，关键直接命令输出预期结果不崩。"""
    import shutil

    # 低08：所有依赖版本锁/文档指纹的命令都在自洽的隔离副本里跑，不依赖真实树干净。
    copy_dir = _refresh_copy_state(_copy_for_gate(tmp))
    env = _gbk_env({"GIT_CEILING_DIRECTORIES": str(tmp)})

    def run(args, *, cwd=copy_dir, timeout=120):
        r = subprocess.run([sys.executable, *args], cwd=str(cwd), env=env,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        out = (r.stdout or "") + (r.stderr or "")
        assert "UnicodeEncodeError" not in out, out[-1200:]
        assert "Traceback (most recent call last)" not in out, out[-1200:]
        return r, out

    r, out = run(["docs_current.py", "--check"])
    assert r.returncode == 0 and "文档一致" in out and "✓" in out, out[-800:]
    r, out = run(["version_consistency.py", "--check"])
    assert r.returncode == 0 and "版本/文档/代码锁一致" in out and "✓" in out, out[-800:]
    r, out = run(["release.py", "--listing"])
    assert r.returncode == 1 and "✗" in out and "无法核对" in out, out[-800:]
    # 各入口 --help 的 argparse 中文/符号输出在 GBK 管道下不得崩溃
    for script in ("docs_current.py", "version_consistency.py", "release.py",
                   "distribution.py", "atlas.py", "precompute.py", "publish.py",
                   "token_pool_cli.py", "token_restore.py", "keystore.py",
                   "onboarding_check.py", "cache_gc.py", "token_probe.py",
                   "git_credential.py", "hygiene.py", "holdings.py", "gsync.py",
                   "docs_sync.py"):
        r, out = run([script, "--help"], timeout=60)
        assert r.returncode == 0 and out.strip(), (script, r.returncode, out[-500:])
    r, out = run(["-m", "iia", "help"], timeout=60)
    assert r.returncode == 0 and "统一入口" in out, out[-500:]

    # precommit_check 在没有 git 的隔离目录走 ✗ 分支：仍需输出并返回 2
    nogit = tmp / "nogit"
    nogit.mkdir()
    for name in ("precommit_check.py", "config.py"):
        shutil.copy2(BASE / name, nogit / name)
    r, out = run([str(nogit / "precommit_check.py")], cwd=nogit, timeout=60)
    assert r.returncode == 2 and "✗" in out and "无法运行提交前校验" in out, out[-800:]


def test_v395_production_subprocess_text_calls_declare_utf8():
    """M-17 父进程扫尾：生产模块文本模式 subprocess 调用必须显式 UTF-8 解码。"""
    import ast

    targets = sorted(BASE.glob("*.py"))
    targets += sorted((BASE / "iia").glob("*.py"))
    targets += [p for p in sorted((BASE / "stats").glob("*.py"))
                if not (p.name.startswith("test_") or p.name.endswith("_test.py"))]
    bad: list[str] = []
    for p in targets:
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else None)
            if name not in ("run", "call", "check_output", "Popen", "check_call"):
                continue
            kws = {k.arg: k.value for k in node.keywords if k.arg}
            textish = any(isinstance(kws.get(key), ast.Constant) and kws[key].value is True
                          for key in ("text", "universal_newlines"))
            if not textish:
                continue
            enc = kws.get("encoding")
            err = kws.get("errors")
            if not (isinstance(enc, ast.Constant) and str(enc.value).lower() == "utf-8"):
                bad.append(f"{p.name}:{node.lineno} 缺少 encoding='utf-8'")
            if not (isinstance(err, ast.Constant) and err.value in ("replace", "surrogateescape")):
                bad.append(f"{p.name}:{node.lineno} 缺少 errors='replace'")
    assert not bad, "\n".join(bad)


def test_v395_release_gate_parent_decodes_utf8_capture_under_gbk(tmp):
    """父进程用默认 GBK locale 解码时，release 捕获 UTF-8 子进程输出也不得报 reader thread 异常。"""
    fake = tmp / "fake_release_base"
    fake.mkdir()
    (fake / "selfcheck.py").write_text(
        "import sys\n"
        "sys.stdout.reconfigure(encoding='utf-8', errors='replace')\n"
        "print('通过 5 / 失败 0')\n"
        "print('✓ 假自检通过（中文 ✓）')\n"
        "raise SystemExit(0)\n", encoding="utf-8")
    (fake / "sync.py").write_text(
        "import sys\n"
        "sys.stdout.reconfigure(encoding='utf-8', errors='replace')\n"
        "print('假文档闸门预检通过 ✓ 中文')\n"
        "raise SystemExit(0)\n", encoding="utf-8")
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import config; "
        "config.ensure_utf8_stdio(); import release, pathlib; "
        "release.BASE = pathlib.Path(sys.argv[2]); "
        "print('RESULT', release.gate_selfcheck(allow_version_drift=False), "
        "release.gate_selfcheck(allow_version_drift=True), "
        "release.gate_docs(publish=False, dry_run=True))"
    )
    r = subprocess.run([sys.executable, "-c", code, str(BASE), str(fake)],
                       cwd=str(BASE), env=_gbk_env(), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    out = (r.stdout or "") + (r.stderr or "")
    assert r.returncode == 0, out
    assert "RESULT True True True" in out, out
    assert "UnicodeDecodeError" not in out and "Exception in thread" not in out, out
    assert "假自检通过" in out and "假文档闸门预检通过" in out, out


def test_v395_parent_run_helpers_decode_utf8_under_gbk():
    """gsync/install_probe/preflight/install/bootstrap 的 run 捕获在 GBK locale 父进程里也能解码 UTF-8。"""
    code = (
        "import sys, os; sys.path.insert(0, os.getcwd()); import config; "
        "config.ensure_utf8_stdio(); "
        "import gsync, install_probe, preflight, install, bootstrap; "
        "cmd = [sys.executable, '-c', "
        "\"import sys; sys.stdout.reconfigure(encoding='utf-8', errors='replace'); "
        "print('✓ 父解码 ✓ 中文')\"]; "
        "r = gsync.run(cmd, check=False); "
        "assert '✓ 父解码 ✓ 中文' in r.stdout, r.stdout; "
        "rc, out = install_probe._run(cmd); assert rc == 0 and '✓ 父解码' in out, (rc, out); "
        "rc, out = preflight.run(cmd); assert rc == 0 and '✓ 父解码' in out, (rc, out); "
        "rc, out = install.run(cmd); assert rc == 0 and '✓ 父解码' in out, (rc, out); "
        "rc, out = bootstrap.run(cmd); assert rc == 0 and '✓ 父解码' in out, (rc, out); "
        "print('HELPERS_OK')"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=str(BASE), env=_gbk_env(),
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=90)
    out = (r.stdout or "") + (r.stderr or "")
    assert r.returncode == 0 and "HELPERS_OK" in out, out[-1500:]
    assert "UnicodeDecodeError" not in out and "Exception in thread" not in out, out


# ================================================================ v396 集成门禁回归
def _git_run(root, *args, timeout=60):
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    return r


def _git_ok(root, *args):
    r = _git_run(root, *args)
    assert r.returncode == 0, (args, r.stdout, r.stderr)
    return r


def _git_init_commit(root):
    _git_ok(root, "init", "-q")
    _git_ok(root, "config", "user.name", "gate-test")
    _git_ok(root, "config", "user.email", "gate-test@example.invalid")
    _git_ok(root, "config", "core.autocrlf", "false")


def _mini_gate_repo(tmp, *, stub_selfcheck=True):
    """最小 git 仓库：含 precommit/版本锁/凭据扫描所需文件，避免真实树与长 selfcheck。"""
    import shutil as _shutil

    root = tmp / "mini_repo"
    root.mkdir()
    for rel in ("precommit_check.py", "version_consistency.py", "check_no_secret.py",
                "config.py", "VERSION", "manifest.json", "SKILL.md",
                "指数投资分析Skill方案.md", "论证过程记录.md",
                "githooks/pre-push", "githooks/pre-commit"):
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        _shutil.copy2(BASE / rel, dst)
    if stub_selfcheck:
        (root / "selfcheck.py").write_text(
            "import os, pathlib\n"
            "m = os.environ.get('IIA_SELFCHECK_MARKER')\n"
            "if m:\n"
            "    pathlib.Path(m).write_text('ran', encoding='utf-8')\n"
            "print('✓ stub selfcheck: fast gate')\n"
            "raise SystemExit(0)\n", encoding="utf-8")
    _git_init_commit(root)
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp),
           "PYTHONDONTWRITEBYTECODE": "1"}
    r = subprocess.run(
        [sys.executable, "-c",
         "import json, pathlib, sys; sys.path.insert(0, '.'); "
         "import precommit_check as pcc, version_consistency as vc; "
         "root=pathlib.Path('.'); live=pcc.docs_fingerprint(list(pcc.DOC_FILES)); "
         "mp=root/'manifest.json'; mf=json.loads(mp.read_text(encoding='utf-8')); "
         "mf['docs_sha256']=live; mp.write_text(json.dumps(mf, ensure_ascii=False, indent=2)+'\\n', "
         "encoding='utf-8', newline=''); vc.write_lock()"],
        cwd=str(root), env=env, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=60)
    assert r.returncode == 0, (r.stdout + r.stderr)[-1200:]
    _git_ok(root, "add", "-A")
    _git_ok(root, "commit", "-q", "-m", "baseline")
    return root


def _sh_python3_wrapper(tmp):
    """给 native git hook 准备 `python3`：临时 bin 里的 sh 包装脚本指向 sys.executable。"""
    import shutil as _shutil
    if os.name == "nt":
        candidates = [r"C:\Program Files\Git\bin\bash.exe",
                      r"C:\Program Files\Git\bin\sh.exe",
                      _shutil.which("bash"), _shutil.which("sh")]
    else:
        candidates = [_shutil.which("sh"), _shutil.which("bash")]
    shell = next((c for c in candidates if c and os.path.isfile(c)), None)
    if shell is None:
        return None, None
    wd = tmp / "shbin"
    wd.mkdir()
    exe = sys.executable.replace("\\", "/")
    (wd / "python3").write_bytes(
        ("#!/bin/sh\nexec \"%s\" \"$@\"\n" % exe).encode("utf-8"))
    try:
        os.chmod(wd / "python3", 0o755)
    except OSError:
        pass
    return shell, wd


def test_h08_workflow_install_includes_tzdata_and_zoneinfo_control(tmp):
    """H-08/低07：解析 workflow 实际安装命令；Windows 上真实做无 tzdata 失败对照。"""
    import re
    import shlex

    wf = (BASE / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    lines = wf.splitlines()
    install_run = None
    for i, ln in enumerate(lines):
        if re.match(r"^\s*-\s+name:\s*install dev deps\s*$", ln):
            for nxt in lines[i + 1:]:
                if re.match(r"^\s*-\s+name:", nxt):
                    break
                m = re.match(r"^\s*run:\s*(.+?)\s*$", nxt)
                if m:
                    install_run = m.group(1)
            break
    assert install_run, "workflow 没有 install dev deps 的 run 步骤"
    tokens = shlex.split(install_run)
    assert tokens[:3] == ["python", "-m", "pip"] and tokens[3] == "install", tokens
    pkgs = {}
    for tok in tokens[4:]:
        name = re.split(r"[<>=!~\[; ]", tok, 1)[0].lower()
        pkgs[name] = tok
    for need in ("pytest", "ruff", "markdown", "tzdata"):
        assert need in pkgs, f"CI 实际安装命令缺少依赖 {need}: {tokens}"
    assert "2024.1" in pkgs["tzdata"], pkgs
    req = (BASE / "requirements.txt").read_text(encoding="utf-8")
    assert "tzdata>=2024.1" in req

    if sys.platform == "win32":
        # Windows 无系统 IANA tzdb：阻断 tzdata import 后，ZoneInfo 必须真失败。
        blocker = tmp / "block_tzdata"
        blocker.mkdir()
        (blocker / "sitecustomize.py").write_text(
            "import sys\n"
            "class _BlockTzdata:\n"
            "    def find_spec(self, fullname, path=None, target=None):\n"
            "        if fullname == 'tzdata' or fullname.startswith('tzdata.'):\n"
            "            raise ModuleNotFoundError('No module named tzdata (test blocker)')\n"
            "        return None\n"
            "sys.meta_path.insert(0, _BlockTzdata())\n", encoding="utf-8")
        base_env = dict(os.environ)
        old_pp = base_env.get("PYTHONPATH", "")
        shadow_env = dict(base_env, PYTHONPATH=(
            str(blocker) + (os.pathsep + old_pp if old_pp else "")))
        target = "stats/test_review_screen.py::test_m02_direct_main_uses_per_market_targets"
        r = subprocess.run(
            [sys.executable, "-m", "pytest", target, "-q",
             "-p", "no:cacheprovider", "-p", "no:tmpdir"],
            cwd=str(BASE), env=shadow_env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120)
        out = (r.stdout or "") + (r.stderr or "")
        assert r.returncode != 0 and "ZoneInfoNotFoundError" in out, out[-1500:]
        # 对照：tzdata 可用（workflow 已安装）时同一节点必须通过。
        r2 = subprocess.run(
            [sys.executable, "-m", "pytest", target, "-q",
             "-p", "no:cacheprovider", "-p", "no:tmpdir"],
            cwd=str(BASE), env=base_env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120)
        assert r2.returncode == 0, ((r2.stdout or "") + (r2.stderr or ""))[-1500:]


def test_v396_docs_fingerprint_normalizes_crlf_and_quick_gate(tmp):
    """低11：CRLF-only 文档指纹与 LF 同口径，--check/quick 通过；内容改变仍失败。"""
    copy_dir = _refresh_copy_state(_copy_for_gate(tmp))
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp),
           "PYTHONDONTWRITEBYTECODE": "1"}
    docs = ("指数投资分析Skill方案.md", "论证过程记录.md")
    for name in docs:
        p = copy_dir / name
        p.write_bytes(p.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    r = subprocess.run([sys.executable, str(copy_dir / "docs_current.py"), "--check"],
                       cwd=str(copy_dir), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, (r.stdout + r.stderr)[-1200:]
    q = subprocess.run([sys.executable, str(copy_dir / "ci_check.py"), "--quick"],
                       cwd=str(copy_dir), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=900)
    qout = (q.stdout or "") + (q.stderr or "")
    assert q.returncode == 0, qout[-1500:]
    assert "版本一致性 v" in qout and "版本/文档/代码锁" in qout
    # 改文档内容但不更新 manifest 指纹/锁 → quick 必须非零（含 --check 的版本/文档指纹）
    plan = copy_dir / "指数投资分析Skill方案.md"
    plan.write_bytes(plan.read_bytes() + " ".encode("utf-8"))
    q2 = subprocess.run([sys.executable, str(copy_dir / "ci_check.py"), "--quick"],
                        cwd=str(copy_dir), env=env, capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=900)
    q2out = (q2.stdout or "") + (q2.stderr or "")
    assert q2.returncode != 0, q2out[-1500:]
    assert "文档指纹不一致" in q2out or "文档/代码锁" in q2out, q2out[-1500:]


def test_m17_precommit_clean_tree_checks_lock_and_native_prepush(tmp):
    """M-17：干净工作树不再提前 return；坏锁提交被 precommit 与 native pre-push 拦下。"""
    root = _mini_gate_repo(tmp)
    marker = tmp / "selfcheck_ran.marker"
    env = {**os.environ, "IIA_SELFCHECK_MARKER": str(marker),
           "GIT_CEILING_DIRECTORIES": str(tmp), "PYTHONDONTWRITEBYTECODE": "1"}
    r = subprocess.run([sys.executable, str(root / "precommit_check.py")],
                       cwd=str(root), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    out = (r.stdout or "") + (r.stderr or "")
    assert r.returncode == 0, out[-1500:]
    assert marker.is_file(), "干净工作树没有继续执行 selfcheck（提前 return 了）"
    assert "工作区没有改动" in out and "version_lock" in out, out
    assert "闸门通过" in out, out

    # 在干净提交里把锁改坏（模拟绕过 pre-commit 的提交），pre-push 必须兜底拒绝。
    lock = root / "version_lock.json"
    obj = json.loads(lock.read_text(encoding="utf-8"))
    obj["code_sha256"] = "0" * 64
    lock.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    _git_ok(root, "add", "version_lock.json")
    _git_ok(root, "commit", "-q", "-m", "bad lock")
    assert _git_run(root, "status", "--porcelain").stdout.strip() == ""
    marker.unlink(missing_ok=True)
    r2 = subprocess.run([sys.executable, str(root / "precommit_check.py")],
                        cwd=str(root), env=env, capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=60)
    out2 = (r2.stdout or "") + (r2.stderr or "")
    assert r2.returncode != 0, out2[-1500:]
    assert "version_lock" in out2 and "闸门通过" not in out2, out2
    assert not marker.exists(), "锁检查失败前不应依赖 selfcheck"

    shell, wd = _sh_python3_wrapper(tmp)
    if shell is not None:
        hook_env = {**env, "PATH": str(wd) + os.pathsep + env.get("PATH", "")}
        r3 = subprocess.run([shell, "githooks/pre-push"], cwd=str(root), env=hook_env,
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=60)
        out3 = (r3.stdout or "") + (r3.stderr or "")
        assert r3.returncode != 0, out3[-1500:]
        assert "version_lock" in out3, out3[-1500:]


def test_m16_selfcheck_and_precommit_fail_closed_without_pytest(tmp):
    """M-16：隔离无 pytest 环境 selfcheck 非零；precommit 随 selfcheck 失败而拒绝。"""
    if os.environ.get("IIA_IN_SELFCHECK"):
        pytest.skip("内层 selfcheck 已带 pytest；无 pytest 对照用独立环境")
    copy_dir = _copy_for_gate(tmp)
    # 无 pytest：-S 不加载 site-packages，且清掉可能带 pytest 的 PYTHONPATH。
    env_nopytest = {k: v for k, v in os.environ.items()
                    if k not in ("PYTHONPATH", "PYTHONSTARTUP")}
    env_nopytest.update({"PYTHONDONTWRITEBYTECODE": "1",
                         "IIA_NO_AUTO_CLEANUP": "1",
                         "GIT_CEILING_DIRECTORIES": str(tmp)})
    r = subprocess.run([sys.executable, "-S", "-X", "utf8", str(copy_dir / "selfcheck.py")],
                       cwd=str(copy_dir), env=env_nopytest, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120)
    out = (r.stdout or "") + (r.stderr or "")
    assert r.returncode != 0, out[-1500:]
    assert "pytest" in out and "fail-closed" in out, out[-1500:]
    assert "自检通过" not in out, out[-1500:]

    # precommit：真实 selfcheck 在无 pytest 的隔离 git 副本中必须拒绝。
    root = copy_dir
    _git_init_commit(root)
    _refresh_copy_state(root)
    _git_ok(root, "add", "-A")
    _git_ok(root, "commit", "-q", "-m", "baseline")
    fake = tmp / "fake_no_pytest"
    fake.mkdir()
    (fake / "pytest.py").write_text(
        "raise ImportError('simulated missing pytest (M-16 test)')\n", encoding="utf-8")
    old_pp = os.environ.get("PYTHONPATH", "")
    env = {**os.environ, "PYTHONPATH": str(fake) + (os.pathsep + old_pp if old_pp else ""),
           "PYTHONDONTWRITEBYTECODE": "1", "GIT_CEILING_DIRECTORIES": str(root.parent)}
    r2 = subprocess.run([sys.executable, str(root / "precommit_check.py")],
                        cwd=str(root), env=env, capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=120)
    out2 = (r2.stdout or "") + (r2.stderr or "")
    assert r2.returncode != 0, out2[-1500:]
    assert "selfcheck 未通过" in out2 and "pytest" in out2, out2[-1500:]
    assert "闸门通过" not in out2, out2[-1500:]
