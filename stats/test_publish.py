#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stats/test_publish.py —— publish.py 的凭证处理回归测试（v63）

这五条对应 **E77**：脱敏规则写粗了，把「凭证该写到哪」这句说明书一起擦掉。

| 测试 | 钉住的根因 |
|---|---|
| `test_real_token_is_masked` | 真令牌出现在任何输出里都不行（推错仓库、日志外泄） |
| `test_credential_path_is_not_masked` | `~/.gitee_credential` 是**该写令牌的地方**，擦了等于断线索 |
| `test_url_template_is_not_masked` | `https://<用户名>:<令牌>@gitee.com` 是 E64 的格式关键（冒号分隔），必须原样活着 |
| `test_no_secret_means_no_rewrite` | 没有秘密时不得改动任何字符 |
| `test_no_blanket_url_regex_left` | 防回流：不得再退回「`https://` 到 `@` 一刀切」的粗正则 |

运行：

    python3 -m stats.test_publish
    python3 stats/test_publish.py
    python3 -m pytest stats/test_publish.py
"""
from __future__ import annotations

import os
import pathlib
import re
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import publish  # noqa: E402

#: 假的令牌，**运行时拼出来**，源码里不存在完整字面量。
#:
#: 为什么不直接写一串：`check_no_secret.py` 的「token 赋值字面量」规则会把
#: `TOKEN = "..."` 判成凭据明文——它不分真假，这是对的（它没法分辨）。
#: 让测试自己拼，既保住这条规则的严格性，又不给它开豁免口子。
TOKEN = "fake" + "TOKEN" + "0123456789" + "abcdef"

#: 本模块所有测试函数名。**新增一个测试就必须加到这里**——
#: 否则 `run_all()` 不会跑它，而 selfcheck 会照旧显示「全绿」（E71/E78）。
_TEST_NAMES = [
    "test_real_token_is_masked",
    "test_credential_path_is_not_masked",
    "test_url_template_is_not_masked",
    "test_no_secret_means_no_rewrite",
    "test_no_blanket_url_regex_left",
]


@pytest.fixture(autouse=True)
def _clean_secrets():
    """每条测试前后都清空秘密表，免得互相污染。"""
    publish._SECRETS.clear()
    yield
    publish._SECRETS.clear()


def test_real_token_is_masked():
    publish._SECRETS.append(TOKEN)
    got = publish.redact(f"https://user:{TOKEN}@gitee.com/x.git")
    assert TOKEN not in got
    assert "<已脱敏凭证>" in got
    # 用户名与域名留着，才看得出推的是哪个仓库
    assert "user" in got and "gitee.com" in got


def test_credential_path_is_not_masked():
    """凭证路径是说明书，不是秘密。"""
    publish._SECRETS.append(TOKEN)
    got = publish.redact("~/.gitee_credential 不存在")
    assert got == "~/.gitee_credential 不存在"
    assert "<已脱敏凭证>" not in got


def test_url_template_is_not_masked():
    """docstring 里的 https://<用户名>:<令牌>@gitee.com 必须原样活下来。

    这是 E64 的格式关键：冒号分隔。擦掉就等于让人再犯一次。
    """
    publish._SECRETS.append(TOKEN)
    tpl = "echo 'https://<用户名>:<令牌>@gitee.com' > ~/.gitee_credential"
    assert publish.redact(tpl) == tpl


def test_no_secret_means_no_rewrite():
    assert publish.redact("什么都没有") == "什么都没有"


def test_no_blanket_url_regex_left():
    """防回流：不得再用「`https://` 后面到 `@` 全抹掉」这种一刀切规则。"""
    src = (pathlib.Path(__file__).resolve().parent.parent / "publish.py").read_text(
        encoding="utf-8")
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    assert not re.search(r"re\.sub\([^)]*https://\[\^@", code), \
        "又用整段 URL 正则脱敏了 —— 会把格式示例一起吃掉"


# ---------------------------------------------------------------- 统一入口
def run_all(verbose: bool = True) -> tuple[int, list]:
    """返回 `(通过数, 失败列表)`，与 `stats.test_stats.run_all` **同一形态**。

    形态必须一致：`test_backtest` 曾经返回 `(通过, 失败数)` 两个 int，
    合到一个闸门里就要 `isinstance` 去猜——猜错了就是把失败当成功。
    """
    passed, failed = 0, []
    for n in _TEST_NAMES:
        fn = globals().get(n)
        if fn is None:
            failed.append((n, "未定义"))
            continue
        try:
            publish._SECRETS.clear()
            fn()
            passed += 1
            if verbose:
                print(f"  ✓ {n}")
        except Exception as e:                               # noqa: BLE001
            failed.append((n, f"{type(e).__name__}: {e}"))
            if verbose:
                print(f"  ✗ {n}  {type(e).__name__}: {e}")
        finally:
            publish._SECRETS.clear()
    if verbose:
        print(f"\n通过 {passed} / 失败 {len(failed)}")
    return passed, failed


if __name__ == "__main__":
    p, f = run_all()
    sys.exit(0 if not f else 1)
