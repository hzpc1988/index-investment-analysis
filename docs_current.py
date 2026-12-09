# -*- coding: utf-8 -*-
"""生成并校验非历史类 Markdown，避免 README/AGENTS/AUTO/TOKEN 再次漂移。

历史文档 CHANGELOG.md、论证过程记录.md 不在这里生成，保留版本演进原貌。
"""
from __future__ import annotations

import argparse
import pathlib
import sys

BASE = pathlib.Path(__file__).resolve().parent
STAMP = "<!-- 本文件由 docs_current.py 生成；版本：{version} -->"

TEMPLATES: dict[str, str] = {
    "README.md": """{stamp}
# 指数投资分析

当前版本：**v{version}**

唯一入口：

```text
python atlas.py 选指
```

## 产物

```text
{screen_dir}/<日期>/选指报告_<日期>.html
{dist_dir}/<日期>/估值分布_<日期>.html
{atlas_dir}/<日期>/估值分布与选指报告_<日期>.html
```

合并报告默认是**单文件**，不依赖旁边的子报告。

## 当前口径

```text
{states}
{order_name}：非负值在前，负值在后，同号内升序；
负值按更高估值处理。
```

## 文档分工

```text
SKILL.md                 技能触发与输出约束
架构论证方案.md          口径唯一权威源
数字口径与数字审计.md    数字定义与审计规则
AGENTS.md                AI 开工须知
AUTO.md                  自动化/发布/回归
CHANGELOG.md             历史版本记录
论证过程记录.md          历史论证记录
```

README、AGENTS、AUTO、TOKEN 由 `docs_current.py` 自动生成；  
不要在生成文件里手写版本号或报告路径。
""",
    "AGENTS.md": """{stamp}
# AGENTS.md：开工须知

当前版本：**v{version}**

## 用户说“选指”

```text
python atlas.py 选指
```

一次生成：

```text
{screen_dir}/<日期>/选指报告_<日期>.html
{dist_dir}/<日期>/估值分布_<日期>.html
{atlas_dir}/<日期>/估值分布与选指报告_<日期>.html
```

## 报告口径

```text
可投候选：全部硬条件通过
否决：有明确失败原因
未判定：数据不足，不构成否决
```

不对外输出 L0-L4。

## 硬约束

```text
不把 token 写进仓库
不伪造未核实数据
不把未判定塞进否决
不因缺数据降门槛
```

## 文档

```text
口径看 架构论证方案.md
技能看 SKILL.md
版本演进看 CHANGELOG.md / 论证过程记录.md
```

本文件由 `docs_current.py` 自动生成。
""",
    "AUTO.md": """{stamp}
# 自动化与发布

当前版本：**v{version}**

## 常跑

```text
python atlas.py 选指
python ci_check.py
python selfcheck.py
```

## 发布闸门

```text
ci_check.py      语法/版本/平台回归/凭据扫描
selfcheck.py     版本/文档指纹/架构完整性
docs_current.py  生成文档版本戳与路径校验
```

## 平台限制（仍然需要人的地方）

```text
WorkBuddy / 千问等平台是否可用，取决于平台是否提供执行入口。
公开仓库不自动恢复 token；IIA_TOKEN_URL / IIA_TOKEN_FILE 只能由本机私有渠道提供。
新终端可先跑 session_start.py 做版本/预检/token 状态检查。
平台仍可能需要人放一次 token；这不是代码能绕过的。
```

## 文档

```text
README.md / AGENTS.md / AUTO.md / TOKEN-恢复指引.md / WORKBUDDY.md
由 docs_current.py 在版本升级时自动重写。
```

历史文档不自动改写：

```text
CHANGELOG.md
论证过程记录.md
```

## 红线

```text
不提交 token
不跳过 CI
不改历史记录冒充当前口径
```
""",
    "WORKBUDDY.md": """{stamp}
# WorkBuddy 工作指令

当前版本：**v{version}**

```text
触发词 → python atlas.py <触发词>
单指数 → python analyze.py <指数>
功能二 → python screen.py --screen-only
功能一 → python distribution.py --distribution-only
```

不要再复制触发词清单；唯一来源是 `triggers.py`。  
口径看 `架构论证方案.md`，技能看 `SKILL.md`。
""",
    "TOKEN-恢复指引.md": """{stamp}
# Token 恢复指引

当前版本：**v{version}**

## 原则

```text
token 只放本机私有文件
绝不写入仓库
绝不提交到公开仓库
```

## 本机已有 token

```text
python preflight.py
python analyze.py 沪深300
```

## 新终端

```text
1. 从私有渠道取得 token
2. 写入本机 ~/.lixinger_tokens
3. python preflight.py
4. python token_probe.py
```

## 仓库不保存

```text
不保存 token 密文
不保存可派生密钥
不保存恢复用公开常量
```

本文件由 `docs_current.py` 自动生成。
""",
}


def _version() -> int:
    return int((BASE / "VERSION").read_text(encoding="utf-8").strip())


def facts() -> dict[str, str]:
    """从代码读取公开事实；代码锚点缺失就让发布/CI 失败。"""
    atlas = (BASE / "atlas.py").read_text(encoding="utf-8")
    screen = (BASE / "screen.py").read_text(encoding="utf-8")
    percentile = (BASE / "stats" / "percentile.py").read_text(encoding="utf-8")
    for token in ("reports_screen", "reports_distribution", "reports_atlas"):
        if token not in atlas:
            raise SystemExit(f"atlas.py 缺少报告目录锚点：{token}")
    for status in ('"selected"', '"rejected"', '"unjudged"'):
        if status not in screen:
            raise SystemExit(f"screen.py 缺少状态锚点：{status}")
    if "PC估值排序" not in percentile:
        raise SystemExit("stats/percentile.py 缺少 PC估值排序 锚点")
    return {
        "screen_dir": "reports_screen",
        "dist_dir": "reports_distribution",
        "atlas_dir": "reports_atlas",
        "order_name": "PC估值排序",
        "states": "{states}",
    }


def render(name: str, version: int) -> str:
    body = TEMPLATES[name].format(
        version=version, stamp=STAMP.format(version=version), **facts())
    return body.rstrip() + "\n"


def write_all() -> None:
    v = _version()
    for name in TEMPLATES:
        (BASE / name).write_text(render(name, v), encoding="utf-8", newline="\n")


def check() -> list[str]:
    v = _version()
    errors: list[str] = []
    for name in TEMPLATES:
        p = BASE / name
        if not p.is_file():
            errors.append(f"{name} 缺失")
            continue
        want = render(name, v)
        got = p.read_text(encoding="utf-8")
        if got != want:
            errors.append(f"{name} 与 v{v} 生成内容不一致")
    return errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    if args.write:
        write_all()
        print(f"已生成 {len(TEMPLATES)} 份文档：v{_version()}")
        return 0
    errs = check()
    if errs:
        print("✗ 文档不一致：")
        for e in errs:
            print("  -", e)
        return 1
    print(f"✓ 文档一致：v{_version()}，{len(TEMPLATES)} 份")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
