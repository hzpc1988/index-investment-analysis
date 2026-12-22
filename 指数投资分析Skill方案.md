# 指数投资分析Skill方案

**版本 471**（2026-12-22）

> 本文是架构运行真源，只写系统如何组织与运行；业务定义、阈值、判定及验收只引用《指数投资分析口径规约：定义-判定-应用-验证》（`口径规约.md`）。

<!-- docs_current:runtime-facts:start -->
> **自动同步的运行事实**（由 `docs_current.py` 从现行代码读取，勿手改）
>
> - 业务口径唯一真源：`口径规约.md`（自动关联；本方案只写系统组织、实现与运行，不重复定义）。
> - 条件三窄窗：当前分位 `p` 单边半宽 `w=0.025`，即 2.5 个百分点；样本仍须在低区（上界 20%）。
> - ETF 规模门槛：严格大于 2.0 亿元。
> - 功能三买入区间：最新估值分位上下浮动 2.5 个百分点（分位点差，不是估值数值百分比）。
> - 合并报告：`reports_atlas/<YYYYMMDD>/估值分布与选指报告_<YYYY-MM-DD>.html`（两个页签）。
> - 选指报告：`reports_screen/<YYYYMMDD>/选指报告_<YYYY-MM-DD>.html`。
> - 估值分布报告：`reports_distribution/<YYYYMMDD>/估值分布_<YYYY-MM-DD>.html`。
> - 功能三报告：`reports/<指数简称>_<代码>[_合成数据]_分析报告_<YYYYMMDD>.html`，附汇总与回测明细 CSV。
<!-- docs_current:runtime-facts:end -->

## 1. 文档职责与真源层级

| 文档/档案 | 只负责 | 效力与边界 |
|---|---|---|
| 口径规约（`口径规约.md`） | 业务定义、判定、应用、验收；数字、状态与证据语义 | 业务规则唯一真源；不写目录、命令、哈希实现 |
| 本 Skill方案 | 系统边界、入口、数据缓存、计算审计、交付、发布清理 | 运行机制唯一真源；不复述公式、阈值、标签表 |
| 论证过程记录 | 版本缘由、冲突裁定、试错与证据 | 历史说明，不产生现行规则 |
| 旧协议原文（`docs/history/unified_plan_v3.0.frozen.txt`） | v470及更早 `plan_sha256` 的字节预映像 | 只读历史封存；不作现行规范 |

同口径只定义一次。业务规则正文、稳定编号与业务参数归口径规约；运行参数（TTL、限流、路径）归本方案。代码、报告、claims、数字/展示清单及测试只引用编号、读取冻结规则表或做绑定校验，不另存一份业务规则值。`docs_current.py` 的自动块、阈值/标签对账和独立审计均向规约对齐；发现重复定义即阻断发布。业务争议以规约现行版为准，运行争议以本方案为准。

归位兼容：旧 `docs/unified_plan_v3.0.md` 退出规范位置，其原字节转入上述 `.frozen.txt` 并只读保存。`report_contract.plan_sha256(root, version)` 按报告版本选预映像：`version≤470` 用冻结旧文，`version≥471` 用 `口径规约.md`。v470 报告继续按旧哈希复核；不得以新规约重算旧 seal、重签或迁移旧代，哈希不符只判失败。

## 2. 入口与流程

| 入口 | 输入/编排 | 输出与命名 |
|---|---|---|
| `triggers.py` → `atlas.py` | `triggers.py` 是触发词唯一清单，生成 SKILL 触发块；功能一/二统一走 atlas，内部并行调用 screen/distribution | 合并页 `reports_atlas/<YYYYMMDD>/估值分布与选指报告_<YYYY-MM-DD>.html` 及封存证据；screen/distribution 目录保存中间证据，`--screen-only`/`--distribution-only` 仅供隔离运行 |
| `analyze.py` → `run.py` | 指数名/代码解析、取数、统计到单指数报告；`run.py`亦可直跑 | 正式默认入 `reports_single/<area>/<code>/<YYYYMMDD>/` 并封存；旧扁平 `reports/<简称>_<代码>[_合成数据]_分析报告_<YYYYMMDD>.html`+CSV 保留读取。自定义 `--out` 默认非封存，显式 `IIA_SINGLE_SEALED=1` 才受管；synthetic/offline 不自动封存，合成件强制标识 |
| `precompute.py` | warmup/coverage、日频/财务/ETF预取，只写缓存与覆盖报告 | 不产出结论、不签发 |
| `session_start.py` / `python -m iia` | 开场对齐、预检、私有通道取 token；统一入口复用同一路由 | 不开分析结论；清理按第5节挂接 |

命名日期是生成批次，数据日取 `data_cutoff`；触发路由不得互串。单指数默认实时运行若 `data_through` 早于该市场最新完整交易日，`run.py` 在报告“降级/数据不足”区写明预期日与实际使用日，manifest 以 `data_through`/`data_cutoff` 记录实际日，不冒充最新完整日。离线、合成及自定义未封存件另标，不混同正式封存。atlas 的完整交易日回退、旧有效报告复用及显式 `--data-end` 按规约执行，机制上保留旧代、不用失败尝试覆盖旧封存；单指数只明示实际日，不静默拿他日报告充数。

## 3. 数据、缓存与证据

`data_source.py` 负责路由、令牌桶（36次/2秒）、重试/退避、10年切片和本地私有 token；`contracts.py` 管字段白名单、规整与可见时点；`precompute.py` 写主缓存/镜像，`etf_data.py`/`etf_shares.py`/`fund_enrich.py`/`scheme_enrich.py` 组织 ETF、份额、费率与方案证据。

缓存寿命与新鲜度分离：主缓存是真源，永不自动删；`config.py` 基础 TTL 为日频24h、财务/指数/跟踪基金7d，ETF归一快照与交易所份额12h，候选B 24h；镜像/派生缓存可重算。TTL只决定复用，是否新鲜由规约的日期/证据域规则结合官方日历判定。过期或降级数据按 `evidence_grade`、`data_fresh`、`degraded`、`fresh_reason` 标记，可采信与判定按规约；失败、截断、权限不足不得写成功完整缓存或伪作空数据。

官方日历以 `market_calendar.json` 的年度官方日程为准；`official_calendar.py` 给开休市/交易日lag，`calendar_provenance.py` 保存官方页面原始回执、哈希并按规则版本重建比对，覆盖外只能记 `calendar_unverified`。候选A为理杏仁跟踪候选；B为指数公司/基金管理人产品表与交易所ETF名录（东财仅线索）。B先过可行性门槛，`candidate_b.py`/`source_rules.py` 维护A∪B、未映射项、来源与PIT；B缺位只能如实标未核实，不伪造也不冒充空集。

## 4. 计算、审计与交付

数字链：`number_manifest.json` 是规范值账本（值、单位、输入、质量，并引用规约编号）；`display_manifest.json` 将 HTML/CSV 的 token/单元格绑定到同一 `value_id`；`birth_certificates.json` 保留显示出处，未匹配公式标 context-only；`claims.json` 对平计数、标签与各格式。数字与标签的语义只由规约规定，展示层不重算。

独立审计：`calc_oracle.py`及 `audit_oracle*.py`、`single_oracle_ext.py` 在无网络只读路径从冻结输入独立复算，不导入生产取数/计算/渲染/格式化，只共享冻结 schema、字段路径、枚举与规约引用。每次正式签发须全量复算全部 P0 键及全部入选/资料不全/阈值边界否决，核对数字、展示和声明；不得用抽样覆盖 P0，也不得以审计另行硬编码规则值替代引用。

`report_delivery.py` 负责生产侧冻结清单、只读快照、提交审计及失败恢复，不签发 PASS；`report_audit.py` 是 atlas 链唯一签发者，对同一快照字节完成哈希闭包、路径/角色、审计重放、P0/P1a/日历与数字/claims检查，全过后原子写审计与 `seal.json`，失败只写 `audit_failure.json`。`report_verify.verify_detail` 与单指数 `verify_single_report` 是完整复核入口；legacy 无 seal 只读可查，不补签。

P1a原始证据：`p1a_trace.py` 记录真实HTTP请求/失败/重试及脱敏后的wire bytes；`p1a_raw_receipts.py` 生成逐请求账本、覆盖域和带Merkle根的归档清单；`source_receipts.json` 仅是规范化快照，不冒充原始回执。`calendar_provenance.py` 绑定官方日历raw与重建报告。正式运行在取数前安装记录器，账本封口后立即卸载，后续锚定请求不入档；atlas每次尝试用独立trace副本，失败/回退不污染旧封存归档。账本与raw随包入只读快照，缺失或不完整则审计失败。

锚定与失败回滚：`anchor_manager.py` 将 seal 写本机账本或受管CI外部签名回执；本机账本只作防误回滚，外部可信回执成立才记 `anchored`，否则 `sealed_unanchored`。`report_delivery` 先备份旧 current，新代审计或锚定失败移除新live、恢复旧封存；旧 current 保持有效，不发布半成品，撤回/替代只追加事件不改旧 seal。单指数由 `single_delivery.py` 复用同一快照/备份机制并执行其独立 profile 审计，不重写 atlas 链。

## 5. 文档、版本、发布与清理

`docs_current.py` 自动生成 README、AGENTS、AUTO、TOKEN-恢复指引、WORKBUDDY 及 SKILL 触发块，这些入口和 SKILL 不删也不手改生成区；入口只导航与约束，不另立口径。`CHANGELOG.md`、`论证过程记录.md`及 `docs/history/`（含旧协议冻结件、旧版本快照、HTML）只读留痕，不自动重写。v470 已签发报告、回执和封存组本次归位不覆盖、不重签。

版本发布：`VERSION` 为数字版本唯一源；`manifest.json`、SKILL frontmatter、三份主文档版本行、文档指纹与 `version_lock.json` 全树指纹一致，`version_consistency.py`/`ci_check.py` 阻断半套回退。`release.py` 是唯一发布入口，顺序执行文档同步/校验、自检、构建、远端发布、CHANGELOG、提交推送；任何一步失败即停。

清理保留：不设定时器或固定轮询，只在 session_start、受管 CLI 入口前/后和手工 `--apply` 执行；自动清理旁路写 stderr 与审计，不改变主分析返回码、报告、数据或 stdout。缓存只走 `cache_gc.py`（主缓存永不自动删）；报告以 `hygiene.py` 的完整复核分组为准，较旧完整组仅在新完整有效组存在时成为候选，当前/最新/唯一、锚异常或完整性失败组及 `.building` 不删。日志、字节码、pytest 残留可清；未识别文件只报告不删，`_sync_conflicts/` 默认保留，仅用户明确同意才清除。同步标记、holdings、凭据同样保留。

*版本 **471**（2026-12-22）。本文只写系统组织、实现与运行；业务口径以《指数投资分析口径规约：定义-判定-应用-验证》为准。*
