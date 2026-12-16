# -*- coding: utf-8 -*-
"""pytest 基座：把临时目录放到仓库内可写目录。

DSH/Windows 沙箱里 `tempfile.mkdtemp()` 的默认基目录不可写，会让大量
与产品逻辑无关的测试以 PermissionError 假失败。这里只改测试基座，
不改任何生产代码路径。
"""
import pathlib
import tempfile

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
