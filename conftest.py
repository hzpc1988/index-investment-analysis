# -*- coding: utf-8 -*-
"""pytest 基座：把临时目录放到仓库内可写目录。

DSH/Windows 沙箱里 `tempfile.mkdtemp()` 的默认基目录不可写，会让大量
与产品逻辑无关的测试以 PermissionError 假失败。这里只改测试基座，
不改任何生产代码路径。
"""
import pathlib
import os
import tempfile

# M-17/M-20：测试进程本身及所有未显式指定 env 的子进程默认走 UTF-8。
# 只改本 pytest 进程的环境（子进程继承），session 结束后恢复原值，
# 不会写回用户 shell，也不影响显式传 PYTHONIOENCODING/PYTHONUTF8 的编码回归用例。
_UTF8_ENV_KEYS = ("PYTHONUTF8", "PYTHONIOENCODING")
_ORIGINAL_UTF8_ENV = {k: os.environ.get(k) for k in _UTF8_ENV_KEYS}
_PROBE_LOG_ORIGINAL = None
os.environ["PYTHONUTF8"] = "1"
os.environ["PYTHONIOENCODING"] = "utf-8"

_BASE = pathlib.Path(__file__).resolve().parent / ".pytest_tmp"
_BASE.mkdir(parents=True, exist_ok=True)
tempfile.tempdir = str(_BASE)


import pytest as _pytest
import shutil as _shutil


@_pytest.fixture(autouse=True)
def _ensure_pytest_tmp():
    """每个用例前确保基目录存在。

    有些用例会运行真实的仓库入口（如 selfcheck/atlas/precompute），其自动清理
    可能顺带删除已被忽略的 `.pytest_tmp`。旧基座只在 import 时建一次目录，
    排在后面的 `tempfile.mkdtemp()` 用例就会因父目录消失而假失败（v394 复核实测）。
    这里只恢复测试基目录，不干预产品清理行为。
    """
    _BASE.mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(_BASE)
    yield


@_pytest.fixture(scope="session", autouse=True)
def _clean_pytest_tmp():
    yield
    _shutil.rmtree(_BASE, ignore_errors=True)
    for key, value in _ORIGINAL_UTF8_ENV.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@_pytest.fixture(scope="session", autouse=True)
def _isolate_real_probe_log():
    """M-19：整轮 pytest 把探活日志重定向到 `.pytest_tmp`，绝不写真实 HOME。

    `token_pool.mark_dead()` / `record_success()` 会经 `subscription_probe.record`
    追加 `~/.lixinger_probe.jsonl`。只在 test_stats 里逐个用例隔离不够——
    test_platform 的 record_success smoke、直接 runner 以及任意新用例都可能触发。
    这里在会话级统一改模块路径，会话结束恢复原值（不写回用户环境/文件）。
    """
    global _PROBE_LOG_ORIGINAL
    try:
        import subscription_probe as _sp
    except Exception:  # noqa: BLE001
        _sp = None
    if _sp is not None:
        _PROBE_LOG_ORIGINAL = _sp.PROBE_LOG
        probe = _BASE / "isolated_probe" / ".lixinger_probe.jsonl"
        probe.parent.mkdir(parents=True, exist_ok=True)
        _sp.PROBE_LOG = probe
    yield
    if _sp is not None and _PROBE_LOG_ORIGINAL is not None:
        _sp.PROBE_LOG = _PROBE_LOG_ORIGINAL
