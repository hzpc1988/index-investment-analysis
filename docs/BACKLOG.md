# 待办与冻结项

> 本文件只记录**尚未完成**的事项，避免再次散落在对话里。完成一项就删一项。

## 本轮已完成（v383）

- 报告渲染阶段禁止联网：不再重查 ETF 规模、成分股只读本地缓存。
- A 先算后写：`results.json` / `selected.csv` / `report.md` 均带 A。
- 分市场 A 排名：按 A股/港股/美股分组，同市场内比较。
- 运行快照：atlas meta 补 counts、分市场 data_end、缓存指纹路径。
- 原子写：results / csv / md / html 先写临时文件再替换。
- 调试输出隔离：`--codes/--limit` 默认写 `_debug/`，不覆盖正式报告。
- tracking 先读缓存，接口失败回退过期缓存并标 degraded。
- 403 熔断：同一 DataSource 失败后不再逐只重试。
- 删除 screen 被整段覆盖的深色 CSS 死块。
- ETF 规模运行快照：批量实时行情、带行情日期、刷新后复核 2 亿门槛。
- screen + distribution 并行子进程；缓存临时文件按 PID/线程隔离，避免并发覆盖。
- 报告文件名带日期：
  - `选指报告_2026-12-01.html`
  - `估值分布_2026-12-01.html`
  - `估值分布与选指报告_2026-12-01.html`
- ETF 规模日期低于上一交易日时标记“旧”，不伪装成最新。
- 共享分位派生缓存 `stats/market_data.py`：签名失效、原子写入。
- 全量 atlas 子进程关闭缓存镜像双写（`IIA_CACHE_MIRROR=0`）。
- DailyPoint 派生缓存：同快照重复跑跳过 normalize。
- 条件3/4 统计缓存：同数据/费率/参数只算一次。
- `cache_gc.py` 缓存巡检；已回收约 50.9MB 镜像。
- 分位不再前向填充未来值（screen/distribution/run 统一）。
- 条件5 财务按 visible_from <= data_end 截断。
- daily 缓存 sidecar 带 last_data_date + rows_hash；报告写盘原子化。
- 并发落盘前校验 daily 最后日期与 sidecar 一致，拒绝旧结果覆盖新签名。
- ETF 旧规模不再参与：实时/上一交易日不可用则未判定。
- 403 熔断按 URL 隔离，港股失败不误伤 A 股/美股。
- screen 缓存改用实际 data_end；atlas 非 refresh 启用 --resume。
- 单快照预取 `snapshot.py`：先写日频主缓存，再并行两个功能。
- precompute 回落 data_source 主缓存，镜像关闭后离线可用。
- snapshot 预取改为 4 子进程分片，暖预取约 7.3s；冷重算实测 86–96s。
- cache_gc 重写为分层 GC；cache 389.7MB；离线回落验证通过。
- 新增 31 条缓存/快照/并行测试；CI 纳入 test_cache_gc.py。
- raw/derived 缓存 gzip 压缩；cache 202.5MB（自动低于 400MB）。
- 冷全量实测约 130s；cache_gc 可保留为主缓存巡检工具。
- 三份报告统一使用 report_theme.py（v301）→ 用户反馈可读性变差，v302 已回滚。
- v301 误加的合并页扫描/入选/截止日统计，v303 已删除。
- 选指表：第一列取消固定宽度；规模不再附日期；第五列不再被裁。
- 删除旧报告 107.3MB、临时主题目录、未使用的 report_theme.py。
- 历史审计文档移入 docs/history/，并加“非当前结果”说明。
- 修复 ACL 后删除 .test_tmp / pytest-cache 临时目录。
- 新增 hygiene.py --check（只读）：报告组完整性、旧组、cache、敏感文件检查。
- atlas 成功收尾 / session_start 事件触发只读检查；CI 纳入 test_hygiene。
- 删除选指/估值分布 H1 后的日期；文件名与浏览器标题保留日期。
- 估值分布三个图新增右轴中位 PE/PB/PS：同分母、负值参与、
  非负段升序后负值段升序、偶数取中间偏低；tooltip 复用现有分母。
- 占比图与分母图统一 x0/右留白，横轴逐日对齐；两个 canvas 悬停联动。
- 中位估值右轴按当前时间窗自适应，不再强制从 0 起。
- 删除图下重复说明；中位线改深蓝、加轻阴影和最新点。
- §1.1 估值序统一 B：非负在前、负值在后；单指数分位、
- v314 审计修补：§5.1/INC、审计递归、回测 P50/DYR、100日暖机、
- v315 二次审计：回测负值成交守卫、报表 B 声明、history median 血缘、
- v316 报告头文案：选指删条件说明；估值分布改为数据日期行。
- v317 P2/P3 收口：审计 median 血缘、CI 加 B 序测试、
- v318：PE/PB/PS=0 转缺失；P50 非正不用于估值回测；
- v319：P50 状态/阻断计数进 CSV，动作显示暂停；DYR 缺失版导入修复。
- v320：三图仅展示层优化：统一矿物色、平涂面积、网格后置、
- v321：删主图横网格、五区色再柔化、中位线去白边/减缝线。
- v322：删除无来源哨兵注释；test_backtest 本机可跑并进 ci_check/CI；
- v323：修 check_no_secret 相对跳过、pytest 临时目录清理、
- v324：五区色改为 绿/淡绿/黄/淡红/红。
- v325：Canvas DPR 取整与按实际缩放，避免 hover 重采样发虚。
- v326：检查点同步 sync_checkpoint：只读对账、CI 后推送、
- v327：无差异时 checkpoint 不再空推；历史文本统一 LF。
- v328：checkpoint 本机私有凭据回退；Task Scheduler 失败时
- v329：checkpoint 将本机 token 传入 push 子进程，自动同步真正可执行。
- v330：release_verify raw 中文路径编码；登录启动项失败时回退 HKCU Run。
- v331：新增 sync_resolve：编译门禁 + 版本优先 + 任务意图兜底；
- v332：目标日探测（A/HK最多3只、US 1只）+ 按 last_data_date 跳过；
- v333：测试对齐目标日/预热签名；全量验证目标 12-04 跳过 556/557。
- v334：last_data_date 走 data_source 文件名清洗；修复 .INX 永远被判缺失。
- v335：冲突备份 _sync_conflicts 不参与凭据扫描，避免测试假 token 误报。
- v336：目标探测改为直连接口、不写缓存；避免探测自己把指纹改掉。
- v337：目标日通过 IIA_DATA_END 传给 screen/distribution；
- v338：screen 规则版本与程序 VERSION 解耦；
- v339：功能一逐指数数据集缓存；源缓存 rows_hash 签名；
- v340：number_manifest 去掉生成时间戳；缓存签名加入计算函数源码 hash。
- v341：screen/distribution 缓存改为全文件源码 hash；
- v342：恢复确定性 generated_at；真实构建时间写 build_info；
- v343：合并页日期与标题统一宋体字族，不再走 Georgia 数字回退。
- v344：build_id 内容寻址；远端删除白名单/失败非0；
- v345：估值分布显式校验港股相关 73 只全覆盖；
- v346：港股无沪深 ETF 测试改为 hk_etf_out_of_scope 口径。
- v347：快照预热测试隔离真实 cache 日期，避免被当天新数据误跳过。
- v348：新增 etf_data：规模/管托费/成交额/净值，L0-L4 分层；
- v349：选指拒绝 L1 停牌/无成交、L2 折溢价>5%；费率完整标记与字段一致。
- v350：修复 etf 变量未定义；理杏仁管托费率归一为百分比成本。
- v351：选指只放行 L4；L3.5 折溢价未核实一律未判定。
- v352：理杏仁净值滞后时用东财 LSJZ 最新净值补同日折溢价。
- v353：折溢价只认同日价格/净值；不同日写 premium_reason，不冒充 L4。
- v354：L0 规模未核实不再通过规模回退入选。
- v355：同日净值未出时用最近同日价格/净值对，标 L4-ref；不阻塞报告。
- v356：无同日对时 L4-proxy/L4-unverified，ETF 不再仅因净值缺失未判定。
- v357：etf_metrics 缓存加版本目录，分层规则变更自动失效。
- v358：东财规模归一 size_yi；无行情数据不再误判停牌。
- v359：理杏仁无行情时用腾讯日线补收盘价/成交量，升 L4。
- v360：东财缓存无行情时强制重取理杏仁/腾讯指标并合并 tier。
- v361：腾讯 IOPV/份额×价格实时字段；缓存键加 mode+asof。
- v362：腾讯日线按 as_of 截断；成交量即可判有成交。
- v363：腾讯日线改用 kline/kline，深市不再 501。
- v364：东财实时规模覆盖旧 f_as，消除边界 L3。
- v365：对外取消 L0-L4；仅 L4 放行，其他均为不可投及原因。
- v366：取数失败不再输出未判定，归不可投并保留 data_unavailable 原因。
- v367：恢复未判定独立清单；atlas 允许 screen=4 仍出合并报告。
- v368：数据不完整归未判定，不混入否决；否决理由不得为空。
- v369：估值分布 hover 不再整图重绘；渐变缓存；滚动/点击流畅性优化。
- v370：占比图与分母图共用一条竖线，分母当日数字联动。
- v371：分母图自身 hover 也驱动同一竖线和动态分母。
- v372：报告加数据完整度；否决理由缺失改未判定；范围外仍入否决。
- v373：合并页改轻壳懒加载；默认只加载估值分布，页签/打印再加载另一份。
- v374：恢复单文件交付；两份文档内嵌 JSON，激活页签才注入 iframe。
- v375：数据 JSON.parse、PB/PS idle 绘制、filtered 缓存、resize 防抖。
- v376：统一 PC 估值排序命名；删除 12/5–12/7 旧报告；文档/报告/代码对齐。
- v377：README/AGENTS/AUTO/TOKEN/WORKBUDDY 由 docs_current.py 自动生成；CI 校验。
- v378：删除 INDEX INVESTMENT ATLAS、VALUATION DISTRIBUTION 眉题和持仓计数条。
- v379：删除估值分布 INDEX VALUATION ATLAS 眉题。
- v380：CSS-only 对比度/焦点/悬停/减动效打磨；不改文字、间距、列宽、顺序。
- v381：中位线加纸色底衬，跨色带更清晰；布局/数据不变。
- v382：撤回中位线白边；入选表同一指数三行整组悬停，右侧数据列高亮。
- v383：缓存指纹只算逻辑，不算 HTML/CSS/JS 长字符串；视觉改动不再全量取数。
  L4 硬门槛待同日净值/IOPV 可用后启用。
  选指对仅境外 ETF 标“暂不纳入”，不再写无 ETF。
  缓存依赖共享统计源码；目标日按市场传递。
  缓存源 stat/meta 新鲜度 + payload sha256 校验。
  不再依赖手工规则版本。
  实测 distribution 84s → 46s，CSV/历史清单一致。
  行缓存不再被无关版本号清空。
  屏幕行缓存命中，实测 screen 从 197s 降到 9s。
  atlas 复用前先确认报告已覆盖目标日。
  冲突输家备份到 _sync_conflicts；checkpoint apply 自动调用。
  安装用户 Startup 登录只读对账。
  受控删除、回读校验；session_start 只读、release 自动同步。
  test_backtest 全量通过并纳入完整 CI。
  P50 异号阻断状态显式化。
  中位线纸白衬边、分母降饱和；文字/结构/数据未改。
  新增契约/报告静态测试并进 CI。
  §5.1 术语、回测文档源、P50 说明。
  §5.1 有效 n 分母、滚动分位旧注释。
  number_contract 负值、selfcheck 锚点、median 血缘。
  横截面中位数及其中位数历史分位全部同序；pcts 缓存签名升级。
- sync/gsync/remote_sync/verify_remote/publish 经复核职责不同，未强行合并。

## P1 性能（未完成）

1. 消除缓存双读双写：`cache/fundamental` 与 `cache/{area}/{code}` 镜像。
2. 分位增量缓存：`code + metric + last_date + window`。
3. 共享 `market_data` 层：screen/distribution 共用日频、分位、gate。
4. criteria 预建交易日历，缓存 c4/c5。
5. ~~批量 `stockCodes` 请求每日尾巴~~：接口实测 `stockCodes` 只接受 1 个，当前不可批量；保留单只回退。
6. atlas 复用 screen 的 `--resume` 缓存（需先修缓存 data_end 语义）。
7. cache 归档/淘汰；750MB → 约 100MB。
8. 报告 CSS/主题抽 `report_theme.py`，继续清理 `report.py` 覆盖式样式。

## P2 收尾（未完成）

1. 拆 `screen.py`：先拆报告层，`report.py` 暂不动。
2. `holdings.json` 与 localStorage 双源合并；本地 `/api/holdings`。
3. 全链路测试进 CI：触发词→三报告、分市场计数、A 持久化、报告不联网。
4. `test_stats` / `test_backtest` / `test_publish` 纳入闸门或明确归档。
5. 文档入口进一步收缩：AGENTS/SKILL 与 triggers 自动生成。
6. 历史文档统一加“快照，不是当前结果”页脚。

## 明确不做/不在本轮

- 不新增 `n`、`clips`、覆盖年数、是否薄样本、N 构成等展示字段（用户明确要求）。
- 不直接修改 A 公式。
- 不把港股/美股滞后数据当最新，不参与跨市场 A 排名。
- 不恢复逐项 0.1pp 分位变化表。
- 不为了删一个字单独升版。
