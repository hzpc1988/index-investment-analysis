# -*- coding: utf-8 -*-
"""pytest 基座：把临时目录放到仓库内可写目录。

DSH/Windows 沙箱里 `tempfile.mkdtemp()` 的默认基目录不可写，会让大量
与产品逻辑无关的测试以 PermissionError 假失败。这里只改测试基座，
不改任何生产代码路径。
"""
import pathlib
import os
import stat
import sys
import tempfile
import time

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
_TEST_TMP = pathlib.Path(__file__).resolve().parent / ".test_tmp"
_TEST_TMP_SESSION_START_NS = time.time_ns()


import pytest as _pytest
import shutil as _shutil


def _force_rmtree(path: pathlib.Path) -> None:
    """删除测试临时树；Windows 只读封存文件先清只读位再删，不静默吞根因。"""
    def _fix(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
        try:
            func(p)
        except OSError:
            pass
    if not path.exists():
        return
    try:
        if sys.version_info >= (3, 12):
            _shutil.rmtree(path, onexc=_fix)
        else:  # pragma: no cover - Python < 3.12 fallback
            _shutil.rmtree(path, onerror=_fix)
    except OSError:
        pass


def _clean_test_tmp(*, stale_before_ns: int | None = None,
                    created_after_ns: int | None = None) -> int:
    """只清理测试自己的 .test_tmp 子目录；绝不触碰其它目录。

    v487：分析入口不再负责测试临时目录。测试会话自己收尾，中断遗留的旧目录
    在下一次 pytest 启动时按 mtime 兜底回收；不进入任何选基/分析热路径。
    """
    removed = 0
    if not _TEST_TMP.is_dir():
        return 0
    try:
        children = list(_TEST_TMP.iterdir())
    except OSError:
        return 0
    for child in children:
        try:
            latest = child.lstat().st_mtime_ns
        except OSError:
            continue
        if stale_before_ns is not None and latest >= stale_before_ns:
            continue
        if created_after_ns is not None and latest < created_after_ns:
            continue
        _force_rmtree(child)
        removed += 1
    return removed


def pytest_configure(config):  # noqa: D401
    """pytest/xdist 控制器：清理过期测试残留并记录本轮起点。"""
    global _TEST_TMP_SESSION_START_NS
    if hasattr(config, "workerinput"):
        return
    _TEST_TMP_SESSION_START_NS = time.time_ns()
    # 中断/被杀会话遗留的 .test_tmp 由下一次测试启动兜底回收（仅限超过 1 小时的旧目录，
    # 避免误删并行测试会话正在使用的目录）。
    _clean_test_tmp(stale_before_ns=_TEST_TMP_SESSION_START_NS - 3600 * 10**9)


def pytest_sessionfinish(session, exitstatus):  # noqa: D401
    """pytest/xdist 控制器：正常/失败结束都回收本轮产生的 .test_tmp 子目录。"""
    if hasattr(session.config, "workerinput"):
        return
    _clean_test_tmp(created_after_ns=_TEST_TMP_SESSION_START_NS - 5 * 10**9)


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
