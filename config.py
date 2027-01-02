"""① 配置层：token / 限流 / 路由表 / 超时 / 重试（方案 §五 L508）

本模块是**唯一的配置真源**。所有可调参数在此集中定义，其他层只读不改。

口径出处：
  · §2.1 调用规则     域名 / gzip 头 / stockCodes 复数 / 10 年上限 / 36 次 2 秒
  · §四 鉴权缓存降级   token 四层机制 / 401 降级 / 缓存 TTL
  · §一 1.1 第 1 条    信息源理杏仁
  · Q19 参数名        stockCodes（指数，数组）/ stockCode（tracking-fund，单数）
  · Q20 限流          36 次 / 2 秒；必须 Accept-Encoding: gzip
  · Q21 指数范围      557 个（cn 520 + hk 36 + us 1）
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------- 路径

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "cache"
REPORTS_DIR = BASE_DIR / "reports"

#: token 落盘位置（§四 第①层：环境变量优先，其次文件）
TOKEN_ENV = "LIXINGER_TOKEN"
#: ⚠️ v56：**`token.txt` 已从候选里删掉**。
#:
#: 起因：2026-10-19 用户在新对话里命中了另一个技能，那个技能自己目录里塞着
#: 一颗 `token.txt`（已失效），与本仓库、与用户维护的池都毫无关系。
#: 401 之后用户去换 token 也不会生效——因为改的不是它读的那份。
#:
#: 「一套系统里同一件事有两个来源」这件事本身就会导致这种事故：改了一处，
#: 另一处照旧，而且**没有任何地方会报错**。所以这里有且只有两处：
#: `token_pool.MAIN`（运行期的唯一权威）与环境变量（临时覆盖）。
#: 用户在仓库根目录手放的 `token.txt` 不再被读——这是**故意**的，
#: `token_pool` 会在池为空时提示怎么加。
#:
#: ⚠️ v72 修一个真实断点（E94）：上面这段话说「唯一权威是 token_pool.MAIN」，
#: 但 `read_token()` 只读这一个文件，而 v67 的自动恢复**只写** `~/.lixinger_secrets`
#: （镜像），从不写 `~/.lixinger_token`。于是「秘密箱恢复成功」之后
#: `config.token_status()` 依旧报 `configured=False`，预检说「未配置」，
#: 而 `token_pool.candidates()` 明明拿到了 1 颗——
#: **同一台机器、同一秒，两个模块对「有没有 token」给出相反答案**。
#: 根因就是这里自己维护了一份与 `candidates()` 不相交的清单。
#: 现在把镜像也列进来：读 token 的顺序与 `candidates()` 同源同序。
TOKEN_FILE_CANDIDATES = (
    Path.home() / ".lixinger_token",
    #: v89：**标准池文件**（一行一颗，`token_pool.POOL`）。
    #: 实测抓到的真断点：token 已恢复到 `~/.lixinger_tokens`（99c5…，600），
    #: 但这里没列它 → `read_token()` 抛 TokenMissing → 预检 E1 显示「未配置」。
    #: token_pool 自己读的是 POOL，config 却又维护了一份不相交的清单（v72 同类问题）。
    Path.home() / ".lixinger_tokens",
    #: v67 网盘秘密箱的本机镜像（`token_pool.SECRETS`）。自动恢复写的就是它，
    #: 所以读的时候必须认它，否则「恢复了但等于没恢复」。
    Path.home() / ".lixinger_secrets",
)
#: v78：本机其它工具用的 token.json 也纳入候选。
#: 实测踩过：机器上明明有一颗活 token（`~/.lixinger/token.json`），
#: `token_status()` 却报「未配置」→ 新对话第一步就失败。
#: 统一按 `_token_from_file()` 的格式解析，不新增第二套读取逻辑。
TOKEN_JSON_CANDIDATES = (
    Path.home() / ".lixinger" / "token.json",
)

#: v52：备用 token 池（一行一个）。「失效立即换」全靠这个文件里有第二颗，
#: 见 token_pool.py 与方案 §4.3 L7。没有它，401 之后只能降级。
TOKEN_POOL_FILE = Path.home() / ".lixinger_tokens"

#: v52：一次完整的取数流程里，最多换几次 token。
#: 为什么不设 3：池里通常只有 2–3 颗，换满一轮就够判定「全死」；
#: 设大了会在全死的情况下反复空转、白等退避。
MAX_TOKEN_ROTATIONS = 3

# ---------------------------------------------------------------- 接口

#: §2.1 / E1：域名必须是 open.lixinger.com，openapi.* 前缀不解析
BASE_URL = "https://open.lixinger.com"

#: §2.1 / E2：缺这个头直接 HTTP 400，不是可选项
REQUIRED_HEADERS = {"Accept-Encoding": "gzip", "Content-Type": "application/json"}

# ---------------------------------------------------------------- 限流

#: Ｑ20 / E3：36 次 / 2 秒
RATE_LIMIT_CALLS = 36
RATE_LIMIT_PERIOD = 2.0

#: 单次请求时间跨度硬上限（§2.1：超过报「时间跨度不能超过10年」）
MAX_YEARS_PER_REQUEST = 10

#: 网络超时（秒）与重试
TIMEOUT_SECONDS = 30.0
MAX_RETRIES = 3
RETRY_BACKOFF_BASE = 1.5  # 指数退避：1.5s, 2.25s, 3.375s

#: 429 退避（§四）
BACKOFF_429_SECONDS = 5.0
BACKOFF_429_MAX_SECONDS = 120.0

# ---------------------------------------------------------------- 缓存

#: §四：日频 24h、财报 7 天
CACHE_TTL_SECONDS = {
    "fundamental": 24 * 3600,
    "fs": 7 * 24 * 3600,
    "index": 7 * 24 * 3600,
    "tracking-fund": 7 * 24 * 3600,
}
CACHE_TTL_DEFAULT = 24 * 3600

# ---------------------------------------------------------------- 字段白名单

#: §3.1 / Q17：估值口径当前只用 mcw（ew 待办）
VALUATION_METRICS = ("pe_ttm.mcw", "pb.mcw", "ps_ttm.mcw")

#: 点位与全收益（§3.5.4）。r_cp 实测起点 2012-08-31，港美股无
PRICE_METRICS = ("cp",)
TOTAL_RETURN_METRICS = ("r_cp",)

#: 股息率（Q18：字段真名 dyr.mcw，不是 dyr）
DIVIDEND_METRICS = ("dyr.mcw",)

#: §3.5.3 / Q27：总市值**只作除数项**的输入（Δln(cp) − Δln(mc)）。
#: 不进任何收益展示（Q28），不作归因左端（Q26）。
#: 没有它除数项整列是空的 —— 方案要求「每套 Δln(除数项) 单列披露」，
#: 取数列里少一个 mc，报告就只能在那一列写「—」，等于漏了一个必披露项。
MARKET_CAP_METRICS = ("mc",)

#: 日频取数默认字段集
DAILY_METRICS = (*PRICE_METRICS, *TOTAL_RETURN_METRICS, *VALUATION_METRICS,
                 *DIVIDEND_METRICS, *MARKET_CAP_METRICS)

#: 财务原始字段按 area 由 financial_fields 唯一映射（CN/HK/US 字段不同，
#: 不得再用一份全市场统一清单）。估值倍数仍直接取 VALUATION_METRICS 成品。

# ---------------------------------------------------------------- 区域路由

@dataclass(frozen=True)
class AreaRoute:
    """按 areaCode 分发的路由（§五：cn_router / hk_router / us_router）。"""

    area: str
    #: 接口路径前缀，如 /api/cn/index/fundamental
    prefix: str
    #: 财务子类型（E33：cn/hk → hybrid；us → non_financial）
    fs_subtype: str
    #: 是否有全收益 r_cp（§3.5.4：港美股无）
    has_total_return: bool
    #: 是否有可用的归母口径权益字段（历史元数据；字段选择以 financial_fields 为准）
    has_parent_equity: bool
    #: 指数代码示例（供自检）
    sample_code: str
    #: 交易日历是否与 A 股一致（§五：分市场日历）
    calendar: str
    #: 计价货币（§3.14.3：跨市场未做汇率处理，须标注）
    currency: str

    @property
    def fundamental_url(self) -> str:
        return f"{BASE_URL}/api/{self.prefix}/index/fundamental"

    @property
    def fs_url(self) -> str:
        return f"{BASE_URL}/api/{self.prefix}/index/fs/{self.fs_subtype}"

    @property
    def index_url(self) -> str:
        return f"{BASE_URL}/api/{self.prefix}/index"

    @property
    def tracking_fund_url(self) -> str:
        return f"{BASE_URL}/api/{self.prefix}/index/tracking-fund"

    @property
    def constituents_url(self) -> str:
        return f"{BASE_URL}/api/{self.prefix}/index/constituents"

    def fs_url_for(self, fs_table_type: str | None = None) -> str:
        """按**指数自己的**报表类型拼财务接口地址（v38 修正）。

        ⚠️ 为什么不能只按市场硬编码 `fs_subtype`：
           §五 的路由表原写「cn/hk → hybrid」，实测（2026-10-18）**错**。
           `CS创新药`(931152) 是 `non_financial` 指数，走 `/fs/hybrid` 返回
           `data=[]`；走 `/fs/non_financial` 正常返回 33 期。
           而 `沪深300`(000300) 反过来：`hybrid` 有 42 期、`non_financial` 未必。
           → **报表类型是逐指数的属性，不是市场的属性。**
           指数的 `fsTableType` 就在清单接口里（`index_universe` 的 `fs_table_type`），
           取数层把它传进来即可，不需要任何猜测。

        传 `None` 时退回该市场的默认值（历史行为），仅供未解析到清单的场合兜底。
        """
        sub = (fs_table_type or self.fs_subtype or "").strip()
        return f"{BASE_URL}/api/{self.prefix}/index/fs/{sub}"

    @property
    def fin_metrics(self) -> tuple[str, ...]:
        import financial_fields
        return financial_fields.fin_metrics(self.area)

    @property
    def tracking_fund_extra_fields(self) -> tuple[str, ...]:
        """跟踪基金**方案要求**、而接口未必给的字段（E38 实测只有 6 个基础字段）。

        字段定义在 `TRACKING_FUND_FIELDS`（唯一一处）；这里只是方便按 route 取用。
        取数层拿实际返回的键去比对，缺哪个就在报告里明写「接口无此字段」，
        而不是打一排 `—` 让人误判成取数失败。
        """
        return TRACKING_FUND_EXTRA_FIELDS


#: §3.14.2 要求报告的基金字段 → 接口里**可能**用的别名（含方案名本身）。
#: **这是一张表，不许第二处定义**（架构复核意见 E：真值定义分裂）。
#:   · 取数层拿「实际返回的键」去比对，判哪些字段接口根本没给；
#:   · 编排层 `_map_funds` 按同一张表的别名顺序取值。
#: 以前两处各写一份（config 一份、run.py 一份候选名），哪天接口真返回 `aum`，
#: 报告仍会写「接口无此字段」——结论正确纯属巧合。
TRACKING_FUND_FIELDS: dict[str, tuple[str, ...]] = {
    "code": ("stockCode", "code", "fundCode"),
    "name": ("name", "fundName", "shortName"),
    "type": ("type", "fundType", "category"),
    "size": ("size", "aum", "scale", "netAsset"),
    "fee": ("fee", "manageFee", "totalFee", "feeRate"),
    "tracking_error": ("trackingError", "tracking_error", "te"),
    "date": ("date", "latestDate", "dataDate"),
}

#: 方案要求、实测在开放接口里**不存在**的字段（E38）。从上面那张表派生，不另写一份。
TRACKING_FUND_EXTRA_FIELDS: tuple[str, ...] = ("size", "fee", "tracking_error", "date")

ROUTES: dict[str, AreaRoute] = {
    "cn": AreaRoute(
        area="cn", prefix="cn", fs_subtype="hybrid",
        has_total_return=True, has_parent_equity=True,
        sample_code="000300", calendar="cn", currency="CNY",
    ),
    "hk": AreaRoute(
        area="hk", prefix="hk", fs_subtype="hybrid",
        has_total_return=False, has_parent_equity=True,
        sample_code="HSI", calendar="hk", currency="HKD",
    ),
    "us": AreaRoute(
        area="us", prefix="us", fs_subtype="non_financial",
        has_total_return=False, has_parent_equity=False,
        sample_code=".INX", calendar="us", currency="USD",
    ),
}


def route_of(area: str) -> AreaRoute:
    """取区域路由；未知区域直接报错，不静默兜底。"""
    key = (area or "").strip().lower()
    if key not in ROUTES:
        raise ValueError(f"未知 areaCode：{area!r}；可选 {sorted(ROUTES)}")
    return ROUTES[key]


def route_of_code(code: str) -> AreaRoute:
    """按指数代码形态推断区域（严格规则，认不出就报错）。

    - `.` 开头 → us（如 .INX）
    - 纯数字 → cn（如 000300、399006）
    - 纯 ASCII 大写字母/数字组合 → hk（如 HSI、HSCEI、HSTECH）
    - 其他（含中文、空格、小写混排）→ 报错，**不做模糊猜测**

    ⚠️ 曾经的实现用 `c.isalnum() and c.upper() == c` 兜底，导致中文「不存在的指数」
       被误判成港股代码，一路去取数才发现失败。误判比报错危险得多。
    """
    c = (code or "").strip()
    if not c:
        raise ValueError("指数代码为空")
    if c.startswith("."):
        return ROUTES["us"]
    if c.isdigit():
        return ROUTES["cn"]
    # 必须是纯 ASCII、且不含小写字母
    if c.isascii() and any(ch.isalpha() for ch in c) and not any(ch.islower() for ch in c):
        return ROUTES["hk"]
    raise ValueError(
        f"无法判断指数代码区域：{code!r}（既不是纯数字的 A 股代码，"
        f"也不是全大写字母的港股代码，也不以 . 开头）")


# ---------------------------------------------------------------- 终端编码

class _AsciiSafeStream:
    """把 emoji 转成 ASCII 标记的 stdout/stderr 代理（`IIA_NO_EMOJI=1` 时启用）。

    为什么需要：v78 已用 UTF-8 输出解决「崩不崩」；但有些终端/日志系统仍会显示
    乱码（GBK 老控制台、CI 日志采集）。本代理只改**输出显示**，不改文件内容/报告 HTML。
    中文等非 emoji 字符原样保留。
    """

    _MAP = {
        "✅": "[OK]", "✔": "[OK]", "✓": "[OK]",
        "❌": "[X]", "✖": "[X]", "✗": "[X]",
        "⚠️": "[!]", "⚠": "[!]",
        "🔁": "[~]", "➡️": "->", "➡": "->", "→": "->",
        "🔑": "[key]", "💡": "[i]", "📌": "[*]", "🧩": "[+]",
    }

    def __init__(self, stream):
        self._stream = stream

    def write(self, s):  # noqa: ANN001
        return self._stream.write(self._translate(s))

    def __getattr__(self, name):
        return getattr(self._stream, name)

    @classmethod
    def _translate(cls, s: str) -> str:
        for k, v in cls._MAP.items():
            s = s.replace(k, v)
        out = []
        for ch in s:
            o = ord(ch)
            # 常见 emoji / 杂项符号区：替换为 [?]；中文与常规标点原样保留
            if (0x1F000 <= o <= 0x1FAFF) or (0x2600 <= o <= 0x27BF) \
                    or (0x2B00 <= o <= 0x2BFF) or o == 0xFE0F:
                out.append("[?]")
            else:
                out.append(ch)
        return "".join(out)


def _no_emoji() -> bool:
    import os
    return os.environ.get("IIA_NO_EMOJI", "").strip().lower() in ("1", "true", "yes", "on")


def ensure_utf8_stdio() -> None:
    """把 stdout/stderr 切到 UTF-8，避免中文 Windows（GBK）下 emoji/生僻字崩溃。

    v78 修：仓库有 330 处 emoji 输出、0 处 reconfigure。实测：
      · `python selfcheck.py | ...` 在中文 Windows 直接 UnicodeEncodeError；
      · 外部脚本用管道调 selfcheck（capture_output），于是**自检永远红**；
      · DSH/CI 抓 stdout 同理。这是「跨平台」做不到的最底层原因之一。

    幂等；非 tty / 被重定向的流同样处理。失败不抛出（老 Python / 被替换的流）。
    """
    import sys
    if _no_emoji():
        # 先包代理再 reconfigure 会丢编码；顺序：reconfigure 真实流 → 再包。
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            pass
    if _no_emoji():
        for name in ("stdout", "stderr"):
            cur = getattr(sys, name)
            if not isinstance(cur, _AsciiSafeStream):
                setattr(sys, name, _AsciiSafeStream(cur))


# ---------------------------------------------------------------- token

class TokenMissing(RuntimeError):
    """没有任何可用的 token 配置。"""


def _token_files() -> tuple:
    """读 token 时的文件候选顺序。

    v52 的来源：`token_pool` 是「谁是当前 token」的唯一权威（它要轮换），
    所以只要它被 import 过，就以它的 `MAIN` 为准。
    这样测试把 `token_pool` 指到临时目录时，**取数路径也跟着隔离**——
    否则会出现「换了 token 但请求里还是真实的那个」，
    测试看着失败、实际是真的在用线上凭据，比测试失败本身更糟。
    """
    try:
        import token_pool
        extra = (token_pool.MAIN,)
    except Exception:  # noqa: BLE001 - 没有这个模块时退回静态候选
        extra = ()
    out = []
    for p in extra + tuple(TOKEN_FILE_CANDIDATES) + TOKEN_JSON_CANDIDATES:
        if p not in out:
            out.append(p)
    return tuple(out)


def _token_from_file(p: Path) -> str:
    """从一个候选文件里取 token。空串表示这个文件没有可用 token。

    v78：支持 `.json`（`{"token": "..."}`，第三方工具的通用格式）。
    

    ⚠️ 为什么不能「读出来 strip 一下就返回」：`~/.lixinger_secrets` 是
    `lixinger_tokens=T1,T2` 这种 `KEY=VALUE` 镜像，不是裸 token。
    v72 之前 `read_token()` 只读 `~/.lixinger_token`，所以这个区别一直没暴露；
    一旦把镜像加进候选（v72 必须加，见 `TOKEN_FILE_CANDIDATES` 的注释），
    不区分格式就会把整行 `lixinger_tokens=abc,…` 当成 token 发出去，
    服务端回的不是 401 而是「参数不合法」——**错误信息会指错方向**，
    让人以为是 token 本身坏了。

    所以这里按格式分两路：
      · 存在 `lixinger_tokens=...` 镜像行 → 与 `token_pool.shadow_tokens()` 同规则：
        跳过注释/空行/其它键，取第一颗逗号分隔的非空 token；
      · 其它裸 token 文件（`~/.lixinger_token` 老格式或标准池 `~/.lixinger_tokens`）
        → 与 `token_pool._read_lines()` 同规则：逐行跳过空行/`#` 注释，取**第一行**，
        不能把整份文件（含注释和后续 token）当成一颗 token（v393 评审 M-01）。
    """
    try:
        # v393 残余 L-04/BOM：Windows 记事本等工具可能写入 UTF-8 BOM，必须用
        # utf-8-sig 读取，否则裸 token 会带 \ufeff 前缀、JSON 直接解析失败。
        raw = p.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return ""
    if p.suffix.lower() == ".json":
        try:
            obj = json.loads(raw)
        except ValueError:
            return ""
        if isinstance(obj, dict):
            for key in ("token", "lixinger_token", "access_token"):
                v = obj.get(key)
                if isinstance(v, str) and v.strip():
                    return v.strip()
        return ""
    lines = [line.strip() for line in raw.splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    mirror_seen = False
    for line in lines:
        # 镜像行允许 `lixinger_tokens = T1,T2` 这样的空白；键仍必须是这个精确名字。
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        if key not in ("lixinger_tokens", "lixinger_saved_at"):
            continue
        mirror_seen = True
        if key != "lixinger_tokens":
            continue
        for t in val.split(","):
            t = t.strip()
            if t:
                return t
    if mirror_seen:
        # 有镜像键但没有任何 token：不能退回去把 `lixinger_tokens=` 或
        # `lixinger_saved_at=...` 当裸 token 返回，交给下一个候选文件。
        return ""
    # 裸 token 文件：与 token_pool._read_lines 一致，逐行取第一条非空非注释行。
    # 旧实现 `return raw.strip()` 会把多行池文件连同注释/换行整份返回成一颗 token。
    return lines[0] if lines else ""


def read_token(*, allow_restore: bool = True) -> str:
    """按 §四 第①层优先级读 token：环境变量 > `token_pool` 的候选文件。

    **这里只读配置，不验证有效性**。有效性必须由真实请求判定
    （见 data_source.HealthCheck）——「有 token 文件」≠「token 能用」。

    v56：候选里已删掉仓库根目录的 `token.txt`。理由见上方 `TOKEN_FILE_CANDIDATES`：
    同一件事有两个来源，改一处不会生效，而且不会有任何地方报错。

    v72（E94）：不再「取第一个存在的文件」，而是**逐个试到取出一颗非空 token**。
    起因是自动恢复只写镜像、而镜像格式不是裸 token：若仍按「第一个存在的就返回」，
    镜像存在但解析为空时会直接抛 `TokenMissing`，看起来像「什么都没恢复」。
    逐个试的成本只是多读一两个小文件，换来的是「恢复了就一定用得上」。

    allow_restore=False 时只读现有凭据，不触发自动恢复；安全扫描等非分析调用
    必须用它，避免把分析入口专用的恢复动作带到别处。
    """
    env = os.environ.get(TOKEN_ENV, "").strip()
    if env:
        return env
    # v52：`token_pool` 可能已被运行期改过路径（测试隔离靠这个），优先走它
    for p in _token_files():
        val = _token_from_file(p)
        if val:
            return val
    restore_note = ""
    if allow_restore:
        try:
            import token_restore
            ok, restore_note = token_restore.restore_for_analysis_once()
        except Exception as e:  # noqa: BLE001 - 恢复失败不能吞掉原始缺 token 错误
            ok, restore_note = False, f"{type(e).__name__}: {e}"
        if ok:
            env = os.environ.get(TOKEN_ENV, "").strip()
            if env:
                return env
            for p in _token_files():
                val = _token_from_file(p)
                if val:
                    return val
            restore_note = f"{restore_note}；恢复后仍读不到可用 token"
    msg = (
        f"未找到理杏仁 token。请设置环境变量 {TOKEN_ENV}，"
        f"或写入 {' 或 '.join(str(p) for p in tuple(TOKEN_FILE_CANDIDATES) + tuple(TOKEN_JSON_CANDIDATES))}"
    )
    if restore_note:
        msg += f"；自动恢复未成功：{restore_note}"
    raise TokenMissing(msg)


def token_status() -> dict[str, Any]:
    """token 配置状态（不含 token 本身，可安全打印/入报告）。"""
    env = bool(os.environ.get(TOKEN_ENV, "").strip())
    files = [str(p) for p in tuple(TOKEN_FILE_CANDIDATES) + tuple(TOKEN_JSON_CANDIDATES)
             if p.is_file()]
    try:
        tok = read_token()
        has = True
        hint = f"{tok[:4]}…{tok[-4:]}" if len(tok) > 12 else "（过短）"
    except TokenMissing:
        has, hint = False, ""
    return {
        "configured": has,
        "source": "env" if env else ("file" if files else "none"),
        "files": files,
        "hint": hint,
    }


# ---------------------------------------------------------------- 声明文本

#: §六 段1：三项固定声明，不可折叠、不可省略
DECLARATIONS = (
    "名义 N 是「多少天」：每个落入该档的交易日都算 1 个样本。有效 N 是「大约几次独立机会」："
    "相邻交易日都买入、持有期重叠，不能算独立实验。"
    "有效 N ＝ 样本时间跨度 ÷ 持有期，用来折算独立次数；"
    "95% 区间只在「可重抽块 ≥10」时披露（块数太少、bootstrap 不稳）；有效 N < 30 标「仅供参考」。"
    "10/30 是经验披露阈值，不是统计保证。区间用 block bootstrap（按时间块重抽）估计。",
    "分位为「扩张窗口」：自数据起点累积、累计有效观测（非缺失、非零）达到 100 个后开始输出"
    "（不是「近 100 日滚动」）；PC估值排序为非负值在前、负值在后、同号内数值升序，"
    "负值按更高估值处理；财务分位 20 季度暖机、仍按自然升序；均为本方案自定义口径，非理杏仁官方口径。",
    "指数不可直接交易，未计隔夜跳空、冲击成本与 ETF 跟踪误差；历史统计不构成任何投资建议。",
)


@dataclass
class RunConfig:
    """一次运行的全部可调项。默认值全部来自方案定论，改动即偏离方案。"""

    area: str | None = None
    #: 是否用缓存（False 则强制重新取数）
    use_cache: bool = True
    #: 是否允许在无网络/无 token 时用缓存降级（§四 第②层）
    allow_degraded: bool = True
    #: block bootstrap 重抽次数（§3.9）
    bootstrap_rounds: int = 1000
    #: 随机种子，保证可复现
    seed: int = 20250101
    #: 报告输出目录
    out_dir: Path = field(default_factory=lambda: REPORTS_DIR)
    #: 是否强制只用合成数据（自检/离线演示用，报告须显著标注）
    synthetic: bool = False

    def cache_root(self) -> Path:
        return CACHE_DIR


# v464 P1a-raw：任何导入 config 的进程按环境变量启用真实 HTTP 事务记录器（未设置时不生效）。
try:  # noqa: SIM105
    import p1a_trace as _p1a_trace
    _p1a_trace.install_from_env()
except Exception:  # noqa: BLE001
    pass
