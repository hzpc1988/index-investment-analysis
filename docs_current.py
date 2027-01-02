# -*- coding: utf-8 -*-
"""生成并校验非历史类 Markdown，避免 README/AGENTS/AUTO/TOKEN 再次漂移。

历史文档 CHANGELOG.md、论证过程记录.md 不在这里生成，保留版本演进原貌。
"""
from __future__ import annotations

import argparse
import inspect
import json
import pathlib
import re
import sys

BASE = pathlib.Path(__file__).resolve().parent
STAMP = "<!-- 本文件由 docs_current.py 生成；版本：{version} -->"

TEMPLATES: dict[str, str] = {
    "README.md": """{stamp}
# 指数投资分析

当前版本：**v{version}**

唯一入口：

```text
python atlas.py 选指
```

## 产物

```text
{atlas_dir}/<日期>/估值分布与选指报告_<日期>.html
```

## 换机 / 新终端安装（v390）

Windows DSH：`setup.ps1` 是零 Python 引导器。先自动发现可用的 Python >=3.9（不改已有环境）；找不到才把官方 python.org 的 3.13.1 embeddable 包按固定 SHA-256 校验后解压到 DSH 可读的私有 `.iia_runtime\\python313`（不改 PATH/注册表），随后把 `install.py` 与 `remote_sync.py` 下载到临时目录并执行 `install.py --dest $Dest`（无 git 时由 `remote_sync.py` 从 Gitee 逐文件校验安装）。可选 `-LixingerTokenFile` 只从本机私有文件导入理杏仁 token，不接受命令行明文、绝不进仓库。Linux/macOS 用 `setup.sh`，同样准备 `install.py` 与 `remote_sync.py` 并调用 `install.py --dest`，支持发现 `python3/python3.13/3.12/3.11/3.10/3.9/python`，仍要求系统已有 Python（不擅自改系统）。Gitee 写令牌只在需要发布代码的机器配置；只读使用终端不需要。安装或手动更新统一执行 `python install.py`；分析入口不自动拉取、不自动更新。

合并报告默认是**单文件**，不依赖旁边的子报告。

正式运行的封存与回执：atlas 默认自动创建 P1a trace 并签发封存报告；单指数正式运行默认写入 `reports_single/<area>/<code>/<day>/` 并封存。自定义 `--out` 的单指数报告需显式设置 `IIA_SINGLE_SEALED=1` 才进入受管单指数封存；`IIA_P1A_TRACE_DIR` 可指定或复用 trace 目录（atlas 默认自动创建）。日期口径：**最新交易日**按各市场官方/权威交易日历取不晚于当前当地日期的最近一个交易日（盘中可为当天，不要求已收盘，周末节假日取此前交易日），它是日历事实，不代表T日数据齐全；具体指数/指标/字段实际采用值所属日为**最新数据日期**（不晚于该市场最新交易日，可为T/T-1/T-2，只在明细标），不得把旧值冒充T日，不得把盘中未完成/实时估值当日终成品；无有效日终成品按缺失/资料不全。个别指数资料不全，照实单列并照常出报告，不再按未判定比例拒发；只有运行中止才按交易日历回退重算，旧有效报告在回退期间保持。显式 `--data-end` 对外称**指定历史交易日**。

## 当前口径

```text
{states}
{order_name}：非负值在前，负值在后，同号内升序；
负值按更高估值处理。
最新交易日：三市场各自按官方/权威交易日历取不晚于当前当地日期的最近交易日；盘中可为当天，不要求已收盘；它是日历事实，不代表T日数据齐全。
最新数据日期：具体指数/指标/字段实际采用值所属日，不晚于该市场最新交易日，可为T/T-1/T-2；只在明细标。
全市场估值分布最新统计日：A股和港股在当日均真实开市，且对PE/PB/PS都有至少一个有效计入样本的最近共同交易日；美股仅1只，不作为决定门槛，无真实样本标未参与；三指标无同一可用日时按指标列示各自最新可用日，不能硬凑。
后台完整日期轴：取实际有效计票（有效分位且已进入估值分区，分母>0）的交易日并集，各指标分母>0才出行；不补自然日、不前填、不跨市场补票；不按95%分位裁剪。统计日之后及未满足默认图门槛的日期保留在原始全量CSV/history，不进入默认图，不暗删。
```

## 文档分工

```text
SKILL.md                 技能触发与输出约束
指数投资分析Skill方案.md 技能使用、系统实现与运行方案
AGENTS.md                AI 开工须知
AUTO.md                  自动化/发布/回归
CHANGELOG.md             历史版本记录
论证过程记录.md          历史论证与旧文档原文档案
```

README、AGENTS、AUTO、TOKEN 由 `docs_current.py` 自动生成；  
不要在生成文件里手写版本号或报告路径。
""",
    "AGENTS.md": """{stamp}
# AGENTS.md：开工须知

当前版本：**v{version}**

## 用户说“选指”

```text
python atlas.py 选指
```

一次生成：

```text
{atlas_dir}/<日期>/估值分布与选指报告_<日期>.html
```

## 报告口径

```text
可投候选：全部硬条件通过
否决：有明确失败原因
资料不全（未判定）：资料没取全，不构成否决
```

不对外输出 L0-L4。

## 硬约束

```text
不把 token 写进仓库
不伪造未核实数据
不把资料不全塞进否决
不因缺数据降门槛
```

## 日期口径

```text
最新交易日：各市场按官方/权威交易日历取不晚于当前当地日期的最近交易日（盘中可为当天，不要求已收盘）；是日历事实，不代表T日数据齐全。
最新数据日期：具体指数/指标/字段实际采用值所属日（不晚于该市场最新交易日，可为T/T-1/T-2），只在明细标。
全市场估值分布最新统计日：A股和港股在当日均真实开市，且对PE/PB/PS都有至少一个有效计入样本的最近共同交易日；美股仅1只，不作为决定门槛，无真实样本标未参与；三指标无同一可用日时按指标列示各指标最新可用日。
后台完整日期轴：取实际有效计票交易日并集；各指标分母>0才出行，不补自然日、不前填、不跨市场补票；保留真实低分母日，不按95%分位裁剪，保留各指标独立末端。
报告展示：页头只显示各市场最新交易日与全市场估值分布最新统计日；顶部汇总只取最新统计日；默认图每天要求该指标A股与港股当日均真实开市（官方日历优先；港股1990–2027以官方历史开市主日历为唯一生产依据，1990–2011、2014有官方日度实际记录但正式年历原件记 evidence_partial，2012–2013、2015–2027为 official_verified，2028年起未覆盖则停止判断且不回退；A股2026–2027使用官方年度日历；A股2020–2027、美股沿用仓内 exchange_calendars 4.13.4 快照，A股/美股未覆盖时沿用既有基准观测回退；港股不使用 exchange_calendars 或 HSI 作为开市依据；来源均在 manifest 明确）且各有有效计入样本（美股不门槛，有真实样本才计入）。最新统计日后或未满足开市/双市场有效计入的日期只保留在后台完整日期轴/原始全量CSV/history，不进页面、KPI或默认图；报告不设统计日之后/未纳入默认图区块，不写方法说明或旁注；某指标无默认图有效日则整块不显示。默认图CSV（distribution_*_main.csv）/manifest与完整CSV分工。图下方保留分母只数联动柱图（canvas+live标签，与上方面积图共用hover/tooltip）。中位历史分位只在默认图有效日期序列上做扩张分位。
```

## 本地残留清理（仅显式维护命令）

不装定时器、不用固定分钟数轮询，也不在 `atlas.py`、`analyze.py`、`run.py`、`screen.py`、`distribution.py` 中默认执行任何清理。分析/查询命令只做业务或只读检查，绝不删除测试临时目录、旧报告或全仓缓存。

清理只有显式维护入口：

```text
只读预览：python iia_cleanup.py
显式执行：python iia_cleanup.py --apply
```

`hygiene.py` 对已封存旧报告只做轻量验封：seal、报告/附件/清单/审计报告哈希绑定、签名回执与签名账本（离线可验，在线 GitHub 复核不是日常清理前置）；不重放 73 项业务审计、不重算历史分位/五条件/oracle。完整业务审计只在新报告签发/封签时与显式法证复核命令执行。旧封签报告被封签有效的更新组取代后成为清理候选；封签哈希/签名/锚账本硬错误、链接/越界、`.building` 构建中仍 fail-closed 阻止清理；最新完整组受保护；legacy 未封存三 HTML 只读保留。

只清理 Gitee 不跟踪、可确认过期或无效的本地残留：官方 `cache_gc.py --apply` 缓存回收（主缓存永不自动删）、被新完整组取代的旧报告组（删前轻量复验）、根目录 `*.log`、`__pycache__`/`*.pyc`、仓库外 pytest 会话临时目录、以及未被仍保留封存报告引用的 `.iia_traces` 历史目录。`.iia_sync.json`、`holdings.json`、凭据、当前最新完整报告组、主缓存永不自动删；`_sync_conflicts/` 默认保留，只有用户明确同意才可 `--purge-conflicts`。未识别的额外文件只报告、不自动删。测试使用仓库外每次会话独立的临时目录，正常/失败结束强制删除；下次启动兜底回收旧目录，仓库内不留 `.pytest_tmp`/`.test_tmp`/`.pytest_cache`；分析入口不承担测试垃圾清理。

## 文档

```text
技能使用、系统实现与运行：看 指数投资分析Skill方案.md
实际执行与验收：以代码、全量测试、独立审计和报告回执为准
技能看 SKILL.md
版本演进看 CHANGELOG.md / 论证过程记录.md
```

本文件由 `docs_current.py` 自动生成。
""",
    "AUTO.md": """{stamp}
# 自动化与发布

当前版本：**v{version}**

## 常跑

```text
python analyze.py 沪深300
python atlas.py 选指
python install.py            # 首次安装 / 手动更新（唯一安装更新实现）
python ci_check.py --quick   # 静态门禁：语法/版本/文档/版本锁/凭据
python selfcheck.py          # 显式整套自动测试
python iia_cleanup.py [--apply]   # 显式维护清理
```

## 安装与更新

首次安装：Windows 用 `setup.ps1`，Linux/macOS 用 `setup.sh`；两者只负责引导并准备 `install.py` 与 `remote_sync.py`，统一调用 `install.py --dest`。已有环境手动更新统一执行 `python install.py`。
分析入口不自动拉取、不自动更新；不存在 Git 钩子、会话启动自检或 shell 自动拉取。

## 本地卫生维护

分析入口不清理；清理只由 `python iia_cleanup.py --apply` 执行。清理范围包括缓存、被取代的旧报告、日志、字节码、仓库外 pytest 会话临时目录，以及未被保留中封存报告引用的 `.iia_traces` 目录。测试临时目录不属于证据；`.iia_traces` 中被当前封存报告引用的原始证据不删。`_sync_conflicts/` 默认保留。

## 发布闸门

```text
ci_check.py --quick  静态门禁：语法/版本/文档指纹/版本锁/凭据扫描
selfcheck.py --static  版本/manifest/文档/架构/凭据（不跑测试）
selfcheck.py         整套自动测试 + 静态检查
release.py           发布：修改版本前完整自检一次；同步后只做静态校验
docs_current.py      生成文档版本戳与路径校验
```

CI 只做一次静态门禁；完整测试只在 Linux+Python3.11、Windows+Python3.13、macOS+Python3.13 三套代表环境运行。

## 平台限制

```text
公开仓库不保存 token；IIA_TOKEN_URL / IIA_TOKEN_FILE 只能由本机私有渠道提供。
分析入口发现缺少 token 时最多自动尝试一次恢复；无私有来源时直接报错。
```

## 关键文档的自动同步与漂移闸门

```text
SKILL.md 触发词块 ← triggers.py 的唯一清单，docs_current.py --write 自动重写
指数投资分析Skill方案.md 运行事实块 ← stats/criteria.py、stats/percentile.py、screen.py、atlas.py、run.py
docs_current.py --check → 生成文档、自动块、版本日期、旧口径/旧文件名残留一并校验
release.sync_version() → 真实升版时同步刷新方案首尾注与记录版本行的日期；同版本重复同步保持字节幂等
```

行为或报告协议变更时，维护者须同步代码、测试与独立审计的预期；CI 会拦截已登记的漂移事实，不允许带着旧数值、旧路径或旧日期发布。

## 文档

```text
README.md / AGENTS.md / AUTO.md / TOKEN-恢复指引.md
由 docs_current.py 在版本升级时自动重写。
```

历史文档不自动改写：

```text
CHANGELOG.md
论证过程记录.md
```

## 红线

```text
不提交 token
不跳过 CI
不改历史记录冒充当前口径
```
""",
    "TOKEN-恢复指引.md": """{stamp}
# Token 恢复指引

当前版本：**v{version}**

## 原则

```text
token 只放本机私有文件
绝不写入仓库
绝不提交到公开仓库
```

## 本机已有 token

```text
python analyze.py 沪深300
```

## 新终端 / 缺 token

```text
1. 从私有渠道取得 token，写入本机 ~/.lixinger_tokens（一行一个）
2. 或将 token 放在本机私有文件并设置 IIA_TOKEN_FILE；也可用 IIA_TOKEN_URL（可选 IIA_TOKEN_HEADER）
3. 分析入口发现缺少 token 时会自动尝试恢复一次；成功继续，失败直接报错
```

不再提供单独的 token 恢复、导入或探活命令；恢复与探活逻辑只在分析/安装内部使用。

## 仓库不保存

```text
不保存 token 密文
不保存可派生密钥
不保存恢复用公开常量
```

本文件由 `docs_current.py` 自动生成。
""",

}

TRIGGER_BLOCK_START = "<!-- docs_current:triggers:start -->"
TRIGGER_BLOCK_END = "<!-- docs_current:triggers:end -->"
RUNTIME_BLOCK_START = "<!-- docs_current:runtime-facts:start -->"
RUNTIME_BLOCK_END = "<!-- docs_current:runtime-facts:end -->"


def trigger_block() -> str:
    """由 triggers.py 的唯一来源生成 SKILL.md 的触发词块。"""
    import triggers

    if triggers.FEATURE1 != set(triggers.FEATURE1_ORDER) or triggers.FEATURE2 != set(triggers.FEATURE2_ORDER):
        raise RuntimeError("triggers.py 的 FEATURE*_ORDER 与集合不一致")
    if set(triggers.FEATURE1_ORDER) & set(triggers.FEATURE2_ORDER):
        raise RuntimeError("triggers.py 的功能一/功能二触发词重叠")
    return "\n".join([
        TRIGGER_BLOCK_START,
        "功能一触发词：",
        " / ".join(f"`{word}`" for word in triggers.FEATURE1_ORDER),
        "",
        "功能二触发词：",
        " / ".join(f"`{word}`" for word in triggers.FEATURE2_ORDER),
        TRIGGER_BLOCK_END,
    ])


def runtime_facts_block() -> str:
    """从当前代码读取会随实现变化的运行事实，写入架构方案自动块。"""
    from stats import criteria, percentile

    width = float(criteria.CURRENT_WINDOW)
    buy_width = float(inspect.signature(percentile.buy_window).parameters["width"].default)
    if abs(width - buy_width) > 1e-12:
        raise RuntimeError(f"代码内窄窗不一致：criteria.CURRENT_WINDOW={width}, buy_window.width={buy_width}")
    screen_src = (BASE / "screen.py").read_text(encoding="utf-8")
    threshold_match = re.search(r'"etf_size_min_yi"\s*:\s*([0-9.]+)', screen_src)
    current_match = re.search(r'"current_window"\s*:\s*([0-9.]+)', screen_src)
    if not threshold_match or not current_match:
        raise RuntimeError("screen.py 缺少 ETF 门槛或条件三窗宽锚点")
    if abs(float(current_match.group(1)) - width) > 1e-12:
        raise RuntimeError("screen.py PARAMS.current_window 与 stats.criteria.CURRENT_WINDOW 不一致")
    threshold = float(threshold_match.group(1))
    for name, anchors in {
        "atlas.py": ("估值分布与选指报告", "选指报告", "估值分布"),
        "run.py": ("_分析报告_", "_合成数据"),
    }.items():
        src = (BASE / name).read_text(encoding="utf-8")
        for anchor in anchors:
            if anchor not in src:
                raise RuntimeError(f"{name} 缺少报告命名锚点：{anchor}")
    width_text = f"{width:g}"
    pp_text = f"{width * 100:g}"
    threshold_text = f"{threshold:.1f}"
    return "\n".join([
        RUNTIME_BLOCK_START,
        "> **自动同步的运行事实**（由 `docs_current.py` 从现行代码读取，勿手改）",
        ">",
        f"> - 条件三窄窗：当前分位 `p` 单边半宽 `w={width_text}`，即 {pp_text} 个百分点；样本仍须在低区（上界 20%）。",
        f"> - ETF 规模门槛：严格大于 {threshold_text} 亿元。",
        f"> - 功能三买入区间：最新估值分位上下浮动 {pp_text} 个百分点（分位点差，不是估值数值百分比）。",
        "> - 合并报告：`reports_atlas/<YYYYMMDD>/估值分布与选指报告_<YYYY-MM-DD>.html`（两个页签）。",
        "> - 选指报告：`reports_screen/<YYYYMMDD>/选指报告_<YYYY-MM-DD>.html`。",
        "> - 估值分布报告：`reports_distribution/<YYYYMMDD>/估值分布_<YYYY-MM-DD>.html`。",
        "> - 功能三报告：`reports/<指数简称>_<代码>[_合成数据]_分析报告_<YYYYMMDD>.html`，附汇总与回测明细 CSV。",
        RUNTIME_BLOCK_END,
    ])


def _auto_blocks() -> dict[str, tuple[str, str, str]]:
    return {
        "SKILL.md": (TRIGGER_BLOCK_START, TRIGGER_BLOCK_END, trigger_block()),
    }


def _replace_auto_block(text: str, start: str, end: str, rendered: str, name: str) -> str:
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.S)
    hits = pattern.findall(text)
    if len(hits) != 1:
        raise RuntimeError(f"{name} 应恰好包含一个自动块 {start}…{end}，实际 {len(hits)} 个")
    return pattern.sub(lambda _m: rendered, text, count=1)


def critical_doc_errors() -> list[str]:
    """v489：校验两份主文档的版本锚点、自动生成事实与旧文档退出。"""
    errors: list[str] = []
    skill = (BASE / "SKILL.md").read_text(encoding="utf-8")
    plan = (BASE / "指数投资分析Skill方案.md")
    record = (BASE / "论证过程记录.md")
    manifest = json.loads((BASE / "manifest.json").read_text(encoding="utf-8"))
    version = _version()
    m = re.search(r"(?m)^version:\s*(\d+)\s*$", skill.split("---", 2)[1])
    if not m or int(m.group(1)) != version:
        errors.append("SKILL.md frontmatter version 与 VERSION 不一致")
    anchors = {
        "Skill方案版本行": (plan, r"(?m)^\*\*版本\s*(\d+)\*\*（(\d{4}-\d{2}-\d{2})）\s*$"),
        "论证过程记录版本行": (record, r"(?m)^>\s*\*\*版本\s*(\d+)\*\*（(\d{4}-\d{2}-\d{2})）\s*$"),
    }
    for label, (path, pat) in anchors.items():
        if not path.is_file():
            errors.append(f"{label}缺失：{path.name}")
            continue
        match = re.search(pat, path.read_text(encoding="utf-8"))
        if not match:
            errors.append(f"{label}缺失或格式无法识别")
        elif int(match.group(1)) != version or match.group(2) != str(manifest.get("date", "")):
            errors.append(f"{label}与 VERSION/manifest 日期不一致")
    if (BASE / "docs" / "unified_plan_v3.0.md").exists():
        errors.append("旧 docs/unified_plan_v3.0.md 应已退出独立文件（原文只留历史归档）")
    for retired in ("数字口径与数字审计.md",):
        if (BASE / retired).exists():
            errors.append(f"旧文档 {retired} 应已退出主文档")
    if "source_of_truth" in manifest:
        errors.append("manifest 不应再声明 source_of_truth")
    readme = BASE / "README.md"
    if readme.is_file() and "{states}" in readme.read_text(encoding="utf-8"):
        errors.append("README.md 仍残留未渲染占位符 {states}")
    if readme.is_file():
        readme_text = readme.read_text(encoding="utf-8")
        if "全市场估值分布最新统计日：A股和港股在当日均真实开市，且对PE/PB/PS都有至少一个有效计入样本" not in readme_text:
            errors.append("README.md 最新统计日定义与附录D/E不一致（须含A/H当日均真实开市）")
    plan_text = plan.read_text(encoding="utf-8")
    if "父页头和两份子报告先看" in plan_text:
        errors.append("Skill方案仍写旧报告结构（父页头和两份子报告先看）；v481合并页仅父标题显示日期")
    if "日终成品" in plan_text or "日终数据" in plan_text:
        errors.append("Skill方案仍残留旧称日终成品/日终数据；应统一为收盘数据")
    if "全市场估值分布最新统计日**（A股和港股在当日对PE/PB/PS都有至少一个有效计入样本的最近共同交易日；美股不作为门槛）" in plan_text:
        errors.append("Skill方案§3.1最新统计日定义缺A/H当日均真实开市")
    stale_warmup = ("至少2个有效观测", "至少 2 个有效观测", "满100行后",
                    "满 100 行后", "100 个交易日是自定义暖机",
                    "100个交易日是自定义暖机")
    if any(x in plan_text for x in stale_warmup):
        errors.append("Skill方案仍写旧估值暖机口径（行位置/至少2个有效观测）；应改为累计有效观测≥100")
    if "累计有效观测" not in plan_text:
        errors.append("Skill方案缺少估值暖机新口径（累计有效观测≥100）")
    skill_md = BASE / "SKILL.md"
    if skill_md.is_file():
        skill_text = skill_md.read_text(encoding="utf-8")
        if any(x in skill_text for x in stale_warmup):
            errors.append("SKILL.md 仍写旧估值暖机口径（行位置/至少2个有效观测）；应改为累计有效观测≥100")
        if "累计有效观测" not in skill_text:
            errors.append("SKILL.md 缺少估值暖机新口径（累计有效观测≥100）")
    return errors

def _version() -> int:
    return int((BASE / "VERSION").read_text(encoding="utf-8").strip())


#: 报告状态口径的公开文本（对应 screen.py 的三个状态锚点；README「当前口径」使用）。
STATES_TEXT = "\n".join([
    "可投候选：全部硬条件通过",
    "否决：有明确失败原因",
    "资料不全（未判定）：资料没取全，不构成否决",
])


def facts() -> dict[str, str]:
    """从代码读取公开事实；代码锚点缺失就让发布/CI 失败。"""
    atlas = (BASE / "atlas.py").read_text(encoding="utf-8")
    screen = (BASE / "screen.py").read_text(encoding="utf-8")
    percentile = (BASE / "stats" / "percentile.py").read_text(encoding="utf-8")
    for token in ("reports_screen", "reports_distribution", "reports_atlas"):
        if token not in atlas:
            raise SystemExit(f"atlas.py 缺少报告目录锚点：{token}")
    for status in ('"selected"', '"rejected"', '"unjudged"'):
        if status not in screen:
            raise SystemExit(f"screen.py 缺少状态锚点：{status}")
    if "PC估值排序" not in percentile:
        raise SystemExit("stats/percentile.py 缺少 PC估值排序 锚点")
    return {
        "screen_dir": "reports_screen",
        "dist_dir": "reports_distribution",
        "atlas_dir": "reports_atlas",
        "order_name": "PC估值排序",
        "states": STATES_TEXT,
        "trigger_block": trigger_block(),
    }


def render(name: str, version: int) -> str:
    body = TEMPLATES[name].format(
        version=version, stamp=STAMP.format(version=version), **facts())
    return body.rstrip() + "\n"


def write_all() -> None:
    v = _version()
    for name in TEMPLATES:
        (BASE / name).write_text(render(name, v), encoding="utf-8", newline="\n")
    for name, (start, end, rendered) in _auto_blocks().items():
        p = BASE / name
        old = p.read_text(encoding="utf-8")
        new = _replace_auto_block(old, start, end, rendered, name)
        if new != old:
            p.write_text(new, encoding="utf-8", newline="\n")


def check() -> list[str]:
    v = _version()
    errors: list[str] = []
    for name in TEMPLATES:
        p = BASE / name
        if not p.is_file():
            errors.append(f"{name} 缺失")
            continue
        want = render(name, v)
        got = p.read_text(encoding="utf-8")
        if got != want:
            errors.append(f"{name} 与 v{v} 生成内容不一致")
    for name, (start, end, rendered) in _auto_blocks().items():
        p = BASE / name
        if not p.is_file():
            errors.append(f"{name} 缺失")
            continue
        got = p.read_text(encoding="utf-8")
        pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.S)
        hits = pattern.findall(got)
        if len(hits) != 1:
            errors.append(f"{name} 自动生成块数量异常：{len(hits)}")
        elif hits[0] != rendered:
            errors.append(f"{name} 自动生成块与现行代码不一致（跑 docs_current.py --write）")
    errors.extend(critical_doc_errors())
    return errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    if args.write:
        write_all()
        print(f"已生成 {len(TEMPLATES)} 份文档：v{_version()}")
        return 0
    errs = check()
    if errs:
        print("✗ 文档不一致：")
        for e in errs:
            print("  -", e)
        return 1
    print(f"✓ 文档一致：v{_version()}，{len(TEMPLATES)} 份生成文档 + 关键文档自动块/事实")
    return 0


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
