#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""④ 预计算层：全量落 Parquet + 断点续传 + 完整性校验

口径来源：指数投资分析Skill方案.md §四（缓存与预计算、断点续传、可复现性）、§五 L514、Q22

方案 §四 的原话与本文档的对应关系：

> **缓存与预计算（Parquet）**：全量估值/财务落 Parquet 分区（`cache/{area}/{code}/`），
> 统计层纯内存运算，与网络解耦。作用：① 增量只补新交易日；② token 失效时统计仍可运行；
> ③ 557 指数批量可行。

> ⚠️ **断点续传 + 完整性校验（P0）**：557 指数冷启动需 2–4 小时，token 可能中途失效。
> **必须有"已完成指数标记 + 断点续传 + 557 全覆盖校验"**，否则报告不完整且无法察觉。

> ⚠️ **可复现性**：所有结论依赖单一 token，**须归档脱敏样例数据（Parquet）随方案交付**。

三件事的实现：

1. **分区落盘** `cache/{area}/{code}/{kind}.parquet`（若 pyarrow 不可用则回落 `.json`，
   并在 `backend` 字段里如实标注——**不许假装写了 Parquet**）。
2. **断点续传** 每个指数完成即写 `.done` 标记（含行数与时间戳）；重跑时跳过已完成的，
   `--force` 才重来。标记损坏或行数为 0 视为未完成。
3. **557 全覆盖校验** `verify_coverage()` 拿实际指数清单比对，缺一个都报出来，
   返回结构化结果而不是"跑完了"三个字。
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

import config

# ---------------------------------------------------------------- 后端探测

try:                                       # pragma: no cover
    import pyarrow as pa
    import pyarrow.parquet as pq
    _HAS_PARQUET = True
except Exception:                          # noqa: BLE001
    _HAS_PARQUET = False


def backend() -> str:
    """实际可用的存储后端。报告须披露——用 JSON 回落要说明，不能冒充 Parquet。"""
    return "parquet" if _HAS_PARQUET else "json"


# ---------------------------------------------------------------- 路径

def partition_dir(area: str, code: str) -> Path:
    """§四：`cache/{area}/{code}/`。代码里的 `.` 转义，避免 `.INX` 变隐藏文件。"""
    safe = code.replace("/", "_").replace(".", "_dot_")
    return config.CACHE_DIR / area / safe


def _paths(area: str, code: str, kind: str) -> tuple[Path, Path, Path]:
    d = partition_dir(area, code)
    ext = "parquet" if _HAS_PARQUET else "json"
    return d / f"{kind}.{ext}", d / f"{kind}.done", d


# ---------------------------------------------------------------- 写入

def _meta_path(path: Path) -> Path:
    """缓存元数据 sidecar：`<kind>.meta.json`。

    v80：v78/79 删掉了提交进 git 的 8MB 缓存，但缓存本身仍「无来源、无时间、
    无校验和」——篡改后报告照出（05-audit P1）。sidecar 记录写入时间、行数、
    后端与文件 sha256，`--offline` 时据此披露来源并发现篡改。
    """
    return path.with_suffix(path.suffix + ".meta.json")


def rows_content_hash(rows: Sequence[dict[str, Any]]) -> str:
    """规范化行内容的 sha256：与文件格式/字节编码无关，跨 parquet/json/主缓存一致。

    M-13：`.done`、镜像 sidecar、主缓存 sidecar 都绑定这个哈希；同长度改值也会失配。
    """
    blob = json.dumps(list(rows), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _write_meta(path: Path, rows: Sequence[dict[str, Any]] | int) -> None:
    if isinstance(rows, int):
        n = int(rows)
        content = None
    else:
        n = len(rows)
        content = rows_content_hash(rows)
    payload = {
        "schema": 1,
        "saved_at": dt.datetime.now().isoformat(timespec="seconds"),
        "rows": n,
        "backend": "parquet" if path.suffix == ".parquet" else "json",
        "size": path.stat().st_size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "producer": "precompute.write_rows",
    }
    if content is not None:
        payload["content_sha256"] = content
    _meta_path(path).write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def read_meta(area: str, code: str, kind: str) -> dict[str, Any] | None:
    """读缓存元数据；没有（旧版写入 / 未写过）返回 None，不猜。"""
    p = _meta_path(_paths(area, code, kind)[0])
    if not p.is_file():
        return None
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def verify_cache(area: str, code: str, kind: str) -> tuple[bool | None, str]:
    """校验镜像缓存：sidecar 不可缺失，且文件 sha256 + 内容哈希都必须匹配。"""
    d = partition_dir(area, code)
    pq_path = d / f"{kind}.parquet"
    js_path = d / f"{kind}.json"
    if pq_path.is_file() and (_HAS_PARQUET or not js_path.is_file()):
        path = pq_path
    elif js_path.is_file():
        path = js_path
    elif pq_path.is_file():
        path = pq_path
    else:
        return None, f"{kind} 缓存不存在"
    meta_path = _meta_path(path)
    if not meta_path.is_file():
        return False, f"{kind} 缓存缺少元数据 sidecar（旧版写入/已删除，无法校验）"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return False, f"{kind} 缓存元数据无法解析：{type(e).__name__}"
    if not isinstance(meta, dict):
        return False, f"{kind} 缓存元数据结构异常"
    want = meta.get("sha256")
    got = hashlib.sha256(path.read_bytes()).hexdigest()
    if not want or want != got:
        return False, (f"{kind} 缓存被改动过：sha256 {got[:10]}… 与写入时 "
                       f"{str(want)[:10]}… 不一致")
    want_content = meta.get("content_sha256")
    if not isinstance(want_content, str) or not want_content:
        return False, f"{kind} 缓存 sidecar 缺少 content_sha256（无法校验内容完整性）"
    try:
        rows = _read_rows(path)
        if not isinstance(rows, list) or not rows:
            return False, f"{kind} 缓存数据为空或结构异常"
        actual_content = rows_content_hash(rows)
    except Exception as e:  # noqa: BLE001
        return False, f"{kind} 缓存内容无法校验：{type(e).__name__}: {e}"
    if actual_content != want_content:
        return False, f"{kind} 缓存内容哈希被改动过：与 sidecar content_sha256 不一致"
    return True, (f"{kind} 缓存：{meta.get('saved_at', '?')} 写入，"
                  f"{meta.get('rows', '?')} 行，后端 {meta.get('backend', '?')}")


def cache_status(area: str, code: str) -> list[str]:
    """给报告用的一句话缓存状态（含篡改告警）。

    v299：镜像被缓存治理回收后，本层没有可校验的 sidecar 了；此时若数据层主缓存
    还在，报告要说清「镜像不在，离线读主缓存」——否则一次正常回收看起来像缓存丢失。
    """
    out: list[str] = []
    for kind in ("fundamental", "fs"):
        ok, msg = verify_cache(area, code, kind)
        if ok is False:
            out.append("⚠️ " + msg)
        elif ok is True:
            out.append(msg)
        elif _paths(area, code, kind)[0].is_file():
            out.append(msg)          # 有旧缓存但无元数据：如实说无法校验
        else:
            note = main_cache_status(area, code, kind)
            if note:
                out.append(note)     # 镜像不在但主缓存还在：交代离线数据来源
    return out


def _write_rows(path: Path, rows: Sequence[dict[str, Any]]) -> int:
    """写行数据，返回写入行数。列集合取所有行的并集，缺失补 None。"""
    if not rows:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    if _HAS_PARQUET:
        # 嵌套字段（q.ps.*）在财务数据里很常见，Parquet 需要扁平化或保持 JSON 串。
        # 这里**保持原始结构**：把每行序列化为 JSON 字符串存一列 `row_json`，
        # 同时把顶层标量字段单独成列以便过滤。代价是取回时需反序列化，
        # 收益是不会因为字段嵌套而丢数据。
        flat: list[dict[str, Any]] = []
        for r in rows:
            item = {"row_json": json.dumps(r, ensure_ascii=False)}
            for k, v in r.items():
                if isinstance(v, (str, int, float, bool)) or v is None:
                    item[k] = v
            flat.append(item)
        table = pa.Table.from_pylist(flat)
        pq.write_table(table, path, compression="snappy")
    else:
        path.write_text(json.dumps(list(rows), ensure_ascii=False), encoding="utf-8")
    _write_meta(path, rows)
    return len(rows)


def _read_rows(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    if path.suffix == ".parquet":
        if not _HAS_PARQUET:
            raise RuntimeError(
                f"缓存是 Parquet 格式（{path}），但本机没有安装 pyarrow，读不了。"
                "两条路：① pip install pyarrow；② 联网重跑一次让本机落 JSON 缓存。"
                "（v78：以前这里静默返回空列表，报错却显示「缓存里没有数据」，把方向指错。）")
        t = pq.read_table(path)
        out: list[dict[str, Any]] = []
        cols = t.column_names
        if "row_json" in cols:
            for s in t.column("row_json").to_pylist():
                out.append(json.loads(s))
        else:
            out = t.to_pylist()
        return out
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


# ---------------------------------------------------------------- 断点标记

@dataclass
class DoneMark:
    area: str
    code: str
    kind: str
    rows: int
    saved_at: str
    span: tuple[str, str] | None = None
    content_sha256: str | None = None

    def valid(self) -> bool:
        """标记有效 = 行数 > 0、内容哈希存在、数据文件存在/可读/可解析且哈希一致。

        v393 评审 M-03：只信 `.done.rows > 0` 会把「数据文件被删/截断/篡改但标记还在」
        误报为已完成，warmup 直接跳过、覆盖校验报全覆盖。这里把完整性校验作为
        有效性的必要部分；`verify_coverage()` 另按原因分到 empty / invalid。
        M-13：`.done` 必须绑定不可缺失的 content_sha256；缺哈希/缺 sidecar 均无效。
        """
        if self.rows <= 0 or not self.content_sha256:
            return False
        ok, _why = _verify_partition_data(self.area, self.code, self.kind,
                                          self.rows, self.content_sha256)
        return ok


def mark_done(area: str, code: str, kind: str, rows: int,
              span: tuple[str, str] | None = None,
              content_sha256: str | None = None) -> DoneMark:
    """写完成标记。**行数为 0 也写**，但标记为无效——这样能区分
    「没跑过」和「跑了但没数据」，后者重跑也没用，不该无穷重试。"""
    _p, done, _d = _paths(area, code, kind)
    if content_sha256 is None and rows > 0:
        # 兼容手工/旧调用方式：能从现有缓存读到同样行数时自动绑定内容哈希；
        # 读不到或行数不符则保持 None（fail-closed，valid() 必为 False）。
        try:
            cached = _read_cached_rows_raw(area, code, kind)
            if isinstance(cached, list) and len(cached) == int(rows):
                content_sha256 = rows_content_hash(cached)
        except Exception:  # noqa: BLE001
            content_sha256 = None
    m = DoneMark(area=area, code=code, kind=kind, rows=rows,
                 saved_at=dt.datetime.now().isoformat(timespec="seconds"),
                 span=span, content_sha256=content_sha256)
    done.parent.mkdir(parents=True, exist_ok=True)
    done.write_text(json.dumps(m.__dict__, ensure_ascii=False), encoding="utf-8")
    return m


def read_done(area: str, code: str, kind: str) -> DoneMark | None:
    _p, done, _d = _paths(area, code, kind)
    if not done.is_file():
        return None
    try:
        o = json.loads(done.read_text(encoding="utf-8"))
        if not isinstance(o, dict):
            return None
        if (o.get("area", area), o.get("code", code), o.get("kind", kind)) != (area, code, kind):
            # 标记分区的身份与所在路径不一致：视为损坏/不可信标记，不能拿它证明本分区可读
            return None
        span = o.get("span")
        cs = o.get("content_sha256")
        return DoneMark(area=o.get("area", area), code=o.get("code", code),
                        kind=o.get("kind", kind), rows=int(o.get("rows", 0)),
                        saved_at=str(o.get("saved_at", "")),
                        span=tuple(span) if span else None,
                        content_sha256=cs if isinstance(cs, str) and cs else None)
    except (OSError, ValueError, TypeError):
        return None


# ---------------------------------------------------------------- 单指数

@dataclass
class SaveResult:
    area: str
    code: str
    kind: str
    rows: int = 0
    skipped: bool = False
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.rows > 0


def save(area: str, code: str, kind: str, rows: Sequence[dict[str, Any]],
         span: tuple[str, str] | None = None) -> SaveResult:
    """落盘 + 标完成。"""
    rows_list = list(rows)
    try:
        n = _write_rows(_paths(area, code, kind)[0], rows_list)
    except Exception as e:                 # noqa: BLE001
        mark_done(area, code, kind, 0, span)
        return SaveResult(area, code, kind, 0, reason=f"写入失败：{type(e).__name__} {e}")
    content = rows_content_hash(rows_list) if n > 0 else None
    mark_done(area, code, kind, n, span, content_sha256=content)
    return SaveResult(area, code, kind, n)


def write_rows_for(area: str, code: str, kind: str,
                   rows: Sequence[dict[str, Any]]) -> int:
    """供数据层镜像写入用的公开入口（§四 分区路径 + 本层自定格式）。

    数据层联网取到数据后调它写一份，`--offline` 才能读到。
    格式由本层决定（有 pyarrow 就 parquet，否则 json），**调用方不必知道**。

    M-06：正常刷新镜像时同步更新 `.done` 的行数/内容哈希（保留旧 span），
    与 v395 的严格校验协议统一；否则旧 `.done` 会把合法刷新误报为“篡改”。
    未授权直接改缓存文件不走这里，`.done`/sidecar 校验仍 fail-closed。
    """
    path, _done, _d = _paths(area, code, kind)
    rows_list = list(rows)
    n = _write_rows(path, rows_list)
    if n > 0:
        old = read_done(area, code, kind)
        # N-新中：只有已经存在合法 .done 时才刷新它（save/warmup 创建的完成
        # 标记）；普通 data_source 局部/短窗刷新 fresh 写入不得凭空造 .done，
        # 否则 20 行短历史会被 warmup/coverage 误判为“全量完成”而跳过抓取。
        if old is not None:
            mark_done(area, code, kind, n,
                      span=old.span,
                      content_sha256=rows_content_hash(rows_list))
    return n


def _validate_loaded_mirror_rows(area: str, code: str, kind: str, path: Path,
                                 rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """M-13：load() 读镜像后也校验 sidecar/内容哈希（缺 sidecar 且存在 .done 即拒绝）。"""
    if not isinstance(rows, list):
        raise RuntimeError(f"{kind} 缓存结构异常（不是行列表）")
    if not all(isinstance(r, dict) for r in rows):
        raise RuntimeError(f"{kind} 缓存包含非对象行")
    chash = rows_content_hash(rows)
    done = read_done(area, code, kind)
    meta_path = _meta_path(path)
    legacy_done = done is not None and not done.content_sha256
    if done is not None:
        if not legacy_done:
            if len(rows) != done.rows:
                raise RuntimeError(f"{kind} 缓存行数 {len(rows)} 与 .done 记录 {done.rows} 不一致")
            if chash != done.content_sha256:
                raise RuntimeError(f"{kind} 缓存内容哈希与 .done 不一致（可能被篡改）")
        if not meta_path.is_file():
            raise RuntimeError(f"{kind} 缓存缺少元数据 sidecar，无法校验完整性")
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception as e:                 # noqa: BLE001
            raise RuntimeError(f"{kind} 缓存 sidecar 无法解析：{type(e).__name__}") from e
        if not isinstance(meta, dict):
            raise RuntimeError(f"{kind} 缓存 sidecar 结构异常")
        if "rows" in meta:
            try:
                mrows = int(meta["rows"])
            except (TypeError, ValueError) as e:
                raise RuntimeError(f"{kind} 缓存 sidecar rows 非法") from e
            if mrows != len(rows):
                raise RuntimeError(f"{kind} 缓存 sidecar rows={mrows} 与实际行数 {len(rows)} 不一致")
        want = meta.get("sha256")
        if not isinstance(want, str) or not want:
            raise RuntimeError(f"{kind} 缓存 sidecar 缺少 sha256，无法校验")
        got = hashlib.sha256(path.read_bytes()).hexdigest()
        if got != want:
            raise RuntimeError(f"{kind} 缓存被改动过：sha256 不一致")
        mcs = meta.get("content_sha256")
        if mcs is not None:
            if mcs != chash:
                raise RuntimeError(f"{kind} 缓存内容哈希与 sidecar 不一致（可能被篡改）")
        elif done is not None and not legacy_done:
            raise RuntimeError(f"{kind} 缓存 sidecar 缺少 content_sha256，无法校验内容哈希")
    elif done is not None:
        raise RuntimeError(f"{kind} 缓存缺少元数据 sidecar，无法校验完整性")
    if legacy_done:
        # M-06：v394 旧 .done 无 content_sha256。仅当仍有 sidecar（sha256/file 校验
        # 已在上方完成；有 content_sha256 时必须匹配）且行数仍与旧 .done 一致时，
        # 把它视作“完成标记过期”而非篡改，允许 --offline 读；is_done/coverage
        # 仍要求新格式 content_sha256，会触发一次 warmup 重写。
        if len(rows) != done.rows:
            raise RuntimeError(f"{kind} 缓存行数 {len(rows)} 与旧 .done 记录 {done.rows} 不一致")
    return rows


def _validate_loaded_main_rows(area: str, code: str, kind: str, path: Path,
                               rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """M-13：load() 走主缓存回退时也必须校验 .done 内容哈希与主缓存 sidecar。"""
    if not isinstance(rows, list) or not rows:
        raise RuntimeError(f"{kind} 主缓存结构不是非空行列表")
    if not all(isinstance(r, dict) for r in rows):
        raise RuntimeError(f"{kind} 主缓存包含非对象行")
    chash = rows_content_hash(rows)
    done = read_done(area, code, kind)
    meta = _main_cache_meta(path)
    legacy_done = done is not None and not done.content_sha256
    if done is not None:
        if not legacy_done:
            if len(rows) != done.rows or chash != done.content_sha256:
                raise RuntimeError(f"{kind} 主缓存内容与 .done 不一致（可能被篡改）")
            if meta is None:
                raise RuntimeError(f"{kind} 主缓存缺少元数据 sidecar，无法校验完整性")
            mcs = meta.get("content_sha256")
            if not isinstance(mcs, str) or not mcs:
                raise RuntimeError(f"{kind} 主缓存 sidecar 缺少 content_sha256")
        else:
            if meta is None:
                raise RuntimeError(f"{kind} 主缓存缺少元数据 sidecar，无法校验完整性")
            if len(rows) != done.rows:
                raise RuntimeError(f"{kind} 主缓存行数与旧 .done 不一致")
    if meta is not None:
        mrows = meta.get("rows")
        if mrows is not None:
            try:
                if int(mrows) != len(rows):
                    raise RuntimeError(
                        f"{kind} 主缓存 sidecar rows={mrows} 与实际行数 {len(rows)} 不一致")
            except (TypeError, ValueError) as e:
                raise RuntimeError(f"{kind} 主缓存 sidecar 的 rows 非法") from e
        mcs = meta.get("content_sha256")
        if mcs is not None:
            if mcs != chash:
                raise RuntimeError(f"{kind} 主缓存内容哈希与 sidecar 不一致（可能被篡改）")
        elif done is None or legacy_done:
            rh = meta.get("rows_hash")
            if rh and rh != _main_rows_hash(rows):
                raise RuntimeError(f"{kind} 主缓存 rows_hash 与实际数据不一致")
    return rows


def load(area: str, code: str, kind: str) -> list[dict[str, Any]]:
    """读预计算落盘的行。**只认本层自己的路径**（`cache/{area}/{code}/{kind}.*`）。

    v78：同一分区可能同时存在 `.parquet`（有 pyarrow 的机器写的）与 `.json`
    （无 pyarrow 的机器写的，或仓库随附的样例）。读取方按「parquet 优先、
    缺 pyarrow 时回落 json」选，不再用**本机是否装 pyarrow** 去决定「该读哪个后缀」——
    那个设计导致提交了 parquet 的仓库在任何没装 pyarrow 的机器上 `--offline` 全失败。


    v29 曾在这里加过「兼容 data_source 缓存路径」的分支，理由是 `--offline`
    读不到刚联网取回的数据。架构复核指出这方向错了：
      · 写格式的兼容责任在**写入方**（数据层），不在读取方（预计算层）；
      · 否则数据层以后换一次路径，预计算层要跟着改一次，边界就烂了。
    现改为 `data_source._write_cache` 同时写一份到本层约定的**行列表**路径，
    本函数回到「单一路径、单一格式」。

    v299（P1-b 缓存治理）：镜像会被 `cache_gc.py` 安全回收（主缓存已覆盖时才删），
    所以镜像缺失时**必须**回落数据层主缓存，否则离线复核会读空、把正常回收误报成
    数据丢失。回落逻辑见 :func:`load_from_main_cache`。
    """
    d = partition_dir(area, code)
    pq_path = d / f"{kind}.parquet"
    js_path = d / f"{kind}.json"
    if pq_path.is_file():
        if _HAS_PARQUET:
            return _validate_loaded_mirror_rows(area, code, kind, pq_path,
                                                _read_rows(pq_path))
        if js_path.is_file():          # 缺 pyarrow 但有 JSON 回落
            return _validate_loaded_mirror_rows(area, code, kind, js_path,
                                                _read_rows(js_path))
        return _read_rows(pq_path)     # 抛带修法的 RuntimeError（见 _read_rows）
    if js_path.is_file():
        return _validate_loaded_mirror_rows(area, code, kind, js_path,
                                            _read_rows(js_path))
    return load_from_main_cache(area, code, kind)


# ---------------------------------------------------------------- 主缓存回落
#
# v299（P1-b）：镜像 `cache/{area}/{code}/{kind}.json` 与数据层主缓存
# `cache/{kind}/{area}/{code}.json` 在正常写入时是同一批行（数据层先写主缓存、
# 再镜像）。缓存治理只回收「主缓存已覆盖」的镜像，删除后离线读必须走主缓存。

def main_cache_path(area: str, code: str, kind: str) -> Path:
    """数据层主缓存路径：`cache/{kind}/{area}/{code}.json`。

    路径约定由数据层 `data_source._cache_path()` 定义；这里只作为「镜像被回收后
    离线回落」的只读兜底副本，不重复实现取数逻辑（正常优先走 data_source）。
    """
    safe = code.replace("/", "_").replace(".", "_dot_")
    return config.CACHE_DIR / kind / area / f"{safe}.json"


def _rows_from_payload(payload: Any) -> list[dict[str, Any]] | None:
    """主缓存 payload -> 行列表。返回 None 表示「不是可识别的缓存结构」。"""
    if isinstance(payload, dict):
        rows = payload.get("data")
        return rows if isinstance(rows, list) else None
    if isinstance(payload, list):
        return payload
    return None


def _read_cached_rows_raw(area: str, code: str, kind: str) -> list[dict[str, Any]] | None:
    """只读解析当前镜像或主缓存中的行（不做完整性判断；供 mark_done 绑定哈希）。"""
    d = partition_dir(area, code)
    pq_path = d / f"{kind}.parquet"
    js_path = d / f"{kind}.json"
    try:
        if pq_path.is_file() and (_HAS_PARQUET or not js_path.is_file()):
            rows = _read_rows(pq_path)
            return rows if isinstance(rows, list) and rows else None
        if js_path.is_file():
            rows = json.loads(js_path.read_text(encoding="utf-8"))
            return rows if isinstance(rows, list) and rows else None
    except Exception:                              # noqa: BLE001
        return None
    path = main_cache_path(area, code, kind)
    if not path.is_file():
        return None
    try:
        raw = path.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            import gzip
            raw = gzip.decompress(raw)
        rows = _rows_from_payload(json.loads(raw.decode("utf-8")))
        return rows if isinstance(rows, list) and rows else None
    except Exception:                              # noqa: BLE001
        return None


def _main_cache_meta(path: Path) -> dict[str, Any] | None:
    """数据层主缓存 sidecar（`<name>.json.meta.json`）：rows / last_data_date。"""
    p = path.with_name(path.name + ".meta.json")
    if not p.is_file():
        return None
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def load_from_main_cache(area: str, code: str, kind: str) -> list[dict[str, Any]]:
    """从数据层主缓存读行列表；镜像被缓存治理回收后离线靠它「不读空」。

    顺序：
      ① 优先 `data_source._read_cache(ttl=inf)`——路径/结构定义的唯一真源在数据层；
      ② 数据层不可用（导入失败等）时按约定路径直接只读 JSON 兜底；
      ③ 仍读不到才返回 []（真的没有缓存，不猜、不伪造）。
    """
    cached: Any = None
    try:
        import data_source
        cached = data_source._read_cache(kind, area, code, ttl=float("inf"))
    except Exception:                              # noqa: BLE001
        cached = None
    rows = _rows_from_payload(cached)
    path = main_cache_path(area, code, kind)
    if rows is None:
        if not path.is_file():
            return []
        try:
            raw = path.read_bytes()
            if raw[:2] == b"\x1f\x8b":
                import gzip
                raw = gzip.decompress(raw)
            payload = json.loads(raw.decode("utf-8"))
        except Exception as e:                     # noqa: BLE001
            if read_done(area, code, kind) is not None:
                raise RuntimeError(f"主缓存无法读取/解析：{type(e).__name__}") from e
            return []
        rows = _rows_from_payload(payload)
        if rows is None:
            if read_done(area, code, kind) is not None:
                raise RuntimeError("主缓存结构无法识别")
            return []
    if path.is_file():
        rows = _validate_loaded_main_rows(area, code, kind, path, rows)
    return rows


def main_cache_status(area: str, code: str, kind: str) -> str | None:
    """镜像不在时，用主缓存 sidecar 给报告一句「离线数据从哪来」。没有主缓存返回 None。"""
    path = main_cache_path(area, code, kind)
    if not path.is_file():
        return None
    meta = _main_cache_meta(path) or {}
    last = meta.get("last_data_date") or "?"
    rows = meta.get("rows")
    count = f"{rows} 行" if rows is not None else "行数未知"
    return f"{kind}：镜像不在，离线读主缓存（最新 {last}，{count}）"


# ---------------------------------------------------------------- 数据完整性（M-03）

def _rows_from_file_checked(path: Path) -> tuple[list[dict[str, Any]] | None, str]:
    """读取并解析一个镜像数据文件；返回 `(rows, 错误说明)`，rows=None 表示不可用。"""
    if not path.is_file():
        return None, "数据文件不存在"
    if path.suffix == ".parquet":
        if not _HAS_PARQUET:
            return None, "只有 Parquet 镜像，但本机未安装 pyarrow，无法读取校验"
        try:
            rows = _read_rows(path)
        except Exception as e:               # noqa: BLE001
            return None, f"Parquet 数据文件无法解析：{type(e).__name__}: {e}"
    else:
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:               # noqa: BLE001
            return None, f"JSON 数据文件无法解析：{type(e).__name__}"
    if not isinstance(rows, list):
        return None, "数据文件结构不是行列表"
    if not rows:
        return None, "数据文件为空（0 行）"
    if not all(isinstance(r, dict) for r in rows):
        return None, "数据文件包含非对象行"
    return rows, ""


def _verify_mirror_payload(path: Path, rows: list[dict[str, Any]],
                           expected_rows: int,
                           expected_content_sha: str | None = None) -> tuple[bool, str]:
    if len(rows) != expected_rows:
        return False, f"数据行数 {len(rows)} 与 .done 记录 {expected_rows} 不一致"
    if not expected_content_sha:
        return False, "缺少 .done 内容哈希，无法确认数据未被篡改"
    try:
        actual_content = rows_content_hash(rows)
    except Exception as e:                   # noqa: BLE001
        return False, f"数据内容无法计算哈希：{type(e).__name__}"
    if actual_content != expected_content_sha:
        return False, "数据内容哈希（sha256）与 .done 记录不一致（可能被篡改）"
    meta_path = _meta_path(path)
    if not meta_path.is_file():
        return False, "缺少元数据 sidecar（完整性不可校验，M-13 要求 sidecar 不可缺失）"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception as e:                   # noqa: BLE001
        return False, f"元数据 sidecar 无法解析：{type(e).__name__}"
    if not isinstance(meta, dict):
        return False, "元数据 sidecar 结构异常"
    if "rows" in meta:
        try:
            mrows = int(meta["rows"])
        except (TypeError, ValueError):
            return False, "元数据 sidecar 的 rows 非法"
        if mrows != len(rows):
            return False, f"元数据 sidecar rows={mrows} 与实际行数 {len(rows)} 不一致"
    want = meta.get("sha256")
    if not isinstance(want, str) or not want:
        return False, "元数据 sidecar 缺少 sha256，无法确认文件未被篡改"
    try:
        got = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as e:
        return False, f"数据文件无法读取计算 sha256：{type(e).__name__}"
    if got != want:
        return False, "元数据 sidecar sha256 与实际文件不一致"
    mcs = meta.get("content_sha256")
    if not isinstance(mcs, str) or not mcs:
        return False, "元数据 sidecar 缺少 content_sha256（无法校验内容完整性）"
    if mcs != actual_content:
        return False, "元数据 sidecar content_sha256 与实际数据不一致"
    return True, ""


def _main_rows_hash(rows: Sequence[dict[str, Any]]) -> str:
    """与 data_source._write_cache 的主缓存 rows_hash 同算法。"""
    h = hashlib.sha256()
    for r in rows:
        if not isinstance(r, dict):
            continue
        h.update(str(r.get("date") or "")[:10].encode())
        for f in ("cp", "pe_ttm.mcw", "pb.mcw", "ps_ttm.mcw"):
            h.update(b"|" + repr(r.get(f)).encode())
        h.update(b"\n")
    return h.hexdigest()


def _verify_main_cache(area: str, code: str, kind: str,
                       expected_rows: int,
                       expected_content_sha: str | None = None) -> tuple[bool, str]:
    """镜像被 cache_gc 回收后，验证数据层主缓存仍可读且与 .done 记录一致。"""
    path = main_cache_path(area, code, kind)
    if not path.is_file():
        return False, "数据文件缺失（镜像与主缓存均不存在）"
    try:
        raw = path.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            import gzip
            raw = gzip.decompress(raw)
        payload = json.loads(raw.decode("utf-8"))
    except Exception as e:                   # noqa: BLE001
        return False, f"主缓存无法读取/解析：{type(e).__name__}"
    rows = _rows_from_payload(payload)
    if not isinstance(rows, list) or not rows:
        return False, "主缓存结构不是非空行列表"
    if not all(isinstance(r, dict) for r in rows):
        return False, "主缓存包含非对象行"
    if len(rows) != expected_rows:
        return False, f"主缓存行数 {len(rows)} 与 .done 记录 {expected_rows} 不一致"
    if not expected_content_sha:
        return False, "缺少 .done 内容哈希，无法确认主缓存未被篡改"
    try:
        actual_content = rows_content_hash(rows)
    except Exception as e:                   # noqa: BLE001
        return False, f"主缓存内容无法计算哈希：{type(e).__name__}"
    if actual_content != expected_content_sha:
        return False, "主缓存内容哈希（sha256）与 .done 记录不一致（可能被篡改）"
    meta = _main_cache_meta(path)
    if meta is None:
        return False, "主缓存缺少元数据 sidecar（完整性不可校验，M-13 要求 sidecar 不可缺失）"
    mrows = meta.get("rows")
    try:
        if mrows is None or int(mrows) != len(rows):
            return False, f"主缓存 sidecar rows={mrows} 与实际行数 {len(rows)} 不一致"
    except (TypeError, ValueError):
        return False, "主缓存 sidecar 的 rows 非法"
    mcs = meta.get("content_sha256")
    if not isinstance(mcs, str) or not mcs:
        return False, "主缓存 sidecar 缺少 content_sha256（无法校验内容完整性）"
    if mcs != actual_content:
        return False, "主缓存 sidecar content_sha256 与实际数据不一致"
    want_hash = meta.get("rows_hash")
    if want_hash and want_hash != _main_rows_hash(rows):
        return False, "主缓存 sidecar rows_hash 与实际数据不一致"
    return True, ""


def _verify_partition_data(area: str, code: str, kind: str,
                           expected_rows: int,
                           expected_content_sha: str | None = None) -> tuple[bool, str]:
    """按 `load()` 的读取顺序验证底层数据真的存在、可解析、行数与 `.done` 一致。

    返回 `(True, "")` 或 `(False, 原因)`。
    """
    if not expected_content_sha:
        return False, "缺少 .done 内容哈希（M-13 要求不可缺失的历史完整性凭据）"
    d = partition_dir(area, code)
    pq_path = d / f"{kind}.parquet"
    js_path = d / f"{kind}.json"
    if pq_path.is_file():
        if _HAS_PARQUET:
            rows, why = _rows_from_file_checked(pq_path)
            if rows is None:
                return False, why
            return _verify_mirror_payload(pq_path, rows, expected_rows, expected_content_sha)
        if js_path.is_file():
            rows, why = _rows_from_file_checked(js_path)
            if rows is None:
                return False, why
            return _verify_mirror_payload(js_path, rows, expected_rows, expected_content_sha)
        return False, "只有 Parquet 镜像，但本机未安装 pyarrow，无法读取校验"
    if js_path.is_file():
        rows, why = _rows_from_file_checked(js_path)
        if rows is None:
            return False, why
        return _verify_mirror_payload(js_path, rows, expected_rows, expected_content_sha)
    return _verify_main_cache(area, code, kind, expected_rows, expected_content_sha)



def is_done(area: str, code: str, kind: str) -> bool:
    m = read_done(area, code, kind)
    return bool(m and m.valid())


# ---------------------------------------------------------------- 批量 + 续传

@dataclass
class BatchReport:
    """批量抓取的结果。**这是唯一可以对外说「跑完了」的凭据。**"""

    total: int = 0
    done_before: int = 0
    skipped_no_data: int = 0
    newly_ok: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    backend: str = field(default_factory=backend)
    started_at: str = ""
    finished_at: str = ""

    @property
    def covered(self) -> int:
        return self.done_before + self.newly_ok

    @property
    def complete(self) -> bool:
        return self.covered + self.skipped_no_data >= self.total and not self.failed

    def summary(self) -> str:
        return (f"{self.covered}/{self.total} 已覆盖"
                f"（续传跳过 {self.done_before}，本次新增 {self.newly_ok}，"
                f"无数据 {self.skipped_no_data}，失败 {len(self.failed)}）；"
                f"后端 {self.backend}")


def warmup_batch(codes: Iterable[tuple[str, str]],
                 fetcher,
                 *,
                 kind: str = "fundamental",
                 force: bool = False,
                 span: tuple[str, str] | None = None) -> BatchReport:
    """批量抓取 + 断点续传（§四 P0 要求）。

    `codes` 是 (area, code) 迭代器；`fetcher(area, code, kind)` 返回行列表。
    已完成的**直接跳过**，除非 `force=True`。
    """
    pairs = list(codes)
    rep = BatchReport(total=len(pairs),
                      started_at=dt.datetime.now().isoformat(timespec="seconds"))
    for area, code in pairs:
        if not force and is_done(area, code, kind):
            rep.done_before += 1
            continue
        try:
            rows = fetcher(area, code, kind)
        except Exception as e:             # noqa: BLE001
            rep.failed.append((f"{area}/{code}", f"{type(e).__name__}: {e}"))
            continue
        r = save(area, code, kind, rows, span)
        if r.ok:
            rep.newly_ok += 1
        elif not r.reason:
            rep.skipped_no_data += 1
        else:
            rep.failed.append((f"{area}/{code}", r.reason))
    rep.finished_at = dt.datetime.now().isoformat(timespec="seconds")
    return rep


# ---------------------------------------------------------------- 完整性校验

@dataclass
class CoverageResult:
    expected: int = 0
    present: int = 0
    missing: list[str] = field(default_factory=list)
    empty: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)
    #: `.done` 说 rows>0，但数据文件缺失/损坏/与记录不一致（M-03）。不计入 present。
    invalid: list[str] = field(default_factory=list)
    invalid_reasons: dict[str, str] = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        return not self.missing and not self.empty and not self.invalid

    def summary(self) -> str:
        return (f"{self.present}/{self.expected} 有数据；"
                f"缺 {len(self.missing)}，空 {len(self.empty)}，"
                f"坏 {len(self.invalid)}，多 {len(self.extra)}")


def verify_coverage(expected: Sequence[tuple[str, str]], kind: str = "fundamental"
                    ) -> CoverageResult:
    """§四「557 全覆盖校验」：逐个核对，缺一个都报出来。

    「空」与「缺」分开报：前者跑了但没数据（重跑无用），后者压根没跑。
    这两种情况的处置完全不同，混成一个数字就会掩盖问题。
    """
    res = CoverageResult(expected=len(expected))
    want = {(a, c) for a, c in expected}
    for area, code in sorted(want):
        m = read_done(area, code, kind)
        if m is None:
            res.missing.append(f"{area}/{code}")
        elif m.rows <= 0:
            res.empty.append(f"{area}/{code}")
        else:
            ok, why = _verify_partition_data(area, code, kind, m.rows,
                                             m.content_sha256)
            if ok:
                res.present += 1
            else:
                key = f"{area}/{code}"
                res.invalid.append(key)
                res.invalid_reasons[key] = why

    # 多余的（磁盘上有但清单里没有）
    root = config.CACHE_DIR
    if root.is_dir():
        for area_dir in root.iterdir():
            if not area_dir.is_dir():
                continue
            for code_dir in area_dir.iterdir():
                if not code_dir.is_dir():
                    continue
                code = code_dir.name.replace("_dot_", ".")
                if (area_dir.name, code) not in want and read_done(area_dir.name, code, kind):
                    res.extra.append(f"{area_dir.name}/{code}")
    return res


# ---------------------------------------------------------------- 脱敏归档

#: §四「归档脱敏样例数据」要清掉的字段前缀（含 token 的痕迹一律不留）
SENSITIVE_KEYS = ("token", "Token", "TOKEN", "password", "secret")


def archive_sample(dest: Path, *, areas: Sequence[str] = ("cn",),
                   limit_per_area: int = 3) -> dict[str, Any]:
    """打包脱敏样例数据，随方案交付（§四 可复现性）。

    脱敏动作：逐行扫顶层键，命中 `SENSITIVE_KEYS` 的**整键删除**；
    再把内容里的 token 形状字符串（36 位 UUID）替换为 `<REDACTED>`。
    """
    import re
    uuid_re = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)

    dest.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {"created": dt.datetime.now().isoformat(timespec="seconds"),
                                "backend": backend(), "files": []}

    for area in areas:
        adir = config.CACHE_DIR / area
        if not adir.is_dir():
            continue
        picked = 0
        for cdir in sorted(adir.iterdir()):
            if picked >= limit_per_area:
                break
            if not cdir.is_dir():
                continue
            code = cdir.name.replace("_dot_", ".")
            for kind in ("fundamental", "fs"):
                rows = load(area, code, kind)
                if not rows:
                    continue
                clean: list[dict[str, Any]] = []
                for r in rows:
                    if not isinstance(r, dict):
                        continue
                    r2 = {k: v for k, v in r.items()
                          if not any(s in k for s in SENSITIVE_KEYS)}
                    clean.append(r2)
                text = json.dumps(clean, ensure_ascii=False)
                text = uuid_re.sub("<REDACTED>", text)
                clean = json.loads(text)

                outp = dest / f"{area}_{code.replace('.', '_')}_{kind}.json"
                outp.write_text(json.dumps(clean, ensure_ascii=False, indent=1),
                                encoding="utf-8")
                manifest["files"].append({"file": outp.name, "area": area,
                                          "code": code, "kind": kind,
                                          "rows": len(clean)})
                picked += 1

    (dest / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def clear(area: str | None = None) -> None:
    """清缓存（仅供自检脚本使用）。"""
    target = config.CACHE_DIR / area if area else config.CACHE_DIR
    if target.is_dir():
        shutil.rmtree(target)


# ---------------------------------------------------------------- CLI（v80）
#
# 为什么现在才加：`warmup_batch` / `verify_coverage` 在 v78–v79 是「函数在、
# 全仓无调用者」的死代码（06-data P0），557 只指数没有任何一键入口。
# 这里补上最小可用的两条命令；批量跑需要有效 token 与较长时间，默认只跑到
# --limit 指定的数量，避免误触 4456 次调用。

def _cli_expected(limit: int | None = None) -> list[tuple[str, str]]:
    import index_universe as iu
    uni = iu.get_universe()
    problems = iu.validate_full_universe(uni)
    if problems:
        raise RuntimeError("指数池不完整/不可确认全市场，拒绝按全市场覆盖处理："
                           + "；".join(str(p) for p in problems))
    pairs = [(it.area, it.code) for it in uni.items]
    if limit is not None:
        pairs = pairs[:limit]
    return pairs


def _cli_coverage(args: argparse.Namespace) -> int:
    kinds = ("fundamental", "fs") if args.kind == "both" else (args.kind,)
    try:
        pairs = _cli_expected(args.limit)
    except Exception as e:  # noqa: BLE001
        print(f"✗ {e}", file=sys.stderr)
        if args.json:
            import json as _json
            print(_json.dumps({"expected": 0, "kinds": list(kinds),
                               "complete": False, "error": str(e)},
                              ensure_ascii=False))
        return 2
    bad = 0
    for kind in kinds:
        res = verify_coverage(pairs, kind)
        print(f"[{kind}] {res.summary()}")
        if res.missing[:10]:
            print("  缺（前 10）：", "、".join(res.missing[:10]))
        if res.empty[:10]:
            print("  空（前 10）：", "、".join(res.empty[:10]))
        if res.invalid[:10]:
            print("  坏（前 10）：", "、".join(res.invalid[:10]))
            for key in res.invalid[:10]:
                print(f"    {key}：{res.invalid_reasons.get(key, '数据文件不可用')}")
        if not res.complete:
            bad += 1
    if args.json:
        import json as _json
        print(_json.dumps({"expected": len(pairs), "kinds": list(kinds),
                           "complete": bad == 0}, ensure_ascii=False))
    return 0 if bad == 0 else 1


def _cli_warmup(args: argparse.Namespace) -> int:
    import data_source as ds
    import index_universe as iu
    uni = iu.get_universe()
    try:
        problems = iu.validate_full_universe(uni)
    except Exception as e:  # noqa: BLE001
        problems = [f"validate_full_universe 执行失败：{type(e).__name__}: {e}"]
    if problems:
        print("✗ 指数池不完整/不可确认全市场，未开始批量预热，不写完整成功："
              + "；".join(str(p) for p in problems), file=sys.stderr)
        return 2
    items = list(uni.items)[: args.limit] if args.limit else list(uni.items)
    kinds = ("fundamental", "fs") if args.kind == "both" else (args.kind,)
    try:
        token = config.read_token()
    except config.TokenMissing as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2
    source = ds.DataSource(token=token, use_cache=True, allow_degraded=False)
    start = dt.date(2005, 1, 1)
    end = dt.date.today()
    rep = BatchReport(total=len(items) * len(kinds),
                      started_at=dt.datetime.now().isoformat(timespec="seconds"))
    for it in items:
        for kind in kinds:
            if not args.force and is_done(it.area, it.code, kind):
                rep.done_before += 1
                continue
            try:
                if kind == "fundamental":
                    r = source.fetch_fundamental(it.code, start, end, area=it.area)
                    rows = r.data
                else:
                    r = source.fetch_fs(it.code, dt.date(2000, 1, 1), end,
                                        fs_table_type=it.fs_table_type or None,
                                        area=it.area)
                    rows = r.data
            except Exception as e:  # noqa: BLE001
                rep.failed.append((f"{it.area}/{it.code}/{kind}",
                                   f"{type(e).__name__}: {e}"))
                continue
            if not r.ok:
                rep.failed.append((f"{it.area}/{it.code}/{kind}", r.reason))
                continue
            res = save(it.area, it.code, kind, rows,
                       span=(start.isoformat(), end.isoformat()))
            if res.ok:
                rep.newly_ok += 1
            else:
                rep.failed.append((f"{it.area}/{it.code}/{kind}", res.reason))
            if rep.covered % 25 == 0:
                print(f"  … {rep.covered}/{rep.total}（本次新增 {rep.newly_ok}，"
                      f"失败 {len(rep.failed)}）")
    rep.finished_at = dt.datetime.now().isoformat(timespec="seconds")
    print("✓ 批量完成：" + rep.summary())
    if rep.failed[:10]:
        print("  失败（前 10）：")
        for pair, why in rep.failed[:10]:
            print(f"    {pair}: {why}")
    return 0 if rep.complete else 3


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="precompute.py",
        description="④ 预计算层：缓存批量抓取 / 557 覆盖校验（v80）")
    sp = ap.add_subparsers(dest="cmd", required=True)

    c = sp.add_parser("coverage", help="校验缓存覆盖（557 全覆盖）")
    c.add_argument("--kind", choices=("fundamental", "fs", "both"), default="both")
    c.add_argument("--limit", type=int, default=None, help="只查前 N 只（试跑用）")
    c.add_argument("--json", action="store_true", help="额外输出一行机器可读汇总")
    c.set_defaults(func=_cli_coverage)

    w = sp.add_parser("warmup", help="批量抓取并落缓存（需要有效 token）")
    w.add_argument("--kind", choices=("fundamental", "fs", "both"), default="both")
    w.add_argument("--limit", type=int, default=3,
                   help="只跑前 N 只（默认 3，防止误触全量 4456 次调用；0=全部）")
    w.add_argument("--force", action="store_true", help="忽略完成标记重抓")
    w.set_defaults(func=_cli_warmup)

    args = ap.parse_args(argv)
    if getattr(args, "limit", None) == 0:
        args.limit = None
    return args.func(args)


def _cli() -> int:
    """命令行入口壳（v385）：开始前与结束（成功或异常）后各清理一次；不影响主流程返回值/stdout。"""
    import iia_cleanup
    return iia_cleanup.run_guarded_cli("precompute", main)


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(_cli())
