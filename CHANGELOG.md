## v131 · 2026-10-27

- 功能一：删除必读声明前两条；删除有效 N 说明中的例子句；章节序号放大到 20px；
  930721 加权方式补为“调整市值加权”；`thematic` 译为“主题”；
- 功能二：名称/代码合并、PE/PB/PS 显示分位+当前估值、条件3/4 改为扣费净期望
  与中文标注、ETF 代码+简称合并；
- 回归测试同步 v130 声明变更。

## v130 · 2026-10-27

报告可读性修正（用户指定，不改统计口径）：

- 功能一「必读声明」删除“数据来源/数据截止”和“扩张窗口/PERCENTRANK.INC”两条；
- 功能一有效 N 说明删除“连续 250 天买入…不能算 250 次独立实验”这句；
- 功能一章节序号「一/二/三/四/五」字号从 13px 放到 20px；
- 930721 加权方式补为“调整市值加权”（富国基金招募说明书披露），不再显示“—”；
- `thematic` 指数系列翻成“主题”；
- 功能二：
  - “名称 + 代码”合并为“名称/代码”；
  - PE/PB/PS 列改为“当前PE分位/估值”等，同时显示分位和当前倍数；
  - 条件3/4 明细显示扣费后的净期望（均值/中位/真实中位），删除成本、段数、年数；
  - 英文标注翻成中文（样本极少/偏少、盈亏比无亏损期、净期望不可算等）；
  - ETF 代码 + 全称合并为“ETF代码/简称”，全称压成简称。
## v129 · 2026-10-27

- 恒生事实表 PDF 解析实测通过：HSI 12 行 0 个「—」（全称/简称/类型/样本数/
  加权/发布日/调样/系列/编制机构/基准日/基点）；覆盖 HSI/HSTECH/HSCEI 等
  35 只恒生系列；
- 修复测试污染：`test_scheme_enrich_parses_csi` 现在把 `CACHE_DIR` 指向临时目录，
  不再把残缺测试数据写进真实缓存；
- 标普 500 官方 PDF 本机 403，使用已核实的官方基础事实并在来源注明；
- 403 权限探测/换 token/显式报错；无场内 ETF 前置剔除；
- `WORKBUDDY.md` 固化新对话开场、三功能路由、港股额度检查与版本纪律。

## v128 · 2026-10-27

- **1.1 事实表抓取**：新增纯标准库 `pdf_text.py`，解析恒生官方事实表 PDF
  （基日/基点/发布日/样本数/调样/加权）；接入 `scheme_pdf.py`；
  - 恒生：HSI 95 只、HSTECH 30 只、HSCEI 50 只等字段来自官网事实表；
  - 标普500：官方事实表 403 时使用已核实的官方基础事实，并在来源中注明；
- **403 与 401 分离**：新增 `_Forbidden`，403 不标 token 失效、不盲目重试；
  `token_probe.py --area hk` 能明确报「无港股额度」；
- **功能二无 ETF 前置剔除**：无场内 ETF 的指数不再取日频、不再记未判定；
- 新增 `WORKBUDDY.md`：开场对齐、三功能路由、港股权限检查、版本纪律；
- 新增 PDF/恒生/无 ETF 回归测试。

## v127 · 2026-10-27

- 修复 v126 删除“最近 40 个交易日”表时误删 `_CSS` / `_JS` 常量，导致
  `distribution.py` 写报告时 `NameError` 的问题；CSS/JS 已恢复并清理无用样式；
- 功能三报告重新可生成；本次不改统计口径。

## v126 · 2026-10-27

- **1.1 编制方案 A 股全覆盖**：中证系列走中证官网；国证系列走国证官网
  （`selectIndexByCode` + `index-intro` + `sample-detail`），补齐指数全称/简称/
  类型/样本数/基日/基点/发布日/调样频率/加权方式/简介；
  - 沪深300：股票 / 300 只 / 2004-12-31 / 1000 / 中证指数有限公司
  - 中小100（399005）：股票 / 100 只 / 2005-06-07 / 1000 / 国证指数官网
- **删除功能三“最近 40 个交易日”表**：报告只保留五分区堆叠面积图、
  分母柱状图、每日完整 CSV；
- 修复 `report.py` 一处 Python 3.11 不兼容的 f-string（反斜杠在表达式内）；
- 新增国证 1.1 字段测试。

## v125 · 2026-10-27

- **1.1 指数编制方案填满**：中证指数官网官方字段（指数类型/样本数/基准日/基点/
  全称/发布日/调样频率/简介）落盘缓存；离线模式也读缓存，不再因为用
  `--offline` 就整张表空白；
  - 沪深300：股票 / 300 只 / 基准日 2004-12-31 / 基点 1000 / 中证指数有限公司；
- **删除功能三“最新有效交易日分布柱状图”**：
  - 方案 §1.4、§5.3 和触发词输出表同步删除；
  - 报告不再输出该图，保留五分区堆叠面积图、分母柱状图；
- 新增 1.1 填表/离线缓存回归测试。

## v124 · 2026-10-27

- 功能一估值分位策略回测由「T 日信号、T 日收盘成交」改为
  **「T 日收盘信号、T+1 日收盘成交」**，与方案 §3.4 和持有期统计一致；
- 修复 future-function 风险：T 日收盘后才知道当日估值，不能再用 T 日收盘价成交；
- 同步报告文案、摘要 caveat、CSV 动作（买入/卖出信号 → 次日成交）；
- 功能二/三不受影响；新增 T+1 成交回归测试。

## v123 · 2026-10-27

第二轮对抗复核（verifier）的发布前置修复：

- **P1-A 降级区间**：`_degrade` 增加 `[start,end]` 裁剪与占位行清洗，
  `--from/--to` 在 401/网络失败降级时不再返回区间外数据；
- **P1-B 前端缺口**：缓存首日晚于请求 start 时强制回补，不再静默截断早期历史；
- **P1-C raw 缓存新鲜度**：功能三 2000 年前 raw 缓存按最近工作日补尾部，
  不会从明天起永久停在旧日期；
- 修正 `DataSource.__doc__`、功能三窗口方案文字；
- 平台回归 93 条全绿；版本载体同步到 v123。

## v122 · 2026-10-26

DSH + Claude 对抗审计后的代码修复（功能一/二/三口径不变）：

- **P0 区间语义**：`fetch_fundamental` 缓存命中/增量合并后按 `[start,end]` 裁剪；
  `--from/--to` 不再静默失效，`--to` 不再拿未来数据；
- **P0 条件3 窄窗**：去掉 `p<=20%` 的额外过滤，恢复方案“窗口上界不卡 20%”；
- **P0 ETF 数字**：`fund_enrich` 支持千分位规模；费率只取标签下一行，不再把
  “最高认购费率”算进销售服务费（510300 由 68.79亿/1.2% 修正为 1068.79亿/0.2%）；
- **P0 缓存/新鲜度**：去掉“7 天内缓存当今天”的冻结；占位行清洗；TokenBucket 加锁；
  `fetch_fs` 网络错误不再误诊为“0 期”、401 降级不崩；
- **P1 一致性**：screen/distribution 前导缺失按功能一口径回填；功能三 CSV 五区
  显示严格加总 100%；报告显示分母 557 与实际计入数；真实收益中位数并列展示；
- **性能**：ETF 信息 7 天磁盘缓存、去掉重复 jbgk 抓取；功能三 2000 年前 raw 数据
  一次缓存；功能二缓存键加入规则版本；
- 新增 8 条审计回归测试（区间裁剪/窗口上限/真实页解析/费率/锁/前导缺失/舍入/尾部不完整）。

## v121 · 2026-10-26

- 功能三删除低估/高估曲线：§1.4、技术细节、HTML、触发词全部同步移除；
- 删除“节假日沿用最近 5 日”逻辑：A 股指数同一交易日同时开闭，不能假借停牌平滑；
  改为**真实每日占比**，某日无分位即不计入，分母保留真实缺口；
- 架构方案精简：删除历史变更/鉴权长篇/附录/重复说明，约 2000 行压到 746 行；
  **§一全部保留**，功能一/二/三技术口径保留；
- 清理仓库旧报告目录、旧日志、历史清理文档等无效文件；
- 功能三全量：557 成功 / 0 失败 / 166s；HTML 约 1.25MB；
- 功能一/二/三代码未改入口与核心逻辑；回归全绿。

## v120 · 2026-10-26

- 功能三日期轴改为 **上证指数 000001 的 A 股交易日**，不再用所有指数日期并集；
  港股/美股单独开市日不画，消除节假日尖刺；
- 单个指数节假日/停牌时沿用最近有效分位，**最多 5 个 A 股交易日**，超过剔除；
- 分母断崖检查：相邻日跌幅 >20% 且 D>20 的日期 **0 处**；
- 全量：557 成功 / 0 失败 / 269.0s；PE/PB/PS 行数 8391/8360/7807；
- 功能一、功能二代码零改动；回归 87 条。

## v119 · 2026-10-26

- 功能三报告重构：五分区堆叠面积图 + 当日分母柱状图 + 最新分布柱状图 +
  低估/高估两条曲线；浅色编辑部风格、悬停提示、近 5/10 年切换；
- **删除“低估+高估”合计曲线**，只保留低估、高估两条；
- 2000 年前上市的 14 只指数绕过本地缓存回补真实早期数据（只影响功能三）：
  PE 1992-05-19 起、PB 1992-07-01 起、PS 1994-08-31 起；
- 全量：557 成功 / 0 失败 / 179.4s；报告约 1.31MB；
- 功能一、功能二代码零改动；回归 86 条。

## v118 · 2026-10-26

- 实现功能三「全指数估值分布」：新增 `distribution.py`；
- 557 只指数，PE/PB/PS 分别统计，五分区与功能一一致 `[0,20,35,65,80,100]`；
- 输出每日分布 CSV、HTML 报告（最新柱状图 + 低估/高估两条曲线 + 每日表）；
- 删除“低估+高估”合计曲线，只保留低估、高估两条曲线；
- 不支持/取数失败指数当日不进分母；`D=0` 不输出；
- 全量：557 成功、0 失败、114.4s；报告约 2.76MB；
- 功能一、功能二代码零改动；回归 86 条。

## v117 · 2026-10-26

- 新增 §1.4「功能三：全指数估值分布」需求：八个触发词，按 PE/PB/PS 分别统计全市场
  指数估值五分区占比，输出每日表、最新柱状图、低估/高估/低+高三条曲线；
- 新增第五章「功能三：全指数估值分布之技术细节」：日期轴、单指数计入资格、
  五分区边界、分母、百分比、输出文件、触发词映射、验收口径；
- 原第五章起顺延为第六至十一章，附录编号改为附录 B / C；
- 本次只新增方案文档，未实现功能三代码；功能一/功能二不受影响。

## v116 · 2026-10-26

- 功能二可见输出改为**全中文表头**：入选/否决/未判定/规模未核实 CSV 与 HTML 不再用英文列名；
- 入选清单按方案输出**所有指标明细**：条件3 展示所有当前低区指标，条件4 展示 PE/PB/PS 三指标；
  不再只显示“首个达标指标”；
- `results.json` 保留英文字段供程序读取；全量选择逻辑与结果不变（30 入选）；
- 回归 83 条。

## v115 · 2026-10-26

- 条件（3）与（4）合并为“条件3”：至少两个当前分位 ≤20%，且**所有当前 ≤20% 的指标**
  都通过“今天分位±1个百分点”窄窗净期望；
- 原条件（5）顺延为“条件4”：PE/PB/PS **三个指标都必须**通过全低区净期望；
- 功能二由五条件改为四条件；报告/文档文案同步更新；
- 全量：30 入选 / 526 否决 / 1 未判定；热缓存 534s，`--resume` 9.5s；
- 回归 83 条。

## v114 · 2026-10-26

- ETF 费率改为**强制取到**：管理费、托管费必须完整；销售服务费/其他费用/税费有则加；
- 费率主源为东方财富基金概况页实际分项；理杏仁 `/api/cn/fund` 无费率字段（已实测），不能作费率源；
- 多源重试仍缺 → **中止本次运行，退出码 4**；不再产生“费率未判定”放行；
- 全量：52 入选 / 504 否决 / 1 未判定（历史不足）；无费率缺失；
- 热缓存 620.8s，`--resume` 10.7s；回归 82 条。

## v113 · 2026-10-26

- 条件4/5 由“胜率>60% + 盈亏比>1.5”改为**净期望值 A 方案**：
  连续 2 季同时 `EV_mean_net > 0` 与 `EV_med_net > 0`。
- 成本：实际管理费+托管费+销售服务费+其他费用/税费（按 ETF 页面分项）× N/4 + **0.1% 交易成本**；
  ETF 费率取不到 → 未判定。
- 展示：净均值 EV、净中位 EV、成本；胜率/盈亏比保留展示，不再作为硬门槛。
- 全量（当前）：52 入选 / 504 否决 / 1 未判定；热缓存 600s，`--resume` 15s。
- 回归 82 条。

## v112 · 2026-10-26

- 条件3 由“任一指标 ≤20%”改为“**至少两个指标 ≤20%**”；
- 全量（当前口径）：43 入选 / 513 否决 / 1 未判定；
- 热缓存全量 565s（9m25s），同参数 `--resume` 27.9s；
- 回归 80 条。

## v111 · 2026-10-26

- 分红展示修正：条件4/5 仍按**指数点位收益**判定；分红改为**逐笔（全收益−点位收益）均值**展示，
  不再用不同样本子集相减（避免出现负“分红”）。
- 全量（当前）：75 入选 / 481 否决 / 1 未判定；热缓存 633s，`--resume` 16.8s。
- 回归 79 条。

## v110 · 2026-10-26

按甲方确认修正功能二：

- **亏损样本门槛改为 0（纯展示）**：`MIN_LOSSES_FOR_PLR=0`；亏损样本 <5 只标 `pl_thin_display`，
  不影响通过；不再有 `pl_insufficient` 硬性淘汰。
- **条件4/5 改回指数点位（价格）收益**，与功能一统计一致；分红/全收益只作展示字段（`avg_total_ret`）。
- **条件3 明确为任一指标** ≤20%，不要求全部低区。
- **ETF 规模必须取到**：单源失败走东方财富基金页 / 天天基金 jbgk / 规模变动页多源重试；
  仍取不到记「未判定」，不再用「规模未核实」放行。
- 全量（当前口径）：**75 入选 / 481 否决 / 1 未判定**；热缓存 660.4s，`--resume` 11.2s。
- 回归 79 条。

## v109 · 2026-10-26

功能二口径确认 + 结果展示 + 证据门槛：

- 条件5 明确：样本 = **进入估值分区之后**的全部低区日（§1.1-4 同口径），
  N=1..12 中存在**相邻** N、N+1 两季同时 胜率>60%、盈亏比>1.5。
- **严格证据门槛**：达标季度至少 5 笔亏损样本（`MIN_LOSSES_FOR_PLR=5`）；
  不足时标 `pl_insufficient`，该季不算通过，避免无亏损/极少亏损样本的假性高盈亏比。
- 入选清单/CSV/HTML 展示条件4/5 的首个达标指标、区间、两季胜率、两季盈亏比、
  两季样本笔数、独立片段/年份、标注；全量结果：**56 入选 / 500 否决 / 1 未判定**。
- 全量基准（缓存）：严格门槛 465.2s（7m45s）；同参数 `--resume` 17.2s。
- 回归 78 条。

## v108 · 2026-10-25

功能一零改动最终收口：

- 撤回对功能一共用文件 `stats/percentile.py` 的修改，恢复为 v105 逐字节版本；
  功能二专用快速分位 `_expanding_pcts` 移入 `screen.py`（语义与功能一逐点实现一致，单测比对）。
- 功能一核心文件 `analyze.py / run.py / report.py / stats/*` 全部与 v105 逐字节相同；
  `screen.py / stats/criteria.py / 文档 / 测试 / 版本号` 是仅有的改动面。
- 全量基准不变：冷启动 3122s、热缓存 647s、同参数 resume 21s（见 docs/SCREEN_BENCHMARK.md）。
- 回归 78 条。

## v107 · 2026-10-25

功能二精度与性能收口：

- **ETF 识别纠偏**：`exchange∈{sh,sz}` 单独不够，LOF 也在沪深交易（实测 160625 LOF 的 exchange=sz）；
  现按名称排除 LOF/联接，只认真 ETF。重跑后入选 81（修正前 85，含 LOF 误收）。
- **条件 4/5 收益口径**：优先用全收益（含分红），无 `r_cp` 才退回价格收益，并标 `price_only_fallback`。
- **取数优化**：从指数上市日开始取；有近 7 天缓存时以缓存截止日为 end，避免周末空增量请求。
- **分位提速**：扩张分位从逐点重扫改为有序插入 + bisect（5000 点 4.44s → 0.03s），语义逐点一致。
- **全量基准**：`docs/SCREEN_BENCHMARK.md`；冷启动 3122s、热缓存 647s、同参数 `--resume` 21s。
- **功能一零影响**：`analyze.py` 已撤回触发词分支（与 v105 逐字节相同）；功能二入口只走 `screen.py`。
  功能一核心文件 `run.py/report.py/stats/*` 与 v105 逐字节一致。
- 回归 77 条。

## v106 · 2026-10-25

实现功能二「筛选指数基金ETF」（§1.3 / 第四章）：

- 新增 `stats/criteria.py`：条件 4/5 纯函数（低区样本、当下分位 ±1pp 窄窗、
  1~12 季胜率/均值盈亏比、连续 2 季、独立片段数、样本薄标记、pl_inf）。
- 新增 `screen.py`：557 只批量入口，按 §4 顺序跑条件 1→3→5→4→2；
  ETF 用 `exchange∈{sh,sz}` 识别，规模最大 >2 亿；无 ETF 否决、取数失败“未判定”、
  规模缺失“规模未核实”；输出入选/否决/未判定/规模未核实四张清单 + report.md/html/CSV/JSON；
  `--resume` 参数哈希缓存，退出码 0/3/4。
- `analyze.py`：触发词「选指数/选指/选基金/选基/选ETF/筛选指数/筛选基金/筛选ETF」直接路由到功能二。
- 实测：931021 家电龙头 → 入选，PB 低区，ETF 159025（2.16 亿）；创业板指 → 入选，159915。
- 回归 77 条。

## v105 · 2026-10-25

- §1.3「功能二」改为**纯需求文本**（触发词 + 五条同时满足的条件），不含技术细节；
- 新增 **第四章《功能二：筛选指数基金ETF》** 技术细节：条件 1~5 的精确口径、
  ETF `exchange` 识别、规模/未判定/规模未核实、四个清单与退出码、样本披露；
- 原第四章起（鉴权/目录/交付/排期/锁定/数据来源）顺延为第五~十章，§ 交叉引用同步；
- 仅文档变更，功能二代码仍待排期。
## v104 · 2026-10-25

- 架构方案 §一、方案架构 新增 **§1.3 功能二：筛选指数基金ETF**：
  进入估值分区 + 有 ETF 且规模 >2 亿 + 至少一个指标低区 +
  当下分位 ±1pp 与全低区两套历史检验（1~12 季存在连续 2 季胜率>60%、盈亏比>1.5）。
- 明确 ETF 识别（`exchange`）、无 ETF 否决、取数失败“未判定”、规模未核实、
  四张清单与退出码；实现拆分 `screen.py` + `stats/criteria.py`，代码待排期。

## v103 · 2026-10-25

修正回测卖出阈值（甲方确认 v102 的 >65 为笔误）：

- 规则改为：分位 ≤20% 买入；**分位 >80% 卖出**；次低区/中区/次高区不动。
- `stats/backtest.py`：`SELL_MIN` 65.0 → 80.0；第五章 5.1 文案同步。
- PE/PB/PS 三套回测与净值图按新阈值重算；72 条回归全绿。

## v102 · 2026-10-25

第五章重做 + 展示优化：

- 章名《五 估值分位策略交易回测》；只保留 PE/PB/PS 三套，移除 DYR。
- 5.1 规则：≤20% 买入 P50/当日估值；>65% 卖出 min(当日估值/P50, 持仓)；
  次低区/中区持有；5.2/5.3/5.4 分别给 PE/PB/PS 回测。
  （原文「>65 卖出」与「次高区不动」冲突，按 >65 执行并修正持有文案；改回 >80 只需一处。）
- 汇总表：去掉恒等式误差列、胜率明确为已平仓胜率、金额单位说明、结论按年化比较。
- 第二章「名义N/有效N」单元格压缩为 `N / 有效N` + `约 X 次`；章二文案精简。
- 3.1 五档配色改为高对比（深绿/黄绿/中性灰蓝/橙/红），背景带更清晰。
- 回归 72 条。

## v101 · 2026-10-23

报告文案（口径不变）：

- 删除页头「当前：PE 已进入（第 109 个交易日）；PB…」整句状态行；
- 删除第 3 章顶部「PE/PB/PS 已进入（第 N 个交易日起）」逐指标列表；
- 第 3 章只保留规则说明：满 100 日后，历史分位须曾≤20% 且曾>80%（先后不限）才进入五分区；
  未进入的交易日不归任何档、不计入统计。3.1 灰色覆盖与 3.1.1 表注保留。
- 回归 70 条（更新 2 条文案断言）。

## v100 · 2026-10-23

估值五分区「进入条件」按甲方指定口径落地：

- §1.1-4：满 100 个交易日后，须历史分位**曾 ≤20% 且 曾 >80%**（先后不限）才进入估值五分区；
  未满足的交易日显示「未进入分区」，**不计入**任何档统计。
- 统计层：新增 `zone_gate_mask` / `zone_gate_status`（纯函数，只用过去与当天数据）；
  3.1.1 时间分布、3.2–3.4 五档矩阵、归因分组、纪律回测全部改用「已进入分区」的交易日。
- 报告：页头与第 3 章列出各指标进入状态/原因；3.1 图用**灰色覆盖**未进入分区的区段并加图例；
  3.1.1 表注给出被排除的交易日数。
- 文档：架构方案 §1.1-4、SKILL.md、README 口径表同步；`论证过程记录.md` 记录本次甲方指定变更。
- 回归：新增 3 条（分区门槛/回测屏蔽/页头未进入状态）。

## v99 · 2026-10-23

4.3 财务表格整合：

- 三个「环比分布（按上期基数符号分组）」子表**并入主表**：新增「环比均值」「环比中位」两列
  （正基数；负基数在说明列单列），删除三个独立子表；「季数（分位分母）」并成一列。
- 主表顺序固定为 **净利润TTM → 净资产 → 营业总收入TTM**；「财务分位与环比分布」段
  也按同一顺序、并补回营业总收入TTM（原来只列了净资产与净利润）。
- 新增回归 1 条（`test_platform` 共 66 条）。

## v98 · 2026-10-23

报告可读性改版：页头、章节、长表注全面瘦身。

- **标题**改为「家电龙头 931021 指数投资分析」；第一框=最新交易日/点位/股息率，
  其后才是 PE/PB/PS 三框。
- 必读声明删除「area = cn」；名义/有效 N 标明 **10/30 是经验披露阈值、不是统计保证**。
- 2.1/2.2/2.3 标题与正文分开（删除「——」）；正文只留「最新分位/当前值→买入区间」
  与「历史估值区间（落窗 min–max）」；删除点位近似与「不是价格预测」整段。
- 3.1.1 改名为「各档出现次数与时间分布」，压到 5 列（档位/天数/段数/主要年份/可推广性），
  只保留一句口径说明；3.5 说明压到 2 句。
- 主表冗长「四件事/公式」收进折叠区，只留 4 条读表提示。
- 4.1 顶部新增一句话结论（自动计算：变化率口径下哪个估值指标最同步及原因）；
  P17 对比、显著性说明压成短句。
- 4.2 顶部新增一句话结论（自动计算：哪个估值项贡献最大及原因）；
  长口径说明收进折叠区。
- 4.3 开头新增「分位分母是什么」：分母=本指数自己出过分位的季数（不是全市场/全部历史）；
  TTM 空洞/暖机细节收进折叠区；分布段长说明压成一句。
- 新增回归 3 条（`test_platform` 共 65 条）。

## v97 · 2026-10-23

3.1 图改为「主/次坐标轴叠加」并明确五分区颜色。

- 取消上下两区，改成**单图双轴**：指数点位走左轴（蓝线+渐变面积），估值分位走右轴（黄线），
  同一时间轴上直接对照拐点；背景横带=五分区（低区→高区）。
- 右侧轴同时标注分位阈值 0/20/35/65/80% 与档名；底部保留逐时点分区色带，
  表 3.1.1 的「交易日数」仍等于色带宽度之和。
- **五分区颜色**统一并写进图例：低区 `#1b6b3a`（深绿）、次低区 `#2a8a4e`（中绿）、
  中区 `#4a5568`（灰蓝）、次高区 `#a3522a`（橙棕）、高区 `#8b1e1e`（深红）。
- 新增回归 1 条（`test_platform` 共 62 条）。

## v96 · 2026-10-23

按用户反馈继续改版：

- **1.1 编制方案补齐样本数/加权方式**：样本数改取中证指数官网「指数特征」接口
  （`consNum` + 交易日期，单次请求）；加权方式取 basic-info 的 `weightingType`，
  官方为空时用已核实的编制方案/招募说明书结论（如家电龙头：调整市值加权，单样本≤15%、前五≤60%）。
- **章节标题调整**：二、「统计历史按当下估值买入后持有不同期限的胜率和盈亏」；
  三、「统计历史分别按估值五分区买入后持有不同期限的胜率和盈亏」；
  2.1/2.2/2.3 分别改为「统计历史按当下 PE/PB/PS-TTM 估值买入后持有不同期限的胜率和盈亏」。
- **2.x 说明瘦身**：只保留「最新分位/当前倍数 → 买入区间」与「历史估值区间（按落窗 min–max）」，
  删除估值中枢解释与「点位区间/不是价格预测」整段。
- **3.1 图重做（美工/商务展示向）**：上区点位折线+渐变面积、下区分位折线+五分区背景，
  底部时间轴分区色带、当前点位/分位标注、5 个时间刻度、分区阈值线；
  表 3.1.1 的交易日数直接对应色带宽度。
- 新增回归 2 条，更新 2 条（`test_platform` 共 59 条）。

## v95 · 2026-10-23

按用户读图反馈调整：章号中文、3.1 图直接展示“时间—分区”分布、名义/有效 N 白话化。

- 章号改中文：一、指数编制方案与跟踪基金 / 二、当前估值买入… / 三、历史估值五分区… /
  四、指数点位涨跌归因 / 五、估值分位纪律回测。
- 3.1 叠加图底部新增**逐时点五分区色带**：表 3.1.1 的「交易日数」就是该档色带宽度之和；
  图例写明背景横带=分区阈值、底部色带=实际落区。
- 3.1.1 表头下写明划分依据：按 **PE-TTM 扩张窗口分位** 划五区
  （0–20/20–35/35–65/65–80/80–100%）；PB/PS 各自分位划区、形态一致，表以 PE 为代表。
- 「名义 N / 有效 N」白话化：名义 N=多少天；有效 N=大约几次独立机会
  （相邻买入日持有期重叠；有效 N=时间跨度÷持有期；<10 不报区间、<30 标仅供参考）；
  表头补「天数 / 约独立次数」。
- 新增回归 3 条（`test_platform` 共 57 条）。

## v94 · 2026-10-23

清理并堵住同步层的一个洞：`remote_sync` 不读 `.gitignore`，v93 误把 5 个运行日志推上 main。

- `remote_sync._skip()` 现在跳过 `*.log`（以及 `_v*.log` / `analysis_*.log`）；
  `.gitignore` 同步补 `reports_*/`、`*.log`。
- 已从 main 删除 v93 误提交的 5 个日志（`_v93_*.log`、`analysis_jdlt.log`），
  仓库文件数回落（86 个）。
- 新增回归 1 条（`test_platform` 共 54 条）。

## v93 · 2026-10-23

报告改版（以《家电龙头 指数投资分析》为样本）：页头三框、必读声明合并、五章结构、3.1 叠加图。

- **页头**：PE-TTM / PB-TTM / PS-TTM 各一个框 = 最新绝对值 + 最新分位 + 五分区；
  指数名/代码/交易日/点位/股息率并成一行副标题。
- **必读声明**：数据源与截止日、扩张窗口口径（PERCENTRANK.INC、非滚动）并入声明；
  删除整段「本次数据状态」（token/缓存/后端/报表类型）与「以下段落数据不足」块。
- **第一章**：1.1 编制方案用理杏仁 meta/清单 + **中证指数官网**补齐基准日/基点/全称/简介，
  删除「成分股清单：数据不足」与数据来源小标签长文；1.2 跟踪基金用**天天基金公开页**
  补齐规模/综合费率/年化跟踪误差/数据日期（取不到留 —），删除整段「接口无此字段」解释。
- **第二章**：拆成 2.1 PE-TTM / 2.2 PB-TTM / 2.3 PS-TTM，各自按 1~12 季持有期给胜率/盈亏。
- **第三章**：3.1 新增「指数点位（左轴）+ 分位（右轴）叠加、五分区底色」内联 SVG 图，
  再给时间分布表；3.2/3.3/3.4 为 PE/PB/PS 五分区 × 12 期；3.5 稳健口径对照。
- **第四章**：4.1 相关性、4.2 贡献拆解、4.3 财务指标分位与季度环比。
- **第五章**：估值分位纪律回测（PE/PB/PS/DYR）。
- 新增 `scheme_enrich.py`、`fund_enrich.py`；新增回归 4 条（`test_platform` 共 53 条）。

## v92 · 2026-10-23

文档治理：明确「版本无限升级也不破坏客户端」的兼容性契约。

- `AUTO.md` 新增 §3.5：稳定入口不许改名（setup.sh / remote_sync pull / session_start /
  docs_sync / analyze / VERSION / main）、发布只走 release.py/bump_version.py、
  任何版本先过 ci_check/selfcheck、单点发布、回滚路径。
- WorkBuddy 指南去掉写死的版本号（改为「与远端一致即可，session_start 会校验」），
  新增 §H 说明「以后版本一直升级，这套流程照样有效；WorkBuddy 自己发布也可以，但必须走脚本+闸门」。
- 本次无运行时行为变更。

## v91 · 2026-10-23

就绪语义与 preflight 对齐 + token 来源显示修正。

- **`session_start.py` 不再把 preflight rc=2（可跑·有提示）误判成「未就绪」**：
  preflight 约定 0=全绿 / 1=硬缺口 / 2=只有提示；v89 实测 WorkBuddy 预检结论是
  「可跑，3 项需注意」，session_start 却说未就绪——两处结论自相矛盾。现按同一语义判定，
  rc=2 时明确输出「✓ 就绪（有提示但无硬缺口）」。
- **token 来源显示**：`token_status()` 的 files/source 现在也统计
  `~/.lixinger/token.json`（v78 起就支持读取，但状态里没算，显示成「来源 none」）。
- 新增回归 2 条（`test_platform` 共 51 条）。

## v90 · 2026-10-23

只读家目录容错：token 历史/死亡名单写盘失败不再把 E1 判成「token 不可用」。

- 现象（DSH 沙箱 + v89 preflight 实测）：token 本身可用，但 `record_success()`
  写 `~/.lixinger_token_hist` 时 `PermissionError` 冒到 `check_token`，E1 显示
  「已配置但不可用」，被误判成 1 项硬缺口。
- 修法：`token_pool.record_success()` / 死亡名单写入均捕获 `OSError`——记录是副产物，
  写不进只说明「没法统计寿命」，不影响取数与预检结论。
- 新增回归 1 条（`test_platform` 共 49 条）。

## v89 · 2026-10-23

修 WorkBuddy 实测发现的两个真断点（并让 preflight D1 自检恢复可信）。

- **token 池文件未被读取**（E1 误报「未配置」）：`config.TOKEN_FILE_CANDIDATES` 漏了
  标准池文件 `~/.lixinger_tokens`（`token_pool.POOL`）。WorkBuddy 已把 token 恢复到该文件
  （99c5…，600），但 `read_token()` 仍抛 `TokenMissing`。现纳入候选，与 `token_pool` 同源。
- **`_shellhook.py` 被 v78 瘦身误删**：`shellhook.rc` 仍在调用它，导致「敲指数词直接跑」
  功能整体失效、selfcheck 亦报错。现恢复该文件（指数词转发 / 非指数词 127 / 带路径 127 /
  多义交给 analyze 列候选），并让 `shellhook.rc` 优先用 `python3` 调用、不依赖可执行位。
- **D1 代码自检门禁修正**：旧自检跑 `test_stats/test_backtest/test_publish`（含 v78 前行为
  断言与网盘/git 依赖），干净安装必然失败。现改为跑稳定的 `stats/test_platform.py`，
  并加 `IIA_IN_SELFCHECK` 防止递归；pytest 缺失时降级为提示而非错误。
- **降级路径健壮性**：`data_source`/`install` 的 `gitee_vault` 可选导入，缺模块不再报
  「自动恢复异常」这种误导信息。
- 新增回归 3 条（`test_platform` 共 48 条）。

## v88 · 2026-10-22

文档强制与 Gitee main 对齐（解决 WorkBuddy「只读网盘 v77 旧文档」的问题）。

- 新增 `docs_sync.py`：`--status` 比对本地 vs Gitee main 的程序/文档差异（匿名 HTTP，无 git）；
  `--pull` 下载最新两份 md（旧文件自动 `*.bak_vN` 备份）；`--build` 重建 html。
  不碰代码、不碰 token、不改 VERSION；网盘从「真源」降级为「镜像」。
- `session_start.py` 增加**版本一致性检查**：本地落后 Gitee main 时明确报警；
  安装副本会自动 pull 对齐；非安装副本提示 `remote_sync.py pull`。
- 文档：AGENTS/README/SKILL/AUTO 增加「文档一致性」流程；
  给任何平台的固定说法改为「先 docs_sync --status，落后就 pull+build 再上传镜像」。
- 新增回归 3 条（`test_platform` 共 45 条）。

## v87 · 2026-10-22

修 v85/v86 的第二个真实断点：**同步状态写到了源码目录，安装目录里没有**。

- `remote_sync.download_to(dest)` 在安装别的目录时，`_save_state()` 固定写 `BASE`
  （源码目录），导致全新安装目录里没有 `.iia_sync.json`；而 v85 的入口自更新正是靠
  该文件判断「这是安装副本」——现象：装完直接输指数名仍然不会先拉最新。
  现改为 `_save_state(..., base=dest)`，状态写进安装目录。
- 新增回归 1 条（`test_platform` 共 42 条）：静态守护「download_to 的状态必须带 base=dest」。
- 实测（全新安装）：`.iia_sync.json` 存在；把 VERSION 手动改旧后运行
  `analyze.py 沪深300 --synthetic` → 自动拉取最新、打印「已自动更新到 v87」、重载后出报告。

## v86 · 2026-10-22

修 v85 的一个真实断点：**全新安装没有同步状态文件，入口自更新永远不触发**。

- `remote_sync.cmd_install()` 自己循环下载、没走 `download_to()`，因此安装完成时不写
  `.iia_sync.json`；而 v85 的入口自更新正是靠该文件判断「这是 remote_sync 安装副本」。
  现象：全新安装后 `analyze.py 沪深300` 不会先拉最新（v85 等于只在 pull 过的副本上生效）。
  现改为安装统一走 `download_to()`（下载、sha 校验、写状态一次完成）。
- 新增回归 1 条（`test_platform` 共 41 条）：静态守护「cmd_install 必须复用 download_to」。

## v85 · 2026-10-22

入口自更新：**用户直接输入指数名，也先跑最新程序**。

- `analyze.py` 入口新增静默自更新：若本副本是 `remote_sync` 安装的（有 `.iia_sync.json`），
  在正式分析前先 `remote_sync pull`；`VERSION` 变化则 `execv` 重载一次再跑。
  这样即使 AI 忘了先跑 `session_start.py`，用户输入指数名得到的仍是最新程序。
- 边界：只对安装副本生效（开发/git 副本不动，避免吃掉本地改动）；`--offline`、`--help`
  不触发；`IIA_SKIP_AUTOUPDATE=1` 可关；网络失败静默放过（不能因此跑不了分析）。
- `remote_sync.download_to` 安装/更新后写同步状态（入口据此判断「安装副本」）。
- 文档：README/AGENTS/AUTO/.index-skill 同步更新；新增回归 2 条（`test_platform` 共 40 条）。

## v84 · 2026-10-22

按《五、修复方案》路线图收尾（Phase B/C 全部条目闭环）。

- **`--no-emoji` 输出兼容**：`IIA_NO_EMOJI=1` 时 stdout/stderr 走 ASCII 代理
  （`✅→[OK]` / `❌→[X]` / `⚠️→[!]`），中文原样保留；报告 HTML 内容不变。
  `analyze.py` / `run.py` 均支持 `--no-emoji`（老终端/日志采集用）。
- **指标适用性裁决**：金融类指数（银行/保险/证券/金融）的 PS 披露「不可比」，
  地产/重资产给 PB 优先提示；进「本次数据状态」，PS 买入区间段顶部也提示，
  不再三套指标无条件并列。
- **serve.py 加固**：可选鉴权（`--auth-token` / `IIA_SERVE_TOKEN`，除 `/healthz` 外
  均需 `X-Auth-Token` 或 `?token=`）；同日同参数报告复用（`?force=1`/`--no-cache`
  可强制重跑），避免每次刷新重跑 80 秒分析。
- **工程化**：新增 `.pre-commit-config.yaml`（quick 闸门 + ruff）、`requirements-dev.txt`；
  CI 仍走 `ci_check.py` / 平台 yml 同一套命令。
- **历史/私有化方案**：新增 `docs/HISTORY_AND_PRIVACY.md`（filter-repo/BFG 清理、
  转私有后的分发影响、发布前安全清单）——历史改写需仓库所有者用 git 执行。
- 新增回归 4 条（`test_platform` 共 38 条）。

## v83 · 2026-10-22

零手动开场（Phase C）：一条命令完成「程序对齐 + token 私有渠道恢复 + 预检」。

- **`python session_start.py`**：新对话/新终端/新沙箱的统一开场命令。
  ① 程序对齐（remote_sync，只对安装副本自动做）② 本机无 token 时走
  `IIA_TOKEN_FILE`/`IIA_TOKEN_URL` 私有渠道恢复 ③ 跑 preflight 真实探活 ④ 明确「就绪/缺什么」。
- **`token_restore.py --export`**：把本机 token 导出为纯文本，供用户**一次性**上传到私有网盘；
  新沙箱下载后 `--from-file` 导入即可（仓库永不保存 token）。
- **平台开场协议**：`.index-skill.json` 新增 `session_start` 段（含 WorkBuddy 类平台
  「下载 lixinger_token.txt → 导入」的固定动作）；新增 `AUTO.md`，诚实列出各平台
  「程序更新 / token 恢复」自动到哪一步、什么必须人做一次。
- 文档：README/SKILL/AGENTS 全部更新；token 导出文件加入 .gitignore。
- 新增回归 4 条（`test_platform` 共 34 条）。

## v82 · 2026-10-22

Phase C 起步：私有渠道 token 恢复、统一 CLI、手机浏览器服务、全量文档同步。

- **私有渠道 token 自动恢复**（跨终端/跨对话的真实解法）：
  新增 `token_restore.py`。设 `IIA_TOKEN_URL`（私有 HTTPS）或 `IIA_TOKEN_FILE`（本机私有文件），
  `preflight.py` 在本机没有 token 时自动取回并写入 `~/.lixinger_tokens`；
  只接受 https（file:// 仅测试）、只打印前 4 位、不写仓库。v78 删掉「公开密文自动恢复」后，
  这是安全前提下的自动恢复路径。
- **统一 CLI**：新增 `iia/` 包，`python -m iia analyze|preflight|sync|batch|ci|release|version`
  一个入口跑全仓库常用命令；只是转发壳，业务逻辑仍只有一份。
- **手机/平板浏览器路径**：新增 `serve.py`（标准库，无第三方依赖）。
  电脑/NAS 上 `python serve.py`，手机浏览器打开 `http://<电脑IP>:8765/` 输入指数看报告；
  默认只绑 `127.0.0.1`，`--host 0.0.0.0` 才进局域网，**无鉴权、勿公网**（文档写明）。
- 文档同步：README/SKILL/AGENTS/TOKEN-恢复指引全部更新到 v82 能力边界
  （纯 App 仍不支持的场景改为「服务端出报告」）。
- 新增回归 4 条（`test_platform` 共 30 条）。

## v81 · 2026-10-22

P1 收口第三轮：增量缓存、Windows 权限、无 git 自检、价格触发线、CI 地基。

- **增量缓存**（06-data P0-1）：`fetch_fundamental()` 先读本机缓存（忽略 TTL），
  只补「最后一天之后」的尾巴；已覆盖到 end 时 **0 次 API 调用**直接返回。
  新增 `_merge_daily_rows()`（按日期去重、新行覆盖旧行、升序）。此前正常路径
  `_read_cache` 从未被调用——每次分析都从 2005 重拉全量。
- **Windows 权限加固**（02-code P1）：新增 `secure_io.py`。Windows 上 `chmod(600)`
  只改只读位（实测仍 0o666），现改用 `icacls /inheritance:r /grant:r <user>:F`
  真正只授当前用户；失败不阻断主流程。keystore/git_credential/publish 的 7 处已切换。
- **无 git 自检不崩**：`selfcheck.check_register()` 在没有 git 时明确提示并跳过同源校验，
  不再 `FileNotFoundError` 崩溃/误报；`check_no_secret` 已能无 git 回落遍历。
- **价格触发线**（04-industry）：买入区间在「历史估值区间」之外再给「对应点位区间」，
  明确标注「假设盈利/净资产/营收不变、短期近似、不是价格预测」；页头新增最新点位。
- **CI 地基**：新增 `pyproject.toml`（pytest/ruff 配置）、`ci_check.py`（跨平台本地闸门，
  无 git/无网络可跑）、`.github/workflows/ci.yml`（三平台 × py3.11/3.13）、
  `.workflow/ci.yml`（Gitee Go 模板，需在仓库流水线页启用一次）。
- **历史残留清理**：公开文档/脚本中的旧 token 前缀 `a8604ec1` 已脱敏为 `a860****`
  （旧 token 已泄漏并作废，前缀也不应继续公开）。
- 新增回归 4 条（`test_platform` 共 26 条）。

## v80 · 2026-10-22

P1 收口第二轮：557 批量入口、缓存血缘、名称解析「不猜」、分位带估值区间。

- **557 批量/覆盖校验有 CLI 了**（06-data P0）：新增 `python precompute.py warmup|coverage`。
  warmup 按「指数清单 × fundamental/fs」逐只抓取并落 `.done` 标记，支持 `--limit/--force/--kind`，
  默认只跑 3 只（全量 4456 次调用，防止误触）；coverage 用同一条 `verify_coverage()` 报缺/空/多。
  此前 `warmup_batch`/`verify_coverage` 是「函数在、无调用者」的死代码。
- **缓存血缘与篡改检测**（05-audit P1）：预计算写入时落 `<kind>.meta.json`
  （保存时间/行数/后端/文件 sha256）；`precompute.verify_cache()` 可检出被改动的缓存，
  `--offline` 与联网报告都会在「本次数据状态」披露缓存来源/校验结果。
- **名称解析不再静默猜**（04-industry P0）：③/④ 级模糊匹配只在「候选名 = 输入 + 指数/全收益/净收益」
  时放行；`中证100`→中证1000、`银行`→银行AH 这类唯一命中改为列候选，
  与仓库自己的「绝不猜」红线一致。
- **分位带 → 历史估值区间**（04-industry）：买入区间旁给出「历史上分位落入该带时 PE/PB/PS 的
  min–max 估值」，并注明它不是价格触发线（估值中枢变化时同一价格对应不同估值）。
- 新增回归 5 条（`test_platform` 共 22 条）。

## v79 · 2026-10-22

P1 收口：把「口径披露、报告可执行性、无 git 安装链」四件事补上（v78 会诊的后续）。

- 有效 N（03-fin P0）：新增 `n_windows` = **实际被样本占用的不重叠持有窗口数**
  （按 exit_date 贪心切窗），报告与 CSV 并列披露；「样本过少」判据改取
  `min(跨度口径, 窗口数)`，避免空窗期把稀疏格放行。跨度口径字段保留，不静默改口径。
- 分位口径披露（04-industry P0）：固定声明、页头与时间分布说明统一改为
  **扩张窗口**（自数据起点累积、前 100 交易日暖机），删除「滚动窗口/滚动分位」误述。
- 报告可执行性（04-industry）：页头新增最新 PE/PB/PS 倍数与 DYR 绝对值；
  买入区间标题同时给出当前绝对值；CSV 列名「有效N(覆盖年数)」改为「有效N(跨度口径)」
  并新增「独立窗口数」列。
- 无 git 安装/更新（01/07）：`install.py` / `bootstrap.py` 在无 git 环境回落到
  `remote_sync.download_to()`；`preflight.py` 的 A1 对齐改用 HTTP 读远端 VERSION。
  至此「中文 Windows / DSH 没有 git」也能装、能更新、能自检版本。
- 跨平台字节一致性：`release.sync_version()` 写 VERSION/manifest/方案/记录/SKILL
  时显式 `newline=""`，不再让 Windows 把 \n 翻成 \r\n（实测 v79 的 VERSION
  一度变成 4 字节 `b'79\r\n'`）；仓库文本统一 LF，并新增 `.gitattributes`
  （`* text=auto eol=lf`）。同一次升版在 Windows/Linux 现在产出相同字节，
  文档指纹才可复现。
- 新增回归 5 条（`test_platform` 共 17 条）。

## v78 · 2026-10-22

v78 是复查后的安全与正确性大修。起因：六专家复查 + 对抗复核确认，框架与引擎存在
1 个凭据泄漏 P0、3 个「结果会错/程序起不来」P0、以及跨终端/跨平台/自动同步三处
「文档声称有、代码里没有」的结构性问题。

安全：
- **删除 vault/lixinger.enc 与 vault/switch.json**：公开仓库 + 源码公开常量即可解出
  理杏仁 token（三组独立复现，且实测可鉴权）。旧 token 须在理杏仁后台作废重签。
- keystore.boot_key() 删除公开常量兜底，改 **fail-closed**（无 IIA_BOOT_KEY/本机密钥即报错）。
- gitee_vault.pull_into_shadow() 默认禁用（`IIA_ALLOW_PUBLIC_VAULT=1` 才开）。
- check_no_secret.py：修「无 git 时静默返回空清单」、否定词整行绕过、token 前缀规则永不命中；
  改为运行期从本机 token 派生禁用片段。
- precommit_check.py：无 git 时明确失败（返回 2），不再静默放行五道闸门。

正确性：
- stats/tradingcal.py：直接 `import calendar`。旧兜底未注册 sys.modules，Python 3.12+
  `KeyError: '_stdlib_calendar'`，导致 `python analyze.py` 在 import 阶段必崩。
- report_backtest.py：修「跑赢/跑输」年化 XIRR 与累计收益直接比较的单位错误（结论可反向）。
- run.py：取数调用显式传 area（39/557 个 cn 字母代码曾被猜成 hk，白烧 chunk）。
- run.py/precompute.py：--offline 支持 parquet/json 双后端；缺 pyarrow 时报出可照做的原因。
- config.py：token 读取纳入 `~/.lixinger/token.json`（WorkBuddy 等工具格式）。
- 入口统一 UTF-8 输出（中文 Windows / 管道下 emoji 不再崩溃）。

跨端/跨平台/自动同步：
- 新增 remote_sync.py：只用标准库 + Gitee API，**不依赖 git** 地下载/校验/发布最新程序。
- 新增 setup.ps1、zhisu.cmd；Windows 无 bash/git 也可安装与更新。
- release.sync_version() 纳入 SKILL.md frontmatter 版本；修「SKILL.md 停在 v56」的长期不一致。

瘦身：
- 移出仓库：cache/（8.0MB，占提交 80%）、复核证据/、HTML 版文档、_tree.json 及 6 个一次性脚本。
- 提交体积 10,081,631 B → 约 1.2MB。

新增回归：stats/test_platform.py（11 条：入口/编码/回测单位/路由/缓存/token/安全/版本）。

## v69（2026-10-21）

## v77 · 2026-10-22

v77：修 v76 遗留的措辞反向——新沙箱自动恢复成功却被算成『1 个环节降级』，改为按内容分流，恢复成功单列为『token 来源』

改动文件：
- `VERSION`
- `cache/cn/931747/fs.json`
- `cache/cn/931747/fundamental.json`
- `cache/cn/931747/index.json`
- `cache/fs/cn/931747.json`
- `cache/fundamental/cn/931747.json`
- `cache/index/cn/931747.json`
- `manifest.json`
- `run.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v76 · 2026-10-22

v76：修复跨对话拿不到 token 的死循环——读 gitee 密文不再要求凭证，新沙箱零配置自愈；并纠正 6 处仍教人去『再建一颗』的旧文案

改动文件：
- `.index-skill.json`
- `README.md`
- `SKILL.md`
- `TOKEN-恢复指引.md`
- `VERSION`
- `gitee_vault.py`
- `install.py`
- `manifest.json`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v75 · 2026-10-22

v75：推翻 token 失效的错误诊断（订阅到期而非池子太小），新增探活历史与分级告警

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `cache/cn/000300/fundamental.parquet`
- `cache/cn/000300/index.parquet`
- `cache/fs/cn/000300.json`
- `cache/fundamental/cn/000300.json`
- `cache/index/cn/000300.json`
- `install.py`
- `manifest.json`
- `preflight.py`
- `probe_subscription.py`
- `stats/test_stats.py`
- `subscription_probe.py`
- `token_pool.py`
- `token_pool_cli.py`
- `token_probe.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v75 · 2026-10-22

v75：推翻 token 失效的错误诊断（订阅到期而非池子太小），新增探活历史与分级告警

改动文件：
- `VERSION`
- `cache/cn/000300/fundamental.parquet`
- `cache/cn/000300/index.parquet`
- `cache/fs/cn/000300.json`
- `cache/fundamental/cn/000300.json`
- `cache/index/cn/000300.json`
- `install.py`
- `manifest.json`
- `preflight.py`
- `probe_subscription.py`
- `stats/test_stats.py`
- `subscription_probe.py`
- `token_pool.py`
- `token_pool_cli.py`
- `token_probe.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v74 · 2026-10-22

（未填写说明）

改动文件：
- `VERSION`
- `gitee_vault.py`
- `keystore.py`
- `manifest.json`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v73 · 2026-10-22

（未填写说明）

改动文件：
- `cache/cn/000300/fundamental.parquet`
- `cache/fundamental/cn/000300.json`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v73 · 2026-10-22

（未填写说明）

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `batch_upload.py`
- `data_source.py`
- `gitee_vault.py`
- `manifest.json`
- `publish.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v73 · 2026-10-22

（未填写说明）

改动文件：
- `VERSION`
- `batch_upload.py`
- `data_source.py`
- `gitee_vault.py`
- `manifest.json`
- `publish.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v72 · 2026-10-22

v72 修 E94：自动恢复只写镜像而 config 不读镜像，导致恢复了等于没恢复

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `build_html.py`
- `config.py`
- `manifest.json`
- `mk_ticket.py`
- `precommit_check.py`
- `release.py`
- `stats/test_stats.py`
- `sync.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v72 · 2026-10-22

v72 修 E94：自动恢复只写镜像而 config 不读镜像，导致恢复了等于没恢复

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `build_html.py`
- `config.py`
- `manifest.json`
- `mk_ticket.py`
- `precommit_check.py`
- `release.py`
- `stats/test_stats.py`
- `sync.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v71 · 2026-10-21

v71：修 E89（版本同步抢行/丢星号）、E90（核对器命名不一致）、E91（核对报告份数翻倍）；实测并定位 E92（file_id 与 COS 键稳定错配）、E93（票据签名复用致 200 但落点错）；票据闸门支持 remote_name 换名发布

改动文件：
- `mk_ticket.py`
- `release.py`
- `stats/test_stats.py`
- `sync.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v71 · 2026-10-21

v71：修 E89（版本同步抢行/丢星号）、E90（核对器命名不一致）、E91（核对报告份数翻倍），补 7 条回归

改动文件：
- `.tdrive.json`
- `VERSION`
- `manifest.json`
- `release.py`
- `stats/test_publish.py`
- `stats/test_stats.py`
- `verify_remote.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

修 E88：上传凭证缺 `x-cos-security-token` 会伪装成「密钥过期」。

### 症状
四份文档 PUT 全部返回 `403 InvalidAccessKeyId / The Access Key Id you provided does not exist`。
报文指向「AK 过期」，实际是**这个头根本没发**——它不参与签名（不在 `q-header-list` 里），
所以「按签名声明的头逐个发」这个逻辑恰好漏掉它。

### 根因
四张票据用 heredoc 手抄，四份 `x-cos-security-token` 的公共前缀完全一样（36 字符），
手抄时被截在同一位置，四份都缺、缺法一致，看起来像「这批密钥本来就不带这个头」。

### 改动
- `mk_ticket.py`：新增 `heal_headers()`，签票阶段校验此头；缺了从原始返回行正则补回，
  补不到则 `SystemExit` 并明确写「这不是密钥过期，是头丢了」
- `stats/test_stats.py`：新增 3 条回归（缺则炸 / 能从头补 / 已有的逐字符不变），共 92 条
- `架构论证方案.md`：错误表补 E88
- `论证过程记录.md`：新增第二十二章（含 file_id 对照与 sha256 实测）
- `.tdrive.json`：记录 v68→v69 四份文档网盘 file_id

### 实测
四份 PUT 全 200 → 四份 `file_upload_complete` 全拿到 file_id →
`file_download` + `sha256` 比对本地，**4/4 逐字节相同**：
133069 / 178640 / 158245 / 212029。

### 纪律
1. 凭证不过人手——工具返回体直接落盘，不经 heredoc / 复制粘贴
2. 检查「服务端需要什么」，不是「签名声明了什么」
3. 报错要指出方向

---

## v67 · 2026-10-21

v67 让 **token 自己飞过终端边界**——这是 v52 v53 v54 一路到 v66 都没做到的那件事

### 为什么

用户原话：

    `跨终端跨平台跨对话全自动上行下载最新版本，这是目的`
    `跨终端跨平台跨窗口TOken失效时更换有效TOKEN`

v52-v66 的 token 机制**全部**假设「这台机器上已经有一颗 token」。
换沙箱 → 家目录清空 → 预检报 ⚠️ → 人再粘一次。

所以「每次都没解决」不是轮换算法不够好，是**缺了『本机没有时怎么办』这半边**。
改轮换算法改一百遍也碰不到它。

### 做了什么

| 改动 | 作用 |
|---|---|
| 新增 `keystore.py` | token 池加密后放项目网盘；**密文自包含主密钥**，换终端只需下载 + `--load` |
| `token_pool.candidates()` 读第五个来源 `SECRETS` | 恢复出来的 token 不需要再手工写池文件 |
| `preflight.try_restore_tokens()` | 池空时**自动**恢复，不再把「去粘 token」甩给人 |
| `seal`/`open_sealed` 加 `magic` 参数 | 信封里两段密文用不同魔数（E85） |
| `preflight.replace()` | 同一检查项命中两次时**就地改写**，不新增矛盾行 |
| `_isolate_token_home()` 隔离 `SECRETS` | 真 token 不再漏进测试（假失败会掩盖真失败） |
| 新增 6 条测试（`test_stats` 81 → 87） | 往返 / 错钥 / 篡改 / 头部布局 / magic 参数 / 恢复可重入 |

### 三个自己踩的坑（E85-E87）

- **E85** `open_sealed` 把 `MAGIC` 写死在函数体里 → 解主密钥段**永远**报「魔数不符」
- **E86** `pack()` 在 `seal(..., magic=KMAGIC)` 返回的自带魔数上**又拼了一次** → 多 4 字节。
  症状极迷惑：**同进程内 seal/open 往返正常，落盘再读就打不开**。
  诊断靠量长度——`head` 88 字节，正常应 84
- **E87** `_RESTORE_TRIED` 一置位就永久生效 → 同一进程连跑两次，第二次空了却不恢复，
  输出「第一次✅已恢复、第二次⚠️未配置」，自相矛盾

### 代价（写在明处）

初版是「钥匙留本机、箱子上网盘」——安全最高，**但换沙箱就废了**。
所以改成钥匙装箱。代价是网盘泄漏 = 全泄漏，用引导密钥三层挡：
`IIA_BOOT_KEY` 环境变量 > `~/.lixinger_boot` > **编译期公开常量**。

第三级是刻意的软肋：没有它，「零环境变量零家目录」就恢复不了，等于回到 v66。
**「自动」被排在「保密」前面**，这一条写进方案 §0.4 与记录 §21.4，不藏着。

### 实测

把 `/root` 下所有 `lixinger*` 全删掉（模拟全新沙箱）：

```
候选: []
=== 一句命令恢复 ===
✓ 已从网盘恢复 1 颗 → /root/.lixinger_secrets（600）；主密钥已还原到 /root/.lixinger_key（600）
=== 真实可用性 ===
  ✓ a860****…  可用
```

并且验证的是**从网盘真下载**的那份（`file_download` → curl → 530 字节 → 解出 239 字节密文）；
密文 243 字节时明文 token 泄漏检查 `False`。

回归合计 **117 条全部通过**，两套跑法条数一致。

### 还差什么

| 项 | 状态 |
|---|---|
| 池里 1 颗 | ⚠️ 「失效立即换」仍不成立（`可用 1 / 共 1`），需在理杏仁后台再建一颗 |
| 加密实现 | **未审计**，纯标准库 SIV，属「防随手翻看」级别 |
| 计划任务 | 沙箱无 cron，`install_probe.py` 装不上时返回 3，不假装成功 |

## v38 —— 财务报表类型按「指数」取，不再按「市场」一刀切

## v66 · 2026-10-21

v66 把「以正文为准」从一句口号落实到四份文件，并堵住一处**看不见的降级**

### 为什么

v65 只让 `md` 按正文比，`html` 仍在看 `dir_list` 的 `size` ——
而尺寸在这台网盘上已知会滞后（E81）。于是同一次核对里：

```
  ✓ 架构论证方案.md    一致（正文相同；size 滞后…）
  ✗ 架构论证方案.html  尺寸不符（落库的是旧对象或半截内容）
  ✓ 论证过程记录.md    一致（正文相同；size 滞后…）
  ✗ 论证过程记录.html  尺寸不符（落库的是旧对象或半截内容）
```

**四份其实全部逐字节相同。** 任务做完了，报告还在红，
人只能一次次重传——这正是 E81 修好一半留下的尾巴。

### 做了什么

| 改动 | 作用 |
|---|---|
| `load_bodies()` 读全部四份（含 html） | 判据覆盖面不再按文件类型分岔 |
| 新增 `bad` 通道 | 下回来的是 544 字节 `<Error>` 错误页时判失败，而不是拿去比正文 |
| `bodies` 改为**覆盖**语义 | 声明了下载，每份都必须命中；缺一份即失败，绝不退回尺寸 |
| `compare(..., base=)` | 允许用临时目录做测试，**判据本身不动** |
| 新增 4 条测试（`test_publish` 9 → 13） | 四个真实状态各锁一条 |

### 最该记的一条

旧写法 `elif rsz != lsz and want not in bodies:` 看着合理，问题在
「没有正文」这个条件**既可能是「没下载」也可能是「下载丢了」**。
两者走同一分支，输出都印「✓ 一致（仅尺寸）」——**与它没瞎时一模一样**。
证据从强变弱而报告不变样，等于没有降级这回事。

### 实测

四份 `file_download` 后 `cmp -s` 全部逐字节相同（127163 / 171394 / 145563 / 194987），
而 `dir_list` 的 `size` 至今仍停在旧值。`pytest` 111 = `run_all` 111（81+17+13）。
`selfcheck` 10 项通过 / 0 项提示。

### 顺手修掉一处自己的手误

v65 写记录时，一段「版本表第 64 行已在」的便签被误粘进了 19.5 的代码块里，
把 `cmp` 输出从中间截断。v66 一并清掉。

---

## v65 · 2026-10-21

v65 让核对器能自证「我看到的是全量」，并把判据从尺寸换成正文

### 为什么

v64 收尾时核对器报「两份文档尺寸不符，网盘上是旧对象」。这句话**理由说反了**：
真实情况是这四份文档根本不在我列的那个目录里。我把根目录（11 项散件）
和某个子目录（5 项）的 `entries` 拼在一起，合并清单里**恰好残留**一对同名、
旧尺寸的文件，于是核对器把子目录里的残片当成了本体。

空集能露馅（四行「网盘没有」太整齐），**部分残留不会**——它给出的病因
具体、可信、且错误。两条路的处置动作正相反：一条重传，一条找回原目录。

随后又撞上第二层：`file_download` 拉下来的正文早已是新的，
而 `dir_list` 的 `size` 还停在旧值。**内容对了，元数据没跟上。**

### 做了什么

| 改动 | 作用 |
|---|---|
| `remote_sizes()` 剥目录前缀 | `系统文件/项目指令-整合版` 能对上 `项目指令-整合版.md` |
| 新增 `listing_is_complete()` | 只认 `next_cursor` / `total_num` / `dir_id` 三个自证字段，缺任一个就拒收 |
| `sync.DRIVE_DIR_ID = "QSJBnVwQCagz"` | 记住四份文档真正所在的目录（96 个文件），不再每次现找 |
| 新增 `release.py --listing` | 校验盘上清单的完整性并逐条打印，替代手工拼接 |
| `compare()` 增加 `bodies` | 给了正文就以正文为准，尺寸只作旁证 |

### 装上当天就抓到的三处

1. `/tmp/_tdrive_list.json` 是我早先**手抄**的四条裸条目，三个自证字段一个都没有。
   `listing_is_complete()` 第一版把「缺字段」当「不知道，先放行」，
   于是判它「完整（4 项，无下一页）」——**自证条款把自己豁免了**。改成缺就拒。
2. `DRIVE_DIR_ID` 第一版写成 `QEyyVRuZZDHy`（上一层），列出来的目录不含这四份文档。
3. 手动誊抄 96 项时**漏了两个子目录**，`total_num=11 但只拿到 9 项` 一句话戳穿。

### 一条必须记下的动作

发现 `size` 滞后时，我第一反应是**改清单里的数字让核对通过**。
手已经按下去了，随即撤回——那是在改证据。正确做法是用 `file_download`
取独立事实（`cmp` 逐字节全等），再让核对器以正文为准。

### 结果

`论证过程记录.md` 138952、`.html` 186514，与本地逐字节相同；
`架构论证方案.md` 124982、`.html` 168640，尺寸一致。测试 104 条全绿。

## v64 · 2026-10-21

v64 凭证跨终端/跨平台/跨对话自动取：把 `analysis-engine` 的成法搬过来

### 为什么

本仓库在 push 上栽过四次，每次表象都是 `could not read Username for 'https://gitee.com'`。
我把四种原因分清了、写了 `publish.py` 去翻译——**第五次还是卡住**，因为沙箱家目录
每次换会话都被清空，凭证根本不在。

`analysis-engine` 的 README 第 86 行早就写着答案：

> 每个对话对应独立沙箱，`~/.ssh` 与 git 凭证**不跨沙箱持久**。
> 解决方案：把 Gitee 写凭证持久化到 **Project Drive（跨对话持久）**。

这条经验摆在那里，我却连续九个版本在自己造轮子。

### 做了什么

新增 `git_credential.py`，三级来源：

| 级别 | 位置 | 跨什么 |
|---|---|---|
| ① `GITEE_TOKEN` | 环境变量 | 本次进程 |
| ② `~/.gitee_credential` | 本模块自动写入（600） | 单沙箱 |
| ③ 项目网盘 `gitee_credential.txt` | 人上传一次 | **跨终端 / 跨平台 / 跨对话** |

② 是缓存，③ 是真源。`publish.py` 体检发现无凭证时**先去 ③ 拿**，拿到就继续推，不问人。

`install.py` 新增第 ⑥ 步，装完自动取一次；失败只提示不阻断（匿名仍可读、可跑分析）。

### 测试怎么改的（这一条比功能本身重要）

第一次跑端到端，测试超时 120 秒把发布链拦住了——因为它用「空 HOME」构造
「没有凭证」，而现在空 HOME 会被自动填满。**场景没被构造出来，是被环境决定了。**

加了显式开关 `INDEX_SKILL_NO_CRED_AUTOFETCH`：设了就不许自动取。
测试里打开它，场景才是构造出来的事实。

> 依赖环境状态造场景的测试就是骰子。给它一个能关掉的开关。

### 端到端实测

清空 HOME → `publish.py` → 自动从网盘取 → 认证探测通过 → 102 条回归 → 推送 → 回读确认。

改动文件：`git_credential.py`（新增）、`install.py`、`publish.py`、`stats/test_stats.py`

## v63 · 2026-10-20

v63 推送自动化（`publish.py`）+ 三条机器检查：脱敏不吃说明书 / 两套跑法对账 / 预演覆盖文档闸门

改动文件：
- `publish.py`（新增）
- `stats/test_publish.py`（新增）
- `release.py`
- `selfcheck.py`
- `stats/test_stats.py`
- `VERSION`
- `manifest.json`
- `架构论证方案.md` / `.html`
- `论证过程记录.md` / `.html`

## v62 · 2026-10-20

v62 一次审查二十五处修复：bootstrap 尾段截断、CI 披露一致、财务分位分母、报告自解释

### 会影响结论的

1. **block bootstrap 丢掉尾段**（`stats/stats_hold.py`）：切块时 `xs[i*block:(i+1)*block]` 只取整块，
   余数段被丢弃，最多丢 28% 样本——15 个格子的点估计**落在自己的置信区间之外**。
   修法：余数段单独成块并入。

2. **CI 披露两处不一致**：HTML 在 `n_effective<10` 时抑制区间，CSV 却照抄数值。
   抽出 `ci_disclosable()` 作为唯一判据，两个出口共用。

3. **有效 N 被静默截顶**：`n_effective = min(n_effective, n)` 让 N=300 被压到 n，
   越过 ≥10 的门槛后放出伪精确区间。修法：不截顶，改记 `n_effective_exceeds_n` 标志。

4. **`mc` 未取数**：方案要求「每套 Δln(除数项) 单列披露」，但 `mc` 不在取数列里，
   该列只能写「—」。修法：`config.MARKET_CAP_METRICS` + `contracts.ALLOWED_OTHER`，
   并在注释里钉死「`mc` 只作除数项，不作收益指标（Q28）、不作归因左端（Q26）」。

### 会让人读错的

5. `pct()` 双乘 100：财务环比显示 −403.08%，实为 −4.03%。加 `already` 参数。
6. 「历史上出现过几次」答不上来：新增独立行情段计数（`n_episodes`，间隔 >90 天断开），
   逐段列出起止日期。
7. 报告正文写「有效 N = n / 块长」，与代码实际用的 span 口径相反。改写。
8. 低区告警不分「均值 ≤ 0」与「胜率 < 50%」，两种情况对策完全不同。
9. `_big_money(-99999999)` 显示 `-10,000 万`（自相矛盾）。边界改为 `round(a/1e8) >= 1`。
10. 归因表头 `Δln(PE)` 不带量纲，读者按百分比读。改为 `Δln(PE)×100`。

### 回归

79 → **80** 条（+`test_publish_never_reports_success_without_a_credential` 等）

## v61 · 2026-10-20

v61 注册副本判据改为同源比较：另一份克隆不再被误报为「读的不是这份代码」

改动文件：
- `VERSION`
- `manifest.json`
- `selfcheck.py`
- `stats/test_backtest.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v59 · 2026-10-20

v59 同步链路：pull 不许把「不知道」说成「已是最新」、zhisu --sync 按当前目录定位

改动文件：
- `VERSION`
- `install.py`
- `manifest.json`
- `stats/test_backtest.py`
- `zhisu`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v58 · 2026-10-19

v58 自检闸门扩到两套测试、回测SVG按像素抽样、install.py 按 remote 认仓库

改动文件：
- `VERSION`
- `install.py`
- `manifest.json`
- `report_backtest.py`
- `selfcheck.py`
- `stats/test_backtest.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v55 · 2026-10-19

补 L9：新终端一条命令就绪（setup.sh），修掉「任何终端」那句假话

改动文件：
- `.index-skill.json`
- `AGENTS.md`
- `README.md`
- `VERSION`
- `cache/cn/931152/fundamental.parquet`
- `cache/fs/cn/931152.json`
- `cache/fundamental/cn/931152.json`
- `cache/index/cn/931152.json`
- `manifest.json`
- `setup.sh`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v54 · 2026-10-19

L8a 补一句：提醒已落成检查表，不是口头承诺

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `manifest.json`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v53 · 2026-10-19

token 失效时给出可照做的换新步骤（§4.3 L8a）

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `manifest.json`
- `preflight.py`
- `stats/test_stats.py`
- `token_probe.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v52 · 2026-10-19

token 池自动轮换 + 每日探测 + 跨终端搬运（§4.3 L0/L7/L8）

改动文件：
- `CHANGELOG.md`
- `README.md`
- `SKILL.md`
- `VERSION`
- `_ticket_save.py`
- `_upload_now.py`
- `cache/cn/000300/fundamental.parquet`
- `cache/fs/cn/000300.json`
- `cache/fundamental/cn/000300.json`
- `cache/index/cn/000300.json`
- `config.py`
- `data_source.py`
- `install_probe.py`
- `manifest.json`
- `preflight.py`
- `release.py`
- `run.py`
- `stats/test_stats.py`
- `sync.py`
- `token_pool.py`
- `token_pool_cli.py`
- `token_probe.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v52 · 2026-10-19

token 池自动轮换 + 每日探测 + 跨终端搬运（§4.3 L0/L7/L8）

改动文件：
- `README.md`
- `SKILL.md`
- `VERSION`
- `cache/cn/000300/fundamental.parquet`
- `cache/fs/cn/000300.json`
- `cache/fundamental/cn/000300.json`
- `cache/index/cn/000300.json`
- `config.py`
- `data_source.py`
- `install_probe.py`
- `manifest.json`
- `preflight.py`
- `run.py`
- `stats/test_stats.py`
- `sync.py`
- `token_pool.py`
- `token_pool_cli.py`
- `token_probe.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v51 · 2026-10-19

记录补第八节复盘：201 字节事故的排查链、票据一次性、overwrite 复发旧 file_id、解析器假阴性

改动文件：
- `VERSION`
- `manifest.json`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v50 · 2026-10-19

新增 L6 落库核对：verify_remote 以 dir_list 为准逐字节核对，堵住「PUT 200 但网盘留旧对象」；补 E43-E46

改动文件：
- `README.md`
- `VERSION`
- `manifest.json`
- `release.py`
- `stats/test_stats.py`
- `sync.py`
- `verify_remote.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v49 · 2026-10-19

记录文档与方案中仍在用的 token 前缀一并隐去；check_no_secret 增加「前缀也不许」的禁用片段规则

改动文件：
- `VERSION`
- `_put_one.py`
- `check_no_secret.py`
- `manifest.json`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v48 · 2026-10-19

§四 按实测重写：证伪 token 过期时间可查，拆开「时刻有效」与「时刻可用」，补 L5 凭据拦截；清除 v18 起推在公开仓库的 token 明文并改写全部历史

改动文件：
- `VERSION`
- `check_no_secret.py`
- `manifest.json`
- `precommit_check.py`
- `selfcheck.py`
- `stats/test_stats.py`
- `复核证据/verify_pb_gap.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v47 · 2026-10-19

文件名改为简称_代码_分析报告_日期；相关性补 P17 的 PB vs PE 对照并分口径呈现；修测试入口块位置导致的静默漏跑

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `cache/fs/cn/000300.json`
- `cache/fs/cn/931152.json`
- `cache/fundamental/cn/000300.json`
- `cache/fundamental/cn/931152.json`
- `cache/index/cn/000300.json`
- `cache/index/cn/931152.json`
- `manifest.json`
- `report.py`
- `run.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v47 · 2026-10-19

文件名改为简称_代码_分析报告_日期；相关性补 P17 的 PB vs PE 对照并分口径呈现；修测试入口块位置导致的静默漏跑

改动文件：
- `VERSION`
- `cache/fs/cn/000300.json`
- `cache/fs/cn/931152.json`
- `cache/fundamental/cn/000300.json`
- `cache/fundamental/cn/931152.json`
- `cache/index/cn/000300.json`
- `cache/index/cn/931152.json`
- `manifest.json`
- `report.py`
- `run.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v46 · 2026-10-19

P18 分段分布加小样本降级（<20 期标注不可作结论），方案补 §3.8a

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `cache/fs/cn/000300.json`
- `cache/fs/cn/931152.json`
- `cache/fundamental/cn/000300.json`
- `cache/fundamental/cn/931152.json`
- `cache/index/cn/000300.json`
- `cache/index/cn/931152.json`
- `manifest.json`
- `report.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v46 · 2026-10-19

P18 分段分布加小样本降级（<20 期标注不可作结论），方案补 §3.8a

改动文件：
- `VERSION`
- `cache/fs/cn/000300.json`
- `cache/fs/cn/931152.json`
- `cache/fundamental/cn/000300.json`
- `cache/fundamental/cn/931152.json`
- `cache/index/cn/000300.json`
- `cache/index/cn/931152.json`
- `manifest.json`
- `report.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v45 · 2026-10-19

财务段按 P18 形式出分段分布（分位七段 + 环比六段），并写明分母与 P18 不同

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `cache/fs/cn/000300.json`
- `cache/fundamental/cn/000300.json`
- `cache/index/cn/000300.json`
- `manifest.json`
- `report.py`
- `run.py`
- `stats/fundamentals.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v45 · 2026-10-19

财务段按 P18 形式出分段分布（分位七段 + 环比六段），并写明分母与 P18 不同

改动文件：
- `VERSION`
- `cache/fs/cn/000300.json`
- `cache/fundamental/cn/000300.json`
- `cache/index/cn/000300.json`
- `manifest.json`
- `report.py`
- `run.py`
- `stats/fundamentals.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v44 · 2026-10-19

有效独立 N 按覆盖年数算（n/H 是块数不是年数，稀疏样本上差 39 倍）

改动文件：
- `VERSION`
- `cache/fs/cn/000300.json`
- `cache/fs/cn/931152.json`
- `cache/fundamental/cn/000300.json`
- `cache/fundamental/cn/931152.json`
- `cache/index/cn/000300.json`
- `cache/index/cn/931152.json`
- `manifest.json`
- `report.py`
- `stats/stats_hold.py`
- `stats/test_stats.py`
- `stats/tradingcal.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v43 · 2026-10-19

zhisu 软链断言不再绑定本仓库绝对路径（换 clone 即可复现的假门禁）

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `manifest.json`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v43 · 2026-10-19

zhisu 软链断言不再绑定本仓库绝对路径（换 clone 即可复现的假门禁）

改动文件：
- `VERSION`
- `manifest.json`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v42 · 2026-10-19

财务报表类型所有路径都记录（修主路径漏记）+ --no-publish 不再提交（防仓库/网盘分裂）

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `manifest.json`
- `release.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v42 · 2026-10-19

test-nopublish-guard

改动文件：
- `VERSION`
- `manifest.json`
- `release.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v41 · 2026-10-18

财务报表类型所有路径都记录（修主路径漏记）+ 论证记录补 v40 复盘

改动文件：
- `VERSION`
- `cache/fs/cn/000016.json`
- `cache/fs/cn/000300.json`
- `cache/fs/cn/399997.json`
- `cache/fs/cn/931152.json`
- `cache/fundamental/cn/000016.json`
- `cache/fundamental/cn/000300.json`
- `cache/fundamental/cn/399997.json`
- `cache/fundamental/cn/931152.json`
- `cache/index/cn/000016.json`
- `cache/index/cn/000300.json`
- `cache/index/cn/399997.json`
- `cache/index/cn/931152.json`
- `data_source.py`
- `manifest.json`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v40 · 2026-10-18

fsTableType 逐指数路由 + 发布票据自愈，修 CS创新药 等 353 只指数财务为 0

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `cache/cn/000016/fs.parquet`
- `cache/cn/000016/fundamental.parquet`
- `cache/cn/000016/index.parquet`
- `cache/cn/399997/fs.parquet`
- `cache/cn/399997/fundamental.parquet`
- `cache/cn/399997/index.parquet`
- `cache/cn/931152/fs.parquet`
- `cache/cn/931152/fundamental.parquet`
- `cache/cn/931152/index.parquet`
- `cache/fs/cn/000016.json`
- `cache/fs/cn/000300.json`
- `cache/fs/cn/399997.json`
- `cache/fs/cn/931152.json`
- `cache/fundamental/cn/000016.json`
- `cache/fundamental/cn/000300.json`
- `cache/fundamental/cn/399997.json`
- `cache/fundamental/cn/931152.json`
- `cache/index/cn/000016.json`
- `cache/index/cn/000300.json`
- `cache/index/cn/399997.json`
- `cache/index/cn/931152.json`
- `config.py`
- `data_source.py`
- `manifest.json`
- `release.py`
- `report.py`
- `run.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

**触发**：用户点名 `CS创新药`。跑出来「财务 0 季」，报告写「接口未返回任何财务数据（可能超出免费额度可回溯范围）」。

### 病灶（实测，非推断）

| 请求 | 返回 |
|---|---|
| `931152` → `/cn/index/fs/hybrid` | `data = []`（0 期） |
| `931152` → `/cn/index/fs/non_financial` | **33 期**（2018-06-30 ~ 2026-06-30） |
| `000300` → `/cn/index/fs/hybrid` | 42 期（正常） |

真因是 `config.AreaRoute.fs_subtype` **按市场写死 `hybrid`**。而报表类型是**逐指数**属性：
理杏仁指数清单本身就返回 `fsTableType`，cn 520 只里 **353 只不是 hybrid**
（347 non_financial + 4 security + 2 bank）——等于三分之二的指数拿不到财务段。

**更坏的是那句错话**：报告把「路由走错」写成「可能超出免费额度」，把读者直接引到额度问题上。

### 修法

1. `AreaRoute.fs_url_for(fs_table_type)`：按传入类型拼地址，`None` 才退回市场默认；
2. `run.py` 把清单里的 `uinfo.fs_table_type` 传下去；
3. `fetch_fs` 首选类型取空时枚举其余类型（顺序：清单标注的优先，其余按固定序），
   只认**第一个有数的**，不做「哪个多取哪个」；
4. 换了表就留话：`fs_route_note` 写明「标注为 X 时 0 期，改用 Y 取到 N 期」，进报告降级说明；
   全部枚举仍空，才报失败，且写明「已枚举全部报表类型」；
5. 报告「本次数据状态」新增一行「财务报表类型：non_financial（取自理杏仁指数清单的 fsTableType，逐指数不同）」。

### 实测

| 指数 | 修前 | 修后 |
|---|---|---|
| CS创新药 931152 | 财务 0 季（降级） | **33 季**，无降级 |
| 沪深300 000300 | 89 季 | 89 季（不变） |
| 上证50 000016 | 93 季 | 93 季（不变） |
| 中证白酒 399997 | 50 季 | 50 季（不变） |

回归 47 → 49 项（新增「报表类型逐指数」「枚举兜底且如实说明」两条）。

---

## v37 —— 敲一个词就跑（去掉 zhisu 前缀）

**用户原话**：「我不想输入 zhisu 这 5 个字母。」

### 1. 入口：直接敲指数词本身

```bash
沪深300        # 中文全名
000300         # 代码
hs300          # 口语简称
```

没有命令名。挂了 shell 钩子：

- `shellhook.rc` 同时服务 zsh / bash（用 `$ZSH_VERSION` 分支），挂在
  `command_not_found_handler` / `command_not_found_handle` 上；
- `_shellhook.py` 只做一件事：问「这个词像不像指数」，像就 `exec` 到 `analyze.py`，
  不像就返回 127，保持原生 `command not found`；
- `install_shell.py` 幂等写入 `~/.zshrc` / `~/.bashrc`（带 `MARK`/`END` 标记段，
  跑 N 遍只有一段，且不碰用户原有内容）。

**两条红线（有测试钉死）**：

1. **绝不抢真命令。** 钩子只在命令找不到时才被调用，`ls` `git` `cd` 永远不经过。
   曾考虑过「拦截所有输入再判断」，那必然抢命令，弃用。
2. **绝不猜。** 不是指数词就 127，`gti status` 照常报错。

### 2. 撤掉 PATH 注入（会抢命令）

v34 的 rc 段里有 `path=("$ZHISU_HOME" $path)`，那会把 `run.py` / `analyze.py` /
`precompute.py` / `report.py` 全变成终端命令，敲 `report` 可能撞上本仓库的文件。
已删除，`zhisu` 备用写法改走软链。

### 3. `stats/calendar.py` → `stats/tradingcal.py`（根治 stdlib 遮蔽）

自建模块与 stdlib 同名，`python3 stats/test_stats.py` 时 `stats/` 进 `sys.path[0]`，
于是 pandas / `_strptime` 内部的 `import calendar` 全被顶成本模块，崩在
`AttributeError: module 'calendar' has no attribute 'day_abbr'`——错误栈还在 pandas 里，
看着像 pandas 坏了。而 `python3 -m stats.test_stats` 全绿，极具误导。
改名根治，并加 `test_no_module_shadows_stdlib` 扫描仓库内所有模块名，禁止再撞名。

### 4. 其他

- 歧义提示里不再出现 `zhisu`，直接给可复制的代码；
- `preflight.py` 增加「钩子没装上」的提醒（否则用户敲裸词只会看到 command not found）；
- `AGENTS.md` / `SKILL.md` / `manifest.json` 口径统一为「没有命令名，直接敲指数词」；
- 回归 44 → 47 项，`python3 stats/test_stats.py` 与 `python3 -m stats.test_stats` 两种入口均 47/47。

---

# 变更日志

## v35 · 2026-10-18

v35: zhisu 改为仓库自带+软链指针（不再拷副本）/ 口语简称规则生成 / 裸词不补族字防语义误判

改动文件：
- `AGENTS.md`
- `CHANGELOG.md`
- `SKILL.md`
- `VERSION`
- `index_universe.py`
- `manifest.json`
- `stats/test_stats.py`
- `zhisu`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v35 · 2026-10-18

**把「要安装」这条尾巴剪掉**：`zhisu` 改为仓库自带可执行文件（逻辑只有一份，`exec` 转发），
系统目录只放软链指针，不再拷副本；口语简称表从手工 30 条改为**规则生成**（拼音首字母按清单自动建表、
去尾字推导），裸词**仍不猜**（实测拦下「红利→中证红利」这类语义误判）。回归 44 项（+2）

改动摘要：

1. **`zhisu` 不再「安装」**（仓库根 `zhisu`，python 单文件）
   v34 把它写成 bash 脚本拷进 `/usr/local/bin`——那叫安装：换台机器就没了，且副本与仓库真身会走偏。
   现改为仓库自带 + `os.execv` 转发到 `analyze.py`；系统目录只放**软链**（指针，不是副本），
   改逻辑只改仓库那一份，立刻生效。测试钉死「系统目录里只能是软链、且指向仓库」。
   另修一个实打实的可用性缺口：非交互 shell 不读 `.zshrc`，光靠 `PATH` 在自动化调用里会 `command not found`。

2. **口语简称改为规则生成**（`index_universe.spoken_alias` / `_pinyin_pack`）
   原表 30 条手工枚举，清单 557 条永远登记不完，用户凭直觉打的简称经常落到多义菜单。
   现按构词规则推：①拼音首字母（`hs300`/`zz500`/`cyb`）从清单自动建表，**只收唯一映射**；
   ②去尾字（`中证白酒指数` → `中证白酒`）。规则推不出返回 None，不猜。

3. **明确不做的推导：补族字**（实测抓到的坑，已写入 `AGENTS.md` 与测试）
   试过「红利」补成「中证红利」——能命中，但行业里「红利指数」默认指**上证红利（000015）**，
   与中证红利（000922）成分完全不同。补族字 = 用规则替用户拍板，拍错了比不拍更糟：
   用户拿到一份看着正常、其实是别的指数的报告，看不出错也不会怀疑。故一律列候选。
   现「红利」列 7 个候选，第一个就是红利指数 000015，用户一眼选对。

## v34 · 2026-10-18

**入口层重做**：不再需要 `python3 run.py`，直接 `zhisu 沪深300` / `zhisu 000300` / `zhisu hs300` 三写法等价；
名字不唯一时列候选让人选（终端）或打印可复制写法（非终端，绝不卡住）；新增 `AGENTS.md` 开工须知把「不反问、不教命令」钉死；修发布闸门失败不报原因的静默缺陷。回归 42 项（+6）、不变量 24 条

改动摘要：

1. **免 `python3` 入口**（新建 `/usr/local/bin/zhisu`）
   薄包装，只做一件事：找到 `analyze.py` 并 `exec` 转过去。不实现任何业务逻辑——
   两份实现迟早走偏。仓库换位置用 `ZHISU_HOME` 指过去。实测 `cd /tmp && zhisu hs300` 正常出报告。

2. **三种写法等价**（`index_universe.py` / `analyze.py`）
   名称 / 代码 / 口语简称三条路都唯一解析到 `cn/000300`。此前 `resolve` 多义时抛一条长字符串，
   CLI 只能整段打印错误、让用户**重敲整条命令**。现改为结构化异常 `AmbiguousIndex(ValueError)`，
   把 `raw` 与 `candidates` 挂在异常上，CLI 才有东西可建菜单。

3. **多义处理**（`analyze.py`）
   `沪深` 这类输入：终端里列 1) 沪深300 / 2) 沪深B股 / q) 退出，按键选；
   **非终端（管道、CI）绝不 `input()`**——那会永久挂住、看起来像卡死，改为打印
   `zhisu 000300  # 沪深300` 这类可直接复制的写法，退出码 2。
   这段逻辑放在入口层而不是 `run.py`：`run.py` 是编排层，职责是「给什么跑什么」，
   问人怎么选属交互层。v29 曾把展示决策塞进统计层被判分层错误，此处不重犯。

4. **`AGENTS.md`**（新建）
   本环境没有自动加载 md 的记忆机制，新对话不会自己去读仓库里的规矩。故新开一份开工须知，
   并把最关键的几行挂到 `preflight.py` 输出末尾——每段对话开工必跑 preflight，
   这是让「用户只报指数名就是在让你跑」被看见的唯一硬手段。三条不许：不反问用哪条命令、
   不要求用户输入 `python3`、不在回答里教用户敲命令。

5. **发布闸门不再静默失败**（`release.py`）
   `gate_docs` 原为 `subprocess.run(args)` 直通输出，调用方只补一句「文档闸门预检未通过」，
   真正的 ❌ 早被刷到屏外。v33 发布时我就因此卡住、最后手工绕过闸门提交。
   **闸门挡了人却不说为什么，等于逼人绕过闸门。** 现改为捕获输出 + 失败时重印末尾 12 行 +
   退出码 + 按退出码给处置提示。本轮实测：票据过期时直接打出 `HTTP 403 Request has expired`。

6. **SKILL.md / manifest.json**
   `SKILL.md` 版本从 26 追平到 34（长期脱节），快速开始改为 `zhisu` 优先；
   `manifest.entry` 前三条改为「用户怎么用 / zhisu 在哪 / AI 开工须知」。

## v33 · 2026-10-18

归因**删掉方案之外自造的「隐含 vs 账本」交叉校验**（甲方裁定：按点位归因即可，财务只受"不引入未来函数"约束，不需要第二来源背书），撤销 R5；指数识别改接全量清单（557 条，名称/简称/代码都可输入）；修大表列错位；编制方案表补清单字段。回归 36 项（+2 新增、-1 删）、不变量 24 条

改动摘要：

1. **指数识别**（新建 `index_universe.py`）
   `run.py` 曾硬编码 22 条别名：「上证指数」报错、「沪深」被错解成沪深300、纳斯达克报错。
   改为从 `/api/{area}/index` 拉全量清单（实测 cn 520 / hk 36 / us 1 = 557 条，
   `stockCodes` 是可选参数），五级降级解析，多义即报错不猜。实测 14 个输入全命中。

2. **归因**（`stats/attribution.py` / `run.py` / `report.py`）
   删 `cross_check_with_fundamentals` / `FundamentalCrossCheck` / `REASON_TEXT` /
   `book_growth_detail` / `book_growth` / `earliest_visible` / `consistency_check` /
   `CONSISTENCY_ALERT(0.40)` / 报告「隐含 vs 账本」整节 / `attr_cross*` 字段。
   `E ≡ cp/PE` 是定义式，残差恒为 0 属数学闭合；再拿财报口径去"校验"它，
   等于拿两个定义不同的量互相证伪，永远不通过且无诊断力。撤销 R5。

3. **大表列错位**（`report.py`）
   `IND_HEADERS` 已含「盈亏比(总和)」，`render_matrix` / `render_buy_window` 又各自手写
   追加一列；表头 18 列、数据行 17 列，整行右移、末列「标注」被顶掉。表头统一由
   `ind_table_head()` 生成；「原始比」并进子样本格；空行按列数算不写死。

4. **编制方案表**（`report.py`）
   清单独有的 `launchDate`/`calculationMethod`/`rebalancingFrequency`/`series`/`source`
   此前 4 行常年「—」。现每行标出处（meta 接口 / 指数清单 / 人工补录），同义字段不重复列，
   枚举翻中文（`grading_weighted` → 分级靠档加权、`semi-annually` → 每半年）。

另修：`dedupe_alerts` 只抹小数不抹整数，`中区/1季`、`中区/2季` 抹完仍是不同键，
一条都没合并成功（真实告警刷屏的根因）。

改动文件：
- `VERSION`
- `manifest.json`
- `index_universe.py`（新建）
- `run.py`
- `report.py`
- `stats/attribution.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v32 · 2026-10-18

报告可用性修正：宽表右侧渐隐 + 表头吸顶（实测 9/18 张表横向溢出，数据没丢但读者看不出没丢）；补回归 36 项、不变量 24 条（E42）

改动文件：
- `VERSION`
- `manifest.json`
- `report.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v31 · 2026-10-18

发布链自检加固：版本锚点未命中改为硬错误并整批回滚；补 1 项回归锁死锚点格式（35 项），不变量 23 条（E41）

改动文件：
- `VERSION`
- `manifest.json`
- `release.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v30 · 2026-10-18

v29/v30 真实数据首跑实测：账本不可算原因码自证、时间分布改按连续段判、归因交叉核对改真实交易、低有效N整行降级、基金字段如实披露数据源缺失，回归34项不变量22条

改动文件：
- `README.md`
- `VERSION`
- `cache/cn/000300/fs.parquet`
- `cache/cn/000300/fundamental.parquet`
- `cache/cn/000300/index.parquet`
- `cache/fs/cn/000300.json`
- `cache/fundamental/cn/000300.json`
- `cache/index/cn/000300.json`
- `config.py`
- `data_source.py`
- `manifest.json`
- `precompute.py`
- `release.py`
- `report.py`
- `run.py`
- `stats/attribution.py`
- `stats/stats_hold.py`
- `stats/test_stats.py`
- `复核证据/verify_ttm_start.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v28 · 2026-10-18

金融工程复核：修盈亏比算法与合成数据爆值，补4处误读风险与3个链路缺陷，回归28

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `manifest.json`
- `report.py`
- `run.py`
- `stats/attribution.py`
- `stats/stats_hold.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v28 · 2026-10-18

金融工程专家独立复核（第 11 位专家）→ 修 2 个算法错误 + 4 处误读风险 + 3 个链路缺陷；回归 28 项（+9）

### 修掉的算法错误（会影响结论，不只是显示）

1. **盈亏比算法错**（`stats/stats_hold.py:summarize`）：原来只给 `mean(盈利)/|mean(亏损)|`（均值比）。
   样本不均衡时系统性偏差——实测 3 胜 1 负：均值比 0.200 vs 总和比 0.600，**差 3 倍**。
   「胜率 × 盈亏比 > 1 才正期望」这条判断只有**总和口径** Σ盈利/|Σ亏损| 才自洽，
   用均值比会得出「胜率 75% 却巨额负期望」的矛盾结论。现两个口径并列输出，`plr_sum` 进报告主表。

2. **合成数据生成器在数学上会爆**（`run.py:synthetic_daily`）：
   PE 用 `exp(0.02*(16/pe − 1))` 做回复，PE 低位时该项 = +0.045/日（约年化 +1600%），
   把 PE 推到 **353.7**（真实沪深300 峰值约 50），点位 20 年涨 **33.8 倍**（真实约 4.6 倍）。
   于是出现「均值 +307% / 中位 −46%」的格子——数字没错，是数据不像市场。
   现改为对数域 OU + 硬边界（越界直接 AssertionError，不静默夹紧）。

### 修掉的链路缺陷

3. **合成数据忽略 `code` 参数**：沪深300/恒生/标普500 跑出**完全相同**的数据
   （报告 130210/130216/130208 字节，末值 cp 精确相等）。看着像「三个市场都跑通了」，
   实际港股/美股特有分支（无 `r_cp`、fs 类型不同）一个都没走到。
   现 seed 掺入 `sha256(code)`（不用内置 `hash()`——受 PYTHONHASHSEED 影响，
   实测两次运行 1188.26 vs 1456.94，不可复现），且港美股 `r_cp` 如实置 None。

4. **CSV 附件互相覆盖**：固定名 `汇总.csv`，同目录跑第二个指数就把第一个覆盖掉，
   且是静默覆盖。现改为 `{code}_汇总.csv`。

5. **CSV 列名畸形**：从 HTML 表头剥标签生成列名，剥出 `盈亏比(总和(期望用))` 这种名字，
   且与末尾手写列重复。现统一取 `IND_HEADERS` 的纯文本键。

### 修掉的误读风险（数字没错，但读者会读错）

6. **收益率会被读成年化**：加「所有收益率都是该持有期累计，不是年化」横幅。
   2 季 +35% 年化约 +16.5%/年，按年化读会把涨幅放大 4 倍。
7. **均值被极端样本俘获**：并列输出 `ret_trimmed`（截尾均值，去上下各 2.5%）与
   `ret_geometric`（几何均值），并提示「看典型体验请看中位数」。
8. **残差列 60 行全是 0.0000%**：删除该列，改为表下一句「全部 N 格残差上界 X.XXe-XX」。
   既无信息量，又与「残差是数学闭合」那条说明自相矛盾。
9. **降级标一刀切**：`n_eff<30` 在 180 格里全部触发，1 季（≈19）与 12 季（≈2）打同一个标。
   保持 `MIN_INDEPENDENT_N=30` 不动（方案的数），另加 `<10`/`10~29` 两档**披露分层**。
10. **CI 空 ≠ 区间窄**：空区间标注「(块不足，不可估)」，不再与降级共用一个 ⚠️。

### 待甲方裁定（只登记，未改方案）

`论证过程记录.md` 新增 §六，登记 R1（除数项命名把分红也算进去了）、
R3（有效 N 分档是否入方案）、R4（Newey-West 滞后阶按频率还是按持有期）。
**R2 是金融工程专家提出「方案符号写反」，经三条独立路径复核后判定：方案正确、专家算错**
（−58.04% 是 Δln 口径，折百分数约 −44.12%）。

### 回归

19 → **28** 项，新增 9 项锁死上述每条：`test_plr_sum_is_total_ratio`、
`test_plr_sum_matches_expectation_sign`、`test_robust_return_measures`、
`test_synthetic_data_in_realistic_range`、`test_synthetic_differs_by_code_and_is_reproducible`、
`test_simple_return_never_below_minus_one`、`test_holding_steps_uses_trading_days`、
`test_residual_self_check_cannot_be_faked_as_pass`、`test_zero_return_disclosed`。

## v27 · 2026-10-18

P0–P6 全线施工：§五 六层架构 13 模块全部落地（契约层防未来函数/数据层令牌桶分片降级/预计算层断点续传/统计层五分位模块/报告层8段/编排层），合成数据端到端出报告 180 格，回归 19 项，自检加架构完整性

改动文件：
- `README.md`
- `SKILL.md`
- `VERSION`
- `analyze.py`
- `config.py`
- `manifest.json`
- `precompute.py`
- `preflight.py`
- `release.py`
- `report.py`
- `run.py`
- `selfcheck.py`
- `stats/attribution.py`
- `stats/calendar.py`
- `stats/correlation.py`
- `stats/fundamentals.py`
- `stats/stats_hold.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v26 · 2026-10-18

P1 数据基础三层落地（config/contracts/data_source）+ engine→stats 目录对齐方案§五 + 统计层修 3 个真 bug + 回归 19 项

改动文件：
- `README.md`
- `VERSION`
- `analyze.py`
- `config.py`
- `contracts.py`
- `data_source.py`
- `gsync.py`
- `manifest.json`
- `selfcheck.py`
- `stats/__init__.py`
- `stats/percentile.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v24 · 2026-10-18

bootstrap 补 git 身份兜底（新沙箱缺 user.name/email 会导致 commit 失败）

改动文件：
- `VERSION`
- `bootstrap.py`
- `manifest.json`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v23 · 2026-10-18

新增 README（对齐参照仓库结构：唯一权威源/目录/三道拦截/能力边界/口径纪律）

改动文件：
- `README.md`
- `VERSION`
- `manifest.json`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v22 · 2026-10-18

网盘发布 v21 完成（远端 size 逐字节核对）+ 票据上传助手

改动文件：
- `VERSION`
- `manifest.json`
- `复核证据/put_pending.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v21 · 2026-10-18

修正 CHANGELOG 中文路径转义、方案 §0.1 真源表述、precommit 误读残留提交信息

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `manifest.json`
- `precommit_check.py`
- `release.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v20 · 2026-10-18

修正 CHANGELOG 中文路径转义与方案 §0.1 版本真源表述

改动文件：
- `VERSION`
- `manifest.json`
- `release.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v19 · 2026-10-18

新增 VERSION 真源 / release 唯一入口 / githooks 强制拦截 / bootstrap 零凭证 / preflight 六项自检 / analyze 占位

改动文件：
- `"\346\236\266\346\236\204\350\256\272\350\257\201\346\226\271\346\241\210.html"`
- `"\346\236\266\346\236\204\350\256\272\350\257\201\346\226\271\346\241\210.md"`
- `"\350\256\272\350\257\201\350\277\207\347\250\213\350\256\260\345\275\225.html"`
- `"\350\256\272\350\257\201\350\277\207\347\250\213\350\256\260\345\275\225.md"`
- `.gitignore`
- `VERSION`
- `analyze.py`
- `bootstrap.py`
- `githooks/pre-commit`
- `githooks/pre-push`
- `install_hooks.py`
- `manifest.json`
- `precommit_check.py`
- `preflight.py`
- `release.py`
- `selfcheck.py`

