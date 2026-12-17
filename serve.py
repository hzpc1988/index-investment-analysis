#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""serve.py —— 本机/局域网报告服务（v82，Phase C）

## 为什么

手机/平板**纯 App/纯浏览器**没有可写文件系统，装不了本仓库
（README 已诚实写明）。但不能因此说「手机用不了」——正确做法是：
**在电脑/NAS 上跑分析，手机浏览器看报告**。本文件就是那个服务端最小实现。

## 用法

    python3 serve.py                      # 只监听 127.0.0.1:8765（最安全）
    python3 serve.py --host 0.0.0.0       # 开放局域网（手机可访问；⚠️ 无鉴权）
    python3 serve.py --port 0             # 让系统选端口（测试/多实例）

浏览器/手机打开：
    http://<电脑IP>:8765/                # 输入指数名
    http://<电脑IP>:8765/analyze?q=沪深300&synthetic=1
    http://<电脑IP>:8765/healthz         # 健康检查

## 安全边界（必须读）

- 默认只绑 127.0.0.1；`--host 0.0.0.0` 才进局域网。**无鉴权**，不要暴露到公网。
- 服务进程继承环境变量（`LIXINGER_TOKEN` 等）——不要把服务跑在不可信机器上。
- **v84 鉴权**：设 `--auth-token` 或 `IIA_SERVE_TOKEN` 后，除 `/healthz` 外都要
  `X-Auth-Token` 头或 `?token=`；兼容 query token，但访问日志会把 `token`
  查询参数脱敏；公网部署还应加 HTTPS 反代。
- **v84 缓存**：同日同参数的报告会被复用（`reports_server/index.json`），
  加 `?force=1` 或 `--no-cache` 可强制重跑。
- 分析是同步阻塞的（单进程锁），一次一个请求；长任务请用队列（本版不做）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hmac
import html
import json
import os
import pathlib
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = pathlib.Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

_LOCK = threading.Lock()
#: v84：可选鉴权。设置后所有接口（/healthz 除外）要求 `X-Auth-Token` 头或 `?token=`。
#: 默认空 = 沿用「只绑 127.0.0.1、无鉴权」的本地模式（文档已警告不要公网）。
_AUTH_TOKEN = os.environ.get("IIA_SERVE_TOKEN", "").strip()
_CACHE_INDEX = BASE / "reports_server" / "index.json"
_CACHE_LOCK = threading.Lock()
_CACHE_ENABLED = True


def _constant_time_equals(candidate: str, expected: str) -> bool:
    """常量时间比较鉴权 token（避免按字符提前返回的时序差异）。"""
    try:
        return hmac.compare_digest(
            str(candidate).encode("utf-8"), str(expected).encode("utf-8"))
    except Exception:                                       # noqa: BLE001
        return False


def _safe_log_target(path: str) -> str:
    """日志里的请求目标：把 `token` 等查询参数的值脱敏，路径/其他参数保留。"""
    try:
        parsed = urllib.parse.urlsplit(path)
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if pairs:
            cleaned = [
                (k, "<redacted>" if "token" in k.lower() else v)
                for k, v in pairs
            ]
            query = urllib.parse.urlencode(cleaned, doseq=True, safe="<>")
            parsed = parsed._replace(query=query)
        return urllib.parse.urlunsplit(parsed)
    except Exception:                                       # noqa: BLE001
        return path


_TOKEN_QUERY_LOG_RE = re.compile(
    r"(?i)([?&;][^=\s&;\"']*token[^=\s&;\"']*=)[^&;\s\"']*")

INDEX = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>指数投资分析 · 本地服务</title>
<style>body{font-family:-apple-system,"Microsoft YaHei",sans-serif;max-width:760px;
margin:40px auto;padding:0 16px;line-height:1.7}input{padding:8px;width:60%}
button{padding:8px 16px}code{background:#f2f4f7;padding:2px 5px;border-radius:4px}
.warn{color:#a15c00}</style>
<h1>指数投资分析 · 本地服务（v82）</h1>
<form action="/analyze" method="get">
  <input name="q" placeholder="沪深300 / 000300 / hs300" value="沪深300">
  <label><input type="checkbox" name="synthetic" value="1"> 合成数据</label>
  <button>跑分析</button>
</form>
<p>直接访问：<code>/analyze?q=沪深300</code>；健康检查：<code>/healthz</code>。</p>
<p class="warn">⚠️ 本服务无鉴权。默认只监听 127.0.0.1；用 <code>--host 0.0.0.0</code>
开放局域网，切勿暴露公网。</p>
</html>"""


def _cache_key(q: str, synthetic: bool) -> str:
    return f"{q.strip()}|{'synthetic' if synthetic else 'real'}|{dt.date.today().isoformat()}"


def _cache_load() -> dict:
    try:
        obj = json.loads(_CACHE_INDEX.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def _cache_get(key: str) -> pathlib.Path | None:
    """同日同参数的已完成报告直接复用，避免每次刷新都重跑 80 秒分析。"""
    p = _cache_load().get(key)
    if p and pathlib.Path(p).is_file():
        return pathlib.Path(p)
    return None


def _cache_put(key: str, path: pathlib.Path) -> None:
    with _CACHE_LOCK:
        idx = _cache_load()
        idx[key] = str(path)
        _CACHE_INDEX.parent.mkdir(parents=True, exist_ok=True)
        _CACHE_INDEX.write_text(json.dumps(idx, ensure_ascii=False, indent=1),
                                encoding="utf-8")


def analyze_query(q: str, synthetic: bool = False, *, force: bool = False) -> pathlib.Path:
    """跑一次完整分析，返回 HTML 报告路径（同步、进程内串行；同日结果复用）。"""
    import run as run_mod
    key = _cache_key(q, synthetic)
    if _CACHE_ENABLED and not force:
        hit = _cache_get(key)
        if hit is not None:
            return hit
    with _LOCK:
        # 双重检查：等锁期间另一个请求可能已经跑完
        if not force:
            hit = _cache_get(key)
            if hit is not None:
                return hit
        res = run_mod.run(q, synthetic=synthetic,
                          out_dir=BASE / "reports_server")
        if not res.ok:
            raise RuntimeError(getattr(res, "reason", "分析失败"))
        path = pathlib.Path(res.html)
        _cache_put(key, path)
        return path


class Handler(BaseHTTPRequestHandler):
    server_version = "iia-serve/1.0"

    def _authorized(self) -> bool:
        if not _AUTH_TOKEN:
            return True
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        if _constant_time_equals((qs.get("token") or [""])[0], _AUTH_TOKEN):
            return True
        return _constant_time_equals(self.headers.get("X-Auth-Token", ""), _AUTH_TOKEN)

    def _send(self, code: int, body: str, ctype: str) -> None:
        raw = body.encode("utf-8", "replace")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/healthz":
            self._send(200, json.dumps({"ok": True, "version": _version(),
                                        "auth": bool(_AUTH_TOKEN)}),
                       "application/json; charset=utf-8")
            return
        if not self._authorized():
            self._send(401, "unauthorized：需要 X-Auth-Token 或 ?token=",
                       "text/plain; charset=utf-8")
            return
        if parsed.path in ("/", "/index.html"):
            self._send(200, INDEX, "text/html; charset=utf-8")
            return
        if parsed.path == "/version":
            self._send(200, _version(), "text/plain; charset=utf-8")
            return
        if parsed.path == "/analyze":
            q = (qs.get("q") or [""])[0].strip()
            if not q:
                self._send(400, "缺少参数 q（指数名或代码）", "text/plain; charset=utf-8")
                return
            synthetic = (qs.get("synthetic") or ["0"])[0] in ("1", "true", "yes")
            force = (qs.get("force") or ["0"])[0] in ("1", "true", "yes")
            try:
                path = analyze_query(q, synthetic=synthetic, force=force)
                self._send(200, path.read_text(encoding="utf-8"),
                           "text/html; charset=utf-8")
            except Exception as e:  # noqa: BLE001
                self._send(500, f"分析失败：{type(e).__name__}: {html.escape(str(e))}",
                           "text/plain; charset=utf-8")
            return
        self._send(404, "not found", "text/plain; charset=utf-8")

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """用脱敏后的请求目标记录访问日志，替换默认 log_request 的完整 self.requestline。"""
        if isinstance(code, int):
            code = str(code)
        target = _safe_log_target(getattr(self, "path", "") or "")
        command = getattr(self, "command", "")
        version = getattr(self, "request_version", "")
        line = f"{command} {target} {version}".strip() if target else getattr(self, "requestline", "")
        self.log_message('"%s" %s %s', line, str(code), str(size))

    def log_message(self, fmt: str, *args) -> None:
        msg = _TOKEN_QUERY_LOG_RE.sub(r"\1<redacted>", fmt % args)
        sys.stderr.write("[serve] " + msg + "\n")


def _version() -> str:
    try:
        return (BASE / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "?"


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    httpd = ThreadingHTTPServer((host, port), Handler)
    actual = httpd.server_port
    print(f"✓ 指数投资分析服务：http://{host}:{actual}/")
    if host not in ("127.0.0.1", "localhost"):
        print("  ⚠️ 已开放到非本机地址；本服务无鉴权，不要暴露到公网。")
    print("  Ctrl-C 停止。")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n停止。")
    finally:
        httpd.server_close()


def main(argv: list[str] | None = None) -> int:
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(prog="serve.py",
                                 description="本机/局域网报告服务（v82）")
    ap.add_argument("--host", default="127.0.0.1",
                    help="绑定地址（默认 127.0.0.1；0.0.0.0=局域网，无鉴权）")
    ap.add_argument("--port", type=int, default=8765, help="端口（0=自动）")
    ap.add_argument("--auth-token", default=None,
                    help="可选访问令牌（默认取 IIA_SERVE_TOKEN；设置后除 /healthz 外都需鉴权）")
    ap.add_argument("--no-cache", action="store_true", help="禁用同日报告复用")
    args = ap.parse_args(argv)
    global _AUTH_TOKEN, _CACHE_ENABLED
    if args.auth_token is not None:
        _AUTH_TOKEN = args.auth_token.strip()
    if args.no_cache:
        _CACHE_ENABLED = False
    serve(args.host, args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
