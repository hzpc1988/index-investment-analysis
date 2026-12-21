# 《信源采集处理输出的一致性、全面性、精准性统一规划》v3.0（最终定稿）

**基线：index-investment-analysis v427。**  
本版吸收第五次四方红队评审，**取代 v1.0/v2.0 中冲突条款**。v3.0 为后续代码、测试、报告、验收的唯一设计基线。

## 1. 目标与保证边界

目标：关键结论能沿 **最终 HTML/seal → 展示值 → 计算节点 → 输入快照 → 原始字段** 反查；HTML/CSV/JSON/Markdown、代码、方案文字一致；全面性可量化。

四层保证：

1. **来源忠实**：关键值等于冻结输入快照/回执当时的内容。
2. **内部一致**：数字、单位、阈值、计数、状态、文字互相对平。
3. **完整性**：封存文件哈希闭包一致；有**合格外部锚**时称“已锚定”，只有本地 seal 时只能称“自洽、未锚定”。
4. **外部准确**：仅对实际核验来源/时点/样本成立；未核验标“供应商口径/未外部复核”。

不保证：所有历史/所有指标、从未获取的另一源冲突、候选宇宙绝对无漏、上游重述、可信时间、抗同权恶意重写。**仅当使用可信外部锚并以其当前序号/撤销状态判定时，才可检测整包回滚。**

## 2. 角色与签发权

- **生产器**：暂存区构建全部工件，不签发 PASS。
- **独立审计/签发器**：只读受审工件（仅允许写审计报告与 seal）；不 import 生产计算/渲染函数；新进程、无网络。
- **发布/锚管理器**：把 seal_sha256 写入独立锚并返回回执。
- **清理器**：只读 seal/anchor 状态，安全优先。
- 用户可读报告只有一份最终 HTML；seal、audit_report、manifest、CSV、JSON、账本是证据包。只交 HTML 时必须标“未自验/未锚定”，不能宣称收件人可独立验证。

## 3. 冻结、审计、seal、锚定协议

1. 生产器完成暂存工件；移除/失效旧 seal，目录标 `.building`。
2. **冻结**：工件原子 rename/copy 为只读 generation 快照，审计与交付只看同一快照；前后双 hash 仅作补充，不替代冻结。
3. 审计器计算实际字节哈希、跑全部强制检查，输出规范化 `audit_report.json`（键排序、UTF-8、固定换行；含 checks、inputs、覆盖率、plan_sha256、checker_sha256）。
4. 全部通过后，仅审计器写 `seal.json.tmp` → 原子改名为 `seal.json`。失败只写 `audit_failure.json`，不得写含 fail 的 seal。
5. 发布器把 `seal_sha256` 写入锚，取得回执；**锚定成功后**才显示正式交付；失败时最多显示 `sealed_unanchored`。
6. seal 落盘后不得改任何被封存文件；撤销/替代通过锚追加事件，不改旧 seal。

### 3.1 锚协议

最低合格锚（二选一，可并存）：

- 受管 CI 不可覆盖 artifact 日志/发布日志；
- 独立 append-only 记录或可信签名回执。

锚记录规范字段：`anchor_seq、release_id、report_key、generation_id、seal_sha256、state=issued|superseded|revoked、replaces_seal_sha256、at、reason`。写入者、存储位置、读取接口、权限必须固化为 `AnchorAdapter`；验证时读锚当前序号与期望哈希，不以本地旧 seal 判断当前。同机普通日志只能称“本机防误回滚账本”，不是合格外部锚。

**生成版本**：`report_key + generation_id`。新审计/新锚成功前旧 current 保持 current；新 generation 锚定成功后旧记录转 superseded；撤销是锚追加 revoked，旧 seal 文件不被重写。旧 generation 自洽包回滚必须被锚当前指针拒绝。

### 3.2 seal 最小字段

schema、hash_alg、issuer/audit_version、issued_at、build_id、version、report_date、data_cutoff、targets、params_hash、generation_id、report_key、input_snapshot_root_sha256、plan_sha256、checker_sha256、bundle_root、artifacts[{role,path,bytes,sha256}]、最终 HTML path/bytes/sha256、内嵌 `doc-scr`/`doc-dist` 解码后 HTML hash、必需附件角色与哈希、counts、audit_report_sha256、audit_passed=true、supersedes_seal_sha256（仅签发时记录，不含事后状态）。

- `bundle_root` 固定为仓库根（results/CSV 在兄弟 reports_* 目录时可引用）；路径必须 POSIX 相对、无 `..`/绝对路径/父级 symlink/junction；role 唯一、必需角色齐全；额外未登记文件不作为交付依据。
- 子报告 manifest 的 `html_sha256` 对照最终页解码出的对应子 HTML 字节，不要求子 HTML 文件仍存在。
- seal 自身 hash 不入自身，记外部锚。

## 4. hygiene / cleanup / reuse 状态

两个正交状态：

- `seal_state`: valid / invalid / missing
- `anchor_state`: anchored / unanchored / unavailable / mismatch / rollback_suspected

hygiene 输出：`sealed_anchored`、`sealed_unanchored`、`legacy_unsealed`、`invalid`。旧三 HTML 或 v427 无 seal 只作 legacy 可读，不冒充 sealed，不自动补 seal。

- verify/hygiene/reuse 调**同一个完整 verify_seal()**：全部必需附件/账本/hash、schema/checker/plan 当前接受版本、锚当前状态；不只验最终 HTML。
- cleanup：无有效 seal 不删；永不删当前/最新/唯一组；旧未封存/无效组只有存在更新有效 sealed 组时才可清；`anchor_state=mismatch/rollback_suspected/unavailable` 或 integrity error 时禁止报告清理；清理不影响分析返回码。
- 同日重跑先失效旧 seal；任何 `.building`/缺 seal/hash 不符状态均不可交付。新审计失败默认旧 current 保持；新 generation 签发失败不得把旧报告变成无效。

## 5. 状态与 claim 规范

三个维度分离：

- `evidence_grade`: receipt / normalized_snapshot / legacy_cache
- `field_check_status`: ok / single_source / conflict / missing / stale / invalid / unverified（七值）
- `decision`: selected / rejected / unjudged

`candidate_unverified` 是 `unverified` 的 reason_code；`fallback` 是 `source_tier`/reason；`verified_empty` 是证据结论/证据类型，不是状态枚举值。`source_error` 是 reason，不混入冲突枚举（一源失败另一源有效是 `source_error + single_source`，两源有效同日数值不等才是 conflict）。

唯一对外映射：

| 内部 decision | 报告标签 | 说明 |
|---|---|---|
| selected | 入选 | 可投候选同义；不另造状态 |
| rejected | 否决 | 必须基于资料完整且已核实失败 |
| unjudged | 资料不全 | “未判定”仅解释动作，不作并列状态标签 |

`claims` canonical 字段：version、build_id、report_date、data_cutoff、counts、阈值/标签映射、sources 摘要。全部报告/文档由一份映射生成。

## 6. 信源权威、单源权限与空值

### 6.1 权威

| 域 | 权威/主源 | 关键规则 |
|---|---|---|
| 指数估值/财务/候选跟踪A | 理杏仁 | 保留供应商加工口径；异常不直接当真实业绩 |
| ETF 份额 | 上交所/深交所正式日度份额 | 万份→份；同日同码唯一；最多回退 1 个交易日 |
| ETF 官方净值 | **基金管理人/托管人每日净值/公告**（非交易所；IOPV 不作正式净值） | 东财/理杏仁为镜像；历史最多 lag：境内非QDII 1交易日，QDII 2交易日 |
| ETF 价格/量 | 交易所 EOD 权威；理杏仁运营主源、腾讯历史日线兜底 | 未复权；价格 lag=0；volume=None缺失、0且有行情才停牌候选 |
| ETF 费率 | 基金合同/招募书/基金公司公告 | 当前实盘可东财页面 single_source/snapshot；历史必须有生效区间台账；页面其他费用/税费不一定是年化 |
| 候选全集 | A=理杏仁；B=指数公司/基金管理人独立产品表（东财仅线索）+交易所ETF名录 | A∪B；未映射任一指数的交易所ETF进unmapped；A空B非空不得判无ETF；历史需PIT关系 |
| 交易日历 | 交易所完整年度交易日程（is_open/session_type/公告URL/hash） | 非仅休市日；替换从供应商bar推交易日的路径；覆盖外 calendar_unverified |

### 6.2 单源权限矩阵（P1b）

| 单源类型 | 可支持入选 | 可支持否决 | 规则 |
|---|---|---|---|
| 交易所份额、基金管理人净值/公告、交易所EOD | 是（若其余全部通过） | 是（有完整失败证据） | 权威单源；标 single_source |
| 东财或理杏仁任一 NAV 镜像（另一源缺失） | 是（新鲜、有效、精度校验） | 是（若数值本身证明失败） | 必须标 single_source；另一源 HTTP失败记 source_error |
| 理杏仁 ETF 价格主源单到 | 是 | 是 | 标 single_source；仍需要份额/NAV等 |
| 腾讯价格单独到达 | **否** | **否** | fallback；降为资料不全，不得单独支撑溢价/停牌结论 |
| 无生效日东财页面费率 | 仅当前实盘成本 | 仅当前实盘成本 | 记录 fetched_at；历史目标不支持；页面空/冲突影响成本时整批中止 |
| 候选 A 单一源 | 可以评估已知候选 | **不得判 no_etf_listed** | 候选全集未确认时只能资料不全/未证实最大 |

补充：

- NAV 双源对账唯一规则：**双方按共同披露精度 quantize 后严格相等**；数值容差只用于独立复算/显示比较，不用于源冲突判定。价格按证券最小报价单位（由证券主数据取，0.001仅默认兜底）quantize 后严格相等。成交量统一单位后要求精确相等或至多 1 个最小成交单位（默认0容差，阈值变化需版本化校准）。
- 费率缺失/冲突若影响 C3/C4 成本计算，按既有 `FeeUnavailable` 契约**整批中止/复核**，不属于可 seal 的单项资料不全。未进入成本计算的候选费率问题才可单项资料不全。
- **空值语义**：完整、正确的空响应只证明“该查询范围无记录”。`fs`/财务缺口可有范围限定的 `verified_empty` 并带 TTL/重查；交易所份额目标日为空=`empty_pending`（短TTL下次重查）；候选跟踪空结果不得单独证明无ETF；费率页面空值=missing，不是0。失败/截断/权限不足不是 empty，不能写入有效完整缓存。

### 6.3 候选 B 与 P1b 分段

- **P1b-0 可行性闸门**：逐市场写明确切 B 源（API/页面、发布方独立性、指数→基金映射、覆盖率、更新频率、使用条款、维护成本、unmapped 数）；未达标不得进入实现，只能保留 candidate_unverified。
- **P1b-1 先做**：官方完整日历、已有 NAV/价格双源冲突、single_source 限权、份额/NAV lag、缓存 saved_at+canonical hash/TTL、EOD freeze。
- **P1b-2 视覆盖**：B 并集/历史 PIT、费率生效日台账（只为有结论候选）；不覆盖的历史报告不得声称完整。

## 7. 缓存与输入证据

- 回执最少：source、endpoint、请求指纹（无 token）、as_of、数据日期、抓取/结束时间、HTTP/业务状态、重试/限流、分页完整性（可 not_applicable）、parser_version、单位/币种、raw_response_sha256、canonical_payload_sha256、canonicalization_version。
- P0a 只要求冻结规范化输入快照，证据等级 `normalized_snapshot`/`legacy_cache`；原始响应回执为 P1a（receipt）。P0 不把 normalized 冒充 receipt。
- TTL 固定进配置/规则版本：份额/净值目标发布窗口内 12h 或下次运行前强制复核；候选跟踪 24h + 每日官方名录 diff；费率快照 24h/公告即更新；EOD 价格目标日收盘后至下一交易日早盘前冻结；日历按年覆盖。禁止范围值。
- 成功完整空响应单独存证据类型；失败/畸形不写完整缓存。缓存内容 hash 改变=修订，下游依赖 hash 失效；raw hash 不用于修订检测（时间戳/排序噪声），只用 canonical hash。

## 8. P0 关键值封闭清单与规则

### 8.1 唯一账本

只维护一份 canonical 账本（升级 number_manifest 为唯一真值；不再并行 number_manifest/key_values/birth_certificates）。`value_id` 作用域=`build_id`+report_key/generation；`inputs` 支持 `InputSet{members_digest}`；聚合值页面显示汇总来源+worst quality，明细链到账本。

**P0 封闭 key 集（正式签发必须覆盖该最终产物实际包含的全部 P0 key，不得抽样；`f3.*` 只在单指数报告中要求）：**

1. `f2.counts.total/selected/rejected/unjudged/by_area`；
2. `f2.etf.size_yuan/size_yi` 精确值、资格/候选分类、`selected_code`、`size_max_proven`、`unknown_count`；
3. `f2.c5.status/reason/parts`、缺口状态/证据 ID、两期值、G 异常标记；
4. `f2.current_pcts/current_values`（PE/PB/PS）；
5. `f2.a_speed`（排序/显示只算一次）；
6. `f3.latest.pe/pb/ps/pct/cp`、`f3.bt.xirr`、`bh_same_start`、`f3.fin.latest/qoq/status/marker`；
7. `f1.latest/五区计数与占比/分母`（最新日）；
8. 所有“入选/否决/资料不全/未证实最大/未外部复核”状态所依赖的证据状态。

其他可见数字必须 `registered=false/context-only` 或带结构类型；不得冒充公式血缘。P0 只强制已迁移 P0 值；上表本身为 P0 封闭清单。

### 8.2 ETF 决策表

- 精确规模公式：`raw万份 × 10000 × NAV = 元；/1e8 = 亿元；size_yuan > 200000000`；禁用已舍入 float。
- `meets_size` 由同一 helper 提供；etf_data.tier 不再独立判断。
- 有 qualified：按 `(-size, code)` 选 best；若 unknown 中任一 `size缺失 or size>best or (size==best and code<best_code)`→pass 但标“未证实为该指数规模最大的合格 ETF”；否则 pass 无标记。
- 无 qualified 但有 unknown→unjudged/资料不全；全部明确不合格→reject（按最大已核实不合格候选给原因）。
- P0 oracle 只独立复算**规模精确值、>2亿门槛、最大候选/tie/threat、基于冻结分类的终态**；最终合格性所需全部字段（份额/NAV/价格/费率/候选映射）的独立复算列 P1a/P1b。不得把仅规模回执说成已验最终资格。

### 8.3 舍入与容差（P0a 开工前冻结为 NumberSpec 表）

- 决策用未舍入规范值；显示 half-up 一次量化。
- 源对账：NAV/价格/份额用共同精度/最小tick quantize 后严格相等；不用数值容差掩盖。
- 连续量复算初始 P0 容差：XIRR/年化收益/BH/归因收益率用 `abs <= 1e-6` 或 `rel <= 1e-6` 中较宽者；分位 `abs <= 1e-9`；财务比率 `rel <= 1e-9`；整数/计数/状态精确相等；显示字符串由 formatter 精确复现。变更必须升 `NumberSpec` 版本。
- 等值边界/负零/极小容差全部黄金测试；`0.01005` 显示统一 half-up。

### 8.4 C5 生产优先级真值表（必须按此，不得按 v2.0 字面顺序）

1. PIT 过滤 + 同报告期最早可见原版；
2. 数据不足两期 → unjudged；
3. G 异常检测（异常期/传播期）→ unjudged；G 期值退出最新/分位/QoQ；
4. 若有缺口且间隔 >4 季度 → unjudged（先于 C 下降判断）；
5. 缺口状态含 H → unjudged；含任何非 C/E 未知 → unjudged；
6. 对无缺口或仅 E/C 的可评估路径，**先判所有已选低分位指标**：任一已确认下降/持平 → rejected（C 也不能覆盖）；
7. C 且无已确认下降 → unjudged（资料不全）；
8. 字段缺失/上期为0或缺失 → unjudged/N/A；E 允许跨期带指定标记；>12月不可比。

oracle 必须断言 final `passed/status/reason` 全等，不只宽泛状态；当前实际状态为 B/C/D/E/H+G，不虚构 A 为已发出状态。CI 小样本只验证 oracle 自身；**每次正式签发对全部 P0 key/全部入选、资料不全、阈值边界否决执行 oracle，写覆盖率与未覆盖集合，不允许 P0 值未覆盖。**

## 9. 展示绑定与来源

- HTML 使用 token/segment 级 `<span data-mid="value_id">`；复合单元格（如“指数/ETF/规模”“当下估值/分位”）每个数字/状态片段独立绑定。
- CSV 使用 sidecar 映射 `(artifact,row_key,column,segment_key) → value_id`，或拆原子列；数值列存 canonical 未舍入值，display 另列同 formatter 生成，绝不各自重算。
- Markdown 通过显式 value_id 注释/表列绑定；三格式读同一账本。
- 每个关键值 `sources[]` 记录 source/as_of/check_status；页面/CSV/Markdown 展示聚合来源摘要与 worst status，明细可追到账本；不得在页面展开数百个来源。
- 用户可见标签只能 入选/否决/资料不全；未判定只是解释动作词。

## 10. 独立审计、故障注入、验收

审计器：新进程只读、无网络；可共享冻结 schema/字段路径/枚举常量，不共享归一化/计算/格式化函数；只写审计报告与 seal。

**P0a/P0b 合计强制项：**

1. 封存哈希闭包、锚状态/回滚/撤销、TOCTOU 冻结；
2. 生命周期安全（无有效组不删、最新/唯一不删、legacy 保留、reuse 完整 verify）；
3. 通用计数不变量（总数=Σ状态=Σ地区、集合无重漏、各产物一致；557/26/529/2 仅夹具）；
4. P0 封闭 key 全部有 value_id/未舍入值/输入引用/quality；token 级绑定；
5. 公式/单位/严格阈值/舍入与 P0 oracle 一致；
6. 已采集源冲突是否如实降级、证据等级是否诚实；P0 不要求发现尚未请求的第二源；
7. 状态/标签/claims 一致；
8. checker/plan/audit_report 与每条强制检查故障注入。

**P0 覆盖规则：** 每次正式签发对 P0 封闭清单全部值执行审计/oracle（所有入选、全部资料不全、全部阈值边界否决 100%）；普通非边界否决的抽样仅属 P1 扩展；不得用“小样本”绕过 P0 值。P0 通过后才有资格进入 P1；P0a 与 P0b 可并行实现，但只有两者都过才可称正式 P0 完成。

**验收：**

- 清洁生成：唯一 HTML + 账本/附件 + audit_report + seal；审计器签发；锚成功才 `sealed_anchored`，锚不可用允许 `sealed_unanchored` 但不得称已锚定/防回滚。
- 篡改 HTML/内嵌/CSV/manifest/账本/审计报告/checker/plan/build_id/路径，verify 全失败；旧 sealed 包回滚有锚应拒，无锚只能如实标 unanchored。
- 锚期望 hash 不符/锚不可用/损坏/撤销/新 generation 失败的状态机按 §3/4 执行。
- 次日清理不删最新/唯一；无有效 seal 删除数0；legacy 保留；reuse 完整 verify。
- ETF 1.9999999/2.0/2.00000004 亿 = reject/reject/pass；同规模未知代码序、threat/mark 正确；无合格有未知→资料不全；全明确不合格→否决。
- C5 真值表覆盖 G、>12月先于 C、C 已确认下降优先、H/D、E、字段缺失；oracle 与生产一致；G 期退出统计。
- NAV/价格同日双源量化后严格相等；single_source 权限表不被低等级源用于否决或入选；fee 缺失/冲突影响成本时整批中止；verified_empty 与 empty_pending/missing 按域区分。
- 故障注入覆盖锚、回滚、撤销、TOCTOU、路径逃逸/symlink、重复role、空响应/失败互换、审计后写文件、跨日清理；全部命中对应检查。CI 跑夹具；真实报告本地生成后跑独立审计。

**完成 P0a+P0b 并经真实报告独立审计+锚定后，才进入 P1a 全量回执/全历史复算与 P1b 数据权威升级。**
