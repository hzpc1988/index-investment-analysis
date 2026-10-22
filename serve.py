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
- 分析是同步阻塞的（单进程锁），一次一个请求；长任务请用队列（本版不做）。
"""
from __future__ import annotations

import argparse
import html
import json
import pathlib
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = pathlib.Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

_LOCK = threading.Lock()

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


def analyze_query(q: str, synthetic: bool = False) -> pathlib.Path:
    """跑一次完整分析，返回 HTML 报告路径（同步、进程内串行）。"""
    import run as run_mod
    with _LOCK:
        res = run_mod.run(q, synthetic=synthetic,
                          out_dir=BASE / "reports_server")
    if not res.ok:
        raise RuntimeError(getattr(res, "reason", "分析失败"))
    return pathlib.Path(res.html)


class Handler(BaseHTTPRequestHandler):
    server_version = "iia-serve/1.0"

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
            self._send(200, json.dumps({"ok": True, "version": _version()}),
                       "application/json; charset=utf-8")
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
            try:
                path = analyze_query(q, synthetic=synthetic)
                self._send(200, path.read_text(encoding="utf-8"),
                           "text/html; charset=utf-8")
            except Exception as e:  # noqa: BLE001
                self._send(500, f"分析失败：{type(e).__name__}: {html.escape(str(e))}",
                           "text/plain; charset=utf-8")
            return
        self._send(404, "not found", "text/plain; charset=utf-8")

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("[serve] " + (fmt % args) + "\n")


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
    args = ap.parse_args(argv)
    serve(args.host, args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
