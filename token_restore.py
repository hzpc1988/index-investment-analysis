#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""token_restore.py —— 私有渠道 token 自动恢复（v82）

## 为什么需要它

用户原话：「跨终端跨平台跨对话全自动上行下载最新版本，这是目的」。
v67–v77 用「公开仓库密文 + 公开常量」实现自动恢复，结果等于把 token 公开（v78 已删）。
删掉之后，新沙箱/新终端又回到「人肉粘 token」——这是用户的真实痛点
（WorkBuddy 容器看不到 Windows 的 `~`，就是同一件事的现场）。

v82 给一条**安全的私有渠道**：token 只放在用户自己的私有位置，仓库只负责取。

    IIA_TOKEN_URL     https://…/token.txt     私有网盘直链 / 平台 secret 注入
    IIA_TOKEN_FILE    D:\\private\\token.txt   本机私有路径（跨进程/跨沙箱挂载时用）
    IIA_TOKEN_HEADER  Authorization: Bearer …  可选，给需要鉴权的私有链接

优先级：`LIXINGER_TOKEN` 环境变量（已有）> IIA_TOKEN_FILE > IIA_TOKEN_URL。
只在**本机没有 token** 时触发（preflight 调用），不覆盖已有 token。

## 安全边界（写清楚，不假装）

- 本模块**不把 token 写进仓库**，只写本机 `~/.lixinger_tokens`（用 secure_io 加固）。
- URL 本身可能含密钥：请用平台 secret 注入环境变量，不要写进仓库/脚本/聊天记录。
- 默认只接受 `https://`；`file://` 仅供本机/测试用，可用 `IIA_ALLOW_FILE_URL=0` 关掉。
- 取到的 token 只打印前 4 位（掩码），不落日志。

## 用法

    python3 token_restore.py --status
    python3 token_restore.py --from-file D:\\private\\token.txt
    python3 token_restore.py --url https://private.example/token.txt
    python3 token_restore.py --url https://private.example/token.json --header "Authorization: Bearer x"

退出码：0 成功 / 2 没有可用来源 / 3 取到但解析失败
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = pathlib.Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import secure_io  # noqa: E402

TOKEN_FILE = pathlib.Path.home() / ".lixinger_tokens"
ENV_URL = "IIA_TOKEN_URL"
ENV_FILE = "IIA_TOKEN_FILE"
ENV_HEADER = "IIA_TOKEN_HEADER"
ENV_ALLOW_FILE = "IIA_ALLOW_FILE_URL"

UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")


def mask(tok: str) -> str:
    return f"{tok[:4]}…（{len(tok)} 位）" if tok else "(空)"


def parse_token(text: str) -> str | None:
    """从纯 token / JSON / 带说明的文本里提取 token 本体。取不到返回 None。"""
    if not text or not text.strip():
        return None
    raw = text.strip()
    # 1) JSON：{"token": "..."} / {"lixinger_tokens": "..."} / 数组
    try:
        obj = json.loads(raw)
    except ValueError:
        obj = None
    if isinstance(obj, dict):
        for key in ("token", "lixinger_token", "access_token", "lixinger_tokens"):
            v = obj.get(key)
            if isinstance(v, str) and v.strip():
                return _clean(v)
            if isinstance(v, list):
                for item in v:
                    if isinstance(item, str) and item.strip():
                        return _clean(item)
        return None
    if isinstance(obj, list):
        for item in obj:
            if isinstance(item, str) and item.strip():
                return _clean(item)
        return None
    # 2) UUID 形态
    m = UUID_RE.search(raw)
    if m:
        return m.group(0)
    # 3) 裸 token（非 UUID 形态的旧/新 token）
    first = raw.splitlines()[0].strip().strip('"').strip("'")
    if 20 <= len(first) <= 128 and re.fullmatch(r"[0-9A-Za-z_.:\-]+", first):
        return first
    return None


def _clean(v: str) -> str | None:
    v = v.strip().strip('"').strip("'")
    if not v:
        return None
    m = UUID_RE.search(v)
    return m.group(0) if m else v


class _SameOriginHTTPSRedirectHandler(urllib.request.HTTPRedirectHandler):
    """只允许同源且仍为 https 的重定向；跨域/降级在发请求前就拒绝。

    默认 ``HTTPRedirectHandler`` 会把原请求头（含 ``Authorization`` 与
    ``IIA_TOKEN_HEADER`` 注入的自定义敏感头）复制到任意 Location 主机，
    也不阻止 https→http 降级。这里的策略是拒绝，而不是降级后重试。
    """

    @staticmethod
    def _origin(parts) -> tuple[str, str, int | None]:
        scheme = (parts.scheme or "").lower()
        host = (parts.hostname or "").lower()
        try:
            port = parts.port
        except ValueError:
            port = None
        if port is None:
            port = 443 if scheme == "https" else (80 if scheme == "http" else None)
        return scheme, host, port

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        def reject(reason: str):
            try:
                if fp is not None:
                    fp.close()
            except Exception:                              # noqa: BLE001
                pass
            raise urllib.error.HTTPError(req.full_url, code, reason, headers, fp)

        try:
            target = urllib.parse.urljoin(req.full_url, newurl)
            old = urllib.parse.urlsplit(req.full_url)
            new = urllib.parse.urlsplit(target)
        except ValueError:
            reject("拒绝无法解析的重定向地址")
        if old.scheme.lower() != "https" or new.scheme.lower() != "https":
            reject("拒绝重定向到非 https 地址")
        if self._origin(old) != self._origin(new) or new.username or new.password:
            reject("拒绝跨源重定向（仅允许同源 https）")
        return super().redirect_request(req, fp, code, msg, headers, target)


def _build_opener() -> urllib.request.OpenerDirector:
    # 显式带证书校验的 HTTPSHandler；默认 HTTPRedirectHandler 被自定义策略替换
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        _SameOriginHTTPSRedirectHandler(),
    )


def _safe_url(url: str) -> str:
    """日志用：只保留 scheme://host[:port]，绝不带 path/query/fragment/userinfo。

    签名可能放在路径段里（如 /<secret>/token.txt），因此错误日志连 path 也不能输出。
    """
    try:
        u = urllib.parse.urlsplit(url)
        scheme = (u.scheme or "").lower()
        if not scheme:
            return "<无法显示的地址>"
        host = u.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        try:
            port = u.port
        except ValueError:
            port = None
        netloc = host
        if port is not None and not (
                (scheme == "https" and port == 443) or (scheme == "http" and port == 80)):
            netloc = f"{host}:{port}"
        return f"{scheme}://{netloc}" if netloc else f"{scheme}:"
    except Exception:                                       # noqa: BLE001
        return "<无法显示的地址>"


def _scrub_forms(secret: str) -> list[str]:
    """原值 + repr/JSON/bytes 转义形式（异常 repr 常把换行写成字面 \\\\n）。"""
    if not secret:
        return []
    forms = {secret}
    try:
        r = repr(secret)
        forms.add(r)
        if len(r) >= 2:
            forms.add(r[1:-1])
    except Exception:                                       # noqa: BLE001
        pass
    try:
        j = json.dumps(secret)
        forms.add(j)
        if len(j) >= 2:
            forms.add(j[1:-1])
    except Exception:                                       # noqa: BLE001
        pass
    try:
        b = repr(secret.encode("utf-8", "surrogatepass"))
        forms.add(b)
        if b.startswith(("b'", 'b"')) and len(b) >= 3:
            forms.add(b[2:-1])
    except Exception:                                       # noqa: BLE001
        pass
    return sorted((f for f in forms if f), key=len, reverse=True)


def _scrub(text: str, url: str = "", header: str = "") -> str:
    """把异常文本里可能回显的 URL/query/敏感头值（含 repr 转义形式）替换成脱敏占位。"""
    out = str(text)
    if url:
        safe = _safe_url(url)
        for form in _scrub_forms(str(url)):
            out = out.replace(form, safe)
        try:
            parts = urllib.parse.urlsplit(url)
            # urlsplit 会剥掉 URL 中的 \n/\r/\t；为覆盖 repr 里保留换行的 path，
            # 再从原始字符串手工切出未剥离控制字符的 path/query/fragment/password。
            raw = str(url)
            before_frag, _, raw_frag = raw.partition("#")
            raw_base, _, raw_query = before_frag.partition("?")
            scheme_at = raw_base.find("://")
            raw_path = ""
            raw_password = ""
            if scheme_at >= 0:
                slash_at = raw_base.find("/", scheme_at + 3)
                if slash_at >= 0:
                    raw_path = raw_base[slash_at:]
                authority = raw_base[scheme_at + 3:slash_at if slash_at >= 0 else len(raw_base)]
                if "@" in authority:
                    userinfo = authority.rsplit("@", 1)[0]
                    if ":" in userinfo:
                        raw_password = userinfo.split(":", 1)[1]
            for secret in (parts.query, parts.fragment, parts.password,
                           parts.path if len(parts.path) > 1 else "",
                           raw_query, raw_frag, raw_path if len(raw_path) > 1 else "",
                           raw_password):
                if secret:
                    for form in _scrub_forms(secret):
                        out = out.replace(form, "<已脱敏>")
        except ValueError:
            pass
    if header:
        _, _, value = header.partition(":")
        value = value.strip()
        if value:
            for form in _scrub_forms(value):
                out = out.replace(form, "<已脱敏>")
            bits = value.split(None, 1)
            if len(bits) == 2 and len(bits[1]) >= 4:
                for form in _scrub_forms(bits[1]):
                    out = out.replace(form, "<已脱敏>")
    return out


def _fetch(url: str, header: str = "", timeout: float = 15.0) -> str:
    if url.startswith("file:"):
        if os.environ.get(ENV_ALLOW_FILE, "1") != "1":
            raise RuntimeError(f"{ENV_ALLOW_FILE}=0，拒绝 file:// 来源")
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    if not url.startswith("https://"):
        raise RuntimeError("IIA_TOKEN_URL 必须是 https://（file:// 仅限本机/测试）")
    req = urllib.request.Request(url, headers={"User-Agent": "iia-token-restore/1.0"})
    if header:
        k, _, v = header.partition(":")
        if k.strip() and v.strip():
            req.add_header(k.strip(), v.strip())
    with _build_opener().open(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def install(token: str, dest: pathlib.Path | None = None) -> pathlib.Path:
    """把 token 写入本机明文池（一行一颗），权限尽力收紧。"""
    p = pathlib.Path(dest) if dest else TOKEN_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(token.strip() + "\n", encoding="utf-8")
    secure_io.harden(p)
    return p


def auto_restore() -> tuple[bool, str]:
    """按 IIA_TOKEN_FILE → IIA_TOKEN_URL 依次尝试。返回 (是否成功, 人话说明)。"""
    if os.environ.get("LIXINGER_TOKEN", "").strip():
        return False, "环境变量 LIXINGER_TOKEN 已提供 token，无需恢复"
    fp = os.environ.get(ENV_FILE, "").strip()
    if fp:
        path = pathlib.Path(fp).expanduser()
        try:
            tok = parse_token(path.read_text(encoding="utf-8", errors="replace"))
        except OSError as e:
            return False, f"{ENV_FILE} 读不到：{e}"
        if tok:
            install(tok)
            return True, f"已从 {ENV_FILE}（{mask(tok)}）恢复到本机 token 池"
        return False, f"{ENV_FILE} 里解析不出 token"
    url = os.environ.get(ENV_URL, "").strip()
    if url:
        try:
            text = _fetch(url, os.environ.get(ENV_HEADER, "").strip())
            tok = parse_token(text)
            if tok:
                install(tok)
                return True, f"已从 {ENV_URL}（{mask(tok)}）恢复到本机 token 池"
            return False, f"{ENV_URL} 返回内容里解析不出 token"
        except Exception as e:  # noqa: BLE001 - InvalidURL/HTTPException 等也必须安全摘要
            return False, f"{ENV_URL} 取不到：{getattr(e, 'code', type(e).__name__)}"
    return False, f"未设置 {ENV_URL} / {ENV_FILE}"


def local_token() -> str | None:
    """读「本机当前 token」：环境变量优先，其次本机明文池。不读仓库、不联网。"""
    env = os.environ.get("LIXINGER_TOKEN", "").strip()
    if env:
        return env
    if TOKEN_FILE.is_file():
        return parse_token(TOKEN_FILE.read_text(encoding="utf-8", errors="replace"))
    return None


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(
        prog="token_restore.py",
        description="私有渠道 token 恢复（v82；仓库只取，不存 token）")
    ap.add_argument("--status", action="store_true", help="只报告来源状态，不联网")
    ap.add_argument("--from-file", help="从本机私有文件恢复")
    ap.add_argument("--url", help="从私有 HTTPS 地址恢复")
    ap.add_argument("--header", default="", help='可选鉴权头，如 "Authorization: Bearer x"')
    ap.add_argument("--dest", help="写入位置（默认 ~/.lixinger_tokens）")
    ap.add_argument("--export", metavar="PATH",
                    help="把本机现有 token 导出为纯文本（上传到**私有**网盘用；禁止提交进仓库）")
    args = ap.parse_args(argv)

    if args.export:
        tok = local_token()
        if not tok:
            print("✗ 本机没有可导出的 token（先配一颗再导出）", file=sys.stderr)
            return 2
        out = pathlib.Path(args.export).expanduser()
        out.write_text(tok + "\n", encoding="utf-8")
        secure_io.harden(out)
        print(f"✓ 已导出到 {out}：{mask(tok)}（请上传到你的**私有**网盘；不要提交进仓库）")
        return 0

    if args.status or not (args.from_file or args.url):
        print(f"  token 池：{TOKEN_FILE}（存在={TOKEN_FILE.is_file()}）")
        print(f"  {ENV_FILE}：{'已设置' if os.environ.get(ENV_FILE) else '未设置'}")
        print(f"  {ENV_URL}：{'已设置' if os.environ.get(ENV_URL) else '未设置'}")
        print("  提示：URL 可能含密钥，请用平台 secret 注入环境变量，不要写进仓库。")
        return 0

    text = ""
    if args.from_file:
        try:
            text = pathlib.Path(args.from_file).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            print(f"✗ 读不到 {args.from_file}：{e}", file=sys.stderr)
            return 2
    else:
        try:
            text = _fetch(args.url, args.header)
        except Exception as e:  # noqa: BLE001
            # 默认只输出类别/HTTP code，不把底层异常文本（可能含签名 URL/header）写入日志。
            code = getattr(e, "code", None)
            summary = type(e).__name__ + (f" HTTP {code}" if code else "")
            print(f"✗ 取不到 {_safe_url(args.url)}：{summary}", file=sys.stderr)
            return 2

    tok = parse_token(text)
    if not tok:
        print("✗ 内容里解析不出 token（支持纯 token / JSON {\"token\":…}）", file=sys.stderr)
        return 3
    p = install(tok, pathlib.Path(args.dest) if args.dest else None)
    print(f"✓ 已写入 {p}：{mask(tok)}")
    return 0


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
