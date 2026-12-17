#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""onboarding_check.py —— 换机/新终端安装后的只读提醒（v391）。

只检查、只提醒：绝不写配置、绝不打印任何令牌、绝不阻止安装或分析。
  1. Gitee 写令牌：只读选指/分析不需要；要在本机发布代码才需要配置。
  2. 理杏仁 API：缺失→提醒配置；真实探测失败→提醒更新令牌/检查订阅到期；有效→确认。
只用标准库，便携 embeddable Python 也能运行。
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = pathlib.Path(__file__).resolve().parent
LIX_URL = "https://open.lixinger.com/api/cn/index/fundamental"


def _gitee(home: pathlib.Path) -> dict:
    env = os.environ.get("GITEE_TOKEN", "").strip()
    raw, source, user, token = "", "", "", env
    if env:
        raw, source = env, "环境变量 GITEE_TOKEN"
    else:
        for p in (home / ".gitee_credential", BASE / ".gitee_credential"):
            if p.is_file():
                raw = p.read_text(encoding="utf-8-sig").strip()
                source = str(p)
                u = urllib.parse.urlsplit(raw if "://" in raw else "https://" + raw)
                user, token = u.username or "", u.password or ""
                break
    if not token:
        return {"state": "missing", "source": source or "未配置",
                "message": "尚未配置 Gitee 写令牌。只读拉取/选指/分析不需要它；若这台终端要修改并发布 Gitee 代码，请生成 projects 权限的私人令牌，私密写入本机 ~/.gitee_credential（格式 https://Gitee用户名:令牌@gitee.com）。不要发聊天、不要写进仓库。"}
    try:
        url = "https://gitee.com/api/v5/user"
        headers = {"User-Agent": "iia-onboarding/391", "Accept": "application/json"}
        if raw and not env and user:
            headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()
        else:
            url += "?access_token=" + urllib.parse.quote(token)
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=15) as r:
            code = r.status
        if code == 200:
            return {"state": "valid", "source": source,
                    "message": "Gitee 写令牌有效（可发布代码）。只读终端无需配置写令牌。"}
        return {"state": "invalid", "source": source, "message": f"Gitee 写令牌校验返回 HTTP {code}，请更新私人令牌。"}
    except urllib.error.HTTPError as e:
        return {"state": "invalid", "source": source, "message": f"Gitee 写令牌校验失败（HTTP {e.code}）：可能过期或被撤销，请到 Gitee 私人令牌页更新。"}
    except Exception as e:  # noqa: BLE001
        return {"state": "unknown", "source": source, "message": f"Gitee 写令牌已配置，但当前无法联网验证（{type(e).__name__}）；可稍后重试。"}


def _token_from_file(p: pathlib.Path) -> str:
    """解析单个私有 token 文件（含 `lixinger_tokens=` 镜像/多行/注释/JSON）。

    v393 评审 L-04：这里原先自己按“第一条非注释整行”解析，会把
    `~/.lixinger_secrets` 的 `lixinger_tokens=T1,T2` 整行拿去探测，正确凭据被
    误报 invalid。直接复用 `config._token_from_file()`，与 `read_token()`/候选池
    保持同一套格式规则；导入失败时保留一个同语义的最小兜底（只读，不抛）。
    """
    try:
        if str(BASE) not in sys.path:
            sys.path.insert(0, str(BASE))
        import config
        return config._token_from_file(p)
    except Exception:  # noqa: BLE001
        pass
    try:
        raw = p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""
    if p.suffix.lower() == ".json":
        try:
            obj = json.loads(raw)
        except ValueError:
            return ""
        if isinstance(obj, dict):
            for key in ("token", "lixinger_token", "access_token"):
                val = obj.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        return ""
    lines = [ln.strip() for ln in raw.splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    mirror_seen = False
    for ln in lines:
        if "=" not in ln:
            continue
        key, _, val = ln.partition("=")
        key = key.strip()
        if key not in ("lixinger_tokens", "lixinger_saved_at"):
            continue
        mirror_seen = True
        if key != "lixinger_tokens":
            continue
        for tok in val.split(","):
            tok = tok.strip()
            if tok:
                return tok
    if mirror_seen:
        return ""
    return lines[0] if lines else ""


def _lixinger(home: pathlib.Path) -> dict:
    token, source = os.environ.get("LIXINGER_TOKEN", "").strip(), "环境变量 LIXINGER_TOKEN"
    if not token:
        for p in (home / ".lixinger_token", home / ".lixinger_tokens",
                  home / ".lixinger_secrets", home / ".lixinger" / "token.json"):
            if not p.is_file():
                continue
            val = _token_from_file(p)
            if val:
                token, source = val, str(p)
                break
    if not token:
        return {"state": "missing", "source": "未配置",
                "message": "尚未配置理杏仁 API token。请把有效 token 私密放入本机私有文件（如 ~/.lixinger_tokens 一行一个，或运行 python token_restore.py --from-file <私有文件>）；不要发聊天、不要写进仓库。若订阅已到期，请到理杏仁续费/更新，不要新建多颗令牌。"}
    # 复用仓库唯一的官方探测实现（纯标准库）：它区分 401 无效 / 403 无权限 / 429 限流 / 网络错误。
    try:
        if str(BASE) not in sys.path:
            sys.path.insert(0, str(BASE))
        import token_probe
        ok, detail = token_probe.probe_one(token)
        if ok:
            return {"state": "valid", "source": source,
                    "message": "理杏仁 API 当前有效（真实探测成功）。以后若报 401/权限错误，请先检查订阅是否到期：到期请到理杏仁续费/更新，不要新建多颗令牌。"}
        return {"state": "invalid", "source": source,
                "message": f"理杏仁 API 探测未通过（{str(detail)[:100]}）。请更新有效 token，或检查订阅/权限是否到期并续费/更新理杏仁 API。"}
    except Exception as e:  # noqa: BLE001
        return {"state": "unknown", "source": source,
                "message": f"理杏仁 token 已配置，但当前无法联网验证（{type(e).__name__}）。请检查网络后重试；若后续报 401，请更新 API/检查订阅是否到期。"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="换机/新终端只读提醒：Gitee 写令牌 + 理杏仁 API")
    ap.add_argument("--home", default="", help=argparse.SUPPRESS)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    home = pathlib.Path(a.home).expanduser() if a.home else pathlib.Path.home()
    g = _gitee(home)
    l = _lixinger(home)
    if a.json:
        print(json.dumps({"gitee": g, "lixinger": l}, ensure_ascii=False))
        return 0
    print("\n================ 换机 / 新终端 · 自动提醒（只读检查）================")
    icon_g = {"valid": "✅", "missing": "ℹ️", "invalid": "⚠️", "unknown": "⚠️"}[g["state"]]
    print(f"{icon_g} [Gitee 写令牌] {g['message']}")
    icon_l = {"valid": "✅", "missing": "⚠️", "invalid": "⚠️", "unknown": "⚠️"}[l["state"]]
    print(f"{icon_l} [理杏仁 API] {l['message']}")
    if g["state"] != "valid" or l["state"] != "valid":
        print("👉 需要你做的：按上面标 ⚠️ 的提醒，在本机私密配置/更新对应凭据；标 ℹ️ 的 Gitee 写令牌只影响发布代码，不影响只读选指。")
    print("本检查只读：不修改任何配置、不打印令牌、不阻止安装与使用。")
    print("=====================================================================")
    return 0


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
