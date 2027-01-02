"""③ 数据层：令牌桶(36/2s) + 10 年分片 + 429 退避 + 401 降级（方案 §五 L510）

对照 §2.1 与 §四 的每一条硬约束，这个文件就是它们的代码形态：

| 方案要求 | 本文件落点 |
|---|---|
| 域名 open.lixinger.com | config.BASE_URL |
| 必须 Accept-Encoding: gzip | config.REQUIRED_HEADERS，缺则不发出请求 |
| stockCodes 复数数组 | fetch_fundamental 强制 list |
| stockCode 单数（tracking-fund） | fetch_tracking_funds 用单数 |
| 单次最多 10 年 | split_by_years() 硬切分 |
| 36 次 / 2 秒 | TokenBucket |
| 429 → 退避 | _post 内 backoff |
| 401 → 降级缓存 + 标注截止日 | FetchResult.degraded |

设计原则：**取不到数就叫取不到，绝不伪造**。任何一步失败都写进 FetchResult，
由上层决定显示「数据不足 + 原因」（§六 失败降级），而不是让整份报告静默残缺。
"""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

import config
from contracts import ContractError, normalize_daily, normalize_fin, DailyPoint, FinPoint


# ---------------------------------------------------------------- 令牌桶

class TokenBucket:
    """36 次 / 2 秒的滑窗限流（§2.1 / E3 / Q20）。

    用滑窗而不是「每 2 秒清零」的计数器：后者会在窗口边界产生 72 次突发。
    """

    def __init__(self, calls: int = config.RATE_LIMIT_CALLS,
                 period: float = config.RATE_LIMIT_PERIOD) -> None:
        self.calls = calls
        self.period = period
        self._stamps: deque[float] = deque()
        self._lock = threading.Lock()
        self.total_slept = 0.0

    def acquire(self) -> None:
        # 限流桶是全进程单例；--workers>1 时多线程共享，必须串行判窗+入队。
        with self._lock:
            now = time.monotonic()
            while self._stamps and now - self._stamps[0] >= self.period:
                self._stamps.popleft()
            if len(self._stamps) >= self.calls:
                wait = self.period - (now - self._stamps[0]) + 0.01
                if wait > 0:
                    time.sleep(wait)
                    self.total_slept += wait
                now = time.monotonic()
                while self._stamps and now - self._stamps[0] >= self.period:
                    self._stamps.popleft()
            self._stamps.append(time.monotonic())


BUCKET = TokenBucket()


# ---------------------------------------------------------------- 结果容器

@dataclass
class FetchResult:
    """一次取数的结果。**正确性信息与数据同在**，不允许只传 data。"""

    ok: bool = False
    data: list[dict[str, Any]] = field(default_factory=list)
    #: 已规整的日频/财务对象（按需填充）
    daily: list[DailyPoint] = field(default_factory=list)
    fin: list[FinPoint] = field(default_factory=list)
    fin_stats: dict[str, int] = field(default_factory=dict)
    #: 实际取到的数据截止日（降级时很重要）
    data_through: dt.date | None = None
    #: 是否降级（缓存兜底）
    degraded: bool = False
    #: 是否来自缓存
    from_cache: bool = False
    #: 人类可读的失败原因；ok=True 时为空
    reason: str = ""
    #: 分片明细，供报告披露
    chunks: list[tuple[str, str, int]] = field(default_factory=list)
    #: 接口**实际返回**的字段名（跟踪基金用）。空 = 未探测
    fields_present: list[str] = field(default_factory=list)
    #: 方案要求、但接口根本没返回的字段 → 报告要写「接口无此字段」而非「—」
    missing_fields: list[str] = field(default_factory=list)
    #: 财务实际用的报表类型（non_financial / hybrid / …）。报告「数据状态」要写。
    fs_table_type: str = ""
    #: 报表类型被枚举/纠正时的说明。空 = 首选类型直接取到了，无话可说。
    fs_route_note: str = ""

    def fail(self, reason: str) -> "FetchResult":
        self.ok = False
        self.reason = reason
        return self

    def note_through(self) -> None:
        ds = [d for d in (str(r.get("date", ""))[:10] for r in self.data) if d]
        if ds:
            try:
                self.data_through = dt.date.fromisoformat(max(ds))
            except ValueError:
                pass


# ---------------------------------------------------------------- 分片

def split_by_years(start: dt.date, end: dt.date,
                   max_years: int = config.MAX_YEARS_PER_REQUEST
                   ) -> list[tuple[dt.date, dt.date]]:
    """按 ≤ max_years 年硬切分（§2.1：单次最多 10 年）。

    相邻分片**首尾相接不重叠**（上一片 end = 下一片 end + 1 天），
    避免分片重叠造成重复行（D7）。
    """
    if start > end:
        return []
    out: list[tuple[dt.date, dt.date]] = []
    cur = start
    while cur <= end:
        try:
            nxt = cur.replace(year=cur.year + max_years)
        except ValueError:  # 2/29
            nxt = cur.replace(year=cur.year + max_years, day=28)
        chunk_end = min(end, nxt - dt.timedelta(days=1))
        out.append((cur, chunk_end))
        cur = chunk_end + dt.timedelta(days=1)
    return out


# ---------------------------------------------------------------- 缓存

def _cache_path(kind: str, area: str, code: str) -> Path:
    """§四：cache/{area}/{code}/{kind}.json"""
    safe = code.replace("/", "_").replace(".", "_dot_")
    return config.CACHE_DIR / kind / area / f"{safe}.json"


def _read_cache(kind: str, area: str, code: str,
                ttl: float) -> dict[str, Any] | None:
    p = _cache_path(kind, area, code)
    if not p.is_file():
        return None
    try:
        age = time.time() - p.stat().st_mtime
        if age > ttl:
            return None
        raw = p.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None


def _write_cache(kind: str, area: str, code: str, payload: dict[str, Any]) -> None:
    """写本层缓存（`cache/{kind}/{area}/{code}.json`，带 saved 时间戳），
    **并**镜像一份行列表到预计算层约定的路径（`cache/{area}/{code}/{kind}.json`）。

    为什么要镜像：`--offline` 走 `precompute.load()`，它按 §四 分区路径 + 纯行列表
    读。以前两个路径不一致，联网跑完立刻 `--offline` 会报「缓存里没有数据」，
    离线复核形同虚设。兼容责任放在**写入方**（架构复核意见 A），
    读取方因此可以只认一种路径、一种格式。
    """
    p = _cache_path(kind, area, code)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    blob = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if kind in ("fundamental", "raw_fundamental"):
        with gzip.open(tmp, "wb", compresslevel=1) as f:
            f.write(blob)
    else:
        tmp.write_bytes(blob)
    tmp.replace(p)

    rows = payload.get("data") if isinstance(payload, dict) else payload
    if isinstance(rows, list):
        # M-13：所有 kind（含 fs）都写主缓存 sidecar，并绑定整行内容哈希
        # content_sha256；fundamental/raw_fundamental 另保留旧 rows_hash 供既有
        # distribution/daily 签名使用（不改变其字段口径）。
        dates = [_row_date(r) for r in rows if isinstance(r, dict) and _row_date(r)]
        meta_path = p.with_name(p.name + ".meta.json")
        meta: dict[str, Any] = {
            "last_data_date": max(dates).isoformat() if dates else "",
            "rows": len(rows),
        }
        try:
            from precompute import rows_content_hash
            meta["content_sha256"] = rows_content_hash(rows)
        except Exception:                      # noqa: BLE001
            pass
        if kind in ("fundamental", "raw_fundamental"):
            h = hashlib.sha256()
            for r in rows:
                if not isinstance(r, dict):
                    continue
                h.update(str(r.get("date") or "")[:10].encode())
                for f in ("cp", "pe_ttm.mcw", "pb.mcw", "ps_ttm.mcw"):
                    h.update(b"|" + repr(r.get(f)).encode())
                h.update(b"\n")
            meta["rows_hash"] = h.hexdigest()
        try:
            mtmp = meta_path.with_name(f"{meta_path.name}.{os.getpid()}.tmp")
            mtmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            mtmp.replace(meta_path)
        except OSError:
            pass
    if isinstance(rows, list) and rows and os.environ.get("IIA_CACHE_MIRROR", "1") != "0":
        # 交给预计算层自己的写函数，**格式只有一处定义**（parquet/json 都能写）。
        # 这里若自己序列化，就会出现第三份「行列表长什么样」的定义。
        from precompute import write_rows_for
        try:
            write_rows_for(area, code, kind, rows)
        except OSError:
            # 镜像失败不该拖垮主流程：联网模式下数据已经拿到手了
            pass
    elif isinstance(rows, list) and rows:
        # M-06：镜像开关关闭时全新缓存仍不建镜像目录（保持既有行为）；但若旧
        # 镜像/旧 .done 已存在（例如先 save 过），必须同步新内容哈希或更新标记，
        # 否则旧镜像/旧 .done 会遮蔽刚写入的主缓存，离线读误报篡改。
        try:
            import precompute
            mirror_path = precompute._paths(area, code, kind)[0]
            if mirror_path.is_file():
                try:
                    precompute.write_rows_for(area, code, kind, rows)
                except OSError:
                    pass
            else:
                old_done = precompute.read_done(area, code, kind)
                if old_done is not None:
                    precompute.mark_done(area, code, kind, len(rows),
                                         span=old_done.span,
                                         content_sha256=precompute.rows_content_hash(rows))
        except Exception:  # noqa: BLE001
            pass


def _row_date(row: dict[str, Any]) -> dt.date | None:
    """从一行原始数据里取日期（理杏仁日频用 `date`）。取不到返回 None，不猜。"""
    v = row.get("date") if isinstance(row, dict) else None
    if not v:
        return None
    try:
        return dt.date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _meaningful_daily_row(row: dict[str, Any]) -> bool:
    """至少有一个核心行情/估值字段，才不是 `date+stockCode` 占位行。"""
    return any(row.get(k) not in (None, "") for k in
               ("cp", "r_cp", "pe_ttm.mcw", "pb.mcw", "ps_ttm.mcw"))


def _merge_daily_rows(old: list[dict[str, Any]],
                      new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按日期合并两批日频行：**新行覆盖旧行**，返回按日期升序。

    v81：增量缓存的核心。旧实现每次从 2005 重拉全量（06-data P0-1：
    `_read_cache` 只在降级分支被调用，正常路径「只写不读」）。现在先读本机缓存，
    只补「最后一天之后」的尾巴，再用本函数拼接，保证不重复、不乱序。
    """
    by_date: dict[dt.date, dict[str, Any]] = {}
    for row in list(old) + list(new):
        d = _row_date(row)
        if d is not None:
            by_date[d] = row
    return [by_date[d] for d in sorted(by_date)]


# ---------------------------------------------------------------- HTTP

class _AuthFailed(Exception):
    """401：token 无效或过期。"""


class _Forbidden(Exception):
    """403：token 有效，但该市场/接口没有订阅额度。"""


class _RateLimited(Exception):
    """429。"""


class _NoData(Exception):
    """接口明确回「无数据」（不是错误）。"""


def _post(url: str, body: dict[str, Any], *, timeout: float = config.TIMEOUT_SECONDS
          ) -> dict[str, Any]:
    """发一次 POST。只处理协议层，不处理重试策略。"""
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=raw, headers=dict(config.REQUIRED_HEADERS),
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                payload = gzip.decompress(payload)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise _AuthFailed(_err_msg(e)) from e
        if e.code == 403:
            raise _Forbidden(_err_msg(e)) from e
        if e.code == 429:
            raise _RateLimited(_err_msg(e)) from e
        raise RuntimeError(f"HTTP {e.code}：{_err_msg(e)}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络错误：{e.reason}") from e

    try:
        obj = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise RuntimeError(f"返回非 JSON：{payload[:200]!r}") from e

    if not isinstance(obj, dict):
        raise RuntimeError(f"返回结构异常：{type(obj).__name__}")

    # 理杏仁的错误约定：code==1 或 data 存在为成功；否则 error 里有信息
    err = obj.get("error")
    if err:
        name = str(err.get("name") or "")
        msg = str(err.get("message") or "")
        if "Unauthorized" in name:
            raise _AuthFailed(msg)
        if "NoData" in name or "no data" in msg.lower():
            raise _NoData(msg)
        raise RuntimeError(f"{name}：{msg}")
    return obj


def _err_msg(e: urllib.error.HTTPError) -> str:
    try:
        body = e.read()
        if e.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        o = json.loads(body.decode("utf-8"))
        if isinstance(o, dict) and o.get("error"):
            return str(o["error"].get("message") or o["error"])
        return str(o)[:200]
    except Exception:
        return e.reason or ""


def _request_with_retry(url: str, body: dict[str, Any]) -> dict[str, Any]:
    """加重试与退避：429 长退避、其他错误指数退避、401 立即抛出给上层降级。"""
    last: Exception | None = None
    backoff_429 = config.BACKOFF_429_SECONDS
    for attempt in range(config.MAX_RETRIES):
        BUCKET.acquire()
        try:
            return _post(url, body)
        except _AuthFailed:
            raise
        except _Forbidden:
            raise
        except _NoData:
            raise
        except _RateLimited as e:
            last = e
            time.sleep(min(backoff_429, config.BACKOFF_429_MAX_SECONDS))
            backoff_429 *= 2
        except Exception as e:  # noqa: BLE001 - 需要覆盖网络/解析/HTTP 各类
            last = e
            if attempt < config.MAX_RETRIES - 1:
                time.sleep(config.RETRY_BACKOFF_BASE ** attempt)
    raise RuntimeError(f"重试 {config.MAX_RETRIES} 次仍失败：{last}")


class DataSource:
    """取数门面。所有对理杏仁的访问都必须经过这里。"""

    @staticmethod
    def _trim_rows(rows: list[dict[str, Any]], start: dt.date,
                   end: dt.date) -> list[dict[str, Any]]:
        out = []
        for r in rows:
            d = _row_date(r)
            if d is not None and start <= d <= end:
                out.append(r)
        return out

    def __init__(self, token: str | None = None, *, use_cache: bool = True,
                 allow_degraded: bool = True) -> None:
        self.token = token
        self.use_cache = use_cache
        self.allow_degraded = allow_degraded
        self.last_error = ""
        self.calls = 0
        #: v52：本次运行已经换过几次 token（上限 config.MAX_TOKEN_ROTATIONS）
        self.rotations = 0
        #: 发生过的轮换事件，供报告/日志交代（不含 token 本体）
        self.rotate_log: list[str] = []
        #: 一开始就明确指定的 token（构造参数）不参与轮换——
        #: 调用方既然点名用这一颗，就说明它要的就是这一颗的行为
        self._pinned = bool(token)
        self._forbidden_urls: set[str] = set()

    # ---------------------------------------------------------- token

    def _tok(self) -> str:
        if self.token:
            return self.token
        # 凭据只从环境变量或本机私有的 token 文件读取。
        # 旧版公开仓库密文自动恢复入口已删除；缺失时由 config.read_token() 明确报错。
        self.token = config.read_token()
        return self.token

    def _rotate(self, bad: str, where: str) -> bool:
        """把 `bad` 记入死亡名单，换下一个 token。换到了返回 True。

        为什么不在这里重试、只负责「换」：重试属于 `_call` 的职责，
        这样每个调用点都走同一条路径，不会出现「某个接口忘了带重试」。
        """
        if self._pinned:
            return False
        if self.rotations >= config.MAX_TOKEN_ROTATIONS:
            self.rotate_log.append(f"{where}：已换满 {self.rotations} 次，不再换")
            return False
        import token_pool
        token_pool.mark_dead(bad)
        try:
            nxt = token_pool.rotate(bad)
        except token_pool.AllTokensDead as e:
            self.rotate_log.append(f"{where}：{e}")
            return False
        self.rotations += 1
        self.token = nxt
        self.rotate_log.append(
            f"{where}：{token_pool.fingerprint(bad)}… 返回 401，已换到 "
            f"{token_pool.fingerprint(nxt)}…（第 {self.rotations} 次）")
        return True

    def _call(self, url: str, body_of: Any) -> dict[str, Any]:
        """发一次请求，**401 时自动换 token 重试**（v52，方案 §4.3 L7）。

        `body_of` 是一个接收 token 返回 body 的函数，而不是现成的 body——
        因为 body 里嵌着 token 本身，换了 token 必须重建 body。
        这个签名是刻意的：如果传现成 body，换 token 就成了「换了个变量但请求里还是旧的」，
        这种错误不会报错，只会在日志里显示「换了」而服务端仍然 401。
        """
        if url in self._forbidden_urls:
            raise _Forbidden("403 已在本次运行熔断；跳过重复请求")
        while True:
            tok = self._tok()
            try:
                obj = _request_with_retry(url, body_of(tok))
                if not self._pinned:
                    import token_pool
                    token_pool.record_success(tok)
                return obj
            except _AuthFailed as e:
                if not self._rotate(tok, f"401@{url.rsplit('/', 1)[-1]}"):
                    raise _AuthFailed(
                        f"{e}；且无可换 token（{'；'.join(self.rotate_log[-1:]) or '池为空'}）"
                    ) from e
                # 换到了，用新 token 重试一次；再 401 会继续走本循环
            except _Forbidden as e:
                nxt = self._next_token(tok)
                if nxt:
                    self.token = nxt
                    self.rotate_log.append(
                        f"403@{url.rsplit('/', 1)[-1]}：无该市场权限，换 token 重试")
                    continue
                self._forbidden_urls.add(url)
                raise _Forbidden(f"403 额度/地区权限不足（无其他可用 token）：{e}") from e

    def _next_token(self, bad: str) -> str | None:
        """403 时找一颗不同的 token；不标死（额度问题不是失效）。"""
        import token_pool
        for t in token_pool.candidates():
            if t != bad:
                return t
        return None

    def health(self, code: str = "000300", area: str = "cn") -> tuple[bool, str]:
        """**真实请求一次**判定 token 是否可用。

        D3 教训：只检查「token 文件存在」会把过期当成可用，预检全绿而取数全 401。
        这里的 ok 只由服务端响应决定。

        v52：带自动轮换——第一颗 401 会自动换下一颗再试，
        所以「health 通过」现在意味着「**池里至少有一颗能用**」，而不是「主文件那颗能用」。
        """
        try:
            route = config.route_of(area)
            today = dt.date.today()
            start = (today - dt.timedelta(days=10)).isoformat()
            end = today.isoformat()
            self._call(route.fundamental_url, lambda t: {
                "token": t,
                "stockCodes": [code],
                "startDate": start,
                "endDate": end,
                "metricsList": ["cp"],
            })
            note = f"（本轮换过 {self.rotations} 次 token）" if self.rotations else ""
            return True, f"鉴权通过{note}"
        except _AuthFailed as e:
            return False, f"401 token 无效或已过期：{e}"
        except _NoData:
            return True, "鉴权通过（区间无数据）"
        except config.TokenMissing as e:
            return False, str(e)
        except Exception as e:  # noqa: BLE001
            return False, f"{type(e).__name__}：{e}"

    # ---------------------------------------------------------- 日频

    def fetch_fundamental(
        self,
        code: str,
        start: dt.date,
        end: dt.date,
        metrics: Sequence[str] = config.DAILY_METRICS,
        *,
        area: str | None = None,
        need_data: bool = False,
    ) -> FetchResult:
        """取日频行情+估值（§2.1）。

        · `stockCodes` **必须是数组**（Q19：写单数会被静默忽略并返回全部 520 只）
        · 按 10 年切片，片间不重叠
        · 401 → 若允许降级，读缓存并标 `degraded=True` + 数据截止日
        """
        route = config.route_of(area) if area else config.route_of_code(code)
        res = FetchResult()

        # 港股无 r_cp（§3.5.4），剔除避免接口报错
        use_metrics = [m for m in metrics
                       if route.has_total_return or m not in ("r_cp",)]
        raw_path = _cache_path("fundamental", route.area, code)
        if self.use_cache and not need_data:
            try:
                from stats import daily_cache
                _daily = daily_cache.load(route.area, code, start, end, raw_path)
                if _daily:
                    res.daily = _daily
                    res.ok = True
                    res.from_cache = True
                    res.note_through()
                    return res
            except Exception:  # noqa: BLE001
                pass

        # v81：增量缓存。读本机缓存，只补 last+1..end；已覆盖到 end 时 0 次调用。
        cached_rows: list[dict[str, Any]] = []
        fetch_start = start
        if self.use_cache:
            cached = _read_cache("fundamental", route.area, code, ttl=float("inf"))
            if cached and isinstance(cached.get("data"), list):
                cached_rows = [r for r in cached["data"] if isinstance(r, dict)
                               and _meaningful_daily_row(r)]
                dates = [_row_date(r) for r in cached_rows if _row_date(r)]
                last = max(dates) if dates else None
                first = min(dates) if dates else None
                front_gap = bool(first is not None and start < first)
                if last is not None:
                    if last >= end and not front_gap:
                        rows = self._trim_rows(cached_rows, start, end)
                        if not rows:
                            return res.fail("请求区间内无缓存数据")
                        try:
                            res.daily = normalize_daily(rows, code=code)
                        except ContractError as e:
                            return res.fail(str(e))
                        res.data = rows
                        res.ok = True
                        res.from_cache = True
                        res.note_through()
                        try:
                            from stats import daily_cache
                            daily_cache.save(route.area, code, start, end, raw_path, res.daily)
                        except Exception:  # noqa: BLE001
                            pass
                        return res
                    if front_gap:
                        fetch_start = start
                    elif last >= start:
                        fetch_start = last + dt.timedelta(days=1)

        chunks = split_by_years(fetch_start, end)
        rows: list[dict[str, Any]] = []
        for i, (cs, ce) in enumerate(chunks):
            try:
                obj = self._call(route.fundamental_url, lambda t, cs=cs, ce=ce: {
                    "token": t,
                    "stockCodes": [code],
                    "startDate": cs.isoformat(),
                    "endDate": ce.isoformat(),
                    "metricsList": use_metrics,
                })
                self.calls += 1
            except _NoData:
                res.chunks.append((cs.isoformat(), ce.isoformat(), 0))
                continue
            except _AuthFailed as e:
                return self._degrade("fundamental", route.area, code, res,
                                     f"401 鉴权失败：{e}", start=start, end=end)
            except Exception as e:  # noqa: BLE001
                return self._degrade("fundamental", route.area, code, res,
                                     f"{type(e).__name__}：{e}", start=start, end=end)
            got = obj.get("data") or []
            if isinstance(got, dict):
                got = [got]
            rows.extend(got)
            res.chunks.append((cs.isoformat(), ce.isoformat(), len(got)))

        rows = _merge_daily_rows(cached_rows, rows)
        rows = [r for r in rows if _meaningful_daily_row(r)]
        if not rows:
            return res.fail("日频数据全部是占位行（无 cp/估值字段）")
        # 缓存写全量，返回只给请求区间；--to 不得拿到未来数据，--from 不得提前。
        full_rows = list(rows)
        rows = self._trim_rows(full_rows, start, end)
        if not rows:
            return res.fail("请求区间内无日频数据")
        try:
            res.daily = normalize_daily(rows, code=code)
        except ContractError as e:
            return res.fail(str(e))

        res.data = list(rows)
        res.ok = True
        res.note_through()
        if self.use_cache:
            _write_cache("fundamental", route.area, code,
                         {"saved": dt.datetime.now().isoformat(), "data": full_rows})
            try:
                from stats import daily_cache
                daily_cache.save(route.area, code, start, end, raw_path, res.daily)
            except Exception:  # noqa: BLE001
                pass
        return res

    # ---------------------------------------------------------- 财务

    def fetch_fs(
        self,
        code: str,
        start: dt.date,
        end: dt.date,
        *,
        area: str | None = None,
        metrics: Sequence[str] | None = None,
        fs_table_type: str | None = None,
    ) -> FetchResult:
        """取季频财务（§3.6 / E33 / Q9）。

        子类型**按指数自己的报表类型**路由（v38 修正）：`931152 CS创新药` 是
        `non_financial`，走 `hybrid` 会拿到空数组；`000300` 反过来。类型由
        调用方从指数清单（`fs_table_type`）传入，识别不出时才退回市场默认值
        （cn/hk → hybrid；us → non_financial）。

        这一点写进报告：若首选的报表类型取空、而**其它类型有数**，说明路由可能
        选错，报告里会明写「已枚举报表类型，实际用的是 X」，不再谎称「接口没有」。
        """
        route = config.route_of(area) if area else config.route_of_code(code)
        res = FetchResult()
        use_metrics = list(metrics or route.fin_metrics)

        # ⚠️ 一开始就把「本次用的是哪个报表类型」记下来。
        #    v40 之前这行只在**枚举兜底**分支里写，主路径（首选类型一次就取到数）
        #    永远是空串 —— 后果是报告里「财务报表类型」那一行**从来不会出现**。
        #    这种 bug 特别难发现：功能链路完全正常（33 季数据都对），
        #    只是「交代清楚用了哪张表」这件本该做的事静默没做。
        #    凡是「只在一个分支里赋值、其余分支漏掉」的字段，都要按这个思路摆到分支外。
        res.fs_table_type = fs_table_type or route.fs_subtype

        chunks = split_by_years(start, end)
        rows: list[dict[str, Any]] = []
        for cs, ce in chunks:
            try:
                obj = self._call(route.fs_url_for(fs_table_type),
                                 lambda t, cs=cs, ce=ce: {
                                     "token": t,
                                     "stockCodes": [code],
                                     "startDate": cs.isoformat(),
                                     "endDate": ce.isoformat(),
                                     "metricsList": use_metrics,
                                 })
                self.calls += 1
            except _NoData:
                res.chunks.append((cs.isoformat(), ce.isoformat(), 0))
                continue
            except _AuthFailed as e:
                return self._degrade("fs", route.area, code, res,
                                     f"401 鉴权失败：{e}", start=start, end=end)
            except Exception as e:  # noqa: BLE001
                return self._degrade("fs", route.area, code, res,
                                     f"{type(e).__name__}：{e}", start=start, end=end)
            got = obj.get("data") or []
            if isinstance(got, dict):
                got = [got]
            rows.extend(got)
            res.chunks.append((cs.isoformat(), ce.isoformat(), len(got)))

        if not rows:
            # 首选报表类型取空了。不要再武断地写「超出免费额度」——
            # v38 实测：931152 走 hybrid 是空，走 non_financial 有 33 期，
            # 真实原因是**报表类型路由错**，不是额度。这里枚举一次，把真相写进报告。
            try:
                alt, alt_type = self._try_other_fs_types(
                    route, code, start, end, use_metrics, fs_table_type)
            except _AuthFailed as e:
                return self._degrade("fs", route.area, code, res,
                                     f"401 鉴权失败（枚举报表类型）：{e}", start=start, end=end)
            except Exception as e:  # noqa: BLE001
                return self._degrade("fs", route.area, code, res,
                                     f"枚举报表类型时网络/接口错误：{type(e).__name__}：{e}",
                                     start=start, end=end)
            if alt is not None:
                rows = alt
                res.fs_table_type = alt_type
                res.fs_route_note = (
                    f"报表类型已枚举：清单标注为「{fs_table_type or route.fs_subtype}」时返回 0 期，"
                    f"改用「{alt_type}」取到 {len(alt)} 期。")
            else:
                res.fs_table_type = fs_table_type or route.fs_subtype
                return res.fail(
                    f"接口未返回任何财务数据（已枚举全部报表类型均为 0 期，"
                    f"类型={fs_table_type or route.fs_subtype}）")

        res.fin, res.fin_stats = normalize_fin(
            rows, code=code, area=route.area)
        if not res.fin:
            return res.fail(f"财务记录全部因缺 reportDate 被丢弃：{res.fin_stats}")

        res.data = list(rows)
        res.ok = True
        res.note_through()
        if self.use_cache:
            _write_cache("fs", route.area, code,
                         {"saved": dt.datetime.now().isoformat(), "data": rows})
        return res

    def _try_other_fs_types(self, route, code: str, start: dt.date, end: dt.date,
                            metrics: Sequence[str], preferred: str | None
                            ) -> tuple[list[dict] | None, str]:
        """首选报表类型取空时，按顺序枚举其余类型，返回第一份有数的 `(rows, 类型)`。

        枚举顺序有讲究：**先清单标注的那个**（若调用方没传就先用市场默认），
        再其余。不做「哪个多取哪个」——只认第一个有数的，避免在多个类型都能返回
        数据时挑肥拣瘦、把口径搅乱。

        全部为 0 期才返回 `(None, "")`，由调用方如实报「接口没有」。
        """
        order = ["non_financial", "hybrid", "bank", "security", "insurance",
                 "other_financial", "reit"]
        first = (preferred or route.fs_subtype or "").strip()
        if first in order:
            order.remove(first)
            order.insert(0, first)
        total = 0
        for sub in order:
            got: list[dict] = []
            for cs, ce in split_by_years(start, end):
                try:
                    obj = self._call(route.fs_url_for(sub),
                                     lambda t, cs=cs, ce=ce: {
                                         "token": t,
                                         "stockCodes": [code],
                                         "startDate": cs.isoformat(),
                                         "endDate": ce.isoformat(),
                                         "metricsList": list(metrics),
                                     })
                    self.calls += 1
                except _AuthFailed:
                    raise                              # 鉴权问题不是「该类型不支持」
                except _NoData:
                    continue                           # 该类型无数据，换下一个
                except Exception as e:                 # noqa: BLE001
                    # 网络/HTTP/解析错误不是「该类型不支持」；继续枚举会白烧配额并误诊。
                    raise RuntimeError(f"{sub} 取数失败：{type(e).__name__}：{e}") from e
                data = obj.get("data") or []
                if isinstance(data, dict):
                    data = [data]
                got.extend(data)
            total += 1
            if got:
                return got, sub
        return None, ""

    # ---------------------------------------------------------- 元数据

    def fetch_index_meta(self, code: str, *, area: str | None = None) -> FetchResult:
        """取指数元数据（§3.14.1 编制方案 6 行表）。

        E28：接口**无** baseDate/basePoint，这两行必须人工补录，本函数不猜。
        """
        route = config.route_of(area) if area else config.route_of_code(code)
        res = FetchResult()
        try:
            obj = self._call(route.index_url, lambda t: {"token": t, "stockCodes": [code]})
            self.calls += 1
        except _NoData:
            return res.fail("元数据接口无此指数")
        except _AuthFailed as e:
            return self._degrade("index", route.area, code, res, f"401 鉴权失败：{e}")
        except Exception as e:  # noqa: BLE001
            return self._degrade("index", route.area, code, res,
                                 f"{type(e).__name__}：{e}")

        got = obj.get("data") or []
        if isinstance(got, dict):
            got = [got]
        if not got:
            return res.fail("元数据为空")
        res.data = list(got)
        res.ok = True
        if self.use_cache:
            _write_cache("index", route.area, code,
                         {"saved": dt.datetime.now().isoformat(), "data": got})
        return res

    def fetch_index_constituents(
        self, code: str, *, area: str | None = None, date: str = "latest"
    ) -> FetchResult:
        """取指数样本（Lixinger `/cn/index/constituents`）。

        返回样本股票代码列表；失败不抛，调用方按“成分数据不可用”降级。
        """
        route = config.route_of(area) if area else config.route_of_code(code)
        res = FetchResult()
        cache_kind = "constituents"
        if self.use_cache:
            cached = _read_cache(cache_kind, route.area, code, config.CACHE_TTL_DEFAULT)
            if cached:
                got = cached.get("data") if isinstance(cached, dict) else cached
                if isinstance(got, list) and got:
                    res.data = got
                    res.ok = True
                    return res
        try:
            obj = self._call(
                route.constituents_url,
                lambda t: {"token": t, "stockCodes": [code], "date": date},
            )
            self.calls += 1
        except _NoData:
            return res.fail("样本接口无此指数")
        except _AuthFailed as e:
            return res.fail(f"401 鉴权失败：{e}")
        except Exception as e:  # noqa: BLE001
            return res.fail(f"{type(e).__name__}：{e}")

        got = obj.get("data") or []
        if isinstance(got, dict):
            got = [got]
        rows: list[dict[str, Any]] = []
        for item in got if isinstance(got, list) else []:
            if not isinstance(item, dict):
                continue
            cons = item.get("constituents")
            if isinstance(cons, list):
                rows.extend(x for x in cons if isinstance(x, dict))
            elif item.get("stockCode"):
                rows.append(item)
        if not rows:
            return res.fail("样本为空")
        res.data = rows
        res.ok = True
        if self.use_cache:
            _write_cache(cache_kind, route.area, code,
                         {"saved": dt.datetime.now().isoformat(), "date": date, "data": rows})
        return res

    def fetch_tracking_funds(self, code: str, *, area: str | None = None) -> FetchResult:
        """取跟踪基金（§3.14.2）。优先读缓存；接口 403/失败时回退过期缓存并标 degraded。"""
        route = config.route_of(area) if area else config.route_of_code(code)
        res = FetchResult()

        def _pack(got, *, from_cache=False, degraded=False):
            res.data = list(got)
            res.ok = True
            res.from_cache = from_cache
            res.degraded = degraded
            have = set().union(*(set(r) for r in got if isinstance(r, dict))) if got else set()
            res.missing_fields = [
                f for f in config.TRACKING_FUND_EXTRA_FIELDS
                if not (set(config.TRACKING_FUND_FIELDS.get(f, (f,))) & have)]
            res.fields_present = sorted(have)
            return res

        if self.use_cache:
            cached = _read_cache("tracking", route.area, code,
                                 ttl=float(config.CACHE_TTL_SECONDS.get(
                                     "tracking", config.CACHE_TTL_DEFAULT)))
            got = (cached or {}).get("data") if isinstance(cached, dict) else None
            if isinstance(got, list) and got:
                return _pack(got, from_cache=True)

        try:
            obj = self._call(route.tracking_fund_url,
                             lambda t: {"token": t, "stockCode": code})
            self.calls += 1
        except _NoData:
            return res.fail("暂无跟踪基金数据")
        except _AuthFailed as e:
            return res.fail(f"401 鉴权失败：{e}")
        except Exception as e:  # noqa: BLE001
            cached = _read_cache("tracking", route.area, code, ttl=float("inf"))
            got = (cached or {}).get("data") if isinstance(cached, dict) else None
            if isinstance(got, list) and got:
                res.reason = f"{type(e).__name__}：{e}；使用本地缓存"
                return _pack(got, from_cache=True, degraded=True)
            return res.fail(f"{type(e).__name__}：{e}")

        got = obj.get("data") or []
        if isinstance(got, dict):
            got = [got]
        if not got:
            return res.fail("暂无跟踪基金数据")
        if self.use_cache:
            _write_cache("tracking", route.area, code,
                         {"saved": dt.datetime.now().isoformat(), "data": got})
        return _pack(got)

    # ---------------------------------------------------------- 降级

    def _degrade(self, kind: str, area: str, code: str,
                 res: FetchResult, reason: str, *,
                 start: dt.date | None = None,
                 end: dt.date | None = None) -> FetchResult:
        """§四 第②层：401/网络失败 → 读缓存，标注截止日。"""
        self.last_error = reason
        # token 缺失是配置错误，不是可用旧缓存替代的网络降级；由分析入口直接报错。
        if reason.startswith("TokenMissing："):
            return res.fail(reason)
        if not (self.allow_degraded and self.use_cache):
            return res.fail(reason)

        ttl = config.CACHE_TTL_SECONDS.get(kind, config.CACHE_TTL_DEFAULT)
        # 降级场景下**忽略 TTL**：过期缓存也比没有强，但要标明是旧数据
        cached = _read_cache(kind, area, code, ttl=float("inf"))
        if not cached or not cached.get("data"):
            return res.fail(f"{reason}；且无缓存可降级")

        rows = cached["data"]
        if kind == "fundamental":
            rows = [r for r in rows if isinstance(r, dict)
                    and _meaningful_daily_row(r)]
            if start is not None and end is not None:
                rows = self._trim_rows(rows, start, end)
        elif start is not None and end is not None:
            rows = [r for r in rows if isinstance(r, dict)
                    and (_row_date(r) is None or start <= _row_date(r) <= end)]
        if not rows:
            return res.fail(f"{reason}；缓存区间内无有效数据")
        saved = str(cached.get("saved", ""))[:19]
        try:
            if kind == "fundamental":
                res.daily = normalize_daily(rows, code=code)
            elif kind == "fs":
                route = config.route_of(area)
                res.fin, res.fin_stats = normalize_fin(
                    rows, code=code, area=route.area)
            res.data = list(rows)
        except ContractError as e:
            return res.fail(f"{reason}；缓存也不合规：{e}")

        res.ok = True
        res.degraded = True
        res.from_cache = True
        res.note_through()
        res.reason = f"{reason}；已降级使用 {saved} 保存的缓存，数据截止 {res.data_through}"
        return res


def probe_available_span(code: str, area: str | None = None,
                         *, token: str | None = None) -> dict[str, Any]:
    """探测该指数日频/财务数据的**真实可得起点**（不假设统一起点，§3.8）。

    逐年向前试探，遇到连续 2 年无数据即停，返回最早可取年份。
    结果写入报告「数据窗口」段，避免 E34 那种「以为只有两年」或「以为有全历史」的误判。
    """
    ds = DataSource(token=token, use_cache=False, allow_degraded=False)
    route = config.route_of(area) if area else config.route_of_code(code)
    today = dt.date.today()
    out: dict[str, Any] = {"code": code, "area": route.area, "daily_start": None,
                           "fin_start": None, "probes": []}

    # 日频：按 5 年一探，最多回溯到 2000
    for kind, start_year in (("daily", 2000), ("fin", 2000)):
        empty_streak = 0
        for y in range(today.year, start_year - 1, -1):
            s = dt.date(y, 1, 1)
            e = min(dt.date(y, 12, 31), today)
            if kind == "daily":
                r = ds.fetch_fundamental(code, s, e, metrics=["cp"], area=route.area)
                hit = r.ok and bool(r.daily)
            else:
                r = ds.fetch_fs(code, s, e, area=route.area)
                hit = r.ok and bool(r.fin)
            out["probes"].append((kind, y, hit))
            if hit:
                empty_streak = 0
                out[f"{kind}_start"] = s.isoformat()
            else:
                empty_streak += 1
                if empty_streak >= 2 and out[f"{kind}_start"]:
                    break
                if empty_streak >= 5:
                    break
    return out
