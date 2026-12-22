# -*- coding: utf-8 -*-
"""发布后回读校验：远端五处版本载体 + manifest 文档指纹必须一致。

这是 v242 事故的硬闸门：只提交、不校验远端，就可能出现
“代码 v242、方案 v241、manifest 指纹还是本地 v242”的残缺版本。
release.py 在 git push 成功后必须调用本模块；失败即发布失败。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
REPO = "rising-of-the-dragon/index-investment-analysis"
RAW = "https://gitee.com/" + REPO + "/raw/main/"
API = "https://gitee.com/api/v5/repos/" + REPO + "/contents/"


def _remote_text(path: str) -> str:
    token = os.environ.get("GITEE_TOKEN", "").strip()
    url = API + urllib.parse.quote(path) + "?ref=main"
    if token:
        url += "&access_token=" + token
    try:
        data = json.loads(urllib.request.urlopen(url, timeout=30).read())
        return base64.b64decode(data["content"]).decode("utf-8")
    except Exception:  # noqa: BLE001
        return urllib.request.urlopen(RAW + urllib.parse.quote(path), timeout=30).read().decode("utf-8")


def _ver_from_text(text: str) -> str:
    m = re.search(r"版本\s*\*{0,2}\s*(\d+)", text)
    return m.group(1) if m else ""


def _skill_ver(text: str) -> str:
    m = re.search(r"(?m)^version:\s*(\d+)\s*$", text)
    return m.group(1) if m else ""


def _docs_hash(arch: str, record: str) -> str:
    h = hashlib.sha256()
    for name, text in (("指数投资分析Skill方案.md", arch), ("论证过程记录.md", record)):
        h.update(name.encode("utf-8"))
        h.update(text.encode("utf-8"))
    return h.hexdigest()


def verify_remote(expected: str | None = None) -> list[str]:
    """返回不一致清单；空列表表示远端完整。"""
    expected = expected or (BASE / "VERSION").read_text(encoding="utf-8").strip()
    issues: list[str] = []
    try:
        ver = _remote_text("VERSION").strip()
        manifest = json.loads(_remote_text("manifest.json"))
        arch = _remote_text("指数投资分析Skill方案.md")
        record = _remote_text("论证过程记录.md")
        skill = _remote_text("SKILL.md")
    except Exception as e:  # noqa: BLE001
        return [f"远端读取失败：{type(e).__name__}: {e}"]

    if ver != expected:
        issues.append(f"远端 VERSION={ver} != 本地发布版本={expected}")
    if str(manifest.get("version")) != ver:
        issues.append(f"manifest.version={manifest.get('version')} != VERSION={ver}")
    if _ver_from_text(arch) != ver:
        issues.append(f"架构方案版本={_ver_from_text(arch)} != VERSION={ver}")
    if _ver_from_text(record) != ver:
        issues.append(f"论证记录版本={_ver_from_text(record)} != VERSION={ver}")
    if _skill_ver(skill) != ver:
        issues.append(f"SKILL.version={_skill_ver(skill)} != VERSION={ver}")
    live = _docs_hash(arch, record)
    if manifest.get("docs_sha256") != live:
        issues.append(f"manifest.docs_sha256={str(manifest.get('docs_sha256'))[:12]}… "
                      f"!= 远端文档实际={live[:12]}…")
    return issues


def main() -> int:
    issues = verify_remote()
    if issues:
        print("✗ 远端发布不完整：")
        for x in issues:
            print("   ", x)
        return 1
    print("✓ 远端发布完整：VERSION / manifest / 方案 / 记录 / SKILL / 文档指纹一致")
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
